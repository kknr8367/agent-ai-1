"""Regression coverage for the existing server executor and the separate laptop client."""

import asyncio
import json

import httpx
import pytest

from app.executors import openrouter
from bridge.providers import LLMProvider, ProviderError


SECRET = "dummy-private-upstream-string"


def _legacy_openrouter(monkeypatch, response):
    settings = openrouter.get_settings()
    monkeypatch.setattr(settings, "openrouter_enabled", True)
    monkeypatch.setattr(openrouter, "_api_key", lambda: SECRET)

    def handle(request):
        assert "temperature" not in json.loads(request.content)
        return response

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await openrouter.OpenRouterExecutor(client).run("Plan", cwd=".", task_id=1)
    return asyncio.run(run())


def test_legacy_openrouter_accepts_structured_text(monkeypatch):
    response = httpx.Response(200, json={"choices": [{"message": {"content": [
        {"type": "text", "text": "first "}, {"type": "reasoning", "thinking": "hidden"},
        {"type": "text", "text": "second"},
    ]}}]})
    result = _legacy_openrouter(monkeypatch, response)
    assert result.success and result.output == "first second"


@pytest.mark.parametrize("data", [[], {"choices": {}}, {"choices": [SECRET]},
                                  {"choices": [{"message": {"content": SECRET}}]},
                                  {"model": SECRET, "choices": [{"message": {"content": "ok"}}]},
                                  {"error": {"message": SECRET}, "choices": []}])
def test_legacy_openrouter_handles_nonstandard_envelopes(monkeypatch, data):
    result = _legacy_openrouter(monkeypatch, httpx.Response(200, json=data))
    assert not result.success and result.error and SECRET not in repr(result)


def test_secret_backend_failure_never_logs_backend_exception(monkeypatch, caplog):
    def failed(_):
        raise RuntimeError(SECRET)
    monkeypatch.setattr(openrouter, "get_secret", failed)
    monkeypatch.setattr(openrouter.get_settings(), "openrouter_api_key", "backup-key")
    assert openrouter._api_key() == "backup-key" and SECRET not in caplog.text


@pytest.mark.parametrize("reply", [
    httpx.Response(401, text=SECRET), httpx.Response(200, text=SECRET),
    httpx.Response(200, json={"error": SECRET}), httpx.Response(200, json={"choices": [SECRET]}),
    httpx.ReadError(SECRET),
])
def test_bridge_does_not_publish_error_bodies_or_force_temperature(monkeypatch, reply):
    client = LLMProvider("https://unused.test/v1", "dummy-bridge-key", "example-model")

    def respond(path, json):
        assert path == "/chat/completions"
        assert "temperature" not in json
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(client._http, "post", respond)
    try:
        with pytest.raises(ProviderError) as error:
            client.chat([{"role": "user", "content": "check"}], [])
        assert SECRET not in str(error.value)
    finally:
        client.close()
