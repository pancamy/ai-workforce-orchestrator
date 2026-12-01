import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import workforce.execution.sandbox_workspace as sandbox_module
from workforce.core.config import WorkforceConfig
from workforce.core.schemas import Message, Task
from workforce.execution.sandbox_workspace import SandboxResult, SandboxWorkspaceError
from workforce.execution.tools import WorkspaceTools
from workforce.orchestration.connector import ProjectConnector
from workforce.orchestration.director import Director
from workforce.orchestration.graph import WorkforceGraph
from workforce.persistence.database import Database

TEST_IMAGE = "sha256:" + "a" * 64

@pytest.fixture(autouse=True)
def mock_sandbox_backend(monkeypatch):
    """Emulate the fixed backend only against test-created repository snapshots."""
    monkeypatch.setattr("workforce.execution.sandbox_workspace.SandboxWorkspace.verify_runtime",
                        lambda self: {"git": "git version test", "python": "python3", "pytest": "available"})

    monkeypatch.setattr("workforce.execution.sandbox_workspace.SandboxWorkspace.verify_runtime",
                        lambda self: {"git": "git version test", "python": "python3", "pytest": "available"})

    def run_operation(workspace, image, operation, *, timeout=120, **arguments):
        assert image == TEST_IMAGE
        env = {
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Workforce Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Workforce Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        }
        common = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.attributesFile=/dev/null"]
        commands = {
            "git_init": common + ["init", "-q", "-b", "main", str(workspace)],
            "git_branch": common + ["switch", "-c", arguments.get("branch", "")],
            "git_checkout": common + ["switch", arguments.get("branch", "")],
            "git_branch_current": common + ["branch", "--show-current"],
            "git_status": common + ["status", "--short", "--branch"],
            "git_stage": common + ["add", "--all", "--", *arguments.get("paths", [])],
            "git_commit": common + ["-c", "user.name=Workforce", "-c",
                                     "user.email=workforce@localhost", "commit", "-q",
                                     "-m", arguments.get("message", "")],
            "git_head": common + ["rev-parse", "--verify", "HEAD"],
            "git_diff": common + ["diff", "--no-ext-diff", arguments.get("base", ""), "--"],
        }
        if operation == "git_init":
            completed = subprocess.run(commands[operation], cwd=workspace, env=env,
                                       capture_output=True, timeout=timeout, check=False)
            if completed.returncode == 0:
                completed = subprocess.run(common + ["-c", "user.name=Workforce", "-c",
                    "user.email=workforce@localhost", "commit", "--allow-empty", "-q", "-m",
                    "Workforce baseline snapshot"], cwd=workspace, env=env,
                    capture_output=True, timeout=timeout, check=False)
        elif operation == "pytest":
            target = workspace / arguments["target"]
            completed = subprocess.run(
                [sys.executable, "-I", "-m", "pytest", "-q", "-p", "no:cacheprovider", str(target)],
                cwd=workspace, env=env, capture_output=True, timeout=timeout, check=False,
            )
        elif operation == "git_export_diff":
            patch = subprocess.run(common + ["diff", "--no-ext-diff", "--no-textconv", "--no-color",
                                     arguments["base"], "--"], cwd=workspace, env=env,
                                    capture_output=True, timeout=timeout, check=False)
            names = subprocess.run(common + ["-c", "core.quotePath=true", "diff", "--name-only", "-z",
                                     "--no-ext-diff", "--no-textconv", "--no-color",
                                     arguments["base"], "--"], cwd=workspace, env=env,
                                   capture_output=True, timeout=timeout, check=False)
            if patch.returncode or names.returncode:
                completed = subprocess.CompletedProcess([], 1, b"", b"git diff failed")
            else:
                payload = json.dumps({"patch": base64.b64encode(patch.stdout).decode("ascii"),
                                      "paths": base64.b64encode(names.stdout).decode("ascii")})
                completed = subprocess.CompletedProcess([], 0, (payload + "\n").encode(), b"")
        else:
            completed = subprocess.run(commands[operation], cwd=workspace, env=env,
                                       capture_output=True, timeout=timeout, check=False)
        return SandboxResult(operation, completed.stdout, completed.stderr, completed.returncode,
                             False, False, False, "mock-workforce-sandbox")

    monkeypatch.setattr("workforce.execution.sandbox_workspace.run_operation", run_operation)


