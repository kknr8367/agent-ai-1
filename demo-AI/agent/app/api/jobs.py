"""Job and task management APIs."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import require_api_token
from ..config import get_settings
from ..db import get_db
from ..models import Job, JobStatus, Task, TaskEvent, TaskStatus
from ..schemas import JobCreate, JobOut, TaskCreate, TaskEventOut, TaskOut
from ..services.mission_loader import seed_mission_job
from ..services.orchestrator import Orchestrator

router = APIRouter(prefix="/api", tags=["jobs"], dependencies=[Depends(require_api_token)])


@router.post("/jobs", response_model=JobOut)
def create_job(body: JobCreate, db: Session = Depends(get_db)) -> Job:
    settings = get_settings()
    job = Job(
        mission=body.mission,
        title=body.title,
        description=body.description,
        priority=body.priority,
        workspace=body.workspace or str(settings.workspace),
        meta=body.meta,
        status=JobStatus.pending,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    if body.seed_tasks:
        # Optional: attach a single implement task from description
        db.add(
            Task(
                job_id=job.id,
                title=body.title,
                prompt=body.description or body.title,
                status=TaskStatus.pending,
            )
        )
        job.status = JobStatus.running
        db.commit()
        db.refresh(job)
    return job


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(db: Session = Depends(get_db)) -> list[Job]:
    return db.query(Job).order_by(Job.id.desc()).limit(100).all()


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: int, db: Session = Depends(get_db)) -> Job:
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return job


@router.post("/jobs/{job_id}/tasks", response_model=TaskOut)
def add_task(job_id: int, body: TaskCreate, db: Session = Depends(get_db)) -> Task:
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    task = Task(
        job_id=job_id,
        title=body.title,
        prompt=body.prompt,
        phase=body.phase,
        backlog_id=body.backlog_id,
        requires_approval=body.requires_approval,
        max_attempts=body.max_attempts,
        status=TaskStatus.pending,
    )
    db.add(task)
    if job.status == JobStatus.pending:
        job.status = JobStatus.running
    db.commit()
    db.refresh(task)
    return task


@router.get("/tasks", response_model=list[TaskOut])
def list_tasks(status: str | None = None, db: Session = Depends(get_db)) -> list[Task]:
    q = db.query(Task).order_by(Task.id.asc())
    if status:
        q = q.filter(Task.status == status)
    return q.limit(200).all()


@router.get("/tasks/{task_id}", response_model=TaskOut)
def get_task(task_id: int, db: Session = Depends(get_db)) -> Task:
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    return task


@router.get("/tasks/{task_id}/events", response_model=list[TaskEventOut])
def task_events(task_id: int, db: Session = Depends(get_db)) -> list[TaskEvent]:
    return (
        db.query(TaskEvent)
        .filter(TaskEvent.task_id == task_id)
        .order_by(TaskEvent.id.desc())
        .limit(100)
        .all()
    )


@router.post("/mission/seed", response_model=JobOut)
def seed_mission(db: Session = Depends(get_db)) -> Job:
    job = seed_mission_job(db)
    if not job:
        raise HTTPException(500, "Failed to seed mission")
    return job


@router.post("/mission/tick")
def mission_tick(db: Session = Depends(get_db)) -> dict:
    return Orchestrator(db).tick()
