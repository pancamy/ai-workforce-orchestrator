import subprocess

import pytest
from typer.testing import CliRunner

from workforce import cli
from workforce.core.config import WorkforceConfig
from workforce.execution.tools import WorkspaceTools
from workforce.persistence.database import Database
from workforce.repository.git_worktree import GitWorktrees


def test_repository_commands_fail_closed_without_starting_process(tmp_path, monkeypatch):
    config = WorkforceConfig(allow_git=True, allow_tests=True)
    def forbidden(*args, **kwargs):
        pytest.fail("Unsafe subprocess must not execute")

    monkeypatch.setattr(subprocess, "run", forbidden)
    tools = WorkspaceTools(tmp_path, config)
    for name in ("run_tests", "git_status", "git_diff", "git_stage", "git_commit"):
        result = tools.dispatch(name, {"message": "test"})
        assert not result.ok
        assert "sandbox_image" in result.output
    with pytest.raises(PermissionError, match="sandbox_image"):
        GitWorktrees(tmp_path, tmp_path / "worktrees", None).create("task")


def test_graph_refuses_to_plan_without_validated_isolation(tmp_path):
    from workforce.orchestration.graph import WorkforceGraph

    class Director:
        def plan(self, objective):
            pytest.fail("Should not plan or touch repository")

    graph = WorkforceGraph(Director(), None, None, None, tmp_path, 1, 0)
    with pytest.raises(PermissionError, match="sandbox_image"):
        graph.invoke("objective")


def test_cli_sandbox_mode_requires_digest_image_before_acquiring_or_planning_run(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    config = WorkforceConfig(project_path=repo, state_dir=tmp_path / "state")
    db = Database(config.state_dir / "workforce.sqlite3")

    class Model:
        def available(self):
            return True, "ready"

        def for_run(self, config):
            return self

        def complete(self, system, prompt):
            pytest.fail("No inference should run")

    monkeypatch.setattr(cli, "services", lambda: (config, db, Model()))
    result = CliRunner().invoke(cli.app, ["run", "objective", "--sandbox"])
    assert result.exit_code != 0
    assert "sandbox_image" in result.output
    assert db.latest_run() is None
    assert not db.list_tasks()


def test_isolation_gate_accepts_only_digest_pinned_image(monkeypatch):
    from workforce.core.isolation import require_isolated_execution

    image = "sha256:" + "a" * 64
    assert require_isolated_execution(image) == image
    monkeypatch.setenv("WORKFORCE_SANDBOX_IMAGE", image)
    with pytest.raises(PermissionError, match="sandbox_image"):
        require_isolated_execution(None)
    for invalid in ("python:3.12", "repo:tag", "repo@sha256:" + "A" * 64):
        with pytest.raises(PermissionError, match="sandbox_image"):
            require_isolated_execution(invalid)


def test_sandbox_image_environment_is_loaded_and_validated(tmp_path, monkeypatch):
    image = "registry.example/python@sha256:" + "e" * 64
    monkeypatch.setenv("WORKFORCE_SANDBOX_IMAGE", image)
    assert WorkforceConfig.load(tmp_path / "absent.toml").sandbox_image == image
    monkeypatch.setenv("WORKFORCE_SANDBOX_IMAGE", "python:latest")
    with pytest.raises(ValueError, match="sandbox_image"):
        WorkforceConfig.load(tmp_path / "absent.toml")