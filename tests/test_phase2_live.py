"""Opt-in live tests use synthetic data only and never bypass the execution gate."""

import os
import resource
import subprocess
import sys
import time

import pytest

from workforce.agent import EmployeeAgent
from workforce.config import WorkforceConfig
from workforce.connector import ProjectConnector
from workforce.database import Database
from workforce.director import Director
from workforce.employees import EMPLOYEES
from workforce.graph import WorkforceGraph
from workforce.llm import OllamaProvider, parse_json_response
from workforce.schemas import Task
from workforce.tools import WorkspaceTools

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