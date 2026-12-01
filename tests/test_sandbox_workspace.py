from __future__ import annotations

import io
import json
import os
import stat
import tarfile
import uuid
from pathlib import Path

import pytest

from workforce.execution import sandbox_workspace as sandbox

IMAGE = "python@sha256:" + "a" * 64


def outcome(stdout=b"", stderr=b"", code=0, timed_out=False, out_cut=False, err_cut=False):
    return sandbox._ProcessResult(stdout, stderr, code, timed_out, out_cut, err_cut)


def make_tar(files: dict[str, bytes], directories: tuple[str, ...] = ()) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for directory in directories:
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return output.getvalue()


def response(files: dict[str, bytes], *, code=0, timed_out=False, stdout=b"", stderr=b"", dirs=()):
    archive = make_tar(files, dirs)
    metadata = json.dumps({
        "exit_code": code,
        "timed_out": timed_out,
        "stdout_size": len(stdout),
        "stderr_size": len(stderr),
        "stdout_truncated": False,
        "stderr_truncated": False,
        "archive_size": len(archive),
    }, separators=(",", ":")).encode()
    return len(metadata).to_bytes(4, "big") + metadata + stdout + stderr + archive


def request_archive(data: bytes) -> tuple[dict, bytes]:
    metadata_length = int.from_bytes(data[:4], "big")
    metadata = json.loads(data[4:4 + metadata_length])
    cursor = 4 + metadata_length
    archive_length = int.from_bytes(data[cursor:cursor + 8], "big")
    return metadata, data[cursor + 8:cursor + 8 + archive_length]


def setup_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "task"
    workspace.mkdir(mode=0o700)
    (workspace / "main.py").write_text("original\n", encoding="utf-8")
    return workspace


def mock_docker(monkeypatch, output: bytes, *, run_result=None, cleanup=None):
    calls = []

    def invoke(argv, data=b"", timeout=sandbox._CONTROL_TIMEOUT, limit=sandbox.MAX_OUTPUT_BYTES):
        calls.append((argv, data, timeout, limit))
        if "inspect" in argv:
            return outcome(stdout=b"null\n")
        if "run" in argv:
            if run_result is not None:
                return run_result
            return outcome(stdout=output)
        return cleanup or outcome()

    monkeypatch.setattr(sandbox, "_invoke", invoke)
    return calls


