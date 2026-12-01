"""Opt-in live tests use synthetic data only and never bypass the execution gate."""

import os
import resource
import subprocess
import sys
import time

import pytest
from typer.testing import CliRunner

from workforce import cli
from workforce.core.config import WorkforceConfig
from workforce.core.employees import EMPLOYEES
from workforce.core.llm import OllamaProvider, parse_json_response
from workforce.core.schemas import Task
from workforce.execution.sandbox_workspace import SandboxWorkspace
from workforce.execution.tools import WorkspaceTools
from workforce.orchestration.agent import EmployeeAgent
from workforce.orchestration.connector import ProjectConnector
from workforce.orchestration.director import Director
from workforce.orchestration.graph import WorkforceGraph
from workforce.persistence.database import Database

pytestmark = pytest.mark.skipif(
    os.environ.get("WORKFORCE_LIVE_TEST") != "1",
    reason="Set WORKFORCE_LIVE_TEST=1 to run live local inference tests",
)


@pytest.fixture(scope="module")
def model():
    provider = OllamaProvider("http://127.0.0.1:11434", "qwen2.5-coder:3b", timeout=120,
                              context_tokens=4096, output_tokens=512,
                              max_input_bytes=24000, max_output_bytes=65536, num_threads=2)
    ready, detail = provider.available()
    assert ready, detail
    return provider


def test_live_inference_and_missing_model(model):
    missing = OllamaProvider("http://127.0.0.1:11434", "workforce-nonexistent-model:never", timeout=10,
                             context_tokens=4096, output_tokens=512,
                             max_input_bytes=24000, max_output_bytes=65536, num_threads=2)
    assert not missing.available()[0]
    for iteration in range(2):
        start = time.monotonic()
        result = parse_json_response(model.complete("Respond only in JSON.",
                                                     'Return {"ok": true}.'))
        duration = time.monotonic() - start
        print(f"LIVE inference {iteration + 1}: {duration:.3f}s; client_maxrss={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}")
        assert result.get("ok") is True


def test_live_director_plan(model):
    start = time.monotonic()
    tasks = Director(model).plan("Inspect a synthetic Python calculator and identify an addition defect; do not modify it.")
    print(f"LIVE director: {time.monotonic() - start:.3f}s; task_count={len(tasks)}")
    assert 1 <= len(tasks) <= 5
    assert all(task.role in EMPLOYEES and task.role != "director" for task in tasks)


def test_live_employee_read_only_tool_execution(model, tmp_path):
    (tmp_path / "sample.txt").write_text("synthetic fixture only\n")
    task = Task(title="Inspect sample", description="List files in the workspace with list_files, then report what you saw.")
    tools = WorkspaceTools(tmp_path, WorkforceConfig())
    start = time.monotonic()
    result = EmployeeAgent(EMPLOYEES["software_architect"], model, tools, 4).execute(task)
    print(f"LIVE employee: {time.monotonic() - start:.3f}s; status={result.status}; actions={len(result.actions)}")
    assert any(action["tool"] == "list_files" and action["ok"] for action in result.actions)
    assert result.status == "completed"


def test_live_employee_without_step_cap(model, tmp_path):
    (tmp_path / "sample.txt").write_text("synthetic fixture only\n")
    config = WorkforceConfig(workflow_max_model_calls=12, workflow_max_requested_tokens=12 * 4608)
    run_model = model.for_run(config)
    task = Task(title="Inspect sample", description="List files in the workspace with list_files, then report what you saw.")
    tools = WorkspaceTools(tmp_path, config)
    start = time.monotonic()
    try:
        result = EmployeeAgent(EMPLOYEES["software_architect"], run_model, tools, 0).execute(task)
    finally:
        print(f"LIVE unlimited-step employee: {time.monotonic() - start:.3f}s; calls={run_model.budget.snapshot().calls}")
    assert any(action["tool"] == "list_files" and action["ok"] for action in result.actions)
    assert result.status == "completed"


