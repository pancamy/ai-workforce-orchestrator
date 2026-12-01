"""Run fixed Git and pytest operations against a bounded task workspace in Docker.

This backend is a defense-in-depth boundary, not a formal guarantee against Docker,
kernel, or hypervisor vulnerabilities. Callers must pass a private task checkout,
never the source repository. A task-local ``.git`` directory may be transferred; a
worktree ``.git`` file (which points into another repository) is rejected.
"""

from __future__ import annotations

import ctypes
import errno
import io
import json
import math
import os
import posixpath
import re
import selectors
import shutil
import signal
import stat
import subprocess
import tarfile
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_FILES = 10_000
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
MAX_ARCHIVE_BYTES = 110 * 1024 * 1024
_CONTROL_TIMEOUT = 5.0
_DEFAULT_TIMEOUT = 120.0
_DOCKER_HOST = "unix:///var/run/docker.sock"
_DOCKER_PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
_IMAGE = re.compile(
    r"(?:sha256:[0-9a-f]{64}|"
    r"(?:[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]{1,5})?/)*"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*@sha256:[0-9a-f]{64})\Z",
    re.ASCII,
)
_HASH = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)
_BRANCH = re.compile(r"workforce/[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z", re.ASCII)
_GIT_CONFIG = (
    b"[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n"
    b"\tbare = false\n\tlogallrefupdates = true\n"
)


class SandboxWorkspaceError(RuntimeError):
    """The workspace could not be safely transferred or operated on."""


class DockerUnavailableError(SandboxWorkspaceError):
    """The local Docker CLI or daemon is unavailable."""


@dataclass(frozen=True, slots=True)
class SandboxResult:
    operation: str
    stdout: bytes
    stderr: bytes
    exit_code: int | None
    timed_out: bool
    stdout_truncated: bool
    stderr_truncated: bool
    container_name: str
    cleanup_error: str | None = None


@dataclass(frozen=True, slots=True)
class _ProcessResult:
    stdout: bytes
    stderr: bytes
    exit_code: int | None
    timed_out: bool
    stdout_truncated: bool
    stderr_truncated: bool


@dataclass(slots=True)
class _Budget:
    files: int = 0
    directories: int = 0
    total: int = 0


def _validate_image(image: str) -> None:
    if not isinstance(image, str) or len(image) > 255 or not _IMAGE.fullmatch(image):
        raise ValueError("image must be a local sha256 image ID or a repository@sha256 digest")


def _validate_timeout(timeout: float) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout <= 3600
        or not math.isfinite(timeout)
    ):
        raise ValueError("timeout must be finite and between 0 and 3600 seconds")
    return float(timeout)


def _safe_relative_path(value: str, *, allow_dot: bool = False) -> str:
    if not isinstance(value, str) or not value or "\0" in value or "\\" in value or posixpath.isabs(value):
        raise ValueError("path must be a non-empty relative POSIX path")
    parts = value.split("/")
    if any(part in {"..", ""} for part in parts):
        raise ValueError("path must not traverse outside the workspace")
    clean = tuple(part for part in parts if part != ".")
    if not clean:
        if allow_dot and value in {".", "./"}:
            return "."
        raise ValueError("path must name an entry inside the workspace")
    if any(part == ".git" or part.lower().startswith(".env") for part in clean):
        raise ValueError("path must not name protected workspace metadata")
    return "/".join(clean)


def _arguments(operation: str, args: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "git_init": set(),
        "git_branch": {"branch"},
        "git_checkout": {"branch"},
        "git_branch_current": set(),
        "git_status": set(),
        "git_stage": {"paths"},
        "git_commit": {"message"},
        "git_head": set(),
        "git_diff": {"base"},
        "git_export_diff": {"base"},
        "pytest": {"target"},
        "project_probe": {"profile", "cwd"},
    }
    if not isinstance(operation, str) or operation not in allowed:
        raise ValueError("operation is not allowlisted")
    if set(args) != allowed[operation]:
        raise ValueError(f"{operation} requires exactly these arguments: {', '.join(sorted(allowed[operation])) or '(none)'}")
    if operation == "git_branch":
        branch = args["branch"]
        if not isinstance(branch, str) or not _BRANCH.fullmatch(branch):
            raise ValueError("branch must be workforce/<canonical UUID>")
        return {"branch": branch}
    if operation == "git_checkout":
        branch = args["branch"]
        if not isinstance(branch, str) or (branch != "main" and not _BRANCH.fullmatch(branch)):
            raise ValueError("branch must be main or workforce/<canonical UUID>")
        return {"branch": branch}
    if operation == "git_stage":
        paths = args["paths"]
        if not isinstance(paths, list) or not 1 <= len(paths) <= 100:
            raise ValueError("paths must be a list of 1 to 100 relative paths")
        normalized = [_safe_relative_path(path, allow_dot=True) for path in paths]
        if len(set(normalized)) != len(normalized):
            raise ValueError("paths must not contain duplicates")
        return {"paths": normalized}
    if operation == "git_commit":
        message = args["message"]
        if (
            not isinstance(message, str)
            or not message.strip()
            or any(char in message for char in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029\0")
        ):
            raise ValueError("message must be a non-empty single line")
        try:
            message_size = len(message.encode("utf-8", "strict"))
        except UnicodeEncodeError as exc:
            raise ValueError("message must be valid UTF-8") from exc
        if message_size > 2000:
            raise ValueError("message exceeds 2000 UTF-8 bytes")
        return {"message": message}
    if operation in {"git_diff", "git_export_diff"}:
        base = args["base"]
        if not isinstance(base, str) or not _HASH.fullmatch(base):
            raise ValueError("base must be a full lowercase Git commit hash")
        return {"base": base}
    if operation == "pytest":
        return {"target": _safe_relative_path(args["target"], allow_dot=True)}
    if operation == "project_probe":
        profile = args["profile"]
        if not isinstance(profile, str) or profile not in {
            "python", "node", "go", "rust", "maven", "gradle", "dotnet", "php", "ruby", "cmake",
        }:
            raise ValueError("profile is not an allowlisted project runtime")
        return {"profile": profile, "cwd": _safe_relative_path(args["cwd"], allow_dot=True)}
    return {}


def _docker_env(config_directory: str) -> dict[str, str]:
    # No inherited DOCKER_HOST/CONTEXT, proxy, credential, or secret variables.
    return {"PATH": _DOCKER_PATH, "DOCKER_CONFIG": config_directory}


def _invoke(argv: list[str], data: bytes = b"", timeout: float = _CONTROL_TIMEOUT,
            limit: int = MAX_OUTPUT_BYTES) -> _ProcessResult:
    """Run Docker with bounded pipes, a clean context, and descendant cleanup."""
    with tempfile.TemporaryDirectory(prefix="workforce-docker-config-") as config:
        os.chmod(config, 0o700)
        try:
            process = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                start_new_session=True,
                env=_docker_env(config),
                cwd=config,
                shell=False,
            )
        except FileNotFoundError as exc:
            raise DockerUnavailableError("Docker CLI is unavailable") from exc
        except OSError as exc:
            raise SandboxWorkspaceError("Could not start Docker CLI") from exc

        assert process.stdin and process.stdout and process.stderr
        selector = selectors.DefaultSelector()
        streams = {"stdout": bytearray(), "stderr": bytearray()}
        truncated = {"stdout": False, "stderr": False}
        offset = 0
        deadline = time.monotonic() + timeout
        timed_out = False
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
                            offset += os.write(stream.fileno(), data[offset:offset + 65536])
                        except BrokenPipeError:
                            offset = len(data)
                        if offset == len(data):
                            selector.unregister(stream)
                            stream.close()
                        continue
                    try:
                        chunk = os.read(stream.fileno(), 65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(stream)
                        stream.close()
                    else:
                        remaining_cap = max(0, limit - len(streams[name]))
                        streams[name].extend(chunk[:remaining_cap])
                        truncated[name] |= len(chunk) > remaining_cap
        finally:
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
            bytes(streams["stdout"]), bytes(streams["stderr"]), process.returncode,
            timed_out, truncated["stdout"], truncated["stderr"],
        )


