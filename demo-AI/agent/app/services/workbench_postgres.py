"""One optional, administrator-bound integration; never execute user or model SQL."""

from __future__ import annotations

import re
import ssl
from urllib.parse import unquote, urlsplit

import psycopg

from ..config import get_settings


def _parts(uri: str):
    try:
        p = urlsplit(uri)
        if (p.scheme not in {"postgres", "postgresql"} or not p.username or not p.hostname
                or not p.hostname.isascii() or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*[a-z0-9]", p.hostname)
                or p.query or p.fragment or not re.fullmatch(r"/[A-Za-z0-9_-]+", p.path)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+", p.username)
                or any(c.isspace() or not c.isprintable() for c in uri)
                or "\\" in uri or (p.port is not None and not 1 <= p.port <= 65535)):
            raise ValueError
        return (p.hostname, p.port or 5432, p.username, p.path[1:]), (
            unquote(p.password, errors="strict") if p.password is not None else None
        )
    except (UnicodeError, ValueError):
        raise ValueError("Expected a PostgreSQL URI without extra connection options.") from None


def _target():
    settings = get_settings()
    if not settings.workbench_postgres_target:
        raise ValueError("The administrator has not configured a PostgreSQL check target.")
    try:
        target, password = _parts(settings.workbench_postgres_target)
        if password is not None:
            raise ValueError
    except ValueError:
        raise ValueError("The administrator's PostgreSQL check target is invalid.") from None
    return target


def target_label() -> str | None:
    try:
        host, port, user, db = _target()
    except ValueError:
        return None
    return f"{user}@{host}:{port}/{db}"


def check(kind: str, secret: str) -> None:
    host, port, user, db = _target()
    if kind == "password":
        password = secret
    elif kind == "database":
        supplied, password = _parts(secret)
        if supplied != (host, port, user, db):
            raise ValueError("Connection details do not match the administrator's PostgreSQL target.")
    else:
        raise ValueError("This credential type cannot be used with PostgreSQL.")
    if not password or "\0" in password:
        raise ValueError("A database password is required.")
    ca = get_settings().workbench_postgres_ca_file or ssl.get_default_verify_paths().cafile
    if not ca:
        raise ValueError("Configure a trusted PostgreSQL CA file on the server.")
    try:
        # Connection fields are built here, never from a caller's DSN/options. Disable
        # ambient passfile/client certificates and GSS in favor of authenticated TLS.
        with psycopg.connect(host=host, port=port, dbname=db, user=user, password=password,
                             connect_timeout=5, sslmode="verify-full", sslrootcert=ca, gssencmode="disable",
                             sslcertmode="disable", require_auth="scram-sha-256", application_name="agent-workbench-check",
                             options="-c default_transaction_read_only=on -c statement_timeout=3000") as conn:
            if conn.execute("SELECT 1").fetchone() != (1,):
                raise ValueError
    except (psycopg.Error, ValueError, OSError):
        pass
    else:
        return
    raise ValueError("The configured PostgreSQL read check failed. Check credentials, TLS and target availability.")
