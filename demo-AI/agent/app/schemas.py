"""Pydantic API schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from .models import ApprovalKind, JobStatus, TaskPhase, TaskStatus


class JobCreate(BaseModel):
    mission: str = "cloudops-platform"
    title: str
    description: str = ""
    priority: int = 100
    workspace: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    seed_tasks: bool = True


class TaskCreate(BaseModel):
    title: str
    prompt: str = ""
    phase: TaskPhase = TaskPhase.spec
    backlog_id: str | None = None
    requires_approval: bool = False
    max_attempts: int = 3


class JobOut(BaseModel):
    id: int
    mission: str
    title: str
    description: str
    status: JobStatus
    priority: int
    workspace: str
    meta: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class TaskOut(BaseModel):
    id: int
    job_id: int
    backlog_id: str | None
    title: str
    prompt: str
    phase: TaskPhase
    status: TaskStatus
    executor: str | None
    attempt: int
    max_attempts: int
    checkpoint: dict[str, Any]
    result: dict[str, Any]
    last_error: str | None
    requires_approval: bool
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    model_config = {"from_attributes": True}


class TaskEventOut(BaseModel):
    id: int
    task_id: int
    kind: str
    message: str
    payload: dict[str, Any]
    created_at: datetime

    model_config = {"from_attributes": True}


class ApprovalCreate(BaseModel):
    task_id: int | None = None
    kind: ApprovalKind = ApprovalKind.general
    title: str
    details: str = ""


class ApprovalDecision(BaseModel):
    approved: bool
    decided_by: str = "human"
    note: str = ""
    # When approving a secrets/IAM gate the human can supply the value the agent
    # asked for. It is stored out-of-band (services.secrets_store) and is NEVER
    # returned by the API or written to logs / approval details. repr=False keeps
    # the value out of any accidental model repr or traceback.
    secret_name: str | None = None
    secret_value: str | None = Field(default=None, repr=False)


class ApprovalOut(BaseModel):
    id: int
    task_id: int | None
    kind: ApprovalKind
    title: str
    details: str
    status: str
    decided_by: str | None
    decided_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class BridgeHeartbeat(BaseModel):
    client_id: str
    hostname: str = ""
    meta: dict[str, Any] = Field(default_factory=dict)


class BridgeWorkResult(BaseModel):
    packet_id: int
    success: bool
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    artifacts: dict[str, Any] = Field(default_factory=dict)


class HealthOut(BaseModel):
    status: str
    version: str
    bridge_online: bool
    executor_mode: str
    brain: str = "claude_code_local"
    anthropic_api_disabled: bool = True
    unattended_mode: bool = True
    auto_approve: bool = True
    living_system_enabled: bool = True
    git_branch: str = "autodev/cloudops"
    unfinished_tasks: int
    pending_approvals: int
    daily_spend_usd: float
    daily_spend_cap_usd: float


class StatusOut(BaseModel):
    health: HealthOut
    jobs: list[JobOut]
    active_tasks: list[TaskOut]
    bridge: dict[str, Any]
    recent_events: list[TaskEventOut]
