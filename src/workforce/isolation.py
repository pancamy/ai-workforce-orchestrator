"""Execution safety gate.

A Git worktree and a command allowlist are not sandboxes. There is deliberately
no configuration switch that bypasses this gate. A future backend must isolate
both Git (including hooks and filters) and repository code before enabling it.
"""


def require_isolated_execution() -> None:
    raise PermissionError(
        "Repository subprocess execution is disabled: a validated isolation backend is not available"
    )