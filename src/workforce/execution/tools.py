from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from pathlib import Path

from workforce.core import isolation
from workforce.core.config import WorkforceConfig
from workforce.core.schemas import ToolResult
from workforce.execution.direct_executor import DirectHostExecutor
from workforce.execution.sandbox_workspace import SandboxResult, SandboxWorkspace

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

    def __init__(self, root: Path, config: WorkforceConfig, *, writable: bool | None = None,
                 sandbox: SandboxWorkspace | None = None,
                 direct_executor: DirectHostExecutor | None = None,
                 external_access_approval: Callable[[str, object], bool] | None = None):
        self.root = root.expanduser().resolve(strict=True)
        root_stat = self.root.stat()
        self._root_identity = (root_stat.st_dev, root_stat.st_ino)
        self.config = config
        self.writable = config.allow_write if writable is None else writable
        self.sandbox = sandbox
        self.direct_executor = direct_executor
        self.external_access_approval = external_access_approval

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
            if (name in {".git", ".DS_Store", ".workforce", ".ssh", "config", "settings", ".venv", "venv", "env",
                         "node_modules", ".tox", ".pytest_cache", "__pycache__"}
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

    def _refresh_root_identity_after_sandbox_exchange(self) -> None:
        """Adopt the new inode after the trusted backend atomically exchanged this directory."""
        current = os.stat(self.root, follow_symlinks=False)
        if not stat.S_ISDIR(current.st_mode):
            raise PermissionError("Sandbox workspace root became a symlink or non-directory")
        if current.st_uid != os.geteuid() or stat.S_IMODE(current.st_mode) != 0o700:
            raise PermissionError("Sandbox workspace root lost private ownership or mode")
        parent = self.root.parent.stat()
        if parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) != 0o700:
            raise PermissionError("Sandbox workspace parent lost private ownership or mode")
        self._root_identity = (current.st_dev, current.st_ino)

    def _list_files(self, relative: str) -> str:
        parts = self._parts(relative)
        with self._directory(parts) as directory:
            if self.direct_executor is not None:
                root = self.root.joinpath(*parts)
                if not root.is_dir():
                    raise NotADirectoryError(relative)
                # Direct-mode root listing stays shallow; recursively enumerating
                # a large project can flood model context and needlessly reveal
                # filenames under data/output directories. Agents can narrow the
                # path or use the bounded source search tool.
                parent_parts = root.relative_to(self.root).parts
                entries: list[str] = []
                for name in os.listdir(directory):
                    if self._protected((*parent_parts, name)):
                        continue
                    candidate = root / name
                    try:
                        info = candidate.lstat()
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode) or (
                        stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    ):
                        entries.append(candidate.relative_to(self.root).as_posix())
                return "\n".join(sorted(entries)[:300])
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

    def _search_code(self, query: str, relative: str = ".") -> str:
        """Search literal text in bounded regular source files, returning exact paths/lines."""
        parts = self._parts(relative)
        if not isinstance(query, str) or not query.strip():
            if not parts:
                return ("No literal query was provided. Root entries (shallow; choose a code directory):\n"
                        + self._list_files("."))
            root = self.root.joinpath(*parts)
            if not root.is_dir():
                raise ValueError("search_code requires a literal query or directory path")
            paths: list[str] = []
            for current, directories, filenames in os.walk(root, topdown=True, followlinks=False):
                current_path = Path(current)
                parent_parts = current_path.relative_to(self.root).parts
                directories[:] = sorted(
                    name for name in directories
                    if not self._protected((*parent_parts, name))
                    and not (current_path / name).is_symlink()
                )
                for name in sorted(filenames):
                    candidate_parts = (*parent_parts, name)
                    if self._protected(candidate_parts):
                        continue
                    candidate = current_path / name
                    try:
                        info = candidate.lstat()
                    except OSError:
                        continue
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        paths.append(candidate.relative_to(self.root).as_posix())
                        if len(paths) >= 100:
                            return ("No literal query was provided. Exact files under the requested "
                                    "directory, first 100:\n" + "\n".join(paths))
            return ("No literal query was provided. Exact files under the requested directory:\n"
                    + "\n".join(paths))
        if len(query) > 200:
            raise ValueError("search query must be at most 200 characters")
        with self._directory(parts):
            root = self.root.joinpath(*parts)
            if not root.is_dir():
                raise NotADirectoryError(relative)
        matches: list[str] = []
        scanned_files = 0
        for current, directories, filenames in os.walk(root, topdown=True, followlinks=False):
            current_path = Path(current)
            relative_parent = current_path.relative_to(self.root).parts
            directories[:] = sorted(
                name for name in directories
                if not self._protected((*relative_parent, name))
                and not (current_path / name).is_symlink()
            )
            for name in sorted(filenames):
                scanned_files += 1
                if scanned_files > 20_000:
                    return "Search stopped at the 20000-file safety bound. Matches so far:\n" + "\n".join(matches)
                if self._protected((*relative_parent, name)):
                    continue
                candidate = current_path / name
                try:
                    info = candidate.lstat()
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1_000_000:
                        continue
                    with candidate.open("rb") as stream:
                        raw = stream.read(1_000_001)
                    if len(raw) > 1_000_000 or b"\0" in raw:
                        continue
                    text = raw.decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                for line_number, line in enumerate(text.splitlines(), start=1):
                    if query in line:
                        relative_path = candidate.relative_to(self.root).as_posix()
                        matches.append(f"{relative_path}:{line_number}:{line[:240]}")
                        if len(matches) >= 80:
                            return "\n".join(matches)
        return "\n".join(matches) if matches else "No literal matches found."

    def _read_file(self, relative: str) -> str:
        parts = self._parts(relative)
        if not parts:
            raise ValueError("Requested path is not a file")
        with self._directory(parts[:-1]) as directory, ExitStack() as stack:
            try:
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
            except FileNotFoundError as exc:
                matches = self._find_file_paths(parts[-1])
                if matches:
                    raise FileNotFoundError(
                        f"File not found at {relative!r}. Exact matching paths in this workspace: "
                        f"{', '.join(matches)}. Retry read_file using one exact path."
                    ) from exc
                raise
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

    def _find_file_paths(self, basename: str, *, max_entries: int = 20_000,
                         max_matches: int = 10) -> list[str]:
        """Find exact basename matches without following links or entering protected dirs."""
        matches: list[str] = []
        entries_seen = 0
        requested = "".join(character.lower() for character in basename if character.isalnum())
        for current, directories, filenames in os.walk(self.root, topdown=True, followlinks=False):
            current_path = Path(current)
            relative_parent = current_path.relative_to(self.root).parts
            directories[:] = sorted(
                name for name in directories
                if not self._protected((*relative_parent, name))
                and not (current_path / name).is_symlink()
            )
            for name in filenames:
                entries_seen += 1
                if entries_seen > max_entries:
                    return matches
                candidate_name = "".join(
                    character.lower() for character in Path(name).stem if character.isalnum()
                )
                similar_basename = (name == basename or bool(requested and candidate_name)
                                    and (requested in candidate_name or candidate_name in requested))
                if not similar_basename or self._protected((*relative_parent, name)):
                    continue
                candidate = current_path / name
                try:
                    info = candidate.lstat()
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    matches.append(candidate.relative_to(self.root).as_posix())
                    if len(matches) >= max_matches:
                        return matches
        return matches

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
            if name == "search_code":
                if not self.config.allow_read:
                    raise PermissionError("Repository read permission is disabled")
                if self.direct_executor is None:
                    raise PermissionError("search_code is available only in direct-worktree mode")
                return ToolResult(ok=True, output=self._search_code(
                    str(arguments.get("query", "")), str(arguments.get("path", "."))))
            if name == "read_file":
                if not self.config.allow_read:
                    raise PermissionError("Repository read permission is disabled")
                return ToolResult(ok=True, output=self._read_file(str(arguments["path"])))
            if name == "write_file":
                if not self.writable:
                    raise PermissionError("Write permission is disabled; explicitly enable allow_write")
                path = str(arguments["path"])
                content = str(arguments["content"])
                try:
                    current = self._read_file(path)
                except (FileNotFoundError, UnicodeDecodeError):
                    current = None
                if current == content:
                    return ToolResult(ok=True, output="File is already up to date; no changes made",
                                      metadata={"changed": False})
                output = self._write_file(path, content)
                return ToolResult(ok=True, output=output, metadata={"changed": True})
            if name == "run_tests":
                if not self.config.allow_tests:
                    raise PermissionError("Test execution is disabled; explicitly enable allow_tests")
                if self.direct_executor is not None and not self._approve_external_access(
                    "host_tests", arguments.get("path", ".")
                ):
                    raise PermissionError("Host test execution was not approved for this operation")
                return self._run_tests(arguments.get("path", "."))
            if name == "run_command":
                if not self.config.allow_tests:
                    raise PermissionError("Host command execution is disabled; enable allow_tests explicitly")
                if self.direct_executor is None:
                    raise PermissionError("run_command is available only in --direct-worktree mode")
                argv = arguments.get("argv")
                if not self._approve_external_access("host_command", argv):
                    raise PermissionError("Host command was not approved for this operation")
                return self._result(self.direct_executor.run_command(self.root, argv))
            if name in {"git_status", "git_diff"}:
                if not self.config.allow_git:
                    raise PermissionError("Git inspection is disabled; explicitly enable allow_git")
                if name == "git_status":
                    return self.sandbox_operation("git_status")
                head = self.sandbox_operation("git_head")
                if not head.ok:
                    return head
                return self.sandbox_operation("git_diff", base=head.output.strip())
            if name == "git_stage":
                if not self.config.allow_git:
                    raise PermissionError("Git operations are disabled; explicitly enable allow_git")
                return self.sandbox_operation("git_stage", paths=["."])
            if name == "git_commit":
                if not self.config.allow_git:
                    raise PermissionError("Git operations are disabled; explicitly enable allow_git")
                return self._commit(str(arguments.get("message", "")))
            raise PermissionError(f"Tool {name!r} is not available")
        except Exception as exc:  # noqa: BLE001 - convert all denied/tool failures into evidence
            return ToolResult(ok=False, output=f"{type(exc).__name__}: {exc}")

    def _approve_external_access(self, action: str, details: object) -> bool:
        """Require a fresh user decision before each host operation that may access a network."""
        if self.external_access_approval is None:
            return False
        return bool(self.external_access_approval(action, details))

    def _run_tests(self, path: str) -> ToolResult:
        target = self._path(path)
        if not target.exists():
            raise FileNotFoundError(path)
        if (self.root / "pom.xml").is_file():
            if self.direct_executor is not None:
                with tempfile.TemporaryDirectory(prefix="workforce-maven-build-") as build_dir:
                    result = self.direct_executor.run_command(
                        self.root,
                        ["mvn", "-B", "-ntp", f"-Dproject.build.directory={build_dir}/target", "test"],
                    )
                return self._result(result)
            return self.sandbox_operation("project_probe", profile="maven", cwd=".")
        relative = target.relative_to(self.root).as_posix() or "."
        return self.sandbox_operation("pytest", target=relative)

    def sandbox_operation(self, operation: str, **arguments) -> ToolResult:
        """Execute a fixed Git/test operation using the explicitly selected backend."""
        if self.direct_executor is not None:
            result = self.direct_executor.run(self.root, operation, **arguments)
            return self._result(result)
        image = isolation.require_isolated_execution(self.config.sandbox_image)
        if self.sandbox is None or self.sandbox.image != image:
            raise PermissionError("A sandbox client bound to the configured image is required")
        result = self.sandbox.run(self.root, operation, **arguments)
        # run_operation imports the container result by atomic directory exchange,
        # so the root inode changes on each successful transport, including pytest failure.
        if operation != "project_probe":
            self._refresh_root_identity_after_sandbox_exchange()
        return self._result(result)

    def _commit(self, message: str) -> ToolResult:
        if not message.strip() or "\n" in message or "\r" in message:
            raise ValueError("Commit message must be one non-empty line")
        branch_result = self.sandbox_operation("git_branch_current")
        if not branch_result.ok:
            return branch_result
        branch = branch_result.output.strip()
        if (not branch.startswith("workforce/")
            and not getattr(self.direct_executor, "allow_non_workforce_branch_commit", False)):
            raise PermissionError("Agents may commit only on workforce/* task branches")
        added = self.sandbox_operation("git_stage", paths=["."])
        if not added.ok:
            return added
        return self.sandbox_operation("git_commit", message=message)

    @staticmethod
    def _result(result: SandboxResult) -> ToolResult:
        stdout = result.stdout.decode("utf-8", "replace")
        stderr = result.stderr.decode("utf-8", "replace")
        output = (stdout + stderr)[-12000:]
        if result.timed_out:
            output = f"Sandbox operation timed out. {output}".strip()
        if result.cleanup_error:
            output = f"{output}\n{result.cleanup_error}".strip()
        if result.exit_code != 0 and not output:
            output = f"Sandbox operation exited with code {result.exit_code}"
        return ToolResult(
            ok=result.exit_code == 0 and not result.timed_out and result.cleanup_error is None,
            output=output,
            metadata={"operation": result.operation, "returncode": result.exit_code,
                      "timed_out": result.timed_out, "cleanup_error": result.cleanup_error},
        )
