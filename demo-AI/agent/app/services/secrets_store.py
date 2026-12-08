"""Operator-provided secret store (demo-grade, local & git-ignored).

When a human approves a ``secrets`` / ``iam`` gate in the console they can hand
the agent the secret value it asked for. That value is written HERE and nowhere
else:

* never into the ``approvals`` table (``GET /api/approvals`` returns those rows),
* never into the audit log (``auth.log_operator_write`` logs no request body),
* never into task events or packet prompts.

The approval row keeps only a *redacted reference* — the name, a short
non-reversible fingerprint, and the length — so a human can confirm which value
was captured without exposing it.

SECURITY NOTE
-------------
The local JSON backend is allowed only for development. Production startup
requires GCP Secret Manager and workload identity; no production value is
written to the VM filesystem.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import get_settings

_FILENAME = "operator_secrets.json"
_META_KEYS = ("name", "fingerprint", "length", "stored_at")
_SECRET_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,254}")
_LOCAL_LOCK = threading.RLock()


def _store_file() -> Path:
    return get_settings().data_path / _FILENAME


def fingerprint(value: str) -> str:
    """Short, non-reversible id so a human can confirm *which* value was stored
    without ever seeing it."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _load(path: Path) -> dict[str, Any]:
    try:
        parsed = json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _settings():
    return get_settings()


def _gcp_client():
    try:
        from google.cloud import secretmanager
    except ImportError as exc:  # pragma: no cover - deployment packaging guard
        raise RuntimeError("Install google-cloud-secret-manager for SECRET_BACKEND=gcp") from exc
    return secretmanager.SecretManagerServiceClient()


def _gcp_secret_path(name: str) -> str:
    settings = _settings()
    if not settings.gcp_project_id:
        raise RuntimeError("GCP_PROJECT_ID is required for the GCP secret backend")
    return f"projects/{settings.gcp_project_id}/secrets/{name}"


def _validate_name(name: str) -> str:
    name = (name or "").strip()
    if not _SECRET_ID.fullmatch(name):
        raise ValueError("secret name must start with a letter and contain only letters, digits, _ or -")
    return name


def _store_gcp(name: str, value: str, ref: dict[str, Any]) -> dict[str, Any]:
    from google.api_core.exceptions import AlreadyExists

    client = _gcp_client()
    settings = _settings()
    parent = f"projects/{settings.gcp_project_id}"
    try:
        client.create_secret(
            request={
                "parent": parent,
                "secret_id": name,
                "secret": {"replication": {"automatic": {}}},
            }
        )
    except AlreadyExists:
        pass
    version = client.add_secret_version(
        request={"parent": _gcp_secret_path(name), "payload": {"data": value.encode("utf-8")}}
    )
    return {**ref, "backend": "gcp", "resource": version.name}


def store_secret(name: str, value: str) -> dict[str, Any]:
    """Persist a secret value locally and return ONLY redacted metadata.

    The returned dict never contains ``value`` — callers attach it to the
    approval/audit trail safely.
    """
    name = _validate_name(name)
    if value == "":
        raise ValueError("secret value is required")

    ref = {
        "name": name,
        "fingerprint": fingerprint(value),
        "length": len(value),
        "stored_at": datetime.now(timezone.utc).isoformat(),
    }
    if _settings().secret_backend == "gcp":
        return _store_gcp(name, value, ref)

    path = _store_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCAL_LOCK:
        data = _load(path)
        data[name] = {**ref, "value": value}
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, indent=2), "utf-8")
        try:  # best-effort owner-only perms (no-op on Windows)
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    return dict(ref)


def get_secret(name: str) -> str | None:
    """Internal: the stored value, for the agent to consume at runtime."""
    name = _validate_name(name)
    if _settings().secret_backend == "gcp":
        from google.api_core.exceptions import NotFound

        try:
            response = _gcp_client().access_secret_version(
                request={"name": f"{_gcp_secret_path(name)}/versions/latest"}
            )
        except NotFound:
            return None
        return response.payload.data.decode("utf-8")
    entry = _load(_store_file()).get(name)
    return entry.get("value") if isinstance(entry, dict) else None


def secret_ref(name: str) -> dict[str, Any] | None:
    """Redacted metadata for a stored secret (never the value)."""
    name = _validate_name(name)
    if _settings().secret_backend == "gcp":
        from google.api_core.exceptions import NotFound

        try:
            secret = _gcp_client().get_secret(request={"name": _gcp_secret_path(name)})
        except NotFound:
            return None
        return {"name": name, "backend": "gcp", "resource": secret.name}
    entry = _load(_store_file()).get(name)
    if not isinstance(entry, dict):
        return None
    return {k: entry[k] for k in _META_KEYS if k in entry}


def secret_names() -> list[str]:
    if _settings().secret_backend == "gcp":
        settings = _settings()
        parent = f"projects/{settings.gcp_project_id}"
        return sorted(secret.name.rsplit("/", 1)[-1] for secret in _gcp_client().list_secrets(request={"parent": parent}))
    return sorted(_load(_store_file()).keys())
