import json
import multiprocessing
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

import pytest
from typer.testing import CliRunner

from workforce import cli
from workforce.core.config import WorkforceConfig
from workforce.core.schemas import ApprovalRequest, Message, Task, TaskStatus, WorkflowStatus
from workforce.persistence.database import Database, RunAlreadyActive, RunNotActive


def _lock_contender(path, start, ready, outcomes):
    db = Database(Path(path))
    ready.put(True)
    if not start.wait(20):
        raise TimeoutError("Contenders were not released")
    try:
        run, token = db.acquire_run("simultaneous run")
        outcomes.put(("acquired", run.id, token))
    except RunAlreadyActive:
        outcomes.put(("busy", None, None))


def _crash_owner(path, pipe):
    db = Database(Path(path))
    run, token = db.acquire_run("interrupted run")
    task = Task(title="In progress", description="Committed before crash", status=TaskStatus.RUNNING)
    db.save_task(task)
    db.add_memory("developer", "committed memory", task_id=task.id)
    db.add_message(Message(task_id=task.id, sender="director", recipient="developer",
                           content="committed message"))
    connection = db.connect()
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("UPDATE tasks SET title=? WHERE id=?", ("uncommitted", task.id))
    connection.execute("INSERT INTO events(task_id, kind, details) VALUES(?,?,?)",
                       (task.id, "uncommitted", "{}"))
    pipe.send((run.id, token, task.id))
    # Keep an actual uncommitted transaction open until the parent terminates us.
    pipe.recv()


def test_task_approval_and_event_round_trip_to_fresh_connections(tmp_path):
    path = tmp_path / "state.sqlite"
    db = Database(path)
    task = Task(title="Original", description="Unicode π", dependencies=["first", "second"])
    db.save_task(task)
    original_created = task.created_at
    task.title = "Updated"
    task.status = TaskStatus.APPROVAL
    task.result = "partial result"
    task.revision_count = 2
    db.save_task(task)
    approval = ApprovalRequest(task_id=task.id, action="manual_qa_verification",
                               details={"items": ["test", "review"]})
    db.save_approval(approval)
    db.event("awaiting_review", {"detail": "evidence"}, task.id)

    reopened = Database(path)
    persisted = reopened.get_task(task.id)
    assert persisted is not None
    assert persisted.model_dump(mode="json") == task.model_dump(mode="json")
    assert persisted.created_at == original_created
    assert reopened.list_tasks() == [persisted]
    assert reopened.get_task("missing") is None
    assert reopened.pending_approvals()[0]["decision"] == "pending"
    assert json.loads(reopened.approvals_for_task(task.id)[0]["details"]) == approval.details
    assert json.loads(reopened.recent_events()[0]["details"]) == {"detail": "evidence"}
    with sqlite3.connect(path) as raw:
        assert raw.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert raw.execute("SELECT status FROM tasks WHERE id=?", (task.id,)).fetchone() == (
            "approval",
        )


def test_foreign_key_failure_does_not_persist_message_or_approval(tmp_path):
    path = tmp_path / "state.sqlite"
    db = Database(path)
    with pytest.raises(sqlite3.IntegrityError):
        db.add_message(Message(task_id="missing", sender="a", recipient="b", content="orphan"))
    with pytest.raises(sqlite3.IntegrityError):
        db.save_approval(ApprovalRequest(task_id="missing", action="manual_qa_verification"))
    reopened = Database(path)
    assert reopened.messages("missing") == []
    assert reopened.pending_approvals() == []


