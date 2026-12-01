import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from workforce.core.config import WorkforceConfig
from workforce.core.employees import EMPLOYEES
from workforce.core.hardware import HardwareInfo, recommend_resources
from workforce.core.llm import (
    BudgetedModelProvider,
    BudgetExceededError,
    OllamaProvider,
    WorkflowBudget,
)
from workforce.core.schemas import Task, ToolResult
from workforce.execution.sandbox_workspace import SandboxResult
from workforce.orchestration.agent import EmployeeAgent
from workforce.orchestration.connector import ProjectConnector
from workforce.orchestration.director import Director
from workforce.orchestration.graph import WorkforceGraph
from workforce.persistence.database import Database


@pytest.fixture
def provider(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("WORKFORCE_OLLAMA_NUM_THREADS", "WORKFORCE_MAX_MODEL_CALLS",
                "WORKFORCE_MAX_REQUESTED_TOKENS"):
        monkeypatch.delenv(key, raising=False)
    client = Mock()
    client.chat.return_value = SimpleNamespace(message=SimpleNamespace(content='{"ok":true}'))
    monkeypatch.setattr("workforce.core.llm.ollama.Client", Mock(return_value=client))
    model = OllamaProvider("http://localhost", "test", context_tokens=256, output_tokens=10,
                           max_input_bytes=100, max_output_bytes=100)
    return model, client


@pytest.mark.parametrize(("memory", "cpus", "context", "threads"), [
    (None, None, 2048, 1), (0, 0, 2048, 1),
    (4 * 1024**3, 2, 2048, 2), (8 * 1024**3, 8, 4096, 4),
    (16 * 1024**3, 32, 8192, 4),
])
def test_hardware_recommendations(memory, cpus, context, threads):
    result = recommend_resources(HardwareInfo(memory, cpus))
    assert (result.context_tokens, result.num_threads) == (context, threads)


def test_defaults_and_explicit_settings(monkeypatch, tmp_path):
    monkeypatch.setattr("workforce.core.config.detect_hardware", lambda: HardwareInfo(None, None))
    assert WorkforceConfig().ollama_context_tokens == 2048
    explicit = WorkforceConfig(ollama_context_tokens=16384, ollama_output_tokens=4096,
                               ollama_num_threads=6, workflow_max_model_calls=7,
                               workflow_max_requested_tokens=50000)
    assert explicit.ollama_context_tokens == 16384
    path = tmp_path / "config.toml"
    explicit.save(path)
    assert WorkforceConfig.load(path) == explicit
    monkeypatch.setenv("WORKFORCE_MAX_MODEL_CALLS", "2")
    monkeypatch.setenv("WORKFORCE_MAX_REQUESTED_TOKENS", "1000")
    monkeypatch.setenv("WORKFORCE_OLLAMA_NUM_THREADS", "3")
    loaded = WorkforceConfig.load(path)
    assert (loaded.workflow_max_model_calls, loaded.workflow_max_requested_tokens,
            loaded.ollama_num_threads) == (2, 1000, 3)
    with pytest.raises(ValidationError):
        WorkforceConfig(ollama_context_tokens=256, ollama_output_tokens=256)


@pytest.mark.parametrize("kwargs", [
    {"workflow_max_model_calls": 0}, {"workflow_max_requested_tokens": 0},
    {"ollama_num_threads": 0}, {"ollama_num_threads": 257},
])
def test_invalid_config_limits(kwargs):
    with pytest.raises(ValidationError):
        WorkforceConfig(**kwargs)


@pytest.mark.parametrize("calls,tokens", [(0, 1), (1, 0), (-1, 1), (True, 1), (1, 1.5)])
def test_invalid_budget(calls, tokens):
    with pytest.raises(ValueError):
        WorkflowBudget(calls, tokens)


def test_call_limit_exact_boundary_and_fresh_run(provider):
    model, client = provider
    config = WorkforceConfig(workflow_max_model_calls=2, workflow_max_requested_tokens=532)
    run = model.for_run(config)
    assert run.complete("a", "b") == '{"ok":true}'
    assert run.complete("a", "b") == '{"ok":true}'
    assert (run.budget.snapshot().calls, run.budget.snapshot().requested_tokens) == (2, 532)
    with pytest.raises(BudgetExceededError, match="call budget"):
        run.complete("a", "b")
    assert client.chat.call_count == 2
    fresh = model.for_run(config)
    assert fresh.budget.snapshot().calls == 0
    fresh.complete("a", "b")
    assert client.chat.call_count == 3


def test_token_request_limit_preflight_and_mutable_limits(provider):
    model, client = provider
    run = BudgetedModelProvider(model, WorkflowBudget(10, 600))
    run.complete("a", "b")
    model.limits.ollama_output_tokens = 20
    run.complete("a", "b")
    assert run.budget.snapshot().requested_tokens == 266 + 276
    with pytest.raises(BudgetExceededError, match="token budget"):
        run.complete("a", "b")
    assert client.chat.call_count == 2
    assert client.chat.call_args.kwargs["options"]["num_predict"] == 20
    model.limits.ollama_output_tokens = 256
    with pytest.raises(ValidationError):
        run.complete("a", "b")
    assert client.chat.call_count == 2


def test_preflight_invalid_input_does_not_spend_but_failures_do(provider):
    model, client = provider
    run = BudgetedModelProvider(model, WorkflowBudget(2, 532))
    with pytest.raises(ValueError, match="input"):
        run.complete("é" * 51, "")
    assert run.budget.snapshot().calls == 0
    client.chat.side_effect = OSError("timeout")
    with pytest.raises(OSError):
        run.complete("a", "b")
    client.chat.side_effect = None
    client.chat.return_value.message.content = ""
    with pytest.raises(ValueError, match="empty output"):
        run.complete("a", "b")
    with pytest.raises(BudgetExceededError):
        run.complete("a", "b")
    assert client.chat.call_count == 2
    assert run.budget.snapshot().requested_tokens == 532


def test_configured_threads_sent_without_changing_token_request(provider):
    model, client = provider
    model.limits.ollama_num_threads = recommend_resources(HardwareInfo(None, 2)).num_threads
    run = BudgetedModelProvider(model, WorkflowBudget(1, 266))
    assert run.limits.ollama_max_input_bytes == 100
    run.limits.ollama_max_input_bytes = 999
    assert model.limits.ollama_max_input_bytes == 100
    run.complete("a", "b")
    assert client.chat.call_args.kwargs["options"] == {
        "temperature": 0.1, "num_ctx": 256, "num_predict": 10, "num_thread": 2,
    }


def test_concurrent_reservations_cannot_overspend(provider):
    model, client = provider
    run = BudgetedModelProvider(model, WorkflowBudget(5, 5 * 266))

    def attempt(_):
        try:
            run.complete("a", "b")
            return True
        except BudgetExceededError:
            return False

    with ThreadPoolExecutor(max_workers=20) as executor:
        results = list(executor.map(attempt, range(50)))
    assert sum(results) == 5
    assert client.chat.call_count == 5
    assert run.budget.snapshot().requested_tokens == 5 * 266


def test_unlimited_agent_can_complete_after_more_than_24_steps():
    model = Mock(spec=["complete"])
    model.complete.side_effect = [json.dumps({"tool": "list_files", "arguments": {"path": f"dir-{i}"}})
                                  for i in range(30)] + [
        json.dumps({"tool": "done", "summary": "Completed after inspection"})]
    tools = Mock()
    tools.dispatch.return_value = ToolResult(ok=True, output="evidence")
    result = EmployeeAgent(EMPLOYEES["software_architect"], model, tools, 0).execute(
        Task(title="Inspect", description="Inspect the workspace"))
    assert result.status == "completed"
    assert model.complete.call_count == 31
    assert len(result.actions) == 30
    assert "Step 31." in model.complete.call_args.args[1]


def test_unlimited_agent_remains_subject_to_workflow_budget(provider):
    model, client = provider
    model.limits.ollama_max_input_bytes = 24000
    client.chat.side_effect = [
        SimpleNamespace(message=SimpleNamespace(content=json.dumps({
            "tool": "list_files", "arguments": {"path": f"dir-{i}"}})))
        for i in range(3)
    ]
    run = BudgetedModelProvider(model, WorkflowBudget(3, 3 * 266))
    tools = Mock()
    tools.dispatch.return_value = ToolResult(ok=True, output="evidence")
    with pytest.raises(BudgetExceededError, match="call budget"):
        EmployeeAgent(EMPLOYEES["software_architect"], run, tools, 0).execute(
            Task(title="Inspect", description="Inspect the workspace"))
    assert client.chat.call_count == 3
    assert tools.dispatch.call_count == 3


def test_shared_wrapper_covers_planning_execution_and_review(provider, tmp_path, monkeypatch):
    model, client = provider
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (("init",), ("config", "user.name", "Test"),
                 ("config", "user.email", "test@example.invalid")):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (repo / "initial").write_text("initial")
    subprocess.run(["git", "-C", str(repo), "add", "initial"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial"],
                   check=True, capture_output=True)
    responses = [
        {"tasks": [{"title": "Note", "description": "Write a note", "role": "python_developer",
                    "depends_on": []}]},
        {"tool": "write_file", "arguments": {"path": "note.txt", "content": "ok"}, "summary": ""},
        {"tool": "done", "arguments": {}, "summary": "Created note"},
    ]
    client.chat.side_effect = [SimpleNamespace(message=SimpleNamespace(content=json.dumps(r)))
                               for r in responses]
    model.limits.ollama_max_input_bytes = 24000
    model.limits.ollama_max_output_bytes = 65536
    config = WorkforceConfig(project_path=repo, state_dir=tmp_path / "state", allow_git=True,
                             sandbox_image="sha256:" + "a" * 64,
                             allow_write=True, workflow_max_model_calls=3,
                             workflow_max_requested_tokens=3 * 266)
    state = {"branch": "main", "dirty": False}

    def fake_run_operation(workspace, image, operation, *, timeout=120, **arguments):
        assert image == config.sandbox_image
        if operation == "git_branch":
            state["branch"] = arguments["branch"]
        if operation == "git_stage":
            state["dirty"] = True
        if operation == "git_commit":
            state["dirty"] = False
        if operation == "git_init":
            state.update(branch="main", dirty=False)
        if operation == "git_checkout":
            state["branch"] = arguments["branch"]
        outputs = {
            "git_head": b"a" * 40,
            "git_branch_current": state["branch"].encode(),
            "git_status": (f"## {state['branch']}" + ("\nM note.txt" if state["dirty"] else "")).encode(),
            "git_diff": b"diff --git a/note.txt b/note.txt\n+ok\n",
            "pytest": b"1 passed",
        }
        return SandboxResult(operation, outputs.get(operation, b""), b"", 0, False, False,
                             False, "mock-container")

    monkeypatch.setattr("workforce.execution.sandbox_workspace.run_operation", fake_run_operation)
    monkeypatch.setattr("workforce.execution.sandbox_workspace.SandboxWorkspace.verify_runtime",
                        lambda self: {"git": "git version test", "python": "python3", "pytest": "available"})
    shared = model.for_run(config)
    database = Database(config.state_dir / "workforce.sqlite3")
    graph = WorkforceGraph(Director(shared), shared, ProjectConnector(config), database,
                           config.state_dir / "worktrees", max_steps=3, max_revisions=0)
    graph.invoke("Write a note")
    assert client.chat.call_count == 3
    assert shared.budget.snapshot().calls == 3
    assert database.list_tasks()[0].status == "failed"
    review = [m for m in database.messages(database.list_tasks()[0].id) if m.kind == "review_result"]
    assert "budget exhausted" in review[0].content