class ScriptedModel:
    def __init__(self):
        self.calls = 0
        self.prompts = []

    def complete(self, system, prompt):
        self.calls += 1
        self.prompts.append(prompt)
        if self.calls == 1:
            value = {"tasks": [{"title": "Add note", "description": "Create a note.txt file with a brief status.",
                                "role": "python_developer", "depends_on": []}]}
        elif self.calls == 2:
            value = {"tool": "write_file", "arguments": {"path": "note.txt", "content": "work complete\n"}, "summary": ""}
        elif self.calls == 3:
            value = {"tool": "git_commit", "arguments": {"message": "Agent commit"}, "summary": ""}
        elif self.calls == 4:
            value = {"tool": "done", "arguments": {}, "summary": "Created note.txt"}
        else:
            value = {"approved": True, "findings": "Scoped change; pytest evidence required."}
        return json.dumps(value)


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], check=True,
                            capture_output=True, text=True)
    return result.stdout.strip()


def test_autonomous_task_uses_isolated_worktree_and_persistent_evidence(tmp_path):
    repo = tmp_path / "disposable-project"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "test_smoke.py").write_text("def test_smoke():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    (repo / ".env").write_text("API_TOKEN=host-only\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
    git(repo, "add", "test_smoke.py")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-m", "initial")
    original_head = git(repo, "rev-parse", "HEAD")

    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True,
                             allow_write=True, allow_tests=True, max_agent_steps=3,
                             sandbox_image=TEST_IMAGE)
    database = Database(state / "workforce.sqlite3")
    model = ScriptedModel()
    progress_events = []
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config, state / "worktrees"), database,
                           state / "worktrees", max_steps=3, max_revisions=1,
                           progress_callback=progress_events.append)
    outcome = graph.invoke("Create a small status note")

    task = database.list_tasks()[0]
    assert task.status == "completed", task.error
    assert task.branch.startswith("workforce/")
    assert "Independent code review: approved." in task.result
    assert "Sandboxed QA: passed." in task.result
    assert "no merge was performed" in task.result
    assert outcome["report"].find("verified completed: 1") >= 0
    assert git(repo, "rev-parse", "HEAD") == original_head
    assert git(repo, "status", "--porcelain") == ""
    worktree_path = next((state / "worktrees").glob("*/source"))
    run_root = worktree_path.parent
    assert run_root.stat().st_mode & 0o777 == 0o700
    assert not (worktree_path / ".env").exists()
    assert (worktree_path / "note.txt").read_text(encoding="utf-8") == "work complete\n"
    assert not (repo / "note.txt").exists()
    assert "1 passed" in database.recent_events()[0]["details"] or any(
        event["kind"] == "qa_result" and "1 passed" in event["details"]
        for event in database.recent_events(100))
    progress_kinds = [event["event"] for event in progress_events]
    assert "plan_ready" in progress_kinds
    assert "task_started" in progress_kinds
    assert "agent_step" in progress_kinds
    assert "tool_started" in progress_kinds and "tool_finished" in progress_kinds
    assert "diff_ready" in progress_kinds
    assert "qa_finished" in progress_kinds and "review_finished" in progress_kinds
    assert "task_completed" in progress_kinds
    assignment = next(event for event in progress_events if event["event"] == "task_started")
    assert assignment["role"] == "python_developer"
    write_event = next(event for event in progress_events
                       if event["event"] == "tool_started" and event["tool"] == "write_file")
    assert write_event["arguments"] == {"path": "note.txt", "characters": len("work complete\n")}
    assert "work complete" not in repr(write_event)
    messages = database.messages(task.id)
    assert {message.kind for message in messages} >= {"assignment", "result", "review_request", "review_result", "qa_result"}
    assert git(worktree_path, "log", "-1", "--format=%s") == "Agent commit"
    assert "note.txt" in model.prompts[-1]
    assert "work complete" in model.prompts[-1]


