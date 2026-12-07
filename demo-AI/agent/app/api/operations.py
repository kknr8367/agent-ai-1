"""Operator Quality & Operations API, plus a separate VM release runner interface."""

from __future__ import annotations

from hmac import compare_digest
from secrets import token_urlsafe
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import Operator, require_api_token
from ..config import get_settings
from ..db import get_db
from ..models import OperationsRun, Product, utcnow
from ..services.diagnostics import snapshot
from ..services.operations import (
    CHECKS, PROFILES, disk_snapshot, new_run, purge_scratch, run_load, serialize, staging_target,
)

router = APIRouter(prefix="/api/operations", tags=["operations"], dependencies=[Depends(require_api_token)])
runner = APIRouter(prefix="/api/release-runner", tags=["release-runner"])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ManualIn(Input):
    product_id: int = Field(gt=0)
    check: str
    revision: str = Field(pattern=r"^[a-f0-9]{40}$")
    verdict: Literal["pass", "fail", "blocked"]
    notes: str = Field(min_length=8, max_length=4000)


class LoadIn(Input):
    profile: Literal["smoke", "baseline"] = "smoke"


class CleanupIn(Input):
    preview: bool = True


class ReleaseIn(Input):
    environment: Literal["staging", "prod"]
    mode: Literal["stage", "promote"]
    revision: str = Field(pattern=r"^[a-f0-9]{40}$")


class ReleaseOutcome(Input):
    lease: str = Field(min_length=20, max_length=80)
    success: bool
    release_id: str | None = Field(default=None, pattern=r"^co-[a-f0-9-]{8,40}$")


@router.get("/diagnostics")
def diagnostics(db: Session = Depends(get_db)):
    return snapshot(db, get_settings())


@router.get("/identity")
def identity(operator: Operator = Depends(require_api_token)):
    return {"name": operator.name, "role": operator.role}


@router.get("/overview")
def overview(db: Session = Depends(get_db)):
    settings = get_settings()
    rows = db.query(OperationsRun).order_by(OperationsRun.id.desc()).limit(50).all()
    return {
        "runs": [serialize(row) | {"options": {k: v for k, v in row.options.items() if k != "lease"}} for row in rows],
        "checks": CHECKS,
        "profiles": {key: {"requests": profile[0], "workers": profile[1]} for key, profile in PROFILES.items()},
        "load_configured": bool(staging_target(settings)),
        "release_configured": bool(settings.ops_release_runner_token),
        "prod_release_enabled": settings.ops_allow_prod_releases,
        "disk": disk_snapshot(settings),
    }


@router.post("/manual", status_code=201)
def record_manual(body: ManualIn, db: Session = Depends(get_db)):
    if not db.get(Product, body.product_id):
        raise HTTPException(404, "Register the product before recording a test.")
    if body.check not in CHECKS:
        raise HTTPException(422, "Select a check from the website checklist.")
    return serialize(new_run(db, "manual", body.model_dump(exclude={"notes", "verdict"}), queued=False,
                             evidence={"verdict": body.verdict, "notes": body.notes, "source": "operator"}))


