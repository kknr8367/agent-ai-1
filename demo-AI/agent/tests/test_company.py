"""AI Company ingest + overview smoke."""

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
    monkeypatch.setenv("COMPANY_ENABLED", "true")
    monkeypatch.setenv("POWER_PARALLEL_GOALS", "1")
    (tmp_path / "product").mkdir()
    (tmp_path / "product" / "README.md").write_text("# Demo product\n", encoding="utf-8")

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


def test_org_and_ingest(client: TestClient, tmp_path: Path):
    headers = {"Authorization": "Bearer test-api"}
    from app.services.company_org import load_org

    load_org.cache_clear()
    org = client.get("/api/company/org", headers=headers)
    assert org.status_code == 200
    role_ids = [r["id"] for r in org.json()["roles"]]
    assert "ceo" in role_ids
    assert "client_success" in role_ids
    assert "sales" in role_ids
    assert "research" in role_ids
    assert "agent_adopter" in role_ids

    r = client.post(
        "/api/company/products/ingest",
        headers=headers,
        json={
            "name": "Demo App",
            "root_path": str(tmp_path / "product"),
            "vision": "Ship production quality continuously",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["slug"] == "demo-app"

    ov = client.get("/api/company/overview", headers=headers)
    assert ov.status_code == 200
    assert len(ov.json()["products"]) >= 1
    assert len(ov.json()["goals"]) >= 1
    # Code intelligence is surfaced per product.
    code = ov.json()["products"][0]["code"]
    assert set(code) >= {"languages", "manifests", "repo_count", "codegraph"}
    assert code["codegraph"] is False  # no .codegraph/ index in the fixture

    # Dashboard surfaces daily spend vs cap for the UI.
    dash = client.get("/api/company/dashboard", headers=headers)
    assert dash.status_code == 200
    spend = dash.json()["spend"]
    assert spend["today_usd"] == 0.0
    assert spend["cap_usd"] > 0

    tick = client.post("/api/company/tick", headers=headers)
    assert tick.status_code == 200
    assert "reason" in tick.json()

    agents = client.get("/api/agents/registry", headers=headers)
    assert agents.status_code == 200
    assert agents.json()["primary"] == "claude_code_local"
    assert any(a["id"] == "claude_code_local" for a in agents.json()["agents"])


OPERATOR = {"Authorization": "Bearer test-api"}
BRIDGE = {"Authorization": "Bearer test-bridge"}


def register_goal(client: TestClient, workflow: str) -> int:
    product = client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Demo App"}).json()
    goal = client.post("/api/company/goals", headers=OPERATOR, json={
        "product_id": product["id"], "title": f"Test {workflow}", "priority": 1,
        "workflow": workflow, "acceptance": ["Return actual evidence"],
    })
    assert goal.status_code == 200
    return goal.json()["id"]


def heartbeat(client: TestClient, **meta):
    assert client.post("/api/bridge/heartbeat", headers=BRIDGE, json={
        "client_id": "windows-test", "meta": {"claude_present": True, **meta},
    }).is_success


def claim(client: TestClient, protocol: int = 2, qa: bool = True):
    return client.get("/api/bridge/work", params={"protocol": protocol, "client_id": "windows-test", "qa": qa},
                      headers=BRIDGE).json()["packet"]


def complete(client: TestClient, packet: dict, stdout: str, **artifacts):
    return client.post("/api/bridge/work/result", headers={**BRIDGE, "X-Work-Lease": packet["lease"]},
                       json={"packet_id": packet["id"], "success": True, "stdout": stdout, "artifacts": artifacts})


def test_finite_onboarding_with_evidence_and_stale_result_rejection(client: TestClient):
    goal_id = register_goal(client, "onboarding")
    assert client.get("/api/company/overview", headers=BRIDGE).status_code == 403
    client.post("/api/company/tick", headers=OPERATOR)
    assert not client.get(f"/api/company/goals/{goal_id}", headers=OPERATOR).json()["reports"]
    heartbeat(client)
    client.post("/api/company/tick", headers=OPERATOR)
    assert claim(client, protocol=1) is None
    packet = claim(client)
    assert packet["payload"]["mode"] == "report"
    assert packet["payload"]["phase"] == "client_success"
    assert "Return actual evidence" in packet["payload"]["prompt"]
    assert client.post("/api/bridge/renew", headers=BRIDGE, json={packet["id"]: packet["lease"]}).is_success
    log_path = f"/api/bridge/work/{packet['id']}/logs"
    logs = client.post(log_path, headers={**BRIDGE, "X-Work-Lease": packet["lease"]}, json=[
        {"line": "read repo"}, {"line": "wrote onboarding brief"},
    ])
    assert logs.json()["lines"] == 2
    assert [entry["line"] for entry in client.get(log_path, headers=OPERATOR).json()["logs"]] == [
        "read repo", "wrote onboarding brief",
    ]
    assert complete(client, {**packet, "lease": "other-lease"}, "Wrong result").status_code == 409
    assert complete(client, packet, "Onboarding plan and IAM verification checklist").is_success
    client.post("/api/company/tick", headers=OPERATOR)
    report = client.get(f"/api/company/goals/{goal_id}", headers=OPERATOR).json()
    assert report["status"] == "done"
    assert report["reports"][0]["report"] == "Onboarding plan and IAM verification checklist"
    assert complete(client, packet, "Duplicate delivery").is_success
    client.post("/api/company/tick", headers=OPERATOR)
    assert client.get(f"/api/company/goals/{goal_id}", headers=OPERATOR).json() == report


def test_delivery_qa_is_pinned_and_failed_check_returns_to_development(client: TestClient):
    goal_id = register_goal(client, "delivery")
    heartbeat(client)
    for role, mode, evidence in (
        ("tech_lead", "report", "One slice and acceptance criteria"),
        ("senior_dev", "write", "Implemented slice."),
        ("qa", "verify", "VERDICT: FAIL\nTest failed."),
    ):
        client.post("/api/company/tick", headers=OPERATOR)
        packet = claim(client)
        assert packet["payload"]["phase"] == role
        assert packet["payload"]["mode"] == mode
        if role == "qa":
            assert packet["payload"]["revision"] == "a" * 40
        artifacts = {"git_publish": {"published": True}, "revision": "a" * 40} if role == "senior_dev" else {}
        assert complete(client, packet, evidence, **artifacts).is_success
    client.post("/api/company/tick", headers=OPERATOR)
    report = client.get(f"/api/company/goals/{goal_id}", headers=OPERATOR).json()
    assert report["status"] == "active"
    assert report["reports"][-2]["status"] == "failed"
    next_packet = claim(client)
    assert next_packet["payload"]["phase"] == "senior_dev"
    assert "Test failed." in next_packet["payload"]["prompt"]


def test_dry_run_never_claims_completion_and_can_be_retried(client: TestClient):
    goal_id = register_goal(client, "onboarding")
    heartbeat(client)
    client.post("/api/company/tick", headers=OPERATOR)
    assert complete(client, claim(client), "dry-run output", dry_run=True).is_success
    client.post("/api/company/tick", headers=OPERATOR)
    url = f"/api/company/goals/{goal_id}"
    assert client.get(url, headers=OPERATOR).json()["status"] == "blocked"
    assert client.post(f"{url}/retry", headers=OPERATOR).json()["status"] == "active"
    assert client.post(f"{url}/retry", headers=OPERATOR).status_code == 409


@pytest.mark.parametrize("approved", [True, False])
def test_agent_asks_for_human_approval_in_ui_and_resumes_with_decision(client: TestClient, approved):
    from app.db import SessionLocal
    from app.models import CompanyGoal

    goal_id = register_goal(client, "onboarding")
    with SessionLocal() as db:  # isolate from the goals seeded at product registration
        db.query(CompanyGoal).filter(CompanyGoal.id != goal_id).update({"status": "done"})
        db.commit()
    goal_url = f"/api/company/goals/{goal_id}"
    heartbeat(client)
    client.post("/api/company/tick", headers=OPERATOR)
    packet = claim(client)
    assert "APPROVAL_REQUIRED:" in packet["payload"]["prompt"]
    request_line = "APPROVAL_REQUIRED: secrets: Provide the read-only staging API key"
    assert complete(client, packet, f"{request_line}\nOnboarding checks need it.").is_success
    client.post("/api/company/tick", headers=OPERATOR)
    assert client.get(goal_url, headers=OPERATOR).json()["status"] == "awaiting_approval"
    request = next(a for a in client.get("/api/approvals", headers=OPERATOR).json()
                   if "read-only staging API key" in a["title"])
    assert request["kind"] == "secrets"

    client.post("/api/company/tick", headers=OPERATOR)
    assert claim(client) is None  # parked until a human decides
    decision = {"approved": approved, "note": "Stored as STAGING_READONLY_KEY"}
    assert client.post(f"/api/approvals/{request['id']}/decide", headers=OPERATOR, json=decision).is_success
    client.post("/api/company/tick", headers=OPERATOR)
    goal = client.get(goal_url, headers=OPERATOR).json()
    if approved:
        resumed = claim(client)
        assert resumed["payload"]["phase"] == packet["payload"]["phase"]
        assert "## Human decision" in resumed["payload"]["prompt"]
        assert "Stored as STAGING_READONLY_KEY" in resumed["payload"]["prompt"]
    else:
        assert goal["status"] == "blocked" and goal["blocker"].startswith("Rejected by")
        assert claim(client) is None


def test_spend_cap_pauses_company_work_until_a_human_approves_override(client: TestClient):
    from datetime import datetime, timezone
    from app.db import SessionLocal
    from app.models import SpendLedger

    register_goal(client, "onboarding")
    heartbeat(client)
    with SessionLocal() as db:
        db.add(SpendLedger(day=datetime.now(timezone.utc).strftime("%Y-%m-%d"), amount_usd=10_000, note="test"))
        db.commit()
    overrides = lambda: [a for a in client.get("/api/approvals", headers=OPERATOR).json()
                         if a["kind"] == "spend_override"]
    assert "spend" in client.post("/api/company/tick", headers=OPERATOR).json()["reason"].lower()
    client.post("/api/company/tick", headers=OPERATOR)
    assert claim(client) is None
    assert len(overrides()) == 1  # one request, not one per tick
    override = overrides()[0]["id"]
    assert client.post(f"/api/approvals/{override}/decide", headers=OPERATOR, json={"approved": True}).is_success
    client.post("/api/company/tick", headers=OPERATOR)
    assert claim(client) is not None


def test_quality_requires_actual_signed_in_worker_evidence_on_exact_revision(client: TestClient):
    from app.services.company_workflows import QUALITY_CHECKS

    product = client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Cloud QA"}).json()
    request = {"product_id": product["id"], "title": "Pinned checks", "priority": 1, "workflow": "quality"}
    assert client.post("/api/company/goals", headers=OPERATOR, json=request).status_code == 422
    revision = "a" * 40
    created = client.post("/api/company/goals", headers=OPERATOR, json={**request, "revision": revision})
    goal = created.json()["id"]
    heartbeat(client)
    client.post("/api/company/tick", headers=OPERATOR)
    assert claim(client, qa=False) is None
    packet = claim(client)
    assert packet["payload"]["mode"] == "checks" and packet["payload"]["revision"] == revision
    assert complete(client, packet, "VERDICT: PASS", revision=revision).is_success
    client.post("/api/company/tick", headers=OPERATOR)
    assert client.get(f"/api/company/goals/{goal}", headers=OPERATOR).json()["reports"][0]["status"] == "failed"
    proof = [{"id": name, "exit_code": 0, "seconds": 1} for name in sorted(QUALITY_CHECKS)]
    assert complete(client, claim(client), "Observed checks", revision=revision, checks=proof).is_success
    client.post("/api/company/tick", headers=OPERATOR)
    packet = claim(client)
    assert packet["payload"]["phase"] == "qc" and packet["payload"]["revision"] == revision
    assert complete(client, packet, "Quality evidence reviewed", revision=revision).is_success
    client.post("/api/company/tick", headers=OPERATOR)
    assert client.get(f"/api/company/goals/{goal}", headers=OPERATOR).json()["status"] == "done"


def test_release_queue_is_exclusive_and_runner_lease_is_private(client: TestClient, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "ops_release_runner_token", "only-on-vm")
    runner = {"Authorization": "Bearer only-on-vm"}
    path = "/api/operations/release"
    options = {"environment": "staging", "mode": "promote", "revision": "b" * 40}
    assert client.post(path, headers=BRIDGE, json=options).status_code == 403
    assert client.post(path, headers=OPERATOR, json={**options, "environment": "prod"}).status_code == 403
    response = client.post(path, headers=OPERATOR, json=options)
    assert response.status_code == 202
    run_id = response.json()["id"]
    assert client.post(path, headers=OPERATOR, json=options).status_code == 409
    claim_path = f"/api/release-runner/{run_id}/claim"
    assert client.post(claim_path, headers=OPERATOR).status_code == 401
    lease = client.post(claim_path, headers=runner).json()["lease"]
    assert lease not in client.get("/api/operations/overview", headers=OPERATOR).text
    assert client.post(claim_path, headers=runner).status_code == 409
    assert client.post(f"{path}/{run_id}/cancel", headers=OPERATOR).status_code == 409
    finish = f"/api/release-runner/{run_id}/finish"
    assert client.post(finish, headers=runner, json={"lease": "wrong-lease" * 3, "success": False}).status_code == 409
    assert client.post(finish, headers=runner, json={"lease": lease, "success": True}).status_code == 422
    assert client.post(finish, headers=runner, json={
        "lease": lease, "success": True, "release_id": "co-2612070100-badd00",
    }).json()["state"] == "completed"
    result = client.get("/api/operations/overview", headers=OPERATOR).json()["runs"][0]
    assert result["evidence"]["cloud_run_state"] == "promoted"
    next_id = client.post(path, headers=OPERATOR, json=options).json()["id"]
    assert client.post(f"{path}/{next_id}/cancel", headers=OPERATOR).json()["state"] == "cancelled"


def test_manual_evidence_cannot_be_forged_as_automation_or_target_a_url(client: TestClient):
    product = client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Website"}).json()
    body = {"product_id": product["id"], "check": "navigation", "revision": "a" * 40,
            "verdict": "blocked", "notes": "Staging did not respond for this revision."}
    assert client.post("/api/operations/manual", json=body).status_code == 401
    saved = client.post("/api/operations/manual", headers=OPERATOR, json=body)
    assert saved.status_code == 201 and saved.json()["evidence"]["source"] == "operator"
    assert client.post("/api/operations/load", headers=OPERATOR, json={
        "profile": "smoke", "url": "https://example.invalid",
    }).status_code == 422


def test_market_watch_queues_at_most_one_read_only_pipeline(client: TestClient):
    from app.db import SessionLocal
    from app.models import CompanyGoal
    from app.services.company_workflows import MODES, WORKFLOWS
    from app.services.upgrade_research import schedule_research

    client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Example Website"})
    with SessionLocal() as db:
        assert schedule_research(db, days=7) == 1
        assert schedule_research(db, days=7) == 0
        goal = db.query(CompanyGoal).filter(CompanyGoal.meta["source"].as_string() == "market_watch").one()
        assert all(MODES.get(role, "report") == "report" for role in WORKFLOWS[goal.meta["workflow"]])


@pytest.mark.parametrize("outcome", ["repaired", "exhausted", "wrong_revision"])
def test_autopilot_repairs_only_measured_candidate_failures(client: TestClient, outcome):
    from datetime import timedelta
    from app.db import SessionLocal
    from app.models import CompanyGoal, ProductAutopilot
    from app.services.company_workflows import MAX_FAILURES, QUALITY_CHECKS
    from app.services.product_autopilot import schedule

    product = client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Continuous QA"}).json()
    url = "/api/company/autopilot"
    configure = f"{url}/{product['id']}"
    tick = lambda: client.post("/api/company/tick", headers=OPERATOR).raise_for_status()
    status = lambda: client.get(url, headers=OPERATOR).json()["products"][0]
    assert client.get(url, headers=BRIDGE).status_code == 403
    assert client.post(configure, headers=OPERATOR, json={"enabled": True}).status_code == 422
    options = {"enabled": True, "objective": "Improve verification", "interval_hours": 6}
    assert client.post(configure, headers=OPERATOR, json=options).json()["state"] == "waiting_for_delivery"
    with SessionLocal() as db:
        db.query(CompanyGoal).filter_by(product_id=product["id"]).one().status = "done"
        db.commit()
    heartbeat(client, qa_enabled=True, dry_run=True)
    tick()
    assert status()["state"] == "waiting_for_worker"
    assert status()["last_goal_id"] is None
    heartbeat(client, qa_enabled=True, dry_run=False)
    tick()
    goal = status()["last_goal_id"]
    assert goal is not None
    tick()
    assert status()["last_goal_id"] == goal
    plan = claim(client)
    assert plan["payload"]["phase"] == "tech_lead"
    assert complete(client, plan, "One change within the objective").is_success

    attempts = {"repaired": 2, "exhausted": MAX_FAILURES, "wrong_revision": 1}
    for attempt in range(attempts[outcome]):
        tick()
        candidate = claim(client)
        assert candidate["payload"]["phase"] == "continuous_dev"
        assert "--restricted" in candidate["payload"]["claude_args"]
        assert "--dangerously-skip-permissions" not in candidate["payload"]["claude_args"]
        if attempt:
            assert "Observed backend failure" in candidate["payload"]["prompt"]
        revision = str(attempt + 1) * 40
        assert complete(client, candidate, "Published a candidate", git_publish={"published": True}, revision=revision).is_success
        tick()
        assert claim(client, qa=False) is None
        checks = claim(client)
        assert checks["payload"]["revision"] == revision
        if outcome == "repaired" and attempt == 1:
            passed = [{"id": name, "exit_code": 0} for name in sorted(QUALITY_CHECKS)]
            assert complete(client, checks, "Observed all checks", revision=revision, checks=passed).is_success
        else:
            result = client.post("/api/bridge/work/result", headers={**BRIDGE, "X-Work-Lease": checks["lease"]},
                                 json={"packet_id": checks["id"], "success": False, "stdout": "Observed backend failure",
                                       "artifacts": {"revision": "f" * 40 if outcome == "wrong_revision" else revision,
                                                     "checks": [{"id": "backend", "exit_code": 1}]}})
            assert result.is_success
    if outcome == "repaired":
        for role in ("qc", "devops"):
            tick()
            review = claim(client)
            assert review["payload"]["phase"] == role and review["payload"]["revision"] == revision
            assert complete(client, review, "Reviewed this revision", revision=revision).is_success
        tick()
        assert status()["state"] == "scheduled"
    else:
        tick()
        assert status()["state"] == "needs_recovery"
    with SessionLocal() as db:
        from app.services.worker_status import as_utc
        last_run = as_utc(db.get(ProductAutopilot, product["id"]).last_run_at)
        assert schedule(db, worker_ready=True, now=last_run + timedelta(hours=5)) == []
        assert bool(schedule(db, worker_ready=True, now=last_run + timedelta(hours=6))) is (outcome == "repaired")


def test_expired_leases_are_fenced_and_recovery_is_bounded(client: TestClient, monkeypatch):
    from datetime import timedelta
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import BridgeSession, WorkPacket, utcnow
    from app.services.watchdog import Watchdog

    monkeypatch.setattr(get_settings(), "bridge_packet_recoveries", 1)
    goal = register_goal(client, "onboarding")
    heartbeat(client, qa_enabled=True)
    client.post("/api/company/tick", headers=OPERATOR).raise_for_status()
    packet = claim(client)
    original = packet["lease"]
    for exhausted in (False, True):
        with SessionLocal() as db:
            db.get(WorkPacket, packet["id"]).updated_at = utcnow() - timedelta(days=1)
            db.commit()
        status = client.get("/api/bridge/status", headers=OPERATOR).json()
        assert status["expired_packets"] == 1
        assert client.post("/api/bridge/renew", headers=BRIDGE, json={packet["id"]: packet["lease"]}).json()["renewed"] == []
        assert complete(client, packet, "Stale result").status_code == 409
        assert client.post(f"/api/bridge/work/{packet['id']}/logs", headers={**BRIDGE, "X-Work-Lease": packet["lease"]},
                           json={"line": "late log"}).status_code == 409
        with SessionLocal() as db:
            assert len(Watchdog(db)._reclaim_stale_packets()) == 1
        assert complete(client, packet, "Recovered lease").status_code == 409
        if not exhausted:
            packet = claim(client)
            assert packet["lease"] != original
    client.post("/api/company/tick", headers=OPERATOR).raise_for_status()
    assert client.get(f"/api/company/goals/{goal}", headers=OPERATOR).json()["status"] == "blocked"
    with SessionLocal() as db:
        assert db.get(WorkPacket, packet["id"]).status == "applied"
        db.query(BridgeSession).one().last_heartbeat = utcnow() - timedelta(days=1)
        db.commit()
    status = client.get("/api/bridge/status", headers=OPERATOR).json()
    assert status["sessions"][0]["status"] == "offline"
    assert [event["exhausted"] for event in status["recovery_events"]] == [True, False]


def test_named_operator_roles_and_audit(client: TestClient, monkeypatch, caplog):
    import hashlib
    import json
    from app.config import get_settings

    identities = {"audit-reader": "viewer", "product-owner": "operator", "rollout-owner": "release_manager"}
    keys = {name: f"named-credential-for-{name}" for name in identities}
    auth = lambda name: {"Authorization": f"Bearer {keys[name]}"}
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_operator_keys", json.dumps([
        {"name": name, "role": role, "sha256": hashlib.sha256(keys[name].encode()).hexdigest()}
        for name, role in identities.items()
    ]))
    monkeypatch.setattr(settings, "ops_release_runner_token", "only-on-vm")
    monkeypatch.setattr(settings, "ops_allow_prod_releases", True)
    caplog.set_level("INFO", logger="agent.audit")
    endpoint = "/api/operations"
    assert client.get(f"{endpoint}/identity", headers=auth("audit-reader")).json() == {
        "name": "audit-reader", "role": "viewer",
    }
    assert client.get(f"{endpoint}/overview", headers=OPERATOR).status_code == 403
    assert client.get(f"{endpoint}/overview", headers=BRIDGE).status_code == 403
    assert client.post("/api/company/tick", headers=auth("audit-reader")).status_code == 403
    body = {"environment": "prod", "mode": "stage", "revision": "b" * 40}
    assert client.post(f"{endpoint}/release", headers=auth("product-owner"), json=body).status_code == 403
    queued = client.post(f"{endpoint}/release", headers=auth("rollout-owner"), json=body)
    assert queued.status_code == 202
    run = queued.json()
    assert run["evidence"]["requested_by"] == "rollout-owner"
    assert run["state"] == "awaiting_approval"
    assert client.post(f"{endpoint}/release/{run['id']}/cancel", headers=auth("product-owner")).status_code == 403
    assert client.post(f"{endpoint}/release/{run['id']}/cancel", headers=auth("rollout-owner")).is_success
    approval = client.post(
        "/api/approvals", headers=auth("product-owner"),
        json={"kind": "deploy_prod", "title": "Promote verified release"},
    ).json()
    decision = {"approved": True, "decided_by": "spoofed-owner"}
    assert client.post(
        f"/api/approvals/{approval['id']}/decide", headers=auth("product-owner"), json=decision,
    ).status_code == 403
    approved = client.post(
        f"/api/approvals/{approval['id']}/decide", headers=auth("rollout-owner"), json=decision,
    )
    assert approved.is_success and approved.json()["decided_by"] == "rollout-owner"
    audit = [record.message for record in caplog.records if record.name == "agent.audit"]
    assert any('"actor":"audit-reader"' in line and '"status":403' in line for line in audit)
    assert any('"actor":"rollout-owner"' in line and '"status":202' in line for line in audit)
    assert all(key not in caplog.text for key in keys.values())


