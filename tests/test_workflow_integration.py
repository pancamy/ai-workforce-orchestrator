import json
import subprocess
from pathlib import Path

import pytest

from workforce import isolation
from workforce.config import WorkforceConfig
from workforce.connector import ProjectConnector
from workforce.database import Database
from workforce.director import Director
from workforce.graph import WorkforceGraph


@pytest.fixture(autouse=True)
def bypass_unimplemented_isolation_for_disposable_integration(monkeypatch):
    # Tests in this module use trusted throwaway repositories only. This is not a sandbox test.
    monkeypatch.setattr(isolation, "require_isolated_execution", lambda: None)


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
    git(repo, "add", "test_smoke.py")
    git(repo, "commit", "-m", "initial")
    original_head = git(repo, "rev-parse", "HEAD")

    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True,
                             allow_write=True, allow_tests=True, max_agent_steps=3)
    database = Database(state / "workforce.sqlite3")
    model = ScriptedModel()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config, state / "worktrees"), database,
                           state / "worktrees", max_steps=3, max_revisions=1)
    outcome = graph.invoke("Create a small status note")

    task = database.list_tasks()[0]
    assert task.status == "completed"
    assert task.branch.startswith("workforce/")
    assert outcome["report"].find("verified completed: 1") >= 0
    assert git(repo, "rev-parse", "HEAD") == original_head
    assert git(repo, "status", "--porcelain") == ""
    worktree_path = state / "worktrees" / task.id
    assert (worktree_path / "note.txt").read_text(encoding="utf-8") == "work complete\n"
    assert "1 passed" in database.recent_events()[0]["details"] or any(
        event["kind"] == "qa_result" and "1 passed" in event["details"]
        for event in database.recent_events(100))
    messages = database.messages(task.id)
    assert {message.kind for message in messages} >= {"assignment", "result", "review_request", "review_result", "qa_result"}
    assert git(worktree_path, "log", "-1", "--format=%s") == "Agent commit"
    assert "note.txt" in model.prompts[-1]
    assert "work complete" in model.prompts[-1]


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
                             allow_write=True, allow_tests=False)
    database = Database(state / "workforce.sqlite3")
    model = Model()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), database,
                           state / "worktrees", max_steps=3, max_revisions=0)
    graph.invoke("Create a small status note")
    assert database.list_tasks()[0].status == "failed"
    assert not database.pending_approvals()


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
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True)
    database = Database(state / "workforce.sqlite3")
    model = Model()
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), database,
                           state / "worktrees", max_steps=3, max_revisions=0)
    graph.invoke("Inspect")
    task = database.list_tasks()[0]
    assert task.status == "failed"
    assert "inference unavailable" in task.error
    assert not database.pending_approvals()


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
    config = WorkforceConfig(project_path=repo, state_dir=state, allow_git=True, allow_write=True)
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
    assert not (state / "worktrees" / task.id / "note.txt").exists()
    from workforce.schemas import WorkflowStatus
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
                             allow_write=True, allow_tests=True)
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
