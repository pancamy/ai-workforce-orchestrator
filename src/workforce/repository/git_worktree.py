from __future__ import annotations

import base64
import json
import os
import stat
import uuid
from pathlib import Path

from workforce.core import isolation
from workforce.execution.sandbox_workspace import SandboxResult, SandboxWorkspace
from workforce.repository.project_publisher import ProjectBranchPublisher, ProjectPublishError
from workforce.repository.workspace_snapshot import snapshot_workspace


class GitWorktrees:
    """Manage task branches inside one private, sanitized sandbox workspace."""

    def __init__(self, repository: Path, worktree_root: Path, image: str | None,
                 timeout: int = 120):
        self.repository = repository.resolve(strict=True)
        self.worktree_root = worktree_root.expanduser().absolute()
        self.image = isolation.require_isolated_execution(image)
        self.sandbox = SandboxWorkspace(self.image, timeout=timeout)
        self.run_root: Path | None = None
        self.workspace: Path | None = None
        self.baseline_commit: str | None = None
        self.expected_source_head: str | None = None

    @staticmethod
    def _private_directory(path: Path, *, create: bool) -> None:
        if create:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.stat(path, follow_symlinks=False)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise PermissionError("Sandbox worktree directories must be current-user owned and mode 0700")

    def initialize(self, *, expected_source_head: str | None = None) -> Path:
        """Create a fresh private run directory, snapshot the source, and initialize task-local Git."""
        if self.workspace is not None:
            return self.workspace
        publisher = ProjectBranchPublisher(self.repository) if expected_source_head is not None else None
        if publisher is not None and publisher.capture_clean_head() != expected_source_head:
            raise ProjectPublishError("Source HEAD changed before the private snapshot was created")
        self.expected_source_head = expected_source_head
        self._private_directory(self.worktree_root, create=True)
        self.run_root = self.worktree_root / str(uuid.uuid4())
        self.run_root.mkdir(mode=0o700)
        self._private_directory(self.run_root, create=False)
        self.workspace = snapshot_workspace(self.repository, self.run_root, destination_name="source")
        ignore_file = self.workspace / ".gitignore"
        with ignore_file.open("a", encoding="utf-8") as stream:
            stream.write("\n# Workforce sandbox-generated runtime artifacts\n")
            stream.write("__pycache__/\n*.py[cod]\n.pytest_cache/\n")
        result = self._run("git_init")
        self._require_success(result)
        staged = self._run("git_stage", paths=["."])
        self._require_success(staged)
        baseline = self._run("git_commit", message="Workforce sanitized source snapshot")
        self._require_success(baseline)
        head = self._run("git_head")
        self._require_success(head)
        self.baseline_commit = head.stdout.decode("ascii", "strict").strip()
        if publisher is not None and publisher.capture_clean_head() != expected_source_head:
            raise ProjectPublishError("Source HEAD changed while the private snapshot was created")
        return self.workspace

    def export_diff(self) -> tuple[bytes, list[str]]:
        """Export the run-wide patch and NUL-delimited paths without output redaction loss."""
        if self.workspace is None or self.baseline_commit is None:
            raise RuntimeError("Private workspace baseline is not initialized")
        result = self._run("git_export_diff", base=self.baseline_commit)
        self._require_success(result)
        if result.stdout_truncated:
            raise RuntimeError("Sandboxed patch export exceeded the output limit")
        try:
            payload = json.loads(result.stdout.decode("utf-8", "strict"))
            if not isinstance(payload, dict) or set(payload) != {"patch", "paths"}:
                raise ValueError("unexpected export fields")
            patch = base64.b64decode(payload["patch"], validate=True)
            encoded_paths = base64.b64decode(payload["paths"], validate=True)
            if encoded_paths and not encoded_paths.endswith(b"\0"):
                raise ValueError("changed paths are not NUL terminated")
            paths = [value.decode("utf-8", "strict") for value in encoded_paths.split(b"\0") if value]
        except (ValueError, TypeError, UnicodeDecodeError) as exc:
            raise RuntimeError("Sandboxed patch export was malformed or altered") from exc
        if not patch or not paths:
            raise RuntimeError("No changes are available to publish")
        return patch, paths

    def publish_branch(self, branch: str) -> str:
        if self.expected_source_head is None:
            raise ProjectPublishError("Source publishing was not enabled before snapshot creation")
        patch, paths = self.export_diff()
        publisher = ProjectBranchPublisher(self.repository)
        published = publisher.publish(expected_head=self.expected_source_head, branch=branch,
                                      patch=patch, changed_paths=paths)
        return published.commit

    def create(self, task_id: str, base: str = "main") -> tuple[Path, str]:
        """Check out the last successful branch, then create a canonical UUID task branch."""
        workspace = self.initialize()
        try:
            task_uuid = uuid.UUID(task_id)
        except (ValueError, AttributeError) as exc:
            raise ValueError("Task ID must be a canonical UUID") from exc
        if str(task_uuid) != task_id:
            raise ValueError("Task ID must be a canonical UUID")
        branch = f"workforce/{task_uuid}"
        status = self._run("git_status")
        self._require_success(status)
        expected = f"## {self._branch_current()}"
        if status.stdout.decode("utf-8", "replace").strip() != expected:
            raise PermissionError("Refusing to switch branches with uncommitted task changes")
        checked_out = self._run("git_checkout", branch=base)
        self._require_success(checked_out)
        created = self._run("git_branch", branch=branch)
        self._require_success(created)
        return workspace, branch

    def status(self, worktree: Path) -> str:
        if self.workspace is None or worktree.resolve(strict=True) != self.workspace:
            raise PermissionError("Path is outside the private sandbox workspace")
        result = self._run("git_status")
        self._require_success(result)
        return result.stdout.decode("utf-8", "replace").strip()

    def _branch_current(self) -> str:
        result = self._run("git_branch_current")
        self._require_success(result)
        return result.stdout.decode("utf-8", "replace").strip()

    def _run(self, operation: str, **arguments) -> SandboxResult:
        workspace = self.workspace
        if workspace is None:
            raise RuntimeError("Private sandbox workspace has not been initialized")
        return self.sandbox.run(workspace, operation, **arguments)

    @staticmethod
    def _require_success(result: SandboxResult) -> None:
        if result.exit_code != 0 or result.timed_out or result.cleanup_error:
            detail = result.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(f"Sandbox {result.operation} failed: {detail or result.exit_code}")