def test_production_release_requires_a_second_release_manager(client: TestClient, monkeypatch):
    import hashlib
    import json
    from app.config import get_settings

    identities = {"requester": "release_manager", "reviewer": "release_manager"}
    keys = {name: f"named-credential-for-{name}" for name in identities}
    auth = lambda name: {"Authorization": f"Bearer {keys[name]}"}
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_operator_keys", json.dumps([
        {"name": name, "role": role, "sha256": hashlib.sha256(keys[name].encode()).hexdigest()}
        for name, role in identities.items()
    ]))
    monkeypatch.setattr(settings, "ops_release_runner_token", "only-on-vm")
    monkeypatch.setattr(settings, "ops_allow_prod_releases", True)
    runner = {"Authorization": "Bearer only-on-vm"}
    body = {"environment": "prod", "mode": "promote", "revision": "c" * 40}

    def request_release():
        run = client.post("/api/operations/release", headers=auth("requester"), json=body).json()
        assert run["state"] == "awaiting_approval"
        return run["id"], run["options"]["approval_id"]

    run_id, approval_id = request_release()
    claim_path = f"/api/release-runner/{run_id}/claim"
    decide = f"/api/approvals/{approval_id}/decide"
    assert client.post(claim_path, headers=runner).status_code == 409
    assert client.post(decide, headers=auth("requester"), json={"approved": True}).status_code == 403
    assert client.post(claim_path, headers=runner).status_code == 409
    assert client.post(decide, headers=auth("reviewer"), json={"approved": True}).is_success
    assert client.post(decide, headers=auth("reviewer"), json={"approved": False}).status_code == 409
    assert client.post(claim_path, headers=runner).json()["environment"] == "prod"
    client.post(f"/api/release-runner/{run_id}/interrupt", headers=runner).raise_for_status()

    rejected_id, rejected_approval = request_release()
    assert client.post(f"/api/approvals/{rejected_approval}/decide", headers=auth("reviewer"),
                       json={"approved": False}).is_success
    assert client.post(f"/api/release-runner/{rejected_id}/claim", headers=runner).status_code == 409
    runs = {run["id"]: run for run in client.get("/api/operations/overview", headers=auth("reviewer")).json()["runs"]}
    assert runs[run_id]["evidence"]["approved_by"] == "reviewer"
    assert runs[rejected_id]["state"] == "cancelled"
    request_release()  # the rejected request released the exclusive release slot