def test_simultaneous_processes_allow_exactly_one_run(tmp_path):
    path = tmp_path / "state.sqlite"
    Database(path)
    ctx = multiprocessing.get_context("spawn")
    start, ready, outcomes = ctx.Event(), ctx.Queue(), ctx.Queue()
    processes = [ctx.Process(target=_lock_contender, args=(str(path), start, ready, outcomes))
                 for _ in range(5)]
    try:
        for process in processes:
            process.start()
        for _ in processes:
            assert ready.get(timeout=30)
        start.set()
        results = [outcomes.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=30)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=10)
        ready.close()
        outcomes.close()

    winners = [result for result in results if result[0] == "acquired"]
    assert len(winners) == 1
    assert sum(result[0] == "busy" for result in results) == 4
    _, run_id, token = winners[0]
    reopened = Database(path)
    assert reopened.active_run().id == run_id
    assert "owner_token" not in reopened.active_run().model_dump()
    with pytest.raises(RunNotActive):
        reopened.finalize_run(run_id, "not-the-owner", WorkflowStatus.COMPLETED)
    with pytest.raises(RunAlreadyActive):
        reopened.acquire_run("still locked")
    with sqlite3.connect(path) as raw, pytest.raises(sqlite3.IntegrityError):
        raw.execute("""INSERT INTO workflow_runs
            (id, objective, status, owner_token, owner_pid, owner_host, started_at)
            VALUES ('extra', 'bypass', 'running', 'secret', 1, 'host', '2026-01-01')""")
    reopened.finalize_run(run_id, token, WorkflowStatus.COMPLETED, report="done")
    assert Database(path).get_run(run_id).report == "done"
    assert Database(path).active_run() is None


def test_cancellation_request_survives_reopen_but_does_not_release_lock(tmp_path):
    path = tmp_path / "state.sqlite"
    owner = Database(path)
    run, token = owner.acquire_run("cancel cooperatively")
    request = Database(path).request_cancellation()
    assert request.id == run.id and request.cancellation_requested
    reopened = Database(path)
    assert reopened.cancellation_requested(run.id)
    assert reopened.active_run().id == run.id
    with pytest.raises(RunAlreadyActive):
        reopened.acquire_run("blocked until acknowledgement")
    owner.finalize_run(run.id, token, WorkflowStatus.CANCELLED, report="acknowledged")
    finished = Database(path).get_run(run.id)
    assert finished.status == WorkflowStatus.CANCELLED
    assert finished.cancellation_requested and finished.report == "acknowledged"
    with pytest.raises(RunNotActive):
        reopened.cancellation_requested(run.id)
    assert reopened.request_cancellation() is None


def test_simultaneous_writes_to_distinct_records_are_persisted(tmp_path):
    path = tmp_path / "state.sqlite"
    Database(path)
    workers = 8
    barrier = Barrier(workers)

    def write(index):
        db = Database(path)
        task = Task(title=f"task-{index}", description="concurrent writer")
        barrier.wait(timeout=20)
        db.save_task(task)
        db.add_memory("dev", f"memory-{index}", task_id=task.id)
        db.add_message(Message(task_id=task.id, sender="director", recipient="dev",
                               content=f"message-{index}"))
        return task.id

    with ThreadPoolExecutor(max_workers=workers) as pool:
        task_ids = list(pool.map(write, range(workers)))
    db = Database(path)
    assert {task.id for task in db.list_tasks()} == set(task_ids)
    assert {row["content"] for row in db.memories("dev")} == {
        f"memory-{i}" for i in range(workers)
    }
    assert {db.messages(task_id)[0].content for task_id in task_ids} == {
        f"message-{i}" for i in range(workers)
    }


def test_process_death_rolls_back_uncommitted_work_and_requires_manual_recovery(tmp_path):
    path = tmp_path / "state.sqlite"
    Database(path)
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=_crash_owner, args=(str(path), child))
    try:
        process.start()
        child.close()
        assert parent.poll(30), "Child did not reach its uncommitted transaction"
        run_id, token, task_id = parent.recv()
        process.terminate()
        process.join(timeout=30)
        assert process.exitcode is not None and process.exitcode != 0
    finally:
        if process.is_alive():
            process.kill()
            process.join(timeout=10)
        parent.close()
        child.close()

    db = Database(path)
    assert db.get_task(task_id).title == "In progress"
    assert db.get_task(task_id).status == TaskStatus.RUNNING
    assert db.recent_events() == []
    assert db.memories("developer")[0]["content"] == "committed memory"
    assert db.messages(task_id)[0].content == "committed message"
    assert db.active_run().id == run_id
    with pytest.raises(RunAlreadyActive):
        db.acquire_run("not automatically unlocked")
    assert not db.abandon_run("incorrect-id")
    assert db.abandon_run(run_id)  # Owner process was joined above; no work was started by it.
    abandoned = Database(path).get_run(run_id)
    assert abandoned.status == WorkflowStatus.ABANDONED
    assert abandoned.finished_at is not None
    assert db.get_task(task_id).status == TaskStatus.RUNNING  # No automatic task recovery.
    new_run, new_token = db.acquire_run("next run")
    with pytest.raises(RunNotActive):
        db.finalize_run(run_id, token, WorkflowStatus.COMPLETED)
    assert db.active_run().id == new_run.id
    db.finalize_run(new_run.id, new_token, WorkflowStatus.CANCELLED)


