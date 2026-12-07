import asyncio
import importlib.util
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.services import operations


def test_load_hits_only_configured_path_and_reports_observed_failures(monkeypatch):
    seen = []

    def handle(request):
        seen.append((request.method, request.url.path))
        return httpx.Response(200 if len(seen) == 1 else 503)

    monkeypatch.setitem(operations.PROFILES, "smoke", (2, 1))
    monkeypatch.setattr(operations, "REQUEST_SPACING", 0)
    stats = asyncio.run(operations.measure("https://staging.invalid/ready", "smoke", httpx.MockTransport(handle)))
    assert seen == [("GET", "/ready"), ("GET", "/ready")]
    assert {k: stats[k] for k in ("observed", "succeeded", "failed", "not_observed")} == {
        "observed": 2, "succeeded": 1, "failed": 1, "not_observed": 0,
    }
    assert stats["p95_response_headers_ms"] is not None


@pytest.mark.skipif(os.name == "nt", reason="VM housekeeping uses Linux file descriptors")
def test_disk_cleanup_is_non_recursive_and_never_touches_symlinks_or_evidence(tmp_path):
    scratch = tmp_path / "ops-scratch"
    scratch.mkdir()
    database = tmp_path / "agent.db"
    database.write_text("persistent")
    (scratch / "load-db.tmp").symlink_to(database)
    (scratch / "load-nested.tmp").mkdir()
    nested = scratch / "load-nested.tmp/report-data.tmp"
    nested.write_text("nested")
    old = scratch / "report-stale.tmp"
    old.write_text("disposable")
    other = scratch / "other.db"
    other.write_text("do not remove")
    new = scratch / "report-new.tmp"
    new.write_text("in progress")
    hard_link = scratch / "load-hardlink.tmp"
    os.link(database, hard_link)
    for path in (old, other, nested, hard_link):
        os.utime(path, (0, 0))
    preview = operations.purge_scratch(tmp_path, preview=True)
    assert preview["candidates"] == 1 and preview["removed"] == 0 and old.exists()
    assert operations.purge_scratch(tmp_path, preview=False)["removed"] == 1
    assert not old.exists() and new.exists() and nested.exists() and other.exists() and hard_link.exists()
    assert database.read_text() == "persistent" and (scratch / "load-db.tmp").is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="Release runner is hosted on the Linux VM")
def test_release_runner_checks_revision_and_archives_only_reviewed_git_files(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    script = repo / "deploy/cloudrun/deploy.sh"
    script.parent.mkdir(parents=True)
    script.write_text(
        'test ! -e untracked || exit 1\n'
        'test -z "$OPS_RELEASE_RUNNER_TOKEN" || exit 2\n'
        'printf \'%s\\n\' \'{"state":"staged","environment":"staging","release":"co-2612071200-abcdef"}\'\n'
    )
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Tests", "-c", "user.email=tests@example.com",
                    "commit", "-qm", "seed"], check=True)
    (repo / "untracked").write_text("never deploy this")
    script.write_text("exit 99\n")  # release must use tracked content
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    path = Path(__file__).resolve().parents[2] / "deploy/cloudrun/run-request.py"
    spec = importlib.util.spec_from_file_location("vm_run_request", path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    opts = {"environment": "staging", "mode": "stage", "revision": head}
    args = SimpleNamespace(allow_prod=False, checkout=repo, config=tmp_path / "release.json",
                           project="example-test", region="us-central1")
    monkeypatch.setenv("OPS_RELEASE_RUNNER_TOKEN", "vm-secret")
    with pytest.raises(ValueError, match="request requires"):
        runner.release(opts, args, "a" * 40)
    assert runner.release(opts, args, head) == "co-2612071200-abcdef"
