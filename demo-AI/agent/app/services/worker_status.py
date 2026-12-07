"""Derive worker readiness from the latest heartbeat, not a stored online label."""

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from ..models import BridgeSession, utcnow


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def worker_state(session: BridgeSession, ttl: int, now: datetime | None = None) -> str:
    if session.status != "online" or as_utc(session.last_heartbeat) < (now or utcnow()) - timedelta(seconds=ttl):
        return "offline"
    meta = session.meta or {}
    if meta.get("dry_run") is True:
        return "dry_run"
    if meta.get("claude_present") is not True:
        return "claude_missing"
    return "ready"


def worker_ready(db: Session, ttl: int, *, qa: bool = False) -> bool:
    now = utcnow()
    sessions = db.query(BridgeSession).filter(
        BridgeSession.status == "online",
        BridgeSession.last_heartbeat >= now - timedelta(seconds=ttl),
    )
    return any(worker_state(session, ttl, now) == "ready" and (
        not qa or (session.meta or {}).get("qa_enabled") is True
    ) for session in sessions)
