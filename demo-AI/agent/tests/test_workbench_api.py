"""Workbench authorization, vault boundaries, and a complete mocked research flow."""

import base64
import hashlib
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db as database
from app.config import get_settings
from app.models import AuditOutbox, Product, WorkbenchCredential


def headers(name):
    return {"Authorization": f"Bearer {name}-test-token"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path}/bench.db"
    keys = [{"name": name, "role": role, "sha256": hashlib.sha256(f"{name}-test-token".encode()).hexdigest()}
            for name, role in (("alice", "operator"), ("bob", "operator"), ("read", "viewer"))]
    for k, v in {"DATABASE_URL": url, "DATA_DIR": str(tmp_path), "WORKSPACE_PATH": str(tmp_path),
                 "LOGS_DIR": str(tmp_path / "logs"), "ENABLE_SCHEDULER": "false", "LEGACY_MISSION_ENABLED": "false",
                 "AGENT_OPERATOR_KEYS": json.dumps(keys), "WORKBENCH_VAULT_KEY": base64.b64encode(os.urandom(32)).decode()}.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    engine = database.create_db_engine(url)
    monkeypatch.setattr(database, "engine", engine)
    old_binding = database.SessionLocal.kw["bind"]
    database.SessionLocal.configure(bind=engine)
    from app.main import app
    try:
        with TestClient(app, base_url="http://testserver/api/workbench/", headers=headers("alice")) as client:
            yield client
    finally:
        database.SessionLocal.configure(bind=old_binding)
        engine.dispose()
        get_settings.cache_clear()


def create(api, kind, value, **extra):
    response = api.post("credentials", json={"label": kind, "kind": kind, "value": value, **extra})
    assert response.status_code == 201, response.text
    assert value not in response.text
    return response.json()["id"]


def test_task_uses_only_selected_provider_and_sources(api, monkeypatch, caplog):
    from app.api import workbench as wb
    provider = next(iter(wb.brain.PROVIDERS))
    selected = create(api, "provider", "selected-model-key", provider=provider)
    unused = create(api, "provider", "another-model-key", provider=provider)
    token = create(api, "github", "private-repo-key")
    db_password = "postgresql://dbuser:unknown-secret@db/db"
    stored = create(api, "database", db_password)
    assert api.get("config").headers["cache-control"] == "no-store"
    assert api.post("repositories", json={"full_name": "Acme/Guide"}).json()["full_name"] == "acme/guide"
    assert api.post("repositories", json={"full_name": "acme/guide"}).status_code == 200
    seen = []

    def page(key, number):
        assert key == "private-repo-key"
        return {"repos": [{"full_name": f"acme/repo{number}", "url": f"https://github.com/acme/repo{number}",
                           "private": True}], "next_page": 2 if number == 1 else None}

    def repository(name, key):
        assert key == (None if name == "acme/guide" else "private-repo-key")
        return {"title": name, "url": f"https://github.com/{name}", "text": "README content", "private": bool(key)}

    def generate(candidates, goal, sources):
        seen.append((candidates, goal, sources))
        assert len(candidates) == 1 and candidates[0]["id"] == selected and candidates[0]["key"] == "selected-model-key"
        assert "another-model-key" not in repr(candidates) and "private-repo-key" not in repr(sources)
        assert db_password not in repr((goal, sources))
        assert [s["text"] for s in sources] == ["Source evidence", "README content", "README content"]
        return {"output": "Draft based on source evidence [1].", "provider": provider, "model": "demo"}

    def check(p, m, k):
        assert (p, m, k) == (provider, wb.brain.PROVIDERS[provider], "selected-model-key")

    monkeypatch.setattr(wb.sources, "github_repos", page)
    monkeypatch.setattr(wb.sources, "github_source", repository)
    monkeypatch.setattr(wb.sources, "fetch_public", lambda url: {"title": "Docs", "url": url, "text": "Source evidence"})
    monkeypatch.setattr(wb.brain, "verify_key", check)
    monkeypatch.setattr(wb.brain, "generate", generate)
    assert api.post(f"credentials/{selected}/verify").json()["ok"]
    assert api.get(f"github/{token}/repositories").json()["next_page"] == 2
    assert api.get(f"github/{token}/repositories?page=2").json()["repos"][0]["full_name"] == "acme/repo2"
    task = {"goal": "Draft a summary", "url": "https://example.org/docs", "provider_ids": [selected],
            "repositories": [{"full_name": "acme/guide"}, {"full_name": "acme/repo2", "credential_id": token}]}
    out = api.post("run", json=task)
    assert out.status_code == 200, out.text
    assert out.json()["output"].endswith("[1].") and len(out.json()["sources"]) == 3
    assert api.post("run", json={**task, "provider_ids": [stored]}).status_code == 404
    assert api.post("run", json={**task, "repositories": [{"full_name": "acme/a", "credential_id": unused}]}).status_code == 404
    assert api.post("run", json={**task, "provider_ids": []}).status_code == 422
    assert len(seen) == 1
    with database.SessionLocal() as db:
        assert db.get(WorkbenchCredential, stored).ciphertext != db_password
        assert db.scalars(select(AuditOutbox).where(AuditOutbox.route == "/api/workbench/run")).first()
    for secret in ("selected-model-key", "another-model-key", "private-repo-key", db_password):
        assert secret not in api.get("config").text + out.text + caplog.text
        assert not any(secret.encode() in p.read_bytes() for p in Path(get_settings().data_dir).glob("bench.db*"))


