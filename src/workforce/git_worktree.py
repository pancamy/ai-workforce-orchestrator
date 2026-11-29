from __future__ import annotations

import subprocess
from pathlib import Path

from workforce import isolation


class GitWorktrees:
    """Create isolated task worktrees; never merge or delete without human action."""

    def __init__(self, repository: Path, worktree_root: Path):
        self.repository = repository.resolve(strict=True)
        self.worktree_root = worktree_root.expanduser().resolve()

    def create(self, task_id: str, base: str = "HEAD") -> tuple[Path, str]:
        isolation.require_isolated_execution()
        branch = "workforce/" + task_id.replace("-", "")[:16]
        target = self.worktree_root / task_id
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise FileExistsError(f"Worktree path already exists: {target}")
        subprocess.run(["git", "-C", str(self.repository), "worktree", "add", "-b", branch,
                        str(target), base], check=True, capture_output=True, text=True, timeout=60)
        return target, branch

    def status(self, worktree: Path) -> str:
        isolation.require_isolated_execution()
        target = worktree.resolve(strict=True)
        if self.worktree_root not in target.parents:
            raise PermissionError("Path is outside the workforce worktree root")
        result = subprocess.run(["git", "-C", str(target), "status", "--short"], check=True,
                                capture_output=True, text=True, timeout=30)
        return result.stdout.strip()
