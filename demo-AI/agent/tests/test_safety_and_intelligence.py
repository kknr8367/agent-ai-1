"""Phase 0 safety hardening + CodeGraph-backed code intelligence."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings, get_settings
from app.executors.claude_code_local import DEFAULT_CLAUDE_ARGS
from app.models import TaskPhase
from app.policies.engine import ALWAYS_HUMAN_KINDS, PolicyEngine, get_policy_engine
from app.services.code_intelligence import codegraph_available, index_codebase
from app.state_machine import plan_transition


# --------------------------------------------------------------------------- safety

def test_secure_defaults(monkeypatch: pytest.MonkeyPatch):
    # Clear any ambient opt-in so we test the shipped defaults.
    monkeypatch.delenv("UNATTENDED_MODE", raising=False)
    monkeypatch.delenv("AUTO_APPROVE", raising=False)
    s = Settings(_env_file=None)
    assert s.unattended_mode is False
    assert s.auto_approve is False


def test_executor_never_skips_permissions_by_default():
    assert "--dangerously-skip-permissions" not in DEFAULT_CLAUDE_ARGS
    assert "--strict-mcp-config" in DEFAULT_CLAUDE_ARGS
    assert "mcp__*" in DEFAULT_CLAUDE_ARGS  # MCP disabled by default


def test_spend_cap_always_blocks_even_unattended():
    eng = PolicyEngine({"spend": {"daily_cap_usd": 100.0}})
    v = eng.check_spend(current_usd=250.0)
    assert v is not None and v.code == "spend_cap"
    assert v.requires_approval is True


def test_high_stakes_kinds_always_need_a_human(monkeypatch: pytest.MonkeyPatch):
    # Even if someone force-enables unattended auto-approve...
    monkeypatch.setenv("UNATTENDED_MODE", "true")
    monkeypatch.setenv("AUTO_APPROVE", "true")
    get_settings.cache_clear()
    try:
        eng = PolicyEngine({"require_human_approval": []})
        for kind in ("secrets", "iam", "deploy_prod", "dangerous_command", "spend_override"):
            assert eng.requires_human_for(kind) is True, kind
        assert set(ALWAYS_HUMAN_KINDS) == {
            "secrets", "iam", "deploy_prod", "dangerous_command", "spend_override",
        }
        # ...a benign kind is still auto-approved under opt-in autonomy.
        assert eng.requires_human_for("general") is False
    finally:
        get_settings.cache_clear()


def test_auto_approvable_only_low_risk():
    # Policy mirrors the shipped safety.yaml require_human_approval list.
    eng = PolicyEngine({"require_human_approval": ["secrets", "iam", "deploy_prod", "spend_override", "dangerous_command"]})
    # High-stakes and spend overrides never auto-approve.
    for kind in ("secrets", "iam", "deploy_prod", "dangerous_command", "spend_override"):
        assert eng.auto_approvable(kind) is False, kind
    # Only routine/general gates may be cleared automatically.
    assert eng.auto_approvable("general") is True


def test_removed_unsupervised_override_cannot_remove_gate(monkeypatch: pytest.MonkeyPatch):
    # Old deployments may still carry this variable. It is intentionally ignored.
    monkeypatch.setenv("ALLOW_UNSUPERVISED_PRODUCTION", "true")
    get_settings.cache_clear()
    try:
        eng = PolicyEngine({"require_human_approval": ["secrets", "iam", "deploy_prod", "spend_override"]})
        for kind in ("secrets", "iam", "deploy_prod"):
            assert eng.auto_approvable(kind) is False, kind
            assert eng.requires_human_for(kind) is True, kind
    finally:
        get_settings.cache_clear()


def test_gate_holds_when_opt_in_absent(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ALLOW_UNSUPERVISED_PRODUCTION", raising=False)
    get_settings.cache_clear()
    try:
        eng = PolicyEngine({"require_human_approval": ["secrets", "iam", "deploy_prod"]})
        assert eng.auto_approvable("deploy_prod") is False
        assert eng.requires_human_for("deploy_prod") is True
    finally:
        get_settings.cache_clear()


def test_unattended_pipeline_still_stops_at_production_boundary():
    transition = plan_transition(TaskPhase.deploy_staging, success=True, unattended=True)
    assert transition is not None
    assert transition.to_phase == TaskPhase.await_human_prod
    assert transition.requires_approval is True


def test_shipped_policy_is_secure():
    eng = get_policy_engine.__wrapped__()  # bypass cache; read the real safety.yaml
    assert eng.policy["git"]["require_pull_request"] is True
    assert eng.policy["git"]["allow_push_to_main"] is False
    assert eng.policy["auto_approve"]["enabled"] is False
    assert eng.policy["require_human_approval"]  # non-empty
    assert eng.policy["deploy"]["production_requires_approval"] is True
    assert eng.policy["deploy"]["staging_allowed_without_approval"] is False
    assert eng.staging_auto_deploy_allowed() is False


# ------------------------------------------------------------------ code intelligence

def test_index_codebase_builds_real_inventory(tmp_path: Path):
    (tmp_path / "README.md").write_text("# Demo product\nHello.", encoding="utf-8")
    (tmp_path / "service").mkdir()
    (tmp_path / "service" / "main.py").write_text("print('x')\n", encoding="utf-8")
    (tmp_path / "service" / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "app.tsx").write_text("export const A = 1\n", encoding="utf-8")
    (tmp_path / "web" / "package.json").write_text("{}", encoding="utf-8")
    # Noise that must be pruned, not counted.
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "junk.js").write_text("x\n", encoding="utf-8")

    meta = index_codebase(tmp_path)

    # Legacy shape preserved.
    assert set(meta) >= {"top_dirs", "readme_excerpt", "file_count_est"}
    assert "service" in meta["top_dirs"] and "web" in meta["top_dirs"]
    assert "Demo product" in meta["readme_excerpt"]

    # Enriched intelligence.
    assert meta["languages"].get("Python") == 1
    assert meta["languages"].get("TypeScript") == 1
    assert "requirements.txt" in meta["manifests"]
    assert "package.json" in meta["manifests"]
    assert meta["repo_count"] >= 2  # service/ and web/ each hold a manifest
    assert "node_modules" not in {m["name"] for m in meta["modules"]}
    assert meta["codegraph"]["indexed"] is False


def test_codegraph_detection(tmp_path: Path):
    assert codegraph_available(tmp_path) is False
    (tmp_path / ".codegraph").mkdir()
    assert codegraph_available(tmp_path) is True
    meta = index_codebase(tmp_path)
    assert meta["codegraph"]["indexed"] is True
    assert "codegraph explore" in meta["codegraph"]["note"]