def test_scope_and_write_roles(api, monkeypatch):
    from app.api import workbench as wb
    cid = create(api, "github", "a-github-token")
    assert api.post("repositories", json={"full_name": "me/repo"}).is_success
    bob = headers("bob")
    assert api.get("config", headers=bob).json()["credentials"] == []
    assert api.get("config", headers=bob).json()["repositories"] == []
    assert api.get(f"github/{cid}/repositories", headers=bob).status_code == 404
    assert api.delete(f"credentials/{cid}", headers=bob).status_code == 404
    assert api.get("config", headers=headers("read")).status_code == 403
    assert api.get("config", headers=headers("bridge")).status_code == 403
    assert api.get("config", headers={"Authorization": ""}).status_code == 401
    called = []
    monkeypatch.setattr(wb.sources, "fetch_public", lambda *_: called.append(1))
    assert api.post("run", headers=bob, json={"goal": "do", "url": "https://example.org",
                                              "provider_ids": [cid]}).status_code == 404
    assert not called
    assert api.delete(f"credentials/{cid}").is_success
    assert api.get(f"github/{cid}/repositories").status_code == 404


def test_vault_key_failure_tamper_and_invalid_input(api, monkeypatch):
    from app.api import workbench as wb
    cid = create(api, "provider", "sensitive-model-value", provider=next(iter(wb.brain.PROVIDERS)))
    with database.SessionLocal.begin() as db:
        db.get(WorkbenchCredential, cid).model = "swapped-model"
    response = api.post(f"credentials/{cid}/verify")
    assert response.status_code == 503
    assert "sensitive-model-value" not in response.text
    valid = create(api, "provider", "second-intact-key", provider="groq")
    monkeypatch.setattr(wb.sources, "fetch_public", lambda u: {"url": u, "title": "Doc", "text": "source"})

    def fallback(candidates, *_):
        assert [c["id"] for c in candidates] == [valid]
        return {"output": "Answer", "provider": "groq", "model": candidates[0]["model"]}

    monkeypatch.setattr(wb.brain, "generate", fallback)
    assert api.post("run", json={"goal": "Summarize", "url": "https://docs.example.org", "provider_ids": [cid, valid]}).is_success
    monkeypatch.setattr(get_settings(), "workbench_vault_key", "")
    response = api.post("credentials", json={"kind": "password", "value": "a-secret-value", "label": "test"})
    assert response.status_code == 503 and "a-secret-value" not in response.text
    for data in ({"value": "a-secret-value"}, {"kind": "password", "value": {"s": "a-secret-value"}, "label": "test"}):
        response = api.post("credentials", json=data)
        assert response.status_code == 422 and "a-secret-value" not in response.text
    assert api.post("credentials", content=b"a" * (48 * 1024 + 1)).status_code == 413
    assert api.post("credentials", json={"kind": "github", "label": "integration", "value": "alice-test-token"}).status_code == 422
    response = api.post("credentials", json={"kind": "provider", "provider": "openai", "label": "integration",
                                             "value": "github_pat_wrong-destination"})
    assert response.status_code == 422 and "different issuer" in response.text and "github_pat_" not in response.text
    assert api.post("repositories", json={"full_name": "acme/.."}).status_code == 422


def test_existing_product_registry_normalization(api):
    with database.SessionLocal.begin() as db:
        db.add_all([Product(name=n, slug=n, root_path=".", git_url=u) for n, u in (
            ("one", "git@github.com:Org/One.git"), ("two", "https://github.com/org/two"),
            ("bad", "https://user:DO-NOT-EXPOSE@github.com/org/three"))])
    out = api.get("config")
    assert [(r["full_name"], r["origin"]) for r in out.json()["repositories"]] == [
        ("org/one", "company"), ("org/three", "company"), ("org/two", "company")]
    assert "DO-NOT-EXPOSE" not in out.text
    with database.SessionLocal() as db:
        from app.services.company_orchestrator import CompanyOrchestrator
        company = CompanyOrchestrator(db)
        assert "DO-NOT-EXPOSE" not in repr(company.overview())
        with pytest.raises(ValueError, match="without credentials"):
            company.ingest_product(name="unsafe", git_url="https://DO-NOT-EXPOSE@github.com/org/bad")


