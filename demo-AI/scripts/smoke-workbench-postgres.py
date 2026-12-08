#!/usr/bin/env python3
"""Verify the fixed read check and private schema using disposable TLS PostgreSQL, not a real account."""

import base64
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote


def cmd(*args, **kwargs):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kwargs).stdout.strip()


def smoke(tmp):
    import psycopg
    from psycopg import sql
    from fastapi.testclient import TestClient

    ca, crt, key = tmp / "ca.pem", tmp / "server.pem", tmp / "server.key"
    cmd("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=Fixture CA",
        "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        "-keyout", str(tmp / "ca.key"), "-out", str(ca))
    cmd("openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost",
        "-keyout", str(key), "-out", str(tmp / "server.csr"))
    ext = tmp / "extensions"
    ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                   "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n")
    cmd("openssl", "x509", "-req", "-in", str(tmp / "server.csr"), "-CA", str(ca),
        "-CAkey", str(tmp / "ca.key"), "-CAcreateserial", "-days", "1", "-extfile", str(ext), "-out", str(crt))
    admin, password, operator = (secrets.token_urlsafe(32) for _ in range(3))
    container = cmd("docker", "create", "--rm", "-p", "127.0.0.1::5432", "-e", "POSTGRES_PASSWORD",
                    "-e", "POSTGRES_DB=fixture", "postgres:16-alpine", "sh", "-ec",
                    "chown postgres /tmp/server.key && chmod 600 /tmp/server.key && "
                    "exec docker-entrypoint.sh postgres -c ssl=on -c ssl_cert_file=/tmp/server.pem -c ssl_key_file=/tmp/server.key",
                    env={**os.environ, "POSTGRES_PASSWORD": admin})
    try:
        for src in (key, crt):
            cmd("docker", "cp", str(src), f"{container}:/tmp/{src.name}")
        cmd("docker", "start", container)
        port = cmd("docker", "port", container, "5432/tcp").rsplit(":", 1)[1]
        admin_uri = f"postgresql://postgres:{admin}@127.0.0.1:{port}/fixture?sslmode=verify-full&sslrootcert={quote(str(ca))}"
        deadline = time.monotonic() + 40
        while True:
            try:
                conn = psycopg.connect(admin_uri, connect_timeout=2)
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("The disposable TLS PostgreSQL fixture did not become ready.") from None
                time.sleep(0.25)
            else:
                break
        with conn:
            conn.execute(sql.SQL("CREATE ROLE workbench_reader LOGIN PASSWORD {}").format(sql.Literal(password)))
        os.environ.update({
            "DATABASE_URL": admin_uri.replace("postgresql://", "postgresql+psycopg://", 1),
            "ENABLE_SCHEDULER": "false", "LEGACY_MISSION_ENABLED": "false", "DATA_DIR": str(tmp),
            "LOGS_DIR": str(tmp / "logs"), "API_TOKEN": operator, "AGENT_OPERATOR_KEYS": "",
            "AGENT_PRODUCTION_MODE": "false", "WORKBENCH_VAULT_KEY": base64.b64encode(os.urandom(32)).decode(),
            "WORKBENCH_POSTGRES_TARGET": f"postgresql://workbench_reader@127.0.0.1:{port}/fixture",
            "WORKBENCH_POSTGRES_CA_FILE": str(ca),
        })
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
        from app.main import app
        from app.services import workbench_postgres

        with TestClient(app, headers={"Authorization": f"Bearer {operator}"}) as api:
            assert api.get("/ready").is_success
            config = api.get("/api/workbench/config").json()
            cred = api.post("/api/workbench/credentials", json={"label": "reader", "kind": "password", "value": password})
            assert cred.status_code == 201
            checked = api.post(f"/api/workbench/credentials/{cred.json()['id']}/postgres-check",
                               json={"target": config["postgres_target"]})
            assert checked.json() == {"ok": True}, checked.text
        try:
            workbench_postgres.check("password", "invalid-fixture-password")
        except ValueError as exc:
            assert "invalid-fixture-password" not in str(exc)
        else:
            raise AssertionError("Invalid fixture password unexpectedly accepted")
        from app.config import get_settings
        get_settings().workbench_postgres_ca_file = str(tmp / "not-a-trusted-ca.pem")
        try:
            workbench_postgres.check("password", password)
        except ValueError:
            pass
        else:
            raise AssertionError("Untrusted TLS endpoint unexpectedly accepted")
        with psycopg.connect(admin_uri) as conn:
            assert conn.execute("SELECT to_regclass('agent_private.workbench_credentials') IS NOT NULL, "
                                "to_regclass('public.workbench_credentials') IS NULL").fetchone() == (True, True)
        print("Verified private schema, readiness, encrypted credential, TLS/SCRAM SELECT 1 and rejected password/CA.")
    finally:
        subprocess.run(["docker", "rm", "-f", container], stdout=subprocess.DEVNULL, check=False)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        smoke(Path(folder))