def test_opt_in_publishes_verified_patch_to_new_source_branch_only(tmp_path):
    repo = tmp_path / "disposable-project"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "test_smoke.py").write_text("def test_smoke():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    git(repo, "add", "test_smoke.py")
    git(repo, "commit", "-m", "initial")
    original_head = git(repo, "rev-parse", "HEAD")

    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True,
                             allow_write=True, allow_tests=True, sandbox_image=TEST_IMAGE)
    database = Database(state / "workforce.sqlite3")
    model = ScriptedModel()
    events = []
    graph = WorkforceGraph(Director(model), model, ProjectConnector(
        config, external_access_approval=lambda action, _details: action == "host_tests",
    ), database,
                           state / "worktrees", max_steps=3, max_revisions=1,
                           progress_callback=events.append)
    graph.publish_to_source = True

    outcome = graph.invoke("Create a small status note")

    task = database.list_tasks()[0]
    branch = task.branch
    assert task.status == "completed", task.error
    assert outcome["published_branch"] == branch
    assert branch.startswith("workforce/")
    assert "Published to source repository branch" in outcome["report"]
    assert git(repo, "rev-parse", "HEAD") == original_head
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "status", "--porcelain") == ""
    assert not (repo / "note.txt").exists()
    assert git(repo, "show", f"{branch}:note.txt") == "work complete"
    assert any(event["kind"] == "source_branch_published" for event in database.recent_events(100))
    assert any(event["event"] == "source_branch_published" for event in events)


def test_direct_worktree_mode_runs_task_on_host_linked_branch(tmp_path, monkeypatch):
    from workforce.execution.direct_executor import DirectHostExecutor

    monkeypatch.setattr(DirectHostExecutor, "_project_python", lambda self: sys.executable)
    repo = tmp_path / "direct-project"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "test_smoke.py").write_text(
        "def test_smoke():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    git(repo, "add", "test_smoke.py")
    git(repo, "commit", "-m", "initial")
    original_head = git(repo, "rev-parse", "HEAD")

    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True,
                             allow_write=True, allow_tests=True, sandbox_image=None)
    database = Database(state / "workforce.sqlite3")
    model = ScriptedModel()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(
        config, external_access_approval=lambda action, _details: action == "host_tests",
    ), database,
                           state / "worktrees", max_steps=3, max_revisions=1)
    graph.direct_worktree = True
    graph.direct_test_target = "test_smoke.py"

    outcome = graph.invoke("Create a small status note")

    task = database.list_tasks()[0]
    assert task.status == "completed", (
        f"{task.error}; model calls={model.calls}; "
        f"messages={[message.content for message in database.messages(task.id)]}; "
        f"events={[(event['kind'], event['details']) for event in database.recent_events(100)]}"
    )
    assert task.branch.startswith("workforce/")
    assert outcome["results"][0]["status"] == "completed"
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "rev-parse", "HEAD") == original_head
    assert git(repo, "status", "--porcelain") == ""
    direct_workspace = next((state / "worktrees").glob("*/source"))
    assert git(direct_workspace, "branch", "--show-current") == task.branch
    assert (direct_workspace / "note.txt").read_text(encoding="utf-8") == "work complete\n"
    assert not (repo / "note.txt").exists()
    assert any(event["kind"] == "qa_result" and "1 passed" in event["details"]
               for event in database.recent_events(100))


