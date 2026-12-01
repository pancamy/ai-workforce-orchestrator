"""Regression tests for the canonical workforce package layout."""

import importlib
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner


@pytest.mark.parametrize(
    "module_name",
    [
        "core.config", "core.hardware", "core.schemas", "core.employees", "core.llm",
        "core.isolation", "persistence.database", "persistence.checkpoints",
        "persistence.conversation", "execution.direct_executor", "execution.sandbox_lab",
        "execution.sandbox_workspace", "execution.tools", "repository.workspace_snapshot",
        "repository.git_worktree", "repository.project_publisher", "repository.investigation",
        "orchestration.agent", "orchestration.director", "orchestration.connector",
        "orchestration.graph", "training.model_training",
    ],
)
def test_canonical_modules_import(module_name):
    name = f"workforce.{module_name}"
    module = importlib.import_module(name)
    assert module.__name__ == name
    assert importlib.import_module(name) is module


def test_shared_module_and_class_identity():
    from workforce import cli
    from workforce.core import isolation
    from workforce.core.schemas import Task
    from workforce.execution import sandbox_lab, sandbox_workspace, tools
    from workforce.orchestration import agent, graph
    from workforce.persistence.database import Database
    from workforce.repository import git_worktree, workspace_snapshot

    assert cli.WorkforceGraph is graph.WorkforceGraph
    assert cli.Database is graph.Database is agent.Database is Database
    assert agent.Task is graph.Task is Task
    assert cli.isolation is graph.isolation is tools.isolation is git_worktree.isolation is isolation
    assert sandbox_lab.workspace_snapshot is workspace_snapshot
    assert tools.SandboxWorkspace is sandbox_workspace.SandboxWorkspace


def test_sandbox_runtime_uses_sibling_lab_module(monkeypatch):
    from workforce.execution import sandbox_lab, sandbox_workspace

    image = "sha256:" + "a" * 64
    calls = []

    def fake_run_python(source, selected_image, *, timeout):
        calls.append((source, selected_image, timeout))
        return SimpleNamespace(
            timed_out=False,
            exit_code=0,
            cleanup_error=None,
            stdout=b'{"uid":65534,"git":"git version 2.0","pytest":true}',
        )

    monkeypatch.setattr(sandbox_lab, "run_python", fake_run_python)
    result = sandbox_workspace.SandboxWorkspace(image, timeout=30).verify_runtime()
    assert result == {"git": "git version 2.0", "python": "python3", "pytest": "available"}
    assert len(calls) == 1
    assert calls[0][1:] == (image, 20.0)


def test_cli_entry_point_and_help():
    from workforce import cli

    project_file = Path(__file__).resolve().parents[1] / "pyproject.toml"
    with project_file.open("rb") as file:
        project = tomllib.load(file)
    assert project["project"]["scripts"]["workforce"] == "workforce.cli:app"
    result = CliRunner().invoke(cli.app, ["--help"])
    assert result.exit_code == 0, result.output
    assert "sandbox-check" in result.output