def _inspect_image(image: str) -> None:
    result = _invoke(
        ["docker", f"--host={_DOCKER_HOST}", "image", "inspect", "--format",
         "{{json .Config.Volumes}}", image], limit=4096,
    )
    if result.timed_out:
        raise DockerUnavailableError("Docker daemon did not respond to image inspection")
    if result.exit_code != 0:
        message = result.stderr.lower()
        if any(term in message for term in (b"cannot connect", b"daemon is not running", b"connection refused")):
            raise DockerUnavailableError("Docker daemon is unavailable")
        raise SandboxWorkspaceError("Local digest-pinned image inspection failed")
    if result.stdout_truncated:
        raise SandboxWorkspaceError("Image volume metadata exceeded the inspection limit")
    try:
        volumes = json.loads(result.stdout)
    except (ValueError, UnicodeDecodeError) as exc:
        raise SandboxWorkspaceError("Invalid image volume metadata") from exc
    if volumes not in (None, {}):
        raise SandboxWorkspaceError("Image-declared volumes are not allowed")


def _canonical_workspace(workspace: str | os.PathLike[str]) -> tuple[Path, Path, os.stat_result]:
    raw = Path(workspace).expanduser()
    root_info = os.lstat(raw)
    if not stat.S_ISDIR(root_info.st_mode):
        raise PermissionError("Task workspace must be a real directory, not a symlink")
    root = raw.resolve(strict=True)
    parent = root.parent
    parent_info = os.stat(parent, follow_symlinks=False)
    if (
        not stat.S_ISDIR(parent_info.st_mode)
        or parent_info.st_uid != os.geteuid()
        or stat.S_IMODE(parent_info.st_mode) != 0o700
    ):
        raise PermissionError("Task workspace parent must be owned by the current user and mode 0700")
    actual = os.stat(root, follow_symlinks=False)
    if not stat.S_ISDIR(actual.st_mode) or (actual.st_dev, actual.st_ino) != (root_info.st_dev, root_info.st_ino):
        raise PermissionError("Task workspace changed while being opened")
    return root, parent, actual


def _open_directory(path: Path) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _is_filtered(parts: tuple[str, ...]) -> bool:
    """Exclude sensitive host files while allowing task-local Git metadata."""
    if parts == (".git", "config"):
        return False  # Replaced with a minimal safe config before transfer.
    for index, component in enumerate(parts):
        name = component.lower()
        if name == ".git":
            continue
        if (
            name in {".ssh", "config", "settings"}
            or name.startswith(".env")
            or name.endswith((".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3", ".db"))
            or any(word in name for word in ("secret", "credential", "private", "production", "prod"))
        ):
            return True
        if index and parts[0] == ".git" and (
            name in {"hooks", "config.worktree", "commondir", "gitdir"}
            or (len(parts) >= 3 and parts[1:3] == ("objects", "info") and name == "alternates")
        ):
            return True
    return False


