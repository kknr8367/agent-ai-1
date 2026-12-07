"""Persist and restore task checkpoints for crash-safe resume."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Checkpoint, Task, TaskEvent, TaskPhase, TaskStatus, utcnow


def save_checkpoint(
    db: Session,
    task: Task,
    *,
    phase: TaskPhase | None = None,
    state: dict[str, Any] | None = None,
    message: str = "checkpoint saved",
) -> Checkpoint:
    phase = phase or task.phase
    state = state or {}
    merged = dict(task.checkpoint or {})
    merged.update(state)
    merged["phase"] = phase.value if isinstance(phase, TaskPhase) else str(phase)
    merged["saved_at"] = datetime.now(timezone.utc).isoformat()

    task.checkpoint = merged
    task.phase = phase if isinstance(phase, TaskPhase) else task.phase
    task.updated_at = utcnow()

    row = db.query(Checkpoint).filter(Checkpoint.task_id == task.id).one_or_none()
    if row is None:
        row = Checkpoint(task_id=task.id, phase=merged["phase"], state=merged)
        db.add(row)
    else:
        row.phase = merged["phase"]
        row.state = merged
        row.updated_at = utcnow()

    db.add(
        TaskEvent(
            task_id=task.id,
            kind="checkpoint",
            message=message,
            payload={"phase": merged["phase"], "keys": list(state.keys())},
        )
    )
    db.commit()
    db.refresh(row)

    # Also mirror to filesystem for easy inspection / disaster recovery
    settings = get_settings()
    ckpt_dir = settings.data_path / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    path = ckpt_dir / f"task-{task.id}.json"
    path.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return row


def load_checkpoint(db: Session, task_id: int) -> dict[str, Any]:
    row = db.query(Checkpoint).filter(Checkpoint.task_id == task_id).one_or_none()
    if row:
        return dict(row.state or {})
    settings = get_settings()
    path = settings.data_path / "checkpoints" / f"task-{task_id}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    task = db.get(Task, task_id)
    return dict(task.checkpoint or {}) if task else {}


def resume_unfinished(db: Session) -> list[Task]:
    """On startup: mark interrupted running tasks as resumable (paused→pending)."""
    interrupted = (
        db.query(Task)
        .filter(Task.status.in_([TaskStatus.running, TaskStatus.paused]))
        .all()
    )
    resumed: list[Task] = []
    for task in interrupted:
        ckpt = load_checkpoint(db, task.id)
        task.status = TaskStatus.pending
        task.last_error = None
        save_checkpoint(
            db,
            task,
            phase=task.phase,
            state={**ckpt, "resumed_from_interrupt": True},
            message="Resumed unfinished task after control-plane restart",
        )
        resumed.append(task)
    return resumed
