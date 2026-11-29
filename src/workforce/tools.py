from __future__ import annotations

import os
import subprocess
from pathlib import Path

from workforce.config import WorkforceConfig
from workforce.schemas import ToolResult


class WorkspaceTools:
    """Filesystem and command tools confined to a configured project/worktree."""

    def __init__(self, root: Path, config: WorkforceConfig, *, writable: bool | None = None):
        self.root = root.expanduser().resolve(strict=True)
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

    def dispatch(self, name: str, arguments: dict) -> ToolResult:
        try:
            if name == "list_files":
                if not self.config.allow_read:
                    raise PermissionError("Repository read permission is disabled")
                directory = self._path(arguments.get("path", "."))
                if not directory.is_dir():
                    raise ValueError("Requested path is not a directory")
                entries = sorted(p.relative_to(self.root).as_posix() for p in directory.iterdir() if p.name != ".git")
                return ToolResult(ok=True, output="\n".join(entries[:300]))
            if name == "read_file":
                if not self.config.allow_read:
                    raise PermissionError("Repository read permission is disabled")
                path = self._path(str(arguments["path"]))
                size = path.stat().st_size
                if size > self.config.max_file_bytes:
                    raise ValueError("File exceeds configured read limit")
                return ToolResult(ok=True, output=path.read_text(encoding="utf-8"))
            if name == "write_file":
                if not self.writable:
                    raise PermissionError("Write permission is disabled; explicitly enable allow_write")
                path = self._path(str(arguments["path"]))
                relative_parts = {part.lower() for part in path.relative_to(self.root).parts}
                filename = path.name.lower()
                protected = filename.startswith(".env") or filename.endswith(
                    (".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3", ".db",
                     ".gguf", ".onnx", ".safetensors", ".pt", ".pth")
                )
                protected = protected or any(any(word in part for word in
                    ("secret", "credential", "private", "production", "prod")) for part in relative_parts)
                protected = protected or any(part in {"config", "settings"} for part in relative_parts)
                protected = protected or ".git" in relative_parts or ".ssh" in relative_parts
                if protected:
                    raise PermissionError("Sensitive, database, model, and Git metadata files are not writable by agents")
                content = str(arguments["content"])
                if len(content.encode()) > self.config.max_file_bytes:
                    raise ValueError("File exceeds configured write limit")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                return ToolResult(ok=True, output=f"Wrote {path.relative_to(self.root)}")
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
