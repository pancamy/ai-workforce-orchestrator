"""Experimental Docker diagnostic only; not a verified security boundary.

This module is deliberately independent of the production isolation gate. Only
explicitly supplied Python source is executed; callers must trust the local
image, Docker daemon, CLI configuration and host. No image is downloaded.
"""

from __future__ import annotations

import json
import math
import os
import posixpath
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from workforce.repository import workspace_snapshot

MAX_SOURCE_BYTES = 64 * 1024
MAX_OUTPUT_BYTES = 64 * 1024  # per stream
_CONTROL_TIMEOUT = 5.0
_IMAGE = re.compile(
    r"(?:sha256:[0-9a-f]{64}|"
    r"(?:[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]{1,5})?/)*"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*@sha256:[0-9a-f]{64})\Z",
    re.ASCII,
)


class SandboxLabError(RuntimeError):
    """The lab could not inspect the image or start the Docker CLI."""


class DockerUnavailableError(SandboxLabError):
    """The Docker executable or daemon is unavailable."""


@dataclass(frozen=True)
class LabResult:
    stdout: bytes
    stderr: bytes
    exit_code: int | None
    timed_out: bool
    stdout_truncated: bool
    stderr_truncated: bool
    container_name: str
    cleanup_error: str | None


@dataclass(frozen=True)
class _ProcessResult:
    stdout: bytes
    stderr: bytes
    exit_code: int | None
    timed_out: bool
    stdout_truncated: bool
    stderr_truncated: bool


def _cli_env(config_directory: str) -> dict[str, str]:
    # Ignore Docker contexts and proxy configuration, which can inject
    # container environment variables or send source to a remote daemon.
    env = {key: os.environ[key] for key in ("PATH",) if key in os.environ}
    env["DOCKER_CONFIG"] = config_directory
    return env


def _invoke(argv: list[str], data: bytes, timeout: float, limit: int) -> _ProcessResult:
    # Docker expects a directory for DOCKER_CONFIG, not /dev/null. A fresh
    # private directory also avoids host proxy, credential and context settings.
    with tempfile.TemporaryDirectory(prefix="workforce-docker-config-") as config_directory:
        return _invoke_process(argv, data, timeout, limit, config_directory)


def _invoke_process(argv: list[str], data: bytes, timeout: float, limit: int,
                    config_directory: str) -> _ProcessResult:
    """Run a CLI in its own process group, draining both pipes with a cap."""
    deadline = time.monotonic() + timeout
    try:
        process = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, start_new_session=True, env=_cli_env(config_directory),
        )
    except FileNotFoundError as exc:
        raise DockerUnavailableError("Docker CLI is unavailable") from exc
    except OSError as exc:
        raise SandboxLabError(f"Could not start Docker CLI: {exc}") from exc

    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    streams = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False}
    offset = 0
    timed_out = False
    selector = selectors.DefaultSelector()
    try:
        for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)
        os.set_blocking(process.stdin.fileno(), False)
        if data:
            selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
        else:
            process.stdin.close()

        while selector.get_map() or process.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            for key, _ in selector.select(min(remaining, 0.1)):
                stream, name = key.fileobj, key.data
                if name == "stdin":
                    try:
                        offset += os.write(stream.fileno(), data[offset:offset + 16384])
                    except BrokenPipeError:
                        offset = len(data)
                    if offset == len(data):
                        selector.unregister(stream)
                        stream.close()
                    continue
                try:
                    chunk = os.read(stream.fileno(), 16384)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(stream)
                    stream.close()
                else:
                    available = max(0, limit - len(streams[name]))
                    streams[name].extend(chunk[:available])
                    truncated[name] |= len(chunk) > available
    finally:
        # Kill remaining descendants even if the CLI has already exited.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        selector.close()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
    return _ProcessResult(
        bytes(streams["stdout"]), bytes(streams["stderr"]),
        process.returncode, timed_out, truncated["stdout"], truncated["stderr"],
    )


