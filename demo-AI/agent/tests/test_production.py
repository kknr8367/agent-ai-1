import hashlib
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from app.auth import validate_operator_config
from app.backup import copy_db
from app.config import Settings
from app.db import Base, create_db_engine


def test_agent_compose_uses_non_root_read_only_runtime():
    import yaml

    root = Path(__file__).resolve().parents[2]
    services = yaml.safe_load((root / "agent/docker-compose.yml").read_text(encoding="utf-8"))["services"]
    agent = services["agent"]
    initializer = services["agent-data-init"]

    assert agent["user"] == "10001:10001"
    assert agent["read_only"] is True
    assert "ALL" in agent["cap_drop"]
    assert agent["environment"]["TMPDIR"] == "/app/data/tmp"
    # The initializer must never be started by a plain `up --wait`.
    assert initializer["profiles"] == ["init"]
    assert initializer["user"] == "0:0"
    assert "chown -R 10001:10001 /app/data" in initializer["command"][0]
    for path in ("deploy/vm/systemd/cloudops-agent.service", "deploy/vm/cloud-init.yaml",
                 "scripts/start-production.sh"):
        assert "run --rm agent-data-init" in (root / path).read_text(encoding="utf-8"), path


def test_production_validation_rejects_bad_credentials_and_legacy_loops():
    bridge_token = "b" * 44
    operators = [{"name": "ops@example.test", "role": "operator", "sha256": hashlib.sha256(b"a" * 44).hexdigest()}]
    config = Settings(
        _env_file=None, bridge_token=bridge_token, agent_production_mode=True, legacy_mission_enabled=False,
        living_system_enabled=False, watchdog_product_services=False, agent_operator_keys=json.dumps(operators),
        ops_release_runner_token="", secret_backend="gcp", gcp_project_id="test-project",
        database_url="postgresql+psycopg://agent:test@db/agent",
        bigquery_enabled=True, bigquery_project_id="test-project", gcs_archive_bucket="private-agent-archive",
    )
    validate_operator_config(config)
    with pytest.raises(ValueError, match="named write-enabled"):
        validate_operator_config(config.model_copy(update={"agent_operator_keys": ""}))
    with pytest.raises(ValueError, match="agent-only loops"):
        validate_operator_config(config.model_copy(update={"legacy_mission_enabled": True}))
    with pytest.raises(ValueError, match="distinct"):
        validate_operator_config(config.model_copy(update={"ops_release_runner_token": bridge_token}))
    with pytest.raises(ValueError, match="Invalid AGENT_OPERATOR_KEYS"):
        validate_operator_config(config.model_copy(update={"agent_operator_keys": json.dumps(operators * 2)}))
    with pytest.raises(ValueError, match="SECRET_BACKEND=gcp"):
        validate_operator_config(config.model_copy(update={"secret_backend": "local"}))
    with pytest.raises(ValueError, match="PostgreSQL"):
        validate_operator_config(config.model_copy(update={"database_url": "sqlite:///agent.db"}))
    with pytest.raises(ValueError, match="BigQuery"):
        validate_operator_config(config.model_copy(update={"bigquery_enabled": False}))
    with pytest.raises(ValueError, match="GCS"):
        validate_operator_config(config.model_copy(update={"gcs_archive_bucket": None}))


