"""Named, scoped operator keys; worker credentials never grant operator access."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from hmac import compare_digest

from fastapi import Header, HTTPException, Request, status

from .config import Settings, get_settings

audit_log = logging.getLogger("agent.audit")
_name = re.compile(r"[A-Za-z0-9][A-Za-z0-9@._+-]{0,95}")
_digest = re.compile(r"[a-f0-9]{64}")
_strong_token = re.compile(r"[A-Za-z0-9_-]{32,}")


@dataclass(frozen=True)
class Operator:
    name: str
    role: str


@lru_cache(maxsize=8)
def operator_keys(raw: str) -> tuple[tuple[str, Operator], ...]:
    if not raw:
        return ()
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
            raise ValueError
        identities: set[str] = set()
        hashes: set[str] = set()
        keys = []
        for row in rows:
            name, role, digest = row["name"], row["role"], row["sha256"]
            if (not _name.fullmatch(name) or role not in ("viewer", "operator", "release_manager")
                    or not _digest.fullmatch(digest) or name.casefold() in identities or digest in hashes):
                raise ValueError
            keys.append((digest, Operator(name, role)))
            identities.add(name.casefold())
            hashes.add(digest)
        return tuple(keys)
    except (ValueError, KeyError, TypeError):
        raise ValueError("Invalid AGENT_OPERATOR_KEYS: expected unique named identities, roles, and SHA-256 digests.") from None


def validate_operator_config(settings: Settings) -> None:
    keys = operator_keys(settings.agent_operator_keys)
    service_tokens = [token for token in (settings.bridge_token, settings.ops_release_runner_token) if token]
    service_hashes = {sha256(token.encode()).hexdigest() for token in service_tokens}
    if any(digest in service_hashes for digest, _ in keys):
        raise ValueError("Operator credentials must differ from bridge and release runner credentials.")
    if settings.agent_production_mode:
        if not any(actor.role in {"operator", "release_manager"} for _, actor in keys):
            raise ValueError("Production mode requires at least one named write-enabled operator.")
        if (not settings.bridge_token or len(service_hashes) != len(service_tokens)
                or any(not _strong_token.fullmatch(token) or "change-me" in token for token in service_tokens)):
            raise ValueError("Production bridge and runner credentials must be distinct and at least 32 URL-safe characters.")
        if (settings.legacy_mission_enabled or settings.living_system_enabled or settings.watchdog_product_services
                or settings.auto_deploy_staging or settings.auto_deploy_production
                or not settings.git_branch.startswith("autodev/")):
            raise ValueError("Production mode requires agent-only loops, an autodev/ branch, and manual releases.")
        if settings.secret_backend != "gcp" or not settings.gcp_project_id:
            raise ValueError("Production mode requires SECRET_BACKEND=gcp and GCP_PROJECT_ID.")
        if not settings.database_url.startswith("postgresql+psycopg://"):
            raise ValueError("Production mode requires PostgreSQL; SQLite is development-only.")
        if not settings.bigquery_enabled or not (settings.bigquery_project_id or settings.gcp_project_id):
            raise ValueError("Production mode requires BigQuery audit delivery and a project ID.")
        if not settings.gcs_archive_bucket:
            raise ValueError("Production mode requires a private GCS archive bucket.")


def require_api_token(request: Request, authorization: str | None = Header(default=None)) -> Operator:
    settings = get_settings()
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    keys = operator_keys(settings.agent_operator_keys)
    actor = None
    if keys:
        digest = sha256(token.encode()).hexdigest()
        for expected, identity in keys:
            if compare_digest(expected, digest):
                actor = identity
    elif not settings.agent_production_mode and compare_digest(token.encode(), settings.api_token.encode()):
        actor = Operator("legacy-token", "release_manager")
    if actor is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid token")
    request.state.operator = actor
    if request.method not in {"GET", "HEAD", "OPTIONS"} and actor.role == "viewer":
        raise HTTPException(403, detail="This operator credential is read-only.")
    return actor


def log_operator_write(request: Request, code: int) -> None:
    actor = getattr(request.state, "operator", None)
    if actor and request.method not in {"GET", "HEAD", "OPTIONS"}:
        audit_log.info("operator_action %s", json.dumps({
            "actor": actor.name, "role": actor.role, "method": request.method,
            "route": getattr(request.scope.get("route"), "path", "unknown"),
            "status": code,
        }, separators=(",", ":")))
        try:
            from .services.audit_export import enqueue_operator_action

            enqueue_operator_action(actor, request, code)
        except Exception:  # noqa: BLE001 - file logging remains available if DB is degraded
            audit_log.exception("operator_audit_outbox_failed")


def require_bridge_token(authorization: str | None = Header(default=None)) -> None:
    settings = get_settings()
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bridge token")
    token = authorization.split(" ", 1)[1].strip()
    if not compare_digest(token.encode(), settings.bridge_token.encode()):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid bridge token")
