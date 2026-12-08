import gzip
import json
from types import SimpleNamespace

from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import Base, create_db_engine
from app.services import audit_export, cloud_archive


class FakeBigQuery:
    def __init__(self):
        self.calls = []

    def insert_rows_json(self, table, rows, row_ids):
        self.calls.append((table, rows, row_ids))
        return []


class FakeBlob:
    def __init__(self):
        self.data = b""
        self.kwargs = {}

    def upload_from_file(self, stream, **kwargs):
        self.data = stream.read()
        self.kwargs = kwargs


class FakeStorage:
    def __init__(self):
        self.object_name = ""
        self.uploaded_blob = FakeBlob()

    def bucket(self, name):
        assert name == "private-archive"
        return self

    def blob(self, name):
        self.object_name = name
        return self.uploaded_blob


def test_audit_outbox_delivers_with_stable_bigquery_row_id(tmp_path, monkeypatch):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(audit_export, "SessionLocal", sessions)
    settings = get_settings()
    monkeypatch.setattr(settings, "bigquery_enabled", True)
    monkeypatch.setattr(settings, "bigquery_project_id", "analytics-project")
    request = SimpleNamespace(method="POST", scope={"route": SimpleNamespace(path="/api/jobs")})
    event_id = audit_export.enqueue_operator_action(
        SimpleNamespace(name="operator@example.test", role="operator"), request, 202
    )
    client = FakeBigQuery()
    assert audit_export.flush_bigquery_audit(client=client) == 1
    table, rows, row_ids = client.calls[0]
    assert table == "analytics-project.horizonvigil_agent.operator_audit"
    assert row_ids == [event_id] and rows[0]["status_code"] == 202


def test_gcs_archive_is_compressed_crc_checked_and_create_only(tmp_path, monkeypatch):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'archive.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(cloud_archive, "SessionLocal", sessions)
    settings = get_settings()
    monkeypatch.setattr(settings, "gcs_archive_bucket", "private-archive")
    client = FakeStorage()
    uri = cloud_archive.archive_control_plane(client=client)
    assert uri.startswith("gs://private-archive/agent-control-plane/")
    assert client.uploaded_blob.kwargs["if_generation_match"] == 0
    assert client.uploaded_blob.kwargs["checksum"] == "crc32c"
    lines = gzip.decompress(client.uploaded_blob.data).decode().splitlines()
    assert json.loads(lines[0])["schema"] == "agent_private"
