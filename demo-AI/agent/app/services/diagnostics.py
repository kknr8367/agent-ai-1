"""Health signals for the single control-plane process and its workers."""

from datetime import datetime, timedelta
from threading import Lock

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import Settings
from ..models import CompanyGoal, OperationsRun, ProductAutopilot, WorkPacket, utcnow
from .operations import disk_snapshot
from .worker_status import worker_ready

_lock = Lock()
_last_success: dict[str, datetime] = {}


def reset_ticks() -> None:
    with _lock:
        _last_success.clear()


def record_tick(name: str) -> None:
    with _lock:
        _last_success[name] = utcnow()


def scheduler_health(settings: Settings) -> dict:
    expected = {}
    if settings.enable_scheduler:
        if settings.company_enabled:
            expected["company"] = settings.power_burst_seconds if (
                settings.power_mode and settings.power_burst_enabled and not settings.agent_production_mode
            ) else settings.company_tick_seconds
        if settings.watchdog_enabled:
            expected["watchdog"] = settings.watchdog_tick_seconds
        if settings.bigquery_enabled:
            expected["bigquery_audit"] = settings.bigquery_flush_seconds
        if settings.gcs_archive_bucket:
            expected["gcs_archive"] = settings.gcs_archive_hours * 3600
    with _lock:
        successes = dict(_last_success)
    now = utcnow()
    return {
        name: {
            "last_success_at": successes[name].isoformat() if name in successes else None,
            "healthy": name in successes and now - successes[name] <= timedelta(seconds=max(45, period * 3)),
        }
        for name, period in expected.items()
    }


def snapshot(db: Session, settings: Settings) -> dict:
    db.execute(text("SELECT 1"))
    scheduler = scheduler_health(settings)
    now = utcnow()
    cutoff = now - timedelta(minutes=settings.bridge_packet_lease_minutes)
    enabled = db.query(ProductAutopilot.product_id).filter_by(enabled=True).count()
    blocked = db.query(CompanyGoal.id).join(ProductAutopilot, ProductAutopilot.last_goal_id == CompanyGoal.id).filter(
        ProductAutopilot.enabled.is_(True), CompanyGoal.status == "blocked",
    ).count()
    qa_ready = worker_ready(db, settings.bridge_heartbeat_ttl_seconds, qa=True)
    bridge_ready = worker_ready(db, settings.bridge_heartbeat_ttl_seconds)
    expired = db.query(WorkPacket.id).filter(WorkPacket.status == "claimed", WorkPacket.updated_at <= cutoff).count()
    stale_releases = db.query(OperationsRun.id).filter(
        OperationsRun.kind == "release", OperationsRun.state == "running",
        OperationsRun.created_at <= now - timedelta(hours=2),
    ).count()
    pressure = disk_snapshot(settings)["pressure"]
    alerts = [f"scheduler:{name}" for name, state in scheduler.items() if not state["healthy"]]
    for condition, reason in (
        (not bridge_ready, "worker_offline"), (enabled and not qa_ready, "qa_worker_unavailable"),
        (blocked, "autopilot_blocked"), (expired, "expired_leases"),
        (stale_releases, "release_needs_reconciliation"), (pressure, "disk_pressure"),
    ):
        if condition:
            alerts.append(reason)
    return {
        "status": "degraded" if alerts else "healthy", "production_mode": settings.agent_production_mode,
        "scheduler": scheduler, "bridge_ready": bridge_ready, "qa_worker_ready": qa_ready,
        "enabled_autopilots": enabled, "blocked_autopilots": blocked, "expired_leases": expired,
        "stale_releases": stale_releases, "alerts": alerts,
    }
