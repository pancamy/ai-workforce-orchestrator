"""Private repository-local checkpoints for continuing Workforce conversations.

Checkpoint files contain bounded task summaries and selected workflow messages, not
artifacts or market data. They are local, mode 0600, and excluded from Workforce Git
staging by the direct executor.
"""

from __future__ import annotations

import json
import os
import stat
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_MAX_CHECKPOINT_BYTES = 256 * 1024


class CheckpointError(RuntimeError):
    """A repository checkpoint failed validation or could not be safely stored."""


class RepositoryCheckpoints:
    def __init__(self, repository: Path):
        self.repository = repository.expanduser().resolve(strict=True)
        git_entry = self.repository / ".git"
        if git_entry.is_dir():
            git_dir = git_entry.resolve(strict=True)
        elif git_entry.is_file():
            marker = git_entry.read_text(encoding="utf-8").strip()
            prefix = "gitdir: "
            if not marker.startswith(prefix):
                raise CheckpointError("Repository .git pointer is malformed")
            git_dir = (self.repository / marker[len(prefix):]).resolve(strict=True)
        else:
            raise CheckpointError("Repository has no usable .git directory")
        if not git_dir.is_dir():
            raise CheckpointError("Repository Git metadata directory is unavailable")
        self.root = git_dir / "workforce-checkpoints"

    @staticmethod
    def _ensure_private_directory(path: Path) -> None:
        if path.exists() or path.is_symlink():
            info = path.lstat()
            if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
                raise CheckpointError(f"Checkpoint directory must be user-owned and mode 0700: {path.name}")
        else:
            path.mkdir(mode=0o700)

    def _prepare(self) -> None:
        self._ensure_private_directory(self.root)

    def create(self, payload: dict[str, Any]) -> str:
        self._prepare()
        checkpoint_id = str(uuid.uuid4())
        record = {
            "schema_version": 1,
            "checkpoint_id": checkpoint_id,
            "created_at": datetime.now(UTC).isoformat(),
            "project_root": str(self.repository),
            **payload,
        }
        encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        if len(encoded) > _MAX_CHECKPOINT_BYTES:
            raise CheckpointError("Checkpoint exceeds the 256 KiB safety limit")
        destination = self.root / f"{checkpoint_id}.json"
        temporary = self.root / f".{checkpoint_id}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        try:
            os.replace(temporary, destination)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return checkpoint_id

    def load(self, checkpoint_id: str) -> dict[str, Any]:
        try:
            normalized = str(uuid.UUID(checkpoint_id))
        except (ValueError, AttributeError) as exc:
            raise CheckpointError("Checkpoint ID must be a canonical UUID") from exc
        if normalized != checkpoint_id:
            raise CheckpointError("Checkpoint ID must be a canonical UUID")
        self._prepare()
        path = self.root / f"{normalized}.json"
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_size > _MAX_CHECKPOINT_BYTES):
                raise CheckpointError("Checkpoint file has unsafe type, owner, mode, or size")
            raw = path.read_bytes()
            record = json.loads(raw.decode("utf-8", "strict"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CheckpointError(f"Cannot load checkpoint: {type(exc).__name__}") from exc
        if (not isinstance(record, dict) or record.get("schema_version") != 1
                or record.get("checkpoint_id") != normalized
                or record.get("project_root") != str(self.repository)):
            raise CheckpointError("Checkpoint identity or repository does not match")
        return record

    def list(self, limit: int = 20) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("checkpoint list limit must be between 1 and 100")
        self._prepare()
        records = []
        for path in sorted(self.root.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            try:
                record = self.load(path.stem)
            except CheckpointError:
                continue
            records.append({key: record.get(key) for key in (
                "checkpoint_id", "created_at", "run_id", "status", "branch", "head", "objective",
            )})
            if len(records) >= limit:
                break
        return records

    def latest(self) -> dict[str, Any] | None:
        """Load the newest valid checkpoint for this repository, if one exists."""
        self._prepare()
        for path in sorted(self.root.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            try:
                return self.load(path.stem)
            except CheckpointError:
                continue
        return None
