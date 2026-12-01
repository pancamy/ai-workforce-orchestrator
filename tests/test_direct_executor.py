from __future__ import annotations

import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from workforce.core.config import WorkforceConfig
from workforce.core.employees import EMPLOYEES
from workforce.core.schemas import Task
from workforce.execution.direct_executor import (
    DirectCheckoutBranches,
    DirectGitWorktrees,
    DirectHostExecutor,
)
from workforce.execution.tools import WorkspaceTools
from workforce.orchestration.agent import EmployeeAgent
from workforce.orchestration.graph import WorkforceGraph


def git(repository: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )
    return result.stdout.strip()


def create_repository(path: Path) -> str:
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "Workforce Test")
    git(path, "config", "user.email", "test@example.invalid")
    (path / "app.py").write_text("def answer(): return 42\n", encoding="utf-8")
    git(path, "add", "app.py")
    git(path, "commit", "-q", "-m", "initial")
    return git(path, "rev-parse", "HEAD")


def test_direct_mode_uses_linked_worktree_branch_not_source_checkout(tmp_path):
    repository = tmp_path / "repo"
    base_commit = create_repository(repository)
    manager = DirectGitWorktrees(repository, tmp_path / "state" / "worktrees")
    manager.preflight()
    workspace = manager.initialize()

    worktree, branch = manager.create(str(uuid.uuid4()))

    assert worktree == workspace
    assert branch.startswith("workforce/")
    assert git(repository, "branch", "--show-current") == "main"
    assert git(repository, "rev-parse", "HEAD") == base_commit
    assert git(worktree, "branch", "--show-current") == branch
    assert git(repository, "branch", "--list", branch).endswith(branch)