def test_live_acceptance_is_blocked_by_isolation_gate(model, tmp_path):
    repo = tmp_path / "disposable"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Disposable Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    (repo / "calculator.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "test_calculator.py").write_text("from calculator import add\ndef test_add():\n    assert add(2, 3) == 5\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "Initial test fixture"], check=True)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True,
                          capture_output=True, check=True).stdout.strip()
    # This is known, test-authored code executed by the test harness, not by the workforce.
    defect = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                            cwd=repo, capture_output=True, text=True, timeout=30, check=False,
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert defect.returncode != 0 and "test_add" in defect.stdout
    config = WorkforceConfig(project_path=repo, state_dir=tmp_path / "state", allow_git=True,
                             allow_write=True, allow_tests=True)
    db = Database(config.state_dir / "workforce.sqlite3")
    graph = WorkforceGraph(Director(model), model, ProjectConnector(config), db,
                           config.state_dir / "worktrees", max_steps=4, max_revisions=1)
    with pytest.raises(PermissionError, match="isolation"):
        graph.invoke("Fix the defect in the calculator and run the existing tests.")
    assert not db.list_tasks()
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True,
                          capture_output=True, check=True).stdout.strip() == head
    assert not (config.state_dir / "worktrees").exists()
    print("LIVE acceptance BLOCKED: isolation gate prevented planning and repository operations")


def test_live_workforce_repairs_disposable_bug_inside_sandbox(model, tmp_path, monkeypatch):
    image = os.environ.get("WORKFORCE_SANDBOX_IMAGE")
    assert image, "Set WORKFORCE_SANDBOX_IMAGE to a trusted local digest-pinned image with git and pytest"
    repo = tmp_path / "disposable-acceptance-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Disposable Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    (repo / "calculator.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "test_calculator.py").write_text(
        "from calculator import add\n"
        "def test_add_positive_integers():\n    assert add(2, 3) == 5\n"
        "def test_add_negative_integer():\n    assert add(-2, 3) == 1\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "calculator.py", "test_calculator.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "Add disposable calculator with known defect"], check=True)
    original_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                   check=True, text=True, capture_output=True).stdout.strip()

    state_dir = tmp_path / "workforce-state"
    state_dir.mkdir(mode=0o700)
    state_dir.chmod(0o700)
    config = WorkforceConfig(
        project_path=repo, state_dir=state_dir, sandbox_image=image,
        allow_read=True, allow_write=True, allow_git=True, allow_tests=True,
        max_agent_steps=0, max_revisions=2,
        workflow_max_model_calls=12, workflow_max_requested_tokens=12 * (4096 + 512),
    )
    database = Database(state_dir / "workforce.sqlite3")
    sandbox = SandboxWorkspace(image, timeout=120)
    qa_workspace = tmp_path / "precheck"
    qa_workspace.mkdir(mode=0o700)
    (qa_workspace / "calculator.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8")
    (qa_workspace / "test_calculator.py").write_text(
        "from calculator import add\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8")
    initial = sandbox.run(qa_workspace, "git_init")
    assert initial.exit_code == 0, initial.stderr.decode("utf-8", "replace")
    assert sandbox.run(qa_workspace, "git_stage", paths=["."]).exit_code == 0
    assert sandbox.run(qa_workspace, "git_commit", message="Disposable failing fixture").exit_code == 0
    # Verify the sandbox copy detects the pre-existing defect before asking the workforce.
    failing = sandbox.run(qa_workspace, "pytest", target="test_calculator.py")
    assert failing.exit_code != 0 and b"failed" in failing.stdout.lower()

    run_model = model.for_run(config)
    original_dispatch = WorkspaceTools.dispatch

    def trace_tool_dispatch(tools, name, arguments):
        result = original_dispatch(tools, name, arguments)
        print(f"LIVE tool {name} argument_keys={sorted(arguments)} ok={result.ok} "
              f"output={result.output[:180]!r}")
        return result

    monkeypatch.setattr(WorkspaceTools, "dispatch", trace_tool_dispatch)
    graph = WorkforceGraph(Director(run_model), run_model, ProjectConnector(config), database,
                           state_dir / "worktrees", max_steps=0, max_revisions=config.max_revisions)
    start = time.monotonic()
    result = graph.invoke(
        "Inspect this disposable Python calculator. Fix the bug so add correctly sums its two inputs. "
        "Run the existing pytest tests, fix failures, and report exactly what changed with evidence. "
        "Do not add deployment changes or modify unrelated files."
    )
    elapsed = time.monotonic() - start
    tasks = database.list_tasks()
    print(f"LIVE workforce acceptance: {elapsed:.2f}s; model_calls={run_model.budget.snapshot().calls}; "
          f"result={result.get('report')}; tasks={[{'role': t.role, 'status': str(t.status), 'branch': t.branch, 'error': t.error} for t in tasks]}")
    assert tasks, "Director did not persist any task"
    assert all(task.status == "completed" for task in tasks), result.get("report")
    assert all(task.branch and task.branch.startswith("workforce/") for task in tasks)

    run_root = next((state_dir / "worktrees").glob("*"))
    final_workspace = run_root / "source"
    final_head = sandbox.run(final_workspace, "git_head")
    final_branch = sandbox.run(final_workspace, "git_branch_current")
    final_status = sandbox.run(final_workspace, "git_status")
    checkout_main = sandbox.run(final_workspace, "git_checkout", branch="main")
    sandbox_baseline = sandbox.run(final_workspace, "git_head")
    checkout_task = sandbox.run(final_workspace, "git_checkout", branch=final_branch.stdout.decode().strip())
    final_diff = sandbox.run(final_workspace, "git_diff", base=sandbox_baseline.stdout.decode().strip())
    assert final_head.exit_code == final_branch.exit_code == final_status.exit_code == final_diff.exit_code == 0
    assert checkout_main.exit_code == sandbox_baseline.exit_code == checkout_task.exit_code == 0
    assert final_branch.stdout.decode().strip().startswith("workforce/")
    assert final_status.stdout.decode().strip() == f"## {final_branch.stdout.decode().strip()}"
    assert b"return a + b" in final_diff.stdout
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          check=True, text=True, capture_output=True).stdout.strip() == original_head
    assert (repo / "calculator.py").read_text(encoding="utf-8").endswith("return a - b\n")
    assert all(not task.error for task in tasks)


