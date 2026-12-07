"""Phase 5 living system unit smoke."""

from __future__ import annotations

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
    monkeypatch.setenv("LIVING_SYSTEM_ENABLED", "true")
    (tmp_path / "product").mkdir()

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


def test_living_status(client: TestClient):
    headers = {"Authorization": "Bearer test-api"}
    r = client.get("/api/living/status", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["living_enabled"] is True
    assert "modules_known" in body
    assert len(body["modules_known"]) >= 1


def test_living_tick_starts_cycle_without_bridge(client: TestClient):
    headers = {"Authorization": "Bearer test-api"}
    r = client.post("/api/living/tick", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body.get("acted") in (True, False)
    # status should show research or idle after tick
    st = client.get("/api/living/status", headers=headers).json()
    assert st["phase"] in ("idle", "research", "implement_slice", "verify", "heal", "rolling_restart", "promote")