def _archive_workspace(root: Path, expected: os.stat_result) -> bytes:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise PermissionError("Safe descriptor-relative filesystem access is unavailable")
    root_fd = _open_directory(root)
    budget = _Budget()
    output = io.BytesIO()
    try:
        pinned = os.fstat(root_fd)
        if (pinned.st_dev, pinned.st_ino) != (expected.st_dev, expected.st_ino):
            raise PermissionError("Task workspace changed while being opened")
        with tarfile.open(fileobj=output, mode="w", format=tarfile.PAX_FORMAT) as archive:
            def visit(directory_fd: int, parts: tuple[str, ...], included: bool = True) -> None:
                names = sorted(os.listdir(directory_fd))
                for name in names:
                    if name in {".", ".."} or "/" in name or "\\" in name or "\0" in name:
                        raise PermissionError("Invalid workspace entry name")
                    child_parts = (*parts, name)
                    source_info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    if name == ".git" and parts:
                        raise PermissionError("Nested Git metadata is not permitted in a task workspace")
                    if stat.S_ISDIR(source_info.st_mode):
                        budget.directories += 1
                        if budget.directories > MAX_FILES:
                            raise ValueError("Workspace exceeds maximum directory count")
                        include_entry = included and not _is_filtered(child_parts)
                        child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
                        try:
                            opened = os.fstat(child_fd)
                            if (opened.st_dev, opened.st_ino) != (source_info.st_dev, source_info.st_ino):
                                raise PermissionError("Workspace directory changed during transfer")
                            if include_entry:
                                path = "/".join(child_parts)
                                info = tarfile.TarInfo(path)
                                info.type = tarfile.DIRTYPE
                                info.mode = 0o755
                                info.mtime = 0
                                info.uid = info.gid = 0
                                info.uname = info.gname = ""
                                archive.addfile(info)
                            visit(child_fd, child_parts, include_entry)
                        finally:
                            os.close(child_fd)
                    elif stat.S_ISREG(source_info.st_mode):
                        budget.files += 1
                        if budget.files > MAX_FILES:
                            raise ValueError("Workspace exceeds maximum file count")
                        if source_info.st_nlink != 1:
                            raise PermissionError("Workspace contains a hard-linked file")
                        if source_info.st_size > MAX_FILE_BYTES:
                            raise ValueError("Workspace file exceeds 10 MiB")
                        budget.total += source_info.st_size
                        if budget.total > MAX_TOTAL_BYTES:
                            raise ValueError("Workspace exceeds 100 MiB")
                        if included and not _is_filtered(child_parts):
                            relative = "/".join(child_parts)
                            if child_parts == (".git", "config"):
                                content = _GIT_CONFIG
                            else:
                                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
                                try:
                                    opened = os.fstat(fd)
                                    if (
                                        not stat.S_ISREG(opened.st_mode)
                                        or opened.st_nlink != 1
                                        or (opened.st_dev, opened.st_ino) != (source_info.st_dev, source_info.st_ino)
                                    ):
                                        raise PermissionError("Workspace file changed during transfer")
                                    chunks = bytearray()
                                    while len(chunks) <= MAX_FILE_BYTES:
                                        chunk = os.read(fd, min(65536, MAX_FILE_BYTES + 1 - len(chunks)))
                                        if not chunk:
                                            break
                                        chunks.extend(chunk)
                                    if len(chunks) != opened.st_size or len(chunks) > MAX_FILE_BYTES:
                                        raise PermissionError("Workspace file size changed during transfer")
                                    after = os.fstat(fd)
                                    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                                        opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns
                                    ):
                                        raise PermissionError("Workspace file changed during transfer")
                                    content = bytes(chunks)
                                finally:
                                    os.close(fd)
                            info = tarfile.TarInfo(relative)
                            info.size = len(content)
                            info.mode = 0o755 if source_info.st_mode & 0o111 else 0o644
                            info.mtime = 0
                            info.uid = info.gid = 0
                            info.uname = info.gname = ""
                            archive.addfile(info, io.BytesIO(content))
                    else:
                        raise PermissionError("Workspace contains a symlink or special file")
            visit(root_fd, ())
        packed = output.getvalue()
        if len(packed) > MAX_ARCHIVE_BYTES:
            raise ValueError("Workspace archive exceeds transfer limit")
        return packed
    finally:
        os.close(root_fd)


def _pack_workspace(workspace: Path, expected: os.stat_result) -> bytes:
    git_entry = workspace / ".git"
    try:
        info = os.lstat(git_entry)
    except FileNotFoundError:
        info = None
    if info is not None and not stat.S_ISDIR(info.st_mode):
        raise PermissionError("Task .git must be a task-local directory; source worktree .git pointers are rejected")
    return _archive_workspace(workspace, expected)


def _frame_request(operation: str, args: dict[str, Any], archive: bytes, timeout: float) -> bytes:
    metadata = json.dumps(
        {"operation": operation, "args": args, "timeout": timeout}, separators=(",", ":")
    ).encode("utf-8")
    if len(metadata) > 4096:
        raise ValueError("Operation metadata is too large")
    return len(metadata).to_bytes(4, "big") + metadata + len(archive).to_bytes(8, "big") + archive


def _decode_response(data: bytes, *, truncated: bool) -> tuple[dict[str, Any], bytes, bytes, bytes]:
    if truncated or len(data) < 4:
        raise SandboxWorkspaceError("Container response was truncated")
    meta_size = int.from_bytes(data[:4], "big")
    if not 1 <= meta_size <= 4096 or len(data) < 4 + meta_size:
        raise SandboxWorkspaceError("Container response has invalid metadata framing")
    try:
        metadata = json.loads(data[4:4 + meta_size])
    except (ValueError, UnicodeDecodeError) as exc:
        raise SandboxWorkspaceError("Container response metadata is invalid") from exc
    required = {"exit_code", "timed_out", "stdout_size", "stderr_size", "stdout_truncated", "stderr_truncated", "archive_size"}
    if not isinstance(metadata, dict) or set(metadata) != required:
        raise SandboxWorkspaceError("Container response metadata is incomplete")
    if (
        type(metadata["exit_code"]) is not int
        or type(metadata["timed_out"]) is not bool
        or type(metadata["stdout_truncated"]) is not bool
        or type(metadata["stderr_truncated"]) is not bool
    ):
        raise SandboxWorkspaceError("Container response status fields are invalid")
    sizes = [metadata[key] for key in ("stdout_size", "stderr_size", "archive_size")]
    if any(type(size) is not int or size < 0 for size in sizes):
        raise SandboxWorkspaceError("Container response lengths are invalid")
    stdout_size, stderr_size, archive_size = sizes
    if stdout_size > MAX_OUTPUT_BYTES or stderr_size > MAX_OUTPUT_BYTES or archive_size > MAX_ARCHIVE_BYTES:
        raise SandboxWorkspaceError("Container response exceeds transfer limits")
    body = data[4 + meta_size:]
    if len(body) != stdout_size + stderr_size + archive_size:
        raise SandboxWorkspaceError("Container response length does not match its frame")
    first = stdout_size
    second = first + stderr_size
    return metadata, body[:first], body[first:second], body[second:]


def _supervisor_script() -> str:
    """Trusted fixed code; request values are parsed as data and never shell text."""
    return _SUPERVISOR


