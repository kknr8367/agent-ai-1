"""Provider wire contracts, key isolation, bounded failover; no live credentials or network."""

import json

import httpx
import pytest

from app.services import workbench_brain as brain


KEY = "synthetic-credential-one"
SECOND = "synthetic-credential-two"
SOURCE = {"title": "Design", "url": "https://example.test/doc", "text": "Test evidence."}


def candidate(provider="openai", key=KEY, model=None):
    return {"id": "local-vault-id", "provider": provider, "model": model or brain.PROVIDERS[provider],
            "key": key}


def chat(text="useful answer"):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


@pytest.fixture(autouse=True)
def wire(monkeypatch):
    """Make every network attempt observable; unscripted calls are test failures."""
    factory = httpx.Client
    requests, replies = [], []

    def handle(request):
        requests.append(request)
        assert replies, "Unexpected provider request"
        result = replies.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def client(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        assert 0 < kwargs["timeout"] <= 20
        return factory(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(brain.httpx, "Client", client)
    return requests, replies


@pytest.mark.parametrize(("provider", "url", "auth_header", "limit_field"), [
    ("openai", "https://api.openai.com/v1/chat/completions", "authorization", "max_completion_tokens"),
    ("openrouter", "https://openrouter.ai/api/v1/chat/completions", "authorization", "max_tokens"),
    ("groq", "https://api.groq.com/openai/v1/chat/completions", "authorization", "max_completion_tokens"),
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
     "x-goog-api-key", "maxOutputTokens"),
    ("anthropic", "https://api.anthropic.com/v1/messages", "x-api-key", "max_tokens"),
])
def test_real_probe_and_source_generation_contract(wire, monkeypatch, provider, url, auth_header, limit_field):
    requests, replies = wire
    monkeypatch.setattr(brain.get_settings(), "disable_anthropic_api", False)
    c = candidate(provider)
    if provider == "gemini":
        answer = {"candidates": [{"content": {"parts": [
            {"text": "private thinking", "thought": True}, {"text": "useful answer"}]},
            "finishReason": "STOP"}]}
    elif provider == "anthropic":
        answer = {"content": [{"type": "thinking", "thinking": "private reasoning"},
                              {"type": "text", "text": "useful answer"}], "stop_reason": "end_turn"}
    else:
        answer = chat([{"type": "text", "text": "useful "}, {"type": "text", "text": "answer"}])
    replies.extend([httpx.Response(200, json=answer), httpx.Response(200, json=answer)])

    assert brain.verify_key(provider, c["model"], KEY) is None
    assert brain.generate([{**c, "base_url": "https://ignored.invalid", "headers": {"x": "no"}}],
                          "summarize", [{**SOURCE, "key": "source-extra-field"}]) == {
        "output": "useful answer", "provider": provider, "model": c["model"],
    }
    assert len(requests) == 2
    for i, request in enumerate(requests):
        assert str(request.url) == url
        assert request.method == "POST"
        assert request.headers["accept-encoding"] == "identity"
        assert request.headers[auth_header] == ("Bearer " if auth_header == "authorization" else "") + KEY
        assert KEY.encode() not in request.content
        assert b"source-extra-field" not in request.content and b"local-vault-id" not in request.content
        body = json.loads(request.content)
        assert "tools" not in body and "temperature" not in body
        if provider == "gemini":
            user = body["contents"][0]["parts"][0]["text"]
            budget = body["generationConfig"][limit_field]
            assert body["systemInstruction"]["parts"][0]["text"]
        else:
            assert body["model"] == c["model"]
            if provider == "anthropic":
                assert request.headers["anthropic-version"] == "2023-06-01"
                assert body["system"] and len(body["messages"]) == 1
            user = body["messages"][-1]["content"]
            budget = body[limit_field]
        assert budget == (256 if i == 0 else 1800)
        if i == 0:
            assert user == "Reply with OK."
        else:
            assert json.loads(user) == {"goal": "summarize", "sources": [{"id": 1, **SOURCE}]}


def test_explicit_multikey_then_cross_provider_on_failure(wire, monkeypatch):
    requests, replies = wire
    monkeypatch.setenv("OPENAI_API_KEY", "never-use-this-env-key")
    replies.extend([httpx.Response(401, text=KEY), httpx.Response(429, text=SECOND),
                    httpx.Response(200, json=chat())])
    configured = [candidate(), candidate(), candidate(key=SECOND), candidate("groq", "third-synthetic-key")]
    assert brain.generate(configured, "explain", [SOURCE]) == {
        "output": "useful answer", "provider": "groq", "model": brain.PROVIDERS["groq"]}
    assert [r.headers["authorization"] for r in requests] == [
        "Bearer " + KEY, "Bearer " + SECOND, "Bearer third-synthetic-key"]
    assert [r.url.host for r in requests] == ["api.openai.com", "api.openai.com", "api.groq.com"]
    for r in requests:
        for secret in (KEY, SECOND, "third-synthetic-key", "never-use-this-env-key"):
            assert secret.encode() not in r.content


@pytest.mark.parametrize("reply,reason", [
    (httpx.Response(401, text=KEY), "key or its model permissions"),
    (httpx.Response(404, text=KEY), "rejected the model"),
    (httpx.Response(429, text=KEY), "rate limit"),
    (httpx.Response(503, text=KEY), "unavailable"),
    (httpx.Response(302, headers={"location": "https://redirect.invalid/" + KEY}), "unavailable"),
    (httpx.ReadTimeout(KEY), "timed out"),
    (httpx.ConnectError(KEY), "connect"),
    (RuntimeError(KEY), "could not be completed"),
    (httpx.Response(200, content=KEY.encode()), "usable text"),
    (httpx.Response(200, json={"error": {"message": KEY}}), "usable text"),
    (httpx.Response(200, json=[KEY]), "usable text"),
    (httpx.Response(200, json={"choices": [KEY]}), "usable text"),
    (httpx.Response(200, json=chat("  ")), "usable text"),
    (httpx.Response(200, json=chat([{"type": "tool_calls", "data": KEY}])), "usable text"),
    (httpx.Response(200, json=chat("echo " + KEY)), "unsafe response"),
    (httpx.Response(200, content=b"", headers={"Content-Encoding": "gzip"}), "unsupported response encoding"),
    (httpx.Response(200, json={"choices": [{"message": {"content": KEY}, "finish_reason": "length"}]}),
     "did not complete"),
    (httpx.Response(200, content=b"x" * (256 * 1024 + 1)), "size limit"),
])
def test_verification_is_real_and_errors_are_safe(wire, reply, reason):
    requests, replies = wire
    replies.append(reply)
    with pytest.raises(ValueError, match=reason) as error:
        brain.verify_key("openai", "gpt-4o-mini", KEY)
    assert len(requests) == 1
    assert KEY not in str(error.value)
    assert error.value.__context__ is None


@pytest.mark.parametrize(("provider", "model", "key"), [
    ("unsupported", "model", KEY), ("openai", "https://unexpected.invalid/v1", KEY),
    ("gemini", "../private", KEY), ("gemini", "models/model", KEY),
    ("gemini", "model?key=oops", KEY), ("gemini", KEY, KEY),
    ("openai", "gpt", "invalid\r\nheader"), ("openai", "gpt", ""),
])
def test_invalid_config_never_uses_network(wire, provider, model, key):
    with pytest.raises(ValueError):
        brain.verify_key(provider, model, key)
    assert wire[0] == []


def test_disabled_native_anthropic_honors_deployment_switch(wire, monkeypatch):
    monkeypatch.setattr(brain.get_settings(), "disable_anthropic_api", True)
    with pytest.raises(ValueError, match="disabled"):
        brain.verify_key("anthropic", brain.PROVIDERS["anthropic"], KEY)
    assert not wire[0]


def test_no_ambient_fallback_and_attempt_limit(wire, monkeypatch):
    requests, replies = wire
    monkeypatch.setenv("OPENROUTER_API_KEY", "ambient-provider-key")
    with pytest.raises(ValueError, match="No provider keys"):
        brain.generate([], "goal", [])
    replies.extend(httpx.Response(503, text=KEY) for _ in range(8))
    with pytest.raises(ValueError, match="No configured provider"):
        brain.generate([candidate(key=f"explicit-credential-{i}") for i in range(11)], "goal", [])
    assert len(requests) == 8
    assert requests[-1].headers["authorization"] == "Bearer explicit-credential-7"


def test_elapsed_budget_stops_even_with_untried_candidates(wire, monkeypatch):
    requests, replies = wire
    clock = iter([100., 101., 146.])
    monkeypatch.setattr(brain, "time", type("Clock", (), {"monotonic": lambda: next(clock)}))
    replies.append(httpx.Response(503))
    with pytest.raises(ValueError):
        brain.generate([candidate(), candidate(key=SECOND)], "goal", [])
    assert len(requests) == 1


@pytest.mark.parametrize("provider,response", [
    ("openai", {"choices": [{"message": {"refusal": "private reason"}}]}),
    ("openai", {"choices": [{"finish_reason": "content_filter"}]}),
    ("gemini", {"promptFeedback": {"blockReason": "SAFETY"}}),
    ("gemini", {"candidates": [{"finishReason": "SAFETY"}]}),
    ("anthropic", {"stop_reason": "refusal"}),
])
def test_explicit_refusal_does_not_trigger_failover(wire, monkeypatch, provider, response):
    monkeypatch.setattr(brain.get_settings(), "disable_anthropic_api", False)
    requests, replies = wire
    replies.append(httpx.Response(200, json=response))
    with pytest.raises(ValueError, match="declined"):
        brain.generate([candidate(provider), candidate(key=SECOND)], "goal", [SOURCE])
    assert len(requests) == 1


def test_prompt_bounds_and_no_cross_credential_leakage(wire):
    requests, replies = wire
    candidates = [candidate(), candidate(key=SECOND)]
    with pytest.raises(ValueError, match="Remove provider credentials"):
        brain.generate(candidates, "ordinary goal", [{**SOURCE, "text": SECOND}])
    assert not requests
    replies.extend([httpx.Response(200, json=chat(SECOND)), httpx.Response(200, json=chat())])
    assert brain.generate(candidates, "ordinary goal", [{**SOURCE, "text": "x"*6000}] * 20)["output"] == "useful answer"
    evidence = json.loads(json.loads(requests[0].content)["messages"][-1]["content"])["sources"]
    assert len(evidence) == 12 and len(evidence[0]["text"]) == 4000


def test_invalid_candidate_does_not_prevent_valid_fallback(wire):
    requests, replies = wire
    replies.append(httpx.Response(200, json=chat()))
    assert brain.generate([candidate(key=" "), candidate(key=SECOND)], "ordinary goal", [])["output"] == "useful answer"
    assert [r.headers["authorization"] for r in requests] == ["Bearer " + SECOND]


def test_escaped_key_cannot_be_forwarded_via_a_source(wire):
    key = 'synthetic-key-with-"'
    with pytest.raises(ValueError, match="Remove provider credentials"):
        brain.generate([candidate(key=key)], "ordinary goal", [{**SOURCE, "text": key}])
    assert not wire[0]


@pytest.mark.parametrize("goal,sources", [("", []), (" " * 3, []), ("x"*8001, []), ("goal", None),
                                            ("goal", [1]), ("goal", [{"text": {"secret": KEY}}])])
def test_invalid_input_fails_without_network(wire, goal, sources):
    with pytest.raises(ValueError) as error:
        brain.generate([candidate()], goal, sources)
    assert KEY not in str(error.value) and not wire[0]
