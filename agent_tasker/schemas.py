"""Strict Pydantic communication contracts matching AGENTS.md."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ActionCategory(str, Enum):
    READ_ONLY = "READ_ONLY"
    SYSTEM_MUTATION = "SYSTEM_MUTATION"


class TaskStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"


class SubtaskStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class HITLStatus(str, Enum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class SubtaskSpecSchema(BaseModel):
    subtask_id: str = Field(default_factory=lambda: str(uuid4()))
    task_id: str
    worker_type: Literal["web_researcher", "link_mapper", "system_inspector"]
    title: str
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    fallback_targets: list[str] = Field(default_factory=list)


class TaskAssignmentSchema(BaseModel):
    task_id: str = Field(default_factory=lambda: str(uuid4()))
    goal: str
    status: TaskStatus = TaskStatus.PENDING
    max_concurrency: int = 4
    subtasks: list[SubtaskSpecSchema] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)


class AdaptiveFallbackEventSchema(BaseModel):
    timestamp: str = Field(default_factory=utc_now_iso)
    worker_id: str
    primary_target: str
    obstacle: str
    alternative_target: str
    outcome: Literal["RECOVERED", "EXHAUSTED"]


class WorkerResultSchema(BaseModel):
    subtask_id: str
    worker_id: str
    worker_type: str
    title: str
    status: SubtaskStatus
    output: dict[str, Any] = Field(default_factory=dict)
    fallback_used: bool = False
    fallback_history: list[AdaptiveFallbackEventSchema] = Field(default_factory=list)
    hitl_request_ids: list[str] = Field(default_factory=list)


class HITLApprovalRequestSchema(BaseModel):
    approval_id: str = Field(default_factory=lambda: str(uuid4()))
    task_id: str
    subtask_id: str | None = None
    worker_id: str
    tool_name: str
    action_category: ActionCategory = ActionCategory.SYSTEM_MUTATION
    exact_command: str
    risk_level: RiskLevel = RiskLevel.MEDIUM
    risk_summary: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: HITLStatus = HITLStatus.PENDING_APPROVAL
    created_at: str = Field(default_factory=utc_now_iso)
    resolved_at: str | None = None
    execution_output: str | None = None
