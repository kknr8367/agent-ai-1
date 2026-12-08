"""AI Company APIs — products, goals, org, OSS, tick."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import require_api_token
from ..config import get_settings
from ..db import get_db
from ..models import CompanyGoal, CompanyWorkItem, OssPackage, Product, ProductAutopilot, utcnow
from ..services.company_dashboard import dashboard as dashboard_snapshot
from ..services.company_orchestrator import CompanyOrchestrator
from ..services.company_org import load_org
from ..services.company_workflows import WORKFLOWS
from ..services.oss_importer import import_github_repo
from ..services.orchestrator import Orchestrator
from ..services.product_autopilot import snapshot as autopilot_snapshot
from ..services.repository_names import display_remote
from ..services.worker_status import worker_ready

router = APIRouter(prefix="/api/company", tags=["company"], dependencies=[Depends(require_api_token)])


class IngestProductIn(BaseModel):
    name: str
    root_path: str | None = None
    git_url: str = ""
    description: str = ""
    vision: str = ""


class GoalIn(BaseModel):
    product_id: int
    title: str = Field(min_length=1, max_length=256)
    description: str = Field(default="", max_length=16000)
    priority: int = Field(default=50, ge=1, le=999)
    acceptance: list[str] = Field(default_factory=list, max_length=30)
    workflow: Literal[
        "delivery", "onboarding", "go_to_market", "platform_research", "executive",
        "defensive_security", "defensive_repair", "quality", "audit_and_complete",
    ] = "delivery"
    revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}$")
    # audit_and_complete only: keep starting new rounds while gaps remain (bounded).
    continuous: bool = False


class OssImportIn(BaseModel):
    url: str
    product_id: int | None = None
    name: str | None = None


class AutopilotIn(BaseModel):
    enabled: bool
    mode: Literal["maintenance", "security_audit"] = "maintenance"
    interval_hours: int = Field(default=24, ge=1, le=168)
    objective: str = Field(default="", max_length=2000)


@router.get("/autopilot")
def autopilot(db: Session = Depends(get_db)):
    settings = get_settings()
    qa_ready = worker_ready(db, settings.bridge_heartbeat_ttl_seconds, qa=True)
    products = db.query(Product).filter_by(status="active").order_by(Product.id.desc()).limit(50).all()
    return {
        "qa_worker_ready": qa_ready,
        "scheduler_enabled": settings.enable_scheduler and settings.company_enabled,
        "products": [autopilot_snapshot(db, product, qa_ready) for product in products],
    }


@router.post("/autopilot/{product_id}")
def configure_autopilot(product_id: int, body: AutopilotIn, db: Session = Depends(get_db)):
    settings = get_settings()
    product = db.get(Product, product_id)
    if not product or product.status != "active":
        raise HTTPException(404, "Register an active product first.")
    objective = body.objective.strip()
    if body.enabled and not objective:
        raise HTTPException(422, "Set a product maintenance objective before enabling Autopilot.")
    if body.enabled and not settings.git_branch.startswith("autodev/"):
        raise HTTPException(422, "Configure an autodev/ candidate branch on the agent before enabling Autopilot.")
    row = db.get(ProductAutopilot, product_id) or ProductAutopilot(product_id=product_id)
    row.enabled, row.mode, row.interval_hours, row.objective = (
        body.enabled, body.mode, body.interval_hours, objective,
    )
    db.add(row)
    db.commit()
    return autopilot_snapshot(db, product, worker_ready(db, settings.bridge_heartbeat_ttl_seconds, qa=True))


@router.get("/overview")
def overview(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {
        **CompanyOrchestrator(db).overview(),
        "bridge_online": Orchestrator(db).bridge_online(),
    }


@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), blocker_offset: int = Query(0, ge=0, le=1_000_000)) -> dict:
    settings = get_settings()
    snap = dashboard_snapshot(db, settings, blocker_offset=blocker_offset)
    snap["spend"] = {
        "today_usd": round(Orchestrator(db).daily_spend(), 2),
        "cap_usd": settings.daily_spend_cap_usd,
    }
    snap["governance"] = {
        "auto_approve_low_risk": settings.auto_approve_low_risk,
        "unattended_mode": settings.unattended_mode,
        "high_stakes_require_release_authority": True,
    }
    return snap


@router.get("/org")
def org() -> dict[str, Any]:
    return load_org()


@router.post("/products/ingest")
def ingest(body: IngestProductIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        product = CompanyOrchestrator(db).ingest_product(
            name=body.name,
            root_path=body.root_path,
            git_url=body.git_url,
            description=body.description,
            vision=body.vision,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "id": product.id,
        "name": product.name,
        "slug": product.slug,
        "root_path": product.root_path,
        "meta": product.meta,
    }


@router.get("/products")
def list_products(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.query(Product).order_by(Product.id.desc()).all()
    return [
        {
            "id": p.id,
            "name": p.name,
            "slug": p.slug,
            "root_path": p.root_path,
            "status": p.status,
            "git_url": display_remote(p.git_url),
            "description": (p.description or "")[:500],
        }
        for p in rows
    ]


@router.post("/goals")
def create_goal(body: GoalIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    if not db.get(Product, body.product_id):
        raise HTTPException(404, "product not found")
    if body.workflow == "quality" and not body.revision:
        raise HTTPException(422, "Select a full Git commit SHA for automated verification.")
    goal = CompanyGoal(
        product_id=body.product_id,
        title=body.title,
        description=body.description,
        priority=body.priority,
        status="active",
        current_role=WORKFLOWS[body.workflow][0],
        acceptance=body.acceptance,
        meta={"workflow": body.workflow, **({"revision": body.revision} if body.workflow == "quality" else {}),
              **({"continuous": True, "round": 1} if body.workflow == "audit_and_complete" and body.continuous else {})},
    )
    db.add(goal)
    db.commit()
    db.refresh(goal)
    return {"id": goal.id, "title": goal.title, "current_role": goal.current_role}


@router.get("/goals/{goal_id}")
def goal_report(goal_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    goal = db.get(CompanyGoal, goal_id)
    if not goal:
        raise HTTPException(404, "Goal not found")
    items = db.query(CompanyWorkItem).filter_by(goal_id=goal.id).order_by(
        CompanyWorkItem.id.desc()
    ).limit(25).all()
    return {
        "id": goal.id,
        "title": goal.title,
        "status": goal.status,
        "blocker": (goal.meta or {}).get("blocker"),
        "current_role": goal.current_role,
        "workflow": (goal.meta or {}).get("workflow", "legacy"),
        "acceptance": goal.acceptance,
        "reports": [
            {
                "id": item.id, "role": item.role, "status": item.status,
                "report": (item.result or {}).get("stdout") or "",
                "error": (item.result or {}).get("error"),
                "revision": ((item.result or {}).get("artifacts") or {}).get("revision"),
                "checks": ((item.result or {}).get("artifacts") or {}).get("checks"),
            }
            for item in reversed(items)
        ],
    }


@router.post("/goals/{goal_id}/retry")
def retry_goal(goal_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    goal = db.get(CompanyGoal, goal_id)
    if not goal:
        raise HTTPException(404, "Goal not found")
    if goal.status != "blocked":
        raise HTTPException(409, "Only blocked goals can be retried")
    meta = dict(goal.meta or {})
    meta.pop("failures", None)
    meta.pop("blocker", None)
    updated = db.query(CompanyGoal).filter_by(id=goal.id, status="blocked").update(
        {"meta": meta, "status": "active", "updated_at": utcnow()}, synchronize_session=False
    )
    if not updated:
        raise HTTPException(409, "Goal already retried")
    db.commit()
    return {"id": goal_id, "status": "active"}


@router.post("/oss/import")
def oss_import(body: OssImportIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    return import_github_repo(db, url=body.url, product_id=body.product_id, name=body.name)


@router.get("/oss")
def list_oss(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.query(OssPackage).order_by(OssPackage.id.desc()).limit(100).all()
    return [
        {
            "id": o.id,
            "name": o.name,
            "source_url": o.source_url,
            "local_path": o.local_path,
            "license_spdx": o.license_spdx,
            "product_id": o.product_id,
        }
        for o in rows
    ]


@router.post("/tick")
def company_tick(db: Session = Depends(get_db)) -> dict[str, Any]:
    orch = Orchestrator(db)
    return CompanyOrchestrator(db).tick(bridge_online=orch.bridge_online())