_SUPERVISOR = r'''import io,json,os,posixpath,re,selectors,signal,stat,subprocess,sys,tarfile,time
MAXF=10000; MAXDIR=10000; MAXFILE=10*1024*1024; MAXTOTAL=100*1024*1024; MAXARCH=110*1024*1024; MAXOUT=65536
CFG=b"[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n\tlogallrefupdates = true\n"
def readn(stream,n):
    if n<0 or n>MAXARCH+8192: raise ValueError('frame size invalid')
    out=bytearray()
    while len(out)<n:
        chunk=stream.read(min(65536,n-len(out)))
        if not chunk: raise ValueError('truncated request frame')
        out.extend(chunk)
    return bytes(out)
class Limited:
    def __init__(self,stream,size): self.stream=stream; self.remaining=size
    def read(self,size=-1):
        if self.remaining<=0: return b''
        if size<0: size=min(65536,self.remaining)
        data=self.stream.read(min(size,self.remaining)); self.remaining-=len(data); return data
def cleanpath(name):
    if not isinstance(name,str) or not name or name.startswith('/') or '\\' in name or '\0' in name: raise ValueError('unsafe archive path')
    parts=name.split('/')
    if any(p in ('','..','.') for p in parts): raise ValueError('unsafe archive path')
    if '.git' in parts[1:]: raise ValueError('nested Git metadata is forbidden')
    return parts
def checkpath(value,dot=False):
    if not isinstance(value,str) or not value or value.startswith('/') or '\\' in value or '\0' in value: raise ValueError('unsafe operation path')
    parts=value.split('/')
    if value=='.' and dot: return
    if any(p in ('','.','..') for p in parts) or any(p=='.git' or p.lower().startswith('.env') for p in parts): raise ValueError('unsafe operation path')
    if any(any(word in p.lower() for word in ('secret','credential','private','production','prod')) for p in parts): raise ValueError('protected operation path')
def validate(op,args):
    expected={'git_init':set(),'git_branch':{'branch'},'git_checkout':{'branch'},'git_branch_current':set(),'git_status':set(),'git_stage':{'paths'},'git_commit':{'message'},'git_head':set(),'git_diff':{'base'},'git_export_diff':{'base'},'pytest':{'target'},'project_probe':{'profile','cwd'}}
    if not isinstance(op,str) or op not in expected or set(args)!=expected[op]: raise ValueError('operation arguments invalid')
    if op=='git_branch' and (not isinstance(args['branch'],str) or not re.fullmatch(r'workforce/[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}',args['branch'])): raise ValueError('branch invalid')
    if op=='git_checkout' and (not isinstance(args['branch'],str) or (args['branch']!='main' and not re.fullmatch(r'workforce/[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}',args['branch']))): raise ValueError('branch invalid')
    if op=='git_stage':
        paths=args['paths']
        if not isinstance(paths,list) or not 1<=len(paths)<=100: raise ValueError('paths invalid')
        for path in paths: checkpath(path,True)
        if len(set(paths))!=len(paths): raise ValueError('duplicate staging paths')
    if op=='git_commit':
        message=args['message']
        if not isinstance(message,str) or not message.strip() or any(c in message for c in '\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029\0') or len(message.encode('utf-8'))>2000: raise ValueError('commit message invalid')
    if op in ('git_diff','git_export_diff') and (not isinstance(args['base'],str) or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})',args['base'])): raise ValueError('base hash invalid')
    if op=='pytest': checkpath(args['target'],True)
    if op=='project_probe':
        if args['profile'] not in ('python','node','go','rust','maven','gradle','dotnet','php','ruby','cmake'): raise ValueError('project profile invalid')
        checkpath(args['cwd'],True)
def extract(stream):
    files=total=dirs=0; seen=set(); kinds={}
    root='/workspace'
    with tarfile.open(fileobj=stream,mode='r|') as tar:
        for m in tar:
            parts=cleanpath(m.name.rstrip('/') if m.isdir() else m.name)
            name='/'.join(parts)
            if name in seen: raise ValueError('duplicate archive entry')
            seen.add(name)
            if m.isdir(): kind='dir'
            elif m.isreg(): kind='file'
            else: raise ValueError('links and special archive entries are forbidden')
            if kind=='dir':
                dirs+=1
                if dirs>MAXDIR: raise ValueError('too many directories')
            if parts==['.git'] and kind!='dir': raise ValueError('task .git must be a directory')
            if (kind=='file' and (m.size<0 or m.size>MAXFILE)) or (kind=='dir' and m.size!=0): raise ValueError('archive entry size invalid')
            files += kind=='file'
            if files>MAXF: raise ValueError('too many files')
            total += m.size
            if total>MAXTOTAL: raise ValueError('archive exceeds total byte limit')
            for i in range(1,len(parts)):
                parent='/'.join(parts[:i])
                if kinds.get(parent)=='file': raise ValueError('file used as directory')
                kinds.setdefault(parent,'dir')
            if name in kinds and kinds[name]!=kind: raise ValueError('conflicting archive entries')
            kinds[name]=kind
            path=os.path.join(root,*parts)
            parent=os.path.dirname(path)
            os.makedirs(parent,mode=0o755,exist_ok=True)
            if kind=='dir':
                os.makedirs(path,mode=0o755,exist_ok=True); os.chmod(path,0o755); continue
            src=tar.extractfile(m)
            if src is None: raise ValueError('missing archive file body')
            flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_NOFOLLOW',0)
            fd=os.open(path,flags,0o644)
            try:
                remaining=m.size
                while remaining:
                    block=src.read(min(65536,remaining))
                    if not block: raise ValueError('short archive file')
                    view=memoryview(block)
                    while view:
                        written=os.write(fd,view); view=view[written:]
                    remaining-=len(block)
            finally: os.close(fd)
    if os.path.isdir(root+'/.git'):
        with open(root+'/.git/config','wb') as f: f.write(CFG)
def redact(raw):
    text=raw.decode('utf-8','replace')
    patterns=[(r'(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+',r'\1[REDACTED]'),(r'(?i)((?:api[_-]?key|token|password|secret)\s*[:=]\s*[\"\']?)[^\s,;\"\']+',r'\1[REDACTED]'),(r'\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b','[REDACTED]')]
    for p,r in patterns: text=re.sub(p,r,text)
    return text.encode('utf-8')[:MAXOUT]
def command(op,args):
    if op.startswith('git_') and op!='git_init':
        if not os.path.isdir('/workspace/.git'): raise ValueError('task-local Git repository is not initialized')
        with open('/workspace/.git/config','wb') as f: f.write(CFG)
    git=['git','-c','core.hooksPath=/dev/null','-c','core.attributesFile=/dev/null','-c','core.fsmonitor=false','-c','credential.helper=','-c','diff.external=']
    if op=='git_init': return git+['init','--quiet','--initial-branch=main','/workspace']
    if op=='git_branch': return git+['switch','-c',args['branch']]
    if op=='git_checkout': return git+['switch',args['branch']]
    if op=='git_branch_current': return git+['branch','--show-current']
    if op=='git_status': return git+['status','--short','--branch']
    if op=='git_stage': return git+['add','--all','--']+args['paths']
    if op=='git_commit': return git+['-c','user.name=Workforce','-c','user.email=workforce@localhost','commit','--quiet','-m',args['message']]
    if op=='git_head': return git+['rev-parse','--verify','HEAD']
    if op=='git_diff': return git+['diff','--no-ext-diff','--no-textconv','--no-color',args['base'],'--']
    if op=='git_export_diff':
        script=("import base64,json,subprocess,sys\n"
                "base=sys.argv[1]\n"
                "git=['git','-c','core.hooksPath=/dev/null','-c','core.attributesFile=/dev/null','-c','core.fsmonitor=false','-c','credential.helper=','-c','diff.external=']\n"
                "diff=subprocess.run(git+['diff','--no-ext-diff','--no-textconv','--no-color',base,'--'],capture_output=True,check=False)\n"
                "names=subprocess.run(git+['-c','core.quotePath=true','diff','--name-only','-z','--no-ext-diff','--no-textconv','--no-color',base,'--'],capture_output=True,check=False)\n"
                "if diff.returncode or names.returncode: sys.stderr.write('git diff failed'); sys.exit(1)\n"
                "data={'patch':base64.b64encode(diff.stdout).decode('ascii'),'paths':base64.b64encode(names.stdout).decode('ascii')}\n"
                "encoded=json.dumps(data,separators=(',',':'))\n"
                "if len(encoded)>60000: sys.stderr.write('export exceeds limit'); sys.exit(2)\n"
                "print(encoded)\n")
        return ['python3','-c',script,args['base']]
    if op=='project_probe':
        profile=args['profile']
        commands={
            'python':['python3','-u','-m','pytest','-q','--tb=short','-p','no:cacheprovider'],
            'node':['node','--test'],
            'go':['go','test','-mod=readonly','./...'],
            'rust':['cargo','test','--locked','--offline'],
            'maven':['mvn','-o','-B','test'],
            'gradle':['gradle','--offline','test','--no-daemon'],
            'dotnet':['dotnet','test','--no-restore','--verbosity','minimal'],
            'php':['phpunit'],
            'ruby':['ruby','-Itest','-e',"tests=Dir.glob('test/**/*_test.rb') + Dir.glob('spec/**/*_spec.rb'); abort('no Ruby test files found') if tests.empty?; tests.each { |file| require File.expand_path(file) }"],
            'cmake':['python3','-c',"import subprocess,sys\nsteps=[['cmake','-S','.','-B','/workspace/.workforce-build','-DBUILD_TESTING=ON'],['cmake','--build','/workspace/.workforce-build','--parallel','1'],['ctest','--test-dir','/workspace/.workforce-build','--output-on-failure']]\nfor command in steps:\n result=subprocess.run(command,check=False)\n if result.returncode: sys.exit(result.returncode)\n"],
        }
        return commands[profile]
    # Do not use Python -I here: pytest needs the task workspace on sys.path
    # to import top-level modules. The container has no host PYTHONPATH, user
    # site packages are disabled, the cwd is the private /workspace tmpfs, and
    # network access is disabled.
    if op=='pytest': return ['python3','-u','-m','pytest','-q','-p','no:cacheprovider','/workspace/'+args['target']]
    raise ValueError('operation is not allowlisted')
def runchild(argv,timeout,cwd='/workspace'):
    env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':'/tmp','LANG':'C.UTF-8','PYTHONNOUSERSITE':'1','PYTHONDONTWRITEBYTECODE':'1','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_AUTHOR_NAME':'Workforce','GIT_AUTHOR_EMAIL':'workforce@localhost','GIT_COMMITTER_NAME':'Workforce','GIT_COMMITTER_EMAIL':'workforce@localhost'}
    env.update({'GOPROXY':'off','GOSUMDB':'off','CARGO_NET_OFFLINE':'true','npm_config_offline':'true','DOTNET_CLI_TELEMETRY_OPTOUT':'1'})
    p=subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True,bufsize=0,shell=False)
    sel=selectors.DefaultSelector(); captures={'out':bytearray(),'err':bytearray()}; cuts={'out':False,'err':False}; deadline=time.monotonic()+timeout; timed=False; drain_deadline=None
    for label,stream in (('out',p.stdout),('err',p.stderr)):
        os.set_blocking(stream.fileno(),False); sel.register(stream,selectors.EVENT_READ,label)
    try:
        while sel.get_map() or p.poll() is None:
            remaining=deadline-time.monotonic()
            if not timed and remaining<=0:
                timed=True
                try: os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError: pass
                drain_deadline=time.monotonic()+2
            if timed and time.monotonic()>=drain_deadline:
                break
            for key,_ in sel.select(max(0,min(remaining if not timed else drain_deadline-time.monotonic(),0.1))):
                label=key.data
                try: chunk=os.read(key.fileobj.fileno(),65536)
                except BlockingIOError: continue
                if not chunk: sel.unregister(key.fileobj); key.fileobj.close(); continue
                cap=max(0,MAXOUT-len(captures[label])); captures[label].extend(chunk[:cap]); cuts[label]|=len(chunk)>cap
                path='/out/'+label
                with open(path,'ab') as f:
                    available=max(0,MAXOUT-f.tell()); f.write(chunk[:available])
            if timed and time.monotonic()>=drain_deadline and sel.get_map():
                for key in list(sel.get_map().values()):
                    try: sel.unregister(key.fileobj); key.fileobj.close()
                    except Exception: pass
                break
    finally:
        try: os.killpg(p.pid,signal.SIGKILL)
        except ProcessLookupError: pass
        sel.close()
        try: p.wait(timeout=1)
        except subprocess.TimeoutExpired: pass
    return p.returncode,timed,captures,cuts
def export():
    count=total=dirs_count=0; dest='/out/workspace.tar'
    with tarfile.open(dest,'w',format=tarfile.PAX_FORMAT) as tar:
        for current,dirs,names in os.walk('/workspace',topdown=True,followlinks=False):
            dirs.sort(); names.sort(); rel=os.path.relpath(current,'/workspace'); prefix='' if rel=='.' else rel
            for name in list(dirs):
                path=os.path.join(current,name); st=os.lstat(path)
                if not stat.S_ISDIR(st.st_mode): raise ValueError('workspace export contains a non-directory')
                dirs_count+=1
                if dirs_count>MAXDIR: raise ValueError('too many workspace directories')
                if name=='.git' and prefix: raise ValueError('nested Git metadata is forbidden')
                parts=tuple(prefix.split('/')) if prefix else ()
                parts=parts+(name,)
                if filtered(parts): dirs.remove(name); continue
                arc=os.path.join(prefix,name) if prefix else name
                info=tarfile.TarInfo(arc); info.type=tarfile.DIRTYPE; info.mode=0o755; info.mtime=0; info.uid=info.gid=0; tar.addfile(info)
            for name in names:
                path=os.path.join(current,name); st=os.lstat(path)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1: raise ValueError('workspace export contains a link or special file')
                if name=='.git': raise ValueError('task .git must remain a directory')
                parts=tuple(prefix.split('/')) if prefix else ()
                parts=parts+(name,)
                if filtered(parts): continue
                count+=1; total+=st.st_size
                if count>MAXF or st.st_size>MAXFILE or total>MAXTOTAL: raise ValueError('workspace export exceeds limits')
                if name=='config' and prefix=='.git': data=CFG
                else:
                    with open(path,'rb') as f: data=f.read(MAXFILE+1)
                if len(data)>MAXFILE: raise ValueError('workspace export file too large')
                arc=os.path.join(prefix,name) if prefix else name
                info=tarfile.TarInfo(arc); info.size=len(data); info.mode=0o755 if st.st_mode&0o111 else 0o644; info.mtime=0; info.uid=info.gid=0; tar.addfile(info,io.BytesIO(data))
            if os.path.getsize(dest)>MAXARCH: raise ValueError('workspace archive exceeds limit')
    if os.path.getsize(dest)>MAXARCH: raise ValueError('workspace archive exceeds limit')
    return os.path.getsize(dest)
def filtered(parts):
    if parts==('.git','config'): return False
    for i,part in enumerate(parts):
        name=part.lower()
        if name=='.git': continue
        if name in ('.ssh','config','settings') or name.startswith('.env') or name.endswith(('.pem','.key','.p12','.pfx','.sqlite','.sqlite3','.db')) or any(x in name for x in ('secret','credential','private','production','prod')): return True
        if i and parts[0]=='.git' and (name in ('hooks','config.worktree','commondir','gitdir') or (len(parts)>=3 and parts[1:3]==('objects','info') and name=='alternates')): return True
    return False
def main():
    meta={}; out=err=b''; archive=b''; phase='request'
    try:
        ml=int.from_bytes(readn(sys.stdin.buffer,4),'big')
        if not 1<=ml<=4096: raise ValueError('metadata frame invalid')
        request=json.loads(readn(sys.stdin.buffer,ml).decode('utf-8'))
        if set(request)!={'operation','args','timeout'} or not isinstance(request['args'],dict): raise ValueError('request invalid')
        validate(request['operation'],request['args'])
        timeout=request['timeout']
        if isinstance(timeout,bool) or not isinstance(timeout,(int,float)) or not 0<timeout<=3600: raise ValueError('timeout invalid')
        size=int.from_bytes(readn(sys.stdin.buffer,8),'big')
        if size>MAXARCH: raise ValueError('archive input too large')
        limited=Limited(sys.stdin.buffer,size)
        phase='extract'
        os.chmod('/workspace',0o1777); os.chmod('/out',0o700)
        extract(limited)
        while limited.remaining:
            tail=limited.read(65536)
            if any(tail): raise ValueError('trailing archive data')
        if sys.stdin.buffer.read(1): raise ValueError('trailing request bytes')
        with open('/out/out','wb'): pass
        with open('/out/err','wb'): pass
        phase='run'
        working_directory='/workspace'
        if request['operation']=='project_probe':
            working_directory=os.path.join('/workspace',request['args']['cwd'])
            if not os.path.isdir(working_directory): raise ValueError('project directory is unavailable')
        code,timed,captures,cuts=runchild(command(request['operation'],request['args']),timeout,working_directory)
        if request['operation']=='git_init' and code==0 and not timed:
            code,timed,captures,cuts=runchild(
                ['git','-c','core.hooksPath=/dev/null','-c','core.attributesFile=/dev/null',
                 '-c','core.fsmonitor=false','-c','credential.helper=','-c','diff.external=',
                 '-c','user.name=Workforce','-c','user.email=workforce@localhost',
                 'commit','--allow-empty','--quiet','-m','Workforce baseline snapshot'],timeout)
        out=redact(bytes(captures['out'])); err=redact(bytes(captures['err']))
        phase='export'
        archive_size=0 if request['operation']=='project_probe' else export()
        meta={'exit_code':code,'timed_out':timed,'stdout_size':len(out),'stderr_size':len(err),'stdout_truncated':cuts['out'],'stderr_truncated':cuts['err'],'archive_size':archive_size}
    except BaseException as exc:
        err=redact((type(exc).__name__+' during '+phase+': sandbox operation failed').encode())
        meta={'exit_code':125,'timed_out':False,'stdout_size':0,'stderr_size':len(err),'stdout_truncated':False,'stderr_truncated':False,'archive_size':0}
    encoded=json.dumps(meta,separators=(',',':')).encode()
    sys.stdout.buffer.write(len(encoded).to_bytes(4,'big')+encoded+out+err); sys.stdout.buffer.flush()
    if meta['archive_size']:
        with open('/out/workspace.tar','rb') as f:
            while True:
                block=f.read(65536)
                if not block: break
                sys.stdout.buffer.write(block)
    sys.stdout.buffer.flush()
main()
'''


