"""Human approval gates."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import Operator, require_api_token
from ..db import get_db
from ..models import Approval, OperationsRun, utcnow
from ..policies.engine import ALWAYS_HUMAN_KINDS
from ..schemas import ApprovalCreate, ApprovalDecision, ApprovalOut
from ..services.orchestrator import Orchestrator

router = APIRouter(prefix="/api/approvals", tags=["approvals"], dependencies=[Depends(require_api_token)])


@router.get("", response_model=list[ApprovalOut])
def list_approvals(status: str = "pending", db: Session = Depends(get_db)) -> list[Approval]:
    return (
        db.query(Approval)
        .filter(Approval.status == status)
        .order_by(Approval.id.desc())
        .limit(100)
        .all()
    )


@router.post("", response_model=ApprovalOut)
def create_approval(body: ApprovalCreate, db: Session = Depends(get_db)) -> Approval:
    row = Approval(
        task_id=body.task_id,
        kind=body.kind,
        title=body.title,
        details=body.details,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.post("/{approval_id}/decide", response_model=ApprovalOut)
def decide(
    approval_id: int,
    body: ApprovalDecision,
    db: Session = Depends(get_db),
    operator: Operator = Depends(require_api_token),
) -> Approval:
    approval = db.get(Approval, approval_id)
    if not approval:
        raise HTTPException(404, "Approval not found")
    kind = approval.kind.value if hasattr(approval.kind, "value") else str(approval.kind)
    if body.secret_name is not None or body.secret_value is not None:
        if kind not in {"secrets", "iam"} or operator.role != "release_manager":
            raise HTTPException(403, "Only a release manager may supply credentials on a secrets or IAM gate.")
    if kind in ALWAYS_HUMAN_KINDS | {"spend_override"} and operator.role != "release_manager":
        raise HTTPException(403, "A release manager must decide high-stakes approvals.")
    if approval.status != "pending":
        raise HTTPException(409, "This approval has already been decided.")
    release = None
    if kind == "deploy_prod":
        release = db.query(OperationsRun).filter_by(
            kind="release", state="awaiting_approval", active_key="release",
        ).one_or_none()
        if release is not None and (release.options or {}).get("approval_id") != approval.id:
            release = None
        if release is not None and body.approved and (release.evidence or {}).get("requested_by") == operator.name:
            raise HTTPException(403, "A different release manager must approve this production release.")
    if release is not None:
        # Flushed here; committed atomically with the decision by approve().
        updates = ({"state": "queued", "evidence": {**(release.evidence or {}), "approved_by": operator.name}}
                   if body.approved else
                   {"state": "cancelled", "active_key": None, "finished_at": utcnow(),
                    "evidence": {**(release.evidence or {}), "rejected_by": operator.name}})
        db.query(OperationsRun).filter_by(id=release.id, state="awaiting_approval").update(
            updates, synchronize_session=False,
        )
    orch = Orchestrator(db)
    return orch.approve(
        approval_id,
        body.approved,
        operator.name,
        body.note,
        secret_name=body.secret_name,
        secret_value=body.secret_value,
    )
