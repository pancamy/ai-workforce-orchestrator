from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> datetime:
    return datetime.now(UTC)


class TaskStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    RUNNING = "running"
    REVIEW = "review"
    APPROVAL = "approval"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


class WorkflowStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"


class WorkflowRun(BaseModel):
    id: str
    objective: str
    status: WorkflowStatus
    owner_pid: int
    owner_host: str
    cancellation_requested: bool = False
    started_at: datetime
    finished_at: datetime | None = None
    report: str | None = None
    error: str | None = None


class Task(BaseModel):
    model_config = ConfigDict(use_enum_values=True)
    id: str = Field(default_factory=lambda: str(uuid4()))
    title: str
    description: str
    role: str = "python_developer"
    status: TaskStatus = TaskStatus.PENDING
    dependencies: list[str] = Field(default_factory=list)
    branch: str | None = None
    result: str | None = None
    error: str | None = None
    revision_count: int = 0
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class Message(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    task_id: str
    sender: str
    recipient: str
    kind: str = "update"
    content: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class ApprovalRequest(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    task_id: str
    action: str
    details: dict[str, Any] = Field(default_factory=dict)
    decision: str = "pending"
    created_at: datetime = Field(default_factory=utc_now)


class ToolAction(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    ok: bool
    output: str
    requires_approval: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentResult(BaseModel):
    task_id: str
    employee: str
    summary: str
    actions: list[dict[str, Any]] = Field(default_factory=list)
    files_changed: list[str] = Field(default_factory=list)
    tests: list[str] = Field(default_factory=list)
    status: str
    consultation: dict[str, str] | None = None