def test_direct_checkout_mode_runs_in_configured_repository_and_branches_in_place(tmp_path, monkeypatch):
    from workforce.execution.direct_executor import DirectHostExecutor

    monkeypatch.setattr(DirectHostExecutor, "_project_python", lambda self: sys.executable)
    repo = tmp_path / "direct-checkout-project"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "test_smoke.py").write_text(
        "def test_smoke():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    (repo / "data").mkdir()
    database_file = repo / "data" / "state.sqlite3"
    database_file.write_bytes(b"committed fixture")
    git(repo, "add", "test_smoke.py", "data/state.sqlite3")
    git(repo, "commit", "-m", "initial")
    base_head = git(repo, "rev-parse", "HEAD")
    database_file.write_bytes(b"user local state")
    (repo / "command_outputs").mkdir()
    (repo / "command_outputs" / "user.txt").write_text("leave untouched", encoding="utf-8")

    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True,
                             allow_write=True, allow_tests=True, sandbox_image=None)
    database = Database(state / "workforce.sqlite3")
    model = ScriptedModel()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(
        config, external_access_approval=lambda action, _details: action == "host_tests",
    ), database,
                           state / "worktrees", max_steps=3, max_revisions=1)
    graph.direct_checkout = True
    graph.direct_test_target = "test_smoke.py"
    graph.project_learning_enabled = True

    outcome = graph.invoke("Create a small status note")

    task = database.list_tasks()[0]
    assert task.status == "completed", task.error
    assert task.branch == "main"
    assert outcome["results"][0]["status"] == "completed"
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "rev-parse", "HEAD^1") == base_head
    assert (repo / "note.txt").read_text(encoding="utf-8") == "work complete\n"
    assert database_file.read_bytes() == b"user local state"
    assert (repo / "command_outputs" / "user.txt").read_text(encoding="utf-8") == "leave untouched"
    assert "data/state.sqlite3" not in git(repo, "diff-tree", "--no-commit-id", "--name-only",
                                            "-r", "HEAD")
    assert "1 passed" in outcome["report"]
    checkpoint_event = next((event for event in database.recent_events(100)
                             if event["kind"] == "repository_checkpoint_failed"), None)
    assert "repository_checkpoint_id" in outcome, checkpoint_event
    checkpoint_id = outcome["repository_checkpoint_id"]
    from workforce.persistence.checkpoints import RepositoryCheckpoints

    checkpoint = RepositoryCheckpoints(repo, database).load(checkpoint_id)
    assert checkpoint["branch"] == task.branch
    assert checkpoint["head"] == git(repo, "rev-parse", "HEAD")
    assert "Create a small status note" in checkpoint["continuation_context"]
    assert database.project_experience_count(str(repo.resolve())) == 1
    learned = database.relevant_project_experiences(
        project_root=str(repo.resolve()), employee="python_developer",
        query="Create small status note", limit=1,
    )
    assert learned[0]["outcome"] == "verified"
    training_examples = database.model_training_examples(str(repo.resolve()))
    assert len(training_examples) == 1
    assert training_examples[0]["review_approved"] == 1
    assert training_examples[0]["qa_passed"] == 1
    assert "Repository checkpoint: " + checkpoint_id in outcome["report"]


def test_analysis_only_run_stays_on_active_branch_and_never_writes_or_runs_qa(tmp_path, monkeypatch):
    from workforce.execution.direct_executor import DirectHostExecutor

    monkeypatch.setattr(DirectHostExecutor, "_project_python", lambda self: sys.executable)
    repo = tmp_path / "read-only-analysis"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "model.py").write_text("ACTIVE = False\n", encoding="utf-8")
    git(repo, "add", "model.py")
    git(repo, "commit", "-q", "-m", "initial")
    head_before = git(repo, "rev-parse", "HEAD")
    status_before = git(repo, "status", "--porcelain")
    state_dir = tmp_path / "state"
    config = WorkforceConfig(
        project_path=repo, state_dir=state_dir, sandbox_image=None,
        allow_read=True, allow_write=False, allow_git=False, allow_tests=False,
    )
    database = Database(state_dir / "state.sqlite")

    class ReadOnlyModel:
        def __init__(self):
            self.calls = 0
            self.prompts = []

        def complete(self, system, prompt):
            self.calls += 1
            self.prompts.append((system, prompt))
            if "repository investigation planner" in system:
                return json.dumps({"files": ["model.py"], "search_terms": [],
                                   "questions": ["What state does model.py declare?"]})
            if "senior technical investigator" in system:
                return json.dumps({"response": (
                    "## Conclusion\nThis repository has one inspected state module. In `model.py`, "
                    "the `ACTIVE` flag is initialized to `False`, so the current default is inactive. "
                    "The evidence does not show what changes that value at runtime or whether another "
                    "module owns activation.\n\n## Unknowns\nNo other source module was present in the "
                    "bounded inventory; inspect callers and configuration before drawing a wider conclusion."
                )})
            return json.dumps({"approved": True, "findings": "Read-only analysis evidence is adequate."})

    model = ReadOnlyModel()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), database,
                           state_dir / "worktrees", max_steps=3, max_revisions=0)
    graph.direct_checkout = True

    result = graph.invoke("Study this repository; do not make any changes")

    assert result["results"][0]["status"] == "completed", result
    assert graph.read_only_mode is True
    assert "model.py" in result["report"]
    assert "initialized to `False`" in result["report"]
    checkpoint = database.latest_repository_checkpoint(str(repo.resolve()))
    assert "ACTIVE" in checkpoint["continuation_context"]
    assert "current default is inactive" in checkpoint["continuation_context"]
    assert git(repo, "rev-parse", "HEAD") == head_before
    assert git(repo, "status", "--porcelain") == status_before
    assert git(repo, "branch", "--show-current") == "main"
    assert not any(event["kind"] == "qa_result" and json.loads(event["details"]).get("ok") is False
                   for event in database.recent_events(100))
    actions = [json.loads(event["details"]) for event in database.recent_events(100)
               if event["kind"] == "tool_action"]
    assert not any(action["tool"] in {"write_file", "git_stage", "git_commit", "run_tests", "run_command"}
                   for action in actions)
    assert "READ-ONLY ANALYSIS" in database.list_tasks()[0].description


