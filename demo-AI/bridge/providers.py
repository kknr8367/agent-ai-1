"""Provider-agnostic, OpenAI-compatible chat client for the bring-your-own-key brain.

One client covers OpenRouter, OpenAI, Anthropic's OpenAI-compatible endpoint,
Together, Groq and local vLLM: set base_url + api_key + model. The provider must
support tool/function calling — the agent loop in byo_agent.py depends on it.

httpx is imported lazily so this module (and the agent loop's unit test) import
without the dependency present.
"""

from __future__ import annotations

import os
from typing import Any


class ProviderError(RuntimeError):
    """Raised for missing config or a non-2xx / malformed provider response."""


class LLMProvider:
    def __init__(self, base_url: str, api_key: str, model: str, *, timeout: float = 120.0):
        if not base_url or not api_key or not model:
            raise ProviderError("LLM_BASE_URL, LLM_API_KEY and LLM_MODEL are all required")
        import httpx  # lazy: keep import-time dependency-free

        self.base_url = base_url.rstrip("/")
        self.model = model
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            # OpenRouter asks for these; harmless elsewhere. No user data.
            "HTTP-Referer": "https://github.com/kknr8367/agent-ai-1",
            "X-Title": "demo-AI byo-provider",
        }
        self._http = httpx.Client(base_url=self.base_url, headers=headers, timeout=httpx.Timeout(timeout))

    @classmethod
    def from_env(cls) -> "LLMProvider":
        return cls(
            base_url=os.environ.get("LLM_BASE_URL", ""),
            api_key=os.environ.get("LLM_API_KEY", ""),
            model=os.environ.get("LLM_MODEL", ""),
        )

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        """One OpenAI-compatible chat/completions call with tools. Returns the raw JSON."""
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        resp = self._http.post("/chat/completions", json=payload)
        if resp.status_code >= 400:
            raise ProviderError(f"provider HTTP {resp.status_code}: {resp.text[:500]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError(f"provider returned non-JSON: {resp.text[:300]}") from exc
        if not data.get("choices"):
            raise ProviderError(f"provider response has no choices: {str(data)[:300]}")
        return data

    def close(self) -> None:
        http = getattr(self, "_http", None)
        if http is not None:
            http.close()
