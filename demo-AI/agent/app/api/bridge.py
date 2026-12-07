"""Laptop bridge registration, heartbeat, work claim/complete, log stream."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..auth import require_api_token, require_bridge_token
from ..config import get_settings
from ..db import get_db
from ..models import BridgeSession, Task, TaskEvent, TaskStatus, WorkPacket, utcnow
from ..schemas import BridgeHeartbeat, BridgeWorkResult
from ..services.worker_status import as_utc, worker_state

router = APIRouter(prefix="/api/bridge", tags=["bridge"])


class BridgeLogLine(BaseModel):
    line: str = ""
    stream: str = "stdout"
    ts: float | None = None


BridgeLogBatch = Annotated[list[BridgeLogLine], Field(min_length=1, max_length=32)]


@router.post("/heartbeat", dependencies=[Depends(require_bridge_token)])
def heartbeat(body: BridgeHeartbeat, db: Session = Depends(get_db)) -> dict:
    session = db.query(BridgeSession).filter(BridgeSession.client_id == body.client_id).one_or_none()
    if session is None:
        session = BridgeSession(client_id=body.client_id, hostname=body.hostname, meta=body.meta)
        db.add(session)
    else:
        session.hostname = body.hostname or session.hostname
        session.meta = {**(session.meta or {}), **(body.meta or {})}
        session.status = "online"
        session.last_heartbeat = utcnow()
    db.commit()

    # Unpause tasks that were waiting for bridge
    paused = db.query(Task).filter(Task.status == TaskStatus.paused).all()
    for t in paused:
        t.status = TaskStatus.pending
        db.add(
            TaskEvent(
                task_id=t.id,
                kind="bridge",
                message=f"Bridge {body.client_id} online — unpausing task",
            )
        )
    db.commit()
    return {"ok": True, "server_time": datetime.now(timezone.utc).isoformat()}


@router.get("/work", dependencies=[Depends(require_bridge_token)])
def claim_work(
    client_id: str, db: Session = Depends(get_db), limit: int = 1, protocol: int = 1, qa: bool = False,
    exclude: Annotated[list[int] | None, Query(max_length=8)] = None,
) -> dict:
    """Claim one or more queued packets (POWER MODE uses limit>1 with parallel workers)."""
    limit = max(1, min(limit, 8))
    queued = db.query(WorkPacket).filter(WorkPacket.status == "queued")
    if exclude:
        queued = queued.filter(WorkPacket.id.notin_(exclude))
    settings = get_settings()
    if not settings.legacy_mission_enabled or not settings.living_system_enabled:
        company = Task.checkpoint["company"].as_boolean()
        living = Task.checkpoint["living"].as_boolean()
        queued = queued.join(Task, Task.id == WorkPacket.task_id)
        if not settings.legacy_mission_enabled:
            queued = queued.filter(or_(company.is_(True), living.is_(True)) if settings.living_system_enabled else company.is_(True))
        else:
            queued = queued.filter(or_(living.is_(None), living.is_(False)))
    if not qa:
        mode = WorkPacket.payload["mode"].as_string()
        queued = queued.filter(or_(mode.is_(None), mode != "checks"))
    if protocol < 2:
        version = WorkPacket.payload["protocol"].as_integer()
        queued = queued.filter((version < 2) | version.is_(None))
    packets = (
        queued
        .order_by(WorkPacket.id.asc())
        .limit(limit)
        .all()
    )
    if not packets:
        return {"packet": None, "packets": []}
    out = []
    for packet in packets:
        lease = uuid4().hex if protocol >= 2 else None
        payload = {**(packet.payload or {}), "_lease": lease, "logs": []}
        claimed = db.query(WorkPacket).filter_by(id=packet.id, status="queued").update(
            {"status": "claimed", "claimed_by": client_id, "updated_at": utcnow(), "payload": payload},
            synchronize_session=False,
        )
        if claimed:
            out.append({"id": packet.id, "task_id": packet.task_id, "payload": payload, "lease": lease})
    db.commit()
    return {"packet": out[0] if out else None, "packets": out}


@router.post("/work/{packet_id}/logs", dependencies=[Depends(require_bridge_token)])
def append_log(
    packet_id: int, body: BridgeLogLine | BridgeLogBatch, db: Session = Depends(get_db),
    x_work_lease: str | None = Header(default=None),
) -> dict:
    """Stream log lines from Claude Code while a packet is in progress."""
    packet = db.get(WorkPacket, packet_id)
    if not packet:
        raise HTTPException(404, "Packet not found")
    payload: dict[str, Any] = dict(packet.payload or {})
    if packet.status != "claimed" or payload.get("_lease") != x_work_lease or as_utc(packet.updated_at) <= _lease_deadline():
        raise HTTPException(409, "Packet lease expired")
    logs = list(payload.get("logs") or [])
    logs.extend(
        {
            "ts": line.ts or datetime.now(timezone.utc).timestamp(),
            "stream": line.stream,
            "line": (line.line or "")[:8000],
        }
        for line in (body if isinstance(body, list) else [body])
    )
    # Cap retained live logs
    payload["logs"] = logs[-500:]
    changed = db.query(WorkPacket).filter_by(
        id=packet.id, status="claimed", updated_at=packet.updated_at
    ).update({"payload": payload, "updated_at": utcnow()}, synchronize_session=False)
    if not changed:
        raise HTTPException(409, "Packet changed during log write")
    db.commit()
    return {"ok": True, "lines": len(payload["logs"])}


@router.post("/renew", dependencies=[Depends(require_bridge_token)])
def renew_leases(leases: dict[int, str], db: Session = Depends(get_db)) -> dict:
    if len(leases) > 8:
        raise HTTPException(422, "Too many leases")
    renewed = []
    cutoff = _lease_deadline()
    for packet_id, lease in leases.items():
        changed = db.query(WorkPacket).filter(
            WorkPacket.id == packet_id, WorkPacket.status == "claimed",
            WorkPacket.payload["_lease"].as_string() == lease,
            WorkPacket.updated_at > cutoff,
        ).update({"updated_at": utcnow()}, synchronize_session=False)
        if changed:
            renewed.append(packet_id)
    db.commit()
    return {"ok": True, "renewed": renewed}


@router.get("/work/{packet_id}/logs", dependencies=[Depends(require_api_token)])
def get_logs(packet_id: int, db: Session = Depends(get_db)) -> dict:
    packet = db.get(WorkPacket, packet_id)
    if not packet:
        raise HTTPException(404, "Packet not found")
    return {
        "packet_id": packet_id,
        "status": packet.status,
        "logs": (packet.payload or {}).get("logs") or [],
    }


@router.post("/work/result", dependencies=[Depends(require_bridge_token)])
def submit_result(
    body: BridgeWorkResult, db: Session = Depends(get_db),
    x_work_lease: str | None = Header(default=None),
) -> dict:
    packet = db.get(WorkPacket, body.packet_id)
    if not packet:
        raise HTTPException(404, "Packet not found")
    payload = packet.payload or {}
    if payload.get("_lease") != x_work_lease:
        raise HTTPException(409, "Packet lease expired")
    if packet.status in {"done", "applied"}:
        return {"ok": True}
    if packet.status != "claimed":
        raise HTTPException(409, "Packet is not claimed")
    if as_utc(packet.updated_at) <= _lease_deadline():
        raise HTTPException(409, "Packet lease expired")
    result = {
        "success": body.success,
        "stdout": body.stdout,
        "stderr": body.stderr,
        "exit_code": body.exit_code,
        "artifacts": body.artifacts,
        "logs": payload.get("logs") or [],
    }
    changed = db.query(WorkPacket).filter_by(
        id=packet.id, status="claimed", updated_at=packet.updated_at
    ).update({"status": "done", "result": result, "updated_at": utcnow()}, synchronize_session=False)
    if not changed:
        raise HTTPException(429, "Packet changed during result write; retry")
    db.add(
        TaskEvent(
            task_id=packet.task_id,
            kind="bridge_result",
            message=f"Bridge completed packet {packet.id} success={body.success}",
            payload={"exit_code": body.exit_code, "artifacts": body.artifacts},
        )
    )
    db.commit()
    return {"ok": True}


@router.get("/status", dependencies=[Depends(require_api_token)])
def bridge_status(db: Session = Depends(get_db)) -> dict:
    sessions = db.query(BridgeSession).order_by(BridgeSession.last_heartbeat.desc()).limit(10).all()
    queued = db.query(WorkPacket).filter(WorkPacket.status == "queued").count()
    claimed = db.query(WorkPacket).filter(WorkPacket.status == "claimed").count()
    expired = db.query(WorkPacket).filter(WorkPacket.status == "claimed", WorkPacket.updated_at <= _lease_deadline()).count()
    events = db.query(TaskEvent).filter_by(kind="bridge_recovery").order_by(TaskEvent.id.desc()).limit(12).all()
    ttl = get_settings().bridge_heartbeat_ttl_seconds
    now = utcnow()
    return {
        "sessions": [
            {
                "client_id": s.client_id,
                "hostname": s.hostname,
                "status": worker_state(s, ttl, now),
                "last_heartbeat": as_utc(s.last_heartbeat).isoformat(),
                "claude_version": (s.meta or {}).get("claude_version"),
                "qa_enabled": (s.meta or {}).get("qa_enabled") is True,
            }
            for s in sessions
        ],
        "queued_packets": queued,
        "claimed_packets": claimed,
        "expired_packets": expired,
        "recovery_events": [{"id": event.id, "message": event.message, "exhausted": bool((event.payload or {}).get("exhausted"))} for event in events],
    }


def _lease_deadline() -> datetime:
    return utcnow() - timedelta(minutes=get_settings().bridge_packet_lease_minutes)