def test_read_check_only_uses_admin_bound_identity(api, monkeypatch):
    from app.api import workbench as wb
    settings = get_settings()
    monkeypatch.setattr(settings, "workbench_postgres_target", "postgresql://reader@pg.example.org:5432/reports")
    monkeypatch.setattr(settings, "workbench_postgres_ca_file", "/trusted/pg.pem")
    monkeypatch.setattr(wb, "_last_db_check", {})
    label = api.get("config").json()["postgres_target"]
    assert label == "reader@pg.example.org:5432/reports"
    password = "db-only=secret"
    cid = create(api, "database", "postgresql://reader:db-only%3Dsecret@pg.example.org/reports")
    queries, connections = [], []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def execute(self, query):
            queries.append(query)
            return self

        def fetchone(self):
            return (1,)

    def connect(**kwargs):
        connections.append(kwargs)
        return Connection()

    monkeypatch.setattr(wb.pg.psycopg, "connect", connect)
    for bad_uri in ("postgresql://reader:key@other.example.org/reports",
                    "postgresql://reader:key@pg.example.org/reports?service=other",
                    "postgresql://user:key@pg.example.org/reports"):
        with pytest.raises(ValueError):
            wb.pg.check("database", bad_uri)
    assert api.post(f"credentials/{cid}/postgres-check", json={"target": "other"}).status_code == 422
    assert api.post(f"credentials/{cid}/postgres-check", json={"target": label}, headers=headers("bob")).status_code == 404
    assert not connections
    response = api.post(f"credentials/{cid}/postgres-check", json={"target": label})
    assert response.json() == {"ok": True} and password not in response.text
    assert api.post(f"credentials/{cid}/postgres-check", json={"target": label}).status_code == 429
    assert queries == ["SELECT 1"]
    assert connections[0]["host"] == "pg.example.org" and connections[0]["password"] == password
    assert connections[0]["sslmode"] == "verify-full" and connections[0]["require_auth"] == "scram-sha-256"
    wb.pg.check("password", "password-only")
    assert connections[-1]["password"] == "password-only"


def test_http_task_real_adapters_fallback_and_readme(api, monkeypatch):
    """Keep fetching, parsing, encryption and inference real; replace only remote HTTP responses."""
    from email.message import Message
    import httpx
    from app.api import workbench as wb

    def upstream(target, *, accept, token, **_):
        headers = Message()
        if target.host == "docs.example.org" and target.path == "/guide":
            assert token is None
            headers["Content-Type"] = "text/html"
            body = b"<title>Guide</title><p>Setup takes two steps.</p>"
        elif target.host == "api.github.com" and target.path == "/repos/team/private":
            assert token == "github_pat_fixture"
            body = b'{"full_name":"team/private","private":true,"description":"internal"}'
        elif target.host == "api.github.com" and target.path == "/repos/team/private/readme":
            assert token == "github_pat_fixture"
            body = b"Second step: configure the model."
        else:
            pytest.fail("Unexpected source destination")
        return wb.sources._Reply(200, headers, body)

    calls = []

    def provider(request):
        calls.append(request.url.host)
        assert b"github_pat_fixture" not in request.content
        prompt = json.loads(json.loads(request.content)["messages"][-1]["content"])
        assert prompt["sources"][0]["text"] == "Setup takes two steps."
        assert "Second step: configure the model." in prompt["sources"][1]["text"]
        if request.url.host == "api.openai.com":
            assert request.headers["authorization"] == "Bearer primary-key"
            return httpx.Response(429)
        assert request.url.host == "api.groq.com" and request.headers["authorization"] == "Bearer fallback-key"
        return httpx.Response(200, json={"choices": [{"message": {"content": "Configure the model [2]."},
                                                      "finish_reason": "stop"}]})

    factory = httpx.Client
    monkeypatch.setattr(wb.sources, "_get", upstream)
    monkeypatch.setattr(wb.brain.httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(provider), **kw))
    first = create(api, "provider", "primary-key", provider="openai")
    second = create(api, "provider", "fallback-key", provider="groq")
    gh = create(api, "github", "github_pat_fixture")
    out = api.post("run", json={"goal": "What is step two?", "url": "https://docs.example.org/guide",
                                "provider_ids": [first, second], "repositories": [
                                    {"full_name": "team/private", "credential_id": gh}]})
    assert out.json() == {"output": "Configure the model [2].", "provider": "groq", "model": wb.brain.PROVIDERS["groq"],
                          "sources": [{"title": "Guide", "url": "https://docs.example.org/guide"},
                                      {"title": "team/private", "url": "https://github.com/team/private"}]}
    assert calls == ["api.openai.com", "api.groq.com"]