def test_production_diagnostics_distinguish_scheduler_and_worker(client: TestClient, monkeypatch):
    from app.config import get_settings
    from app.services.diagnostics import record_tick, reset_ticks

    monkeypatch.setattr(get_settings(), "enable_scheduler", True)
    reset_ticks()
    assert client.get("/ready").status_code == 503
    for role in ("company", "watchdog"):
        record_tick(role)
    assert client.get("/ready").status_code == 200
    url = "/api/operations/diagnostics"
    assert client.get(url).status_code == 401
    data = client.get(url, headers=OPERATOR).json()
    assert data["alerts"] == ["worker_offline"]
    heartbeat(client, qa_enabled=True)
    assert client.get(url, headers=OPERATOR).json()["status"] == "healthy"
    reset_ticks()


def test_oss_import_rejects_non_repository_inputs_before_clone(client: TestClient, monkeypatch):
    from app.services import oss_importer

    monkeypatch.setattr(oss_importer.subprocess, "run", lambda *_args, **_kwargs: pytest.fail("unexpected Git execution"))
    for address in ("https://example.test/a/b", "file:///tmp/not-a-repository", "https://github.com/account/repo/issues"):
        result = client.post("/api/company/oss/import", headers=OPERATOR, json={"url": address})
        assert result.json()["ok"] is False


