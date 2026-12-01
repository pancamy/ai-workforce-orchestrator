import json
import stat
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
import typer
from typer.testing import CliRunner

from workforce import cli
from workforce.core.config import WorkforceConfig
from workforce.core.schemas import ApprovalRequest, Task, TaskStatus, WorkflowStatus
from workforce.persistence.checkpoints import RepositoryCheckpoints
from workforce.persistence.database import Database

TEST_IMAGE = "sha256:" + "b" * 64


class ReadyModel:
    def available(self):
        return True, "ready"

    def for_run(self, config):
        return self


@pytest.fixture
def setup_cli(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    state = tmp_path / "state"
    config = WorkforceConfig(project_path=repo, state_dir=state, sandbox_image=TEST_IMAGE,
                             allow_write=True, allow_git=True, allow_tests=True)
    db_path = state / "workforce.sqlite3"
    monkeypatch.setattr(cli, "services", lambda: (config, Database(db_path), ReadyModel()))
    monkeypatch.setattr(cli, "sandbox_runtime_status",
                        lambda image: (bool(image), "mock sandbox ready" if image else "sandbox_image is required"))
    return CliRunner(), config, db_path


def add_approval(db, *, status=TaskStatus.APPROVAL, actions=("manual_qa_verification",)):
    task = Task(title="Review me", description="test", status=status)
    db.save_task(task)
    for action in actions:
        db.save_approval(ApprovalRequest(task_id=task.id, action=action))
    return task


def test_approve_records_manual_qa_only_without_completion_or_merge(setup_cli):
    runner, config, path = setup_cli
    db = Database(path)
    task = add_approval(db, actions=("manual_qa_verification", "manual_qa_verification"))
    result = runner.invoke(cli.app, ["approve", task.id])
    assert result.exit_code == 0, result.output
    reopened = Database(path)
    saved = reopened.get_task(task.id)
    assert saved.status == TaskStatus.FAILED
    assert "unverified" in saved.error
    assert {a["decision"] for a in reopened.approvals_for_task(task.id)} == {"approved"}
    assert reopened.recent_events()[0]["kind"] == "human_approval"
    assert "No merge" in result.output
    assert not (config.state_dir / "worktrees").exists()
    assert runner.invoke(cli.app, ["approve", task.id]).exit_code != 0


@pytest.mark.parametrize("action", ["git_push", "unknown"])
def test_approve_rejects_non_manual_and_mixed_actions_without_mutation(setup_cli, action):
    runner, _, path = setup_cli
    db = Database(path)
    task = add_approval(db, actions=("manual_qa_verification", action))
    result = runner.invoke(cli.app, ["approve", task.id])
    assert result.exit_code != 0
    assert Database(path).get_task(task.id).status == TaskStatus.APPROVAL
    assert {a["decision"] for a in db.approvals_for_task(task.id)} == {"pending"}
    assert not db.recent_events()


@pytest.mark.parametrize("status", [TaskStatus.COMPLETED, TaskStatus.RUNNING, TaskStatus.FAILED])
def test_approve_cannot_overwrite_non_approval_task(setup_cli, status):
    runner, _, path = setup_cli
    db = Database(path)
    task = add_approval(db, status=status)
    result = runner.invoke(cli.app, ["approve", task.id])
    assert result.exit_code != 0
    assert db.get_task(task.id).status == status
    assert db.approvals_for_task(task.id)[0]["decision"] == "pending"


@pytest.mark.parametrize("command", ["approve", "reject"])
def test_approval_decisions_blocked_while_workflow_is_active(setup_cli, command):
    runner, _, path = setup_cli
    db = Database(path)
    task = add_approval(db)
    run, token = db.acquire_run("still executing")
    result = runner.invoke(cli.app, [command, task.id])
    assert result.exit_code != 0
    assert db.get_task(task.id).status == TaskStatus.APPROVAL
    assert db.approvals_for_task(task.id)[0]["decision"] == "pending"
    db.finalize_run(run.id, token, WorkflowStatus.FAILED)


def test_reject_requires_pending_approval_and_never_rewrites_completed_task(setup_cli):
    runner, _, path = setup_cli
    db = Database(path)
    task = Task(title="Finished", description="test", status=TaskStatus.COMPLETED)
    db.save_task(task)
    result = runner.invoke(cli.app, ["reject", task.id])
    assert result.exit_code != 0
    assert db.get_task(task.id).status == TaskStatus.COMPLETED
    assert not db.recent_events()


def test_reject_pending_approval_is_persistent_and_not_repeatable(setup_cli):
    runner, _, path = setup_cli
    db = Database(path)
    task = add_approval(db)
    result = runner.invoke(cli.app, ["reject", task.id])
    assert result.exit_code == 0, result.output
    reopened = Database(path)
    assert reopened.get_task(task.id).status == TaskStatus.REJECTED
    assert reopened.approvals_for_task(task.id)[0]["decision"] == "rejected"
    assert reopened.recent_events()[0]["kind"] == "human_rejection"
    assert runner.invoke(cli.app, ["reject", task.id]).exit_code != 0


def test_explicit_sandbox_run_requires_sandbox_image_before_starting(setup_cli):
    runner, config, path = setup_cli
    config.sandbox_image = None
    result = runner.invoke(cli.app, ["run", "Implement a change", "--sandbox"])
    assert result.exit_code != 0
    db = Database(path)
    assert db.latest_run() is None
    assert db.active_run() is None
    assert not db.list_tasks()
    assert not (config.state_dir / "worktrees").exists()
    assert "sandbox_image" in result.output


def test_readiness_allows_missing_optional_sandbox_image(setup_cli):
    runner, config, _ = setup_cli
    config.sandbox_image = None
    result = runner.invoke(cli.app, ["start"])
    assert result.exit_code == 0, result.output
    assert "optional unless you run with --sandbox" in result.output.lower()


def test_status_counts_accepted_and_approval_tasks_as_pending(setup_cli):
    runner, _, path = setup_cli
    db = Database(path)
    for status in (TaskStatus.ACCEPTED, TaskStatus.APPROVAL):
        db.save_task(Task(title=str(status), description="test", status=status))
    result = runner.invoke(cli.app, ["status"])
    assert result.exit_code == 0
    assert "Pending tasks" in result.output
    assert "│ 2 " in result.output


def test_missing_project_reports_user_error_without_acquiring_run(setup_cli):
    runner, config, path = setup_cli
    config.project_path = config.project_path / "missing"
    result = runner.invoke(cli.app, ["run", "objective"])
    assert result.exit_code == 2
    assert "project_path" in result.output
    assert Database(path).latest_run() is None


def test_invalid_config_value_is_a_cli_error_without_saving(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    monkeypatch.setattr(WorkforceConfig, "load", classmethod(lambda cls: WorkforceConfig()))
    original_save = WorkforceConfig.save
    monkeypatch.setattr(WorkforceConfig, "save", lambda self: original_save(self, config_path))
    result = CliRunner().invoke(cli.app, ["config", "set", "max_concurrency", "99"])
    assert result.exit_code == 2
    assert "max_concurrency" in result.output
    assert not config_path.exists()


def test_config_round_trip_and_reject_unknown_key(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    load, save = WorkforceConfig.load.__func__, WorkforceConfig.save
    monkeypatch.setattr(WorkforceConfig, "load", classmethod(lambda cls: load(cls, config_path)))
    monkeypatch.setattr(WorkforceConfig, "save", lambda self: save(self, config_path))
    runner = CliRunner()
    result = runner.invoke(cli.app, ["config", "set", "max_concurrency", "3"])
    assert result.exit_code == 0, result.output
    assert load(WorkforceConfig, config_path).max_concurrency == 3
    before = config_path.read_bytes()
    assert runner.invoke(cli.app, ["config", "set", "missing_field", "1"]).exit_code == 2
    assert config_path.read_bytes() == before


@pytest.mark.parametrize("command", ["approve", "reject"])
def test_unknown_task_is_rejected_without_audit_event(setup_cli, command):
    runner, _, path = setup_cli
    result = runner.invoke(cli.app, [command, "unknown-task"])
    assert result.exit_code == 2
    assert not Database(path).recent_events()


@pytest.mark.parametrize("command", ["approve", "reject"])
def test_approval_transaction_rolls_back_if_event_insert_fails(setup_cli, command):
    runner, _, path = setup_cli
    db = Database(path)
    task = add_approval(db)
    with db.connect() as connection:
        connection.execute("""CREATE TRIGGER fail_approval_event BEFORE INSERT ON events
                            BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END""")
    result = runner.invoke(cli.app, [command, task.id])
    assert result.exit_code != 0
    reopened = Database(path)
    assert reopened.get_task(task.id).status == TaskStatus.APPROVAL
    assert reopened.approvals_for_task(task.id)[0]["decision"] == "pending"
    assert not reopened.recent_events()


def test_competing_approval_decisions_have_one_winner(setup_cli):
    _, _, path = setup_cli
    db = Database(path)
    task = add_approval(db)
    barrier = Barrier(2)

    def decide(decision):
        barrier.wait()
        try:
            cli._decide_task_approvals(Database(path), task.id, decision)
            return decision
        except typer.BadParameter:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(decide, ("approved", "rejected")))
    winners = [outcome for outcome in outcomes if outcome is not None]
    assert len(winners) == 1
    reopened = Database(path)
    assert reopened.approvals_for_task(task.id)[0]["decision"] == winners[0]
    assert reopened.get_task(task.id).status == (
        TaskStatus.FAILED if winners[0] == "approved" else TaskStatus.REJECTED
    )
    assert len(reopened.recent_events()) == 1


def test_model_unavailable_does_not_acquire_a_run(setup_cli, monkeypatch):
    runner, config, path = setup_cli

    class UnavailableModel:
        def available(self):
            return False, "model unavailable"

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), UnavailableModel()))
    assert runner.invoke(cli.app, ["start"]).exit_code == 1
    assert runner.invoke(cli.app, ["health"]).exit_code == 1
    result = runner.invoke(cli.app, ["run", "objective"])
    assert result.exit_code == 1 and "model unavailable" in result.output
    assert Database(path).latest_run() is None


