import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from workforce.execution import sandbox_lab as lab

IMAGE = "python@sha256:" + "a" * 64


def outcome(stdout=b"", stderr=b"", code=0, timed_out=False, out_cut=False, err_cut=False):
    return lab._ProcessResult(stdout, stderr, code, timed_out, out_cut, err_cut)


def test_fixed_argv_source_on_stdin_and_cleanup(monkeypatch):
    calls = []

    def invoke(argv, data, timeout, limit):
        calls.append((argv, data, timeout, limit))
        if "inspect" in argv:
            return outcome(stdout=b"null\n")
        if "run" in argv:
            return outcome(stdout=b"ok\n")
        return outcome()

    monkeypatch.setattr(lab, "_invoke", invoke)
    source = "print('hello')"
    result = lab.run_python(source, IMAGE, timeout=1.5)
    inspect, run, remove = calls
    name = result.container_name
    assert name.startswith("workforce-sandbox-lab-") and len(name.rsplit("-", 1)[1]) == 32
    assert all(call[0][:2] == ["docker", "--host=unix:///var/run/docker.sock"] for call in calls)
    assert inspect[0][2:] == ["image", "inspect", "--format", "{{json .Config.Volumes}}", IMAGE]
    assert run[0] == [
        "docker", "--host=unix:///var/run/docker.sock", "run", "--interactive",
        "--name", name, "--pull=never", "--network=none", "--user=65534:65534",
        "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=64",
        "--memory=256m", "--memory-swap=256m", "--cpus=1", "--log-driver=none",
        "--no-healthcheck", "--workdir=/tmp", "--entrypoint=python3",
        IMAGE, "-I", "-u", "-",
    ]
    assert run[1:] == (source.encode(), 1.5, lab.MAX_OUTPUT_BYTES)
    assert source not in run[0]
    assert remove[0][2:] == ["rm", "-f", name]
    assert result.stdout == b"ok\n" and result.exit_code == 0
    assert not result.timed_out and result.cleanup_error is None


@pytest.mark.parametrize("image", [
    "python:latest", "python@sha256:" + "A" * 64, "python@sha256:" + "a" * 63,
    "python@sha256:" + "a" * 65, "--privileged@sha256:" + "a" * 64,
    "python@sha256:" + "a" * 64 + "\n", "python@sha256:" + "a" * 64 + ";echo",
    "python:latest@sha256:" + "a" * 64, "x/../y@sha256:" + "a" * 64,
    "x//y@sha256:" + "a" * 64, "https://example.com/x@sha256:" + "a" * 64,
])
def test_bad_images_rejected_without_subprocess(monkeypatch, image):
    monkeypatch.setattr(lab, "_invoke", lambda *a: pytest.fail("must not execute"))
    with pytest.raises(ValueError, match="image"):
        lab.run_python("pass", image)


@pytest.mark.parametrize("timeout", [0, -1, 61, float("nan"), float("inf"), True, 10**400])
def test_bad_timeout_rejected(monkeypatch, timeout):
    monkeypatch.setattr(lab, "_invoke", lambda *a: pytest.fail("must not execute"))
    with pytest.raises(ValueError, match="timeout"):
        lab.run_python("pass", IMAGE, timeout=timeout)


@pytest.mark.parametrize("source", ["a" * (lab.MAX_SOURCE_BYTES + 1), "é" * 40000, "\ud800"])
def test_bad_source_rejected(monkeypatch, source):
    monkeypatch.setattr(lab, "_invoke", lambda *a: pytest.fail("must not execute"))
    with pytest.raises(ValueError, match="code"):
        lab.run_python(source, IMAGE)


def test_non_string_source_rejected(monkeypatch):
    monkeypatch.setattr(lab, "_invoke", lambda *a: pytest.fail("must not execute"))
    with pytest.raises(TypeError, match="code"):
        lab.run_python(None, IMAGE)


@pytest.mark.parametrize("metadata", [b'{"/data":{}}', b"[]", b"not json"])
def test_refuse_image_volumes_or_bad_metadata(monkeypatch, metadata):
    calls = []
    monkeypatch.setattr(lab, "_invoke", lambda *args: calls.append(args) or outcome(stdout=metadata))
    with pytest.raises(lab.SandboxLabError):
        lab.run_python("pass", IMAGE)
    assert len(calls) == 1