def test_dashboard_reads_real_results_candidate_proof_and_recovery(client: TestClient):
    goal = register_goal(client, "delivery")
    endpoint = "/api/company/dashboard"
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers=BRIDGE).status_code == 403
    assert client.get(f"{endpoint}?blocker_offset=-1", headers=OPERATOR).status_code == 422
    heartbeat(client, qa_enabled=True)
    for role, artifacts in (
        ("tech_lead", {}),
        ("senior_dev", {"git_publish": {"published": True}, "revision": "a" * 40}),
        ("qa", {"dry_run": True}),
    ):
        client.post("/api/company/tick", headers=OPERATOR).raise_for_status()
        queued = client.get(endpoint, headers=OPERATOR).json()
        assert queued["queue"]["queued"] == 1
        assert queued["in_flight"][0]["state"] == "queued"
        packet = claim(client)
        assert packet["payload"]["phase"] == role
        claimed = client.get(endpoint, headers=OPERATOR).json()
        assert claimed["in_flight"][0]["state"] == "claimed"
        assert claimed["in_flight"][0]["worker"] == "windows-test"
        assert complete(client, packet, "Recorded role output", **artifacts).is_success
    client.post("/api/company/tick", headers=OPERATOR).raise_for_status()

    state = client.get(endpoint, headers=OPERATOR).json()
    assert state["goals"]["blocked"] == 1
    assert len(state["series"]) == 30
    assert state["series"][-1] == {
        "date": state["observed_at"][:10], "completed": 2, "failed": 1,
    }
    assert state["series"][0]["completed"] == 0
    assert state["blockers"][0]["id"] == goal
    assert state["blockers"][0]["help_url"] == "/access"
    assert state["blockers"][0]["reason"] == "Claude Code did not run (dry-run or unavailable)."
    assert state["candidates"][0]["publication"] == "published"
    assert state["candidates"][0]["revision"] == "a" * 40
    assert state["workers"][0]["state"] == "ready"
    assert state["activity"][0]["status"] == "failed"
    assert client.get(f"{endpoint}?blocker_offset=1", headers=OPERATOR).json()["blockers"] == []
    assert client.get(f"/api/company/goals/{goal}", headers=OPERATOR).json()["blocker"]
    assert client.post(f"/api/company/goals/{goal}/retry", headers=OPERATOR).is_success
    recovered = client.get(endpoint, headers=OPERATOR).json()
    assert recovered["blockers"] == []
    assert recovered["series"] == state["series"]


