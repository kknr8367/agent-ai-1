"""Pluggable AI agent registry — Claude Code primary; adopt others when needed."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


def registry_path() -> Path:
    return Path(__file__).resolve().parents[2] / "missions" / "ai-company" / "agents_registry.yaml"


@lru_cache
def load_registry() -> dict[str, Any]:
    path = registry_path()
    if not path.exists():
        return {"version": 1, "primary": "claude_code_local", "agents": []}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def list_agents() -> list[dict[str, Any]]:
    return list(load_registry().get("agents") or [])


def primary_agent() -> dict[str, Any] | None:
    reg = load_registry()
    pid = reg.get("primary")
    for a in reg.get("agents") or []:
        if a.get("id") == pid:
            return a
    return None


def adopt_candidate(need: str) -> dict[str, Any] | None:
    """Pick first available (non-primary) agent matching adopt_when keyword loosely."""
    need_l = (need or "").lower()
    for a in list_agents():
        if a.get("status") != "available":
            continue
        when = str(a.get("adopt_when") or "").lower()
        if need_l and any(tok in when for tok in need_l.split() if len(tok) > 3):
            return a
    return None


def registry_overview() -> dict[str, Any]:
    reg = load_registry()
    from ..config import get_settings

    primary = "openrouter_hybrid" if get_settings().openrouter_enabled else reg.get("primary")
    return {
        "primary": primary,
        "adoption_policy": reg.get("adoption_policy") or [],
        "agents": list_agents(),
        "self_upgrade": {
            "enabled": False,
            "note": "OpenRouter can provide reasoning across model vendors; repository changes still require the restricted Claude Code worker.",
        },
    }
