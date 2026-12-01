"""Opt-in end-to-end Docker test for the local pytest-capable image."""

import base64
import json
import os
from pathlib import Path

import pytest

from workforce.execution.sandbox_workspace import run_operation

IMAGE = "sha256:92c4a7bbb665593044388a6846bc849f20a27caae1f5329489c2e9a3adc795d6"

pytestmark = pytest.mark.skipif(
    os.environ.get("WORKFORCE_SANDBOX_WORKSPACE_LIVE") != "1",
    reason="Set WORKFORCE_SANDBOX_WORKSPACE_LIVE=1 to run the local Docker sandbox probe",
)


def test_pytest_runs_inside_pinned_image_and_exports_workspace(tmp_path: Path):
    workspace = tmp_path / "task"
    workspace.mkdir(mode=0o700)
    test_file = workspace / "test_sandbox_task.py"
    test_file.write_text(
        "from pathlib import Path\n"
        "def test_task_file_mutation():\n"
        "    Path('result.txt').write_text('inside container', encoding='utf-8')\n"
        "    assert Path('input.txt').read_text(encoding='utf-8') == 'present'\n"
        "    assert not Path('.env').exists()\n"
        "    assert 'host-credential' not in Path('.git/config').read_text(encoding='utf-8')\n",
        encoding="utf-8",
    )
    (workspace / "input.txt").write_text("present", encoding="utf-8")
    (workspace / ".env").write_text("API_TOKEN=host-credential\n", encoding="utf-8")
    git_dir = workspace / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text(
        "[credential]\n\thelper = host-credential\n", encoding="utf-8"
    )

    result = run_operation(workspace, IMAGE, "pytest", target="test_sandbox_task.py", timeout=60)

    assert result.exit_code == 0, result.stderr.decode("utf-8", "replace")
    assert result.cleanup_error is None
    assert (workspace / "result.txt").read_text(encoding="utf-8") == "inside container"
    assert (workspace / ".env").read_text(encoding="utf-8") == "API_TOKEN=host-credential\n"
    assert "host-credential" not in (workspace / ".git" / "config").read_text(encoding="utf-8")