def test_direct_host_git_and_pytest_work_only_inside_authorized_branch(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    worktree_root = tmp_path / "state" / "worktrees"
    manager = DirectGitWorktrees(repository, worktree_root)
    workspace = manager.initialize()
    workspace, branch = manager.create(str(uuid.uuid4()))
    executor = manager.executor
    assert executor is not None
    executor.python = sys.executable

    (workspace / "test_app.py").write_text(
        "from app import answer\ndef test_answer():\n    assert answer() == 42\n", encoding="utf-8")
    config = WorkforceConfig(allow_read=True, allow_write=True, allow_git=True, allow_tests=True)
    tools = WorkspaceTools(
        workspace, config, direct_executor=executor,
        external_access_approval=lambda action, _details: action == "host_tests",
    )

    qa = tools.dispatch("run_tests", {"path": "test_app.py"})
    staged = tools.dispatch("git_stage", {})
    committed = tools.dispatch("git_commit", {"message": "Add direct-worktree smoke test"})

    assert qa.ok, qa.output
    assert "1 passed" in qa.output
    assert staged.ok, staged.output
    assert committed.ok, committed.output
    assert git(workspace, "branch", "--show-current") == branch
    assert git(repository, "status", "--porcelain") == ""
    assert not (repository / "test_app.py").exists()


def test_direct_mode_excludes_tracked_source_changes_and_leaves_them_untouched(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    (repository / "app.py").write_text("modified\n", encoding="utf-8")

    manager = DirectGitWorktrees(repository, tmp_path / "state" / "worktrees")
    manager.preflight()
    workspace = manager.initialize()
    _, branch = manager.create(str(uuid.uuid4()))

    assert manager.source_changes_present is True
    assert git(workspace, "branch", "--show-current") == branch
    assert (workspace / "app.py").read_text(encoding="utf-8") == "def answer(): return 42\n"
    assert (repository / "app.py").read_text(encoding="utf-8") == "modified\n"
    assert "M app.py" in git(repository, "status", "--short")


def test_direct_checkout_mode_creates_branch_in_configured_repo_and_preserves_user_files(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    (repository / "data").mkdir()
    database_file = repository / "data" / "market_prediction.db"
    database_file.write_bytes(b"user database before")
    (repository / "command_outputs").mkdir()
    output_file = repository / "command_outputs" / "prior.txt"
    output_file.write_text("user output before", encoding="utf-8")
    manager = DirectCheckoutBranches(repository, create_branch=True)
    manager.preflight()
    repo_path, branch = manager.create(str(uuid.uuid4()))
    assert repo_path == repository
    assert git(repository, "branch", "--show-current") == branch
    worktree_entries = git(repository, "worktree", "list", "--porcelain").splitlines()
    assert sum(line.startswith("worktree ") for line in worktree_entries) == 1

    (repository / "src_change.py").write_text("source change\n", encoding="utf-8")
    assert manager.executor is not None
    staged = manager.executor.run(repository, "git_stage", paths=["."])
    staged_diff = manager.executor.run(
        repository, "git_diff", base=git(repository, "rev-parse", "HEAD")
    )

    assert staged.exit_code == 0
    assert b"src_change.py" in staged_diff.stdout
    assert b"market_prediction.db" not in staged_diff.stdout
    assert b"prior.txt" not in staged_diff.stdout
    assert database_file.read_bytes() == b"user database before"
    assert output_file.read_text(encoding="utf-8") == "user output before"
    assert "?? data/" in git(repository, "status", "--short")
    assert "?? command_outputs/" in git(repository, "status", "--short")


@pytest.mark.parametrize("objective", [
    "Perbaiki prediksi saham tanpa membuat branch baru",
    "Fix model activation and stay on the current branch",
])
def test_direct_checkout_stays_on_current_branch_unless_task_explicitly_requests_branch(objective):
    from workforce.orchestration.graph import WorkforceGraph

    assert WorkforceGraph._objective_requests_new_branch(objective) is False


@pytest.mark.parametrize("objective", [
    "Buat branch baru untuk memperbaiki promosi model",
    "Create a new branch for the fix",
    "Jalankan git checkout -b untuk tugas ini",
])
def test_direct_checkout_branch_requires_explicit_request(objective):
    from workforce.orchestration.graph import WorkforceGraph

    assert WorkforceGraph._objective_requests_new_branch(objective) is True


@pytest.mark.parametrize("objective", [
    "Perbaiki jalur prediksi BBCA",
    "Investigate why candidate models stay validated",
    "Jangan buat branch baru; tetap di branch aktif",
])
def test_direct_checkout_does_not_create_new_branch_without_explicit_request(objective):
    assert WorkforceGraph._objective_requests_new_branch(objective) is False


@pytest.mark.parametrize("objective", [
    "Buat branch baru untuk perbaikan ini",
    "Create a new branch for the fix",
    "Use git checkout -b for this task",
])
def test_direct_checkout_creates_new_branch_only_on_explicit_request(objective):
    assert WorkforceGraph._objective_requests_new_branch(objective) is True


def test_direct_checkout_stage_hides_protected_data_from_agent_and_commit(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    (repository / "data").mkdir()
    db_file = repository / "data" / "cache.sqlite3"
    db_file.write_bytes(b"baseline")
    git(repository, "add", "data/cache.sqlite3")
    git(repository, "commit", "-q", "-m", "track fixture database")
    manager = DirectCheckoutBranches(repository)
    manager.preflight()
    _, branch = manager.create(str(uuid.uuid4()))
    assert manager.executor is not None
    (repository / "src_change.py").write_text("new source\n", encoding="utf-8")
    db_file.write_bytes(b"local user state")
    (repository / "command_outputs").mkdir()
    (repository / "command_outputs" / "prior.txt").write_text("prior output", encoding="utf-8")

    staged = manager.executor.run(repository, "git_stage", paths=["."])
    status = manager.executor.run(repository, "git_status")
    diff = manager.executor.run(repository, "git_diff", base=git(repository, "rev-parse", "HEAD"))

    assert staged.exit_code == status.exit_code == diff.exit_code == 0
    assert git(repository, "branch", "--show-current") == branch
    assert "data/cache.sqlite3" not in status.stdout.decode()
    assert "command_outputs" not in status.stdout.decode()
    assert b"src_change.py" in diff.stdout
    assert b"cache.sqlite3" not in diff.stdout
    assert b"prior.txt" not in diff.stdout
    assert db_file.read_bytes() == b"local user state"


def test_direct_executor_rejects_arbitrary_and_unsafe_operations(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    manager = DirectGitWorktrees(repository, tmp_path / "state" / "worktrees")
    workspace = manager.initialize()
    executor = manager.executor
    assert executor is not None

    for operation, arguments in (
        ("shell", {"command": "touch /tmp/not-allowed"}),
        ("pytest", {"target": "../outside.py"}),
        ("git_branch", {"branch": "main;touch-pwned"}),
    ):
        try:
            executor.run(workspace, operation, **arguments)
        except (ValueError, PermissionError):
            pass
        else:
            raise AssertionError(f"unsafe direct operation was accepted: {operation}")


def test_direct_terminal_uses_argv_cwd_minimal_env_and_redacts_output(tmp_path, monkeypatch):
    repository = tmp_path / "repo"
    create_repository(repository)
    workspace = DirectGitWorktrees(repository, tmp_path / "state" / "worktrees").initialize()
    executor = DirectHostExecutor(repository, workspace, base_branch="main")
    monkeypatch.setenv("WORKFORCE_TEST_SECRET", "must-not-be-inherited")

    result = executor.run_command(workspace, [
        sys.executable,
        "-c",
        (
            "import os; print(os.getcwd()); "
            "print(os.getenv('WORKFORCE_TEST_SECRET', 'absent')); "
            "print('API_TOKEN=example-secret')"
        ),
    ])

    output = result.stdout.decode()
    assert result.exit_code == 0
    assert str(workspace) in output
    assert "absent" in output
    assert "must-not-be-inherited" not in output
    assert "API_TOKEN=[REDACTED]" in output
    with pytest.raises(PermissionError, match="shell executables"):
        executor.run_command(workspace, ["sh", "-c", "echo unsafe"])


def test_direct_terminal_imports_python_module_from_linked_worktree(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    (repository / "src").mkdir()
    (repository / "src" / "direct_probe.py").write_text("VALUE = 'source'\n", encoding="utf-8")
    git(repository, "add", "src/direct_probe.py")
    git(repository, "commit", "-q", "-m", "add direct probe")
    manager = DirectGitWorktrees(repository, tmp_path / "state" / "worktrees")
    workspace = manager.initialize()
    _, branch = manager.create(str(uuid.uuid4()))
    executor = manager.executor
    assert executor is not None
    (workspace / "src" / "direct_probe.py").write_text("VALUE = 'linked-worktree'\n", encoding="utf-8")

    result = executor.run_command(workspace, [
        sys.executable, "-c", "import direct_probe; print(direct_probe.VALUE)",
    ])

    assert result.exit_code == 0
    assert result.stdout.decode().strip() == "linked-worktree"
    assert git(repository, "branch", "--show-current") == "main"
    assert git(repository, "show", f"{branch}:src/direct_probe.py") == "VALUE = 'source'"


def test_direct_auto_stage_excludes_database_and_still_stages_source_files(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    (repository / "state.sqlite3").write_bytes(b"committed database placeholder")
    git(repository, "add", "state.sqlite3")
    git(repository, "commit", "-q", "-m", "track test database placeholder")
    manager = DirectGitWorktrees(repository, tmp_path / "state" / "worktrees")
    workspace = manager.initialize()
    workspace, _ = manager.create(str(uuid.uuid4()))
    executor = manager.executor
    assert executor is not None
    original_database = (workspace / "state.sqlite3").read_bytes()
    (workspace / "app.py").write_text("def answer(): return 43\n", encoding="utf-8")
    (workspace / "state.sqlite3").write_bytes(b"modified database placeholder")

    staged = executor.run(workspace, "git_stage", paths=["."])
    head = executor.run(workspace, "git_head")
    diff = executor.run(workspace, "git_diff", base=head.stdout.decode().strip())
    status = executor.run(workspace, "git_status")

    assert staged.exit_code == diff.exit_code == status.exit_code == 0
    assert b"app.py" in diff.stdout
    assert b"state.sqlite3" not in diff.stdout
    assert b"state.sqlite3" not in status.stdout
    assert (workspace / "state.sqlite3").read_bytes() != original_database
    assert (repository / "state.sqlite3").read_bytes() == original_database


def test_employee_can_execute_argv_command_only_with_direct_executor(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    manager = DirectGitWorktrees(repository, tmp_path / "state" / "worktrees")
    workspace = manager.initialize()
    workspace, _ = manager.create(str(uuid.uuid4()))
    assert manager.executor is not None
    config = WorkforceConfig(allow_read=True, allow_write=True, allow_git=True, allow_tests=True)
    tools = WorkspaceTools(
        workspace, config, direct_executor=manager.executor,
        external_access_approval=lambda action, _details: action == "host_command",
    )

    class Model:
        def __init__(self):
            self.calls = 0
            self.prompts = []

        def complete(self, system, prompt):
            self.calls += 1
            self.prompts.append(prompt)
            if self.calls == 1:
                assert "run_command:" in prompt
                return json.dumps({"tool": "run_command", "arguments": {
                    "argv": [sys.executable, "-c", "print('direct-ok')"]}})
            return '{"tool":"done","arguments":{},"summary":"Host command returned direct-ok."}'

    model = Model()
    result = EmployeeAgent(EMPLOYEES["java_developer"], model, tools, 3).execute(
        Task(title="Check direct mode", description="Run a harmless Python command.")
    )

    assert result.status == "completed"
    assert result.actions[0]["tool"] == "run_command"
    assert result.actions[0]["ok"] is True
    assert "direct-ok" in result.actions[0]["output"]
    assert "language and framework explicitly requested" in model.prompts[0]
    assert "dotnet new" in model.prompts[0]
    assert "Spring Initializr" in model.prompts[0]


def test_direct_search_code_finds_real_nested_module_without_external_cli(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    manager = DirectGitWorktrees(repository, tmp_path / "state" / "worktrees")
    workspace = manager.initialize()
    workspace, _ = manager.create(str(uuid.uuid4()))
    assert manager.executor is not None
    target = workspace / "src" / "trading_engine" / "models" / "registry.py"
    target.parent.mkdir(parents=True)
    target.write_text("class ModelRegistry:\n    def promote(self):\n        return False\n", encoding="utf-8")
    tools = WorkspaceTools(
        workspace,
        WorkforceConfig(allow_read=True),
        direct_executor=manager.executor,
    )

    result = tools.dispatch("search_code", {"query": "class ModelRegistry", "path": "src"})

    assert result.ok
    assert "src/trading_engine/models/registry.py:1:class ModelRegistry" in result.output
    fallback = tools.dispatch("search_code", {"path": "src/trading_engine/models"})
    assert fallback.ok
    assert "src/trading_engine/models/registry.py" in fallback.output
    assert "No literal query was provided" in fallback.output


def test_direct_root_listing_returns_exact_nested_source_paths(tmp_path):
    repository = tmp_path / "repo"
    create_repository(repository)
    manager = DirectGitWorktrees(repository, tmp_path / "state" / "worktrees")
    workspace = manager.initialize()
    _, _ = manager.create(str(uuid.uuid4()))
    nested = workspace / "src" / "trading_engine" / "models"
    nested.mkdir(parents=True)
    (nested / "registry.py").write_text("class ModelRegistry: pass\n", encoding="utf-8")
    tools = WorkspaceTools(
        workspace, WorkforceConfig(allow_read=True), direct_executor=manager.executor
    )

    result = tools.dispatch("list_files", {"path": "."})

    assert result.ok
    assert "src" in result.output.splitlines()
    assert "src/trading_engine/models/registry.py" not in result.output
    nested_result = tools.dispatch("list_files", {"path": "src/trading_engine/models"})
    assert nested_result.ok
    assert "src/trading_engine/models/registry.py" in nested_result.output
