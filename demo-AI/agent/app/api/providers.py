"""Redacted model-provider status and bounded connectivity checks."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import require_api_token
from ..config import get_settings
from ..db import get_db
from ..executors.openrouter import OpenRouterExecutor, openrouter_configured
from ..services.orchestrator import Orchestrator, _run_async

router = APIRouter(prefix="/api/providers", tags=["providers"], dependencies=[Depends(require_api_token)])


@router.get("")
def status() -> dict:
    settings = get_settings()
    return {
        "openrouter": {
            "enabled": settings.openrouter_enabled,
            "configured": openrouter_configured(),
            "model": settings.openrouter_model,
            "fallbacks": [m.strip() for m in settings.openrouter_fallback_models.split(",") if m.strip()],
            "role": "reasoning",
        },
        "claude_code": {"enabled": True, "role": "repository_tools"},
        "operator_auth_separate": True,
    }


@router.post("/openrouter/test")
def test_openrouter(db: Session = Depends(get_db)) -> dict:
    result = _run_async(OpenRouterExecutor().run(
        "Connectivity test. Reply with exactly OPENROUTER_OK and nothing else.",
        cwd=".",
        task_id=0,
        meta={"max_tokens": 24},
    ))
    if not result.success:
        raise HTTPException(503, result.error)
    if result.cost_usd:
        Orchestrator(db).record_spend(result.cost_usd, None, "openrouter:connectivity_test")
    return {
        "ok": "OPENROUTER_OK" in result.output.upper(),
        "provider": "openrouter",
        "model": result.artifacts.get("model"),
        "usage": {
            "prompt_tokens": result.artifacts.get("prompt_tokens", 0),
            "completion_tokens": result.artifacts.get("completion_tokens", 0),
        },
    }
