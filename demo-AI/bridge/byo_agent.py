"""Bring-your-own-provider agentic coding loop (bridge side).

Drives an OpenAI-compatible provider through a tool-use loop under the SAME
constraints as the Claude Code path:
  * file tools only — no shell, no network, no arbitrary exec;
  * every path confined to the packet's worktree (`cwd`), enforced here, never
    trusting the model's arguments;
  * hard step / file / byte budgets;
  * write/edit tools disabled for read-only ("report"/"verify") packets.

It edits files in `cwd`; the bridge's existing git_publish / quality_checks
handle commit, push and verification. Returns the same result shape as
BridgeClient.run_claude so _execute_packet needs only a one-line dispatch.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

try:  # bridge runs as flat scripts in bridge/; support both import styles
    from providers import LLMProvider, ProviderError
except ImportError:  # pragma: no cover
    from .providers import LLMProvider, ProviderError  # type: ignore

MAX_STEPS = int(os.environ.get("LLM_MAX_STEPS", "24"))
MAX_FILES = int(os.environ.get("LLM_MAX_FILES", "40"))
MAX_READ_BYTES = 64_000
MAX_GREP_HITS = 200

SYSTEM = (
    "You are an autonomous software engineer working ONLY inside the given workspace "
    "directory. Use the provided tools to inspect and change files. Rules: stay within "
    "the workspace; make the smallest change that satisfies the task; do not fabricate "
    "results. When the task is complete, reply with a short plain-text summary of what "
    "you changed and DO NOT call any further tool."
)

_READ_TOOLS = ["read_file", "list_dir", "grep"]
_WRITE_TOOLS = ["write_file", "edit_file"]

_SCHEMA: dict[str, dict[str, Any]] = {
    "read_file": {
        "description": "Read a UTF-8 text file in the workspace.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    },
    "list_dir": {
        "description": "List entries of a directory in the workspace.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": []},
    },
    "grep": {
        "description": "Search files in the workspace for a regular expression.",
        "parameters": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
            "required": ["pattern"],
        },
    },
    "write_file": {
        "description": "Create or overwrite a UTF-8 text file in the workspace.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    "edit_file": {
        "description": "Replace the unique occurrence of old_text with new_text in a file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
            },
            "required": ["path", "old_text", "new_text"],
        },
    },
}


def _tools_for(mode: str) -> list[dict[str, Any]]:
    names = _READ_TOOLS if mode in ("report", "verify") else _READ_TOOLS + _WRITE_TOOLS
    return [{"type": "function", "function": {"name": n, **_SCHEMA[n]}} for n in names]


def _safe(cwd: Path, rel: str) -> Path:
    """Resolve rel against cwd and reject anything that escapes the worktree."""
    if not isinstance(rel, str) or not rel.strip():
        raise ValueError("path is required")
    p = (cwd / rel).resolve()
    if p != cwd and cwd not in p.parents:
        raise ValueError(f"path escapes the workspace: {rel}")
    return p


def _run_tool(name: str, args: dict[str, Any], cwd: Path, touched: set[str]) -> str:
    if name == "read_file":
        p = _safe(cwd, args["path"])
        data = p.read_bytes()[:MAX_READ_BYTES]
        return data.decode("utf-8", errors="replace")
    if name == "list_dir":
        p = _safe(cwd, args.get("path", "."))
        return "\n".join(sorted(e.name + ("/" if e.is_dir() else "") for e in p.iterdir()))
    if name == "grep":
        import re

        rx = re.compile(args["pattern"])
        base = _safe(cwd, args.get("path", "."))
        hits: list[str] = []
        roots = [base] if base.is_file() else base.rglob("*")
        for f in roots:
            if len(hits) >= MAX_GREP_HITS:
                break
            if ".git" in f.parts or not f.is_file():
                continue
            try:
                for i, line in enumerate(f.read_text("utf-8", errors="replace").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{f.relative_to(cwd).as_posix()}:{i}:{line[:300]}")
                        if len(hits) >= MAX_GREP_HITS:
                            break
            except (OSError, ValueError):
                continue
        return "\n".join(hits) or "(no matches)"
    if name == "write_file":
        p = _safe(cwd, args["path"])
        touched.add(p.as_posix())
        if len(touched) > MAX_FILES:
            raise ValueError(f"file budget exceeded ({MAX_FILES})")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(args["content"], encoding="utf-8")
        return f"wrote {len(args['content'])} bytes to {args['path']}"
    if name == "edit_file":
        p = _safe(cwd, args["path"])
        text = p.read_text("utf-8")
        old = args["old_text"]
        if text.count(old) != 1:
            raise ValueError(f"old_text must occur exactly once (found {text.count(old)})")
        touched.add(p.as_posix())
        if len(touched) > MAX_FILES:
            raise ValueError(f"file budget exceeded ({MAX_FILES})")
        p.write_text(text.replace(old, args["new_text"], 1), encoding="utf-8")
        return f"edited {args['path']}"
    raise ValueError(f"unknown tool: {name}")


def run_byo_agent(
    prompt: str,
    cwd: str,
    packet_id: int,
    mode: str = "write",
    *,
    post_log: Callable[[str, str], None] | None = None,
    lease_lost: Callable[[], bool] | None = None,
    provider: LLMProvider | None = None,
) -> dict[str, Any]:
    """Run the loop in `cwd`; return BridgeClient.run_claude-compatible dict."""
    log = post_log or (lambda _m, _s="stdout": None)
    lost = lease_lost or (lambda: False)
    root = Path(cwd).resolve()
    try:
        prov = provider or LLMProvider.from_env()
    except ProviderError as exc:
        return {"success": False, "stdout": "", "stderr": str(exc), "exit_code": 2,
                "artifacts": {"byo": True, "config_error": True}}

    tools = _tools_for(mode)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Workspace: {root}\nMode: {mode}\n\nTask:\n{prompt}"},
    ]
    touched: set[str] = set()
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    transcript: list[str] = []
    final = ""
    try:
        for step in range(1, MAX_STEPS + 1):
            if lost():
                return {"success": False, "stdout": "\n".join(transcript), "stderr": "lease lost or worker stopped",
                        "exit_code": 124, "artifacts": {"byo": True, "steps": step - 1, "files": sorted(touched)}}
            data = prov.chat(messages, tools)
            for k in usage:
                usage[k] += int((data.get("usage") or {}).get(k, 0) or 0)
            msg = data["choices"][0]["message"]
            messages.append(msg)
            calls = msg.get("tool_calls") or []
            if not calls:
                final = (msg.get("content") or "").strip()
                transcript.append(f"[done @ step {step}] {final[:400]}")
                log(f"byo: done at step {step}", "stdout")
                break
            for tc in calls:
                fn = tc.get("function", {})
                name = fn.get("name", "")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    result = _run_tool(name, args, root, touched)
                except Exception as exc:  # tool errors are fed back, not fatal
                    result = f"ERROR: {exc}"
                transcript.append(f"[{step}] {name}({json.dumps(args) if 'args' in dir() else ''})-> {result[:200]}")
                log(f"byo step {step}: {name}", "stdout")
                messages.append({"role": "tool", "tool_call_id": tc.get("id"), "content": result[:MAX_READ_BYTES]})
        else:
            return {"success": False, "stdout": "\n".join(transcript),
                    "stderr": f"step budget exhausted ({MAX_STEPS}) without completion",
                    "exit_code": 124, "artifacts": {"byo": True, "steps": MAX_STEPS, "files": sorted(touched)}}
    except ProviderError as exc:
        return {"success": False, "stdout": "\n".join(transcript), "stderr": str(exc), "exit_code": 1,
                "artifacts": {"byo": True, "provider_error": True, "files": sorted(touched)}}
    finally:
        if provider is None:
            prov.close()

    stdout = (final + "\n\n--- tool transcript ---\n" + "\n".join(transcript)).strip()
    return {
        "success": True,
        "stdout": stdout,
        "stderr": "",
        "exit_code": 0,
        "artifacts": {"byo": True, "brain": "byo_provider", "model": prov.model,
                      "steps": len(transcript), "files": sorted(touched), "usage": usage},
    }