def _extract_archive(data: bytes, destination: Path) -> None:
    if len(data) > MAX_ARCHIVE_BYTES:
        raise SandboxWorkspaceError("Workspace archive exceeds transfer limit")
    files = total = directories = 0
    seen: set[str] = set()
    kinds: dict[str, str] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for member in archive:
                raw_name = member.name.rstrip("/") if member.isdir() else member.name
                if not raw_name or raw_name.startswith("/") or "\\" in raw_name or "\0" in raw_name:
                    raise SandboxWorkspaceError("Archive contains an unsafe path")
                components = raw_name.split("/")
                if any(part in {"", ".", ".."} for part in components):
                    raise SandboxWorkspaceError("Archive contains an unsafe path")
                if _filtered(tuple(components)):
                    raise SandboxWorkspaceError("Archive contains a protected workspace path")
                name = "/".join(components)
                if ".git" in components[1:]:
                    raise SandboxWorkspaceError("Archive contains nested Git metadata")
                if components == [".git"] and not member.isdir():
                    raise SandboxWorkspaceError("Archive contains a non-directory task .git entry")
                if name in seen:
                    raise SandboxWorkspaceError("Archive contains duplicate entries")
                seen.add(name)
                if member.isdir():
                    kind = "dir"
                    if member.size != 0:
                        raise SandboxWorkspaceError("Archive directory has data")
                    directories += 1
                    if directories > MAX_FILES:
                        raise SandboxWorkspaceError("Archive exceeds maximum directory count")
                elif member.isreg():
                    kind = "file"
                    if member.size < 0 or member.size > MAX_FILE_BYTES:
                        raise SandboxWorkspaceError("Archive file exceeds per-file limit")
                    files += 1
                    total += member.size
                    if files > MAX_FILES or total > MAX_TOTAL_BYTES:
                        raise SandboxWorkspaceError("Archive exceeds workspace limits")
                else:
                    raise SandboxWorkspaceError("Archive contains a link or special file")
                for index in range(1, len(components)):
                    parent = "/".join(components[:index])
                    if kinds.get(parent) == "file":
                        raise SandboxWorkspaceError("Archive uses a file as a directory")
                    kinds.setdefault(parent, "dir")
                if name in kinds and kinds[name] != kind:
                    raise SandboxWorkspaceError("Archive has conflicting entries")
                kinds[name] = kind
                path = destination.joinpath(*components)
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if kind == "dir":
                    path.mkdir(mode=0o700, exist_ok=True)
                    continue
                source = archive.extractfile(member)
                if source is None:
                    raise SandboxWorkspaceError("Archive file body is missing")
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(path, flags, 0o600)
                try:
                    remaining = member.size
                    while remaining:
                        chunk = source.read(min(65536, remaining))
                        if not chunk:
                            raise SandboxWorkspaceError("Archive file body is truncated")
                        view = memoryview(chunk)
                        while view:
                            written = os.write(fd, view)
                            if written <= 0:
                                raise SandboxWorkspaceError("Archive extraction made no progress")
                            view = view[written:]
                        remaining -= len(chunk)
                    os.fchmod(fd, 0o700 if member.mode & 0o111 else 0o600)
                finally:
                    os.close(fd)
    except (tarfile.TarError, OSError, EOFError) as exc:
        if isinstance(exc, SandboxWorkspaceError):
            raise
        raise SandboxWorkspaceError("Workspace archive is invalid") from exc