def test_live_cli_run_uses_sandbox_and_persists_results(model, tmp_path, monkeypatch):
    image = os.environ.get("WORKFORCE_SANDBOX_IMAGE")
    assert image, "Set WORKFORCE_SANDBOX_IMAGE to a trusted local digest-pinned image with git and pytest"
    repo = tmp_path / "cli-disposable-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Disposable CLI Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    (repo / "calculator.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "test_calculator.py").write_text(
        "from calculator import add\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "Initial disposable defect"], check=True)
    original_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                   check=True, text=True, capture_output=True).stdout.strip()

    state_dir = tmp_path / "cli-state"
    config = WorkforceConfig(
        project_path=repo, state_dir=state_dir, sandbox_image=image,
        ollama_base_url="http://127.0.0.1:11434", ollama_model="qwen2.5-coder:3b",
        ollama_context_tokens=4096, ollama_output_tokens=512, ollama_num_threads=2,
        allow_read=True, allow_write=True, allow_git=True, allow_tests=True,
        max_agent_steps=0, max_revisions=2,
        workflow_max_model_calls=12, workflow_max_requested_tokens=12 * (4096 + 512),
    )
    database = Database(state_dir / "workforce.sqlite3")
    monkeypatch.setattr(cli, "services", lambda: (config, database, model))
    original_dispatch = WorkspaceTools.dispatch

    def trace_tool_dispatch(tools, name, arguments):
        response = original_dispatch(tools, name, arguments)
        print(f"LIVE CLI tool {name} argument_keys={sorted(arguments)} ok={response.ok} "
              f"output={response.output[:180]!r}")
        return response

    monkeypatch.setattr(WorkspaceTools, "dispatch", trace_tool_dispatch)
    result = CliRunner().invoke(cli.app, [
        "run", "Fix the addition bug in this disposable calculator, run tests, and report the evidence."
    ])
    print(f"LIVE CLI acceptance exit={result.exit_code}\n{result.output[-3000:]}")
    assert result.exit_code == 0
    tasks = database.list_tasks()
    assert len(tasks) == 1 and tasks[0].status == "completed"
    assert tasks[0].branch and tasks[0].branch.startswith("workforce/")
    assert database.latest_run().status == "completed"
    assert "verified completed: 1" in result.output
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          check=True, text=True, capture_output=True).stdout.strip() == original_head
    workspace = next((state_dir / "worktrees").glob("*/source"))
    sandbox = SandboxWorkspace(image, timeout=120)
    final_code = sandbox.run(workspace, "pytest", target="test_calculator.py")
    branch = sandbox.run(workspace, "git_branch_current")
    assert final_code.exit_code == 0
    assert branch.stdout.decode().strip() == tasks[0].branch