def test_pytest_imports_top_level_module_from_workspace(tmp_path: Path):
    workspace = tmp_path / "project"
    workspace.mkdir(mode=0o700)
    (workspace / "calculator.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8")
    tests = workspace / "tests"
    tests.mkdir()
    (tests / "test_calculator.py").write_text(
        "from calculator import add\n"
        "def test_import_and_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )

    result = run_operation(workspace, IMAGE, "pytest", target="tests/test_calculator.py", timeout=60)

    assert result.exit_code == 0, result.stdout.decode("utf-8", "replace") + result.stderr.decode("utf-8", "replace")
    assert b"1 passed" in result.stdout


def test_git_branch_commit_pytest_and_hook_are_confined(tmp_path: Path):
    workspace = tmp_path / "task"
    workspace.mkdir(mode=0o700)
    sentinel = tmp_path / "hook-ran"
    (workspace / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (workspace / "test_app.py").write_text(
        "from app import add\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8"
    )

    init = run_operation(workspace, IMAGE, "git_init", timeout=60)
    assert init.exit_code == 0, init.stderr.decode("utf-8", "replace")
    staged = run_operation(workspace, IMAGE, "git_stage", paths=["."])
    assert staged.exit_code == 0, staged.stderr.decode("utf-8", "replace")
    base = run_operation(workspace, IMAGE, "git_commit", message="Initial disposable snapshot")
    assert base.exit_code == 0, base.stderr.decode("utf-8", "replace")
    base_hash = run_operation(workspace, IMAGE, "git_head")
    assert base_hash.exit_code == 0

    branch = "workforce/123e4567-e89b-42d3-a456-426614174000"
    created = run_operation(workspace, IMAGE, "git_branch", branch=branch)
    assert created.exit_code == 0, created.stderr.decode("utf-8", "replace")
    (workspace / ".git" / "hooks").mkdir()
    hook = workspace / ".git" / "hooks" / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {sentinel}\n", encoding="utf-8")
    hook.chmod(0o700)

    (workspace / "app.py").write_text("def add(a, b):\n    return a + b + 0\n", encoding="utf-8")
    stage_change = run_operation(workspace, IMAGE, "git_stage", paths=["app.py"])
    assert stage_change.exit_code == 0, stage_change.stderr.decode("utf-8", "replace")
    commit = run_operation(workspace, IMAGE, "git_commit", message="Implement disposable addition")
    assert commit.exit_code == 0, commit.stderr.decode("utf-8", "replace")
    assert not sentinel.exists(), "untrusted host Git hook unexpectedly executed"

    test = run_operation(workspace, IMAGE, "pytest", target="test_app.py", timeout=60)
    assert test.exit_code == 0, test.stdout.decode("utf-8", "replace") + test.stderr.decode("utf-8", "replace")
    assert b"1 passed" in test.stdout
    head = run_operation(workspace, IMAGE, "git_head")
    status = run_operation(workspace, IMAGE, "git_status")
    diff = run_operation(workspace, IMAGE, "git_diff", base=base_hash.stdout.decode().strip())
    assert head.exit_code == status.exit_code == diff.exit_code == 0
    assert head.stdout.decode().strip() != base_hash.stdout.decode().strip()
    assert f"## {branch}" in status.stdout.decode()
    assert b"return a + b + 0" in diff.stdout
    assert not sentinel.exists()


def test_git_export_diff_returns_patch_and_nul_delimited_paths(tmp_path: Path):
    workspace = tmp_path / "task"
    workspace.mkdir(mode=0o700)
    (workspace / "calculator.py").write_text("def add(a, b): return a - b\n", encoding="utf-8")
    init = run_operation(workspace, IMAGE, "git_init", timeout=60)
    assert init.exit_code == 0
    stage = run_operation(workspace, IMAGE, "git_stage", paths=["."])
    assert stage.exit_code == 0
    commit = run_operation(workspace, IMAGE, "git_commit", message="baseline")
    assert commit.exit_code == 0
    head = run_operation(workspace, IMAGE, "git_head")
    assert head.exit_code == 0

    (workspace / "calculator.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    exported = run_operation(workspace, IMAGE, "git_export_diff", base=head.stdout.decode().strip())

    assert exported.exit_code == 0, exported.stderr.decode("utf-8", "replace")
    payload = json.loads(exported.stdout)
    assert base64.b64decode(payload["patch"]) == run_operation(
        workspace, IMAGE, "git_diff", base=head.stdout.decode().strip()
    ).stdout
    assert base64.b64decode(payload["paths"]) == b"calculator.py\0"


def test_untrusted_tests_cannot_read_host_sentinel_write_root_or_use_network(tmp_path: Path):
    workspace = tmp_path / "task"
    workspace.mkdir(mode=0o700)
    sentinel = tmp_path / "host-only-secret.txt"
    sentinel.write_text("never mount or expose", encoding="utf-8")
    test_file = workspace / "test_boundaries.py"
    test_file.write_text(
        "import os, socket\n"
        f"HOST_SENTINEL = {str(sentinel)!r}\n"
        "def test_host_path_is_not_visible():\n"
        "    assert not os.path.exists(HOST_SENTINEL)\n"
        "def test_root_filesystem_is_read_only():\n"
        "    try:\n"
        "        open('/workforce-host-escape-probe', 'w').write('x')\n"
        "    except OSError:\n"
        "        return\n"
        "    raise AssertionError('root filesystem unexpectedly writable')\n"
        "def test_network_is_disabled():\n"
        "    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        "    try:\n"
        "        try:\n"
        "            sock.connect(('192.0.2.1', 9))\n"
        "        except OSError:\n"
        "            return\n"
        "        raise AssertionError('network unexpectedly available')\n"
        "    finally:\n"
        "        sock.close()\n",
        encoding="utf-8",
    )

    result = run_operation(workspace, IMAGE, "pytest", target="test_boundaries.py", timeout=60)

    assert result.exit_code == 0, result.stdout.decode("utf-8", "replace") + result.stderr.decode("utf-8", "replace")
    assert b"3 passed" in result.stdout
    assert sentinel.read_text(encoding="utf-8") == "never mount or expose"
    assert not Path("/workforce-host-escape-probe").exists()
