"""Pluggable AI agent registry APIs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..auth import require_api_token
from ..services.agent_registry import adopt_candidate, registry_overview

router = APIRouter(prefix="/api/agents", tags=["agents"], dependencies=[Depends(require_api_token)])


class AdoptIn(BaseModel):
    need: str = "parallel coding"


@router.get("/registry")
def registry() -> dict[str, Any]:
    return registry_overview()


@router.post("/adopt/recommend")
def recommend(body: AdoptIn) -> dict[str, Any]:
    candidate = adopt_candidate(body.need)
    return {
        "need": body.need,
        "recommended": candidate,
        "note": "Claude Code remains primary until agent_adopter promotes a plugin",
    }