def test_audit_and_complete_runs_every_role_repairs_security_failures_and_continues(client: TestClient, monkeypatch):
    import app.services.company_orchestrator as orchestrator
    from app.db import SessionLocal
    from app.models import CompanyGoal
    from app.services.company_workflows import QUALITY_CHECKS

    product = client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Audit App"}).json()
    created = client.post("/api/company/goals", headers=OPERATOR, json={
        "product_id": product["id"], "title": "Close production gaps", "priority": 1,
        "workflow": "audit_and_complete", "continuous": True,
    }).json()
    goal_id = created["id"]
    assert created["current_role"] == "code_auditor"
    with SessionLocal() as db:
        db.query(CompanyGoal).filter(CompanyGoal.id != goal_id).update({"status": "done"})
        db.commit()
    heartbeat(client)
    tick = lambda: client.post("/api/company/tick", headers=OPERATOR).raise_for_status()

    # Auditors need the repository or a browser, so OpenRouter never replaces them.
    monkeypatch.setattr(orchestrator, "openrouter_configured", lambda: True)
    tick()
    packet = claim(client)
    assert packet["payload"]["phase"] == "code_auditor" and packet["payload"]["mode"] == "report"
    monkeypatch.setattr(orchestrator, "openrouter_configured", lambda: False)
    assert complete(client, packet, "Implemented: API. Missing: audit export.").is_success

    def step(role, stdout, **artifacts):
        tick()
        current = claim(client)
        assert current["payload"]["phase"] == role, current["payload"]["phase"]
        assert complete(client, current, stdout, **artifacts).is_success
        return current

    step("ui_auditor", "UI_AUDIT: code-only\nExport button missing.")
    step("gap_planner", "Slice: audit export.\nREMAINING_GAPS: 2")
    base = [{"id": name, "exit_code": 0} for name in sorted(QUALITY_CHECKS)]
    for attempt, (dev_rev, test_rev) in enumerate((("a" * 40, "b" * 40), ("c" * 40, "d" * 40))):
        step("senior_dev", "Built export.", git_publish={"published": True}, revision=dev_rev)
        step("test_author", "Added export tests.", git_publish={"published": True}, revision=test_rev)
        tick()
        checks = claim(client)
        assert checks["payload"]["mode"] == "checks" and checks["payload"]["revision"] == test_rev
        secret = {"id": "secret_scan", "exit_code": 1 if attempt == 0 else 0}
        body = {"packet_id": checks["id"], "success": attempt == 1, "stdout": "Observed checks",
                "artifacts": {"revision": test_rev, "checks": [*base, secret]}}
        assert client.post("/api/bridge/work/result", headers={**BRIDGE, "X-Work-Lease": checks["lease"]},
                           json=body).is_success
    step("qc", "Release review for the verified revision.", revision="d" * 40)
    tick()
    assert client.get(f"/api/company/goals/{goal_id}", headers=OPERATOR).json()["status"] == "done"
    with SessionLocal() as db:
        follow_up = db.query(CompanyGoal).filter(CompanyGoal.meta["previous_goal_id"].as_integer() == goal_id).one()
        assert follow_up.title == "Close production gaps (round 2)"
        assert follow_up.current_role == "code_auditor" and follow_up.meta["round"] == 2