def test_stop_and_recovery_persist_across_cli_invocations(setup_cli):
    runner, _, path = setup_cli
    db = Database(path)
    run, token = db.acquire_run("locked")
    busy = runner.invoke(cli.app, ["run", "second"])
    assert busy.exit_code == 1 and run.id in busy.output
    assert runner.invoke(cli.app, ["stop"]).exit_code == 0
    assert Database(path).get_run(run.id).cancellation_requested
    assert runner.invoke(cli.app, ["recover", "wrong"], input="y\n").exit_code != 0
    assert runner.invoke(cli.app, ["recover", run.id], input="n\n").exit_code != 0
    assert Database(path).active_run().id == run.id
    assert runner.invoke(cli.app, ["recover", run.id], input="y\n").exit_code == 0
    assert Database(path).get_run(run.id).status == WorkflowStatus.ABANDONED
    from workforce.persistence.database import RunNotActive
    with pytest.raises(RunNotActive):
        Database(path).finalize_run(run.id, token, WorkflowStatus.COMPLETED)
    assert Database(path).active_run() is None


@pytest.mark.parametrize(
    ("outcome", "expected_status", "exit_code"),
    [
        ({"results": [{"status": "completed"}], "report": "verified"}, WorkflowStatus.COMPLETED, 0),
        ({"results": [{"status": "approval"}], "report": "needs review"}, WorkflowStatus.FAILED, 1),
        ({"results": [{"status": "failed"}], "report": "failed"}, WorkflowStatus.FAILED, 1),
        ({"cancelled": True, "report": "cancelled"}, WorkflowStatus.CANCELLED, 0),
    ],
)
def test_cli_persists_mocked_graph_outcomes(setup_cli, monkeypatch, outcome, expected_status, exit_code):
    # This tests CLI bookkeeping only, not repository execution or sandbox acceptance.
    runner, _, path = setup_cli

    class Graph:
        def __init__(self, *args):
            pass

        def invoke(self, objective):
            return outcome

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, ["run", "objective"])
    assert result.exit_code == exit_code, result.output
    db = Database(path)
    run = db.latest_run()
    assert run.status == expected_status
    assert run.report == outcome["report"]
    assert run.finished_at is not None and db.active_run() is None
    if expected_status == WorkflowStatus.FAILED:
        assert "did not complete" in run.error