@pytest.mark.skipif(os.name == "nt", reason="VM deployment runner uses Linux shell")
def test_vm_deploy_requires_production_data_plane_before_upload():
    root = Path(__file__).resolve().parents[2]
    operators = [{"name": "ops@example.test", "role": "operator",
                  "sha256": hashlib.sha256(b"a" * 44).hexdigest()}]
    env = {
        **os.environ,
        "BRIDGE_TOKEN": "b" * 44,
        "AGENT_OPERATOR_KEYS": json.dumps(operators),
        "GCP_PROJECT_ID": "prod-project",
        "GCS_ARCHIVE_BUCKET": "private-agent-archive",
    }
    env.pop("DATABASE_URL", None)
    proc = subprocess.run(
        ["bash", str(root / "deploy/vm/deploy.sh"), "--iap", "test-instance", "--zone", "us-central1-a"],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert proc.returncode != 0
    assert "DATABASE_URL" in proc.stderr


def test_online_backup_includes_wal_and_fences_cloud_run_and_worker_on_restore(tmp_path):
    from sqlalchemy.orm import Session
    from app.models import BridgeSession, CompanyGoal, Job, OperationsRun, Product, Task, WorkPacket

    source = tmp_path / "live.db"
    backup = tmp_path / "backup.db"
    restored = tmp_path / "restored.db"
    engine = create_db_engine(f"sqlite:///{source}")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            product = Product(name="Staging", slug="staging", root_path="product")
            job = Job(title="Delivery", mission="ai-company", workspace="product")
            db.add_all([product, job])
            db.flush()
            task = Task(job_id=job.id, title="QA", backlog_id="co-71")
            db.add(task)
            db.flush()
            db.add_all([
                CompanyGoal(product_id=product.id, title="Verify candidate"),
                BridgeSession(client_id="windows"),
                WorkPacket(task_id=task.id, status="claimed", payload={"_lease": "old-lease"}),
                OperationsRun(kind="release", state="running", active_key="release",
                              options={"lease": "old-release-lease"}, evidence={"requested_by": "alice"}),
            ])
            db.commit()
            assert source.with_name("live.db-wal").exists()
            copy_db(source, backup)
            copy_db(backup, restored, restoring=True)
            with pytest.raises(FileExistsError):
                copy_db(backup, restored, restoring=True)
            if os.name == "posix":
                assert backup.stat().st_mode & 0o077 == 0
    finally:
        engine.dispose()
    with closing(sqlite3.connect(backup)) as clean:
        assert clean.execute("SELECT state FROM operations_runs").fetchone() == ("running",)
    with closing(sqlite3.connect(restored)) as recovery:
        assert recovery.execute("SELECT title FROM company_goals").fetchone() == ("Verify candidate",)
        assert recovery.execute("SELECT status FROM bridge_sessions").fetchone() == ("offline",)
        assert recovery.execute("SELECT json_extract(payload,'$._lease') FROM work_packets").fetchone() == (None,)
        assert recovery.execute(
            "SELECT state,active_key,json_extract(options,'$.lease'),json_extract(evidence,'$.requested_by') FROM operations_runs"
        ).fetchone() == ("interrupted", None, None, "alice")


def test_backup_rejects_non_agent_database(tmp_path):
    source = tmp_path / "unrelated.db"
    restored = tmp_path / "restored.db"
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE unrelated (id INTEGER)")
    with pytest.raises(ValueError, match="not a supported agent database"):
        copy_db(source, restored, restoring=True)
    assert not restored.exists()


@pytest.mark.skipif(os.name == "nt", reason="VM backup runner uses Linux shell")
def test_vm_upload_is_opt_in_create_only_and_reports_failures(tmp_path):
    wrapper = Path(__file__).resolve().parents[2] / "deploy/vm/backup-agent.sh"
    snapshot = "agent-20260101T000000000000Z.db"
    docker = tmp_path / "docker"
    docker.write_text(
        f'#!/bin/bash\nif [[ "$4" == exec ]]; then echo /app/data/backups/{snapshot}; '
        'elif [[ "$4" == cp ]]; then printf "mocked snapshot" > "$6"; else exit 9; fi\n'
    )
    gcloud = tmp_path / "gcloud"
    gcloud.write_text(
        '#!/bin/bash\n[[ "$*" == *"--if-generation-match=0"* && -f "$5" ]] || exit 9\n'
        'printf "%s" "$6" > "$TEST_DESTINATION"\nexit "${FAIL_UPLOAD:-0}"\n'
    )
    for binary in (docker, gcloud):
        binary.chmod(0o700)
    target = tmp_path / "target"
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "TEST_DESTINATION": str(target)}
    for destination, status in (("", 0), ("file:///tmp/archive", 2), ("gs://test-bucket/agent", 0)):
        proc = subprocess.run(["bash", str(wrapper)], env={**env, "AGENT_BACKUP_GCS_URI": destination},
                              capture_output=True, text=True, timeout=10)
        assert proc.returncode == status, proc.stderr
        if destination.startswith("gs://"):
            assert target.read_text() == f"gs://test-bucket/agent/{snapshot}"
        else:
            assert not target.exists()
    failed = subprocess.run(["bash", str(wrapper)],
                            env={**env, "AGENT_BACKUP_GCS_URI": "gs://test-bucket", "FAIL_UPLOAD": "7"},
                            capture_output=True, text=True, timeout=10)
    assert failed.returncode == 7
    assert "Verified agent snapshot" in failed.stdout and "archived" not in failed.stdout
