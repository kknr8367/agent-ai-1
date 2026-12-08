import subprocess
from pathlib import Path

import pytest

from bridge.bridge_client import BridgeClient, DEFAULT_CLAUDE_ARGS


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def test_bridge_never_accepts_permission_bypass_from_packets(tmp_path, monkeypatch):
    worker = BridgeClient("http://127.0.0.1:8080", "test", "test", str(tmp_path),
                          "claude", 1, 10, True, False, 5)
    monkeypatch.setattr(worker, "post_log", lambda *_: None)
    captured = {}

    def run(_prompt, _cwd, args, _packet_id):
        captured["args"] = args
        return {"success": True, "stdout": "ok", "artifacts": {}}

    monkeypatch.setattr(worker, "run_claude", run)
    worker._execute_packet({
        "mode": "write",
        "claude_args": ["-p", "--dangerously-skip-permissions"],
    }, 1, "unsafe legacy packet")
    assert captured["args"] == DEFAULT_CLAUDE_ARGS
    assert "--dangerously-skip-permissions" not in captured["args"]
    assert "Bash" not in ",".join(captured["args"])


def test_bridge_uses_disposable_checkout_and_never_publishes_failed_work(tmp_path, monkeypatch):
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "product").mkdir()
    original = repo / "product" / "README.md"
    original.write_text("committed")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Tests", "-c", "user.email=tests@example.com", "commit", "-qm", "seed")
    published_to = tmp_path / "origin"
    published_to.mkdir()
    git(published_to, "init", "--bare", "-q")
    git(repo, "remote", "add", "origin", str(published_to))
    original.write_text("operator's unrelated local change")
    bridge = BridgeClient("http://127.0.0.1:8080", "test", "test", str(original.parent),
                          "claude", 1, 10, False, True, 5)
    monkeypatch.setattr(bridge, "post_log", lambda *_: None)
    workdirs = []

    def run(_prompt, cwd, args, _packet_id):
        work = Path(cwd)
        workdirs.append(work)
        assert work != original.parent
        readme = work / original.name
        assert readme.read_text() == "committed"
        if _packet_id == 4:
            assert "--restricted" in args and "Bash" not in args
            (work.parent / "outside-product.txt").write_text("do not publish")
            return {"success": True, "stdout": "Attempted out-of-scope change"}
        if "Read,Glob,Grep" in args:
            return {"success": True, "stdout": "Read-only report"}
        readme.write_text("generated change")
        return {"success": _packet_id == 3, "stdout": "Implementation result"}

    monkeypatch.setattr(bridge, "run_claude", run)
    payload = {"git": {"branch": "autodev/test"}}
    report = bridge._execute_packet({**payload, "mode": "report"}, 1, "report")
    assert report["success"] and "git_publish" not in report["artifacts"]
    failed = bridge._execute_packet(payload, 2, "failed")
    assert not failed["success"] and "git_publish" not in failed["artifacts"]
    with pytest.raises(ValueError, match="registered product"):
        bridge._execute_packet({**payload, "phase": "defensive_fix"}, 4, "out-of-scope")
    with pytest.raises(ValueError, match="autodev/"):
        bridge._execute_packet({"protocol": 2, "git": {"branch": "main"}}, 5, "invalid target")
    written = bridge._execute_packet(payload, 3, "publish")
    assert written["artifacts"]["git_publish"]["published"]
    assert subprocess.check_output(
        ["git", f"--git-dir={published_to}", "show", "refs/heads/autodev/test:product/README.md"], text=True,
    ).strip() == "generated change"
    assert original.read_text() == "operator's unrelated local change"
    assert len(set(workdirs)) == 4 and not any(p.exists() for p in workdirs)


