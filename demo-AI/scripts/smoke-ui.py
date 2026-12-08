#!/usr/bin/env python3
"""Verify the standalone Next.js builds against local FastAPI services without cloud access."""

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "ui-smoke-token"
VIEW_ONLY = "ui-smoke-viewer"


def available_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(port, path, *, token=None, body=None, lease=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if lease:
        headers["X-Work-Lease"] = lease
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    req = Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers)
    with urlopen(req, timeout=5) as response:
        return response.read().decode()


def start(stack, name, cwd, cmd, path, env):
    port = available_port()
    proc = subprocess.Popen(
        [arg.replace("{port}", str(port)) for arg in cmd], cwd=cwd,
        env={**os.environ, "HOSTNAME": "127.0.0.1", "PORT": str(port), **env},
    )

    def stop():
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    stack.callback(stop)
    deadline = time.monotonic() + 20
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            request(port, path)
            return port
        except (URLError, TimeoutError):
            time.sleep(0.1)
    raise RuntimeError(f"{name} did not start")


def main(browser=False):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        temp = Path(tmp)
        workspace = temp / "product"
        workspace.mkdir()
        common = {
            "ENABLE_SCHEDULER": "false", "API_TOKEN": TOKEN,
            "DATA_DIR": str(temp / "data"), "LOGS_DIR": str(temp / "logs"),
            "WORKSPACE_PATH": str(workspace),
        }

        def service(directory, database, extra=None, health="/health"):
            return start(
                stack, database, temp,
                [sys.executable, "-m", "uvicorn", "app.main:app", "--app-dir", str(directory),
                 "--host", "127.0.0.1", "--port", "{port}"],
                health, {**common, "DATABASE_URL": f"sqlite:///{temp / database}", **(extra or {})},
            )

        def ui(name, folder, env):
            build = ROOT / folder / ".next"
            shutil.copytree(build / "static", build / "standalone/.next/static", dirs_exist_ok=True)
            port = start(stack, name, build / "standalone", ["node", "server.js"], "/", env)
            html = request(port, "/")
            stylesheet = re.search(r'href="(/_next/static/[^"]+\.css)"', html)
            assert stylesheet and request(port, stylesheet[1]), f"{name} CSS is not served"
            return port

        agent = service(ROOT / "agent", "agent.db", {
            "OPS_STAGING_HEALTH_URL": "",
            # Named RBAC works in dev mode. Never weaken the real production
            # PostgreSQL/GCP checks just to start this cloud-free SQLite fixture.
            "AGENT_PRODUCTION_MODE": "false", "ENABLE_SCHEDULER": "false", "BRIDGE_TOKEN": "b" * 44,
            "POWER_MODE": "false",
            "LEGACY_MISSION_ENABLED": "false", "LIVING_SYSTEM_ENABLED": "false", "WATCHDOG_PRODUCT_SERVICES": "false",
            "AGENT_OPERATOR_KEYS": json.dumps([
                {"name": "smoke-operator", "role": "operator", "sha256": hashlib.sha256(TOKEN.encode()).hexdigest()},
                {"name": "smoke-reviewer", "role": "viewer", "sha256": hashlib.sha256(VIEW_ONLY.encode()).hexdigest()},
            ]),
        }, health="/ready")
        console = ui("console", "company-console", {"AGENT_URL": f"http://127.0.0.1:{agent}"})
        base = "/api/operator/company"
        try:
            request(console, f"{base}/overview")
        except HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("The operator proxy accepted an unauthenticated request")
        product = json.loads(request(console, f"{base}/products/ingest", token=TOKEN, body={"name": "Smoke"}))
        goal = json.loads(request(console, f"{base}/goals", token=TOKEN, body={
            "title": "Check onboarding", "product_id": product["id"], "workflow": "onboarding",
        }))
        report = json.loads(request(console, f"{base}/goals/{goal['id']}", token=TOKEN))
        assert report["title"] == "Check onboarding" and report["status"] == "active"
        autopilot = json.loads(request(console, f"{base}/autopilot", token=TOKEN))
        assert autopilot["products"][0]["state"] == "paused" and not autopilot["qa_worker_ready"]
        bridge = json.loads(request(console, "/api/operator/bridge/status", token=TOKEN))
        assert bridge["expired_packets"] == 0 and not bridge["sessions"]
        try:
            request(console, "/api/operator/bridge/work", token=TOKEN)
        except HTTPError as exc:
            assert exc.code == 404
        else:
            raise AssertionError("The operator proxy exposed worker-only work claims")
        assert "Mission control" in request(console, "/")
        assert "Open Mission Control" in request(agent, "/")
        assert "Blockers &amp; fixes" in request(console, "/recovery")
        assert "Autopilot &amp; recovery" in request(console, "/autopilot")
        assert "Sales &amp; LinkedIn" in request(console, "/growth")
        assert "Quality &amp; operations" in request(console, "/operations")
        ops = "/api/operator/operations"
        assert json.loads(request(console, f"{ops}/identity", token=TOKEN))["name"] == "smoke-operator"
        health_report = json.loads(request(console, f"{ops}/diagnostics", token=TOKEN))
        assert not health_report["production_mode"] and "worker_offline" in health_report["alerts"]
        assert json.loads(request(agent, "/ready"))["ready"] is True
        manual = json.loads(request(console, f"{ops}/manual", token=TOKEN, body={
            "product_id": product["id"], "check": "navigation", "revision": "a" * 40,
            "verdict": "pass", "notes": "Opened workspace and navigation through the local smoke run.",
        }))
        assert manual["kind"] == "manual" and manual["evidence"]["source"] == "operator"
        assert not json.loads(request(console, f"{ops}/overview", token=TOKEN))["load_configured"]
        recovery_goal = json.loads(request(console, f"{base}/goals", token=TOKEN, body={
            "title": "Recovery smoke goal", "product_id": product["id"], "workflow": "delivery", "priority": 1,
        }))
        worker = {"client_id": "smoke-worker", "hostname": "Smoke Windows", "meta": {"claude_present": True}}
        request(agent, "/api/bridge/heartbeat", token="b" * 44, body=worker)
        for role, artifacts in (
            ("tech_lead", {}),
            ("senior_dev", {"git_publish": {"published": True}, "revision": "c" * 40}),
            ("qa", {"dry_run": True}),
        ):
            request(console, f"{base}/tick", token=TOKEN, body={})
            packet = json.loads(request(agent, "/api/bridge/work?client_id=smoke-worker&protocol=2", token="b" * 44))["packet"]
            if packet is None:
                # The scheduler and manual tick share a single lock.
                time.sleep(0.1)
                request(console, f"{base}/tick", token=TOKEN, body={})
                packet = json.loads(request(agent, "/api/bridge/work?client_id=smoke-worker&protocol=2", token="b" * 44))["packet"]
            assert packet and packet["payload"]["phase"] == role, packet
            request(agent, "/api/bridge/work/result", token="b" * 44, lease=packet["lease"], body={
                "packet_id": packet["id"], "success": True, "stdout": "Observed role evidence in the browser fixture.",
                "artifacts": artifacts,
            })
        request(agent, "/api/bridge/heartbeat", token="b" * 44, body={
            **worker, "meta": {"claude_present": True, "dry_run": True},
        })
        for _ in range(10):
            request(console, f"{base}/tick", token=TOKEN, body={})
            status = json.loads(request(console, f"{base}/dashboard", token=TOKEN))
            if status["blockers"]:
                break
            time.sleep(0.1)
        assert status["blockers"][0]["id"] == recovery_goal["id"]
        assert not json.loads(request(console, f"{base}/dashboard?blocker_offset=1", token=TOKEN))["blockers"]
        if browser:
            subprocess.run(
                ["node", "node_modules/@playwright/test/cli.js", "test", "tests/operations.spec.ts",
                 "--workers=1", "--reporter=line", f"--output={temp / 'browser-results'}"],
                cwd=ROOT / "company-console", check=True, timeout=90,
                env={**os.environ, "CLOUDOPS_CONSOLE_BASE": f"http://127.0.0.1:{console}",
                     "CLOUDOPS_TEST_OPERATOR": TOKEN, "CLOUDOPS_TEST_VIEWER": VIEW_ONLY,
                     "CLOUDOPS_TEST_BLOCKER": str(recovery_goal["id"])},
            )
        print("Agent UI smoke passed: CSS, named access, diagnostics, reports, QA evidence, and recovery")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true", help="Also run the local Chromium interaction suite.")
    main(browser=parser.parse_args().browser)
