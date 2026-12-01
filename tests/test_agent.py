import json

from workforce.core.config import WorkforceConfig
from workforce.core.employees import EMPLOYEES
from workforce.core.schemas import Task
from workforce.execution.tools import WorkspaceTools
from workforce.orchestration.agent import EmployeeAgent
from workforce.persistence.database import Database


class ScriptedModel:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.prompts = []
        self.system_prompts = []

    def complete(self, system, prompt):
        self.system_prompts.append(system)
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


def test_agent_can_scaffold_new_project_in_empty_workspace_without_listing_loop(tmp_path):
    root = tmp_path / "empty-project"
    root.mkdir()
    model = ScriptedModel([
        {"tool": "write_file", "arguments": {
            "path": "pom.xml",
            "content": "<project><modelVersion>4.0.0</modelVersion><artifactId>calculator</artifactId></project>\n",
        }, "summary": ""},
        {"tool": "write_file", "arguments": {
            "path": "src/main/java/example/Application.java",
            "content": "package example;\n@SpringBootApplication class Application {}\n",
        }, "summary": ""},
        {"tool": "done", "arguments": {},
         "summary": "Created a minimal Spring Boot project in pom.xml and src/main/java/example/Application.java."},
    ])
    tools = WorkspaceTools(
        root, WorkforceConfig(allow_write=True), writable=True,
    )

    result = EmployeeAgent(EMPLOYEES["python_developer"], model, tools, 5).execute(
        Task(title="Create Spring Boot scaffold", description=(
            "Create a minimal Spring Boot calculator base project in this empty workspace."
        )),
    )

    assert result.status == "completed"
    assert (root / "pom.xml").is_file()
    assert (root / "src/main/java/example/Application.java").is_file()
    assert all(action["tool"] == "write_file" for action in result.actions)
    assert "workspace root listing is empty" in model.prompts[0]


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


def test_read_only_architecture_investigation_needs_source_evidence(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("A local Python CLI architecture overview.", encoding="utf-8")
    task = Task(title="Study architecture", description="READ-ONLY ANALYSIS: inspect repository architecture")
    model = ScriptedModel([
        {"tool": "list_files", "arguments": {"path": "."}, "summary": ""},
        {"tool": "done", "arguments": {}, "summary": "The architecture was inspected."},
        {"tool": "done", "arguments": {}, "summary": "The architecture was inspected."},
        {"tool": "done", "arguments": {}, "summary": "The architecture was inspected."},
    ])
    agent = EmployeeAgent(
        EMPLOYEES["software_architect"], model,
        WorkspaceTools(root, WorkforceConfig()), 5,
        tool_allowlist=("read_file", "list_files", "search_code"),
    )

    result = agent.execute(task)

    assert result.status == "incomplete"
    assert "no source files were read or searched" in result.summary
    assert "a directory listing is reconnaissance only" in model.prompts[1]
    assert "MANDATORY INVESTIGATION RECOVERY" in model.system_prompts[2]
    assert "MANDATORY INVESTIGATION RECOVERY" in model.system_prompts[3]


def test_read_only_architecture_investigation_completes_after_reading_source(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("A local Python CLI architecture overview.", encoding="utf-8")
    task = Task(title="Study architecture", description="READ-ONLY ANALYSIS: inspect repository architecture")
    model = ScriptedModel([
        {"tool": "read_file", "arguments": {"path": "README.md"}, "summary": ""},
        {"tool": "done", "arguments": {}, "summary": "README.md describes a local Python CLI."},
    ])
    agent = EmployeeAgent(
        EMPLOYEES["software_architect"], model,
        WorkspaceTools(root, WorkforceConfig()), 3,
        tool_allowlist=("read_file", "list_files", "search_code"),
    )

    result = agent.execute(task)

    assert result.status == "completed"
    assert any(action["tool"] == "read_file" and action["ok"] for action in result.actions)


def test_architecture_agent_advances_after_repeating_root_listing(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text(
        "README documents a local Python CLI for historical market data.", encoding="utf-8",
    )
    (root / "main.py").write_text("def main(): pass\n", encoding="utf-8")
    task = Task(title="Study architecture", description="READ-ONLY ANALYSIS: inspect repository architecture")
    model = ScriptedModel([
        {"tool": "list_files", "arguments": {"path": "."}, "summary": ""},
        {"tool": "list_files", "arguments": {"path": "."}, "summary": ""},
        {"tool": "done", "arguments": {},
         "summary": "README.md documents a local Python CLI for historical market data."},
    ])
    agent = EmployeeAgent(
        EMPLOYEES["software_architect"], model,
        WorkspaceTools(root, WorkforceConfig()), 3,
        tool_allowlist=("read_file", "list_files", "search_code"),
    )

    result = agent.execute(task)

    assert result.status == "completed"
    assert [action["tool"] for action in result.actions] == ["list_files", "read_file"]
    assert result.actions[1]["arguments"] == {"path": "README.md"}


def test_architecture_agent_descends_into_source_before_other_directories(tmp_path):
    root = tmp_path / "repo"
    (root / "src" / "package").mkdir(parents=True)
    (root / "docs").mkdir()
    task = Task(title="Study architecture", description="READ-ONLY ANALYSIS: inspect repository architecture")
    model = ScriptedModel([
        {"tool": "list_files", "arguments": {"path": "."}, "summary": ""},
        {"tool": "list_files", "arguments": {"path": "."}, "summary": ""},
        {"tool": "done", "arguments": {}, "summary": "Inspected the repository."},
        {"tool": "done", "arguments": {}, "summary": "Inspected the repository."},
        {"tool": "done", "arguments": {}, "summary": "Inspected the repository."},
    ])
    agent = EmployeeAgent(
        EMPLOYEES["software_architect"], model,
        WorkspaceTools(root, WorkforceConfig()), 6,
        tool_allowlist=("read_file", "list_files", "search_code"),
    )

    result = agent.execute(task)

    assert result.status == "incomplete"
    assert [action["arguments"]["path"] for action in result.actions
            if action["tool"] == "list_files"] == [".", "src"]
