import json

from workforce.agent import EmployeeAgent
from workforce.config import WorkforceConfig
from workforce.database import Database
from workforce.employees import EMPLOYEES
from workforce.schemas import Task
from workforce.tools import WorkspaceTools


class ScriptedModel:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.prompts = []

    def complete(self, system, prompt):
        self.prompts.append(prompt)
        return json.dumps(next(self.responses))


def test_agent_executes_scoped_tools_and_returns_evidence(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    model = ScriptedModel([
        {"tool": "write_file", "arguments": {"path": "hello.py", "content": "print('hello')\n"}, "summary": ""},
        {"tool": "done", "arguments": {}, "summary": "Created hello.py"},
    ])
    tools = WorkspaceTools(root, WorkforceConfig(allow_write=True), writable=True)
    result = EmployeeAgent(EMPLOYEES["python_developer"], model, tools, 3).execute(
        Task(title="Create file", description="Create hello.py"))
    assert result.status == "completed"
    assert result.files_changed == ["hello.py"]
    assert (root / "hello.py").exists()


def test_agent_message_is_persisted_against_task(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    database = Database(tmp_path / "state.sqlite")
    model = ScriptedModel([
        {"tool": "message", "arguments": {"recipient": "qa_engineer", "kind": "review_request", "content": "Please verify this task."}, "summary": ""},
        {"tool": "done", "arguments": {}, "summary": "Sent a review request"},
    ])
    task = Task(title="Request review", description="Ask QA for review")
    database.save_task(task)
    agent = EmployeeAgent(EMPLOYEES["python_developer"], model,
                          WorkspaceTools(root, WorkforceConfig()), 3, database)
    result = agent.execute(task)
    assert result.status == "completed"
    assert database.messages(task.id)[0].recipient == "qa_engineer"


def test_employee_consults_specialist_then_resumes_same_reasoning_loop(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    database = Database(tmp_path / "state.sqlite")
    task = Task(title="Fix model activation", description="Diagnose model activation")
    database.save_task(task)
    model = ScriptedModel([
        {"tool": "consult", "arguments": {
            "recipient": "model_evaluator",
            "question": "Which evidence must pass before activating a candidate?",
        }},
        {"tool": "done", "arguments": {},
         "summary": "I applied the evaluator criteria and documented remaining validation."},
    ])
    consulted = []
    agent = EmployeeAgent(EMPLOYEES["ml_engineer"], model,
                          WorkspaceTools(root, WorkforceConfig()), 3, database,
                          consultation_handler=lambda recipient, question, step, evidence: (
                              consulted.append((recipient, question, step, evidence))
                              or "Require held-out metrics, reproducibility, and a rollback path."
                          ))

    result = agent.execute(task)

    assert result.status == "completed"
    assert consulted[0][:3] == (
        "model_evaluator", "Which evidence must pass before activating a candidate?", 1,
    )
    assert any(action["tool"] == "consult" and action["ok"] for action in result.actions)
    assert "Require held-out metrics" in model.prompts[1]
    messages = database.messages(task.id)
    assert messages[0].kind == "consultation_request"
    assert messages[0].recipient == "model_evaluator"


def test_specialist_consultation_agent_cannot_write_files(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    database = Database(tmp_path / "state.sqlite")
    task = Task(title="Consult", description="Review a proposed change")
    database.save_task(task)
    model = ScriptedModel([
        {"tool": "write_file", "arguments": {"path": "missing.py", "content": "unsafe"}},
        {"tool": "done", "arguments": {}, "summary": "Read-only consultation; no file changes."},
    ])
    agent = EmployeeAgent(EMPLOYEES["python_developer"], model,
                          WorkspaceTools(root, WorkforceConfig(allow_write=True), writable=True),
                          2, database, tool_allowlist=("read_file", "list_files", "message"),
                          consultation_mode=True)

    result = agent.execute(task)

    assert result.status == "completed"
    assert result.actions[0]["ok"] is False
    assert "not permitted" in result.actions[0]["output"].lower()
    assert not (root / "missing.py").exists()