def _inspect_image(image: str) -> None:
    if not isinstance(image, str) or len(image) > 255 or not _IMAGE.fullmatch(image):
        raise ValueError("image must be sha256:<64 lowercase hex digits> or a lowercase repository@sha256 digest")
    result = _invoke(
        ["docker", "--host=unix:///var/run/docker.sock", "image", "inspect",
         "--format", "{{json .Config.Volumes}}", image],
        b"", _CONTROL_TIMEOUT, 4096,
    )
    if result.timed_out:
        raise DockerUnavailableError("Docker daemon did not respond to image inspection")
    if result.exit_code != 0:
        error = result.stderr.decode("utf-8", "replace").lower()
        if any(s in error for s in (
            "cannot connect to the docker daemon", "is the docker daemon running",
            "error during connect", "connection refused", "no such host",
            "bad response from docker engine",
        )):
            raise DockerUnavailableError("Docker daemon is unavailable")
        raise SandboxLabError("Local image inspection failed; image must already exist locally")
    if result.stdout_truncated:
        raise SandboxLabError("Image volume metadata exceeded the inspection limit")
    try:
        volumes = json.loads(result.stdout)
    except (ValueError, UnicodeDecodeError) as exc:
        raise SandboxLabError("Invalid image volume metadata") from exc
    if volumes is not None and volumes != {}:
        raise SandboxLabError("Image-declared volumes are not allowed")


def run_python(code: str, image: str, *, timeout: float = 10.0) -> LabResult:
    """Run explicit source with a local repository@sha256 digest image.

    Returns bounded raw stdout/stderr and status; timeout is 0 < seconds <= 60.
    Inspection and cleanup each have separate five-second deadlines. Cleanup is
    best effort, and its failure is reported in ``cleanup_error``.
    """
    if not isinstance(code, str):
        raise TypeError("code must be a string")
    if len(code) > MAX_SOURCE_BYTES:
        raise ValueError("code exceeds the input limit")
    try:
        source = code.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("code must be valid UTF-8") from exc
    if len(source) > MAX_SOURCE_BYTES:
        raise ValueError("code exceeds the input limit")
    if not isinstance(image, str) or len(image) > 255 or not _IMAGE.fullmatch(image):
        raise ValueError("image must be sha256:<64 lowercase hex digits> or a lowercase repository@sha256 digest")
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not 0 < timeout <= 60 or not math.isfinite(timeout)):
        raise ValueError("timeout must be finite and between 0 and 60 seconds")

    _inspect_image(image)
    name = f"workforce-sandbox-lab-{uuid.uuid4().hex}"
    argv = [
        "docker", "--host=unix:///var/run/docker.sock", "run", "--interactive",
        "--name", name, "--pull=never",
        "--network=none", "--user=65534:65534", "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
        "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=64", "--memory=256m", "--memory-swap=256m", "--cpus=1",
        "--log-driver=none", "--no-healthcheck", "--workdir=/tmp",
        # Resolve Python using PATH from the trusted image; Python installations
        # are not always located under /usr/local/bin.
        "--entrypoint=python3", image, "-I", "-u", "-",
    ]
    cleanup_error = None
    try:
        result = _invoke(argv, source, float(timeout), MAX_OUTPUT_BYTES)
    finally:
        # Even a failed CLI launch or interrupted execution may have created a
        # container. Never interpolate caller input into this cleanup command.
        try:
            cleanup = _invoke(
                ["docker", "--host=unix:///var/run/docker.sock", "rm", "-f", name],
                b"", _CONTROL_TIMEOUT, 4096,
            )
            if cleanup.timed_out:
                cleanup_error = "Container cleanup timed out; manual inspection required"
            elif cleanup.exit_code != 0 and b"no such container" not in cleanup.stderr.lower():
                cleanup_error = "Container cleanup failed; manual inspection required"
        except SandboxLabError as exc:
            cleanup_error = f"Container cleanup failed: {exc}"
        if cleanup_error and (pending := sys.exception()) is not None:
            pending.add_note(cleanup_error)
    return LabResult(
        result.stdout, result.stderr, result.exit_code, result.timed_out,
        result.stdout_truncated, result.stderr_truncated, name, cleanup_error,
    )


def _validate_pytest_target(target: str) -> str:
    if not isinstance(target, str) or not target or "\0" in target:
        raise ValueError("target must be a non-empty relative POSIX path")
    if posixpath.isabs(target):
        raise ValueError("target must be a relative path inside the workspace")
    components = tuple(part for part in target.split("/") if part not in {"", "."})
    if ".." in target.split("/"):
        raise ValueError("target must not traverse outside the workspace")
    if workspace_snapshot._protected(components):
        raise ValueError("target must not name a protected workspace path")
    normalized = posixpath.normpath(target)
    if normalized == ".." or normalized.startswith("../"):
        raise ValueError("target must not traverse outside the workspace")
    return normalized


