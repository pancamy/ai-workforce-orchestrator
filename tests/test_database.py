from pathlib import Path

import pytest

from workforce.core.schemas import Message, Task
from workforce.persistence.database import Database


def test_tasks_and_messages_survive_reopen(tmp_path: Path):
    path = tmp_path / "state.sqlite"
    task = Task(title="Add validation", description="Validate input", role="python_developer")
    db = Database(path)
    db.save_task(task)
    db.add_message(Message(task_id=task.id, sender="python_developer", recipient="qa_engineer",
                          kind="review_request", content="Please verify test evidence"))
    reopened = Database(path)
    assert reopened.get_task(task.id).title == "Add validation"
    assert reopened.messages(task.id)[0].recipient == "qa_engineer"


def test_database_permissions_are_private(tmp_path: Path):
    path = tmp_path / "state.sqlite"
    Database(path)
    assert path.stat().st_mode & 0o777 == 0o600


def test_repository_checkpoints_are_persisted_and_isolated_in_database(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    first = {
        "checkpoint_id": "checkpoint-one", "project_root": "/repo/one", "run_id": "run-1",
        "status": "completed", "created_at": "2026-01-01T00:00:00+00:00",
        "objective": "first", "workflow_output": {"report": "complete"},
    }
    second = {**first, "checkpoint_id": "checkpoint-two", "objective": "second"}
    other_project = {**first, "checkpoint_id": "checkpoint-other", "project_root": "/repo/two"}

    db.save_repository_checkpoint(first)
    db.save_repository_checkpoint(second)
    db.save_repository_checkpoint(other_project)

    assert db.repository_checkpoint("/repo/one", "checkpoint-one")["workflow_output"] == {"report": "complete"}
    assert db.latest_repository_checkpoint("/repo/one")["checkpoint_id"] == "checkpoint-two"
    assert len(db.list_repository_checkpoints("/repo/one")) == 2
    assert db.repository_checkpoint("/repo/one", "checkpoint-other") is None
    assert db.clear_repository_checkpoints("/repo/one") == 2
    assert db.repository_checkpoint("/repo/two", "checkpoint-other") is not None


def test_only_reviewed_and_qa_passing_examples_enter_manual_training_corpus(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    with pytest.raises(ValueError, match="Only review-approved"):
        db.save_model_training_example(
            project_root="/repo", task_id="failed", run_id=None, prompt="Fix issue",
            completion="diff --git a/a b/a", review_approved=False, qa_passed=True,
        )

    db.save_model_training_example(
        project_root="/repo", task_id="verified", run_id="run-1", prompt="Fix issue",
        completion="diff --git a/a b/a", review_approved=True, qa_passed=True,
    )

    examples = db.model_training_examples("/repo")
    assert len(examples) == 1
    assert examples[0]["completion"] == "diff --git a/a b/a"
    assert examples[0]["review_approved"] == 1 and examples[0]["qa_passed"] == 1
    assert db.model_training_example_count("/repo") == 1
    assert db.model_training_example_count("/other") == 0
