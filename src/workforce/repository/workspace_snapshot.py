"""Create a bounded, sanitized copy of a repository using descriptor-relative I/O.

This module is a filesystem hygiene boundary, not an OS sandbox. It rejects links and
special files, excludes the sensitive names protected by :class:`WorkspaceTools`, and
creates only regular, single-link files with restrictive permissions.

All traversal after opening each root is relative to pinned directory descriptors and
uses ``O_NOFOLLOW``. This prevents a swapped path component or entry from redirecting
traversal through a symlink. It does not provide an atomic filesystem snapshot: another
process may mutate source contents while copying (metadata changes are detected when
possible). Mount points are traversed as ordinary directories; this code does not pin or
reject filesystem/mount boundaries. The caller must provide a private workspace root
that other users/processes cannot mutate, and must not treat the result as a substitute
for process, network, or kernel isolation.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Final

_DIRECTORY_FLAGS: Final[int] = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS: Final[int] = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_DESTINATION_FILE_FLAGS: Final[int] = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
)
_SECURE_FILESYSTEM_SUPPORTED: Final[bool] = (
    os.name == "posix"
    and all(hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK"))
    and all(func in os.supports_dir_fd for func in (os.open, os.mkdir, os.stat, os.unlink, os.rmdir))
    and os.stat in os.supports_follow_symlinks
    and os.listdir in os.supports_fd
    and hasattr(os, "fchmod")
)


@dataclass(frozen=True, slots=True)
class SnapshotLimits:
    """Maximum copied regular-file bytes, cumulative bytes, and file count."""

    max_file_bytes: int = 10 * 1024 * 1024
    max_total_bytes: int = 100 * 1024 * 1024
    max_files: int = 10_000

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 0 for value in (
            self.max_file_bytes,
            self.max_total_bytes,
            self.max_files,
        )):
            raise ValueError("Snapshot limits must be non-negative integers")


@dataclass(slots=True)
class _CopyBudget:
    limits: SnapshotLimits
    files: int = 0
    total_bytes: int = 0


def _protected(parts: tuple[str, ...]) -> bool:
    """Skip Git, sensitive paths, and common local environment/dependency directories."""
    for part in parts:
        name = part.lower()
        if (
            name in {
                ".git", ".workforce", ".ssh", "config", "settings", ".venv", "venv", "env",
                "node_modules", ".tox", ".pytest_cache", "__pycache__",
            }
            or name.startswith(".env")
            or name.endswith((
                ".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3", ".db",
                ".gguf", ".onnx", ".safetensors", ".pt", ".pth",
            ))
            or any(word in name for word in ("secret", "credential", "private", "production", "prod"))
        ):
            return True
    return False


def _canonical_directory(path: str | os.PathLike[str], *, private: bool) -> tuple[Path, os.stat_result]:
    canonical = Path(path).expanduser().resolve(strict=True)
    info = os.stat(canonical, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(os.fspath(path))
    if private and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
        raise PermissionError("Private workspace root must be owned by the current user and mode 0700")
    return canonical, info


def _open_absolute_directory(path: Path, expected: os.stat_result) -> int:
    """Open every canonical path component without following links and pin its identity."""
    flags = _DIRECTORY_FLAGS
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child_fd = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child_fd
        actual = os.fstat(fd)
        if not stat.S_ISDIR(actual.st_mode) or (actual.st_dev, actual.st_ino) != (
            expected.st_dev,
            expected.st_ino,
        ):
            raise PermissionError("Directory root changed while it was being opened")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _assert_same_path(path: Path, expected: os.stat_result, *, private: bool) -> None:
    try:
        actual = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        raise PermissionError("Directory root changed during snapshot creation") from exc
    if (
        not stat.S_ISDIR(actual.st_mode)
        or (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino)
    ):
        raise PermissionError("Directory root changed during snapshot creation")
    if private and (actual.st_uid != os.geteuid() or stat.S_IMODE(actual.st_mode) & 0o077):
        raise PermissionError("Private workspace root permissions changed during snapshot creation")


def _same_object(actual: os.stat_result, expected: os.stat_result) -> bool:
    return (actual.st_dev, actual.st_ino) == (expected.st_dev, expected.st_ino)


def _write_all(fd: int, data: bytes) -> None:
    remaining = memoryview(data)
    while remaining:
        written = os.write(fd, remaining)
        if written <= 0:
            raise OSError("Snapshot write made no progress")
        remaining = remaining[written:]


def _copy_file(
    source_directory: int,
    destination_directory: int,
    name: str,
    expected: os.stat_result,
    budget: _CopyBudget,
) -> None:
    if not stat.S_ISREG(expected.st_mode) or expected.st_nlink != 1:
        raise PermissionError(f"Only regular files with one hard link are permitted: {name}")
    if expected.st_size > budget.limits.max_file_bytes:
        raise ValueError(f"File exceeds snapshot per-file limit: {name}")
    budget.files += 1
    if budget.files > budget.limits.max_files:
        raise ValueError("Snapshot exceeds maximum file count")

    source_fd = os.open(name, _FILE_FLAGS, dir_fd=source_directory)
    destination_fd: int | None = None
    try:
        opened = os.fstat(source_fd)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or not _same_object(opened, expected)
        ):
            raise PermissionError(f"Source file changed or is not a single-link regular file: {name}")
        if opened.st_size > budget.limits.max_file_bytes:
            raise ValueError(f"File exceeds snapshot per-file limit: {name}")

        destination_fd = os.open(
            name,
            _DESTINATION_FILE_FLAGS,
            0o600,
            dir_fd=destination_directory,
        )
        os.fchmod(destination_fd, 0o600)

        copied = 0
        while True:
            file_remaining = budget.limits.max_file_bytes - copied
            total_remaining = budget.limits.max_total_bytes - budget.total_bytes
            read_size = min(64 * 1024, file_remaining + 1, total_remaining + 1)
            chunk = os.read(source_fd, read_size)
            if not chunk:
                break
            if len(chunk) > file_remaining:
                raise ValueError(f"File exceeds snapshot per-file limit: {name}")
            if len(chunk) > total_remaining:
                raise ValueError("Snapshot exceeds cumulative byte limit")
            _write_all(destination_fd, chunk)
            copied += len(chunk)
            budget.total_bytes += len(chunk)

        final = os.fstat(source_fd)
        if (
            not _same_object(final, opened)
            or final.st_nlink != 1
            or (final.st_size, final.st_mtime_ns, final.st_ctime_ns)
            != (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns)
        ):
            raise PermissionError(f"Source file changed while being copied: {name}")
        if copied != opened.st_size:
            raise PermissionError(f"Source file size changed while being copied: {name}")
    finally:
        if destination_fd is not None:
            os.close(destination_fd)
        os.close(source_fd)


def _copy_directory(source_fd: int, destination_fd: int, parts: tuple[str, ...], budget: _CopyBudget) -> None:
    for name in sorted(os.listdir(source_fd)):
        child_parts = (*parts, name)
        if _protected(child_parts):
            continue

        source_info = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
        if stat.S_ISDIR(source_info.st_mode):
            child_source_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=source_fd)
            child_destination_fd: int | None = None
            try:
                opened = os.fstat(child_source_fd)
                if not stat.S_ISDIR(opened.st_mode) or not _same_object(opened, source_info):
                    raise PermissionError(f"Source directory changed during traversal: {'/'.join(child_parts)}")
                os.mkdir(name, 0o700, dir_fd=destination_fd)
                child_destination_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=destination_fd)
                os.fchmod(child_destination_fd, 0o700)
                _copy_directory(child_source_fd, child_destination_fd, child_parts, budget)
            finally:
                if child_destination_fd is not None:
                    os.close(child_destination_fd)
                os.close(child_source_fd)
        elif stat.S_ISREG(source_info.st_mode):
            _copy_file(source_fd, destination_fd, name, source_info, budget)
        else:
            raise PermissionError(f"Symlinks and special files are not permitted: {'/'.join(child_parts)}")


def _remove_tree_at(parent_fd: int, name: str) -> None:
    """Best-effort descriptor-relative cleanup that never follows a directory entry."""
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        try:
            directory_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent_fd)
        except OSError:
            return
        try:
            opened = os.fstat(directory_fd)
            if not _same_object(opened, info):
                return
            for child in os.listdir(directory_fd):
                _remove_tree_at(directory_fd, child)
        finally:
            os.close(directory_fd)
        try:
            os.rmdir(name, dir_fd=parent_fd)
        except OSError:
            pass
    else:
        try:
            os.unlink(name, dir_fd=parent_fd)
        except OSError:
            pass


def snapshot_workspace(
    source_root: str | os.PathLike[str],
    private_workspace_root: str | os.PathLike[str],
    *,
    destination_name: str = "source",
    limits: SnapshotLimits | None = None,
) -> Path:
    """Copy authorized source into a new sanitized directory beneath a private root.

    ``destination_name`` must be one path component and must not already exist. Any
    rejected entry or exceeded limit fails closed and triggers best-effort removal of
    the newly created destination. Directories and files are created with modes 0700
    and 0600 respectively; source ownership, permissions, and timestamps are not copied.
    """
    if not _SECURE_FILESYSTEM_SUPPORTED:
        raise PermissionError("Secure descriptor-relative filesystem operations are unavailable")
    if (
        not isinstance(destination_name, str)
        or not destination_name
        or destination_name in {".", ".."}
        or "/" in destination_name
        or "\0" in destination_name
    ):
        raise ValueError("Destination name must be one non-empty path component")

    configured_limits = limits or SnapshotLimits()
    source_path, source_info = _canonical_directory(source_root, private=False)
    workspace_path, workspace_info = _canonical_directory(private_workspace_root, private=True)
    destination_path = workspace_path / destination_name
    if destination_path == source_path or source_path in destination_path.parents:
        raise ValueError("Snapshot destination must not be inside the source tree")

    source_fd = _open_absolute_directory(source_path, source_info)
    workspace_fd = _open_absolute_directory(workspace_path, workspace_info)
    destination_created = False
    try:
        os.mkdir(destination_name, 0o700, dir_fd=workspace_fd)
        destination_created = True
        destination_fd = os.open(destination_name, _DIRECTORY_FLAGS, dir_fd=workspace_fd)
        try:
            destination_info = os.fstat(destination_fd)
            if not stat.S_ISDIR(destination_info.st_mode) or stat.S_IMODE(destination_info.st_mode) & 0o077:
                raise PermissionError("Snapshot destination is not a private directory")
            if os.listdir(destination_fd):
                raise PermissionError("Snapshot destination was not empty at creation")
            _copy_directory(source_fd, destination_fd, (), _CopyBudget(configured_limits))
        finally:
            os.close(destination_fd)

        _assert_same_path(source_path, source_info, private=False)
        _assert_same_path(workspace_path, workspace_info, private=True)
        return destination_path
    except BaseException:
        if destination_created:
            _remove_tree_at(workspace_fd, destination_name)
        raise
    finally:
        os.close(workspace_fd)
        os.close(source_fd)
