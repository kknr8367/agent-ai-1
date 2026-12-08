from __future__ import annotations

import asyncio

import httpx

from app.config import get_settings
from app.executors.openrouter import OPENROUTER_URL, OpenRouterExecutor


def test_openrouter_executor_routes_model_and_never_returns_key(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "openrouter_enabled", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "test-provider-secret")
    monkeypatch.setattr(settings, "openrouter_model", "openrouter/auto")
    seen = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("authorization")
        seen["body"] = request.content
        return httpx.Response(200, json={
            "model": "anthropic/example-routed-model",
            "choices": [{"message": {"content": "A bounded implementation plan"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5, "cost": 0.001},
        })

    transport = httpx.MockTransport(handler)

    async def run():
        async with httpx.AsyncClient(transport=transport) as client:
            return await OpenRouterExecutor(client).run("Plan this", cwd=".", task_id=1)

    result = asyncio.run(run())
    assert result.success is True
    assert result.output == "A bounded implementation plan"
    assert result.artifacts["model"] == "anthropic/example-routed-model"
    assert result.cost_usd == 0.001
    assert seen["authorization"] == "Bearer test-provider-secret"
    assert b"test-provider-secret" not in seen["body"]
    assert OPENROUTER_URL.startswith("https://")
    assert "test-provider-secret" not in repr(result)


def test_openrouter_http_error_is_sanitized(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "openrouter_enabled", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "test-provider-secret")

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "key test-provider-secret invalid"}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await OpenRouterExecutor(client).run("test", cwd=".", task_id=1)

    result = asyncio.run(run())
    assert result.success is False
    assert result.error == "OpenRouter request rejected with HTTP 401"
    assert "test-provider-secret" not in repr(result)


def test_langgraph_gap_planner_builds_register_then_selects_one_slice(monkeypatch):
    from app.config import get_settings
    from app.executors.base import ExecutionResult
    from app.services import audit_graph

    prompts = []

    def complete(prompt):
        prompts.append(prompt)
        text = "1. Missing export (high)" if len(prompts) == 1 else "Build export.\nREMAINING_GAPS: 3"
        return ExecutionResult(success=True, output=text, cost_usd=0.25)

    result = audit_graph.run_gap_planner("code audit + ui audit evidence", complete)
    assert result.success and result.executor_name == "langgraph"
    assert "## Gap register\n1. Missing export" in result.output and "REMAINING_GAPS: 3" in result.output
    assert result.cost_usd == 0.5
    assert "code audit + ui audit evidence" in prompts[0] and "1. Missing export" in prompts[1]

    prompts.clear()
    failed = audit_graph.run_gap_planner("evidence", lambda p: prompts.append(p) or ExecutionResult(
        success=False, error="provider down", cost_usd=0.1))
    assert not failed.success and failed.error == "provider down" and len(prompts) == 1

    monkeypatch.setattr(get_settings(), "langgraph_enabled", False)
    assert audit_graph.langgraph_enabled() is False
