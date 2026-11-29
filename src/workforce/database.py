from __future__ import annotations

import json
import os
import secrets
import socket
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from workforce.schemas import ApprovalRequest, Message, Task, WorkflowRun, WorkflowStatus, utc_now


class RunAlreadyActive(RuntimeError):
    """Another invocation owns the persistent workflow lock."""


class RunNotActive(RuntimeError):
    """A run no longer owns the persistent workflow lock."""


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        self._initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _initialize(self) -> None:
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
                    role TEXT NOT NULL, status TEXT NOT NULL, dependencies TEXT NOT NULL,
                    branch TEXT, result TEXT, error TEXT, revision_count INTEGER NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
                    sender TEXT NOT NULL, recipient TEXT NOT NULL, kind TEXT NOT NULL,
                    content TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS messages_task_idx ON messages(task_id, created_at);
                CREATE INDEX IF NOT EXISTS messages_recipient_idx ON messages(task_id, recipient, created_at);
                CREATE TABLE IF NOT EXISTS knowledge (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    employee TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope IN ('individual', 'shared')),
                    content TEXT NOT NULL, task_id TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS knowledge_scope_employee_idx ON knowledge(scope, employee, id);
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
                    action TEXT NOT NULL, details TEXT NOT NULL, decision TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT NOT NULL,
                    details TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    id TEXT PRIMARY KEY, objective TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('running', 'completed', 'failed', 'cancelled', 'abandoned')),
                    owner_token TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_host TEXT NOT NULL,
                    cancellation_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancellation_requested IN (0, 1)),
                    started_at TEXT NOT NULL, finished_at TEXT, report TEXT, error TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS workflow_single_active_idx
                    ON workflow_runs((1)) WHERE status = 'running';
            """)

    @staticmethod
    def _workflow_run(row: sqlite3.Row) -> WorkflowRun:
        # The ownership capability is deliberately not exposed with run state.
        data = dict(row)
        del data["owner_token"]
        return WorkflowRun.model_validate(data)

    def acquire_run(self, objective: str) -> tuple[WorkflowRun, str]:
        """Atomically create the sole active run and return its private owner token."""
        run_id, token = str(uuid4()), secrets.token_urlsafe(32)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("SELECT id FROM workflow_runs WHERE status='running'").fetchone()
            if active:
                raise RunAlreadyActive(f"Workflow {active['id']} is already active")
            db.execute("""INSERT INTO workflow_runs
                (id, objective, status, owner_token, owner_pid, owner_host, started_at)
                VALUES (?, ?, 'running', ?, ?, ?, ?)""",
                (run_id, objective, token, os.getpid(), socket.gethostname(), utc_now().isoformat()))
            row = db.execute("SELECT * FROM workflow_runs WHERE id=?", (run_id,)).fetchone()
            return self._workflow_run(row), token

    def get_run(self, run_id: str) -> WorkflowRun | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM workflow_runs WHERE id=?", (run_id,)).fetchone()
        return self._workflow_run(row) if row else None

    def active_run(self) -> WorkflowRun | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM workflow_runs WHERE status='running'").fetchone()
        return self._workflow_run(row) if row else None

    def latest_run(self) -> WorkflowRun | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM workflow_runs ORDER BY rowid DESC LIMIT 1").fetchone()
        return self._workflow_run(row) if row else None

    def request_cancellation(self) -> WorkflowRun | None:
        """Request cancellation of the run active at the transaction's linearization point."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM workflow_runs WHERE status='running'").fetchone()
            if row is None:
                return None
            db.execute("UPDATE workflow_runs SET cancellation_requested=1 WHERE id=?", (row["id"],))
            return self._workflow_run(db.execute("SELECT * FROM workflow_runs WHERE id=?", (row["id"],)).fetchone())

    def cancellation_requested(self, run_id: str) -> bool:
        """Fail closed if a run was finalized or manually recovered."""
        run = self.get_run(run_id)
        if run is None or run.status != WorkflowStatus.RUNNING:
            raise RunNotActive(f"Workflow {run_id} is not active")
        return run.cancellation_requested

    def finalize_run(self, run_id: str, owner_token: str, status: WorkflowStatus,
                     *, report: str | None = None, error: str | None = None) -> None:
        """Finalize only the matching active owner; a stop request alone is not acknowledgement."""
        if status not in (WorkflowStatus.COMPLETED, WorkflowStatus.FAILED, WorkflowStatus.CANCELLED):
            raise ValueError("Invalid terminal workflow status")
        with closing(self.connect()) as db, db:
            cursor = db.execute("""UPDATE workflow_runs SET status=?, finished_at=?, report=?, error=?
                WHERE id=? AND owner_token=? AND status='running'""",
                (status, utc_now().isoformat(), report, error, run_id, owner_token))
            if cursor.rowcount != 1:
                raise RunNotActive(f"Workflow {run_id} is not active or is not owned by this caller")

    def abandon_run(self, run_id: str) -> bool:
        """Manual recovery only: caller must verify the owner and its work have stopped.

        PID and host are informational, not reliable process-identity proof. Never call
        this automatically based on a timeout or PID check.
        """
        with closing(self.connect()) as db, db:
            cursor = db.execute("""UPDATE workflow_runs SET status='abandoned', finished_at=?,
                error='Manually abandoned after operator verification'
                WHERE id=? AND status='running'""", (utc_now().isoformat(), run_id))
            return cursor.rowcount == 1

    def save_task(self, task: Task) -> None:
        data = task.model_dump(mode="json")
        with self.connect() as db:
            db.execute("""INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET title=excluded.title, description=excluded.description,
                role=excluded.role, status=excluded.status, dependencies=excluded.dependencies,
                branch=excluded.branch, result=excluded.result, error=excluded.error,
                revision_count=excluded.revision_count, updated_at=excluded.updated_at""",
                (data["id"], data["title"], data["description"], data["role"], data["status"],
                 json.dumps(data["dependencies"]), data["branch"], data["result"], data["error"],
                 data["revision_count"], data["created_at"], data["updated_at"]))

    def get_task(self, task_id: str) -> Task | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return self._task(row) if row else None

    def list_tasks(self) -> list[Task]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM tasks ORDER BY created_at DESC").fetchall()
        return [self._task(row) for row in rows]

    @staticmethod
    def _task(row: sqlite3.Row) -> Task:
        return Task(id=row["id"], title=row["title"], description=row["description"],
                    role=row["role"], status=row["status"], dependencies=json.loads(row["dependencies"]),
                    branch=row["branch"], result=row["result"], error=row["error"],
                    revision_count=row["revision_count"], created_at=row["created_at"],
                    updated_at=row["updated_at"])

    def add_message(self, message: Message) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)",
                (message.id, message.task_id, message.sender, message.recipient, message.kind,
                 message.content, json.dumps(message.payload), message.created_at.isoformat()))

    def messages(self, task_id: str) -> list[Message]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM messages WHERE task_id=? ORDER BY created_at", (task_id,)).fetchall()
        return [Message(id=r["id"], task_id=r["task_id"], sender=r["sender"], recipient=r["recipient"],
                        kind=r["kind"], content=r["content"], payload=json.loads(r["payload"]), created_at=r["created_at"]) for r in rows]

    @staticmethod
    def _bounded_limit(limit: int) -> int:
        return max(0, min(int(limit), 20))

    def messages_for_recipient(self, task_id: str, recipient: str, limit: int = 10) -> list[Message]:
        """Return recent task messages addressed to this recipient, oldest first.

        Payloads are intentionally omitted from agent context; message bodies are bounded.
        """
        with self.connect() as db:
            rows = db.execute("""SELECT id, task_id, sender, recipient, kind,
                                      substr(content, 1, 2000) AS content, created_at
                               FROM messages WHERE task_id=? AND recipient=?
                               ORDER BY created_at DESC, rowid DESC LIMIT ?""",
                              (task_id, recipient, self._bounded_limit(limit))).fetchall()
        return [Message(**dict(row)) for row in reversed(rows)]

    def add_memory(self, employee: str, content: str, *, shared: bool = False,
                   task_id: str | None = None) -> None:
        """Persist a bounded individual or explicitly shared knowledge entry."""
        if not employee or not content.strip():
            raise ValueError("An employee and non-empty memory content are required")
        with self.connect() as db:
            db.execute("INSERT INTO knowledge(employee, scope, content, task_id) VALUES(?,?,?,?)",
                       (employee, "shared" if shared else "individual", content[:2000], task_id))

    def memories(self, employee: str, limit: int = 10, *, scope: str | None = None) -> list[dict]:
        """Retrieve only this employee's individual entries and shared entries."""
        if scope not in (None, "individual", "shared"):
            raise ValueError("Invalid memory scope")
        with self.connect() as db:
            rows = db.execute("""SELECT id, employee, scope, substr(content, 1, 2000) AS content,
                                      task_id, created_at FROM knowledge
                               WHERE ((scope=? AND employee=?) OR scope=?)
                                 AND (? IS NULL OR scope=?)
                               ORDER BY id DESC LIMIT ?""",
                              ("individual", employee, "shared", scope, scope,
                               self._bounded_limit(limit))).fetchall()
        return [dict(row) for row in reversed(rows)]

    def save_approval(self, approval: ApprovalRequest) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?)",
                       (approval.id, approval.task_id, approval.action, json.dumps(approval.details),
                        approval.decision, approval.created_at.isoformat()))

    def approvals_for_task(self, task_id: str) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM approvals WHERE task_id=? ORDER BY created_at", (task_id,)).fetchall()
        return [dict(row) for row in rows]

    def decide_approval(self, approval_id: str, decision: str) -> bool:
        with self.connect() as db:
            cursor = db.execute("UPDATE approvals SET decision=? WHERE id=? AND decision='pending'", (decision, approval_id))
            return cursor.rowcount == 1

    def pending_approvals(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM approvals WHERE decision='pending'").fetchall()
        return [dict(row) for row in rows]

    def event(self, kind: str, details: dict, task_id: str | None = None) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO events(task_id,kind,details) VALUES(?,?,?)", (task_id, kind, json.dumps(details)))

    def recent_events(self, limit: int = 50) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
