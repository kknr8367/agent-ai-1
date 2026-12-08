#!/usr/bin/env python3
"""
Production laptop bridge for Claude Code.

Outbound-only client: heartbeat → claim work → stream logs → run `claude` CLI →
submit result (+ git diff artifacts). Designed for IAP-tunneled agent VMs.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
log = logging.getLogger("bridge")

DEFAULT_CLAUDE_ARGS = [
    "-p",
    "--output-format",
    "text",
    "--restricted",
    "--no-session-persistence",
    "--tools",
    "Read,Glob,Grep,Edit,Write",
    "--disallowedTools",
    "mcp__*",
    "--permission-mode",
    "acceptEdits",
    "--strict-mcp-config",
]

# MCP tools are opt-in on the worker, explicitly named, and limited to read-only
# audit roles. A work packet can never enable them, and file-writing roles never
# receive them, so content seen in a browser cannot steer code changes directly.
MCP_TOOL = re.compile(r"mcp__([A-Za-z0-9-]+(?:_[A-Za-z0-9-]+)*)__[A-Za-z0-9-]+(?:_[A-Za-z0-9-]+)*")
WRITER_PHASES = frozenset({"senior_dev", "continuous_dev", "defensive_fix", "test_author"})
DEFAULT_MCP_PHASES = "code_auditor,ui_auditor"
SECURITY_CHECK_IDS = ("secret_scan", "sast", "dependency_audit", "dast_baseline")


def http_url(value: str | None, name: str) -> str:
    parts = urlsplit(value or "")
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ValueError(f"{name} must be an http(s) URL without embedded credentials.")
    return value or ""


def mcp_settings() -> dict[str, Any] | None:
    config, tools = env("BRIDGE_MCP_CONFIG"), env("BRIDGE_MCP_TOOLS")
    if not config and not tools:
        return None
    if not (config and tools):
        raise ValueError("Set both BRIDGE_MCP_CONFIG and BRIDGE_MCP_TOOLS to enable MCP tools.")
    path = Path(config)
    if not path.is_absolute() or not path.is_file():
        raise ValueError("BRIDGE_MCP_CONFIG must be an absolute path to an operator-owned MCP config file.")
    try:
        servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers")
    except (OSError, ValueError, AttributeError):
        servers = None
    if not isinstance(servers, dict) or not servers:
        raise ValueError("BRIDGE_MCP_CONFIG must define at least one entry under mcpServers.")
    names = [name.strip() for name in tools.split(",") if name.strip()]
    if not names:
        raise ValueError("BRIDGE_MCP_TOOLS must list at least one tool.")
    for name in names:
        match = MCP_TOOL.fullmatch(name)
        if not match or match.group(1) not in servers:
            raise ValueError(f"BRIDGE_MCP_TOOLS entry {name!r} must be mcp__<configured server>__<tool>.")
    phases = {phase.strip() for phase in (env("BRIDGE_MCP_PHASES") or DEFAULT_MCP_PHASES).split(",") if phase.strip()}
    if phases & WRITER_PHASES:
        raise ValueError("MCP tools are never enabled for file-writing roles.")
    return {"config": path.resolve(), "tools": names, "phases": phases, "servers": sorted(servers)}


def security_check_names() -> list[str]:
    names = [name.strip() for name in (env("BRIDGE_SECURITY_CHECKS") or "").split(",") if name.strip()]
    unknown = sorted(set(names) - set(SECURITY_CHECK_IDS))
    if unknown:
        raise ValueError(f"Unknown BRIDGE_SECURITY_CHECKS: {', '.join(unknown)}")
    return [name for name in SECURITY_CHECK_IDS if name in names]


def env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def stop_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


class BridgeClient:
    def __init__(
        self,
        agent_url: str,
        token: str,
        client_id: str,
        workspace: str | None,
        claude_bin: str,
        poll_seconds: float,
        heartbeat_seconds: float,
        dry_run: bool,
        require_claude: bool,
        max_backoff: float,
    ):
        self.agent_url = agent_url.rstrip("/")
        self.token = token
        self.client_id = client_id
        self.workspace = workspace
        self.claude_bin = claude_bin
        self.poll_seconds = poll_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.dry_run = dry_run
        self.require_claude = require_claude
        self.max_backoff = max_backoff
        self.workers = max(1, min(8, int(env("BRIDGE_WORKERS", "1") or 1)))
        self._last_heartbeat = 0.0
        self._stop = threading.Event()
        self._busy = False
        self._inflight = 0
        self._leases: dict[int, str] = {}
        self._lost_leases: set[int] = set()
        self._lock = threading.Lock()
        self._git_lock = threading.Lock()
        self._writer_lock = threading.Lock()
        self.http = httpx.Client(
            base_url=self.agent_url,
            headers={"Authorization": f"Bearer {self.token}", "X-Bridge-Client": self.client_id},
            timeout=httpx.Timeout(30.0, read=120.0),
            follow_redirects=False,
        )

    def stop(self, *_args: Any) -> None:
        log.info("shutdown signal received")
        self._stop.set()

    def _with_retry(self, fn, label: str) -> Any:
        delay = 1.0
        while not self._stop.is_set():
            try:
                return fn()
            except (httpx.HTTPError, OSError) as exc:
                log.error("%s failed: %s — backoff %.1fs", label, exc, delay)
                self._stop.wait(delay)
                delay = min(delay * 2, self.max_backoff)
        return None

    def heartbeat(self) -> None:
        def _do() -> None:
            claude_path = shutil.which(self.claude_bin)
            payload = {
                "client_id": self.client_id,
                "hostname": platform.node(),
                "meta": {
                    "platform": platform.platform(),
                    "claude_bin": self.claude_bin,
                    "claude_path": claude_path,
                    "claude_present": bool(claude_path),
                    "claude_version": self._claude_version() if claude_path else None,
                    "dry_run": self.dry_run,
                    "qa_enabled": not self.dry_run and self._qa_enabled(),
                    **self._capabilities(),
                    "workspace": self.workspace,
                    "busy": self._busy,
                    "inflight": self._inflight,
                    "workers": self.workers,
                    "power": self.workers > 1,
                    "pid": os.getpid(),
                },
            }
            r = self.http.post("/api/bridge/heartbeat", json=payload)
            r.raise_for_status()
            self._last_heartbeat = time.monotonic()
            with self._lock:
                leases = dict(self._leases)
            if leases:
                renewed = self.http.post("/api/bridge/renew", json=leases, timeout=10.0)
                renewed.raise_for_status()
                confirmed = set(renewed.json().get("renewed", []))
                with self._lock:
                    self._lost_leases.update(pid for pid, lease in leases.items() if self._leases.get(pid) == lease
                                             and pid not in confirmed)
            log.info("heartbeat ok (claude=%s)", "yes" if claude_path else "NO")

        self._with_retry(_do, "heartbeat")

    @lru_cache(maxsize=1)
    def _claude_version(self) -> str | None:
        try:
            out = subprocess.run(
                [self.claude_bin, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            return (out.stdout or out.stderr or "").strip()[:200] or None
        except Exception:  # noqa: BLE001
            return None

    def maybe_heartbeat(self) -> None:
        if time.monotonic() - self._last_heartbeat >= self.heartbeat_seconds:
            self.heartbeat()

    @staticmethod
    def _capabilities() -> dict[str, Any]:
        caps: dict[str, Any] = {}
        try:
            caps["security_checks"] = security_check_names()
        except ValueError as exc:
            caps.update(security_checks=[], security_error=str(exc))
        try:
            mcp = mcp_settings()
            caps["mcp"] = ({"servers": mcp["servers"], "phases": sorted(mcp["phases"]), "tools": len(mcp["tools"])}
                           if mcp else {"servers": []})
        except ValueError as exc:
            caps["mcp"] = {"servers": [], "error": str(exc)}
        return caps

    def _mcp_for(self, phase: str | None) -> dict[str, Any] | None:
        settings = mcp_settings()
        if not settings or phase not in settings["phases"]:
            return None
        if self.workspace and settings["config"].is_relative_to(self._repo_root(self.workspace).resolve()):
            raise ValueError("BRIDGE_MCP_CONFIG must be outside the target checkout.")
        return settings

    @staticmethod
    def _qa_enabled() -> bool:
        npm = "npm.cmd" if os.name == "nt" else "npm"
        python = env("BRIDGE_QA_PYTHON") or sys.executable
        custom = env("BRIDGE_TARGET_QA_SCRIPT")
        return env("BRIDGE_QA_ENABLED") == "1" and bool(shutil.which(python)) and (
            Path(custom).is_absolute() and Path(custom).is_file()
            if custom else bool(shutil.which(npm) and shutil.which("node"))
        )

    def _lease_lost(self, packet_id: int) -> bool:
        with self._lock:
            return packet_id in self._lost_leases

    def claim(self, limit: int = 1) -> list[dict[str, Any]]:
        def _do() -> list[dict[str, Any]]:
            with self._lock:
                active = list(self._leases)
            r = self.http.get(
                "/api/bridge/work",
                params={"client_id": self.client_id, "limit": limit, "protocol": 2,
                        "qa": not self.dry_run and self._qa_enabled(), "exclude": active},
            )
            r.raise_for_status()
            data = r.json()
            packets = data.get("packets") or []
            if not packets and data.get("packet"):
                packets = [data["packet"]]
            return packets

        return self._with_retry(_do, "claim") or []

    def post_log(self, packet_id: int, line: str, stream: str = "stdout") -> None:
        self.post_logs(packet_id, [line], stream)

    def post_logs(self, packet_id: int, lines: list[str], stream: str) -> None:
        headers = self._lease_headers(packet_id)
        records = [{"line": line[:8000], "stream": stream, "ts": time.time()} for line in lines]
        # Older control planes accept only a single log object.
        batches = [records] if headers else records
        try:
            for batch in batches:
                self.http.post(
                    f"/api/bridge/work/{packet_id}/logs", json=batch, headers=headers, timeout=10.0,
                )
        except Exception as exc:  # noqa: BLE001
            log.debug("log post failed: %s", exc)

    def submit(self, packet_id: int, result: dict[str, Any]) -> None:
        body = {
            "packet_id": packet_id,
            "success": bool(result.get("success")),
            "stdout": (result.get("stdout") or "")[:200_000],
            "stderr": (result.get("stderr") or "")[:50_000],
            "exit_code": int(result.get("exit_code", 0)),
            "artifacts": result.get("artifacts") or {},
        }

        def _do() -> None:
            r = self.http.post("/api/bridge/work/result", json=body, headers=self._lease_headers(packet_id))
            if r.status_code == 409:
                log.warning("packet %s result discarded: claim expired", packet_id)
                return
            r.raise_for_status()

        self._with_retry(_do, "submit")

    def _lease_headers(self, packet_id: int) -> dict[str, str]:
        with self._lock:
            lease = self._leases.get(packet_id)
        return {"X-Work-Lease": lease} if lease else {}

    def _git_artifacts(self, workdir: str) -> dict[str, Any]:
        arts: dict[str, Any] = {}
        if not shutil.which("git") or not (Path(workdir) / ".git").exists() and not (
            Path(workdir).parent / ".git"
        ).exists():
            # climb for monorepo root
            root = Path(workdir)
            found = None
            for p in [root, *root.parents]:
                if (p / ".git").exists():
                    found = p
                    break
            if not found:
                return arts
            cwd = str(found)
        else:
            cwd = workdir
        try:
            status = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            diff = subprocess.run(
                ["git", "diff", "--stat"],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            arts["git_status"] = status.stdout[-4000:]
            arts["git_diff_stat"] = diff.stdout[-4000:]
            arts["git_cwd"] = cwd
        except Exception as exc:  # noqa: BLE001
            arts["git_error"] = str(exc)
        return arts

    def _build_cmd(self, prompt: str, claude_args: list[str]) -> list[str]:
        args = list(claude_args) if claude_args else list(DEFAULT_CLAUDE_ARGS)
        # Normalize: ensure -p / --print mode with prompt attached
        if "-p" not in args and "--print" not in args:
            args = ["-p", prompt, *args]
        elif "-p" in args:
            idx = args.index("-p")
            if idx + 1 >= len(args) or args[idx + 1].startswith("-"):
                args.insert(idx + 1, prompt)
            else:
                args[idx + 1] = prompt
        else:
            # --print without -p: append prompt
            args.append(prompt)
        return [self.claude_bin, *args]

    def run_claude(self, prompt: str, cwd: str, claude_args: list[str], packet_id: int) -> dict[str, Any]:
        workdir = cwd
        Path(workdir).mkdir(parents=True, exist_ok=True)

        claude_path = shutil.which(self.claude_bin)
        if self.dry_run:
            msg = f"[dry-run] {self.claude_bin} cwd={workdir}; Claude Code did not run.\n"
            self.post_log(packet_id, msg)
            return {
                "success": True,
                "stdout": msg,
                "stderr": "",
                "exit_code": 0,
                "artifacts": {"dry_run": True, **self._git_artifacts(workdir)},
            }

        if not claude_path:
            err = (
                f"Claude Code binary '{self.claude_bin}' not found on PATH. "
                "Install Claude Code CLI and ensure `claude --version` works."
            )
            self.post_log(packet_id, err, "stderr")
            if self.require_claude:
                return {
                    "success": False,
                    "stdout": "",
                    "stderr": err,
                    "exit_code": 127,
                    "artifacts": {"claude_missing": True},
                }
            return {
                "success": True,
                "stdout": f"[no-claude-fallback] {err}\n",
                "stderr": "",
                "exit_code": 0,
                "artifacts": {"claude_missing": True, "soft_fallback": True},
            }

        # Send user/model text as data. Windows npm launchers may be .cmd files;
        # input must not be interpreted by the command-line parser.
        cmd = self._build_cmd("Follow the CloudOps task supplied on standard input.", claude_args)
        self.post_log(packet_id, f"Starting Claude Code (cwd={workdir})")
        log.info("running claude packet=%s cwd=%s", packet_id, workdir)

        timeout = int(env("BRIDGE_TIMEOUT_SECONDS", "3600") or 3600)
        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []
        child_env = {key: value for key, value in os.environ.items() if key.upper() not in {
            "BRIDGE_TOKEN", "API_TOKEN", "OPS_RELEASE_RUNNER_TOKEN", "ANTHROPIC_API_KEY",
        }}

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=workdir,
                env=child_env,
                start_new_session=os.name != "nt",
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )

            def _pump(stream, chunks: list[str], name: str) -> None:
                assert stream is not None
                batch = []
                last_flush = 0.0
                for line in stream:
                    chunks.append(line)
                    batch.append(line.rstrip("\n"))
                    if len(batch) >= 24 or time.monotonic() - last_flush > 0.75:
                        self.post_logs(packet_id, batch, name)
                        batch.clear()
                        last_flush = time.monotonic()
                if batch:
                    self.post_logs(packet_id, batch, name)

            t_out = threading.Thread(target=_pump, args=(proc.stdout, stdout_chunks, "stdout"), daemon=True)
            t_err = threading.Thread(target=_pump, args=(proc.stderr, stderr_chunks, "stderr"), daemon=True)
            t_out.start()
            t_err.start()

            def _write_input() -> None:
                try:
                    assert proc.stdin is not None
                    with proc.stdin:
                        proc.stdin.write(prompt)
                except OSError:
                    pass  # The exit code reports an early CLI failure.

            t_in = threading.Thread(target=_write_input, daemon=True)
            t_in.start()
            deadline = time.monotonic() + timeout
            interrupted = False
            while proc.poll() is None:
                if self._stop.is_set() or self._lease_lost(packet_id):
                    stop_process(proc)
                    stderr_chunks.append("Claude Code stopped: worker shutdown or expired lease.\n")
                    interrupted = True
                    break
                if time.monotonic() > deadline:
                    stop_process(proc)
                    stderr_chunks.append("claude timed out\n")
                    interrupted = True
                    break
                time.sleep(0.5)

            t_out.join(timeout=5)
            t_err.join(timeout=5)
            t_in.join(timeout=5)
            code = proc.returncode if proc.poll() is not None and not interrupted else 124
            arts = {
                "cmd0": cmd[0],
                "claude_version": self._claude_version(),
                **self._git_artifacts(workdir),
            }
            return {
                "success": code == 0,
                "stdout": "".join(stdout_chunks),
                "stderr": "".join(stderr_chunks),
                "exit_code": code,
                "artifacts": arts,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "success": False,
                "stdout": "".join(stdout_chunks),
                "stderr": str(exc),
                "exit_code": 1,
                "artifacts": {},
            }

    def _repo_root(self, workdir: str) -> Path:
        root = Path(workdir).resolve()
        for p in [root, *root.parents]:
            if (p / ".git").exists():
                return p
        return root

    @staticmethod
    def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, timeout=120, check=check
        )

    def git_prepare(
        self, workdir: str, git_cfg: dict[str, Any], checkout: Path, revision: str | None
    ) -> tuple[Path, Path, str]:
        """Create a detached, packet-owned checkout without changing the operator's clone."""
        branch = git_cfg.get("branch") or "autodev/cloudops"
        root = self._repo_root(workdir)
        if not (root / ".git").exists():
            raise ValueError("BRIDGE_WORKSPACE must be inside the Windows Git clone")
        self._git(root, "check-ref-format", f"refs/heads/{branch}")
        if revision is not None and not re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", revision):
            raise ValueError("Invalid pinned git revision")
        remote_exists = self._git(root, "remote", "get-url", "origin", check=False).returncode == 0
        if remote_exists:
            self._git(root, "fetch", "--prune", "origin")
        elif git_cfg.get("auto_push", True):
            raise ValueError("Set the origin remote in the Windows Git clone")
        remote_ref = f"refs/remotes/origin/{branch}"
        base = revision or (
            remote_ref if self._git(root, "rev-parse", "--verify", remote_ref, check=False).returncode == 0
            else "HEAD"
        )
        commit = self._git(root, "rev-parse", "--verify", f"{base}^{{commit}}").stdout.strip()
        self._git(root, "worktree", "add", "--detach", str(checkout), commit)
        relative = Path(workdir).resolve().relative_to(root)
        return root, checkout / relative, commit

    def git_publish(self, workdir: str, git_cfg: dict[str, Any], packet_id: int, task_title: str, base: str) -> dict[str, Any]:
        """Commit + push Claude Code changes so the GCP VM can pull."""
        info: dict[str, Any] = {"published": False}
        if not git_cfg or not git_cfg.get("auto_commit", True):
            return {**info, **self._git_artifacts(workdir)}
        root = self._repo_root(workdir)
        branch = git_cfg.get("branch") or "autodev/cloudops"
        author_name = git_cfg.get("author_name") or "CloudOps Autodev"
        author_email = git_cfg.get("author_email") or "autodev@localhost"
        env_git = {
            **os.environ,
            "GIT_AUTHOR_NAME": author_name,
            "GIT_AUTHOR_EMAIL": author_email,
            "GIT_COMMITTER_NAME": author_name,
            "GIT_COMMITTER_EMAIL": author_email,
        }
        st = self._git(root, "status", "--porcelain")
        head = self._git(root, "rev-parse", "HEAD").stdout.strip()
        if not st.stdout.strip() and head == base:
            self.post_log(packet_id, "git: no local changes to commit")
            info["clean"] = True
            return {**info, **self._git_artifacts(workdir)}

        self._git(root, "merge-base", "--is-ancestor", base, head)
        self._git(root, "add", "-A")
        msg = f"autodev: {task_title or 'Claude Code packet'} [{branch}]"
        commit = subprocess.run(
            ["git", "commit", "-m", msg],
            cwd=str(root),
            capture_output=True,
            text=True,
            env=env_git,
            timeout=60,
            check=True,
        ) if st.stdout.strip() else None
        info["commit_code"] = commit.returncode if commit else 0
        info["revision"] = self._git(root, "rev-parse", "HEAD").stdout.strip()
        # Objective, git-derived list of changed paths for this publish — never the
        # model's self-report — so a production auto-promotion policy can check for
        # protected-path overlap without trusting agent output.
        changed = self._git(root, "diff", "--name-only", base, info["revision"], check=False)
        lines = [line for line in changed.stdout.splitlines() if line]
        info["changed_paths"] = lines[:500]
        info["changed_paths_truncated"] = len(lines) > 500

        if git_cfg.get("auto_push", True):
            push = subprocess.run(
                ["git", "push", "origin", "HEAD:refs/heads/" + branch],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            info["push_code"] = push.returncode
            info["published"] = push.returncode == 0
            self.post_log(
                packet_id,
                f"git push origin {branch} exit={push.returncode}",
                "stdout" if push.returncode == 0 else "stderr",
            )
        return {**info, **self._git_artifacts(workdir)}

    def _brain_for(self, packet_brain: str | None) -> str:
        """Resolve which brain runs a packet. The operator's own env is the trust
        boundary: the control-plane's per-mission choice is honored only when the
        operator opts in with BRIDGE_ALLOW_PACKET_BRAIN. Otherwise BRIDGE_BRAIN
        (operator default) decides, exactly as in B1."""
        allow = env("BRIDGE_ALLOW_PACKET_BRAIN", "").lower() in {"1", "true", "yes"}
        if allow and packet_brain in {"byo_provider", "claude_code_subscription"}:
            return packet_brain
        return "byo_provider" if env("BRIDGE_BRAIN") == "byo_provider" else "claude_code_subscription"

    def _run_brain(self, prompt: str, cwd: str, claude_args: list[str], packet_id: int,
                   mode: str, packet_brain: str | None = None) -> dict[str, Any]:
        """Dispatch the innermost coding step: Claude Code, or the bring-your-own
        provider loop. Same worktree, same git_publish / quality checks either way."""
        if self._brain_for(packet_brain) == "byo_provider":
            from byo_agent import run_byo_agent  # lazy: no httpx for claude-only workers
            return run_byo_agent(prompt, cwd, packet_id, mode,
                                 post_log=lambda m, s="stdout": self.post_log(packet_id, m, s))
        return self.run_claude(prompt, cwd, claude_args, packet_id)

    def _execute_packet(self, payload: dict[str, Any], packet_id: int, title: str) -> dict[str, Any]:
        cwd = self.workspace or payload.get("cwd") or os.getcwd()
        if self.workspace and payload.get("workspace_subdir"):
            workspace = Path(self.workspace).resolve()
            scoped = (workspace / payload["workspace_subdir"]).resolve()
            if not scoped.is_relative_to(workspace):
                raise ValueError("Work packet path leaves the configured CloudOps workspace")
            cwd = str(scoped)
        mode = payload.get("mode", "write")
        packet_brain = payload.get("brain")
        git_cfg = payload.get("git") or {}
        prompt = payload.get("prompt") or ""
        # The control plane is not a trust boundary for CLI permission flags.
        # Derive the bridge command from the packet mode and protocol instead of
        # executing caller-supplied arguments. This also protects old queued
        # packets created by releases that used bypassPermissions.
        claude_args = list(DEFAULT_CLAUDE_ARGS)
        scoped_writer = mode == "write" and (payload.get("protocol") == 2 or
                                             payload.get("phase") in {"defensive_fix", "continuous_dev"})
        if scoped_writer and not (git_cfg.get("branch") or "autodev/cloudops").startswith("autodev/"):
            raise ValueError("Company work must publish to an autodev/ candidate branch")
        if mode == "report" or (mode == "verify" and payload.get("protocol") == 2):
            tools = "Read,Glob,Grep"
            if payload.get("phase") in {"research", "agent_adopter"}:
                tools += ",WebSearch,WebFetch"
            claude_args = ["-p", "--output-format", "text", "--restricted", "--no-session-persistence",
                           "--tools", tools, "--disallowedTools", "mcp__*", "--strict-mcp-config"]
            mcp = self._mcp_for(payload.get("phase")) if mode == "report" else None
            if mcp:
                claude_args = ["-p", "--output-format", "text", "--restricted", "--no-session-persistence",
                               "--tools", tools, "--mcp-config", str(mcp["config"]), "--strict-mcp-config",
                               "--allowedTools", ",".join(mcp["tools"])]
            if payload.get("phase") == "ui_auditor":
                if mcp and env("BRIDGE_UI_AUDIT_URL"):
                    target = http_url(env("BRIDGE_UI_AUDIT_URL"), "BRIDGE_UI_AUDIT_URL")
                    prompt += (f"\n## Browser target\nAudit only {target} and same-origin pages reached from it. "
                               "Do not submit forms that create, change or delete data.\n")
                else:
                    prompt += ("\n## Browser target\nNo browser tools or target are configured on this worker. "
                               "Start your report with `UI_AUDIT: code-only` and review the UI source instead.\n")
        if scoped_writer:
            claude_args = ["-p", "--output-format", "text", "--restricted", "--no-session-persistence",
                           "--tools", "Read,Glob,Grep,Edit,Write", "--disallowedTools", "mcp__*",
                           "--permission-mode", "acceptEdits", "--strict-mcp-config"]
        if self.dry_run:
            if mode == "checks":
                return {"success": False, "stderr": "Automation did not run in dry-run mode.",
                        "artifacts": {"dry_run": True}}
            return self._run_brain(prompt, cwd, claude_args, packet_id, mode, packet_brain)
        with tempfile.TemporaryDirectory(prefix="cloudops-work-") as tmp:
            checkout = Path(tmp) / "repo"
            root = self._repo_root(cwd)
            try:
                with self._git_lock:
                    root, workdir, base = self.git_prepare(
                        cwd, {**git_cfg, "auto_push": mode == "write" and git_cfg.get("auto_push", True)},
                        checkout, payload.get("revision"),
                    )
                if not workdir.is_dir():
                    raise ValueError("The configured Windows workspace is absent from the checked-out revision")
                if mode == "checks":
                    branch = git_cfg.get("branch") or "autodev/cloudops"
                    if not payload.get("revision") or self._git(
                        root, "merge-base", "--is-ancestor", base, f"refs/remotes/origin/{branch}", check=False,
                    ).returncode != 0:
                        raise ValueError("QA needs a pinned revision published on the configured delivery branch")
                    result = self._quality_checks(checkout, packet_id, workdir)
                else:
                    result = self._run_brain(prompt, str(workdir), claude_args, packet_id, mode, packet_brain)
                artifacts = dict(result.get("artifacts") or {})
                if result.get("success") and not artifacts.get("claude_missing"):
                    if mode == "write":
                        if scoped_writer and workdir != checkout:
                            outside = self._git(checkout, "status", "--porcelain", "--untracked-files=all", "--",
                                                ".", f":(exclude,literal){workdir.relative_to(checkout).as_posix()}")
                            if outside.stdout.strip():
                                raise ValueError("Candidate changes must stay inside the registered product")
                        lease = self._lease_headers(packet_id).get("X-Work-Lease")
                        if lease:
                            renewal = self.http.post("/api/bridge/renew", json={packet_id: lease}, timeout=10.0)
                            renewal.raise_for_status()
                            if packet_id not in renewal.json().get("renewed", []):
                                raise ValueError("Work lease expired before publication")
                        artifacts["git_publish"] = self.git_publish(
                            str(workdir), git_cfg, packet_id, title, base
                        )
                    else:
                        changes = self._git(checkout, "status", "--porcelain", "--untracked-files=no")
                        if changes.stdout.strip() or self._git(checkout, "rev-parse", "HEAD").stdout.strip() != base:
                            result.update(success=False, stderr="Read/verify packet changed the checked-out revision")
                artifacts["revision"] = (artifacts.get("git_publish") or {}).get("revision", base)
                artifacts.setdefault("brain", "claude_code_subscription")
                result["artifacts"] = artifacts
                return result
            finally:
                if checkout.exists():
                    with self._git_lock:
                        self._git(root, "worktree", "remove", "--force", str(checkout), check=False)

    def _quality_checks(self, checkout: Path, packet_id: int, workdir: Path | None = None) -> dict[str, Any]:
        if env("BRIDGE_QA_ENABLED") != "1":
            raise ValueError("Automated quality checks are disabled on this Windows worker")
        python = env("BRIDGE_QA_PYTHON") or sys.executable
        custom = env("BRIDGE_TARGET_QA_SCRIPT")
        if custom:
            suite = Path(custom)
            if not suite.is_absolute() or not suite.is_file():
                raise ValueError("BRIDGE_TARGET_QA_SCRIPT must point to a trusted local verification script.")
            if self.workspace and suite.resolve().is_relative_to(self._repo_root(self.workspace).resolve()):
                raise ValueError("BRIDGE_TARGET_QA_SCRIPT must be outside the target checkout.")
            commands = (("target_qa", workdir or checkout, [python, str(suite.resolve())], 600),)
        else:
            npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
            node = shutil.which("node")
            if not npm or not node or not (checkout / "scripts/smoke-ui.py").is_file():
                raise ValueError("Configure BRIDGE_TARGET_QA_SCRIPT for a standalone target repository.")
            console, product_ui = checkout / "company-console", checkout / "product/dashboards"
            install = [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"]
            build = [node, "node_modules/next/dist/bin/next", "build"]
            commands = (
                ("backend", checkout, [python, "-m", "pytest", "agent/tests", "product/tests", "-q"], 300),
                ("console_deps", console, install, 300), ("console_build", console, build, 300),
                ("product_deps", product_ui, install, 300), ("product_build", product_ui, build, 300),
                ("ui_smoke", checkout, [python, "scripts/smoke-ui.py", "--browser"], 150),
            )
        commands = (*commands, *self._security_commands(workdir or checkout))
        child_env = {key: value for key, value in os.environ.items() if key.upper() in {
            "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME",
            "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "SSL_CERT_FILE", "PLAYWRIGHT_BROWSERS_PATH",
            "PLAYWRIGHT_CHROMIUM_EXECUTABLE", "DOCKER_HOST", "DOCKER_CONFIG",
        }}
        child_env.update({"CI": "1", "NEXT_TELEMETRY_DISABLED": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        checks = []
        for check, cwd, command, timeout in commands:
            if self._lease_lost(packet_id) or self._stop.is_set():
                return {"success": False, "stderr": "Quality worker stopped or lost its lease.",
                        "artifacts": {"checks": checks}}
            self.post_log(packet_id, f"quality: running {check}")
            started = time.monotonic()
            with tempfile.TemporaryFile() as output:
                with subprocess.Popen(command, cwd=cwd, env=child_env, stdout=output, stderr=subprocess.STDOUT,
                                      start_new_session=os.name != "nt") as proc:
                    while proc.poll() is None:
                        if self._stop.wait(0.25) or self._lease_lost(packet_id):
                            stop_process(proc)
                            return {"success": False, "stderr": "Quality worker stopped or lost its lease.",
                                    "artifacts": {"checks": checks}}
                        if time.monotonic() - started >= timeout:
                            stop_process(proc)
                            break
                    code = proc.returncode if time.monotonic() - started < timeout else 124
                output.seek(max(0, output.tell() - 1500))
                tail = output.read().decode("utf-8", errors="replace")
            checks.append({"id": check, "exit_code": code, "seconds": round(time.monotonic() - started, 2)})
            if code != 0:
                return {"success": False, "stdout": f"{check} exited {code}\n{tail}",
                        "stderr": f"The measured {check} check failed; remaining checks were not run.",
                        "artifacts": {"checks": checks}}
        return {"success": True, "stdout": "Configured revision-pinned QA checks passed.",
                "artifacts": {"checks": checks}}

    @staticmethod
    def _security_commands(target: Path) -> list[tuple[str, Path, list[str], int]]:
        """Operator-enabled open-source gates; an enabled scanner that is missing fails closed."""
        commands: list[tuple[str, Path, list[str], int]] = []
        for name in security_check_names():
            if name == "secret_scan":
                tool = shutil.which("gitleaks")
                command = [str(tool), "dir", str(target), "--redact", "--no-banner", "--exit-code", "1"]
                timeout = 300
            elif name == "sast":
                tool = shutil.which("semgrep")
                command = [str(tool), "scan", "--config", env("BRIDGE_SEMGREP_CONFIG") or "p/default",
                           "--error", "--metrics=off", "--quiet", str(target)]
                timeout = 900
            elif name == "dependency_audit":
                tool = shutil.which("osv-scanner")
                command = [str(tool), "--recursive", str(target)]
                timeout = 600
            else:
                # Passive OWASP ZAP baseline against the operator's own staging environment only.
                tool = shutil.which("docker")
                url = http_url(env("BRIDGE_ZAP_TARGET"), "BRIDGE_ZAP_TARGET")
                command = [str(tool), "run", "--rm", env("BRIDGE_ZAP_IMAGE") or "ghcr.io/zaproxy/zaproxy:stable",
                           "zap-baseline.py", "-t", url]
                if env("BRIDGE_ZAP_IGNORE_WARNINGS") == "1":
                    command.append("-I")
                timeout = 900
            if not tool:
                raise ValueError(f"{name} is enabled in BRIDGE_SECURITY_CHECKS but its scanner is not installed.")
            commands.append((name, target, command, timeout))
        return commands

    def handle_packet(self, packet: dict[str, Any]) -> None:
        packet_id = int(packet["id"])
        with self._lock:
            if packet.get("lease"):
                self._leases[packet_id] = packet["lease"]
            self._busy = True
            self._inflight += 1
        try:
            payload = packet.get("payload") or {}
            title = str(payload.get("title") or f"task-{packet.get('task_id')}")
            log.info("claimed packet id=%s task_id=%s brain=claude_code", packet_id, packet.get("task_id"))
            self.post_log(packet_id, f"bridge claimed task={packet.get('task_id')} via Claude Code subscription")

            try:
                if payload.get("mode", "write") == "write":
                    with self._writer_lock:
                        result = self._execute_packet(payload, packet_id, title)
                else:
                    result = self._execute_packet(payload, packet_id, title)
            except Exception as exc:
                log.exception("packet %s execution failed", packet_id)
                result = {"success": False, "exit_code": 1, "stderr": str(exc)}

            self.submit(packet_id, result)
            log.info(
                "submitted packet id=%s success=%s exit=%s pushed=%s",
                packet_id,
                result.get("success"),
                result.get("exit_code"),
                ((result.get("artifacts") or {}).get("git_publish") or {}).get("published"),
            )
        finally:
            with self._lock:
                self._leases.pop(packet_id, None)
                self._lost_leases.discard(packet_id)
                self._inflight = max(0, self._inflight - 1)
                self._busy = self._inflight > 0

    def loop(self) -> None:
        self.heartbeat()
        if self.require_claude and not self.dry_run and not shutil.which(self.claude_bin):
            log.error("Claude Code not found and --require-claude set. Aborting.")
            sys.exit(127)

        log.info(
            "POWER bridge connected to %s as %s workers=%s",
            self.agent_url,
            self.client_id,
            self.workers,
        )
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            running = set()
            while not self._stop.is_set():
                try:
                    self.maybe_heartbeat()
                    running = {future for future in running if not future.done()}
                    slots = self.workers - len(running)
                    if slots <= 0:
                        self._stop.wait(0.4)
                        continue
                    packets = self.claim(limit=slots)
                    if packets:
                        for packet in packets:
                            running.add(pool.submit(self.handle_packet, packet))
                    else:
                        self._stop.wait(self.poll_seconds)
                except KeyboardInterrupt:
                    break
                except Exception as exc:  # noqa: BLE001
                    log.exception("loop error: %s", exc)
                    self._stop.wait(3)


def _default_claude_bin() -> str:
    configured = env("CLAUDE_BIN", "claude") or "claude"
    if shutil.which(configured):
        return configured
    # Windows Server common locations
    if os.name == "nt":
        home = Path.home()
        guesses = [
            home / "AppData/Roaming/npm/claude.cmd",
            home / "AppData/Local/Programs/claude/claude.exe",
            home / ".local/bin/claude.exe",
            Path(r"C:\Program Files\Claude\claude.exe"),
        ]
        for g in guesses:
            if g.exists():
                return str(g)
    return configured


def main() -> int:
    parser = argparse.ArgumentParser(description="Production Claude Code bridge (Windows Server / any)")
    parser.add_argument("--agent-url", default=env("AGENT_URL", "http://127.0.0.1:8080"))
    parser.add_argument("--token", default=env("BRIDGE_TOKEN", "dev-bridge-token-change-me"))
    parser.add_argument("--client-id", default=env("BRIDGE_CLIENT_ID", f"win-{uuid.getnode():x}"))
    parser.add_argument("--workspace", default=env("BRIDGE_WORKSPACE"))
    parser.add_argument("--claude-bin", default=_default_claude_bin())
    parser.add_argument(
        "--poll",
        type=float,
        default=float(env("BRIDGE_POLL_SECONDS", "0.75") or 0.75),
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=int(env("BRIDGE_WORKERS", "2") or 2),
        help="Parallel Claude Code workers (POWER MODE)",
    )
    parser.add_argument(
        "--heartbeat", type=float, default=float(env("BRIDGE_HEARTBEAT_SECONDS", "20") or 20)
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=env("BRIDGE_DRY_RUN", "").lower() in {"1", "true", "yes"},
    )
    parser.add_argument(
        "--require-claude",
        action="store_true",
        default=env("BRIDGE_REQUIRE_CLAUDE", "1").lower() in {"1", "true", "yes"},
        help="Fail startup if claude binary missing (default: true for production)",
    )
    parser.add_argument("--no-require-claude", action="store_true", help="Allow missing claude")
    parser.add_argument("--max-backoff", type=float, default=60.0)
    args = parser.parse_args()

    if not args.dry_run and (not args.workspace or not Path(args.workspace).is_dir()):
        parser.error("Set BRIDGE_WORKSPACE or --workspace to an existing external target checkout.")
    if args.no_require_claude:
        args.require_claude = False

    if not args.token or args.token.startswith("dev-") and env("ALLOW_DEV_TOKENS") != "1":
        if args.token.startswith("dev-"):
            log.warning("Using DEV bridge token — set ALLOW_DEV_TOKENS=1 to silence; rotate for VM")

    os.environ["BRIDGE_WORKERS"] = str(args.workers)
    client = BridgeClient(
        agent_url=args.agent_url or "http://127.0.0.1:8080",
        token=args.token or "",
        client_id=args.client_id,
        workspace=args.workspace,
        claude_bin=args.claude_bin,
        poll_seconds=args.poll,
        heartbeat_seconds=args.heartbeat,
        dry_run=args.dry_run,
        require_claude=args.require_claude and not args.dry_run,
        max_backoff=args.max_backoff,
    )
    signal.signal(signal.SIGINT, client.stop)
    signal.signal(signal.SIGTERM, client.stop)
    client.loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
