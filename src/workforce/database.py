from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from workforce.schemas import ApprovalRequest, Message, Task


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
            """)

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
