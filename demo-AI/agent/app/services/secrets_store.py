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
This is a plain JSON file for the single-VM demo. For real production, use a
managed secret manager (e.g. GCP Secret Manager) and grant the agent read
access at runtime instead of storing values on disk. The file is listed in
``.gitignore``; do not commit it.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import get_settings

_FILENAME = "operator_secrets.json"
_META_KEYS = ("name", "fingerprint", "length", "stored_at")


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


def store_secret(name: str, value: str) -> dict[str, Any]:
    """Persist a secret value locally and return ONLY redacted metadata.

    The returned dict never contains ``value`` — callers attach it to the
    approval/audit trail safely.
    """
    name = (name or "").strip()
    if not name:
        raise ValueError("secret name is required")
    if value == "":
        raise ValueError("secret value is required")

    path = _store_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _load(path)
    ref = {
        "name": name,
        "fingerprint": fingerprint(value),
        "length": len(value),
        "stored_at": datetime.now(timezone.utc).isoformat(),
    }
    data[name] = {**ref, "value": value}

    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), "utf-8")
    try:  # best-effort owner-only perms (no-op on Windows)
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return dict(ref)


def get_secret(name: str) -> str | None:
    """Internal: the stored value, for the agent to consume at runtime."""
    entry = _load(_store_file()).get((name or "").strip())
    return entry.get("value") if isinstance(entry, dict) else None


def secret_ref(name: str) -> dict[str, Any] | None:
    """Redacted metadata for a stored secret (never the value)."""
    entry = _load(_store_file()).get((name or "").strip())
    if not isinstance(entry, dict):
        return None
    return {k: entry[k] for k in _META_KEYS if k in entry}


def secret_names() -> list[str]:
    return sorted(_load(_store_file()).keys())
