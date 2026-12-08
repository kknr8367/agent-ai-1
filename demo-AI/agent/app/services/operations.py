"""Observed QA evidence and bounded housekeeping for one VM."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import shutil
import stat
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import Settings, get_settings
from ..db import SessionLocal
from ..models import Approval, ApprovalKind, OperationsRun, ReleasePolicy, utcnow

log = logging.getLogger(__name__)
CHECKS = {
    "navigation": "Navigation, deep links, and empty states",
    "accessibility": "Keyboard flow, visible focus, and accessible names",
    "responsive": "Mobile, tablet, and desktop layouts",
    "forms": "Form validation and recoverable errors",
    "onboarding": "Connect an authorized staging account and verify audit evidence",
    "recovery": "Simulate a staging service outage and verify recovery",
}
PROFILES = {"smoke": (24, 2), "baseline": (96, 4)}
REQUEST_SPACING = 0.125
LOAD_DEADLINE = 25.0
MIN_FREE_AGE = 24 * 3600
SCRATCH_FILE = re.compile(r"(?:load|report)-[a-z0-9-]{1,80}\.tmp")


def serialize(row: OperationsRun) -> dict:
    return {
        "id": row.id, "kind": row.kind, "state": row.state, "options": row.options,
        "evidence": row.evidence, "created_at": row.created_at.isoformat(),
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


def new_run(db: Session, kind: str, options: dict, *, queued: bool = True, evidence: dict | None = None) -> OperationsRun:
    row = OperationsRun(
        kind=kind, state="queued" if queued else "completed", active_key=kind if queued else None,
        options=options, evidence=evidence or {}, finished_at=None if queued else utcnow(),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise
    return row


def get_or_init_release_policy(db: Session) -> ReleasePolicy:
    row = db.get(ReleasePolicy, 1)
    if not row:
        row = ReleasePolicy(id=1)
        db.add(row)
        db.flush()
    return row


def protected_path_overlap(changed_paths: list, protected_paths: list) -> list[str]:
    """Prefix match only — no globs, no regex — so this stays auditable at a glance."""
    prefixes = [p for p in protected_paths if isinstance(p, str) and p]
    return sorted({
        path for path in changed_paths if isinstance(path, str)
        for prefix in prefixes if path == prefix or path.startswith(prefix.rstrip("/") + "/")
    })


def prepare_production_request(db: Session, *, revision: str, changed_paths: list, source: str) -> OperationsRun | None:
    """Automatic eligibility and evidence only. Never approves anything — a release
    manager must still click Approve once in Approvals. Shared by the
    staging-success path (api/operations.py) and the direct, no-staging path
    (services/company_orchestrator.py) so both apply identical rules."""
    if not get_settings().ops_allow_prod_releases:
        return None
    policy = get_or_init_release_policy(db)
    if not policy.auto_promote_enabled or not policy.protected_paths:
        return None
    if not revision or protected_path_overlap(changed_paths, policy.protected_paths):
        return None
    approval = Approval(
        kind=ApprovalKind.deploy_prod,
        title=f"Policy-eligible production promotion: revision {revision[:12]}"[:256],
        details=(
            f"Auto-queued from {source}. Tests and any configured security checks passed on revision "
            f"{revision}; no changed path matched the configured protected paths "
            f"({', '.join(policy.protected_paths)}). A release manager must still approve before this executes."
        ),
    )
    db.add(approval)
    db.flush()
    row = OperationsRun(
        kind="release", state="awaiting_approval", active_key="release",
        options={"environment": "prod", "mode": "promote", "revision": revision, "approval_id": approval.id},
        evidence={"requested_by": "autopilot", "policy_eligible": True, "source": source,
                 "changed_paths": changed_paths},
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # something else already occupies the exclusive release slot
        return None
    return row


def finish(db: Session, row: OperationsRun, state: str, evidence: dict) -> None:
    row.active_key = None
    row.state = state
    row.evidence = evidence
    row.finished_at = utcnow()
    db.commit()


def staging_target(settings: Settings) -> str | None:
    try:
        parsed = urlsplit(settings.ops_staging_health_url)
        if (parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username
                and not parsed.password and not parsed.query and not parsed.fragment
                and parsed.path in {"/health", "/ready", "/api/health/ready"}):
            return settings.ops_staging_health_url
    except ValueError:
        pass
    return None


async def measure(url: str, profile: str, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    requested, parallelism = PROFILES[profile]
    queue: asyncio.Queue[int] = asyncio.Queue()
    for i in range(requested):
        queue.put_nowait(i)
    attempts: list[tuple[float, bool]] = []
    start = time.monotonic()
    launch_lock = asyncio.Lock()
    next_launch = start
    async with httpx.AsyncClient(
        timeout=2.0, follow_redirects=False, trust_env=False, transport=transport,
        limits=httpx.Limits(max_connections=parallelism, max_keepalive_connections=parallelism),
    ) as client:
        async def worker() -> None:
            nonlocal next_launch
            while not queue.empty():
                queue.get_nowait()
                async with launch_lock:
                    await asyncio.sleep(max(0, next_launch - time.monotonic()))
                    before = time.monotonic()
                    next_launch = before + REQUEST_SPACING
                successful = False
                try:
                    async with client.stream("GET", url) as response:
                        successful = response.is_success
                except httpx.HTTPError:
                    pass
                attempts.append(((time.monotonic() - before) * 1000, successful))

        try:
            await asyncio.wait_for(asyncio.gather(*(worker() for _ in range(parallelism))), LOAD_DEADLINE)
        except TimeoutError:
            pass
    samples = sorted(elapsed for elapsed, ok in attempts if ok)
    failures = len(attempts) - len(samples)
    return {
        "requested": requested, "observed": len(attempts), "succeeded": len(samples),
        "failed": failures, "not_observed": requested - len(attempts),
        "p95_response_headers_ms": round(samples[math.ceil(0.95 * len(samples)) - 1], 1) if samples else None,
        "seconds": round(time.monotonic() - start, 2),
    }


def run_load(run_id: int) -> None:
    with SessionLocal() as db:
        row = db.get(OperationsRun, run_id)
        if not row or row.kind != "load" or row.state != "queued":
            return
        url = staging_target(get_settings())
        if not url:
            finish(db, row, "failed", {"message": "Staging health target is no longer configured."})
            return
        row.state = "running"
        db.commit()
        try:
            result = asyncio.run(measure(url, row.options["profile"]))
            finish(db, row, "completed" if result["succeeded"] == result["requested"] else "failed", result)
        except Exception:
            log.exception("Quality load check failed for run %s", run_id)
            db.rollback()
            finish(db, row, "failed", {"message": "The staged health check could not complete."})


def recover_load_checks(db: Session) -> None:
    db.query(OperationsRun).filter(OperationsRun.kind == "load", OperationsRun.active_key == "load").update({
        "active_key": None, "state": "interrupted", "finished_at": utcnow(),
        "evidence": {"message": "VM restarted during verification. Queue a new check."},
    })
    db.commit()


def disk_snapshot(settings: Settings) -> dict:
    home = settings.data_path
    usage = shutil.disk_usage(home)
    ratio = usage.used / usage.total
    return {
        "total_bytes": usage.total, "free_bytes": usage.free, "used_percent": round(ratio * 100, 1),
        "watermark_percent": settings.ops_disk_watermark * 100,
        "pressure": ratio >= settings.ops_disk_watermark,
    }


def purge_scratch(home: Path, *, preview: bool, now: float | None = None) -> dict:
    """Only direct, expired, single-link regular files in the agent-owned scratch namespace."""
    cutoff = (time.time() if now is None else now) - MIN_FREE_AGE
    result = {"preview": preview, "candidates": 0, "removed": 0, "bytes": 0, "skipped": 0}
    try:
        fd = os.open(home / "ops-scratch", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (FileNotFoundError, NotADirectoryError):
        return result
    try:
        with os.scandir(fd) as entries:
            for entry in entries:
                if result["candidates"] >= 500:
                    break
                if not SCRATCH_FILE.fullmatch(entry.name):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mtime >= cutoff:
                        continue
                    result["candidates"] += 1
                    if not preview:
                        os.unlink(entry.name, dir_fd=fd)
                        result["removed"] += 1
                    result["bytes"] += info.st_size
                except OSError:
                    result["skipped"] += 1
    finally:
        os.close(fd)
    return result