def test_required_security_checks_must_run_on_the_pinned_revision(client: TestClient, monkeypatch):
    import pydantic
    from app.config import Settings, get_settings
    from app.services.company_workflows import QUALITY_CHECKS

    with pytest.raises(pydantic.ValidationError):
        Settings(_env_file=None, quality_required_checks="port_scan")
    monkeypatch.setattr(get_settings(), "quality_required_checks", "secret_scan")
    product = client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Gated"}).json()
    revision = "e" * 40
    goal = client.post("/api/company/goals", headers=OPERATOR, json={
        "product_id": product["id"], "title": "Gate", "priority": 1, "workflow": "quality", "revision": revision,
    }).json()["id"]
    heartbeat(client)
    base = [{"id": name, "exit_code": 0} for name in sorted(QUALITY_CHECKS)]
    client.post("/api/company/tick", headers=OPERATOR)
    assert complete(client, claim(client), "Observed checks", revision=revision, checks=base).is_success
    client.post("/api/company/tick", headers=OPERATOR)
    report = client.get(f"/api/company/goals/{goal}", headers=OPERATOR).json()
    assert "secret_scan" in report["reports"][0]["error"]
    gated = [*base, {"id": "secret_scan", "exit_code": 0}]
    assert complete(client, claim(client), "Observed checks", revision=revision, checks=gated).is_success
    client.post("/api/company/tick", headers=OPERATOR)
    assert claim(client)["payload"]["phase"] == "qc"