def test_inspection_failure_and_unavailable_daemon(monkeypatch):
    monkeypatch.setattr(lab, "_invoke", lambda *a: outcome(
        stderr=b"Cannot connect to the Docker daemon", code=1,
    ))
    with pytest.raises(lab.DockerUnavailableError, match="daemon"):
        lab.run_python("pass", IMAGE)
    monkeypatch.setattr(lab, "_invoke", lambda *a: outcome(
        stderr=b"Error response from daemon: Bad response from Docker engine", code=1,
    ))
    with pytest.raises(lab.DockerUnavailableError, match="daemon"):
        lab.run_python("pass", IMAGE)
    monkeypatch.setattr(lab, "_invoke", lambda *a: outcome(stderr=b"No such image", code=1))
    with pytest.raises(lab.SandboxLabError, match="already exist locally"):
        lab.run_python("pass", IMAGE)
    monkeypatch.setattr(lab, "_invoke", lambda *a: outcome(timed_out=True, code=None))
    with pytest.raises(lab.DockerUnavailableError, match="did not respond"):
        lab.run_python("pass", IMAGE)


def test_truncated_image_metadata_rejected(monkeypatch):
    monkeypatch.setattr(lab, "_invoke", lambda *a: outcome(stdout=b"{}", out_cut=True))
    with pytest.raises(lab.SandboxLabError, match="metadata exceeded"):
        lab.run_python("pass", IMAGE)


@pytest.mark.parametrize("cleanup,expected", [
    (outcome(stderr=b"Error: No such container", code=1), None),
    (outcome(timed_out=True, code=None), "timed out"),
])
def test_cleanup_result(monkeypatch, cleanup, expected):
    responses = iter([outcome(stdout=b"null"), outcome(), cleanup])
    monkeypatch.setattr(lab, "_invoke", lambda *a: next(responses))
    result = lab.run_python("pass", IMAGE)
    if expected is None:
        assert result.cleanup_error is None
    else:
        assert expected in result.cleanup_error


@pytest.mark.parametrize("failure", ["timeout", "nonzero", "exception"])
def test_cleanup_after_run_failure(monkeypatch, failure):
    calls = []

    def invoke(argv, data, timeout, limit):
        calls.append(argv)
        if "inspect" in argv:
            return outcome(stdout=b"{}")
        if "run" in argv:
            if failure == "exception":
                raise lab.SandboxLabError("launch failure")
            return outcome(code=1, timed_out=failure == "timeout")
        return outcome(stderr=b"failed", code=1)

    monkeypatch.setattr(lab, "_invoke", invoke)
    if failure == "exception":
        with pytest.raises(lab.SandboxLabError) as exc:
            lab.run_python("pass", IMAGE)
        assert "cleanup failed" in " ".join(exc.value.__notes__)
    else:
        result = lab.run_python("pass", IMAGE)
        assert result.timed_out == (failure == "timeout")
        assert result.cleanup_error is not None
    assert calls[-1][2:4] == ["rm", "-f"]
    assert calls[-1][-1] == calls[1][calls[1].index("--name") + 1]


def test_clean_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCKER_HOST", "tcp://example.invalid:2375")
    monkeypatch.setenv("SECRET", "sensitive")
    monkeypatch.setenv("HTTP_PROXY", "http://secret")
    env = lab._cli_env(str(tmp_path))
    assert set(env) <= {"PATH", "DOCKER_CONFIG"}
    assert env["DOCKER_CONFIG"] == str(tmp_path)


