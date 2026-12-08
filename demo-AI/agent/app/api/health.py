"""Health and status endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .. import __version__
from ..config import get_settings
from ..db import get_db
from ..models import Approval, CompanyGoal, Task, TaskStatus
from ..schemas import HealthOut
from ..services.orchestrator import Orchestrator
from ..services.diagnostics import scheduler_health

router = APIRouter(tags=["health"])


@router.get("/ready")
def ready(db: Session = Depends(get_db)):
    try:
        db.execute(select(CompanyGoal.id).limit(1))
    except SQLAlchemyError:
        return JSONResponse({"ready": False, "reason": "database"}, status_code=503)
    if not all(job["healthy"] for job in scheduler_health(get_settings()).values()):
        return JSONResponse({"ready": False, "reason": "scheduler"}, status_code=503)
    return {"ready": True}


@router.get("/health", response_model=HealthOut)
def health(db: Session = Depends(get_db)) -> HealthOut:
    settings = get_settings()
    orch = Orchestrator(db)
    unfinished = (
        db.query(Task)
        .filter(
            Task.status.in_(
                [TaskStatus.pending, TaskStatus.running, TaskStatus.paused, TaskStatus.waiting_approval]
            )
        )
        .count()
    )
    pending_approvals = db.query(Approval).filter(Approval.status == "pending").count()
    return HealthOut(
        status="ok",
        version=__version__,
        bridge_online=orch.bridge_online(),
        executor_mode=settings.executor_mode,
        brain="openrouter_hybrid" if settings.openrouter_enabled else "claude_code_local",
        anthropic_api_disabled=settings.disable_anthropic_api,
        unattended_mode=settings.unattended_mode,
        auto_approve=settings.auto_approve,
        living_system_enabled=settings.living_system_enabled,
        git_branch=settings.git_branch,
        unfinished_tasks=unfinished,
        pending_approvals=pending_approvals,
        daily_spend_usd=orch.daily_spend(),
        daily_spend_cap_usd=settings.daily_spend_cap_usd,
    )
