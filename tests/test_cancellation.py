import json
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from typer.testing import CliRunner

from workforce import cli
from workforce.core.config import WorkforceConfig
from workforce.core.employees import EMPLOYEES
from workforce.core.schemas import Task, ToolResult, WorkflowStatus
from workforce.orchestration.agent import EmployeeAgent
from workforce.persistence.database import Database, RunAlreadyActive, RunNotActive

TEST_IMAGE = "sha256:" + "a" * 64


def _compete_for_run(path, start, results):
    db = Database(Path(path))
    start.wait()
    try:
        run, token = db.acquire_run("concurrent objective")
        results.put(("acquired", run.id, token))
    except RunAlreadyActive:
        results.put(("busy", None, None))


def test_singleton_lock_across_processes_and_durable_state(tmp_path):
    path = tmp_path / "state.sqlite"
    Database(path)
    ctx = multiprocessing.get_context("spawn")
    start, results = ctx.Event(), ctx.Queue()
    processes = [ctx.Process(target=_compete_for_run, args=(str(path), start, results)) for _ in range(6)]
    try:
        for process in processes:
            process.start()
        start.set()
        outcomes = [results.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=30)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join()
        results.close()
    winners = [item for item in outcomes if item[0] == "acquired"]
    assert len(winners) == 1
    assert sum(item[0] == "busy" for item in outcomes) == 5
    _, run_id, token = winners[0]
    # Even though the winning process exited, the lock is never reset automatically.
    reopened = Database(path)
    assert reopened.active_run().id == run_id
    with pytest.raises(RunAlreadyActive):
        reopened.acquire_run("another")
    reopened.finalize_run(run_id, token, WorkflowStatus.COMPLETED, report="finished")
    persisted = Database(path).get_run(run_id)
    assert persisted.status == WorkflowStatus.COMPLETED
    assert persisted.report == "finished"
    assert persisted.finished_at is not None
    assert reopened.active_run() is None


def test_cancellation_and_owner_checked_finalization(tmp_path):
    db = Database(tmp_path / "state.sqlite")
    run, token = db.acquire_run("first")
    assert "owner_token" not in run.model_dump()
    assert db.request_cancellation().id == run.id
    assert db.request_cancellation().cancellation_requested
    assert db.cancellation_requested(run.id)
    with pytest.raises(RunNotActive):
        db.finalize_run(run.id, "incorrect", WorkflowStatus.COMPLETED)
    with pytest.raises(ValueError):
        db.finalize_run(run.id, token, WorkflowStatus.RUNNING)
    db.finalize_run(run.id, token, WorkflowStatus.COMPLETED)
    assert db.get_run(run.id).status == WorkflowStatus.COMPLETED
    assert db.get_run(run.id).cancellation_requested
    with pytest.raises(RunNotActive):
        db.cancellation_requested(run.id)
    assert db.request_cancellation() is None
    new_run, new_token = db.acquire_run("second")
    with pytest.raises(RunNotActive):
        db.finalize_run(run.id, token, WorkflowStatus.FAILED)
    assert db.active_run().id == new_run.id
    db.finalize_run(new_run.id, new_token, WorkflowStatus.CANCELLED)


def test_manual_recovery_is_exact_and_old_owner_cannot_release_new_run(tmp_path):
    db = Database(tmp_path / "state.sqlite")
    old, token = db.acquire_run("old")
    assert not db.abandon_run("wrong-id")
    assert db.active_run().id == old.id
    assert db.abandon_run(old.id)
    assert db.get_run(old.id).status == WorkflowStatus.ABANDONED
    with pytest.raises(RunNotActive):
        db.cancellation_requested(old.id)
    new, new_token = db.acquire_run("new")
    assert not db.abandon_run(old.id)
    with pytest.raises(RunNotActive):
        db.finalize_run(old.id, token, WorkflowStatus.COMPLETED)
    assert db.active_run().id == new.id
    db.finalize_run(new.id, new_token, WorkflowStatus.COMPLETED)