def test_bridge_runs_fixed_verification_commands_without_agent_secrets(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    import bridge.bridge_client as module

    worker = BridgeClient("http://127.0.0.1:8080", "test", "test", None, "claude",
                          1, 10, False, False, 5)
    monkeypatch.setattr(worker, "post_log", lambda *_: None)
    monkeypatch.setattr(module.shutil, "which", lambda name: name)
    monkeypatch.setenv("BRIDGE_QA_ENABLED", "1")
    monkeypatch.setenv("BRIDGE_TOKEN", "never-include-in-test-subprocess")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/smoke-ui.py").touch()
    calls = []

    def run(command, **kwargs):
        assert "BRIDGE_TOKEN" not in kwargs["env"]
        calls.append(command)
        return nullcontext(SimpleNamespace(returncode=0, poll=lambda: 0))

    monkeypatch.setattr(module.subprocess, "Popen", run)
    result = worker._quality_checks(tmp_path, 1)
    assert result["success"] and len(result["artifacts"]["checks"]) == len(calls) == 6
    assert calls[0][1:3] == ["-m", "pytest"]
    assert calls[-1][-2:] == ["scripts/smoke-ui.py", "--browser"]


def test_bridge_advertises_qa_and_fences_rejected_leases(monkeypatch):
    import json
    import httpx

    worker = BridgeClient("http://127.0.0.1:8080", "test", "test", None, "claude",
                          1, 10, False, False, 5)
    monkeypatch.setattr(worker, "_qa_enabled", lambda: True)
    monkeypatch.setattr(worker, "_claude_version", lambda: "test")
    worker._leases[23] = "prior-lease"

    def respond(request):
        if request.url.path.endswith("/heartbeat"):
            assert json.loads(request.content)["meta"]["qa_enabled"] is True
            return httpx.Response(200, json={"ok": True})
        if request.url.path.endswith("/renew"):
            assert json.loads(request.content) == {"23": "prior-lease"}
            return httpx.Response(200, json={"renewed": []})
        assert request.url.params["qa"] == "true"
        assert request.url.params.get_list("exclude") == ["23"]
        return httpx.Response(200, json={"packets": []})

    worker.http.close()
    with httpx.Client(base_url=worker.agent_url, transport=httpx.MockTransport(respond)) as http:
        worker.http = http
        worker.heartbeat()
        assert worker._lease_lost(23)
        assert worker.claim() == []


def test_standalone_target_uses_trusted_worker_side_qa(tmp_path, monkeypatch):
    import sys

    target = tmp_path / "target"
    target.mkdir()
    (target / ".git").mkdir()
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    suite = tmp_path / "verify.py"
    suite.write_text("from pathlib import Path\nassert Path.cwd().name == 'candidate'\n")
    worker = BridgeClient("http://127.0.0.1:8080", "test", "test", str(target),
                          "claude", 1, 10, False, False, 5)
    monkeypatch.setattr(worker, "post_log", lambda *_: None)
    monkeypatch.setenv("BRIDGE_QA_ENABLED", "1")
    monkeypatch.setenv("BRIDGE_QA_PYTHON", sys.executable)
    monkeypatch.setenv("BRIDGE_TARGET_QA_SCRIPT", str(suite))
    assert worker._qa_enabled()
    result = worker._quality_checks(candidate, 1, candidate)
    assert result["success"]
    assert [(check["id"], check["exit_code"]) for check in result["artifacts"]["checks"]] == [("target_qa", 0)]
    nested = target / "verify.py"
    nested.touch()
    monkeypatch.setenv("BRIDGE_TARGET_QA_SCRIPT", str(nested))
    with pytest.raises(ValueError, match="outside the target checkout"):
        worker._quality_checks(candidate, 1, candidate)


def test_mcp_tools_are_operator_allowlisted_and_never_given_to_writers(tmp_path, monkeypatch):
    import json

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"playwright": {"command": "npx"}}}))
    monkeypatch.setenv("BRIDGE_MCP_CONFIG", str(config))
    monkeypatch.setenv("BRIDGE_MCP_TOOLS", "mcp__playwright__browser_snapshot")
    monkeypatch.setenv("BRIDGE_UI_AUDIT_URL", "https://staging.example.test")
    worker = BridgeClient("http://127.0.0.1:8080", "test", "test", str(workspace),
                          "claude", 1, 10, True, False, 5)
    monkeypatch.setattr(worker, "post_log", lambda *_: None)
    calls = []
    monkeypatch.setattr(worker, "run_claude", lambda prompt, _cwd, args, _id: calls.append((prompt, args)) or
                        {"success": True, "stdout": "ok", "artifacts": {}})

    worker._execute_packet({"mode": "report", "protocol": 2, "phase": "ui_auditor"}, 1, "ui audit")
    prompt, args = calls[-1]
    assert args[args.index("--mcp-config") + 1] == str(config.resolve())
    assert args[args.index("--allowedTools") + 1] == "mcp__playwright__browser_snapshot"
    assert "mcp__*" not in args and "Edit" not in ",".join(args)
    assert "https://staging.example.test" in prompt

    worker._execute_packet({"mode": "write", "protocol": 2, "phase": "senior_dev"}, 2, "write")
    _, args = calls[-1]
    assert "--mcp-config" not in args and args[args.index("--disallowedTools") + 1] == "mcp__*"
    worker._execute_packet({"mode": "report", "protocol": 2, "phase": "sales"}, 3, "not an audit role")
    assert "--mcp-config" not in calls[-1][1]
    assert worker._capabilities()["mcp"]["servers"] == ["playwright"]

    for variable, value in (("BRIDGE_MCP_PHASES", "ui_auditor,senior_dev"),
                            ("BRIDGE_MCP_TOOLS", "mcp__github__get_file_contents"),
                            ("BRIDGE_MCP_TOOLS", "mcp__*")):
        with monkeypatch.context() as scoped:
            scoped.setenv(variable, value)
            with pytest.raises(ValueError):
                worker._execute_packet({"mode": "report", "protocol": 2, "phase": "ui_auditor"}, 4, "bad config")
            assert "error" in worker._capabilities()["mcp"]


