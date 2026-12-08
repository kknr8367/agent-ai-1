"""Operator-owned research workspace. No execution bridge, shell, or generic credential lookup."""

from __future__ import annotations

import re
import threading
import time
from contextlib import contextmanager
from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import unquote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import operator_keys, require_api_token
from ..config import get_settings
from ..db import get_db
from ..models import OssPackage, Product, WorkbenchCredential as Credential, WorkbenchRepository as Repository
from ..services.repository_names import display_remote
from ..services import workbench_brain as brain, workbench_postgres as pg, workbench_sources as sources, workbench_vault as vault


class BoundedRoute(APIRoute):
    """Limit streamed request bodies before JSON parsing; never reflect validation input."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded(request: Request):
            # Authenticate before buffering a request containing a secret or performing any work.
            actor = require_api_token(request, request.headers.get("authorization"))
            if actor.role == "viewer":
                raise HTTPException(403, "Workbench integrations require a write-enabled operator.")
            if actor.name == "legacy-token" and not get_settings().agent_operator_keys and (
                len(get_settings().api_token) < 32 or "change-me" in get_settings().api_token
            ):
                raise HTTPException(403, "Set a random API_TOKEN of at least 32 characters or configure named operators.")
            if request.method == "POST":
                data = bytearray()
                async for chunk in request.stream():
                    if len(chunk) + len(data) > 48 * 1024:
                        raise HTTPException(413, "Request body is too large.")
                    data.extend(chunk)
                if data and request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
                    raise HTTPException(415, "Use application/json.")

                async def receive():
                    return {"type": "http.request", "body": bytes(data), "more_body": False}

                request = Request(request.scope, receive)
            try:
                response = await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "Invalid workbench fields or selection. Check the form and limits.") from None
            except vault.VaultUnavailable as exc:
                raise HTTPException(503, str(exc)) from None
            response.headers["Cache-Control"] = "no-store"
            return response

        return bounded


router = APIRouter(prefix="/api/workbench", tags=["workbench"], route_class=BoundedRoute)
DB = Annotated[Session, Depends(get_db)]


def _owner(request: Request) -> str:
    return request.state.operator.name


Owner = Annotated[str, Depends(_owner)]
CredentialID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$", min_length=32, max_length=32)]
RepoName = Annotated[str, StringConstraints(min_length=3, max_length=140)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewCredential(Input):
    kind: Literal["provider", "github", "password", "database", "api_key"]
    label: str = Field(min_length=1, max_length=80)
    value: SecretStr
    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)


class SuppliedRepo(Input):
    full_name: RepoName


class SelectedRepo(SuppliedRepo):
    credential_id: CredentialID | None = None


class TaskInput(Input):
    goal: str = Field(min_length=1, max_length=4000)
    url: str | None = Field(default=None, max_length=2048)
    repositories: list[SelectedRepo] = Field(default_factory=list, max_length=3)
    provider_ids: list[CredentialID] = Field(min_length=1, max_length=8)


def _name(raw: str) -> str:
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9_-]{0,37}[a-z0-9])?/[a-z0-9_.-]{1,100}", raw, re.I | re.ASCII):
        raise HTTPException(422, "Use a GitHub owner/repository name.")
    if raw.split("/")[1] in (".", ".."):
        raise HTTPException(422, "Invalid repository name.")
    return raw.lower()


def _metadata(row: Credential) -> dict:
    return {f: getattr(row, f) for f in ("id", "kind", "label", "provider", "model")}


def _repo(name: str, origin: str = "saved") -> dict:
    return {"full_name": name, "url": f"https://github.com/{name}", "origin": origin}


def _reject_secret_text(values, secrets):
    if any(secret in value for secret in secrets for value in values):
        raise HTTPException(422, "A selected credential appeared in task data. Remove it before continuing.")


def _registered(db: Session) -> set[str]:
    # Existing company product/import registries are shared by design. Expose only clean
    # GitHub names, never a remote URL containing userinfo, local paths or query credentials.
    urls = db.scalars(select(Product.git_url).union(select(OssPackage.source_url)))
    names = set()
    for url in urls:
        match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                             r"([a-z0-9_-]+/[a-z0-9_.-]+)/?", display_remote(url or ""), re.I | re.ASCII)
        if match:
            try:
                names.add(_name(match[1].removesuffix(".git")))
            except HTTPException:
                pass
    return names


def _get(db: Session, owner: str, cid: str, kind: str | None = None) -> Credential:
    query = select(Credential).where(Credential.id == cid, Credential.owner == owner)
    if kind:
        query = query.where(Credential.kind == kind)
    row = db.scalar(query)
    if row is None:
        raise HTTPException(404, "Credential not found for this integration.")
    return row


_lock = threading.Lock()
_active: set[str] = set()
_last_db_check: dict[str, float] = {}


@contextmanager
def _network_slot(owner: str):
    # Bound simultaneous paid calls and slow upstreams per process; never queue inside a DB transaction.
    with _lock:
        if owner in _active or len(_active) >= 8:
            raise HTTPException(429, "Another integration request is in progress. Try again shortly.")
        _active.add(owner)
    try:
        yield
    finally:
        with _lock:
            _active.discard(owner)


@router.get("/config")
def config(db: DB, owner: Owner):
    rows = db.scalars(select(Credential).where(Credential.owner == owner).order_by(Credential.created_at, Credential.id))
    repos = set(db.scalars(select(Repository.full_name).where(Repository.owner == owner)))
    registry = _registered(db)
    return {"providers": _enabled_providers(), "postgres_target": pg.target_label(), "credentials": [_metadata(row) for row in rows],
            "repositories": [_repo(name, "saved" if name in repos else "company") for name in sorted(repos | registry)]}


def _enabled_providers() -> dict:
    return {p: m for p, m in brain.PROVIDERS.items() if p != "anthropic" or not get_settings().disable_anthropic_api}


def _known_issuer(value: str) -> str | None:
    # Negative guard only: never authenticate by prefix or try a key at other vendors.
    for pattern, issuer in (
        (r"(?:github_pat_|gh[pousr]_)", "github"), (r"sk-ant-", "anthropic"),
        (r"sk-or-v1-", "openrouter"), (r"sk-proj-", "openai"), (r"gsk_", "groq"),
    ):
        if re.match(pattern, value):
            return issuer
    return None


@router.post("/credentials", status_code=201)
def add_credential(body: NewCredential, db: DB, owner: Owner):
    val = body.value.get_secret_value()
    label = body.label.strip()
    if not label.isprintable() or not label or not val.strip() or len(val) > 8192 or "\x00" in val:
        raise HTTPException(422, "Provide a label and a nonempty secret of at most 8192 characters.")
    if val in label or val in (body.model or ""):
        raise HTTPException(422, "Do not put the secret value in the label or model ID.")
    settings = get_settings()
    digest = sha256(val.encode()).hexdigest()
    if val in (settings.workbench_vault_key, settings.api_token, settings.bridge_token, settings.ops_release_runner_token) or any(
        digest == expected for expected, _ in operator_keys(settings.agent_operator_keys)
    ):
        raise HTTPException(422, "Control-plane credentials cannot be used as integration secrets.")
    provider, model = body.provider or "", (body.model or "").strip()
    if body.kind == "provider":
        if provider not in _enabled_providers():
            raise HTTPException(422, "Choose a supported provider.")
        model = model or brain.PROVIDERS[provider]
        try:
            brain.validate_configuration(provider, model, val)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    elif provider or model:
        raise HTTPException(422, "Only provider credentials take a provider and model.")
    if body.kind in {"github", "provider"} and (not val.isascii() or not val.isprintable() or any(c.isspace() for c in val)):
        raise HTTPException(422, "Keys must not contain whitespace or control characters.")
    if body.kind in {"github", "provider"}:
        issuer = _known_issuer(val)
        if issuer and issuer != (provider or body.kind):
            raise HTTPException(422, "This credential appears to belong to a different issuer. Check the credential type and provider.")
    row = Credential(id=uuid4().hex, owner=owner, kind=body.kind, label=label, provider=provider, model=model)
    row.ciphertext = vault.seal(row, val)
    db.add(row)
    db.commit()
    return _metadata(row)


@router.delete("/credentials/{credential_id}")
def remove_credential(credential_id: CredentialID, db: DB, owner: Owner):
    db.delete(_get(db, owner, credential_id))
    db.commit()
    return {"deleted": True}


@router.post("/credentials/{credential_id}/verify")
def verify(credential_id: CredentialID, db: DB, owner: Owner):
    row = _get(db, owner, credential_id, "provider")
    provider, model, key = row.provider, row.model, vault.unseal(row)
    db.rollback()
    with _network_slot(owner):
        try:
            brain.verify_key(provider, model, key)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    return {"ok": True, "provider": provider, "model": model}


class DatabaseCheck(Input):
    target: str = Field(min_length=1, max_length=512)


@router.post("/credentials/{credential_id}/postgres-check")
def verify_database(credential_id: CredentialID, body: DatabaseCheck, db: DB, owner: Owner):
    if not pg.target_label() or body.target != pg.target_label():
        raise HTTPException(422, "No matching PostgreSQL check target. Reload the workbench.")
    row = _get(db, owner, credential_id)
    if row.kind not in {"database", "password"}:
        raise HTTPException(422, "Select a database connection or password.")
    kind, key = row.kind, vault.unseal(row)
    db.rollback()
    with _network_slot(owner):
        now = time.monotonic()
        with _lock:
            if owner in _last_db_check and now - _last_db_check[owner] < 15:
                raise HTTPException(429, "Wait 15 seconds between PostgreSQL checks.")
            _last_db_check[owner] = now
        try:
            pg.check(kind, key)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    return {"ok": True}


@router.post("/repositories")
def add_repo(body: SuppliedRepo, db: DB, owner: Owner):
    name = _name(body.full_name)
    if db.get(Repository, (owner, name)) is None:
        db.add(Repository(owner=owner, full_name=name))
        try:
            db.commit()
        except IntegrityError:  # Idempotent concurrent insert; propagate unrelated errors.
            db.rollback()
            if db.get(Repository, (owner, name)) is None:
                raise
    return _repo(name)


@router.delete("/repositories/{account}/{repo}")
def remove_repo(account: str, repo: str, db: DB, owner: Owner):
    row = db.get(Repository, (owner, _name(f"{account}/{repo}")))
    if row:
        db.delete(row)
        db.commit()
    return {"deleted": True}


@router.get("/github/{credential_id}/repositories")
def connected(credential_id: CredentialID, db: DB, owner: Owner, page: Annotated[int, Query(ge=1)] = 1):
    key = vault.unseal(_get(db, owner, credential_id, "github"))
    db.rollback()
    with _network_slot(owner):
        try:
            return sources.github_repos(key, page)
        except ValueError as exc:
            raise HTTPException(502, str(exc)) from None


@router.post("/run")
def run(body: TaskInput, db: DB, owner: Owner):
    goal = body.goal.strip()
    if not goal or not (body.url or body.repositories):
        raise HTTPException(422, "Provide a goal and at least one source.")
    if len(set(body.provider_ids)) != len(body.provider_ids):
        raise HTTPException(422, "Select each provider credential only once.")
    # Resolve every reference before contacting *any* upstream. No ambient env key fallback.
    candidates = []
    for cid in body.provider_ids:
        row = _get(db, owner, cid, "provider")
        try:
            key = vault.unseal(row)
        except vault.VaultUnavailable:
            # Never reroute a key whose binding failed. Other expressly selected
            # accounts may still be usable after a partial restore or key change.
            continue
        candidates.append({"id": row.id, "provider": row.provider, "model": row.model, "key": key})
    if not candidates:
        raise vault.VaultUnavailable("None of the selected credentials could be decrypted. Check the vault key.")
    repos: dict[str, str | None] = {}
    for item in body.repositories:
        name = _name(item.full_name)
        if name in repos:
            raise HTTPException(422, "Select each repository only once.")
        if item.credential_id:
            repos[name] = vault.unseal(_get(db, owner, item.credential_id, "github"))
        elif db.get(Repository, (owner, name)) is not None or name in _registered(db):
            repos[name] = None
        else:
            raise HTTPException(404, "Save this public repository first or select its GitHub connection.")
    db.rollback()
    secrets = {c["key"] for c in candidates} | {key for key in repos.values() if key}
    _reject_secret_text([goal, unquote(body.url or ""), *repos.keys()], secrets)
    with _network_slot(owner):
        try:
            evidence = [sources.fetch_public(body.url)] if body.url else []
            evidence.extend(sources.github_source(name, key) for name, key in repos.items())
            packet = [{field: item[field] for field in ("title", "url", "text")} for item in evidence]
            _reject_secret_text([v for item in packet for v in item.values()], secrets)
            result = brain.generate(candidates, goal, packet)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    _reject_secret_text([result["output"]], secrets)
    return {"output": result["output"], "provider": result["provider"], "model": result["model"],
            "sources": [{"title": item["title"], "url": item["url"]} for item in packet]}
