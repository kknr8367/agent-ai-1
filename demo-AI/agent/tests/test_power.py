"""POWER MODE API smoke."""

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
    monkeypatch.setenv("POWER_MODE", "true")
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


def test_power_status_and_burst(client: TestClient):
    headers = {"Authorization": "Bearer test-api"}
    st = client.get("/api/power/status", headers=headers)
    assert st.status_code == 200
    body = st.json()
    assert body["power_mode"] is True
    assert body["parallel_goals"] >= 1

    burst = client.post("/api/power/burst", headers=headers)
    assert burst.status_code == 200
    assert "mission" in burst.json() or "company" in burst.json()