def _make_snapshot_accessible(snapshot: Path, private_root: Path) -> None:
    """Make only the copied tree accessible to uid 65534; keep its parent private."""
    os.chmod(private_root, 0o700)
    parent_info = os.stat(private_root, follow_symlinks=False)
    if not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_uid != os.geteuid():
        raise PermissionError("Temporary snapshot parent is not owned by the current user")
    if stat.S_IMODE(parent_info.st_mode) != 0o700:
        raise PermissionError("Temporary snapshot parent must remain mode 0700")

    for current, directories, files in os.walk(snapshot, topdown=True, followlinks=False):
        current_path = Path(current)
        for name in directories:
            path = current_path / name
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode):
                raise PermissionError("Snapshot contains a symlink or non-directory entry")
        for name in files:
            path = current_path / name
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode):
                raise PermissionError("Snapshot contains a symlink or non-regular file")
            os.chmod(path, 0o666)
        os.chmod(current_path, 0o777)


def run_workspace_pytest(
    workspace: Path,
    image: str,
    *,
    target: str = ".",
    timeout: float = 120,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
) -> LabResult:
    """Run pytest only against a sanitized temporary workspace copy in Docker.

    The source is never mounted or executed on the host. Output is capped per
    stream; the timeout includes the container run, while image inspection and
    container cleanup retain their separate control deadlines.
    """
    if not isinstance(image, str) or len(image) > 255 or not _IMAGE.fullmatch(image):
        raise ValueError("image must be sha256:<64 lowercase hex digits> or a lowercase repository@sha256 digest")
    target_path = _validate_pytest_target(target)
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or timeout <= 0 or timeout > 3600):
        raise ValueError("timeout must be finite and between 0 and 3600 seconds")
    if (isinstance(max_output_bytes, bool) or not isinstance(max_output_bytes, int)
            or not 0 <= max_output_bytes <= MAX_OUTPUT_BYTES):
        raise ValueError(f"max_output_bytes must be an integer between 0 and {MAX_OUTPUT_BYTES}")

    _inspect_image(image)
    with tempfile.TemporaryDirectory(prefix="workforce-pytest-") as temporary_directory:
        private_root = Path(temporary_directory)
        os.chmod(private_root, 0o700)
        snapshot = workspace_snapshot.snapshot_workspace(workspace, private_root)
        _make_snapshot_accessible(snapshot, private_root)

        name = f"workforce-sandbox-pytest-{uuid.uuid4().hex}"
        pytest_target = json.dumps(f"/workspace/{target_path}")
        pytest_script = (
            "import sys\n"
            "try:\n"
            "    import pytest\n"
            "except ImportError:\n"
            "    print('pytest is required in the sandbox image; no host fallback is available.', file=sys.stderr)\n"
            "    raise SystemExit(2)\n"
            f"raise SystemExit(pytest.main(['-q', '-p', 'no:cacheprovider', {pytest_target}]))\n"
        ).encode()
        argv = [
            "docker", "--host=unix:///var/run/docker.sock", "run", "--interactive",
            "--name", name, "--pull=never", "--network=none", "--user=65534:65534",
            "--read-only", "--mount", f"type=bind,source={snapshot},target=/workspace",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=64",
            "--memory=256m", "--memory-swap=256m", "--cpus=1", "--log-driver=none",
            "--no-healthcheck", "--workdir=/workspace", "--entrypoint=python3",
            image, "-I", "-u", "-",
        ]
        cleanup_error = None
        try:
            result = _invoke(argv, pytest_script, float(timeout), max_output_bytes)
        finally:
            try:
                cleanup = _invoke(
                    ["docker", "--host=unix:///var/run/docker.sock", "rm", "-f", name],
                    b"", _CONTROL_TIMEOUT, 4096,
                )
                if cleanup.timed_out:
                    cleanup_error = "Container cleanup timed out; manual inspection required"
                elif cleanup.exit_code != 0 and b"no such container" not in cleanup.stderr.lower():
                    cleanup_error = "Container cleanup failed; manual inspection required"
            except (SandboxLabError, OSError) as exc:
                cleanup_error = f"Container cleanup failed: {exc}"
            if cleanup_error and (pending := sys.exception()) is not None:
                pending.add_note(cleanup_error)

        return LabResult(
            result.stdout, result.stderr, result.exit_code, result.timed_out,
            result.stdout_truncated, result.stderr_truncated, name, cleanup_error,
        )