def test_bounded_streaming_while_sending_large_input(monkeypatch):
    real_popen = subprocess.Popen
    real_killpg = lab.os.killpg
    killed_groups = []
    script = (
        "import os,sys; "
        "os.write(1,b'a'*200000); os.write(2,b'b'*200000); "
        "data=sys.stdin.buffer.read(); os.write(1,str(len(data)).encode())"
    )

    def fake_popen(argv, **kwargs):
        assert argv == ["docker", "fake"]
        return real_popen([sys.executable, "-c", script], **kwargs)

    def record_killpg(pid, sig):
        killed_groups.append(pid)
        return real_killpg(pid, sig)

    monkeypatch.setattr(lab.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(lab.os, "killpg", record_killpg)
    result = lab._invoke(["docker", "fake"], b"x" * 65536, 5, 1024)
    assert result.exit_code == 0 and not result.timed_out
    assert result.stdout == b"a" * 1024 and result.stderr == b"b" * 1024
    assert result.stdout_truncated and result.stderr_truncated
    assert len(killed_groups) == 1


def test_timeout_kills_cli_group_when_descendant_holds_pipes(monkeypatch):
    real_popen = subprocess.Popen
    script = (
        "import subprocess,sys; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "print('ready', flush=True)"
    )
    monkeypatch.setattr(lab.subprocess, "Popen", lambda argv, **kw: real_popen(
        [sys.executable, "-c", script], **kw,
    ))
    start = time.monotonic()
    result = lab._invoke(["docker", "fake"], b"", 0.3, 1024)
    assert result.timed_out and result.stdout == b"ready\n"
    assert time.monotonic() - start < 3


def test_cli_missing_is_explicit(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(lab.subprocess, "Popen", missing)
    with pytest.raises(lab.DockerUnavailableError, match="CLI"):
        lab.run_python("pass", IMAGE)


def test_workspace_pytest_uses_private_copy_and_fixed_container(monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    test_file = source / "test_example.py"
    test_file.write_text("original", encoding="utf-8")
    git_metadata = source / ".git"
    git_metadata.mkdir()
    (git_metadata / "config").write_text("private git metadata", encoding="utf-8")
    calls = []

    def invoke(argv, data, timeout, limit):
        calls.append((argv, data, timeout, limit))
        if "inspect" in argv:
            return outcome(stdout=b"null")
        if "run" in argv:
            mount_index = argv.index("--mount")
            mount = argv[mount_index + 1]
            assert mount.startswith("type=bind,source=")
            snapshot = Path(mount.split("source=", 1)[1].split(",target=", 1)[0])
            assert snapshot != source
            assert snapshot.is_dir()
            assert stat.S_IMODE(os.stat(snapshot.parent).st_mode) == 0o700
            assert stat.S_IMODE(os.stat(snapshot).st_mode) == 0o777
            assert stat.S_IMODE(os.stat(snapshot / "test_example.py").st_mode) == 0o666
            assert not (snapshot / ".git").exists()
            (snapshot / "test_example.py").write_text("container mutation", encoding="utf-8")
            return outcome(stdout=b"1 passed")
        return outcome()

    monkeypatch.setattr(lab, "_invoke", invoke)
    result = lab.run_workspace_pytest(source, IMAGE, target="test_example.py", timeout=7)

    inspect, run, remove = calls
    assert result.exit_code == 0 and result.stdout == b"1 passed"
    assert result.cleanup_error is None and not result.timed_out
    assert inspect[0][-1] == IMAGE
    assert run[0][2] == "run"
    assert run[0][run[0].index("--pull=never") + 1:run[0].index("--pull=never") + 4] == [
        "--network=none", "--user=65534:65534", "--read-only",
    ]
    assert run[0].count("--mount") == 1
    assert "-v" not in run[0] and "--volume" not in run[0]
    assert run[0][run[0].index("--mount") + 1].endswith(",target=/workspace")
    assert run[0][run[0].index("--tmpfs") + 1] == "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777"
    assert all(arg in run[0] for arg in (
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=64",
        "--memory=256m", "--memory-swap=256m", "--cpus=1", "--log-driver=none",
        "--entrypoint=python3",
    ))
    assert "--env" not in run[0] and "--env-file" not in run[0]
    assert run[0][-4:] == [IMAGE, "-I", "-u", "-"]
    assert run[1].decode().endswith(
        "raise SystemExit(pytest.main(['-q', '-p', 'no:cacheprovider', "
        f"{json.dumps('/workspace/test_example.py')}]))\n"
    )
    assert "import pytest" in run[1].decode()
    assert run[2:] == (7.0, lab.MAX_OUTPUT_BYTES)
    assert remove[0][2:4] == ["rm", "-f"]
    assert test_file.read_text(encoding="utf-8") == "original"


@pytest.mark.parametrize("target", [
    "../outside", "nested/../../outside", "/etc/passwd", ".git", "nested/.git/config",
    ".env", "config/secrets.json", "private/key.pem",
])
def test_workspace_pytest_rejects_unsafe_targets_before_docker(monkeypatch, tmp_path, target):
    monkeypatch.setattr(lab, "_invoke", lambda *args: pytest.fail("must not execute"))
    with pytest.raises(ValueError, match="target"):
        lab.run_workspace_pytest(tmp_path, IMAGE, target=target)


def test_workspace_pytest_target_is_encoded_as_a_python_literal(monkeypatch, tmp_path):
    target = "name');\nraise SystemExit(99)#"
    calls = []

    def invoke(argv, data, timeout, limit):
        calls.append((argv, data))
        return outcome(stdout=b"null") if "inspect" in argv else outcome()

    monkeypatch.setattr(lab, "_invoke", invoke)
    result = lab.run_workspace_pytest(tmp_path, IMAGE, target=target)
    script = calls[1][1]
    assert result.exit_code == 0
    assert json.dumps(f"/workspace/{target}").encode() in script
    assert script.count(b"pytest.main(") == 1
    assert b"\nraise SystemExit(99)" not in script


def test_workspace_pytest_snapshot_rejects_symlinks(monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "linked.py").symlink_to(tmp_path / "outside.py")
    calls = []

    def invoke(argv, data, timeout, limit):
        calls.append(argv)
        return outcome(stdout=b"null")

    monkeypatch.setattr(lab, "_invoke", invoke)
    with pytest.raises(PermissionError, match="Symlinks"):
        lab.run_workspace_pytest(source, IMAGE)
    assert len(calls) == 1 and "inspect" in calls[0]


def test_workspace_pytest_accepts_strict_image_id(monkeypatch, tmp_path):
    image_id = "sha256:" + "b" * 64
    calls = []
    def invoke(argv, data, timeout, limit):
        calls.append(argv)
        return outcome(stdout=b"null") if "inspect" in argv else outcome()

    monkeypatch.setattr(lab, "_invoke", invoke)
    result = lab.run_workspace_pytest(tmp_path, image_id)
    assert result.exit_code == 0
    assert calls[0][-1] == image_id
    assert image_id in calls[1]
    code_result = lab.run_python("pass", image_id)
    assert code_result.exit_code == 0
    assert calls[3][-1] == image_id
    assert image_id in calls[4]


def test_workspace_pytest_missing_pytest_is_a_container_result_not_host_fallback(monkeypatch, tmp_path):
    calls = []

    def invoke(argv, data, timeout, limit):
        calls.append((argv, data))
        if "inspect" in argv:
            return outcome(stdout=b"null")
        if "run" in argv:
            script = data.decode()
            assert "import pytest" in script
            assert "pytest is required in the sandbox image" in script
            assert "raise SystemExit(2)" in script
            assert "pytest.main(" in script
            return outcome(stderr=b"pytest is required in the sandbox image; no host fallback is available.\n", code=2)
        return outcome()

    monkeypatch.setattr(lab, "_invoke", invoke)
    result = lab.run_workspace_pytest(tmp_path, IMAGE)
    assert result.exit_code == 2
    assert b"no host fallback is available" in result.stderr
    assert len(calls) == 3 and calls[-1][0][2:4] == ["rm", "-f"]


def test_workspace_pytest_timeout_still_removes_named_container(monkeypatch, tmp_path):
    calls = []

    def invoke(argv, data, timeout, limit):
        calls.append(argv)
        if "inspect" in argv:
            return outcome(stdout=b"null")
        if "run" in argv:
            return outcome(stderr=b"deadline", code=None, timed_out=True, err_cut=True)
        return outcome()

    monkeypatch.setattr(lab, "_invoke", invoke)
    result = lab.run_workspace_pytest(tmp_path, IMAGE, timeout=0.25, max_output_bytes=32)
    assert result.timed_out and result.exit_code is None
    assert result.stderr_truncated and result.cleanup_error is None
    assert calls[-1][2:] == ["rm", "-f", calls[1][calls[1].index("--name") + 1]]


def test_workspace_pytest_reports_cleanup_failure(monkeypatch, tmp_path):
    calls = []

    def invoke(argv, data, timeout, limit):
        calls.append(argv)
        if "inspect" in argv:
            return outcome(stdout=b"null")
        if "rm" in argv:
            return outcome(stderr=b"permission denied", code=1)
        return outcome(stdout=b"1 passed")

    monkeypatch.setattr(lab, "_invoke", invoke)
    result = lab.run_workspace_pytest(tmp_path, IMAGE)
    assert result.exit_code == 0
    assert result.cleanup_error is not None and "cleanup failed" in result.cleanup_error
    assert calls[-1][2:4] == ["rm", "-f"]


@pytest.mark.parametrize("image", ["sha256:" + "A" * 64, "sha256:" + "a" * 63, "sha256:" + "a" * 65])
def test_workspace_pytest_rejects_invalid_image_ids(monkeypatch, tmp_path, image):
    monkeypatch.setattr(lab, "_invoke", lambda *args: pytest.fail("must not execute"))
    with pytest.raises(ValueError, match="image"):
        lab.run_workspace_pytest(tmp_path, image)