@router.post("/load", status_code=202)
def start_load(body: LoadIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    if not staging_target(get_settings()):
        raise HTTPException(409, "Configure the dedicated staging health target on the VM.")
    try:
        row = new_run(db, "load", body.model_dump())
    except IntegrityError as exc:
        raise HTTPException(409, "A performance check is already active.") from exc
    data = serialize(row)
    background.add_task(run_load, row.id)
    return data


@router.post("/cleanup")
def cleanup(body: CleanupIn, db: Session = Depends(get_db)):
    snapshot = disk_snapshot(get_settings())
    if not body.preview and not snapshot["pressure"]:
        raise HTTPException(409, "The data volume is below its cleanup watermark.")
    evidence = purge_scratch(get_settings().data_path, preview=body.preview)
    return serialize(new_run(db, "storage", {"source": "operator"}, queued=False, evidence=evidence))


@router.post("/release", status_code=202)
def request_release(body: ReleaseIn, db: Session = Depends(get_db), operator: Operator = Depends(require_api_token)):
    settings = get_settings()
    if not settings.ops_release_runner_token:
        raise HTTPException(409, "Configure the VM release runner before queuing releases.")
    if body.environment == "prod" and not settings.ops_allow_prod_releases:
        raise HTTPException(403, "Production releases are not enabled for this installation.")
    if body.environment == "prod" and operator.role != "release_manager":
        raise HTTPException(403, "A release manager must request production releases.")
    try:
        return serialize(new_run(db, "release", body.model_dump(), evidence={"requested_by": operator.name}))
    except IntegrityError as exc:
        raise HTTPException(409, "A release is already queued or running.") from exc


@router.post("/release/{run_id}/cancel")
def cancel_release(run_id: int, db: Session = Depends(get_db), operator: Operator = Depends(require_api_token)):
    row = db.get(OperationsRun, run_id)
    if row and row.kind == "release" and row.options.get("environment") == "prod" and operator.role != "release_manager":
        raise HTTPException(403, "A release manager must cancel production releases.")
    changed = db.query(OperationsRun).filter_by(id=run_id, kind="release", state="queued").update({
        "state": "cancelled", "active_key": None, "finished_at": utcnow(),
    })
    if not changed:
        raise HTTPException(409, "Only queued release requests can be cancelled.")
    db.commit()
    return {"id": run_id, "state": "cancelled"}


def require_runner(authorization: str | None = Header(default=None)) -> None:
    token = get_settings().ops_release_runner_token
    if not token or not authorization or not compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Release runner authentication required.")


@runner.post("/{run_id}/claim", dependencies=[Depends(require_runner)])
def claim_release(run_id: int, db: Session = Depends(get_db)):
    row = db.get(OperationsRun, run_id)
    if not row or row.kind != "release" or row.state != "queued":
        raise HTTPException(409, "Release is not queued.")
    if row.options["environment"] == "prod" and not get_settings().ops_allow_prod_releases:
        raise HTTPException(403, "Production releases are not enabled.")
    options = {**row.options, "lease": token_urlsafe(27)}
    if not db.query(OperationsRun).filter_by(id=run_id, state="queued").update({
        "state": "running", "options": options,
    }, synchronize_session=False):
        raise HTTPException(409, "Release is not queued.")
    db.commit()
    return options


@runner.post("/{run_id}/finish", dependencies=[Depends(require_runner)])
def finish_release(run_id: int, body: ReleaseOutcome, db: Session = Depends(get_db)):
    row = db.get(OperationsRun, run_id)
    if not row or row.kind != "release" or row.state != "running" or not compare_digest(
        row.options["lease"].encode(), body.lease.encode(),
    ):
        raise HTTPException(409, "No active release lease matches this result.")
    if body.success and not body.release_id:
        raise HTTPException(422, "A verified Cloud Run release ID is required.")
    state = "completed" if body.success else "failed"
    outcome = ({"release_id": body.release_id, "cloud_run_state": "promoted" if row.options["mode"] == "promote" else "staged"}
               if body.success else {"message": "Release failed. Inspect the VM runner output and Cloud Run traffic."})
    options = {k: v for k, v in row.options.items() if k != "lease"}
    if not db.query(OperationsRun).filter_by(id=run_id, state="running").update({
        "state": state, "active_key": None, "evidence": {**(row.evidence or {}), **outcome}, "options": options, "finished_at": utcnow(),
    }, synchronize_session=False):
        raise HTTPException(409, "Release result was already recorded.")
    db.commit()
    return {"id": run_id, "state": state}


@runner.post("/{run_id}/interrupt", dependencies=[Depends(require_runner)])
def interrupt_release(run_id: int, db: Session = Depends(get_db)):
    row = db.get(OperationsRun, run_id)
    if not row or row.kind != "release" or not db.query(OperationsRun).filter_by(id=run_id, state="running").update({
        "state": "interrupted", "active_key": None, "finished_at": utcnow(),
        "evidence": {**(row.evidence or {}), "message": "VM operator reconciled an interrupted run. Verify actual traffic before retrying."},
        "options": {k: v for k, v in row.options.items() if k != "lease"},
    }, synchronize_session=False):
        raise HTTPException(409, "Release is not running.")
    db.commit()
    return {"id": run_id, "state": "interrupted"}