def test_cli_renders_live_plan_role_qa_review_and_task_events(setup_cli, monkeypatch):
    runner, _, _ = setup_cli

    class Graph:
        def __init__(self, *args):
            self.progress = args[-1]

        def invoke(self, objective):
            self.progress({"event": "plan_ready", "tasks": [{
                "title": "Fix addition", "description": "Correct add() and run tests.",
                "role": "python_developer", "dependencies": [],
            }]})
            self.progress({"event": "task_started", "task_index": 1, "total_tasks": 1,
                           "title": "Fix addition", "description": "Correct add() and run tests.",
                           "role": "python_developer", "branch": "workforce/task-123", "dependencies": []})
            self.progress({"event": "diff_ready", "task": "Fix addition", "ok": True,
                           "has_changes": True, "diff": "+    return a + b\n", "truncated": False})
            self.progress({"event": "qa_finished", "task": "Fix addition", "ok": True,
                           "output": "1 passed"})
            self.progress({"event": "review_finished", "task": "Fix addition", "approved": True,
                           "findings": "Change is correct."})
            self.progress({"event": "task_completed", "task_index": 1, "total_tasks": 1,
                           "title": "Fix addition", "role": "python_developer",
                           "branch": "workforce/task-123", "qa_ok": True, "review_ok": True})
            return {"results": [{"status": "completed"}], "report": "verified"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, ["run", "Fix addition"])

    assert result.exit_code == 0, result.output
    for expected in ("Proposed task breakdown", "python_developer", "Fix addition",
                     "[Changes]", "return a + b", "[QA] PASSED", "[Review] APPROVED",
                     "COMPLETED", "Workflow state: completed"):
        assert expected in result.output


def test_publish_branch_flag_is_explicit_and_forwarded_to_graph(setup_cli, monkeypatch):
    runner, _, _ = setup_cli
    observed = []

    class Graph:
        def __init__(self, *args):
            self.publish_to_source = False
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "verified"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    default_run = runner.invoke(cli.app, ["run", "objective"])
    assert default_run.exit_code == 0, default_run.output
    assert observed[-1].publish_to_source is False

    publish_run = runner.invoke(cli.app, ["run", "objective", "--publish-branch"])
    assert publish_run.exit_code == 0, publish_run.output
    assert observed[-1].publish_to_source is True


