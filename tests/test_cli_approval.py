from typer.testing import CliRunner

from workforce import cli
from workforce.core.config import WorkforceConfig
from workforce.core.schemas import ApprovalRequest, Task, TaskStatus
from workforce.persistence.database import Database


def test_approval_does_not_claim_automated_qa_passed(tmp_path, monkeypatch):
    db = Database(tmp_path / "state.sqlite")
    task = Task(title="Example", description="Example", status=TaskStatus.APPROVAL)
    db.save_task(task)
    db.save_approval(ApprovalRequest(task_id=task.id, action="manual_qa_verification"))
    monkeypatch.setattr(cli, "services", lambda: (WorkforceConfig(), db, None))

    result = CliRunner().invoke(cli.app, ["approve", task.id])

    assert result.exit_code == 0
    assert db.get_task(task.id).status == "failed"
    assert not db.pending_approvals()
    assert "unverified" in result.output