def test_untrusted_review_string_never_approves_and_no_manual_qa_shortcut(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "initial.txt").write_text("initial")
    git(repo, "add", "initial.txt")
    git(repo, "commit", "-m", "initial")

    class Model(ScriptedModel):
        def complete(self, system, prompt):
            answer = super().complete(system, prompt)
            if self.calls > 4:
                return json.dumps({"approved": "false", "findings": "Not approved"})
            return answer

    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True,
                             allow_write=True, allow_tests=False, sandbox_image=TEST_IMAGE)
    database = Database(state / "workforce.sqlite3")
    model = Model()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), database,
                           state / "worktrees", max_steps=3, max_revisions=0)
    graph.publish_to_source = True
    graph.invoke("Create a small status note")
    assert database.list_tasks()[0].status == "failed"
    assert not database.pending_approvals()
    assert not git(repo, "branch", "--list", "workforce/*")
    assert any(event["kind"] == "source_branch_not_published" for event in database.recent_events(100))


def test_employee_exception_persists_failed_status(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "initial.txt").write_text("initial")
    git(repo, "add", "initial.txt")
    git(repo, "commit", "-m", "initial")

    class Model(ScriptedModel):
        def complete(self, system, prompt):
            if self.calls:
                raise RuntimeError("inference unavailable")
            return super().complete(system, prompt)

    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True, sandbox_image=TEST_IMAGE)
    database = Database(state / "workforce.sqlite3")
    model = Model()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), database,
                           state / "worktrees", max_steps=3, max_revisions=0)
    graph.invoke("Create a brief project status note")
    task = database.list_tasks()[0]
    assert task.status == "failed"
    assert "inference unavailable" in task.error
    assert not database.pending_approvals()
    from workforce.persistence.checkpoints import RepositoryCheckpoints

    checkpoint = RepositoryCheckpoints(repo, database).latest()
    assert checkpoint is not None
    assert checkpoint["status"] == "partial"
    assert "inference unavailable" in checkpoint["continuation_context"]


def test_specialist_consultation_is_recorded_and_bounded_per_task(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "initial.txt").write_text("initial")
    git(repo, "add", "initial.txt")
    git(repo, "commit", "-m", "initial")
    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, sandbox_image=TEST_IMAGE)
    database = Database(state / "state.sqlite")

    class ConsultantModel:
        calls = 0

        def complete(self, system, prompt):
            self.calls += 1
            assert "read-only consultation" in system.lower()
            return json.dumps({"tool": "done", "arguments": {},
                               "summary": "The registry requires held-out evidence before promotion."})

    model = ConsultantModel()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), database,
                           state / "worktrees", max_steps=2, max_revisions=0)
    graph.max_consultations_per_task = 1
    task = Task(title="Investigate activation", description="Review model promotion evidence",
                role="ml_engineer")
    database.save_task(task)
    database.add_message(Message(task_id=task.id, sender="ml_engineer", recipient="model_evaluator",
                                 kind="consultation_request", content="What must pass?"))
    specialist_tools = WorkspaceTools(repo, config)
    consult = graph._consultation_handler(task, specialist_tools, str(repo.resolve()))

    answer = consult("model_evaluator", "What must pass?", 1, "activation returned inactive")
    capped = consult("model_evaluator", "Any more?", 2, "")

    messages = database.messages(task.id)
    assert "held-out evidence" in answer
    assert "Consultation limit reached" in capped
    assert model.calls == 1
    assert messages[-1].kind == "consultation_response"
    assert messages[-1].recipient == "ml_engineer"
    assert graph._consultation_log[0]["specialist"] == "model_evaluator"
    assert any(event["kind"] == "consultation_limit_reached" for event in database.recent_events())