def test_direct_worktree_requests_one_run_permission_and_is_forwarded(setup_cli, monkeypatch):
    runner, config, path = setup_cli
    config.allow_write = False
    config.allow_git = False
    config.allow_tests = False
    denied = runner.invoke(cli.app, ["run", "objective", "--direct-worktree"], input="n\n")
    assert denied.exit_code == 0
    assert "ONE-RUN HOST PERMISSION REQUEST" in denied.output
    assert Database(path).latest_run() is None

    observed = []

    class Graph:
        def __init__(self, *args):
            self.direct_worktree = False
            self.publish_to_source = False
            self.execution_config = args[2].config
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "verified"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, ["run", "objective", "--direct-worktree"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "ACTIVE CHECKOUT HOST MODE" in result.output
    assert observed[-1].direct_worktree is True
    assert observed[-1].execution_config.allow_write is True
    assert observed[-1].execution_config.allow_git is True
    assert observed[-1].execution_config.allow_tests is True
    assert config.allow_write is False and config.allow_git is False and config.allow_tests is False

    incompatible = runner.invoke(
        cli.app,
        ["run", "objective", "--direct-checkout", "--publish-branch"],
    )
    assert incompatible.exit_code == 2
    assert "only one" in incompatible.output

    invalid_test_scope = runner.invoke(
        cli.app,
        ["run", "objective", "--sandbox", "--direct-test-target", "tests/test_one.py"],
    )
    assert invalid_test_scope.exit_code == 2
    assert "requires --direct-worktree or --direct-checkout" in invalid_test_scope.output


def test_approved_spring_boot_style_run_initializes_empty_project_and_ephemeral_permissions(
    setup_cli, monkeypatch,
):
    runner, config, path = setup_cli
    empty_project = config.project_path.parent / "empty-spring-project"
    empty_project.mkdir()
    config.project_path = empty_project
    config.allow_write = False
    config.allow_git = False
    config.allow_tests = False
    observed = []

    class Graph:
        def __init__(self, *args):
            self.execution_config = args[2].config
            self.direct_checkout = False
            self.direct_worktree = False
            self.publish_to_source = False
            self.requested_read_only_mode = False
            self.conversation_context = ""
            self.resume_context = None
            self.resume_checkpoint = None
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "base project created"}

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), ReadyModel()))
    monkeypatch.setattr(cli, "WorkforceGraph", Graph)

    result = runner.invoke(
        cli.app,
        ["run", "saat ini aku ingin membuat base project Spring Boot kalkulator"],
        input="y\n",
    )

    assert result.exit_code == 0, result.output
    assert "initialize a local Git repository" in result.output
    assert (empty_project / ".git").is_dir()
    assert subprocess.run(
        ["git", "-C", str(empty_project), "rev-parse", "HEAD"],
        capture_output=True, check=False,
    ).returncode == 0
    assert observed[-1].execution_config.allow_write is True
    assert observed[-1].execution_config.allow_git is True
    assert observed[-1].execution_config.allow_tests is True
    assert config.allow_write is False and config.allow_git is False and config.allow_tests is False


def test_direct_checkout_flag_is_forwarded_to_graph(setup_cli, monkeypatch):
    runner, config, _ = setup_cli
    config.allow_write = True
    config.allow_git = True
    config.allow_tests = True
    observed = []

    class Graph:
        def __init__(self, *args):
            self.direct_checkout = False
            self.direct_worktree = False
            self.publish_to_source = False
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "verified"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, ["run", "objective", "--direct-checkout"])

    assert result.exit_code == 0, result.output
    assert "ACTIVE CHECKOUT HOST MODE" in result.output
    assert observed[-1].direct_checkout is True
    assert observed[-1].direct_worktree is False


def test_default_run_uses_active_checkout_without_creating_branch_or_worktree(setup_cli, monkeypatch):
    runner, config, _ = setup_cli
    config.sandbox_image = None
    observed = []

    class Graph:
        def __init__(self, *args):
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "verified"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, ["run", "Implement a small change"])

    assert result.exit_code == 0, result.output
    assert "ACTIVE CHECKOUT HOST MODE" in result.output
    assert observed[-1].direct_checkout is True
    assert observed[-1].direct_worktree is False
    assert observed[-1].publish_to_source is False


def test_analysis_only_default_run_needs_no_write_git_or_test_permissions(setup_cli, monkeypatch):
    runner, config, _ = setup_cli
    config.sandbox_image = None
    config.allow_write = False
    config.allow_git = False
    config.allow_tests = False
    observed = []

    class Graph:
        def __init__(self, *args):
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "read-only findings"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, [
        "run", "Pelajari repository dan diskusi dulu saja, jangan lakukan perubahan apapun",
    ])

    assert result.exit_code == 0, result.output
    assert "READ-ONLY HOST INSPECTION" in result.output
    assert observed[-1].direct_checkout is True
    assert observed[-1].direct_worktree is False


def test_conversational_question_returns_without_creating_workflow_or_task(setup_cli, monkeypatch):
    runner, config, path = setup_cli

    class Model(ReadyModel):
        def complete(self, system, prompt):
            if "Classify the user's latest intent" in system:
                return '{"category":"QUESTION_ANSWERING","confidence":0.99}'
            return '{"response":"Kesimpulannya, parser belum memvalidasi masukan."}'

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), Model()))

    class ForbiddenGraph:
        def __init__(self, *args):
            pytest.fail("Conversational request must not activate workflow graph")

    monkeypatch.setattr(cli, "WorkforceGraph", ForbiddenGraph)
    result = runner.invoke(cli.app, ["run", "Apa kesimpulannya?"])

    assert result.exit_code == 0, result.output
    assert "Kesimpulannya" in result.output
    db = Database(path)
    assert db.latest_run() is None
    assert not db.list_tasks()
    thread = db.latest_conversation(str(config.project_path.resolve()))
    assert [turn["role"] for turn in db.conversation_turns(thread["id"])] == ["user", "assistant"]


