"""Self-heal watchdog — restart unhealthy services, reclaim stale bridge packets."""

from __future__ import annotations

import logging
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import TaskEvent, WorkPacket, utcnow
from .operations import disk_snapshot, new_run, purge_scratch

log = logging.getLogger("watchdog")

PRODUCT_TARGETS = [
    ("accounts-service", "http://127.0.0.1:8090/health", "product"),
    ("scan-orchestrator", "http://127.0.0.1:8091/health", "product"),
    ("results-api", "http://127.0.0.1:8092/health", "product"),
    ("agent", "http://127.0.0.1:8080/health", "agent"),
]


class Watchdog:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()

    def tick(self) -> dict[str, Any]:
        actions: list[str] = []
        if self.settings.watchdog_enabled:
            try:
                if disk_snapshot(self.settings)["pressure"]:
                    cleanup = purge_scratch(self.settings.data_path, preview=False)
                    if cleanup["removed"]:
                        new_run(self.db, "storage", {"source": "watchdog"}, queued=False, evidence=cleanup)
                        actions.append(f"removed {cleanup['removed']} expired scratch files")
            except OSError:
                log.warning("The watchdog could not inspect its owned scratch directory", exc_info=True)
            actions.extend(self._heal_services())
            actions.extend(self._reclaim_stale_packets())
        return {"acted": bool(actions), "actions": actions}

    def _heal_services(self) -> list[str]:
        healed: list[str] = []
        for name, url, kind in PRODUCT_TARGETS:
            if kind == "product" and not self.settings.watchdog_product_services:
                continue
            if name == "agent":
                # Don't restart ourselves from inside a failing health loop aggressively
                try:
                    r = httpx.get(url, timeout=2.0)
                    if r.status_code >= 500:
                        healed.append(f"agent unhealthy status={r.status_code} (manual/compose expected)")
                except Exception as exc:  # noqa: BLE001
                    healed.append(f"agent unreachable: {exc}")
                continue
            try:
                r = httpx.get(url, timeout=2.0)
                if r.status_code < 500:
                    continue
            except Exception:
                pass
            ok = self._restart(name, kind)
            healed.append(f"restart {name} ok={ok}")
        return healed

    def _restart(self, service: str, kind: str) -> bool:
        root = self.settings.repo_root
        cwd = root / ("agent" if kind == "agent" else "product")
        try:
            proc = subprocess.run(
                ["docker", "compose", "up", "-d", "--no-deps", service],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            return proc.returncode == 0
        except Exception as exc:  # noqa: BLE001
            log.warning("restart failed %s: %s", service, exc)
            return False

    def _reclaim_stale_packets(self) -> list[str]:
        """Re-queue claimed packets with no update for too long (Windows bridge crash)."""
        ttl_min = self.settings.bridge_packet_lease_minutes
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=ttl_min)
        stale = (
            self.db.query(WorkPacket)
            .filter(WorkPacket.status == "claimed", WorkPacket.updated_at <= cutoff)
            .order_by(WorkPacket.updated_at.asc()).limit(100)
            .all()
        )
        actions = []
        for p in stale:
            updated = p.updated_at
            if updated and updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            if updated and updated > cutoff:
                continue
            payload = dict(p.payload or {})
            recovered = int(payload.get("_recoveries") or 0)
            exhausted = recovered >= self.settings.bridge_packet_recoveries
            payload["_lease"] = None
            update = {"claimed_by": None, "updated_at": utcnow(), "payload": payload}
            if exhausted:
                # Use the normal result pipeline so goal/task owners see the failure.
                note = f"Packet {p.id} exceeded {recovered} Windows lease recoveries."
                update.update(status="done", result={
                    "success": False, "exit_code": 124, "stderr": note,
                    "artifacts": {"recovery_exhausted": True}, "logs": payload.get("logs") or [],
                })
            else:
                note = f"Requeued packet {p.id} after expired Windows lease ({recovered + 1}/{self.settings.bridge_packet_recoveries})."
                payload["_recoveries"] = recovered + 1
                update["status"] = "queued"
            changed = self.db.query(WorkPacket).filter(
                WorkPacket.id == p.id, WorkPacket.status == "claimed", WorkPacket.updated_at == p.updated_at,
            ).update(update, synchronize_session=False)
            if not changed:
                continue
            self.db.add(
                TaskEvent(
                    task_id=p.task_id,
                    kind="bridge_recovery",
                    message=note,
                    payload={"packet_id": p.id, "exhausted": exhausted},
                )
            )
            actions.append(note)
        if actions:
            self.db.commit()
        return actions
