"""Human approval gates."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import Operator, require_api_token
from ..db import get_db
from ..models import Approval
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
    if kind in ALWAYS_HUMAN_KINDS | {"spend_override"} and operator.role != "release_manager":
        raise HTTPException(403, "A release manager must decide high-stakes approvals.")
    orch = Orchestrator(db)
    row = orch.approve(
        approval_id,
        body.approved,
        operator.name,
        body.note,
        secret_name=body.secret_name,
        secret_value=body.secret_value,
    )
    return row