def test_followup_reuses_persisted_thread_after_cli_service_reopen(setup_cli, monkeypatch):
    runner, config, path = setup_cli
    prompts = []

    class Model(ReadyModel):
        def complete(self, system, prompt):
            prompts.append((system, prompt))
            if "Classify the user's latest intent" in system:
                return '{"category":"FOLLOW_UP","confidence":0.99}'
            return '{"response":"Temuan sebelumnya: parser tidak memvalidasi masukan."}'

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), Model()))

    class ForbiddenGraph:
        def __init__(self, *args):
            pytest.fail("A contextual follow-up must not activate workflow graph")

    monkeypatch.setattr(cli, "WorkforceGraph", ForbiddenGraph)
    first = runner.invoke(cli.app, ["run", "Jelaskan temuan analisis sebelumnya.", "--new-conversation"])
    assert first.exit_code == 0, first.output
    thread_id = Database(path).latest_conversation(str(config.project_path.resolve()))["id"]

    second = runner.invoke(cli.app, ["run", "Jadi apa kesimpulannya?"])

    assert second.exit_code == 0, second.output
    assert thread_id in second.output
    assert "Jelaskan temuan analisis sebelumnya." in prompts[-2][1]
    assert "Temuan sebelumnya: parser tidak memvalidasi masukan." in prompts[-1][1]
    turns = Database(path).conversation_turns(thread_id, limit=10)
    assert len(turns) == 4
    assert turns[-2]["content"] == "Jadi apa kesimpulannya?"


def test_conversation_id_cannot_be_used_from_a_different_project_scope(setup_cli):
    runner, _, path = setup_cli
    db = Database(path)
    other_thread = db.create_conversation("/some/other/project")

    result = runner.invoke(cli.app, ["run", "Lanjutkan diskusi", "--conversation-id", other_thread["id"]])

    assert result.exit_code == 2
    assert "not found in the configured project scope" in result.output
    assert db.latest_run() is None


def test_testing_intent_runs_only_pytest_and_persists_evidence(setup_cli, monkeypatch):
    runner, config, path = setup_cli
    operations = []

    class Model(ReadyModel):
        def complete(self, system, prompt):
            if "Classify the user's latest intent" in system:
                return '{"category":"TESTING","confidence":0.99}'
            return '{"response":"Test suite selesai: 2 pengujian lulus."}'

    class Executor:
        def run(self, workspace, operation, **arguments):
            operations.append((workspace, operation, arguments))
            from types import SimpleNamespace
            return SimpleNamespace(stdout=b"2 passed", stderr=b"", exit_code=0, timed_out=False)

    class Checkout:
        def __init__(self, repository, **kwargs):
            self.executor = Executor()

        def preflight(self):
            return None

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), Model()))
    monkeypatch.setattr(cli, "DirectCheckoutBranches", Checkout)

    class ForbiddenGraph:
        def __init__(self, *args):
            pytest.fail("Test-only request must not invoke a coding workflow")

    monkeypatch.setattr(cli, "WorkforceGraph", ForbiddenGraph)
    result = runner.invoke(cli.app, ["run", "Jalankan seluruh testing."], input="y\n")

    assert result.exit_code == 0, result.output
    assert "2 pengujian lulus" in result.output
    assert operations == [(config.project_path, "pytest", {"target": "."})]
    db = Database(path)
    assert db.latest_run().status == WorkflowStatus.COMPLETED
    assert "2 passed" in db.latest_run().report
    assert not db.list_tasks()


def test_testing_intent_can_be_approved_once_without_persistently_enabling_allow_tests(setup_cli, monkeypatch):
    runner, config, path = setup_cli
    config.allow_tests = False
    operations = []

    class Model(ReadyModel):
        def complete(self, system, prompt):
            if "Classify the user's latest intent" in system:
                return '{"category":"TESTING","confidence":0.99}'
            return '{"response":"Test result recorded."}'

    class Executor:
        def run(self, workspace, operation, **arguments):
            operations.append((workspace, operation, arguments))
            from types import SimpleNamespace
            return SimpleNamespace(stdout=b"2 passed", stderr=b"", exit_code=0, timed_out=False)

    class Checkout:
        def __init__(self, repository, **kwargs):
            self.executor = Executor()

        def preflight(self):
            return None

    monkeypatch.setattr(cli, "DirectCheckoutBranches", Checkout)
    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), Model()))
    result = runner.invoke(cli.app, ["run", "Jalankan seluruh testing."], input="y\n")

    assert result.exit_code == 0, result.output
    assert "allow_tests is disabled" in result.output
    assert operations == [(config.project_path, "pytest", {"target": "."})]
    assert config.allow_tests is False
    assert Database(path).latest_run().status == WorkflowStatus.COMPLETED


def test_declining_test_only_host_execution_creates_no_run(setup_cli, monkeypatch):
    runner, config, path = setup_cli
    config.allow_tests = False

    class Model(ReadyModel):
        def complete(self, system, prompt):
            return '{"category":"TESTING","confidence":0.99}'

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), Model()))
    result = runner.invoke(cli.app, ["run", "Jalankan seluruh testing."], input="n\n")

    assert result.exit_code == 0, result.output
    assert "no workflow run was created" in result.output
    assert Database(path).latest_run() is None
    assert not Database(path).list_tasks()


def test_testing_intent_still_requires_explicit_confirmation_when_allow_tests_enabled(setup_cli, monkeypatch):
    runner, config, path = setup_cli
    config.allow_tests = True

    class Model(ReadyModel):
        def complete(self, system, prompt):
            return '{"category":"TESTING","confidence":0.99}'

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), Model()))
    result = runner.invoke(cli.app, ["run", "Jalankan seluruh testing."], input="n\n")

    assert result.exit_code == 0
    assert "Test execution was not approved" in result.output
    assert Database(path).latest_run() is None


