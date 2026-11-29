import subprocess

import pytest
from typer.testing import CliRunner

from workforce import cli
from workforce.config import WorkforceConfig
from workforce.database import Database
from workforce.git_worktree import GitWorktrees
from workforce.tools import WorkspaceTools


def test_repository_commands_fail_closed_without_starting_process(tmp_path, monkeypatch):
    config = WorkforceConfig(allow_git=True, allow_tests=True)
    def forbidden(*args, **kwargs):
        pytest.fail("Unsafe subprocess must not execute")

    monkeypatch.setattr(subprocess, "run", forbidden)
    tools = WorkspaceTools(tmp_path, config)
    for name in ("run_tests", "git_status", "git_diff", "git_stage", "git_commit"):
        result = tools.dispatch(name, {"message": "test"})
        assert not result.ok
        assert "isolation" in result.output
    with pytest.raises(PermissionError, match="isolation"):
        GitWorktrees(tmp_path, tmp_path / "worktrees").create("task")


def test_graph_refuses_to_plan_without_validated_isolation(tmp_path):
    from workforce.graph import WorkforceGraph

    class Director:
        def plan(self, objective):
            pytest.fail("Should not plan or touch repository")

    graph = WorkforceGraph(Director(), None, None, None, tmp_path, 1, 0)
    with pytest.raises(PermissionError, match="isolation"):
        graph.invoke("objective")


def test_cli_records_failed_run_when_isolation_unavailable(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    config = WorkforceConfig(project_path=repo, state_dir=tmp_path / "state", allow_git=True)
    db = Database(config.state_dir / "workforce.sqlite3")

    class Model:
        def available(self):
            return True, "ready"

        def for_run(self, config):
            return self

        def complete(self, system, prompt):
            pytest.fail("No inference should run")

    monkeypatch.setattr(cli, "services", lambda: (config, db, Model()))
    result = CliRunner().invoke(cli.app, ["run", "objective"])
    assert result.exit_code != 0
    assert "isolation" in result.output
    assert db.latest_run().status == "failed"
    assert not db.list_tasks()