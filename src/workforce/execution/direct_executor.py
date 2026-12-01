"""Explicit host-side Git and pytest operations for an opted-in Workforce run.

This is not a sandbox: pytest executes repository code with the user's account
privileges. The executor intentionally exposes only fixed Git/pytest operations,
not a model-controlled shell or arbitrary command interface.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import stat
import subprocess
import uuid
from pathlib import Path

from workforce.execution.sandbox_workspace import SandboxResult

_BRANCH = re.compile(
    r"workforce/[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z",
    re.ASCII,
)
_HASH = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)
_MAX_OUTPUT = 64 * 1024


def _redact_output(data: bytes) -> bytes:
    text = data.decode("utf-8", "replace")
    patterns = (
        (r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+", r"\1[REDACTED]"),
        (r"(?i)((?:api[_-]?key|token|password|secret)\s*[:=]\s*[\"']?)[^\s,;\"']+",
         r"\1[REDACTED]"),
        (r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b", "[REDACTED]"),
    )
    for pattern, replacement in patterns:
        text = re.sub(pattern, replacement, text)
    return text.encode("utf-8", "replace")


class DirectExecutionError(RuntimeError):
    """The explicitly enabled host Git/pytest operation could not run safely."""


class DirectHostExecutor:
    """Run fixed Git/pytest operations in a single authorized linked worktree."""

    def __init__(self, repository: Path, worktree: Path, *, base_branch: str, timeout: int = 120):
        self.repository = repository.expanduser().resolve(strict=True)
        self.worktree = worktree.expanduser().absolute()
        self.timeout = timeout
        self.base_branch = base_branch
        self.git = shutil.which("git")
        if self.git is None:
            raise DirectExecutionError("Git is unavailable")
        if not 1 <= timeout <= 900:
            raise ValueError("timeout must be between 1 and 900 seconds")
        self.python = self._project_python()

    def _project_python(self) -> str:
        for environment in (".venv", "venv"):
            candidate = self.repository / environment / "bin" / "python"
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        return shutil.which("python3") or "python3"

    def _environment(self) -> dict[str, str]:
        path = os.pathsep.join(part for part in (
            str(self.repository / ".venv" / "bin"),
            str(self.repository / "venv" / "bin"),
            str(Path(self.git).parent),
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
        ) if part)
        return {
            "PATH": path,
            "HOME": str(self.worktree),
            "LANG": "C.UTF-8",
            # The selected interpreter can come from the user's project .venv,
            # whose editable install may point at the active checkout. Put the
            # linked worktree first so tests and commands exercise this branch.
            "PYTHONPATH": os.pathsep.join((str(self.worktree / "src"), str(self.worktree))),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Workforce",
            "GIT_AUTHOR_EMAIL": "workforce@localhost",
            "GIT_COMMITTER_NAME": "Workforce",
            "GIT_COMMITTER_EMAIL": "workforce@localhost",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    @staticmethod
    def _safe_relative(value: object, *, allow_dot: bool = False) -> str:
        if not isinstance(value, str) or not value or "\0" in value or "\\" in value:
            raise ValueError("path must be a non-empty relative POSIX path")
        if value.startswith("/") or any(part == ".." for part in value.split("/")):
            raise ValueError("path must stay inside the authorized worktree")
        if value in {".", "./"} and allow_dot:
            return "."
        parts = [part for part in value.split("/") if part not in {"", "."}]
        protected_names = {
            ".git", ".workforce", ".DS_Store", ".ssh", "config", "settings", ".venv", "venv", "env",
            "node_modules", ".tox", ".pytest_cache", "__pycache__", "data", "artifacts",
            "backups", "logs", "command_outputs",
        }
        protected_suffixes = (".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3",
                              ".db", ".gguf", ".onnx", ".safetensors", ".pt", ".pth")
        if not parts or any(
            part.lower() in protected_names or part.lower().startswith(".env")
            or part.lower().endswith(protected_suffixes)
            or any(word in part.lower() for word in
                   ("secret", "credential", "private", "production", "prod"))
            or any(ord(char) < 32 or ord(char) == 127 for char in part)
            for part in parts
        ):
            raise ValueError("path is empty or protected")
        if any(any(word in part.lower() for word in ("secret", "credential", "private", "production"))
               for part in parts):
            raise ValueError("sensitive paths are not permitted")
        return "/".join(parts)

    def _execute(self, operation: str, argv: list[str], *, cwd: Path | None = None) -> SandboxResult:
        selected_cwd = (cwd or self.worktree).resolve(strict=True)
        if selected_cwd != self.worktree and self.worktree not in selected_cwd.parents:
            raise PermissionError("host operation cwd is outside the authorized linked worktree")
        command = [self.git, "-c", "core.hooksPath=/dev/null", "-c", "core.attributesFile=/dev/null",
                   "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
                   "-c", "credential.helper=", "-c", "diff.external=", *argv] if operation.startswith("git_") else argv
        try:
            result = subprocess.run(
                command,
                cwd=selected_cwd,
                env=self._environment(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=self.timeout,
                check=False,
                shell=False,
            )
            stdout = result.stdout[:_MAX_OUTPUT]
            stderr = result.stderr[:_MAX_OUTPUT]
            return SandboxResult(
                operation=operation,
                stdout=_redact_output(stdout),
                stderr=_redact_output(stderr),
                exit_code=result.returncode,
                timed_out=False,
                stdout_truncated=len(result.stdout) > _MAX_OUTPUT,
                stderr_truncated=len(result.stderr) > _MAX_OUTPUT,
                container_name="direct-host-worktree",
            )
        except subprocess.TimeoutExpired as exc:
            return SandboxResult(
                operation=operation,
                stdout=(exc.stdout or b"")[:_MAX_OUTPUT],
                stderr=(exc.stderr or b"")[:_MAX_OUTPUT],
                exit_code=None,
                timed_out=True,
                stdout_truncated=False,
                stderr_truncated=False,
                container_name="direct-host-worktree",
            )

    def run(self, workspace: Path, operation: str, **arguments: object) -> SandboxResult:
        root = workspace.resolve(strict=True)
        if root != self.worktree:
            raise PermissionError("direct operations are limited to the authorized linked worktree")
        if operation == "git_branch_current":
            return self._execute(operation, ["branch", "--show-current"])
        if operation == "git_status":
            branch = self._execute("git_branch_current", ["branch", "--show-current"])
            if branch.exit_code != 0:
                return branch
            raw = self._execute("git_status_raw", ["status", "--porcelain=v1", "-z",
                                                    "--untracked-files=all"])
            if raw.exit_code != 0 or raw.stdout_truncated:
                return raw
            safe: list[str] = []
            for record in raw.stdout.split(b"\0"):
                if not record:
                    continue
                if len(record) < 4 or record[2:3] != b" ":
                    continue
                code, path_bytes = record[:2], record[3:]
                if b"R" in code or b"C" in code:
                    continue
                try:
                    path = self._safe_relative(os.fsdecode(path_bytes))
                except (ValueError, UnicodeDecodeError):
                    continue
                safe.append(f"{code.decode('ascii', 'replace')} {path}")
            header = branch.stdout.decode("utf-8", "replace").strip()
            lines = [f"## {header}" if header else "## HEAD (no branch)", *safe]
            return SandboxResult(
                operation="git_status", stdout="\n".join(lines).encode(), stderr=b"",
                exit_code=0, timed_out=False, stdout_truncated=False, stderr_truncated=False,
                container_name="direct-host-worktree",
            )
        if operation == "git_head":
            return self._execute(operation, ["rev-parse", "--verify", "HEAD^{commit}"])
        if operation == "git_branch":
            branch = arguments.get("branch")
            if not isinstance(branch, str) or not _BRANCH.fullmatch(branch):
                raise ValueError("branch must be workforce/<canonical UUID>")
            return self._execute(operation, ["checkout", "-b", branch])
        if operation == "git_checkout":
            branch = arguments.get("branch")
            if not isinstance(branch, str) or not (
                branch == self.base_branch or _BRANCH.fullmatch(branch)
            ):
                raise ValueError("branch must be the configured base or workforce/<canonical UUID>")
            return self._execute(operation, ["switch", branch])
        if operation == "git_stage":
            return self._stage_safe_changes()
        if operation == "git_commit":
            message = arguments.get("message")
            if (not isinstance(message, str) or not message.strip()
                    or any(char in message for char in "\n\r\0") or len(message.encode()) > 2000):
                raise ValueError("commit message must be one non-empty line no longer than 2000 bytes")
            return self._execute(operation, ["-c", "user.name=Workforce", "-c",
                                              "user.email=workforce@localhost", "commit", "--quiet",
                                              "-m", message])
        if operation == "git_diff":
            base = arguments.get("base")
            if not isinstance(base, str) or not _HASH.fullmatch(base):
                raise ValueError("base must be a full lowercase Git commit hash")
            return self._execute(operation, ["diff", "--cached", "--no-ext-diff", "--no-textconv",
                                              "--no-color", base, "--"])
        if operation == "pytest":
            target = self._safe_relative(arguments.get("target"), allow_dot=True)
            target_path = self.worktree if target == "." else self.worktree / target
            if not target_path.exists():
                raise FileNotFoundError(target)
            return self._execute(operation, [self.python, "-m", "pytest", "-q", "-p",
                                              "no:cacheprovider", target], cwd=self.worktree)
        if operation == "run_command":
            return self.run_command(root, arguments.get("argv"))
        raise ValueError("operation is not available in direct-worktree mode")

    def _stage_safe_changes(self) -> SandboxResult:
        status = self._execute(
            "git_status",
            ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        )
        if status.exit_code != 0 or status.stdout_truncated:
            return status
        candidates: list[str] = []
        excluded = 0
        for record in status.stdout.split(b"\0"):
            if not record:
                continue
            if len(record) < 4 or record[2:3] != b" ":
                return SandboxResult(
                    operation="git_stage", stdout=b"", stderr=b"Git status record was malformed",
                    exit_code=1, timed_out=False, stdout_truncated=False, stderr_truncated=False,
                    container_name="direct-host-worktree",
                )
            code, raw_path = record[:2], record[3:]
            if b"R" in code or b"C" in code:
                excluded += 1
                continue
            try:
                candidate = self._safe_relative(os.fsdecode(raw_path))
            except (ValueError, UnicodeDecodeError):
                excluded += 1
                continue
            candidates.append(candidate)
        if not candidates:
            return SandboxResult(
                operation="git_stage",
                stdout=f"No stageable changes; excluded {excluded} protected/unsupported paths.".encode(),
                stderr=b"", exit_code=0, timed_out=False, stdout_truncated=False,
                stderr_truncated=False, container_name="direct-host-worktree",
            )
        if len(candidates) > 1000:
            raise ValueError("too many changed paths for one direct staging operation")
        staged = self._execute("git_stage", ["add", "--all", "--", *candidates])
        if staged.exit_code == 0:
            staged = SandboxResult(
                operation=staged.operation,
                stdout=staged.stdout + f"\nExcluded {excluded} protected/unsupported paths.".encode(),
                stderr=staged.stderr,
                exit_code=staged.exit_code,
                timed_out=staged.timed_out,
                stdout_truncated=staged.stdout_truncated,
                stderr_truncated=staged.stderr_truncated,
                container_name=staged.container_name,
                cleanup_error=staged.cleanup_error,
            )
        return staged

    def run_command(self, workspace: Path, argv: object) -> SandboxResult:
        """Run an explicit user-authorized argv vector without a shell or custom cwd/env."""
        if workspace.resolve(strict=True) != self.worktree:
            raise PermissionError("terminal commands are limited to the authorized linked worktree")
        if not isinstance(argv, list) or not 1 <= len(argv) <= 64:
            raise ValueError("argv must contain between 1 and 64 strings")
        if any(not isinstance(item, str) or not item or "\0" in item for item in argv):
            raise ValueError("argv entries must be non-empty strings without NUL bytes")
        if sum(len(item.encode("utf-8")) for item in argv) > 32_000:
            raise ValueError("argv exceeds 32000 UTF-8 bytes")
        executable = Path(argv[0]).name.lower()
        if executable in {"sh", "bash", "zsh", "fish", "dash", "ksh", "csh", "tcsh"}:
            raise PermissionError("shell executables are disabled; pass a direct argv vector")
        command = list(argv)
        try:
            process = subprocess.Popen(
                command,
                cwd=self.worktree,
                env=self._environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                shell=False,
            )
            try:
                stdout, stderr = process.communicate(timeout=self.timeout)
                timed_out = False
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                stdout, stderr = process.communicate()
                timed_out = True
            return SandboxResult(
                operation="run_command",
                stdout=_redact_output(stdout)[:_MAX_OUTPUT],
                stderr=_redact_output(stderr)[:_MAX_OUTPUT],
                exit_code=process.returncode,
                timed_out=timed_out,
                stdout_truncated=len(stdout) > _MAX_OUTPUT,
                stderr_truncated=len(stderr) > _MAX_OUTPUT,
                container_name="direct-host-worktree",
            )
        except OSError as exc:
            return SandboxResult(
                operation="run_command",
                stdout=b"",
                stderr=f"{type(exc).__name__}: {exc}".encode("utf-8", "replace")[:_MAX_OUTPUT],
                exit_code=127,
                timed_out=False,
                stdout_truncated=False,
                stderr_truncated=False,
                container_name="direct-host-worktree",
            )


class DirectGitWorktrees:
    """Create task branches as linked worktrees in the configured source repository."""

    def __init__(self, repository: Path, worktree_root: Path, *, timeout: int = 120):
        self.repository = repository.expanduser().resolve(strict=True)
        self.worktree_root = worktree_root.expanduser().absolute()
        self.timeout = timeout
        self.run_root: Path | None = None
        self.workspace: Path | None = None
        self.executor: DirectHostExecutor | None = None
        self.default_branch = ""
        self.base_commit = ""
        self.source_changes_present = False
        self.sandbox = None

    def preflight(self) -> None:
        """Validate the source checkout before planning without creating a worktree."""
        if not self.repository.is_dir():
            raise DirectExecutionError("Configured project path is not a directory")
        root = Path(self._git(self.repository, "rev-parse", "--show-toplevel", timeout=self.timeout))
        if root.resolve(strict=True) != self.repository:
            raise DirectExecutionError("Direct worktree mode requires project_path to be the Git root")
        current_head = self._git(self.repository, "rev-parse", "--verify", "HEAD^{commit}",
                                 timeout=self.timeout)
        if self.base_commit and current_head != self.base_commit:
            raise DirectExecutionError("Source HEAD changed after direct-mode preflight; refusing stale task base")
        self.base_commit = current_head
        current_branch = self._git(self.repository, "branch", "--show-current", timeout=self.timeout)
        if not self.default_branch:
            self.default_branch = current_branch or self.base_commit
        self.source_changes_present = bool(self._git(
            self.repository, "status", "--porcelain=v1", "--untracked-files=no", timeout=self.timeout
        ))

    @staticmethod
    def _git(repository: Path, *arguments: str, timeout: int) -> str:
        result = subprocess.run(
            [shutil.which("git") or "git", "-c", "core.hooksPath=/dev/null",
             "-c", "core.attributesFile=/dev/null", "-c", "core.fsmonitor=false",
             "-C", str(repository), *arguments],
            cwd=repository,
            env={"PATH": os.defpath + ":/opt/homebrew/bin", "HOME": "/tmp",
                 "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                 "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
            shell=False,
        )
        if result.returncode:
            raise DirectExecutionError(result.stderr.decode("utf-8", "replace")[:2000]
                                        or f"git {arguments[0]} failed")
        return result.stdout.decode("utf-8", "strict").strip()

    def initialize(self) -> Path:
        if self.workspace is not None:
            return self.workspace
        self.preflight()
        self.worktree_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.stat(self.worktree_root, follow_symlinks=False)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
            raise PermissionError("Direct worktree root must be current-user owned and mode 0700")
        self.run_root = self.worktree_root / str(uuid.uuid4())
        self.run_root.mkdir(mode=0o700)
        self.workspace = self.run_root / "source"
        self._git(self.repository, "worktree", "add", "--detach", "--", str(self.workspace),
              self.base_commit, timeout=self.timeout)
        self.executor = DirectHostExecutor(self.repository, self.workspace,
                           base_branch=self.default_branch, timeout=self.timeout)
        return self.workspace

    def create(self, task_id: str, base: str | None = None) -> tuple[Path, str]:
        workspace = self.initialize()
        try:
            task_uuid = uuid.UUID(task_id)
        except (ValueError, AttributeError) as exc:
            raise ValueError("Task ID must be a canonical UUID") from exc
        if str(task_uuid) != task_id:
            raise ValueError("Task ID must be a canonical UUID")
        selected_base = base or self.default_branch
        status = self._run("git_status")
        current_branch = self._branch_current()
        expected_status = f"## {current_branch}" if current_branch else "## HEAD (no branch)"
        if status.exit_code != 0 or status.stdout.decode("utf-8", "replace").strip() != expected_status:
            raise PermissionError("Refusing to switch direct task worktree with uncommitted changes")
        if not current_branch and selected_base != self.default_branch:
            raise PermissionError("First direct task must branch from the captured source base")
        if current_branch:
            checked = self._run("git_checkout", branch=selected_base)
            if checked.exit_code != 0:
                raise DirectExecutionError(checked.stderr.decode("utf-8", "replace")[:2000])
        branch = f"workforce/{task_uuid}"
        created = self._run("git_branch", branch=branch)
        if created.exit_code != 0:
            raise DirectExecutionError(created.stderr.decode("utf-8", "replace")[:2000])
        return workspace, branch

    def _branch_current(self) -> str:
        return self._run("git_branch_current").stdout.decode("utf-8", "replace").strip()

    def _run(self, operation: str, **arguments: object) -> SandboxResult:
        if self.workspace is None or self.executor is None:
            raise RuntimeError("Direct linked worktree is not initialized")
        return self.executor.run(self.workspace, operation, **arguments)

    def status(self, worktree: Path) -> str:
        if self.workspace is None or worktree.resolve(strict=True) != self.workspace:
            raise PermissionError("Path is outside the direct task worktree")
        result = self._run("git_status")
        if result.exit_code != 0:
            raise DirectExecutionError(result.stderr.decode("utf-8", "replace")[:2000])
        return result.stdout.decode("utf-8", "replace").strip()


class DirectCheckoutBranches:
    """Use the configured repository checkout itself, creating a Workforce branch in place."""

    def __init__(self, repository: Path, *, create_branch: bool = False, timeout: int = 600):
        self.repository = repository.expanduser().resolve(strict=True)
        self.worktree_root = self.repository
        self.timeout = timeout
        self.run_root = self.repository
        self.workspace = self.repository
        self.default_branch = ""
        self.base_commit = ""
        self.source_changes_present = False
        self.create_branch_requested = create_branch
        self.branch_created = False
        self.sandbox = None
        self.executor: DirectHostExecutor | None = None

    def preflight(self) -> None:
        root = Path(DirectGitWorktrees._git(
            self.repository, "rev-parse", "--show-toplevel", timeout=self.timeout
        ))
        if root.resolve(strict=True) != self.repository:
            raise DirectExecutionError("Direct checkout mode requires project_path to be the Git root")
        self.base_commit = DirectGitWorktrees._git(
            self.repository, "rev-parse", "--verify", "HEAD^{commit}", timeout=self.timeout
        )
        self.default_branch = DirectGitWorktrees._git(
            self.repository, "branch", "--show-current", timeout=self.timeout
        ) or self.base_commit
        status = DirectGitWorktrees._git(
            self.repository, "status", "--porcelain=v1", "--untracked-files=no", timeout=self.timeout
        )
        self.source_changes_present = bool(status)
        self.executor = DirectHostExecutor(
            self.repository, self.repository, base_branch=self.default_branch, timeout=self.timeout
        )
        self.executor.allow_non_workforce_branch_commit = True
        self.executor.workflow_managed_commit = True

    def initialize(self) -> Path:
        if self.executor is None:
            self.preflight()
        return self.repository

    def create(self, task_id: str, base: str | None = None) -> tuple[Path, str]:
        if self.executor is None:
            self.preflight()
        try:
            task_uuid = uuid.UUID(task_id)
        except (ValueError, AttributeError) as exc:
            raise ValueError("Task ID must be a canonical UUID") from exc
        if str(task_uuid) != task_id:
            raise ValueError("Task ID must be a canonical UUID")
        head = DirectGitWorktrees._git(
            self.repository, "rev-parse", "--verify", "HEAD^{commit}", timeout=self.timeout
        )
        if head != self.base_commit:
            raise DirectExecutionError("Source HEAD changed after direct-checkout preflight")
        current_branch = DirectGitWorktrees._git(
            self.repository, "branch", "--show-current", timeout=self.timeout
        ) or self.base_commit
        if current_branch != self.default_branch:
            raise DirectExecutionError("Active branch changed after direct-checkout preflight")
        assert self.executor is not None
        if self.create_branch_requested:
            branch = f"workforce/{task_uuid}"
            created = self.executor.run(self.repository, "git_branch", branch=branch)
            if created.exit_code != 0 or created.timed_out:
                raise DirectExecutionError(created.stderr.decode("utf-8", "replace")[:2000]
                                           or "git checkout -b failed")
            self.branch_created = True
        else:
            branch = DirectGitWorktrees._git(
                self.repository, "branch", "--show-current", timeout=self.timeout
            ) or self.base_commit
        return self.repository, branch

    def status(self, worktree: Path) -> str:
        if worktree.resolve(strict=True) != self.repository or self.executor is None:
            raise PermissionError("Path is outside the configured direct-checkout repository")
        result = self.executor.run(self.repository, "git_status")
        if result.exit_code != 0 or result.timed_out:
            raise DirectExecutionError(result.stderr.decode("utf-8", "replace")[:2000])
        return result.stdout.decode("utf-8", "replace").strip()
