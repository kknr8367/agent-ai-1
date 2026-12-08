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
