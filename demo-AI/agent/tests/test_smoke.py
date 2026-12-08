"""Unit smoke: health, seed, checkpoint, policy."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LOGS_DIR", str(tmp_path / "data" / "logs"))
    monkeypatch.setenv("ENABLE_SCHEDULER", "false")
    monkeypatch.setenv("API_TOKEN", "test-api")
    monkeypatch.setenv("BRIDGE_TOKEN", "test-bridge")
    monkeypatch.setenv("WORKSPACE_PATH", str(tmp_path / "product"))
    (tmp_path / "product").mkdir()

    # Reset cached settings / engine
    from app.config import get_settings
    from app.db import Base, create_db_engine
    from app import db as dbmod
    from app.policies.engine import get_policy_engine

    get_settings.cache_clear()
    get_policy_engine.cache_clear()

    engine = create_db_engine(f"sqlite:///{db_path}")
    dbmod.engine = engine
    dbmod.SessionLocal.configure(bind=engine)
    Base.metadata.create_all(bind=engine)

    from app.main import app

    with TestClient(app) as c:
        yield c

    get_settings.cache_clear()
    get_policy_engine.cache_clear()


def test_health(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "bridge_online" in body
    assert body["brain"] == "claude_code_local"
    assert body["anthropic_api_disabled"] is True
    assert body["executor_mode"] == "claude_code_local"
    # Secure by default: autonomy is opt-in, not the shipped default.
    assert body["unattended_mode"] is False
    assert body["auto_approve"] is False


def test_provider_status_keeps_operator_and_model_credentials_separate(client: TestClient):
    response = client.get("/api/providers", headers={"Authorization": "Bearer test-api"})
    assert response.status_code == 200
    body = response.json()
    assert body["operator_auth_separate"] is True
    assert body["openrouter"]["configured"] is False
    assert "api_key" not in str(body).lower()


def test_seed_and_checkpoint(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    headers = {"Authorization": "Bearer test-api"}
    r = client.post("/api/mission/seed", headers=headers)
    assert r.status_code == 200
    job = r.json()
    assert job["mission"] == "cloudops-platform"

    tasks = client.get("/api/tasks", headers=headers).json()
    assert len(tasks) >= 1
    task_id = tasks[0]["id"]

    # Manual tick may pause if bridge offline — still OK
    tick = client.post("/api/mission/tick", headers=headers)
    assert tick.status_code == 200

    # Force a checkpoint via second tick / task fetch
    task = client.get(f"/api/tasks/{task_id}", headers=headers).json()
    assert task["id"] == task_id

    # Policy engine blocks force push
    from app.policies import get_policy_engine

    get_policy_engine.cache_clear()
    eng = get_policy_engine()
    v = eng.check_shell("git push --force origin main")
    assert v is not None
    assert v.requires_approval


def test_bridge_heartbeat_and_packet(client: TestClient):
    headers = {"Authorization": "Bearer test-bridge"}
    r = client.post(
        "/api/bridge/heartbeat",
        headers=headers,
        json={"client_id": "test-laptop", "hostname": "test", "meta": {"claude_present": True}},
    )
    assert r.status_code == 200

    health = client.get("/health").json()
    assert health["bridge_online"] is True