def test_scheduled_security_audit_mode_creates_continuous_audit_goal(client: TestClient):
    from app.db import SessionLocal
    from app.models import ProductAutopilot
    from app.services.product_autopilot import schedule

    product = client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Scanned App"}).json()
    options = {"enabled": True, "mode": "security_audit", "objective": "Find and fix vulnerabilities", "interval_hours": 24}
    configured = client.post(f"/api/company/autopilot/{product['id']}", headers=OPERATOR, json=options)
    assert configured.json()["mode"] == "security_audit"
    with SessionLocal() as db:
        from datetime import timedelta
        from app.models import CompanyGoal, utcnow

        db.query(CompanyGoal).filter_by(product_id=product["id"]).update({"status": "done"})
        db.commit()
        queued = schedule(db, worker_ready=True, now=utcnow() + timedelta(hours=25))
        assert len(queued) == 1
        goal = db.get(ProductAutopilot, product["id"])
        from app.models import CompanyGoal
        created = db.get(CompanyGoal, goal.last_goal_id)
        assert created.meta["workflow"] == "audit_and_complete"
        assert created.meta["continuous"] is True and created.current_role == "code_auditor"


def test_staging_auto_deploy_requires_both_opt_ins_and_respects_exclusivity(client: TestClient, monkeypatch):
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import CompanyGoal, CompanyWorkItem, OperationsRun
    from app.policies.engine import get_policy_engine
    from app.services.company_orchestrator import CompanyOrchestrator

    settings = get_settings()
    monkeypatch.setattr(settings, "ops_release_runner_token", "runner-secret")
    product = client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Deployed App"}).json()
    revision = "a" * 40

    def make_done_goal(workflow):
        with SessionLocal() as db:
            goal = CompanyGoal(product_id=product["id"], title="t", status="active", current_role="qc",
                               meta={"workflow": workflow})
            db.add(goal)
            db.flush()
            db.add(CompanyWorkItem(product_id=product["id"], goal_id=goal.id, role="senior_dev", title="t",
                                   status="done", result={"artifacts": {"revision": revision, "changed_paths": ["a.py"]}}))
            db.commit()
            return goal.id

    # Neither switch set: no auto-deploy.
    goal_id = make_done_goal("continuous_delivery")
    with SessionLocal() as db:
        CompanyOrchestrator(db)._maybe_auto_deploy_staging(db.get(CompanyGoal, goal_id))
        db.commit()
        assert db.query(OperationsRun).count() == 0

    # Only the env flag: still off (policy file flag also required).
    monkeypatch.setattr(settings, "auto_deploy_staging", True)
    with SessionLocal() as db:
        CompanyOrchestrator(db)._maybe_auto_deploy_staging(db.get(CompanyGoal, goal_id))
        db.commit()
        assert db.query(OperationsRun).count() == 0

    # Both switches: queues a staging release.
    monkeypatch.setattr(get_policy_engine(), "policy", {**get_policy_engine().policy, "deploy": {"staging_allowed_without_approval": True}})
    with SessionLocal() as db:
        CompanyOrchestrator(db)._maybe_auto_deploy_staging(db.get(CompanyGoal, goal_id))
        db.commit()
        run = db.query(OperationsRun).one()
        assert run.options == {"environment": "staging", "mode": "promote", "revision": revision}
        assert run.evidence["requested_by"] == "autopilot" and run.evidence["changed_paths"] == ["a.py"]

    # A second completed goal does not queue a second release (exclusive slot already held).
    other_goal_id = make_done_goal("audit_and_complete")
    with SessionLocal() as db:
        CompanyOrchestrator(db)._maybe_auto_deploy_staging(db.get(CompanyGoal, other_goal_id))
        db.commit()
        assert db.query(OperationsRun).count() == 1


def test_release_policy_api_requires_release_manager_and_nonempty_paths(client: TestClient):
    path = "/api/operations/release-policy"
    assert client.get(path, headers=OPERATOR).json()["auto_promote_enabled"] is False
    assert client.post(path, headers=OPERATOR, json={"auto_promote_enabled": True, "protected_paths": []}
                       ).status_code == 422
    assert client.post(path, headers=BRIDGE, json={"auto_promote_enabled": False, "protected_paths": []}
                       ).status_code == 403


