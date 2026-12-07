"""Phase 5 living system API."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth import require_api_token
from ..db import get_db
from ..services.living_system import LivingSystem
from ..services.orchestrator import Orchestrator
from ..services.watchdog import Watchdog

router = APIRouter(prefix="/api/living", tags=["living"])


@router.get("/status", dependencies=[Depends(require_api_token)])
def living_status(db: Session = Depends(get_db)) -> dict:
    return LivingSystem(db).status()


@router.post("/tick", dependencies=[Depends(require_api_token)])
def living_tick(db: Session = Depends(get_db)) -> dict:
    orch = Orchestrator(db)
    return LivingSystem(db).tick(bridge_online=orch.bridge_online())


@router.post("/watchdog", dependencies=[Depends(require_api_token)])
def watchdog_tick(db: Session = Depends(get_db)) -> dict:
    return Watchdog(db).tick()
