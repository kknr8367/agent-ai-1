"""POWER MODE control APIs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth import require_api_token
from ..db import get_db
from ..services.power_engine import PowerEngine, burst_parallel_isolated

router = APIRouter(prefix="/api/power", tags=["power"], dependencies=[Depends(require_api_token)])


@router.get("/status")
def power_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    return PowerEngine(db).status()


@router.post("/burst")
def power_burst(db: Session = Depends(get_db)) -> dict[str, Any]:
    return PowerEngine(db).burst()


@router.post("/burst-parallel")
def power_burst_parallel() -> dict[str, Any]:
    return burst_parallel_isolated()
