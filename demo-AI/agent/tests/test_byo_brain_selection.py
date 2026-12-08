"""B2: the control plane stamps the chosen brain onto each work packet."""

from __future__ import annotations

import pytest


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path/'t.db'}")
    monkeypatch.delenv("DEFAULT_BRAIN", raising=False)
    from app.config import get_settings
    from app.db import Base, create_db_engine
    from app import db as dbmod
    get_settings.cache_clear()
    engine = create_db_engine(f"sqlite:///{tmp_path/'t.db'}")
    dbmod.engine = engine
    dbmod.SessionLocal.configure(bind=engine)
    Base.metadata.create_all(bind=engine)
    with dbmod.SessionLocal() as s:
        yield s
    get_settings.cache_clear()


def _task(db):
    from app.models import Job, Task
    job = Job(mission="m", title="t", workspace="/w")
    db.add(job); db.flush()
    task = Task(job_id=job.id, title="t")
    db.add(task); db.flush()
    return task.id


def _enqueue(db, meta):
    from app.config import get_settings
    from app.executors.claude_code_local import ClaudeCodeLocalExecutor
    get_settings.cache_clear()
    ex = ClaudeCodeLocalExecutor(db, bridge_online=True)
    pkt = ex.enqueue("do it", cwd="/w", task_id=_task(db), meta=meta)
    return pkt.payload["brain"]


def test_default_is_claude(db):
    assert _enqueue(db, {}) == "claude_code_subscription"


def test_default_brain_setting_applies(db, monkeypatch):
    monkeypatch.setenv("DEFAULT_BRAIN", "byo_provider")
    assert _enqueue(db, {}) == "byo_provider"


def test_meta_override_beats_default(db, monkeypatch):
    monkeypatch.setenv("DEFAULT_BRAIN", "claude_code_subscription")
    assert _enqueue(db, {"brain": "byo_provider"}) == "byo_provider"


def test_invalid_brain_falls_back(db, monkeypatch):
    monkeypatch.setenv("DEFAULT_BRAIN", "claude_code_subscription")
    assert _enqueue(db, {"brain": "evil-model"}) == "claude_code_subscription"


def test_config_validator_rejects_unknown(monkeypatch):
    from app.config import Settings
    assert Settings(_env_file=None, default_brain="nope").default_brain == "claude_code_subscription"
    assert Settings(_env_file=None, default_brain="byo_provider").default_brain == "byo_provider"