def _filtered(path_parts: tuple[str, ...]) -> bool:
    return _is_filtered(path_parts)


def _restore_filtered_entries(original: Path, replacement: Path) -> None:
    """Preserve host-only filtered entries without ever transferring them to Docker."""
    for current, dirs, files in os.walk(original, topdown=True, followlinks=False):
        current_path = Path(current)
        relative_dir = current_path.relative_to(original)
        parent_parts = () if str(relative_dir) == "." else relative_dir.parts
        for name in list(dirs):
            parts = (*parent_parts, name)
            source = current_path / name
            info = os.lstat(source)
            if _filtered(parts):
                _copy_local_filtered(source, replacement.joinpath(*parts), info)
                dirs.remove(name)
        for name in files:
            parts = (*parent_parts, name)
            if not _filtered(parts):
                continue
            source = current_path / name
            info = os.lstat(source)
            _copy_local_filtered(source, replacement.joinpath(*parts), info)


def _copy_local_filtered(source: Path, destination: Path, info: os.stat_result) -> None:
    if stat.S_ISDIR(info.st_mode):
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.scandir(source) as entries:
            for entry in entries:
                child_info = entry.stat(follow_symlinks=False)
                _copy_local_filtered(Path(entry.path), destination / entry.name, child_info)
    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        src_fd = os.open(source, flags)
        dst_fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            opened = os.fstat(src_fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or opened.st_size > MAX_FILE_BYTES:
                raise PermissionError("Filtered workspace file changed during restore")
            remaining = opened.st_size
            while remaining:
                chunk = os.read(src_fd, min(65536, remaining))
                if not chunk:
                    raise PermissionError("Filtered workspace file changed during restore")
                view = memoryview(chunk)
                while view:
                    written = os.write(dst_fd, view)
                    view = view[written:]
                remaining -= len(chunk)
        finally:
            os.close(dst_fd)
            os.close(src_fd)
    else:
        raise PermissionError("Filtered workspace contains a link or special file")


def _atomic_exchange(first: Path, second: Path) -> None:
    """Atomically exchange two sibling directories (Darwin or Linux)."""
    if os.uname().sysname == "Darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        function = getattr(libc, "renamex_np", None)
        if function is None:
            raise OSError(errno.ENOTSUP, "atomic directory exchange is unavailable")
        function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        function.restype = ctypes.c_int
        result = function(os.fsencode(first), os.fsencode(second), 0x00000002)  # RENAME_SWAP
    else:
        libc = ctypes.CDLL(None, use_errno=True)
        function = getattr(libc, "renameat2", None)
        if function is None:
            raise OSError(errno.ENOTSUP, "atomic directory exchange is unavailable")
        function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        function.restype = ctypes.c_int
        result = function(-100, os.fsencode(first), -100, os.fsencode(second), 0x2)  # RENAME_EXCHANGE
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), os.fspath(first))