def test_host_dynamic_analysis_requires_allow_tests_permission(setup_cli, monkeypatch):
    runner, config, path = setup_cli
    config.allow_tests = False

    class Model(ReadyModel):
        def complete(self, system, prompt):
            if "Classify the user's latest intent" in system:
                return '{"category":"CODE_INVESTIGATION","confidence":0.99}'
            pytest.fail("Host dynamic analysis must be blocked by allow_tests before investigation")

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), Model()))
    result = runner.invoke(cli.app, [
        "run", "Pelajari arsitektur", "--dynamic-analysis", "--new-conversation",
    ])

    assert result.exit_code == 1
    assert "allow_tests=true" in result.output
    assert Database(path).latest_run() is None


def test_dynamic_analysis_is_limited_to_investigation_and_passed_to_graph(setup_cli, monkeypatch):
    runner, config, path = setup_cli
    observed = []

    class Model(ReadyModel):
        def complete(self, system, prompt):
            if "Classify the user's latest intent" in system:
                return '{"category":"CODE_INVESTIGATION","confidence":0.99}'
            return '{"category":"CODE_IMPLEMENTATION","confidence":0.99}'

    class Graph:
        def __init__(self, *args):
            self.dynamic_analysis = False
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "investigated"}

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), Model()))
    monkeypatch.setattr(cli, "WorkforceGraph", Graph)

    result = runner.invoke(cli.app, ["run", "Pelajari arsitektur", "--sandbox", "--dynamic-analysis"])

    assert result.exit_code == 0, result.output
    assert observed[-1].dynamic_analysis is True
    rejected = runner.invoke(cli.app, [
        "run", "Implementasikan perubahan", "--sandbox", "--dynamic-analysis",
    ])
    assert rejected.exit_code == 2
    assert "dynamic-analysis" in rejected.output


def test_dynamic_analysis_host_mode_rejects_non_checkout_workflow_modes(setup_cli):
    runner, _, path = setup_cli

    result = runner.invoke(cli.app, [
        "run", "Pelajari arsitektur", "--publish-branch", "--dynamic-analysis",
    ])

    assert result.exit_code == 2
    assert "--direct-checkout" in result.output
    assert Database(path).latest_run() is None


def test_direct_host_dynamic_analysis_requires_explicit_y_confirmation(setup_cli, monkeypatch):
    runner, config, path = setup_cli
    observed = []

    class Model(ReadyModel):
        def complete(self, system, prompt):
            if "Classify the user's latest intent" in system:
                return '{"category":"CODE_INVESTIGATION","confidence":0.99}'
            return '{"response":"The repository was inspected in main.py and src/app.py."}'

    class Graph:
        def __init__(self, *args):
            self.dynamic_analysis = False
            self.dynamic_analysis_host = False
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "host probe complete"}

    monkeypatch.setattr(cli, "services", lambda: (config, Database(path), Model()))
    monkeypatch.setattr(cli, "WorkforceGraph", Graph)

    denied = runner.invoke(cli.app, ["run", "Pelajari arsitektur", "--dynamic-analysis"], input="n\n")

    assert denied.exit_code == 0, denied.output
    assert "HOST CODE EXECUTION WARNING" in denied.output
    assert not observed
    assert Database(path).latest_run() is None

    approved = runner.invoke(cli.app, ["run", "Pelajari arsitektur", "--dynamic-analysis"], input="y\n")

    assert approved.exit_code == 0, approved.output
    assert observed[-1].dynamic_analysis is True
    assert observed[-1].dynamic_analysis_host is True
    assert "HOST CODE EXECUTION WARNING" in approved.output


def test_repository_checkpoint_list_and_resume_context(setup_cli, monkeypatch):
    runner, config, db_path = setup_cli
    database = Database(db_path)
    config.allow_write = True
    config.allow_git = True
    config.allow_tests = True
    checkpoint_id = RepositoryCheckpoints(config.project_path, database).create({
        "run_id": "old-run",
        "status": "completed",
        "branch": "main",
        "head": "a" * 40,
        "objective": "Investigate model promotion",
        "continuation_context": "Previous context: the evidence verifier is still missing.",
        "tasks": [],
    })

    listed = runner.invoke(cli.app, ["checkpoints"])
    assert listed.exit_code == 0, listed.output
    assert checkpoint_id in listed.output

    observed = []

    class Graph:
        def __init__(self, *args):
            self.direct_checkout = False
            self.direct_worktree = False
            self.publish_to_source = False
            self.resume_context = None
            self.resume_checkpoint = None
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "continued"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    resumed = runner.invoke(cli.app, [
        "run", "Continue the model investigation", "--direct-checkout",
        "--resume-checkpoint", checkpoint_id,
    ])

    assert resumed.exit_code == 0, resumed.output
    assert observed[-1].resume_checkpoint["checkpoint_id"] == checkpoint_id
    assert "Previous context" in observed[-1].resume_context


