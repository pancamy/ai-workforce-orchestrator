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

    def complete(self, system, prompt):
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