def _swap_workspace(workspace: Path, parent: Path, archive_data: bytes) -> None:
    temporary = Path(tempfile.mkdtemp(prefix=".workforce-stage-", dir=parent))
    os.chmod(temporary, 0o700)
    exchanged = False
    try:
        _extract_archive(archive_data, temporary)
        _restore_filtered_entries(workspace, temporary)
        _atomic_exchange(workspace, temporary)
        exchanged = True
    finally:
        # Before exchange this is only our new tree; after exchange it is the old
        # workspace. Both are beneath the mode-0700 task parent.
        if temporary.exists():
            shutil.rmtree(temporary)
        if not exchanged and not workspace.is_dir():
            raise SandboxWorkspaceError("Workspace replacement failed; original may need recovery")


def _container_argv(name: str, image: str) -> list[str]:
    return [
        "docker", f"--host={_DOCKER_HOST}", "run", "--interactive", "--name", name,
        "--pull=never", "--network=none", "--user=65534:65534", "--read-only",
        "--tmpfs", "/workspace:rw,nosuid,nodev,size=128m,uid=65534,gid=65534,mode=1777",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
        "--tmpfs", "/out:rw,nosuid,nodev,size=128m,uid=65534,gid=65534,mode=1777",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=64",
        "--memory=256m", "--memory-swap=256m", "--cpus=1", "--log-driver=none",
        "--no-healthcheck", "--workdir=/workspace", "--entrypoint=python3", image,
        "-I", "-u", "-c", _supervisor_script(),
    ]


