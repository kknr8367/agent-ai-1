"""Operator-provided secret store (demo-grade, local & git-ignored).

When a human approves a ``secrets`` / ``iam`` gate in the console they can hand
the agent the secret value it asked for. That value is written HERE and nowhere
else:

* never into the ``approvals`` table (``GET /api/approvals`` returns those rows),
* never into the audit log (``auth.log_operator_write`` logs no request body),
* never into task events or packet prompts.

The approval row keeps only a name and a random receipt. A password hash in
shared approval history would enable offline guessing of low-entropy values.

SECURITY NOTE
-------------
The local JSON backend is allowed only for development. Production startup
requires GCP Secret Manager and workload identity; no production value is
written to the VM filesystem.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import threading
from tempfile import NamedTemporaryFile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..config import get_settings

_FILENAME = "operator_secrets.json"
_META_KEYS = ("name", "fingerprint", "length", "stored_at")
_SECRET_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,254}")
_LOCAL_LOCK = threading.RLock()


def _store_file() -> Path:
    return get_settings().data_path / _FILENAME


def _load(path: Path) -> dict[str, Any]:
    try:
        parsed = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(parsed, dict):
        raise RuntimeError("Local approval store is corrupt")
    return parsed


def _dev_cipher(path: Path, *, create: bool = False) -> AESGCM:
    """Legacy dev-only key. Atomic publication even when multiple workers first start."""
    key_path = path.with_suffix(".key")
    try:
        key = key_path.read_bytes()
    except FileNotFoundError:
        if not create:
            raise RuntimeError("Restore the local approval encryption key to read existing secrets.") from None
        with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(os.urandom(32))
        try:
            try:
                os.link(tmp.name, key_path)
            except FileExistsError:
                pass
        finally:
            os.unlink(tmp.name)
        key = key_path.read_bytes()
    return AESGCM(key)


def _save(path: Path, data: dict) -> None:
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        try:
            json.dump(data, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            os.unlink(tmp.name)
            raise
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _seal_legacy(path: Path, data: dict) -> bool:
    old = [(name, entry) for name, entry in data.items() if isinstance(entry, dict) and "value" in entry]
    if not old:
        return False
    cipher = _dev_cipher(path, create=not any(isinstance(v, dict) and "sealed" in v for v in data.values()))
    for name, entry in old:
        nonce = os.urandom(12)
        entry["sealed"] = base64.b64encode(nonce + cipher.encrypt(
            nonce, entry.pop("value").encode(), name.encode()
        )).decode()
    return True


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
        "fingerprint": secrets.token_hex(16),  # legacy metadata field; new receipts are unrelated to the value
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
        _seal_legacy(path, data)
        _save(path, data)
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
    path = _store_file()
    with _LOCAL_LOCK:
        data = _load(path)
        if _seal_legacy(path, data):
            _save(path, data)
        entry = data.get(name)
        if not isinstance(entry, dict):
            return None
        blob = base64.b64decode(entry["sealed"], validate=True)
        return _dev_cipher(path).decrypt(blob[:12], blob[12:], name.encode()).decode()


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
