"""Phase 2 runtime unit tests; no repository execution or isolation bypass."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from workforce.core.employees import EMPLOYEES
from workforce.core.llm import (
    BudgetedModelProvider,
    BudgetExceededError,
    OllamaProvider,
    WorkflowBudget,
    parse_json_response,
)
from workforce.core.schemas import Message, Task, ToolResult
from workforce.orchestration.agent import EmployeeAgent
from workforce.persistence.database import Database


@pytest.fixture
def provider(monkeypatch):
    client = Mock()
    client.chat.return_value = SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))
    factory = Mock(return_value=client)
    monkeypatch.setattr("workforce.core.llm.ollama.Client", factory)
    model = OllamaProvider(
        "http://localhost:11434", "coder:3b", timeout=0.25,
        context_tokens=256, output_tokens=16, max_input_bytes=8000,
        max_output_bytes=1000, num_threads=1,
    )
    return model, client, factory


def test_unavailable_model_server_and_exact_wrong_model(provider):
    model, client, _ = provider
    client.list.side_effect = httpx.ConnectError("connection refused")
    ready, detail = model.available()
    assert not ready and "connection refused" in detail
    client.list.side_effect = None
    client.list.return_value.models = [SimpleNamespace(model="coder:7b", name=None)]
    ready, detail = model.available()
    assert not ready and "coder:3b" in detail and "coder:7b" in detail
    client.chat.assert_not_called()


def test_transport_timeout_spends_request_budget_and_propagates(provider):
    model, client, factory = provider
    client.chat.side_effect = httpx.ReadTimeout("inference timed out")
    run = BudgetedModelProvider(model, WorkflowBudget(1, 272))
    factory.assert_called_once_with(host="http://127.0.0.1:11434", timeout=0.25,
                                    trust_env=False, follow_redirects=False)
    with pytest.raises(httpx.ReadTimeout, match="inference timed out"):
        run.complete("system", "prompt")
    assert (run.budget.snapshot().calls, run.budget.snapshot().requested_tokens) == (1, 272)
    with pytest.raises(BudgetExceededError, match="call budget"):
        run.complete("system", "prompt")
    client.chat.assert_called_once()


@pytest.mark.parametrize("text", ["{", '{"tool":', '{"tool": "done",}', '```json\n{}\n```'])
def test_malformed_model_json_is_rejected(text):
    with pytest.raises(ValueError, match="invalid JSON"):
        parse_json_response(text)


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_nonstandard_json_numeric_constants_are_rejected(constant):
    with pytest.raises(ValueError, match="invalid JSON"):
        parse_json_response('{"value": ' + constant + '}')


@pytest.mark.parametrize("text", ["[]", "null", '"text"', "1", "true"])
def test_json_must_be_an_object(text):
    with pytest.raises(TypeError, match="JSON object"):
        parse_json_response(text)


def test_call_and_token_budgets_are_shared_across_consumers(provider):
    model, client, _ = provider
    budget = WorkflowBudget(3, 544)
    planner = BudgetedModelProvider(model, budget)
    employee = BudgetedModelProvider(model, budget)
    assert planner.complete("plan", "task") == '{"ok": true}'
    assert employee.complete("execute", "task") == '{"ok": true}'
    with pytest.raises(BudgetExceededError, match="token budget"):
        planner.complete("review", "task")
    assert (budget.snapshot().calls, budget.snapshot().requested_tokens) == (2, 544)
    assert client.chat.call_count == 2


def test_preflight_failure_does_not_consume_request_budget(provider):
    model, client, _ = provider
    run = BudgetedModelProvider(model, WorkflowBudget(1, 272))
    with pytest.raises(ValueError, match="input"):
        run.complete("é" * 4001, "")
    assert run.budget.snapshot().calls == 0
    client.chat.assert_not_called()
    assert run.complete("ok", "ok") == '{"ok": true}'
    assert run.budget.snapshot().calls == 1


def test_employee_malformed_provider_output_consumes_budget_without_dispatch(provider):
    model, client, _ = provider
    client.chat.return_value.message.content = '{"tool": "done",'
    run = BudgetedModelProvider(model, WorkflowBudget(1, 272))
    tools = Mock()
    with pytest.raises(ValueError, match="invalid JSON"):
        EmployeeAgent(EMPLOYEES["qa_engineer"], run, tools, 2).execute(
            Task(title="Task", description="Task"))
    assert (run.budget.snapshot().calls, run.budget.snapshot().requested_tokens) == (1, 272)
    client.chat.assert_called_once()
    tools.dispatch.assert_not_called()


@pytest.mark.parametrize("role", list(EMPLOYEES))
def test_employee_cannot_dispatch_tools_outside_role_permissions(role):
    employee = EMPLOYEES[role]
    forbidden = next(tool for tool in ("write_file", "git_commit", "git_diff")
                     if tool not in employee.tools)
    model = Mock(spec=["complete"])
    model.complete.side_effect = [json.dumps({"tool": forbidden, "arguments": {}}),
                                  json.dumps({"tool": "done", "summary": "Blocked"})]
    tools = Mock()
    result = EmployeeAgent(employee, model, tools, 2).execute(
        Task(title="Permission check", description="Do not use forbidden tools"))
    assert result.status == "completed"
    assert result.actions[0]["tool"] == forbidden
    assert result.actions[0]["ok"] is False
    assert "not permitted" in result.actions[0]["output"]
    tools.dispatch.assert_not_called()


@pytest.mark.parametrize("role", list(EMPLOYEES))
def test_employee_denies_every_non_role_tool_and_internal_stage(role):
    employee = EMPLOYEES[role]
    candidates = {"read_file", "list_files", "write_file", "run_tests", "git_status",
                  "git_diff", "git_commit", "message", "git_stage", "unknown"}
    forbidden = sorted(candidates - set(employee.tools))
    model, tools = Mock(spec=["complete"]), Mock()
    model.complete.side_effect = [json.dumps({"tool": name, "arguments": {}})
                                  for name in forbidden]
    result = EmployeeAgent(employee, model, tools, len(forbidden)).execute(
        Task(title="Permission check", description="Reject disallowed tools"))
    assert result.status == "budget_exhausted"
    assert [action["tool"] for action in result.actions] == forbidden
    assert all(not action["ok"] for action in result.actions)
    tools.dispatch.assert_not_called()


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("timed out"), ValueError("bad output")])
def test_employee_model_failure_propagates_without_dispatch(failure):
    model, tools = Mock(spec=["complete"]), Mock()
    model.complete.side_effect = failure
    with pytest.raises(type(failure), match=str(failure)):
        EmployeeAgent(EMPLOYEES["python_developer"], model, tools, 3).execute(
            Task(title="Task", description="Task"))
    model.complete.assert_called_once()
    tools.dispatch.assert_not_called()


def test_employee_rejects_malformed_model_output_without_dispatch():
    model, tools = Mock(spec=["complete"]), Mock()
    model.complete.return_value = '{"tool": "write_file",'
    with pytest.raises(ValueError, match="invalid JSON"):
        EmployeeAgent(EMPLOYEES["python_developer"], model, tools, 3).execute(
            Task(title="Task", description="Task"))
    tools.dispatch.assert_not_called()


def test_step_budget_stops_even_when_employee_repeatedly_requests_denied_tool():
    model, tools = Mock(spec=["complete"]), Mock()
    model.complete.return_value = json.dumps({"tool": "write_file", "arguments": {}})
    result = EmployeeAgent(EMPLOYEES["qa_engineer"], model, tools, 3).execute(
        Task(title="Task", description="Task"))
    assert result.status == "budget_exhausted"
    assert len(result.actions) == model.complete.call_count == 3
    assert all(not action["ok"] for action in result.actions)
    tools.dispatch.assert_not_called()


def test_identical_successful_tool_loop_stops_without_a_global_step_cap():
    model, tools = Mock(spec=["complete"]), Mock()
    decision = json.dumps({"tool": "list_files", "arguments": {}})
    model.complete.return_value = decision
    tools.dispatch.return_value = ToolResult(ok=True, output="calculator.py\ntest_calculator.py")

    result = EmployeeAgent(EMPLOYEES["software_architect"], model, tools, 0).execute(
        Task(title="Inspect", description="Inspect calculator files"))

    assert result.status == "incomplete"
    assert model.complete.call_count == 3
    assert tools.dispatch.call_count == 1
    assert result.actions[0]["ok"] is True
    assert all(not action["ok"] for action in result.actions[1:])
    assert "repeated an identical tool request twice" in result.summary


def test_loop_guard_allows_different_tool_actions_and_completion():
    model, tools = Mock(spec=["complete"]), Mock()
    model.complete.side_effect = [
        json.dumps({"tool": "list_files", "arguments": {}}),
        json.dumps({"tool": "list_files", "arguments": {}}),
        json.dumps({"tool": "read_file", "arguments": {"path": "calculator.py"}}),
        json.dumps({"tool": "done", "summary": "Inspected calculator.py; implementation defect found."}),
    ]
    tools.dispatch.return_value = ToolResult(ok=True, output="calculator.py")
    result = EmployeeAgent(EMPLOYEES["software_architect"], model, tools, 0).execute(
        Task(title="Inspect", description="Inspect calculator files"))
    assert result.status == "completed"
    assert model.complete.call_count == 4
    assert tools.dispatch.call_count == 2
    assert [action["tool"] for action in result.actions] == ["list_files", "list_files", "read_file"]
    assert [action["ok"] for action in result.actions] == [True, False, True]


def test_loop_guard_allows_progress_after_blocking_repeated_tool():
    model, tools = Mock(spec=["complete"]), Mock()
    model.complete.side_effect = [
        json.dumps({"tool": "list_files", "arguments": {"path": "."}}),
        json.dumps({"tool": "list_files", "arguments": {"path": "."}}),
        json.dumps({"tool": "read_file", "arguments": {"path": "calculator.py"}}),
        json.dumps({"tool": "read_file", "arguments": {"path": "calculator.py"}}),
        json.dumps({"tool": "write_file", "arguments": {"path": "calculator.py", "content": "def add(a, b): return a + b\n"}}),
        json.dumps({"tool": "read_file", "arguments": {"path": "calculator.py"}}),
        json.dumps({"tool": "done", "summary": "Updated calculator.py after inspecting it."}),
    ]
    tools.dispatch.side_effect = [
        ToolResult(ok=True, output="calculator.py"),
        ToolResult(ok=True, output="def add(a, b): return a - b\n"),
        ToolResult(ok=True, output="Wrote calculator.py", metadata={"changed": True}),
        ToolResult(ok=True, output="def add(a, b): return a + b\n"),
    ]
    result = EmployeeAgent(EMPLOYEES["python_developer"], model, tools, 0).execute(
        Task(title="Fix addition", description="Fix calculator.py addition"))
    assert result.status == "completed"
    assert tools.dispatch.call_count == 3
    assert [action["ok"] for action in result.actions] == [True, False, True, True]
    assert result.files_changed == ["calculator.py"]


def test_noop_write_does_not_count_as_a_workspace_change(tmp_path):
    from workforce.core.config import WorkforceConfig
    from workforce.execution.tools import WorkspaceTools

    root = tmp_path / "repo"
    root.mkdir()
    (root / "calculator.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    tools = WorkspaceTools(root, WorkforceConfig(allow_write=True), writable=True)
    result = tools.dispatch("write_file", {
        "path": "calculator.py", "content": "def add(a, b): return a + b\n"})
    assert result.ok
    assert result.metadata == {"changed": False}
    assert "no changes" in result.output


def test_identical_failed_tool_request_is_guarded_without_budget_spin():
    model, tools = Mock(spec=["complete"]), Mock(spec=["dispatch"])
    model.complete.return_value = json.dumps({
        "tool": "read_file", "arguments": {"path": "nonexistent/path.py"}})
    tools.dispatch.return_value = ToolResult(ok=False, output="FileNotFoundError: no such file")
    result = EmployeeAgent(EMPLOYEES["python_developer"], model, tools, 0).execute(
        Task(title="Fix", description="Fix addition in calculator.py"))
    assert result.status == "incomplete"
    assert model.complete.call_count == 3
    assert tools.dispatch.call_count == 1
    assert "same error" in result.actions[1]["output"]


def test_read_write_newline_cycle_stops_and_hands_real_change_to_review():
    model, tools = Mock(spec=["complete"]), Mock(spec=["dispatch"])
    model.complete.side_effect = [
        json.dumps({"tool": "read_file", "arguments": {"path": "calculator.py"}}),
        json.dumps({"tool": "read_file", "arguments": {"path": "calculator.py"}}),
        json.dumps({"tool": "write_file", "arguments": {
            "path": "calculator.py", "content": "def add(a, b): return a + b\n"}}),
        json.dumps({"tool": "read_file", "arguments": {"path": "calculator.py"}}),
        json.dumps({"tool": "write_file", "arguments": {
            "path": "calculator.py", "content": "def add(a, b): return a + b"}}),
        json.dumps({"tool": "read_file", "arguments": {"path": "calculator.py"}}),
        json.dumps({"tool": "read_file", "arguments": {"path": "calculator.py"}}),
    ]
    tools.dispatch.side_effect = [
        ToolResult(ok=True, output="def add(a, b): return a - b\n"),
        ToolResult(ok=True, output="Wrote calculator.py", metadata={"changed": True}),
        ToolResult(ok=True, output="def add(a, b): return a + b\n"),
        ToolResult(ok=True, output="Wrote calculator.py", metadata={"changed": True}),
    ]

    result = EmployeeAgent(EMPLOYEES["python_developer"], model, tools, 0).execute(
        Task(title="Fix addition", description="Fix addition in calculator.py"))

    assert result.status == "completed"
    assert result.files_changed == ["calculator.py"]
    assert tools.dispatch.call_count == 2
    assert model.complete.call_count == 3
    assert "The workflow must verify it" in result.summary


def test_message_persistence_and_prompt_are_bounded(tmp_path):
    database = Database(tmp_path / "state.sqlite")
    task = Task(title="é" * 5000, description="😀" * 10000)
    database.save_task(task)
    for index in range(8):
        database.add_message(Message(task_id=task.id, sender="director", recipient="qa_engineer",
                                     content=f"notice-{index}"))
    model, tools = Mock(), Mock()
    model.limits = SimpleNamespace(ollama_max_input_bytes=8000)
    model.complete.side_effect = [
        json.dumps({"tool": "message", "arguments": {"recipient": "python_developer",
                                                        "content": "é" * 5000}}),
        json.dumps({"tool": "done", "summary": "Message sent"}),
    ]
    result = EmployeeAgent(EMPLOYEES["qa_engineer"], model, tools, 2, database).execute(
        task, "😀" * 10000)
    assert result.status == "completed" and result.actions[0]["ok"]
    message = database.messages_for_recipient(task.id, "python_developer")[-1]
    assert len(message.content) == 2000  # Retrieval applies a stricter bound than storage.
    assert len(database.messages(task.id)[-1].content) == 4000
    prompt = model.complete.call_args_list[0].args[1]
    assert len((EMPLOYEES["qa_engineer"].instructions + prompt).encode("utf-8")) <= 8000
    assert "notice-7" in prompt and "notice-0" not in prompt
    tools.dispatch.assert_not_called()


def test_invalid_message_recipient_or_empty_content_is_not_persisted(tmp_path):
    database = Database(tmp_path / "state.sqlite")
    task = Task(title="Task", description="Task")
    database.save_task(task)
    model, tools = Mock(spec=["complete"]), Mock()
    model.complete.side_effect = [
        json.dumps({"tool": "message", "arguments": {"recipient": "outsider", "content": "Hi"}}),
        json.dumps({"tool": "message", "arguments": {"recipient": "qa_engineer", "content": " "}}),
        json.dumps({"tool": "done", "summary": "Messages rejected"}),
    ]
    result = EmployeeAgent(EMPLOYEES["python_developer"], model, tools, 3, database).execute(task)
    assert len(result.actions) == 2 and all(not action["ok"] for action in result.actions)
    assert database.messages(task.id) == []
    tools.dispatch.assert_not_called()