def test_interruption_finalizes_cli_run_without_calling_real_project(tmp_path, monkeypatch):
    db = Database(tmp_path / "state.sqlite")
    config = WorkforceConfig(state_dir=tmp_path, sandbox_image="sha256:" + "a" * 64,
                             allow_write=True, allow_git=True, allow_tests=True)

    class Model:
        def available(self):
            return True, "fake"

        def for_run(self, config):
            return self

    class InterruptedGraph:
        def __init__(self, *args):
            pass

        def invoke(self, objective):
            raise KeyboardInterrupt()

    monkeypatch.setattr(cli, "services", lambda: (config, db, Model()))
    monkeypatch.setattr(cli, "sandbox_runtime_status", lambda image: (bool(image), "mock sandbox ready"))
    monkeypatch.setattr(cli, "require_project", lambda config: tmp_path)
    monkeypatch.setattr(cli, "ProjectConnector", lambda *args: object())
    monkeypatch.setattr(cli, "WorkforceGraph", InterruptedGraph)
    result = CliRunner().invoke(cli.app, ["run", "interrupt test"])
    assert result.exit_code != 0
    run = Database(db.path).latest_run()
    assert run.status == WorkflowStatus.FAILED
    assert "KeyboardInterrupt" in run.error
    assert run.finished_at is not None
    assert Database(db.path).active_run() is None


def test_memory_and_messages_survive_reopen_with_scope_and_order_boundaries(tmp_path):
    path = tmp_path / "state.sqlite"
    db = Database(path)
    task = Task(title="One", description="one")
    other = Task(title="Two", description="two")
    db.save_task(task)
    db.save_task(other)
    db.add_memory("dev", "dev secret", task_id=task.id)
    db.add_memory("qa", "qa secret", task_id=other.id)
    db.add_memory("dev", "shared", shared=True, task_id=task.id)
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(23):
        db.add_message(Message(task_id=task.id, sender="director", recipient="qa",
                               content=f"{i:02}" + "x" * 2100, payload={"index": i},
                               created_at=timestamp))
    db.add_message(Message(task_id=task.id, sender="director", recipient="dev", content="other recipient"))
    db.add_message(Message(task_id=other.id, sender="director", recipient="qa", content="other task"))

    reopened = Database(path)
    assert [row["content"] for row in reopened.memories("qa")] == ["qa secret", "shared"]
    assert [row["content"] for row in reopened.memories("dev", scope="individual")] == ["dev secret"]
    assert [row["content"] for row in reopened.memories("qa", scope="shared")] == ["shared"]
    assert reopened.memories("qa", limit=0) == []
    messages = reopened.messages_for_recipient(task.id, "qa", limit=100)
    assert [message.content[:2] for message in messages] == [f"{i:02}" for i in range(3, 23)]
    assert all(len(message.content) == 2000 and message.payload == {} for message in messages)
    assert reopened.messages_for_recipient(task.id, "qa", limit=-1) == []
    assert reopened.messages_for_recipient(task.id, "' OR 1=1 --") == []
    full_messages = reopened.messages(task.id)
    assert len(full_messages) == 24
    assert full_messages[0].payload == {"index": 0}
    assert len(full_messages[0].content) == 2102