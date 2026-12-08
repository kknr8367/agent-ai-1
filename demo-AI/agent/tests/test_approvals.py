"""Human approval gate API — list, approve, reject."""

from __future__ import annotations

import logging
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


HEADERS = {"Authorization": "Bearer test-api"}


def _create(client: TestClient, kind: str, title: str) -> int:
    r = client.post("/api/approvals", headers=HEADERS, json={"kind": kind, "title": title})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_pending_list_then_approve(client: TestClient):
    aid = _create(client, "deploy_prod", "Deploy CloudOps to production")

    pending = client.get("/api/approvals", headers=HEADERS).json()
    assert any(a["id"] == aid and a["status"] == "pending" for a in pending)

    decided = client.post(
        f"/api/approvals/{aid}/decide",
        headers=HEADERS,
        json={"approved": True, "decided_by": "release-manager", "note": "reviewed"},
    )
    assert decided.status_code == 200
    body = decided.json()
    assert body["status"] == "approved"
    assert body["decided_by"] == "legacy-token"

    # No longer in the pending list.
    pending_after = client.get("/api/approvals", headers=HEADERS).json()
    assert all(a["id"] != aid for a in pending_after)


def test_reject_records_rejection(client: TestClient):
    aid = _create(client, "secrets", "Rotate production secret")
    decided = client.post(
        f"/api/approvals/{aid}/decide",
        headers=HEADERS,
        json={"approved": False, "decided_by": "operator"},
    )
    assert decided.status_code == 200
    assert decided.json()["status"] == "rejected"

    rejected = client.get("/api/approvals?status=rejected", headers=HEADERS).json()
    assert any(a["id"] == aid for a in rejected)


def test_decide_missing_is_404(client: TestClient):
    r = client.post(
        "/api/approvals/999999/decide",
        headers=HEADERS,
        json={"approved": True, "decided_by": "operator"},
    )
    assert r.status_code == 404


def test_approvals_require_auth(client: TestClient):
    assert client.get("/api/approvals").status_code == 401


def test_secret_entry_is_stored_out_of_band_and_never_leaks(
    client: TestClient, caplog: pytest.LogCaptureFixture
):
    from app.services import secrets_store

    aid = _create(client, "secrets", "Provide production DB password")
    secret_value = "sup3r-s3cret-ROTATED-value-9f2c"

    with caplog.at_level(logging.DEBUG):
        decided = client.post(
            f"/api/approvals/{aid}/decide",
            headers=HEADERS,
            json={
                "approved": True,
                "decided_by": "release-manager",
                "secret_name": "PROD_DB_PASSWORD",
                "secret_value": secret_value,
            },
        )
    assert decided.status_code == 200, decided.text
    body = decided.json()

    # The decision succeeded and the approval carries only a redacted reference.
    assert body["status"] == "approved"
    assert secret_value not in body["details"]
    assert "PROD_DB_PASSWORD" in body["details"]
    assert "ref:" in body["details"] and "sha256:" not in body["details"]

    # The value must not come back through ANY approvals read.
    for row in client.get("/api/approvals?status=approved", headers=HEADERS).json():
        assert secret_value not in str(row)

    # It must not have been logged (audit log, uvicorn, anything).
    assert secret_value not in caplog.text

    # But the agent can retrieve it out-of-band from the local store.
    assert secrets_store.get_secret("PROD_DB_PASSWORD") == secret_value
    ref = secrets_store.secret_ref("PROD_DB_PASSWORD")
    assert ref is not None and "value" not in ref and ref["length"] == len(secret_value)
    assert secret_value not in secrets_store._store_file().read_text()


def test_legacy_approval_secret_migrates_on_first_read(client):
    import json
    from app.services import secrets_store

    path = secrets_store._store_file()
    path.write_text(json.dumps({"OLD": {"name": "OLD", "value": "pre-upgrade-secret"}}))
    assert secrets_store.get_secret("OLD") == "pre-upgrade-secret"
    assert "pre-upgrade-secret" not in path.read_text()
    assert secrets_store.get_secret("OLD") == "pre-upgrade-secret"


def test_rejecting_a_secret_gate_stores_nothing(client: TestClient):
    from app.services import secrets_store

    aid = _create(client, "secrets", "Provide an API key")
    client.post(
        f"/api/approvals/{aid}/decide",
        headers=HEADERS,
        json={"approved": False, "decided_by": "operator", "secret_name": "X", "secret_value": "y"},
    )
    assert secrets_store.get_secret("X") is None


def test_low_risk_autopilot_clears_general_but_not_high_stakes(client: TestClient, monkeypatch):
    from app.config import get_settings

    # Opt into low-risk autopilot (without full unattended mode).
    monkeypatch.setattr(get_settings(), "auto_approve_low_risk", True)

    general = _create(client, "general", "Routine: refresh a cache key")
    secret = _create(client, "secrets", "Rotate production secret")
    prod = _create(client, "deploy_prod", "Deploy to production")

    # A legacy mission tick runs the auto-approver.
    assert client.post("/api/mission/tick", headers=HEADERS).status_code == 200

    statuses = {a["id"]: a["status"] for a in client.get("/api/approvals?status=approved", headers=HEADERS).json()}
    pending = {a["id"] for a in client.get("/api/approvals", headers=HEADERS).json()}

    assert statuses.get(general) == "approved"      # low-risk cleared automatically
    assert secret in pending                         # high-stakes still waits for a human
    assert prod in pending
