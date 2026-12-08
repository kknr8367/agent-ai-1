"""Build first, then run with the agent's Python environment. No live integrations required."""

import base64
import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

CONSOLE = Path(__file__).resolve().parents[1]
ROOT = CONSOLE.parent
OPERATOR, VIEWER = "workbench-smoke-operator", "workbench-smoke-viewer"


def fixture_agent(port):
    import uvicorn

    sys.path.insert(0, str(ROOT / "agent"))
    from app.api.workbench import brain, pg, sources

    # Replace only the external integrations. Auth, encryption, operator isolation,
    # persistence, routing, proxy methods and browser sessions run normally.
    def browse(token, page):
        assert token == "fixture-github"
        repo = "team/one" if page == 1 else "team/private"
        return {"repos": [{"full_name": repo, "private": True, "url": "https://github.com/" + repo}],
                "next_page": 2 if page == 1 else None}

    def repo(name, token):
        assert token == ("fixture-github" if name == "team/private" else None)
        return {"title": name, "url": "https://github.com/" + name, "text": "Repository evidence"}

    def answer(candidates, goal, packet):
        if goal == "Temporary failure":
            raise ValueError("Provider unavailable (fixture).")
        # A non-selected, separately saved provider key must never be attempted.
        assert [c["key"] for c in candidates] == ["fixture-selected"]
        expected = ["Release notes"] if goal == "Summarize this URL." else ["Release notes", "team/public", "team/private"]
        assert [s["title"] for s in packet] == expected
        return {"output": "The release notes report an improvement [1].", "provider": candidates[0]["provider"],
                "model": candidates[0]["model"]}

    def database(kind, key):
        assert kind == "password" and key == "fixture-pg"

    sources.github_repos = browse
    sources.github_source = repo
    sources.fetch_public = lambda url: {"title": "Release notes", "url": url, "text": "Release evidence"}
    brain.generate = answer
    brain.verify_key = lambda *args: None
    pg.check = database
    uvicorn.run("app.main:app", host="127.0.0.1", port=int(port), log_level="warning")


def main():
    if not (CONSOLE / ".next/BUILD_ID").is_file():
        raise SystemExit("Run npm ci && npm run build in company-console first.")
    start = runpy.run_path(str(ROOT / "scripts/smoke-ui.py"))["start"]
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        db = Path(tmp)
        rows = [{"name": role, "role": role, "sha256": hashlib.sha256(key.encode()).hexdigest()}
                for role, key in [("operator", OPERATOR), ("viewer", VIEWER)]]
        agent = start(stack, "fixture agent", tmp, [sys.executable, __file__, "--agent", "{port}"], "/health", {
            "AGENT_PRODUCTION_MODE": "false", "ENABLE_SCHEDULER": "false", "LEGACY_MISSION_ENABLED": "false",
            "AGENT_OPERATOR_KEYS": json.dumps(rows), "DATA_DIR": str(db / "data"), "LOGS_DIR": str(db / "logs"),
            "DATABASE_URL": f"sqlite:///{db / 'agent.db'}", "WORKSPACE_PATH": tmp,
            "WORKBENCH_VAULT_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
            "WORKBENCH_POSTGRES_TARGET": "postgresql://reader@fixture.example/research",
        })
        build = CONSOLE / ".next"
        shutil.copytree(build / "static", build / "standalone/.next/static", dirs_exist_ok=True)
        console = start(stack, "console", build / "standalone", ["node", "server.js"],
                        "/workbench", {"AGENT_URL": f"http://127.0.0.1:{agent}"})
        subprocess.run(["node", "node_modules/@playwright/test/cli.js", "test", "tests/workbench.spec.ts",
                        "--workers=1", "--reporter=line", f"--output={db / 'browser-results'}"],
                       cwd=CONSOLE, check=True, timeout=100, env={
                           **os.environ, "WORKBENCH_SMOKE_BASE": f"http://127.0.0.1:{console}",
                           "WORKBENCH_SMOKE_OPERATOR": OPERATOR, "WORKBENCH_SMOKE_VIEWER": VIEWER,
                       })


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--agent":
        fixture_agent(sys.argv[2])
    else:
        main()
