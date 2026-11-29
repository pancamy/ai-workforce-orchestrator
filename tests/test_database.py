from pathlib import Path

from workforce.database import Database
from workforce.schemas import Message, Task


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
