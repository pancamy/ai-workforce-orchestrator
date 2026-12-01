from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from workforce.core.config import WorkforceConfig
from workforce.execution.direct_executor import DirectHostExecutor
from workforce.execution.sandbox_workspace import SandboxWorkspace
from workforce.execution.tools import WorkspaceTools


class ProjectConnector:
    """Explicit repository connector; never discovers a target repository implicitly."""

    def __init__(self, config: WorkforceConfig, worktree_root: Path | None = None, *,
                 external_access_approval: Callable[[str, object], bool] | None = None):
        if config.project_path is None:
            raise ValueError("Set project_path explicitly before connecting a repository")
        self.config = config
        self.external_access_approval = external_access_approval
        self.repository = config.project_path.expanduser().resolve(strict=True)
        self.worktree_root = (worktree_root or config.state_dir / "worktrees").expanduser().resolve()
        self.sandbox = (SandboxWorkspace(config.sandbox_image, timeout=config.command_timeout_seconds)
                if config.sandbox_image else None)
        if not self.repository.is_dir() or not (self.repository / ".git").exists():
            raise ValueError("Configured project_path must be a Git repository")

    def tools_for(
        self,
        authorized_worktree: Path,
        *,
        sandbox: SandboxWorkspace | None = None,
        direct_executor: DirectHostExecutor | None = None,
    ) -> WorkspaceTools:
        root = authorized_worktree.resolve(strict=True)
        direct_checkout = direct_executor is not None and root == self.repository
        if not direct_checkout and (root == self.repository or self.worktree_root not in root.parents):
            raise PermissionError("Agents may access only authorized Workforce worktrees")
        if sandbox is not None and direct_executor is not None:
            raise ValueError("A task worktree cannot use sandbox and direct host execution simultaneously")
        selected_sandbox = sandbox if sandbox is not None else (None if direct_executor else self.sandbox)
        return WorkspaceTools(root, self.config, sandbox=selected_sandbox,
                              direct_executor=direct_executor,
                              external_access_approval=self.external_access_approval)