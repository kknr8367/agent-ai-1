"""Dispatch work to the laptop Claude Code bridge (subscription) — never Anthropic API."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import WorkPacket
from .base import ExecutionResult, Executor


# Secure default: an explicit tool allowlist with MCP disabled, and NO
# `--dangerously-skip-permissions`. In headless (`-p`) mode `acceptEdits` lets the
# agent edit files without an interactive prompt, while any action that would
# normally require approval (e.g. destructive Bash) is denied rather than
# silently executed. Skipping permissions entirely bypasses Claude Code's own
# guardrails and must never be the default on a production system.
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
    "--strict-mcp-config",
    "--permission-mode",
    "acceptEdits",
]


class ClaudeCodeLocalExecutor(Executor):
    """
    GCP VM does NOT run Claude.
    It queues a work packet; the laptop bridge claims it and runs the local
    `claude` CLI (Claude Code Max / subscription). Results + git push sync back.
    """

    name = "claude_code_local"

    def __init__(self, db: Session, bridge_online: bool):
        self.db = db
        self.bridge_online = bridge_online
        self.settings = get_settings()

    def available(self) -> bool:
        return self.bridge_online

    def _build_packet_prompt(self, prompt: str, meta: dict[str, Any]) -> str:
        branch = self.settings.git_branch
        read_only = meta.get("mode") in {"report", "verify"}
        git_instructions = (
            "- Inspect the supplied revision. Do not edit the checkout, commit, push or deploy.\n"
            if read_only
            else (
                f"- Work on branch `{branch}`. Leave changes for the bridge to commit and push.\n"
                "- Changes reach production only through a pull request a human reviews. "
                "Never push to main/master/prod, never merge your own PR, never auto-deploy.\n"
            )
        )
        return (
            "# CloudOps Autodev — Claude Code mission packet\n"
            "You are Claude Code running on the developer's laptop.\n"
            "The orchestrator lives on a GCP VM and only talks to you via this bridge.\n"
            "Do NOT ask for Anthropic API keys. Use your local Claude Code subscription.\n\n"
            "## Understanding the code\n"
            "- If a `.codegraph/` index exists at the repo root, prefer `codegraph explore \"<symbols or question>\"` "
            "to locate and read code: it returns the relevant symbols' source plus call paths, more accurately and "
            "in fewer steps than grep/find.\n\n"
            f"## Git sync\n"
            f"{git_instructions}"
            f"- Never force-push; never delete production resources.\n\n"
            f"## Task\n{prompt}\n"
        )

    async def run(
        self,
        prompt: str,
        *,
        cwd: str,
        task_id: int,
        meta: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        meta = meta or {}
        if not self.bridge_online:
            return ExecutionResult(
                success=False,
                error="Claude Code bridge offline — laptop must connect to the GCP VM agent",
                executor_name=self.name,
                deferred=True,
                artifacts={"reason": "bridge_offline"},
            )

        packet = self.enqueue(prompt, cwd=cwd, task_id=task_id, meta=meta)
        self.db.commit()
        return ExecutionResult(
            success=True,
            output=f"Work packet {packet.id} queued for laptop Claude Code",
            executor_name=self.name,
            deferred=True,
            artifacts={"packet_id": packet.id, "brain": "claude_code_local"},
        )

    def enqueue(self, prompt: str, *, cwd: str, task_id: int, meta: dict[str, Any]) -> WorkPacket:
        """Insert without committing so workflow state and the queue can advance atomically."""
        settings = self.settings
        company_mode = meta.get("mode")
        # Which brain runs this packet: per-mission override, else the control
        # plane default. Validated to the known set (never trust free text).
        brain = meta.get("brain") or settings.default_brain
        if brain not in ("claude_code_subscription", "byo_provider"):
            brain = "claude_code_subscription"
        args = meta.get("claude_args") or list(DEFAULT_CLAUDE_ARGS)
        if company_mode:
            args = ["-p", "--output-format", "text", "--restricted", "--no-session-persistence",
                    "--tools", "Read,Glob,Grep,Edit,Write" if company_mode == "write" else "Read,Glob,Grep",
                    "--disallowedTools", "mcp__*", "--strict-mcp-config"]
            if company_mode == "write":
                args.extend(["--permission-mode", "acceptEdits"])
        packet = WorkPacket(
            task_id=task_id,
            status="queued",
            payload={
                "prompt": self._build_packet_prompt(prompt, meta),
                "cwd": cwd,
                "phase": meta.get("phase"),
                "mode": meta.get("mode", "write"),
                "protocol": 2 if "mode" in meta else 1,
                "revision": meta.get("revision"),
                "workspace_subdir": meta.get("workspace_subdir"),
                "title": meta.get("title"),
                "claude_args": args,
                "git": {
                    "remote_url": settings.git_remote_url,
                    "branch": settings.git_branch,
                    "auto_commit": settings.git_auto_commit,
                    "auto_push": settings.git_auto_push,
                    "author_name": settings.git_author_name,
                    "author_email": settings.git_author_email,
                },
                "brain": brain,
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        self.db.add(packet)
        self.db.flush()
        return packet