def test_operation_uses_fixed_container_and_length_prefixed_workspace(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    git = workspace / ".git"
    git.mkdir()
    (git / "config").write_text("[credential]\n\thelper = private-token\n", encoding="utf-8")
    payload = response({"main.py": b"updated\n", ".git/config": b"[core]\n"}, dirs=(".git",))
    calls = mock_docker(monkeypatch, payload)

    result = sandbox.run_operation(workspace, IMAGE, "git_status")

    inspect, run, remove = calls
    request, archive_bytes = request_archive(run[1])
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as archive:
        sent = {item.name: archive.extractfile(item).read() for item in archive if item.isfile()}
    assert request == {"operation": "git_status", "args": {}, "timeout": 120.0}
    assert sent[".git/config"] == sandbox._GIT_CONFIG
    assert b"private-token" not in archive_bytes
    argv = run[0]
    assert argv[:3] == ["docker", f"--host={sandbox._DOCKER_HOST}", "run"]
    assert "--network=none" in argv and "--pull=never" in argv
    assert "--user=65534:65534" in argv and "--read-only" in argv
    assert argv[argv.index("--tmpfs") + 1] == (
        "/workspace:rw,nosuid,nodev,size=128m,uid=65534,gid=65534,mode=1777"
    )
    assert argv[argv.index("--tmpfs") + 5] == (
        "/out:rw,nosuid,nodev,size=128m,uid=65534,gid=65534,mode=1777"
    )
    assert all(value in argv for value in (
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=64",
        "--memory=256m", "--memory-swap=256m", "--cpus=1",
    ))
    assert argv[-5:-1] == [IMAGE, "-I", "-u", "-c"]
    assert argv[-3] == "-u" and argv[-2] == "-c"
    assert str(workspace) not in " ".join(argv)
    assert "sh" not in argv and "--mount" not in argv and "--volume" not in argv
    assert inspect[0][-1] == IMAGE
    assert remove[0][-3:] == ["rm", "-f", result.container_name]
    assert result.exit_code == 0 and result.cleanup_error is None
    assert "return ['python3','-u','-m','pytest'" in sandbox._SUPERVISOR
    assert "return ['python3','-I','-u','-m','pytest'" not in sandbox._SUPERVISOR
    assert (workspace / "main.py").read_text(encoding="utf-8") == "updated\n"


def test_state_is_transferred_between_operations(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    expected_files = {"main.py": b"initialized", ".git/config": sandbox._GIT_CONFIG}
    archive = response(expected_files, dirs=(".git",))
    seen = []

    def invoke(argv, data=b"", timeout=sandbox._CONTROL_TIMEOUT, limit=sandbox.MAX_OUTPUT_BYTES):
        seen.append((argv, data))
        if "inspect" in argv:
            return outcome(stdout=b"{}")
        if "run" in argv:
            if data:
                request, packed = request_archive(data)
                with tarfile.open(fileobj=io.BytesIO(packed), mode="r:") as tar:
                    names = {member.name for member in tar}
                if len(seen) > 3:
                    assert request["operation"] == "git_status"
                    assert "main.py" in names and ".git/config" in names
            return outcome(stdout=archive)
        return outcome()

    monkeypatch.setattr(sandbox, "_invoke", invoke)
    sandbox.run_operation(workspace, IMAGE, "git_init")
    assert (workspace / "main.py").read_bytes() == b"initialized"
    sandbox.run_operation(workspace, IMAGE, "git_status")
    assert len(seen) == 6


def test_nonzero_pytest_returns_mutations_and_preserves_failure_code(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    calls = mock_docker(
        monkeypatch,
        response({"main.py": b"test mutation\n"}, code=1, stderr=b"1 failed\n"),
    )

    result = sandbox.run_operation(workspace, IMAGE, "pytest", target="tests/test_task.py")

    assert result.exit_code == 1
    assert result.stderr == b"1 failed\n"
    assert (workspace / "main.py").read_text(encoding="utf-8") == "test mutation\n"
    assert len(calls) == 3


def test_bad_archive_rolls_back_without_changing_original(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    # Replace the regular tar entry with a symlink entry.
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        entry = tarfile.TarInfo("link")
        entry.type = tarfile.SYMTYPE
        entry.linkname = "../../outside"
        archive.addfile(entry)
    payload = output.getvalue()
    metadata = json.dumps({
        "exit_code": 0, "timed_out": False, "stdout_size": 0, "stderr_size": 0,
        "stdout_truncated": False, "stderr_truncated": False, "archive_size": len(payload),
    }, separators=(",", ":")).encode()
    mock_docker(monkeypatch, len(metadata).to_bytes(4, "big") + metadata + payload)

    with pytest.raises(sandbox.SandboxWorkspaceError, match="link or special"):
        sandbox.run_operation(workspace, IMAGE, "git_status")

    assert (workspace / "main.py").read_text(encoding="utf-8") == "original\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["task"]


@pytest.mark.parametrize("entry", ["symlink", "hardlink", "fifo"])
def test_host_rejects_non_regular_or_multilink_entries_before_docker(monkeypatch, tmp_path, entry):
    workspace = setup_workspace(tmp_path)
    path = workspace / "unsafe"
    if entry == "symlink":
        path.symlink_to(workspace / "main.py")
    elif entry == "hardlink":
        os.link(workspace / "main.py", path)
    else:
        os.mkfifo(path)
    monkeypatch.setattr(sandbox, "_invoke", lambda *args, **kwargs: pytest.fail("Docker must not run"))

    with pytest.raises(PermissionError):
        sandbox.run_operation(workspace, IMAGE, "git_status")


@pytest.mark.parametrize(("limit_name", "limit"), [
    ("MAX_FILE_BYTES", 8),
    ("MAX_TOTAL_BYTES", 8),
    ("MAX_FILES", 0),
])
def test_host_pack_enforces_workspace_limits(monkeypatch, tmp_path, limit_name, limit):
    workspace = setup_workspace(tmp_path)
    monkeypatch.setattr(sandbox, limit_name, limit)
    monkeypatch.setattr(sandbox, "_invoke", lambda *args, **kwargs: pytest.fail("Docker must not run"))

    with pytest.raises(ValueError):
        sandbox.run_operation(workspace, IMAGE, "git_status")


def test_task_worktree_git_pointer_is_rejected(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    (workspace / ".git").unlink(missing_ok=True)
    (workspace / ".git").write_text("gitdir: /private/source/.git/worktrees/task\n", encoding="utf-8")
    monkeypatch.setattr(sandbox, "_invoke", lambda *args, **kwargs: pytest.fail("Docker must not run"))

    with pytest.raises(PermissionError, match="source worktree .git pointers"):
        sandbox.run_operation(workspace, IMAGE, "git_status")


@pytest.mark.parametrize("kwargs", [
    {"branch": "workforce/not-a-uuid"},
    {"branch": "workforce/" + str(uuid.uuid4()).upper()},
])
def test_invalid_branch_rejected(monkeypatch, kwargs):
    monkeypatch.setattr(sandbox, "_invoke", lambda *args, **kw: pytest.fail("Docker must not run"))
    with pytest.raises(ValueError, match="branch"):
        sandbox.run_operation("unused", IMAGE, "git_branch", **kwargs)


@pytest.mark.parametrize(("operation", "kwargs"), [
    ("git_commit", {"message": "first\nsecond"}),
    ("git_commit", {"message": "first\u2028second"}),
    ("git_commit", {"message": ""}),
    ("git_diff", {"base": "main"}),
    ("git_export_diff", {"base": "main"}),
    ("git_checkout", {"branch": "main;touch /tmp/pwned"}),
    ("pytest", {"target": "../outside.py"}),
    ("pytest", {"target": "/etc/passwd"}),
    ("pytest", {"target": ".git/config"}),
    ("pytest", {"target": "folder\\..\\outside.py"}),
    ("git_stage", {"paths": ["../../etc/passwd"]}),
    ("rm", {}),
])
def test_bad_arguments_are_rejected(monkeypatch, operation, kwargs):
    monkeypatch.setattr(sandbox, "_invoke", lambda *args, **kw: pytest.fail("Docker must not run"))
    with pytest.raises(ValueError):
        sandbox.run_operation("unused", IMAGE, operation, **kwargs)


def test_checkout_and_branch_name_are_allowlisted():
    assert sandbox._arguments("git_checkout", {"branch": "main"}) == {"branch": "main"}
    branch = "workforce/123e4567-e89b-42d3-a456-426614174000"
    assert sandbox._arguments("git_checkout", {"branch": branch}) == {"branch": branch}
    assert sandbox._arguments("git_branch_current", {}) == {}
    base = "a" * 40
    assert sandbox._arguments("git_export_diff", {"base": base}) == {"base": base}


def test_project_probe_profiles_are_fixed_and_cwd_is_bounded():
    args = sandbox._arguments("project_probe", {"profile": "python", "cwd": "packages/app"})

    assert args == {"profile": "python", "cwd": "packages/app"}
    assert sandbox._arguments("project_probe", {"profile": "go", "cwd": "."}) == {
        "profile": "go", "cwd": ".",
    }
    assert sandbox._SUPERVISOR.count("project_probe") >= 3


def test_project_probe_discards_container_workspace_mutations(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    metadata = json.dumps({
        "exit_code": 0, "timed_out": False, "stdout_size": 9, "stderr_size": 0,
        "stdout_truncated": False, "stderr_truncated": False, "archive_size": 0,
    }, separators=(",", ":")).encode()
    payload = len(metadata).to_bytes(4, "big") + metadata + b"2 passed\n"
    mock_docker(monkeypatch, payload)

    result = sandbox.run_operation(workspace, IMAGE, "project_probe", profile="python", cwd=".")

    assert result.exit_code == 0
    assert result.stdout == b"2 passed\n"
    assert (workspace / "main.py").read_text(encoding="utf-8") == "original\n"
    assert not (workspace / "created_by_test.txt").exists()


@pytest.mark.parametrize("args", [
    {"profile": "python; touch /tmp/pwned", "cwd": "."},
    {"profile": ["python"], "cwd": "."},
    {"profile": "unknown", "cwd": "."},
    {"profile": "python", "cwd": "../../outside"},
    {"profile": "python", "cwd": ".env"},
    {"profile": "python", "cwd": ".", "argv": ["sh", "-c", "unsafe"]},
])
def test_project_probe_rejects_untrusted_profile_or_command_arguments(monkeypatch, args):
    monkeypatch.setattr(sandbox, "_invoke", lambda *a, **k: pytest.fail("Docker must not run"))

    with pytest.raises(ValueError):
        sandbox.run_operation("unused", IMAGE, "project_probe", **args)


@pytest.mark.parametrize(("profile", "expected"), [
    ("python", ["python3", "-u", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider"]),
    ("node", ["node", "--test"]),
    ("go", ["go", "test", "-mod=readonly", "./..."]),
    ("rust", ["cargo", "test", "--locked", "--offline"]),
    ("maven", ["mvn", "-o", "-B", "test"]),
    ("gradle", ["gradle", "--offline", "test", "--no-daemon"]),
    ("dotnet", ["dotnet", "test", "--no-restore", "--verbosity", "minimal"]),
    ("php", ["phpunit"]),
    ("ruby", ["ruby", "-Itest", "-e", "tests=Dir.glob('test/**/*_test.rb') + Dir.glob('spec/**/*_spec.rb'); abort('no Ruby test files found') if tests.empty?; tests.each { |file| require File.expand_path(file) }"]),
])
def test_project_probe_maps_only_to_known_runtime_commands(profile, expected):
    assert f"'{profile}':" in sandbox._SUPERVISOR
    assert all(argument in sandbox._SUPERVISOR for argument in expected)


def test_cmake_probe_uses_fixed_bounded_build_and_ctest_steps():
    supervisor = sandbox._SUPERVISOR
    assert "['cmake','-S','.','-B','/workspace/.workforce-build','-DBUILD_TESTING=ON']" in supervisor
    assert "['cmake','--build','/workspace/.workforce-build','--parallel','1']" in supervisor
    assert "['ctest','--test-dir','/workspace/.workforce-build','--output-on-failure']" in supervisor


def test_inspected_image_volumes_fail_closed(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    calls = []

    def invoke(argv, **kwargs):
        calls.append(argv)
        return outcome(stdout=b'{"/data":{}}')

    monkeypatch.setattr(sandbox, "_invoke", invoke)
    with pytest.raises(sandbox.SandboxWorkspaceError, match="volumes"):
        sandbox.run_operation(workspace, IMAGE, "git_status")
    assert len(calls) == 1 and "inspect" in calls[0]


def test_docker_environment_drops_context_proxy_and_secrets(monkeypatch, tmp_path):
    for key, value in {
        "DOCKER_HOST": "tcp://remote.invalid:2375",
        "DOCKER_CONTEXT": "remote",
        "HTTP_PROXY": "http://secret.invalid",
        "HTTPS_PROXY": "http://secret.invalid",
        "API_TOKEN": "private",
    }.items():
        monkeypatch.setenv(key, value)
    env = sandbox._docker_env(str(tmp_path))
    assert set(env) == {"PATH", "DOCKER_CONFIG"}
    assert env["DOCKER_CONFIG"] == str(tmp_path)
    assert "remote.invalid" not in repr(env) and "secret.invalid" not in repr(env)
    assert "API_TOKEN" not in repr(env)


def test_cleanup_timeout_is_reported_after_valid_result(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    calls = mock_docker(
        monkeypatch,
        response({"main.py": b"still updated"}),
        cleanup=outcome(timed_out=True, code=None),
    )
    result = sandbox.run_operation(workspace, IMAGE, "git_status")
    assert result.cleanup_error and "timed out" in result.cleanup_error
    assert calls[-1][0][-3:] == ["rm", "-f", result.container_name]


def test_docker_timeout_cleans_container_and_preserves_workspace(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    calls = mock_docker(monkeypatch, b"", run_result=outcome(timed_out=True, code=None))
    with pytest.raises(sandbox.SandboxWorkspaceError, match="original workspace was preserved"):
        sandbox.run_operation(workspace, IMAGE, "git_status")
    assert (workspace / "main.py").read_text(encoding="utf-8") == "original\n"
    assert calls[-1][0][-3:-1] == ["rm", "-f"]


def test_atomic_exchange_is_used(monkeypatch, tmp_path):
    workspace = setup_workspace(tmp_path)
    calls = []
    real_exchange = sandbox._atomic_exchange

    def record_exchange(first, second):
        calls.append((first, second))
        real_exchange(first, second)

    monkeypatch.setattr(sandbox, "_atomic_exchange", record_exchange)
    mock_docker(monkeypatch, response({"main.py": b"new"}))
    sandbox.run_operation(workspace, IMAGE, "git_status")
    assert len(calls) == 1
    assert calls[0][0] == workspace
    assert calls[0][1].parent == workspace.parent
    assert stat.S_IMODE(os.stat(workspace.parent).st_mode) == 0o700