def test_learning_status_and_forget_are_project_scoped(setup_cli):
    runner, config, db_path = setup_cli
    config.project_learning_enabled = True
    database = Database(db_path)
    database.record_project_experience(
        project_root=str(config.project_path.resolve()), task_id="task-memory", run_id="run-memory",
        employee="python_developer", objective="Improve test coverage", title="Add tests",
        description="Add regression tests", outcome="verified", summary="Tests passed",
    )
    database.save_model_training_example(
        project_root=str(config.project_path.resolve()), task_id="verified-patch", run_id="run-memory",
        prompt="Update test", completion="test diff", review_approved=True, qa_passed=True,
    )
    store = RepositoryCheckpoints(config.project_path, database)
    checkpoint_id = store.create({"status": "completed", "objective": "recent task",
                                  "continuation_context": "private context"})

    status = runner.invoke(cli.app, ["learning", "status"])
    assert status.exit_code == 0, status.output
    assert "enabled" in status.output and "1" in status.output
    assert "Verified model-training examples: 1" in status.output

    forgotten = runner.invoke(cli.app, ["learning", "forget"])
    assert forgotten.exit_code == 0, forgotten.output
    assert "1 learned examples" in forgotten.output
    assert "1 training examples" in forgotten.output
    assert database.project_experience_count(str(config.project_path.resolve())) == 0
    assert database.model_training_example_count(str(config.project_path.resolve())) == 0
    assert database.latest_repository_checkpoint(str(config.project_path.resolve())) is None
    assert store.list() == []
    assert checkpoint_id not in forgotten.output


def test_manual_learning_imports_checkpoint_tasks_as_references(setup_cli):
    runner, config, db_path = setup_cli
    database = Database(db_path)
    checkpoint_id = RepositoryCheckpoints(config.project_path, database).create({
        "run_id": "past-run", "status": "completed", "branch": "main", "head": "c" * 40,
        "objective": "Add a stock prediction test",
        "continuation_context": "Previous context is not itself model training.",
        "tasks": [{
            "task_id": "past-task", "title": "Test stock predictions",
            "description": "Validate next-day stock forecast output.",
            "role": "qa_engineer", "status": "completed",
            "result": "Review approved and targeted tests passed.",
        }],
    })

    result = runner.invoke(cli.app, ["learning", "train", checkpoint_id])

    assert result.exit_code == 0, result.output
    assert "Imported 1 task examples" in result.output
    assert "weights were not modified" in result.output
    examples = database.relevant_project_experiences(
        project_root=str(config.project_path.resolve()), employee="qa_engineer",
        query="stock prediction forecast", limit=1,
    )
    assert examples[0]["outcome"] == "verified"
    assert examples[0]["description"] == "Validate next-day stock forecast output."


def test_model_training_export_requires_verified_examples_and_writes_private_splits(setup_cli):
    runner, config, db_path = setup_cli
    database = Database(db_path)
    project_root = str(config.project_path.resolve())
    for index in range(5):
        database.save_model_training_example(
            project_root=project_root, task_id=f"verified-{index}", run_id=f"run-{index}",
            prompt=f"Implement verified change {index}", completion=f"diff {index}",
            review_approved=True, qa_passed=True,
        )

    result = runner.invoke(cli.app, ["model-training", "export", "--min-examples", "5"])

    assert result.exit_code == 0, result.output
    train_path = config.project_path / ".workforce" / "training" / "train.jsonl"
    valid_path = config.project_path / ".workforce" / "training" / "valid.jsonl"
    train_records = [json.loads(line) for line in train_path.read_text(encoding="utf-8").splitlines()]
    valid_records = [json.loads(line) for line in valid_path.read_text(encoding="utf-8").splitlines()]
    assert len(train_records) == 4 and len(valid_records) == 1
    assert train_records[0]["messages"][0]["role"] == "user"
    assert train_records[0]["messages"][1]["role"] == "assistant"
    assert stat.S_IMODE(train_path.stat().st_mode) == 0o600
    ignored = subprocess.run(["git", "-C", str(config.project_path), "check-ignore", "-q",
                              ".workforce/training/train.jsonl"], check=False)
    assert ignored.returncode == 0


def test_model_training_export_fails_below_minimum(setup_cli):
    runner, _, _ = setup_cli
    result = runner.invoke(cli.app, ["model-training", "export"])

    assert result.exit_code == 1
    assert "Not enough verified examples" in result.output


def test_model_training_cli_requires_explicit_inputs(setup_cli):
    runner, _, _ = setup_cli
    assert "--base-model" in runner.invoke(cli.app, ["model-training", "train"]).output
    assert "--candidate-id" in runner.invoke(cli.app, ["model-training", "evaluate"]).output
    assert "--candidate-id" in runner.invoke(cli.app, ["model-training", "promote"]).output


def test_model_training_cli_promotes_only_after_confirmation(setup_cli, monkeypatch):
    runner, _, _ = setup_cli
    calls = []
    monkeypatch.setattr(cli.ModelTrainer, "get", lambda self, candidate_id:
                        {"candidate_id": candidate_id, "candidate_name": "my-model"})
    monkeypatch.setattr(cli.ModelTrainer, "promote", lambda self, candidate:
                        calls.append(candidate) or {"ollama_name": "my-model"})
    args = ["model-training", "promote", "--candidate-id", "candidate"]
    assert runner.invoke(cli.app, args, input="n\n").exit_code != 0
    assert not calls
    result = runner.invoke(cli.app, args, input="y\n")
    assert result.exit_code == 0, result.output
    assert len(calls) == 1 and "configured model unchanged" in result.output


