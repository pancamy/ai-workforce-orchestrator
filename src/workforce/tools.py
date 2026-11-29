from __future__ import annotations

import os
import stat
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path

from workforce import isolation
from workforce.config import WorkforceConfig
from workforce.schemas import ToolResult

_SECURE_FILESYSTEM_SUPPORTED = (
    os.name == "posix"
    and all(hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK"))
    and all(func in os.supports_dir_fd for func in (os.open, os.mkdir, os.stat))
    and os.stat in os.supports_follow_symlinks
    and os.listdir in os.supports_fd
    and hasattr(os, "ftruncate")
)


class WorkspaceTools:
    """Filesystem and command tools confined to a configured project/worktree."""

    def __init__(self, root: Path, config: WorkforceConfig, *, writable: bool | None = None):
        self.root = root.expanduser().resolve(strict=True)
        root_stat = self.root.stat()
        self._root_identity = (root_stat.st_dev, root_stat.st_ino)
        self.config = config
        self.writable = config.allow_write if writable is None else writable

    def _path(self, relative: str) -> Path:
        candidate = (self.root / relative).resolve(strict=False)
        if candidate != self.root and self.root not in candidate.parents:
            raise PermissionError("Path escapes the authorized workspace")
        existing = candidate
        while not existing.exists() and existing != self.root:
            existing = existing.parent
        if existing.resolve() != self.root and self.root not in existing.resolve().parents:
            raise PermissionError("Path traverses a symlink outside the authorized workspace")
        return candidate

    @staticmethod
    def _protected(parts: tuple[str, ...]) -> bool:
        for part in parts:
            name = part.lower()
            if (name in {".git", ".ssh", "config", "settings"}
                    or name.startswith(".env")
                    or name.endswith((".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3",
                                      ".db", ".gguf", ".onnx", ".safetensors", ".pt", ".pth"))
                    or any(word in name for word in
                           ("secret", "credential", "private", "production", "prod"))):
                return True
        return False

    @classmethod
    def _parts(cls, relative: str) -> tuple[str, ...]:
        if not isinstance(relative, str) or not relative or "\0" in relative:
            raise ValueError("Path must be a non-empty string")
        if relative.startswith("/"):
            raise PermissionError("Absolute paths are not permitted")
        components = relative.split("/")
        if ".." in components:
            raise PermissionError("Parent traversal is not permitted")
        parts = tuple(part for part in components if part not in {"", "."})
        if cls._protected(parts):
            raise PermissionError("Sensitive paths and Git metadata are protected")
        return parts

    @contextmanager
    def _directory(self, parts: tuple[str, ...], *, create: bool = False):
        """Walk without following symlinks; opened directories can still be renamed externally."""
        if not _SECURE_FILESYSTEM_SUPPORTED:
            raise PermissionError("Secure filesystem operations are not supported on this platform")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with ExitStack() as stack:
            fd = os.open("/", flags)
            stack.callback(os.close, fd)
            for part in self.root.parts[1:]:
                fd = os.open(part, flags, dir_fd=fd)
                stack.callback(os.close, fd)
            root_stat = os.fstat(fd)
            if (root_stat.st_dev, root_stat.st_ino) != self._root_identity:
                raise PermissionError("Workspace root has changed")
            for part in parts:
                if create:
                    try:
                        os.mkdir(part, dir_fd=fd)
                    except FileExistsError:
                        pass
                fd = os.open(part, flags, dir_fd=fd)
                stack.callback(os.close, fd)
            yield fd

    @staticmethod
    def _check_regular(fd: int) -> os.stat_result:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError("Only regular files with a single link are permitted")
        return info

    def _list_files(self, relative: str) -> str:
        parts = self._parts(relative)
        with self._directory(parts) as directory:
            entries = []
            for name in os.listdir(directory):
                if self._protected((*parts, name)):
                    continue
                try:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
                    entries.append("/".join((*parts, name)))
            return "\n".join(sorted(entries)[:300])

    def _read_file(self, relative: str) -> str:
        parts = self._parts(relative)
        if not parts:
            raise ValueError("Requested path is not a file")
        with self._directory(parts[:-1]) as directory, ExitStack() as stack:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            stack.callback(os.close, fd)
            if self._check_regular(fd).st_size > self.config.max_file_bytes:
                raise ValueError("File exceeds configured read limit")
            chunks = []
            remaining = self.config.max_file_bytes + 1
            while remaining:
                chunk = os.read(fd, min(remaining, 65536))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            if len(data) > self.config.max_file_bytes:
                raise ValueError("File exceeds configured read limit")
            return data.decode("utf-8")

    def _write_file(self, relative: str, content: str) -> str:
        parts = self._parts(relative)
        if not parts:
            raise ValueError("Requested path is not a file")
        data = content.encode("utf-8")
        if len(data) > self.config.max_file_bytes:
            raise ValueError("File exceeds configured write limit")
        with self._directory(parts[:-1], create=True) as directory, ExitStack() as stack:
            flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                fd = os.open(parts[-1], flags | os.O_CREAT | os.O_EXCL, 0o666, dir_fd=directory)
            except FileExistsError:
                fd = os.open(parts[-1], flags, dir_fd=directory)
            stack.callback(os.close, fd)
            self._check_regular(fd)
            # A pathname-based replace could overwrite a symlink introduced after a check.
            # Writing the verified descriptor instead is race-resistant but not atomic.
            os.ftruncate(fd, 0)
            remaining = memoryview(data)
            while remaining:
                written = os.write(fd, remaining)
                if written <= 0:
                    raise OSError("File write made no progress")
                remaining = remaining[written:]
        return f"Wrote {'/'.join(parts)}"

    def dispatch(self, name: str, arguments: dict) -> ToolResult:
        try:
            if name == "list_files":
                if not self.config.allow_read:
                    raise PermissionError("Repository read permission is disabled")
                return ToolResult(ok=True, output=self._list_files(arguments.get("path", ".")))
            if name == "read_file":
                if not self.config.allow_read:
                    raise PermissionError("Repository read permission is disabled")
                return ToolResult(ok=True, output=self._read_file(str(arguments["path"])))
            if name == "write_file":
                if not self.writable:
                    raise PermissionError("Write permission is disabled; explicitly enable allow_write")
                return ToolResult(ok=True, output=self._write_file(str(arguments["path"]), str(arguments["content"])))
            if name == "run_tests":
                if not self.config.allow_tests:
                    raise PermissionError("Test execution is disabled; explicitly enable allow_tests")
                return self._run_tests(arguments.get("path", "."))
            if name in {"git_status", "git_diff"}:
                if not self.config.allow_git:
                    raise PermissionError("Git inspection is disabled; explicitly enable allow_git")
                args = ["status", "--short"] if name == "git_status" else ["diff", "--cached", "--"] if arguments.get("staged") else ["diff", "--"]
                return self._command(["git", *args])
            if name == "git_stage":
                if not self.config.allow_git:
                    raise PermissionError("Git operations are disabled; explicitly enable allow_git")
                return self._command(["git", "add", "-A"])
            if name == "git_commit":
                if not self.config.allow_git:
                    raise PermissionError("Git operations are disabled; explicitly enable allow_git")
                return self._commit(str(arguments.get("message", "")))
            raise PermissionError(f"Tool {name!r} is not available")
        except Exception as exc:  # noqa: BLE001 - convert all denied/tool failures into evidence
            return ToolResult(ok=False, output=f"{type(exc).__name__}: {exc}")

    def _run_tests(self, path: str) -> ToolResult:
        target = self._path(path)
        if not target.exists():
            raise FileNotFoundError(path)
        return self._command([os.fspath(Path(os.sys.executable)), "-m", "pytest", "-q",
                      "-p", "no:cacheprovider", os.fspath(target)])

    def _command(self, args: list[str]) -> ToolResult:
        isolation.require_isolated_execution()
        try:
            completed = subprocess.run(args, cwd=self.root, capture_output=True, text=True,
                                       timeout=self.config.command_timeout_seconds, check=False,
                                       env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
                                            "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1",
                                            "PYTHONDONTWRITEBYTECODE": "1"})
            output = (completed.stdout + completed.stderr)[-12000:]
            return ToolResult(ok=completed.returncode == 0, output=output or f"Exit code {completed.returncode}",
                              metadata={"returncode": completed.returncode, "argv": args})
        except subprocess.TimeoutExpired as exc:
            return ToolResult(ok=False, output=f"Command timed out after {exc.timeout}s")

    def _commit(self, message: str) -> ToolResult:
        isolation.require_isolated_execution()
        if not message.strip() or "\n" in message or "\r" in message:
            raise ValueError("Commit message must be one non-empty line")
        branch = subprocess.run(["git", "branch", "--show-current"], cwd=self.root, capture_output=True,
                                text=True, timeout=15, check=True).stdout.strip()
        if not branch.startswith("workforce/"):
            raise PermissionError("Agents may commit only on workforce/* task branches")
        added = self._command(["git", "add", "-A"])
        if not added.ok:
            return added
        return self._command(["git", "commit", "-m", message])
