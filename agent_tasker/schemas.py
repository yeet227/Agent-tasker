"""Strict Pydantic communication contracts matching AGENTS.md (Pass 2)."""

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
    FAILED = "FAILED"


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class SubtaskSpecSchema(BaseModel):
    subtask_id: str = Field(default_factory=lambda: str(uuid4()))
    task_id: str
    worker_type: Literal[
        "web_researcher",
        "playwright_browser",
        "link_mapper",
        "system_inspector",
        "verifier_agent",
    ]
    title: str
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    fallback_targets: list[str] = Field(default_factory=list)
    strategy: str | None = None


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
    strategy: str | None = None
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
    sha256_checksum: str | None = None
    publisher_signature: str | None = None
    signature_verified: bool = False
    restore_point_id: str | None = None
    rollback_command: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    resolved_at: str | None = None
    execution_output: str | None = None


class VerificationReportSchema(BaseModel):
    target_id: str
    verification_type: Literal["RESEARCH_CLAIMS", "UPDATE_INTEGRITY"]
    status: Literal[
        "VERIFIED",
        "PARTIAL",
        "FLAGGED",
        "CHECKSUM_MISMATCH",
        "SIGNATURE_INVALID",
    ]
    confidence: float = 1.0
    sha256_actual: str | None = None
    sha256_expected: str | None = None
    publisher_signature: str | None = None
    signature_verified: bool = False
    verified_claims: list[str] = Field(default_factory=list)
    unverified_claims: list[str] = Field(default_factory=list)
    summary: str = ""


class EpisodicPlaybookSchema(BaseModel):
    playbook_id: str = Field(default_factory=lambda: str(uuid4()))
    slug: str
    title: str
    trigger_pattern: str
    obstacle_type: str
    workaround_steps: list[str] = Field(default_factory=list)
    success_count: int = 1
    markdown_path: str
    json_path: str


class RestorePointSchema(BaseModel):
    restore_point_id: str = Field(default_factory=lambda: str(uuid4()))
    approval_id: str
    task_id: str
    description: str
    os_profile: str = "windows"
    snapshot_command: str
    rollback_command: str
    status: Literal["CREATED", "ROLLED_BACK", "FAILED"] = "CREATED"
    created_at: str = Field(default_factory=utc_now_iso)
    rolled_back_at: str | None = None
    rollback_output: str | None = None


class WindowsOSInfoSchema(BaseModel):
    host_os: str
    os_family: str
    os_edition: str
    os_build: int | None = None
    display_os: str
    is_windows10: bool = False
    is_windows11: bool = False
    winget_available: bool = False
    choco_available: bool = False
    pnputil_modern_flags: bool = True
    recommended_package_manager: str = "winget"


class HardwareProfileSchema(BaseModel):
    cpu_cores_logical: int
    ram_total_gb: float
    vram_total_gb: float
    gpu_name: str
    disk_free_gb: float
    form_factor: Literal["laptop", "desktop"]
    is_laptop: bool
    os_info: WindowsOSInfoSchema
    recommended_tier: str


class ModelCatalogEntrySchema(BaseModel):
    name: str
    size_class: Literal["small", "medium", "large", "xl"]
    parameters: str
    size_gb: float
    min_ram_gb: float
    min_vram_gb: float
    role: Literal["fast_worker", "general_supervisor", "coding_specialist", "heavy_reasoning"]
    description: str
    installed: bool = False
    fits_hardware: bool = True


class ModelInstallPlanSchema(BaseModel):
    requested_tier: str
    resolved_tier: str
    mode: Literal["pack", "primary_only"] = "pack"
    primary_model: str
    fast_model: str
    recommended_workers: int
    models_to_install: list[str] = Field(default_factory=list)
    skipped_models: list[dict[str, str]] = Field(default_factory=list)
    total_download_gb: float = 0.0
    disk_constrained: bool = False
    notes: list[str] = Field(default_factory=list)


class ModelInstallResultSchema(BaseModel):
    plan: ModelInstallPlanSchema
    ollama_running: bool
    results: list[dict[str, Any]] = Field(default_factory=list)
    active_primary_model: str
    active_fast_model: str
    env_updated: bool = False
