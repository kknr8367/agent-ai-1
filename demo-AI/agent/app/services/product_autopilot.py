"""Schedule one small, revision-verified company delivery at a time."""

from datetime import datetime, timedelta

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..models import CompanyGoal, Product, ProductAutopilot, utcnow
from .company_workflows import AUDIT_WORKFLOW, WORKFLOWS
from .worker_status import as_utc

WORKFLOW = "continuous_delivery"
WRITING = ("delivery", WORKFLOW, "defensive_repair", AUDIT_WORKFLOW)
MODES = ("maintenance", "security_audit")


def snapshot(db: Session, product: Product, worker_ready: bool, *, now: datetime | None = None) -> dict:
    now = now or utcnow()
    policy = db.get(ProductAutopilot, product.id)
    last = db.get(CompanyGoal, policy.last_goal_id) if policy and policy.last_goal_id else None
    available = as_utc(policy.last_run_at) + timedelta(hours=policy.interval_hours) if policy and policy.last_run_at else None
    if not policy or not policy.enabled or product.status != "active":
        state = "paused"
    elif last and last.status == "blocked":
        state = "needs_recovery"
    elif last and last.status == "awaiting_approval":
        state = "waiting_for_approval"
    elif last and last.status == "active":
        state = "running"
    elif _active_writer(db, product.id):
        state = "waiting_for_delivery"
    elif not worker_ready:
        state = "waiting_for_worker"
    else:
        state = "scheduled" if available and available > now else "due"
    return {
        "product_id": product.id, "product_name": product.name, "state": state,
        "enabled": bool(policy and policy.enabled),
        "mode": policy.mode if policy else "maintenance",
        "interval_hours": policy.interval_hours if policy else 24,
        "objective": policy.objective if policy else "",
        "last_goal_id": last.id if last else None, "last_goal_status": last.status if last else None,
        "next_eligible_at": available.isoformat() if available else None,
    }


def _active_writer(db: Session, product_id: int) -> bool:
    workflow = CompanyGoal.meta["workflow"].as_string()
    return db.query(CompanyGoal.id).filter(
        CompanyGoal.product_id == product_id, CompanyGoal.status.in_(("active", "awaiting_approval")),
        or_(workflow.in_(WRITING), workflow.is_(None)),
    ).first() is not None


def schedule(db: Session, *, worker_ready: bool, now: datetime | None = None) -> list[int]:
    if not worker_ready:
        return []
    now = now or utcnow()
    rows = db.query(ProductAutopilot, Product).join(Product, Product.id == ProductAutopilot.product_id).filter(
        ProductAutopilot.enabled.is_(True), Product.status == "active",
    ).all()
    queued: list[int] = []
    for policy, product in rows:
        if snapshot(db, product, worker_ready, now=now)["state"] != "due":
            continue
        if policy.mode == "security_audit":
            goal = CompanyGoal(
                product_id=product.id, title=f"Scheduled security audit: {product.name}",
                description=(
                    f"Scheduled, automatic security and completeness audit. Objective: {policy.objective}\n\n"
                    "Audit the code and, where browser tools are configured, the running UI. Rank gaps by "
                    "risk, fix the highest-priority one, add tests, and verify the exact revision including "
                    "any configured security gates. Publish candidates only to the delivery branch."
                ),
                status="active", priority=15, current_role=WORKFLOWS[AUDIT_WORKFLOW][0],
                acceptance=["Highest-risk gap fixed or evidenced no-op", "Tests added for the change",
                            "Pinned QA and configured security gates pass on the exact revision"],
                meta={"workflow": AUDIT_WORKFLOW, "source": "autopilot", "continuous": True, "round": 1},
            )
        else:
            goal = CompanyGoal(
                product_id=product.id, title=f"Autopilot: next verified improvement for {product.name}",
                description=(
                    f"Product maintenance objective: {policy.objective}\n\n"
                    "Inspect the existing product and choose one verifiable improvement within that objective. "
                    "Keep the scope small enough to repair within this goal. If it is already satisfied, document the evidence "
                    "without unrelated changes. Publish candidate code only to the delivery branch; never deploy or promote it."
                ),
                status="active", priority=20, current_role="tech_lead",
                acceptance=["Small product-scoped change or evidenced no-op", "Pinned Windows automation passes",
                            "QC and rollout brief cite the verified candidate revision"],
                meta={"workflow": WORKFLOW, "source": "autopilot"},
            )
        db.add(goal)
        db.flush()
        changed = db.query(ProductAutopilot).filter_by(
            product_id=product.id, enabled=True, last_goal_id=policy.last_goal_id,
            interval_hours=policy.interval_hours, objective=policy.objective,
        ).update({"last_goal_id": goal.id, "last_run_at": now}, synchronize_session=False)
        if changed:
            queued.append(goal.id)
            db.commit()
        else:
            db.rollback()
    return queued
