"""Durable operator audit delivery from Supabase Postgres to BigQuery."""

from __future__ import annotations

import json
import logging
from datetime import timezone
from uuid import uuid4

from fastapi import Request
from sqlalchemy import select

from ..auth import Operator
from ..config import get_settings
from ..db import SessionLocal
from ..models import AuditOutbox, utcnow

logger = logging.getLogger(__name__)


def enqueue_operator_action(actor: Operator, request: Request, status_code: int) -> str:
    """Persist non-sensitive request metadata before asynchronous export."""
    event_id = str(uuid4())
    route = getattr(request.scope.get("route"), "path", "unknown")
    with SessionLocal.begin() as db:
        db.add(AuditOutbox(
            event_id=event_id,
            actor=actor.name,
            role=actor.role,
            method=request.method,
            route=route,
            status_code=status_code,
        ))
    return event_id


def _row(event: AuditOutbox) -> dict:
    created = event.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return {
        "event_id": event.event_id,
        "actor": event.actor,
        "role": event.role,
        "method": event.method,
        "route": event.route,
        "status_code": event.status_code,
        "created_at": created.isoformat(),
    }


def flush_bigquery_audit(limit: int = 200, client=None) -> int:  # type: ignore[no-untyped-def]
    """Deliver pending events with stable row IDs; failures remain retryable."""
    settings = get_settings()
    if not settings.bigquery_enabled:
        return 0
    if client is None:
        from google.cloud import bigquery

        client = bigquery.Client(project=settings.bigquery_project_id or settings.gcp_project_id)
    project = settings.bigquery_project_id or settings.gcp_project_id
    table = f"{project}.{settings.bigquery_dataset}.{settings.bigquery_audit_table}"

    with SessionLocal() as db:
        events = list(db.scalars(
            select(AuditOutbox)
            .where(AuditOutbox.delivery_state.in_(("pending", "failed")))
            .where(AuditOutbox.attempts < 20)
            .order_by(AuditOutbox.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ))
        if not events:
            return 0
        for event in events:
            event.delivery_state = "delivering"
            event.attempts += 1
        db.commit()

    try:
        errors = client.insert_rows_json(table, [_row(event) for event in events],
                                         row_ids=[event.event_id for event in events])
    except Exception as exc:
        with SessionLocal.begin() as db:
            saved = db.scalars(
                select(AuditOutbox).where(AuditOutbox.event_id.in_([event.event_id for event in events]))
            )
            for row in saved:
                row.delivery_state = "failed"
                row.last_error = f"{type(exc).__name__}: {exc}"[:512]
        raise
    failed_indexes = {int(error.get("index", -1)) for error in errors}
    with SessionLocal.begin() as db:
        saved = {row.event_id: row for row in db.scalars(
            select(AuditOutbox).where(AuditOutbox.event_id.in_([event.event_id for event in events]))
        )}
        for index, event in enumerate(events):
            row = saved[event.event_id]
            if index in failed_indexes:
                row.delivery_state = "failed"
                row.last_error = json.dumps(errors, separators=(",", ":"))[:512]
            else:
                row.delivery_state = "delivered"
                row.delivered_at = utcnow()
                row.last_error = None
    delivered = len(events) - len(failed_indexes)
    logger.info("bigquery_audit delivered=%d failed=%d", delivered, len(failed_indexes))
    return delivered