def test_release_policy_gates_auto_promotion_on_protected_path_overlap(client: TestClient, monkeypatch):
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import Approval, OperationsRun

    monkeypatch.setattr(get_settings(), "ops_allow_prod_releases", True)
    monkeypatch.setattr(get_settings(), "ops_release_runner_token", "runner-secret")
    runner = {"Authorization": "Bearer runner-secret"}
    # The fixture's legacy API token resolves to a release_manager identity.
    saved = client.post("/api/operations/release-policy", headers=OPERATOR, json={
        "auto_promote_enabled": True, "protected_paths": ["auth/"],
    })
    assert saved.status_code == 200 and saved.json()["auto_promote_enabled"] is True

    def staging_finished(revision, lease, changed_paths, requested_by="autopilot"):
        with SessionLocal() as db:
            db.add(OperationsRun(kind="release", state="running", active_key="release",
                                 options={"environment": "staging", "mode": "promote", "revision": revision,
                                         "lease": lease},
                                 evidence={"requested_by": requested_by, "changed_paths": changed_paths}))
            db.commit()
            run_id = db.query(OperationsRun).filter_by(active_key="release").one().id
        response = client.post(f"/api/release-runner/{run_id}/finish", headers=runner,
                               json={"lease": lease, "success": True, "release_id": f"co-{revision[:12]}"})
        assert response.is_success, response.text

    # Manual (non-autopilot) staging success never auto-promotes, even with policy enabled.
    staging_finished("b" * 40, "y" * 25, None, requested_by="alice")
    assert client.get("/api/operations/overview", headers=OPERATOR).json()["runs"][0]["state"] == "completed"
    assert not client.get("/api/approvals", headers=OPERATOR).json()

    # Autopilot staging success touching a protected path: no auto-promotion queued.
    staging_finished("c" * 40, "z" * 25, ["auth/login.py"])
    overview = client.get("/api/operations/overview", headers=OPERATOR).json()["runs"]
    assert not any(run["options"].get("environment") == "prod" for run in overview)

    # Autopilot staging success with no protected-path overlap: auto-queues a prod approval, one click needed.
    staging_finished("d" * 40, "w" * 25, ["readme.md"])
    prod = next(r for r in client.get("/api/operations/overview", headers=OPERATOR).json()["runs"]
               if r["options"].get("environment") == "prod")
    assert prod["state"] == "awaiting_approval"
    approval = next(a for a in client.get("/api/approvals", headers=OPERATOR).json() if a["kind"] == "deploy_prod")
    with SessionLocal() as db:
        assert "d" * 40 in db.get(Approval, approval["id"]).details

    # Exactly one release manager click (no second distinct approver needed for a system-initiated request).
    decided = client.post(f"/api/approvals/{approval['id']}/decide", headers=OPERATOR, json={"approved": True})
    assert decided.is_success
    assert client.get("/api/operations/overview", headers=OPERATOR).json()["runs"][0]["state"] == "queued"


def test_release_runner_next_endpoint_is_auth_gated_and_returns_oldest_queued(client: TestClient, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "ops_release_runner_token", "runner-secret")
    assert client.get("/api/release-runner/next").status_code == 401
    runner = {"Authorization": "Bearer runner-secret"}
    assert client.get("/api/release-runner/next", headers=runner).json()["id"] is None
    body = {"environment": "staging", "mode": "promote", "revision": "e" * 40}
    first = client.post("/api/operations/release", headers=OPERATOR, json=body).json()
    assert client.get("/api/release-runner/next", headers=runner).json()["id"] == first["id"]


def test_direct_to_prod_path_requires_explicit_opt_out_of_staging_requirement(client: TestClient, monkeypatch):
    """For operators with no staging environment: eligibility is judged directly
    from the verified commit, skipping the staging-success requirement — but only
    after a release manager explicitly turns that requirement off. A release
    manager must still click Approve once; this never auto-approves."""
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import CompanyGoal, CompanyWorkItem, OperationsRun
    from app.services.company_orchestrator import CompanyOrchestrator

    monkeypatch.setattr(get_settings(), "ops_allow_prod_releases", True)
    product = client.post("/api/company/products/ingest", headers=OPERATOR, json={"name": "Prod Only App"}).json()

    def make_done_goal(revision, changed_paths):
        with SessionLocal() as db:
            goal = CompanyGoal(product_id=product["id"], title="t", status="active", current_role="qc",
                               meta={"workflow": "audit_and_complete"})
            db.add(goal)
            db.flush()
            db.add(CompanyWorkItem(product_id=product["id"], goal_id=goal.id, role="senior_dev", title="t",
                                   status="done", result={"artifacts": {"revision": revision,
                                                                        "changed_paths": changed_paths}}))
            db.commit()
            return goal.id

    # Default policy (require_staging_success=True, auto_promote disabled): never fires.
    goal_id = make_done_goal("a" * 40, ["readme.md"])
    with SessionLocal() as db:
        CompanyOrchestrator(db)._maybe_prepare_direct_prod_request(db.get(CompanyGoal, goal_id))
        assert db.query(OperationsRun).count() == 0

    # Policy enabled but require_staging_success left at its safe default: still off.
    client.post("/api/operations/release-policy", headers=OPERATOR, json={
        "auto_promote_enabled": True, "require_staging_success": True, "protected_paths": ["auth/"],
    })
    with SessionLocal() as db:
        CompanyOrchestrator(db)._maybe_prepare_direct_prod_request(db.get(CompanyGoal, goal_id))
        assert db.query(OperationsRun).count() == 0

    # Explicit opt-out of the staging requirement + no protected-path overlap: queues directly.
    client.post("/api/operations/release-policy", headers=OPERATOR, json={
        "auto_promote_enabled": True, "require_staging_success": False, "protected_paths": ["auth/"],
    })
    with SessionLocal() as db:
        CompanyOrchestrator(db)._maybe_prepare_direct_prod_request(db.get(CompanyGoal, goal_id))
        run = db.query(OperationsRun).one()
        assert run.state == "awaiting_approval"
        assert run.options["environment"] == "prod" and run.options["revision"] == "a" * 40
        assert run.evidence["requested_by"] == "autopilot"
    approval = next(a for a in client.get("/api/approvals", headers=OPERATOR).json() if a["kind"] == "deploy_prod")
    decided = client.post(f"/api/approvals/{approval['id']}/decide", headers=OPERATOR, json={"approved": True})
    assert decided.is_success
    assert client.get("/api/operations/overview", headers=OPERATOR).json()["runs"][0]["state"] == "queued"

    # A second goal touching a protected path is never queued, even with the same opt-out.
    other_goal_id = make_done_goal("b" * 40, ["auth/login.py"])
    with SessionLocal() as db:
        # Clear the exclusive slot the first request still holds so overlap is what's being tested.
        db.query(OperationsRun).update({"active_key": None, "state": "completed"})
        db.commit()
        CompanyOrchestrator(db)._maybe_prepare_direct_prod_request(db.get(CompanyGoal, other_goal_id))
        assert db.query(OperationsRun).filter(OperationsRun.options["revision"].as_string() == "b" * 40).count() == 0
