"""Provider-agnostic, OpenAI-compatible chat client for the bring-your-own-key brain.

One client covers OpenRouter, OpenAI, Anthropic's OpenAI-compatible endpoint,
Together, Groq and local vLLM: set base_url + api_key + model. The provider must
support tool/function calling — the agent loop in byo_agent.py depends on it.

httpx is imported lazily so this module (and the agent loop's unit test) import
without the dependency present.
"""

from __future__ import annotations

import os
import time
from typing import Any

# Transient statuses worth retrying: shared-pool rate limits and upstream blips.
_RETRY_STATUS = {429, 500, 502, 503, 529}
try:
    _MAX_RETRIES = min(8, max(0, int(os.environ.get("LLM_MAX_RETRIES", "4"))))
except ValueError:
    _MAX_RETRIES = 4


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
        import httpx

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        for attempt in range(_MAX_RETRIES + 1):
            try:
                resp = self._http.post("/chat/completions", json=payload)
            except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
                # The caller records ProviderError text in the packet result.
                raise ProviderError("Provider connection failed") from None
            if resp.status_code not in _RETRY_STATUS or attempt == _MAX_RETRIES:
                break
            # Honor Retry-After when present, else exponential backoff (1,2,4,8s).
            try:
                delay = float(resp.headers.get("retry-after", ""))
            except ValueError:
                delay = 2.0 ** attempt
            time.sleep(max(0.0, min(delay, 30.0)))
        if not 200 <= resp.status_code < 300:
            raise ProviderError(f"provider HTTP {resp.status_code}")
        try:
            data = resp.json()
        except (ValueError, RecursionError):
            raise ProviderError("Provider returned invalid JSON") from None
        if not isinstance(data, dict) or not isinstance(data.get("choices"), list) or not data["choices"]:
            raise ProviderError("Provider response has no choices")
        if not isinstance(data["choices"][0], dict) or not isinstance(data["choices"][0].get("message"), dict):
            raise ProviderError("Provider returned an invalid choice")
        return data

    def close(self) -> None:
        http = getattr(self, "_http", None)
        if http is not None:
            http.close()