def test_security_gates_run_in_fixed_order_and_fail_closed(tmp_path, monkeypatch):
    import bridge.bridge_client as bridge_module

    monkeypatch.setattr(bridge_module.shutil, "which", lambda name: f"/opt/bin/{name}")
    monkeypatch.setenv("BRIDGE_SECURITY_CHECKS", "sast,secret_scan,dependency_audit")
    commands = BridgeClient._security_commands(tmp_path)
    assert [name for name, *_ in commands] == ["secret_scan", "sast", "dependency_audit"]
    assert commands[0][2][:2] == ["/opt/bin/gitleaks", "dir"] and "--redact" in commands[0][2]
    assert "--error" in commands[1][2]

    monkeypatch.setenv("BRIDGE_SECURITY_CHECKS", "dast_baseline")
    with pytest.raises(ValueError, match="BRIDGE_ZAP_TARGET"):
        BridgeClient._security_commands(tmp_path)
    monkeypatch.setenv("BRIDGE_ZAP_TARGET", "https://user:pw@staging.example.test")
    with pytest.raises(ValueError, match="without embedded credentials"):
        BridgeClient._security_commands(tmp_path)
    monkeypatch.setenv("BRIDGE_ZAP_TARGET", "https://staging.example.test")
    assert BridgeClient._security_commands(tmp_path)[0][2][-2:] == ["-t", "https://staging.example.test"]

    monkeypatch.setattr(bridge_module.shutil, "which", lambda _name: None)
    monkeypatch.setenv("BRIDGE_SECURITY_CHECKS", "secret_scan")
    with pytest.raises(ValueError, match="not installed"):
        BridgeClient._security_commands(tmp_path)
    monkeypatch.setenv("BRIDGE_SECURITY_CHECKS", "port_scan")
    with pytest.raises(ValueError, match="Unknown"):
        BridgeClient._security_commands(tmp_path)
