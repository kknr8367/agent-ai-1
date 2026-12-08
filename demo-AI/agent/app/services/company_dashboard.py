"""Operator dashboard derived from persisted company work and live health."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import Settings
from ..models import BridgeSession, CompanyGoal, CompanyWorkItem, Product, Task, WorkPacket, utcnow
from .diagnostics import snapshot as diagnostics
from .worker_status import as_utc, worker_state

WRITING_ROLES = ("senior_dev", "continuous_dev", "defensive_fix", "test_author")


def _next_step(reason: str, result: dict, role: str) -> tuple[str, str, str]:
    artifacts = result.get("artifacts") or {}
    if artifacts.get("recovery_exhausted"):
        return "Worker interrupted", "Check the worker connection and recovery history before retrying.", "/autopilot"
    if artifacts.get("dry_run") or artifacts.get("claude_missing"):
        return "Claude Code unavailable", "Start the Windows worker signed in to Claude Code with dry run off.", "/access"
    if "workspace" in reason.lower() or "product path" in reason.lower():
        return "Workspace needs attention", "Check the registered product path and its matching Windows checkout.", "/products"
    if role in WRITING_ROLES and ("published" in reason.lower() or "git revision" in reason.lower()):
        return "Candidate not published", "Check Git access and the configured delivery branch on the Windows worker.", "/access"
    if role in {"qa_automation", "qa", "qc"}:
        return "Verification blocked", "Inspect the exact revision and failed check. Fix the issue or restore the QA worker before retrying.", "/operations"
    return "Workflow blocked", "Review the last failed role report and resolve the reported issue before retrying.", ""


def dashboard(db: Session, settings: Settings, *, blocker_offset: int = 0, now: datetime | None = None) -> dict:
    now = now or utcnow()
    start = now.date() - timedelta(days=29)
    midnight = datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc)
    # Task finish times are set when a company role result is applied, not when it starts.
    finished = func.timezone("UTC", Task.finished_at) if db.get_bind().dialect.name == "postgresql" else Task.finished_at
    day = func.date(finished)
    series = {
        (start + timedelta(days=index)).isoformat(): {"completed": 0, "failed": 0}
        for index in range(30)
    }
    for on, state, total in db.query(day, Task.status, func.count()).filter(
        Task.checkpoint["company"].as_boolean().is_(True),
        Task.finished_at >= midnight, Task.finished_at <= now,
        Task.status.in_(["completed", "failed"]),
    ).group_by(day, Task.status):
        if str(on) in series:
            series[str(on)][state.value] = total

    goal_counts = dict(db.query(CompanyGoal.status, func.count()).group_by(CompanyGoal.status))
    queue = dict(db.query(WorkPacket.status, func.count()).join(Task).filter(
        Task.checkpoint["company"].as_boolean().is_(True), WorkPacket.status.in_(["queued", "claimed"]),
    ).group_by(WorkPacket.status))
    blocked = db.query(CompanyGoal, Product.name).join(Product).filter(
        CompanyGoal.status == "blocked",
    ).order_by(CompanyGoal.priority, CompanyGoal.updated_at.desc(), CompanyGoal.id.desc()).offset(blocker_offset).limit(10).all()
    blocker_ids = [goal.id for goal, _ in blocked]
    latest = select(func.max(CompanyWorkItem.id)).where(
        CompanyWorkItem.goal_id.in_(blocker_ids), CompanyWorkItem.status == "failed",
    ).group_by(CompanyWorkItem.goal_id)
    failed = {item.goal_id: item for item in db.query(CompanyWorkItem).filter(CompanyWorkItem.id.in_(latest))} if blocked else {}
    blockers = []
    for goal, product in blocked:
        item = failed.get(goal.id)
        result = item.result if item and item.result else {}
        reason = (goal.meta or {}).get("blocker") or result.get("error") or "No blocker reason was recorded."
        role = item.role if item else goal.current_role
        title, action, link = _next_step(reason, result, role)
        blockers.append({
            "id": goal.id, "title": goal.title, "product": product, "role": role, "priority": goal.priority,
            "reason": reason, "kind": title, "next_step": action, "help_url": link,
            "updated_at": as_utc(goal.updated_at).isoformat(),
        })

    recent = db.query(CompanyWorkItem, CompanyGoal.title).join(CompanyGoal).filter(
        CompanyWorkItem.status.in_(["done", "failed"]),
        CompanyWorkItem.task_id.is_not(None),
    ).order_by(CompanyWorkItem.updated_at.desc(), CompanyWorkItem.id.desc()).limit(8).all()
    candidates = db.query(CompanyWorkItem, CompanyGoal.title).join(CompanyGoal).filter(
        CompanyWorkItem.role.in_(WRITING_ROLES), CompanyWorkItem.status.in_(["done", "failed"]),
    ).order_by(CompanyWorkItem.updated_at.desc(), CompanyWorkItem.id.desc()).limit(8).all()
    in_flight = db.query(CompanyWorkItem, CompanyGoal.title, WorkPacket).join(CompanyGoal).outerjoin(
        WorkPacket, WorkPacket.task_id == CompanyWorkItem.task_id,
    ).filter(
        CompanyGoal.status == "active", CompanyWorkItem.status.in_(["pending", "queued", "running"]),
    ).order_by(CompanyGoal.priority, CompanyWorkItem.id).limit(10).all()
    lease_cutoff = now - timedelta(minutes=settings.bridge_packet_lease_minutes)

    def evidence(item: CompanyWorkItem, title: str) -> dict:
        facts = item.result or {}
        artifacts = facts.get("artifacts") or {}
        publish = artifacts.get("git_publish") or {}
        return {
            "id": item.id, "goal_id": item.goal_id, "title": title, "role": item.role, "status": item.status,
            "revision": artifacts.get("revision") if item.status == "done" else None,
            "publication": "published" if publish.get("published") and item.status == "done" else (
                "no_changes" if publish.get("clean") and item.status == "done" else "not_published"
            ),
            "detail": (facts.get("error") or (facts.get("stdout") or "").strip().split("\n", 1)[0])[:220],
            "updated_at": as_utc(item.updated_at).isoformat(),
        }

    sessions = db.query(BridgeSession).order_by(BridgeSession.last_heartbeat.desc()).limit(5).all()
    return {
        "observed_at": now.isoformat(),
        "health": diagnostics(db, settings),
        "execution_branch": settings.git_branch,
        "active_products": db.query(Product.id).filter_by(status="active").count(),
        "goals": goal_counts,
        "queue": {"queued": queue.get("queued", 0), "claimed": queue.get("claimed", 0)},
        "series": [{"date": date, **counts} for date, counts in series.items()],
        "blockers": blockers,
        "activity": [evidence(item, title) for item, title in recent],
        "candidates": [evidence(item, title) for item, title in candidates],
        "in_flight": [{
            "id": item.id, "goal_id": item.goal_id, "title": title, "role": item.role,
            "state": "expired" if packet and packet.status == "claimed" and as_utc(packet.updated_at) <= lease_cutoff
            else packet.status if packet else "pending",
            "worker": packet.claimed_by if packet and packet.status == "claimed" else None,
            "updated_at": as_utc(packet.updated_at if packet else item.updated_at).isoformat(),
        } for item, title, packet in in_flight],
        "workers": [{
            "id": worker.client_id, "name": worker.hostname or worker.client_id,
            "state": worker_state(worker, settings.bridge_heartbeat_ttl_seconds, now),
            "qa": bool((worker.meta or {}).get("qa_enabled")),
            "security_checks": [str(name) for name in (worker.meta or {}).get("security_checks") or []][:8],
            "mcp_servers": [str(name) for name in ((worker.meta or {}).get("mcp") or {}).get("servers") or []][:8],
            "heartbeat": as_utc(worker.last_heartbeat).isoformat(),
        } for worker in sessions],
    }
