"""Load mission packs and seed backlog tasks into the job queue."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Job, JobStatus, Task, TaskPhase, TaskStatus


def mission_root(mission: str | None = None) -> Path:
    settings = get_settings()
    name = mission or settings.mission_pack
    return Path(__file__).resolve().parents[2] / "missions" / name


def load_backlog(mission: str | None = None) -> dict[str, Any]:
    path = mission_root(mission) / "backlog.yaml"
    if not path.exists():
        return {"phases": [], "tasks": []}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_prd(mission: str | None = None) -> str:
    path = mission_root(mission) / "PRD.md"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def seed_mission_job(db: Session, *, mission: str | None = None, force: bool = False) -> Job | None:
    """Create the primary mission job + backlog tasks if not already present."""
    settings = get_settings()
    mission_name = mission or settings.mission_pack
    existing = (
        db.query(Job)
        .filter(Job.mission == mission_name, Job.status.notin_([JobStatus.cancelled, JobStatus.completed]))
        .first()
    )
    if existing and not force:
        return existing

    backlog = load_backlog(mission_name)
    job = Job(
        mission=mission_name,
        title=backlog.get("title", f"Mission: {mission_name}"),
        description=backlog.get("description", load_prd(mission_name)[:2000]),
        status=JobStatus.pending,
        priority=int(backlog.get("priority", 10)),
        workspace=str(settings.workspace),
        meta={"seeded": True, "version": backlog.get("version", 1)},
    )
    db.add(job)
    db.flush()

    phase_map = {p.name: p for p in TaskPhase}
    for item in backlog.get("tasks", []):
        phase_name = item.get("start_phase", "implement")
        phase = phase_map.get(phase_name, TaskPhase.implement)
        task = Task(
            job_id=job.id,
            backlog_id=str(item.get("id")),
            title=item["title"],
            prompt=_build_task_prompt(item, mission_name),
            phase=phase,
            status=TaskStatus.pending,
            requires_approval=bool(item.get("requires_approval", False)),
            max_attempts=int(item.get("max_attempts", 3)),
            checkpoint={"seeded": True, "acceptance": item.get("acceptance", [])},
        )
        db.add(task)

    job.status = JobStatus.running
    db.commit()
    db.refresh(job)
    return job


def _build_task_prompt(item: dict[str, Any], mission: str) -> str:
    prd_snip = load_prd(mission)[:1500]
    acceptance = item.get("acceptance") or []
    acc_lines = "\n".join(f"- {a}" for a in acceptance)
    return f"""Mission: {mission}
Backlog ID: {item.get('id')}
Title: {item['title']}

## Goal
{item.get('description', '')}

## Acceptance
{acc_lines or '- Meet description'}

## Constraints
- Work only under the product/ workspace unless noted
- Wrap Prowler / FinOps / K8s tools — do not rebuild scanners
- No force-push, no prod delete, no secrets/IAM without HUMAN_APPROVAL_REQUIRED
- Prefer small diffs; leave clear TODOs only where blocked on credentials

## PRD excerpt
{prd_snip}
"""