def test_stop_racing_finalization_never_modifies_a_later_run(tmp_path):
    db = Database(tmp_path / "state.sqlite")
    for _ in range(10):
        run, token = db.acquire_run("racing")
        barrier = Barrier(2)

        def stop(barrier=barrier):
            barrier.wait()
            return db.request_cancellation()

        def finish(barrier=barrier, run=run, token=token):
            barrier.wait()
            db.finalize_run(run.id, token, WorkflowStatus.COMPLETED)

        with ThreadPoolExecutor(max_workers=2) as pool:
            stop_future = pool.submit(stop)
            finish_future = pool.submit(finish)
            requested = stop_future.result()
            finish_future.result()
        assert requested is None or requested.id == run.id
        assert db.get_run(run.id).cancellation_requested == (requested is not None)
        later, later_token = db.acquire_run("later")
        assert not db.cancellation_requested(later.id)
        db.finalize_run(later.id, later_token, WorkflowStatus.COMPLETED)


class Model:
    def __init__(self, callback=None):
        self.calls = 0
        self.callback = callback

    def complete(self, system, prompt):
        self.calls += 1
        if self.callback:
            self.callback()
        return json.dumps({"tool": "write_file", "arguments": {"path": "a", "content": "x"}})


class Tools:
    def __init__(self, callback=None):
        self.calls = 0
        self.callback = callback

    def dispatch(self, tool, arguments):
        self.calls += 1
        if self.callback:
            self.callback()
        return ToolResult(ok=True, output="written")


def make_agent(db, model, tools, steps=2):
    return EmployeeAgent(EMPLOYEES["python_developer"], model, tools, steps, db)


def test_agent_cancels_before_first_model_call(tmp_path):
    db = Database(tmp_path / "state.sqlite")
    run, token = db.acquire_run("objective")
    db.request_cancellation()
    model, tools = Model(), Tools()
    result = make_agent(db, model, tools).execute(Task(title="t", description="d"), run_id=run.id)
    assert result.status == "cancelled"
    assert model.calls == tools.calls == 0
    db.finalize_run(run.id, token, WorkflowStatus.CANCELLED)


def test_agent_checks_after_blocking_model_before_tool(tmp_path):
    db = Database(tmp_path / "state.sqlite")
    run, token = db.acquire_run("objective")
    model, tools = Model(db.request_cancellation), Tools()
    result = make_agent(db, model, tools).execute(Task(title="t", description="d"), run_id=run.id)
    assert result.status == "cancelled"
    assert model.calls == 1 and tools.calls == 0
    db.finalize_run(run.id, token, WorkflowStatus.CANCELLED)


def test_agent_checks_after_last_tool_and_preserves_evidence(tmp_path):
    db = Database(tmp_path / "state.sqlite")
    run, token = db.acquire_run("objective")
    model, tools = Model(), Tools(db.request_cancellation)
    result = make_agent(db, model, tools, steps=1).execute(Task(title="t", description="d"), run_id=run.id)
    assert result.status == "cancelled"
    assert result.files_changed == ["a"]
    assert len(result.actions) == 1
    db.finalize_run(run.id, token, WorkflowStatus.CANCELLED)


def test_unlimited_agent_still_acknowledges_cancellation(tmp_path):
    db = Database(tmp_path / "state.sqlite")
    run, token = db.acquire_run("objective")
    model, tools = Model(), Tools(db.request_cancellation)
    result = make_agent(db, model, tools, steps=0).execute(Task(title="t", description="d"), run_id=run.id)
    assert result.status == "cancelled"
    assert model.calls == tools.calls == 1
    db.finalize_run(run.id, token, WorkflowStatus.CANCELLED)


def test_agent_rejects_missing_or_inactive_run(tmp_path):
    task = Task(title="t", description="d")
    with pytest.raises(ValueError):
        make_agent(None, Model(), Tools()).execute(task, run_id="missing")
    db = Database(tmp_path / "state.sqlite")
    with pytest.raises(RunNotActive):
        make_agent(db, Model(), Tools()).execute(task, run_id="missing")


def setup_cli(tmp_path, monkeypatch, graph_type):
    db = Database(tmp_path / "state.sqlite")
    cfg = WorkforceConfig(state_dir=tmp_path, sandbox_image=TEST_IMAGE,
                         allow_write=True, allow_git=True, allow_tests=True)

    class ReadyModel:
        def available(self):
            return True, "ready"

        def for_run(self, config):
            return self

    monkeypatch.setattr(cli, "services", lambda: (cfg, db, ReadyModel()))
    monkeypatch.setattr(cli, "sandbox_runtime_status", lambda image: (bool(image), "mock sandbox ready"))
    monkeypatch.setattr(cli, "require_project", lambda config: tmp_path)
    monkeypatch.setattr(cli, "ProjectConnector", lambda *args: object())
    monkeypatch.setattr(cli, "WorkforceGraph", graph_type)
    return db


