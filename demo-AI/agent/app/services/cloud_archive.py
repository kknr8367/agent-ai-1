"""Create private, create-only logical control-plane archives in GCS."""

from __future__ import annotations

import gzip
import json
import tempfile
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from uuid import UUID, uuid4

from sqlalchemy import select

from ..config import get_settings
from ..db import Base, SessionLocal


def _json_default(value):  # type: ignore[no-untyped-def]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"Unsupported archive value: {type(value).__name__}")


def archive_control_plane(client=None) -> str:  # type: ignore[no-untyped-def]
    """Stream every operational table to a gzip JSONL object without overwrites."""
    settings = get_settings()
    if not settings.gcs_archive_bucket:
        return ""
    if client is None:
        from google.cloud import storage

        client = storage.Client(project=settings.gcp_project_id)
    now = datetime.now(timezone.utc)
    prefix = settings.gcs_archive_prefix.strip("/")
    object_name = (
        f"{prefix}/{now:%Y/%m/%d}/control-plane-{now:%Y%m%dT%H%M%S.%fZ}-{uuid4()}.jsonl.gz"
    )

    with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024) as binary:
        with gzip.GzipFile(fileobj=binary, mode="wb", mtime=0) as compressed:
            manifest = {"type": "manifest", "format": 1, "created_at": now.isoformat(),
                        "schema": "agent_private"}
            compressed.write((json.dumps(manifest, separators=(",", ":")) + "\n").encode())
            with SessionLocal() as db:
                for table in Base.metadata.sorted_tables:
                    result = db.execute(select(table).execution_options(stream_results=True))
                    for row in result.mappings().yield_per(500):
                        item = {"type": "row", "table": table.name, "data": dict(row)}
                        compressed.write((json.dumps(item, default=_json_default, separators=(",", ":")) + "\n").encode())
        binary.seek(0)
        blob = client.bucket(settings.gcs_archive_bucket).blob(object_name)
        blob.upload_from_file(
            binary,
            content_type="application/gzip",
            if_generation_match=0,
            checksum="crc32c",
        )
    return f"gs://{settings.gcs_archive_bucket}/{object_name}"

