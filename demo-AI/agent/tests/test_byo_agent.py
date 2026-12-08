"""Sandbox + budget + cost guarantees for the bring-your-own-provider brain.

Uses a fake provider (no network, no httpx) injected via `provider=`.
"""

from __future__ import annotations

import json

import pytest

from bridge import byo_agent
from bridge.byo_agent import _safe, _tools_for, run_byo_agent
from bridge.providers import ProviderError


class FakeProvider:
    """Returns a scripted sequence of chat() responses."""

    model = "fake/model"

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def chat(self, messages, tools):
        self.calls += 1
        if self._responses:
            return self._responses.pop(0)
        return self._responses[-1] if self._responses else _final("ran out")

    def close(self):  # pragma: no cover - injected providers aren't closed by the loop
        raise AssertionError("loop must not close an injected provider")


def _tool_call(name, args):
    return {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "c1", "function": {"name": name, "arguments": json.dumps(args)}}]}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}}


def _final(text):
    return {"choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


# ---------------------------------------------------------------- sandbox

def test_tool_args_cannot_escape_worktree(tmp_path):
    root = tmp_path.resolve()
    assert _safe(root, "sub/ok.txt") == (root / "sub/ok.txt").resolve()
    for bad in ("../outside.txt", "../../etc/passwd", "sub/../../escape"):
        with pytest.raises(ValueError):
            _safe(root, bad)


def test_escape_is_reported_not_executed(tmp_path):
    # The write is attempted via a tool call; the executor must refuse and the
    # file must NOT appear outside the worktree.
    prov = FakeProvider([_tool_call("write_file", {"path": "../pwned.txt", "content": "x"}),
                         _final("done")])
    out = run_byo_agent("task", str(tmp_path), 1, "write", provider=prov)
    assert out["success"] is True  # tool error is fed back, loop still completes
    assert not (tmp_path.parent / "pwned.txt").exists()
    assert "escapes the workspace" in out["stdout"]


def test_report_mode_has_no_write_tools():
    read_only = {t["function"]["name"] for t in _tools_for("report")}
    assert read_only == {"read_file", "list_dir", "grep"}
    writeable = {t["function"]["name"] for t in _tools_for("write")}
    assert {"write_file", "edit_file"} <= writeable


# ---------------------------------------------------------------- happy path + cost

def test_write_then_finish_edits_file_and_meters_cost(tmp_path):
    prov = FakeProvider([
        _tool_call("write_file", {"path": "hello.py", "content": "print('hi')\n"}),
        _final("Created hello.py"),
    ])
    out = run_byo_agent("make hello.py", str(tmp_path), 7, "write", provider=prov)
    assert out["success"] is True and out["exit_code"] == 0
    assert (tmp_path / "hello.py").read_text() == "print('hi')\n"
    art = out["artifacts"]
    assert art["brain"] == "byo_provider" and art["model"] == "fake/model"
    assert art["usage"]["total_tokens"] == 10  # 8 (tool turn) + 2 (final)
    assert any(f.endswith("hello.py") for f in art["files"])


# ---------------------------------------------------------------- budgets

def test_step_budget_exhausts(tmp_path, monkeypatch):
    monkeypatch.setattr(byo_agent, "MAX_STEPS", 3)
    # Always asks for another (harmless) tool call, never finishes.
    prov = FakeProvider([_tool_call("list_dir", {"path": "."})] * 10)
    out = run_byo_agent("loop forever", str(tmp_path), 2, "write", provider=prov)
    assert out["success"] is False and out["exit_code"] == 124
    assert "step budget" in out["stderr"]
    assert prov.calls == 3


# ---------------------------------------------------------------- config errors

def test_missing_env_is_a_clean_config_error(tmp_path, monkeypatch):
    for var in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(var, raising=False)
    out = run_byo_agent("task", str(tmp_path), 3, "write")  # provider=None -> from_env
    assert out["success"] is False and out["exit_code"] == 2
    assert out["artifacts"].get("config_error") is True


def _client(monkeypatch, **env):
    from bridge.bridge_client import BridgeClient
    for k in ("BRIDGE_BRAIN", "BRIDGE_ALLOW_PACKET_BRAIN"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return BridgeClient("http://x", "t", "t", None, "claude", 1, 10, True, False, 5)


def test_brain_defaults_to_claude(monkeypatch):
    c = _client(monkeypatch)
    assert c._brain_for(None) == "claude_code_subscription"
    assert c._brain_for("byo_provider") == "claude_code_subscription"  # packet ignored by default


def test_operator_env_default_byo(monkeypatch):
    c = _client(monkeypatch, BRIDGE_BRAIN="byo_provider")
    assert c._brain_for(None) == "byo_provider"


def test_packet_brain_honored_only_when_opted_in(monkeypatch):
    c = _client(monkeypatch, BRIDGE_ALLOW_PACKET_BRAIN="1")
    assert c._brain_for("byo_provider") == "byo_provider"
    assert c._brain_for("claude_code_subscription") == "claude_code_subscription"
    assert c._brain_for("bogus") == "claude_code_subscription"  # unknown -> safe default


class _Resp:
    def __init__(self, status, body):
        self.status_code = status
        self.headers = {}
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


def test_chat_retries_on_429_then_succeeds(monkeypatch):
    from bridge.providers import LLMProvider
    monkeypatch.setattr("bridge.providers.time.sleep", lambda *_: None)
    p = LLMProvider(base_url="https://x/v1", api_key="k", model="m")
    seq = [_Resp(429, {"error": "rate"}), _Resp(429, {"error": "rate"}),
           _Resp(200, {"choices": [{"message": {"content": "OK"}}]})]
    calls = {"n": 0}

    def fake_post(_path, json):
        r = seq[calls["n"]]
        calls["n"] += 1
        return r

    p._http.post = fake_post
    out = p.chat([{"role": "user", "content": "hi"}], tools=[])
    assert out["choices"][0]["message"]["content"] == "OK"
    assert calls["n"] == 3  # two 429s retried, third succeeded
    p.close()


def test_chat_gives_up_after_max_retries(monkeypatch):
    from bridge.providers import LLMProvider
    monkeypatch.setattr("bridge.providers.time.sleep", lambda *_: None)
    monkeypatch.setattr("bridge.providers._MAX_RETRIES", 2)
    p = LLMProvider(base_url="https://x/v1", api_key="k", model="m")
    p._http.post = lambda _path, json: _Resp(429, {"error": "rate"})
    with pytest.raises(ProviderError) as e:
        p.chat([{"role": "user", "content": "hi"}], tools=[])
    assert "429" in str(e.value)
    p.close()


def test_from_env_requires_all_three(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "https://x/v1")
    monkeypatch.setenv("LLM_MODEL", "m")
    from bridge.providers import LLMProvider
    with pytest.raises(ProviderError):
        LLMProvider.from_env()