def _cleanup_container(name: str) -> str | None:
    try:
        result = _invoke(
            ["docker", f"--host={_DOCKER_HOST}", "rm", "-f", name],
            timeout=_CONTROL_TIMEOUT, limit=4096,
        )
    except SandboxWorkspaceError:
        return "Container cleanup failed; manual inspection may be required"
    if result.timed_out:
        return "Container cleanup timed out; manual inspection may be required"
    if result.exit_code != 0 and b"no such container" not in result.stderr.lower():
        return "Container cleanup failed; manual inspection may be required"
    return None


def run_operation(
    workspace: str | os.PathLike[str],
    image: str,
    operation: str,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    **arguments: Any,
) -> SandboxResult:
    """Run one fixed operation, importing workspace results only for workspace-mutating ops.

    ``workspace`` must be a private task checkout directly beneath a current-user
    owned mode-0700 directory. Only its task-local ``.git`` directory is eligible
    for transfer; callers must never pass the source repository. ``project_probe``
    returns bounded output but deliberately discards all container-side changes.
    """
    _validate_image(image)
    limit = _validate_timeout(timeout)
    operation_args = _arguments(operation, arguments)
    root, parent, root_info = _canonical_workspace(workspace)
    input_archive = _pack_workspace(root, root_info)
    request = _frame_request(operation, operation_args, input_archive, limit)
    _inspect_image(image)

    container_name = f"workforce-sandbox-workspace-{uuid.uuid4().hex}"
    argv = _container_argv(container_name, image)
    result: _ProcessResult | None = None
    cleanup_error: str | None = None
    pending: BaseException | None = None
    try:
        result = _invoke(argv, request, timeout=limit + 30, limit=MAX_ARCHIVE_BYTES + 2 * MAX_OUTPUT_BYTES + 8192)
        if result.timed_out:
            raise SandboxWorkspaceError("Docker operation timed out; original workspace was preserved")
        if result.exit_code != 0:
            raise SandboxWorkspaceError("Docker operation failed; original workspace was preserved")
        metadata, stdout, stderr, output_archive = _decode_response(result.stdout, truncated=result.stdout_truncated)
        if metadata["archive_size"] == 0:
            if operation != "project_probe":
                detail = stderr.decode("utf-8", "replace").strip()
                suffix = f": {detail}" if detail else ""
                raise SandboxWorkspaceError(
                    "Container did not return a workspace archive; original workspace was preserved" + suffix
                )
        else:
            _swap_workspace(root, parent, output_archive)
    except BaseException as exc:
        pending = exc
        raise
    finally:
        cleanup_error = _cleanup_container(container_name)
        if cleanup_error and pending is not None:
            pending.add_note(cleanup_error)
    assert result is not None
    return SandboxResult(
        operation=operation,
        stdout=stdout,
        stderr=stderr,
        exit_code=metadata["exit_code"],
        timed_out=metadata["timed_out"],
        stdout_truncated=metadata["stdout_truncated"],
        stderr_truncated=metadata["stderr_truncated"],
        container_name=container_name,
        cleanup_error=cleanup_error,
    )


class SandboxWorkspace:
    """Convenience client bound to a local digest-pinned image."""

    def __init__(self, image: str, *, timeout: float = _DEFAULT_TIMEOUT) -> None:
        _validate_image(image)
        self.image = image
        self.timeout = _validate_timeout(timeout)

    def verify_runtime(self) -> dict[str, str]:
        """Verify the pinned local image has Python, pytest, and Git in isolation.

        The probe mounts no workspace or host path, disables networking, and
        uses the same restricted runtime flags as sandbox commands.
        """
        from .sandbox_lab import SandboxLabError, run_python

        probe = (
            "import importlib.util, json, os, shutil, subprocess\n"
            "git = shutil.which('git')\n"
            "pytest = importlib.util.find_spec('pytest') is not None\n"
            "git_version = None\n"
            "if git:\n"
            "    result = subprocess.run([git, '--version'], capture_output=True, timeout=3, check=False)\n"
            "    if result.returncode == 0:\n"
            "        git_version = result.stdout.decode('utf-8', 'replace').strip()\n"
            "print(json.dumps({'uid': os.getuid(), 'git': git_version, 'pytest': pytest}))\n"
        )
        try:
            result = run_python(probe, self.image, timeout=min(self.timeout, 20.0))
        except SandboxLabError as exc:
            raise SandboxWorkspaceError(f"Sandbox runtime preflight failed: {exc}") from exc
        if result.timed_out or result.exit_code != 0 or result.cleanup_error:
            raise SandboxWorkspaceError("Sandbox runtime preflight failed or container cleanup was incomplete")
        try:
            data = json.loads(result.stdout)
        except (ValueError, UnicodeDecodeError) as exc:
            raise SandboxWorkspaceError("Sandbox runtime preflight returned invalid data") from exc
        if (not isinstance(data, dict) or data.get("uid") != 65534
                or not isinstance(data.get("git"), str)
                or not data["git"].startswith("git version ")
                or data.get("pytest") is not True):
            raise SandboxWorkspaceError("Sandbox image must run as uid 65534 and provide Python, Git, and pytest")
        return {"git": data["git"], "python": "python3", "pytest": "available"}

    def run(self, workspace: str | os.PathLike[str], operation: str, **arguments: Any) -> SandboxResult:
        return run_operation(workspace, self.image, operation, timeout=self.timeout, **arguments)