def test_cli_stop_records_request_but_unintegrated_graph_is_not_cancelled(tmp_path, monkeypatch):
    class Graph:
        def __init__(self, *args):
            self.db = args[3]

        def invoke(self, objective):
            stop = CliRunner().invoke(cli.app, ["stop"])
            assert stop.exit_code == 0
            assert "Cancellation requested" in stop.output
            assert self.db.active_run().cancellation_requested
            return {"report": "finished despite request", "results": [{"status": "completed"}]}

    db = setup_cli(tmp_path, monkeypatch, Graph)
    result = CliRunner().invoke(cli.app, ["run", "do work"])
    assert result.exit_code == 0, result.output
    run = db.latest_run()
    assert run.id in result.output
    assert run.status == WorkflowStatus.COMPLETED
    assert run.cancellation_requested
    assert run.report == "finished despite request"
    assert "not acknowledged" in result.output
    assert db.active_run() is None
    assert run.id in CliRunner().invoke(cli.app, ["status"]).output


@pytest.mark.parametrize("outcome", ["error", "interrupt", "acknowledged"])
def test_cli_finalizes_on_exception_or_explicit_graph_acknowledgement(tmp_path, monkeypatch, outcome):
    class Graph:
        def __init__(self, *args):
            pass

        def invoke(self, objective):
            if outcome == "error":
                raise RuntimeError("provider failed")
            if outcome == "interrupt":
                raise KeyboardInterrupt()
            return {"cancelled": True, "report": "cancelled by graph"}

    db = setup_cli(tmp_path, monkeypatch, Graph)
    result = CliRunner().invoke(cli.app, ["run", "objective"])
    run = db.latest_run()
    assert db.active_run() is None
    assert run.finished_at is not None
    if outcome == "acknowledged":
        assert result.exit_code == 0
        assert run.status == WorkflowStatus.CANCELLED
    else:
        assert result.exit_code != 0
        assert run.status == WorkflowStatus.FAILED
        assert run.error


def test_cli_recover_requires_confirmation_and_exact_id(tmp_path, monkeypatch):
    db = setup_cli(tmp_path, monkeypatch, object)
    run, token = db.acquire_run("stale")
    runner = CliRunner()
    assert runner.invoke(cli.app, ["recover", "wrong"], input="y\n").exit_code != 0
    assert runner.invoke(cli.app, ["recover", run.id], input="n\n").exit_code != 0
    assert db.active_run().id == run.id
    result = runner.invoke(cli.app, ["recover", run.id], input="y\n")
    assert result.exit_code == 0
    assert "do not prove process identity" in result.output
    assert db.get_run(run.id).status == WorkflowStatus.ABANDONED
    with pytest.raises(RunNotActive):
        db.finalize_run(run.id, token, WorkflowStatus.COMPLETED)


def test_cli_rejects_active_run_and_stop_when_idle(tmp_path, monkeypatch):
    db = setup_cli(tmp_path, monkeypatch, object)
    runner = CliRunner()
    assert "No active workflow" in runner.invoke(cli.app, ["stop"]).output
    run, token = db.acquire_run("first")
    result = runner.invoke(cli.app, ["run", "second"])
    assert result.exit_code != 0
    assert run.id in result.output
    assert db.active_run().id == run.id
    db.finalize_run(run.id, token, WorkflowStatus.COMPLETED)


def test_cli_acknowledges_cancellation_before_graph_invocation(tmp_path, monkeypatch):
    class Graph:
        def __init__(self, *args):
            args[3].request_cancellation()

        def invoke(self, objective):
            pytest.fail("cancelled graph must not be invoked")

    db = setup_cli(tmp_path, monkeypatch, Graph)
    result = CliRunner().invoke(cli.app, ["run", "objective"])
    assert result.exit_code == 0
    assert db.latest_run().status == WorkflowStatus.CANCELLED
    assert db.active_run() is None


def test_cli_finalizes_if_graph_construction_fails(tmp_path, monkeypatch):
    class Graph:
        def __init__(self, *args):
            raise RuntimeError("initialization failed")

    db = setup_cli(tmp_path, monkeypatch, Graph)
    result = CliRunner().invoke(cli.app, ["run", "objective"])
    assert result.exit_code != 0
    assert db.latest_run().status == WorkflowStatus.FAILED
    assert "initialization failed" in db.latest_run().error
    assert db.active_run() is None