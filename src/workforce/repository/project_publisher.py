from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from workforce.repository.workspace_snapshot import _protected

_HASH = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)
_BRANCH = re.compile(r"workforce/[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z", re.ASCII)
_MAX_PATCH_BYTES = 64 * 1024
_MAX_CHANGED_PATHS = 1000


class ProjectPublishError(RuntimeError):
    """A reviewed snapshot could not safely be published to the source repository."""


@dataclass(frozen=True, slots=True)
class PublishedBranch:
    name: str
    commit: str


class ProjectBranchPublisher:
    """Create a new source-repository branch from a reviewed private-snapshot patch.

    Publishing writes Git objects and one new branch ref only. It never checks out the
    branch or changes the source working tree. The patch is applied to an isolated
    temporary index based on the source HEAD captured before planning.
    """

    def __init__(self, repository: Path, *, timeout: int = 30):
        self.repository = repository.expanduser().resolve(strict=True)
        self.timeout = timeout
        self.git = shutil.which("git")
        if self.git is None:
            raise ProjectPublishError("Git is unavailable; cannot publish a project branch")
        if not self.repository.is_dir():
            raise ProjectPublishError("Configured project path is not a directory")

    @staticmethod
    def _environment(index_file: Path | None = None) -> dict[str, str]:
        environment = {
            "PATH": os.defpath + ":/opt/homebrew/bin",
            "HOME": "/tmp",
            "LANG": "C.UTF-8",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Workforce",
            "GIT_AUTHOR_EMAIL": "workforce@localhost",
            "GIT_COMMITTER_NAME": "Workforce",
            "GIT_COMMITTER_EMAIL": "workforce@localhost",
        }
        if index_file is not None:
            environment["GIT_INDEX_FILE"] = str(index_file)
        return environment

    def _run(
        self,
        arguments: list[str],
        *,
        input_bytes: bytes | None = None,
        index_file: Path | None = None,
        check: bool = True,
    ) -> bytes:
        command = [
            self.git,
            "-c", "core.hooksPath=/dev/null",
            "-c", "core.attributesFile=/dev/null",
            "-c", "core.fsmonitor=false",
            "-c", "core.untrackedCache=false",
            "-c", "commit.gpgsign=false",
            "-C", str(self.repository),
            *arguments,
        ]
        try:
            result = subprocess.run(
                command,
                input=input_bytes,
                capture_output=True,
                timeout=self.timeout,
                check=False,
                shell=False,
                cwd=self.repository,
                env=self._environment(index_file),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProjectPublishError(f"Git {arguments[0]} failed to run: {type(exc).__name__}") from exc
        if check and result.returncode != 0:
            detail = result.stderr.decode("utf-8", "replace").strip()[:2000]
            raise ProjectPublishError(f"Git {arguments[0]} failed: {detail or result.returncode}")
        return result.stdout

    def capture_clean_head(self) -> str:
        """Capture the current commit and refuse tracked/staged source modifications."""
        inside = self._run(["rev-parse", "--is-inside-work-tree"]).decode("ascii", "strict").strip()
        if inside != "true":
            raise ProjectPublishError("Branch publishing requires a non-bare Git working tree")
        root = Path(self._run(["rev-parse", "--show-toplevel"]).decode("utf-8", "strict").strip())
        if root.resolve(strict=True) != self.repository:
            raise ProjectPublishError("Configured path is not the Git working-tree root")
        head = self._run(["rev-parse", "--verify", "HEAD^{commit}"]).decode("ascii", "strict").strip()
        if not _HASH.fullmatch(head):
            raise ProjectPublishError("Git returned an invalid source HEAD")
        status = self._run(["status", "--porcelain=v1", "--untracked-files=no"])
        if status:
            raise ProjectPublishError("Source repository has staged or tracked changes; commit/stash them first")
        return head

    def publish(
        self,
        *,
        expected_head: str,
        branch: str,
        patch: bytes,
        changed_paths: list[str],
    ) -> PublishedBranch:
        """Apply a bounded patch to a temporary index and atomically create a new branch."""
        if not _HASH.fullmatch(expected_head):
            raise ProjectPublishError("Expected source HEAD is invalid")
        try:
            parsed_branch = branch.removeprefix("workforce/")
            if not _BRANCH.fullmatch(branch) or str(uuid.UUID(parsed_branch)) != parsed_branch:
                raise ValueError
        except (ValueError, AttributeError) as exc:
            raise ProjectPublishError("Branch must be workforce/<canonical UUID>") from exc
        if not isinstance(patch, bytes) or not patch or len(patch) > _MAX_PATCH_BYTES:
            raise ProjectPublishError("Patch is empty or exceeds the 64 KiB publishing limit")
        if not changed_paths or len(changed_paths) > _MAX_CHANGED_PATHS:
            raise ProjectPublishError("Changed-path list is empty or exceeds its limit")

        actual_head = self.capture_clean_head()
        if actual_head != expected_head:
            raise ProjectPublishError("Source HEAD changed during the run; refusing to publish")
        self._validate_changed_paths(changed_paths)

        ref = f"refs/heads/{branch}"
        if self._ref_exists(ref):
            raise ProjectPublishError(f"Branch {branch} already exists")

        with tempfile.TemporaryDirectory(prefix="workforce-publish-") as temporary:
            os.chmod(temporary, 0o700)
            index_file = Path(temporary) / "index"
            self._run(["read-tree", expected_head], index_file=index_file)
            self._run(["apply", "--cached", "--whitespace=nowarn", "-"],
                      input_bytes=patch, index_file=index_file)
            staged_names = self._run(
                ["diff", "--cached", "--name-only", "-z", expected_head, "--"],
                index_file=index_file,
            )
            if not staged_names.endswith(b"\0"):
                raise ProjectPublishError("Staged patch path list is malformed")
            actual_paths = [value.decode("utf-8", "strict") for value in staged_names.split(b"\0") if value]
            if set(actual_paths) != set(changed_paths):
                raise ProjectPublishError("Patch paths do not match the reviewed sandbox path list")
            staged_entries = self._run(["ls-files", "--stage", "-z"], index_file=index_file)
            for entry in staged_entries.split(b"\0"):
                if not entry:
                    continue
                metadata, separator, path_bytes = entry.partition(b"\t")
                mode = metadata.split(b" ", 1)[0]
                path = path_bytes.decode("utf-8", "strict") if separator else ""
                if mode not in {b"100644", b"100755"}:
                    raise ProjectPublishError(f"Patch introduces unsupported file type at {path!r}")
            tree = self._run(["write-tree"], index_file=index_file).decode("ascii", "strict").strip()
            base_tree = self._run(["rev-parse", f"{expected_head}^{{tree}}"]
                                  ).decode("ascii", "strict").strip()
            if tree == base_tree:
                raise ProjectPublishError("Patch produced no source-tree changes")
            commit = self._run([
                "-c", "user.name=Workforce",
                "-c", "user.email=workforce@localhost",
                "commit-tree", tree, "-p", expected_head,
                "-m", f"Workforce: verified run {parsed_branch}",
            ]).decode("ascii", "strict").strip()

        # Revalidate immediately before updating the only source-repository ref.
        if self.capture_clean_head() != expected_head:
            raise ProjectPublishError("Source HEAD or tracked worktree changed during publication")
        zero_hash = "0" * len(expected_head)
        self._run(["update-ref", "--no-deref", "--create-reflog", ref, commit, zero_hash])
        return PublishedBranch(branch, commit)

    def _ref_exists(self, ref: str) -> bool:
        result = subprocess.run(
            [self.git, "-C", str(self.repository), "show-ref", "--verify", "--quiet", ref],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=self.timeout,
            check=False,
            shell=False,
            cwd=self.repository,
            env=self._environment(),
        )
        if result.returncode not in (0, 1):
            raise ProjectPublishError("Could not check whether the target branch already exists")
        return result.returncode == 0

    def _validate_changed_paths(self, paths: list[str]) -> None:
        if len(set(paths)) != len(paths):
            raise ProjectPublishError("Changed-path list contains duplicates")
        for raw_path in paths:
            if (not isinstance(raw_path, str) or not raw_path or len(raw_path) > 4096
                    or raw_path.startswith("/") or "\\" in raw_path
                    or any(ord(char) < 32 or ord(char) == 127 for char in raw_path)):
                raise ProjectPublishError("Patch contains an invalid project path")
            parts = raw_path.split("/")
            if any(part in {"", ".", ".."} for part in parts) or _protected(tuple(parts)):
                raise ProjectPublishError("Patch targets an unsafe or protected project path")

            candidate = self.repository
            tracked = self._run(["--literal-pathspecs", "ls-files", "--error-unmatch", "--", raw_path],
                                check=False)
            is_tracked = bool(tracked)
            for index, part in enumerate(parts):
                candidate = candidate / part
                try:
                    info = candidate.lstat()
                except FileNotFoundError:
                    break
                if stat.S_ISLNK(info.st_mode):
                    raise ProjectPublishError("Patch path crosses a symlink in the source repository")
                if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                    raise ProjectPublishError("Patch path conflicts with a non-directory source entry")
                if index == len(parts) - 1 and not is_tracked:
                    raise ProjectPublishError("Patch path collides with an untracked source file")