def test_planner_receives_new_objective_without_checkpoint_task_text(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "initial.txt").write_text("initial")
    git(repo, "add", "initial.txt")
    git(repo, "commit", "-m", "initial")
    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, sandbox_image=TEST_IMAGE)
    database = Database(state / "workforce.sqlite3")

    class Planner:
        last_plan_fallback = None

        def __init__(self):
            self.received = None
            self.received_read_only = None

        def plan(self, objective, *, single_task=False, read_only=False):
            self.received = objective
            self.received_read_only = read_only
            from workforce.core.schemas import Task
            return [Task(title="Study project", description=objective, role="software_architect")]

    planner = Planner()
    graph = WorkforceGraph(planner, ScriptedModel(), ProjectConnector(config), database,
                           state / "worktrees", max_steps=1, max_revisions=0)
    graph.resume_context = "Historical docs task: Update testing.md and change command flags."
    current_objective = "Study the StockPrediction structure without changing files."

    graph._plan({"objective": current_objective})

    assert planner.received == current_objective
    assert planner.received_read_only is False
    assert "testing.md" not in planner.received


def test_workflow_cancellation_after_model_response_blocks_write(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "initial.txt").write_text("initial")
    git(repo, "add", "initial.txt")
    git(repo, "commit", "-m", "initial")
    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True, allow_write=True,
                             sandbox_image=TEST_IMAGE)
    database = Database(state / "workforce.sqlite3")
    run, token = database.acquire_run("test cancellation")

    class Model(ScriptedModel):
        def complete(self, system, prompt):
            answer = super().complete(system, prompt)
            if self.calls == 2:
                database.request_cancellation()
            return answer

    model = Model()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), database,
                           state / "worktrees", max_steps=3, max_revisions=0)
    graph.run_id = run.id
    result = graph.invoke("Create a small status note")
    task = database.list_tasks()[0]
    assert result["cancelled"] is True
    assert task.status == "cancelled"
    assert not any((state / "worktrees").glob("*/source/note.txt"))
    from workforce.core.schemas import WorkflowStatus
    database.finalize_run(run.id, token, WorkflowStatus.CANCELLED)


def test_qa_modification_invalidates_reviewed_result(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "test_smoke.py").write_text(
        "from pathlib import Path\n"
        "def test_smoke():\n    Path('qa_generated.txt').write_text('changed')\n"
    )
    git(repo, "add", "test_smoke.py")
    git(repo, "commit", "-m", "initial")
    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True,
                             allow_write=True, allow_tests=True, sandbox_image=TEST_IMAGE)
    database = Database(state / "workforce.sqlite3")
    model = ScriptedModel()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), database,
                           state / "worktrees", max_steps=3, max_revisions=0)
    graph.invoke("Create a small status note")
    task = database.list_tasks()[0]
    assert task.status == "failed"
    qa_messages = [message for message in database.messages(task.id) if message.kind == "qa_result"]
    assert qa_messages[0].payload["ok"] is False
    assert "QA changed" in qa_messages[0].content


def test_sandbox_operation_failure_keeps_source_repository_unchanged(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Workforce Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "original.txt").write_text("source", encoding="utf-8")
    git(repo, "add", "original.txt")
    git(repo, "commit", "-m", "initial")
    original_head = git(repo, "rev-parse", "HEAD")
    original_status = git(repo, "status", "--porcelain")
    delegate = sandbox_module.run_operation

    def fail_snapshot_stage(workspace, image, operation, *, timeout=120, **arguments):
        if operation == "git_stage":
            raise SandboxWorkspaceError("injected sandbox stage failure")
        return delegate(workspace, image, operation, timeout=timeout, **arguments)

    monkeypatch.setattr(sandbox_module, "run_operation", fail_snapshot_stage)
    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True,
                             sandbox_image=TEST_IMAGE)
    database = Database(state / "workforce.sqlite3")
    model = ScriptedModel()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), database,
                           state / "worktrees", max_steps=3, max_revisions=0)

    graph.invoke("Inspect the project")

    task = database.list_tasks()[0]
    assert task.status == "failed"
    assert "injected sandbox stage failure" in task.error
    assert git(repo, "rev-parse", "HEAD") == original_head
    assert git(repo, "status", "--porcelain") == original_status
    assert not (repo / "note.txt").exists()
