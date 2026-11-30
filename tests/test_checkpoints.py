from __future__ import annotations

import stat
import subprocess
import uuid
from pathlib import Path

import pytest

from workforce.checkpoints import CheckpointError, RepositoryCheckpoints


def private_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Checkpoint Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "checkpoint@example.invalid"], check=True)
    (repo / "initial.txt").write_text("initial\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "initial.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "initial"], check=True)
    return repo


def test_repository_checkpoint_is_private_and_resumable(tmp_path):
    repository = private_repo(tmp_path)
    store = RepositoryCheckpoints(repository)
    checkpoint_id = store.create({
        "run_id": "run-1",
        "status": "completed",
        "branch": "main",
        "head": "a" * 40,
        "objective": "Continue model-promotion investigation",
        "continuation_context": "Reviewed fold evidence; verifier still missing.",
        "tasks": [{"title": "Inspect promotion", "status": "completed"}],
    })

    record = store.load(checkpoint_id)
    checkpoint_file = repository / ".git" / "workforce-checkpoints" / f"{checkpoint_id}.json"

    assert record["project_root"] == str(repository.resolve())
    assert record["continuation_context"] == "Reviewed fold evidence; verifier still missing."
    assert stat.S_IMODE((repository / ".git" / "workforce-checkpoints").stat().st_mode) == 0o700
    assert stat.S_IMODE(checkpoint_file.stat().st_mode) == 0o600
    assert store.list()[0]["checkpoint_id"] == checkpoint_id
    assert not (repository / ".workforce").exists()


def test_checkpoint_rejects_noncanonical_unknown_or_tampered_records(tmp_path):
    repository = private_repo(tmp_path)
    store = RepositoryCheckpoints(repository)
    with pytest.raises(CheckpointError, match="canonical UUID"):
        store.load("../../etc/passwd")
    with pytest.raises(CheckpointError, match="Cannot load"):
        store.load(str(uuid.uuid4()))

    checkpoint_id = store.create({"status": "completed", "branch": "main", "head": "b" * 40})
    checkpoint_file = repository / ".git" / "workforce-checkpoints" / f"{checkpoint_id}.json"
    checkpoint_file.write_text('{"schema_version":1,"checkpoint_id":"wrong"}', encoding="utf-8")
    with pytest.raises(CheckpointError, match="identity"):
        store.load(checkpoint_id)


def test_checkpoint_directory_refuses_symlink_or_shared_permissions(tmp_path):
    repository = private_repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    (repository / ".git" / "workforce-checkpoints").symlink_to(outside, target_is_directory=True)

    with pytest.raises(CheckpointError, match="mode 0700"):
        RepositoryCheckpoints(repository).create({"status": "completed"})


def test_checkpoint_list_is_bounded_and_only_returns_metadata(tmp_path):
    repository = private_repo(tmp_path)
    store = RepositoryCheckpoints(repository)
    first = store.create({"status": "completed", "branch": "main", "head": "c" * 40,
                          "objective": "one", "continuation_context": "do not surface in list"})
    store.create({"status": "completed", "branch": "main", "head": "d" * 40,
                  "objective": "two", "continuation_context": "do not surface in list"})

    entries = store.list(limit=1)

    assert len(entries) == 1
    assert entries[0]["checkpoint_id"] != first
    assert "continuation_context" not in entries[0]


def test_latest_returns_full_newest_checkpoint(tmp_path):
    repository = private_repo(tmp_path)
    store = RepositoryCheckpoints(repository)
    older = store.create({"status": "completed", "objective": "older",
                          "continuation_context": "old context"})
    newer = store.create({"status": "completed", "objective": "newer",
                          "continuation_context": "latest context"})

    latest = store.latest()

    assert latest is not None
    assert latest["checkpoint_id"] == newer
    assert latest["checkpoint_id"] != older
    assert latest["continuation_context"] == "latest context"