def test_model_training_cli_full_workflow(setup_cli, monkeypatch):
    runner, config, db_path = setup_cli
    database = Database(db_path)
    for index in range(5):
        database.save_model_training_example(
            project_root=str(config.project_path.resolve()), task_id=f"task-{index}", run_id=None,
            prompt=f"prompt {index}", completion=f"completion {index}",
            review_approved=True, qa_passed=True,
        )
    monkeypatch.setattr(cli.ModelTrainer, "_executable", staticmethod(lambda name: f"/bin/{name}"))
    calls = []

    def run(args, timeout, cwd=None):
        calls.append(args)
        if "--train" in args:
            Path(args[args.index("--adapter-path") + 1]).mkdir()
        elif args[0].endswith("mlx_lm.fuse"):
            Path(args[args.index("--save-path") + 1]).mkdir()
        elif "--test" in args:
            return "Test loss 1.000, Test ppl 2.718."
        return ""

    monkeypatch.setattr(cli.ModelTrainer, "_run", staticmethod(run))
    assert runner.invoke(cli.app, ["model-training", "export", "--min-examples", "5"]).exit_code == 0
    result = runner.invoke(cli.app, ["model-training", "train", "--base-model", "mlx/example"])
    assert result.exit_code == 0, result.output
    candidate = cli.ModelTrainer(config.project_path, "unused", "workforce-trained").status()[0]
    candidate_id = candidate["candidate_id"]
    result = runner.invoke(cli.app, ["model-training", "evaluate", "--candidate-id", candidate_id])
    assert result.exit_code == 0 and "passed: True" in result.output
    result = runner.invoke(cli.app, ["model-training", "promote", "--candidate-id", candidate_id], input="y\n")
    assert result.exit_code == 0, result.output
    assert calls[-1][1] == "create"


def test_run_automatically_uses_latest_project_context(setup_cli, monkeypatch):
    runner, config, db_path = setup_cli
    config.project_learning_enabled = True
    database = Database(db_path)
    checkpoint_id = RepositoryCheckpoints(config.project_path, database).create({
        "status": "completed",
        "branch": "main",
        "head": "a" * 40,
        "objective": "Fix testing.md with previous command flags",
        "continuation_context": "The last task established the API contract.",
        "tasks": [{"title": "Update testing.md", "role": "python_developer",
               "status": "completed", "result": "The prior API contract was documented."}],
    })
    observed = []

    class Graph:
        def __init__(self, *args):
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "continued"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, ["run", "continue in this project"])

    assert result.exit_code == 0, result.output
    assert checkpoint_id in result.output
    assert "The prior API contract was documented." in observed[-1].resume_context
    assert "Fix testing.md" not in observed[-1].resume_context
    assert getattr(observed[-1], "resume_checkpoint", None) is None


def test_latest_checkpoint_is_loaded_even_when_auto_training_is_disabled(setup_cli, monkeypatch):
    runner, config, db_path = setup_cli
    config.project_learning_enabled = False
    database = Database(db_path)
    checkpoint_id = RepositoryCheckpoints(config.project_path, database).create({
        "status": "completed", "branch": "main", "head": "b" * 40,
        "objective": "Update testing.md", "continuation_context": "prior checkpoint context",
        "tasks": [{"title": "Update testing.md", "role": "python_developer",
               "status": "completed", "result": "Historical docs example passed review."}],
    })
    observed = []

    class Graph:
        def __init__(self, *args):
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "done"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, ["run", "fresh task"])

    assert result.exit_code == 0, result.output
    assert checkpoint_id in result.output
    assert "Historical docs example passed review." in observed[-1].resume_context


def test_checkpoint_resume_works_with_active_checkout_default(setup_cli, monkeypatch):
    runner, config, db_path = setup_cli
    checkpoint_id = RepositoryCheckpoints(config.project_path, Database(db_path)).create({
        "status": "completed", "branch": "main", "head": "b" * 40,
        "objective": "prior", "continuation_context": "prior context", "tasks": [],
    })
    observed = []

    class Graph:
        def __init__(self, *args):
            self.direct_checkout = False
            self.resume_context = None
            self.resume_checkpoint = None
            observed.append(self)

        def invoke(self, objective):
            return {"results": [{"status": "completed"}], "report": "resumed"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, ["run", "continue", "--resume-checkpoint", checkpoint_id])
    assert result.exit_code == 0, result.output
    assert observed[-1].direct_checkout is True
    assert observed[-1].resume_checkpoint["checkpoint_id"] == checkpoint_id


def test_missing_graph_results_must_not_claim_completion(setup_cli, monkeypatch):
    # Mocked graph tests bookkeeping, not isolation or acceptance of a real run.
    runner, _, path = setup_cli

    class Graph:
        def __init__(self, *args):
            pass

        def invoke(self, objective):
            return {"report": "no task evidence"}

    monkeypatch.setattr(cli, "WorkforceGraph", Graph)
    result = runner.invoke(cli.app, ["run", "objective"])
    assert result.exit_code != 0
    assert Database(path).latest_run().status == WorkflowStatus.FAILED
