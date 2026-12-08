"""OpenRouter reasoning executor with server-side credentials only."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from ..config import get_settings
from ..services.secrets_store import get_secret
from .base import ExecutionResult, Executor

logger = logging.getLogger(__name__)
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


def _api_key() -> str:
    settings = get_settings()
    try:
        stored = get_secret(settings.openrouter_secret_name)
    except Exception:  # noqa: BLE001 - status must not leak provider/secret errors
        logger.warning("OpenRouter secret lookup failed")
        stored = None
    return stored or settings.openrouter_api_key


def openrouter_configured() -> bool:
    return bool(get_settings().openrouter_enabled and _api_key())


class OpenRouterExecutor(Executor):
    """Runs text reasoning; it intentionally has no filesystem or shell tools."""

    name = "openrouter"

    def __init__(self, client: httpx.AsyncClient | None = None):
        self.settings = get_settings()
        self.client = client

    def available(self) -> bool:
        return openrouter_configured()

    async def run(
        self,
        prompt: str,
        *,
        cwd: str,
        task_id: int,
        meta: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        del cwd, task_id
        if not self.settings.openrouter_enabled:
            return ExecutionResult(success=False, error="OpenRouter is disabled", executor_name=self.name)
        key = _api_key()
        if not key:
            return ExecutionResult(
                success=False,
                error="OpenRouter key is not configured server-side",
                executor_name=self.name,
            )
        meta = meta or {}
        models = [self.settings.openrouter_model, *[
            model.strip() for model in self.settings.openrouter_fallback_models.split(",") if model.strip()
        ]]
        body: dict[str, Any] = {
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are HorizonVigil's planning and reporting brain. Return evidence-based, concise output. "
                        "Never claim that you edited files, ran commands, deployed, or inspected live systems. "
                        "Those actions belong to separately sandboxed workers."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "max_tokens": int(meta.get("max_tokens") or self.settings.openrouter_max_tokens),
        }
        if len(models) == 1:
            body["model"] = models[0]
        else:
            body["models"] = models
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "X-Title": self.settings.app_name,
        }
        owns_client = self.client is None
        client = self.client or httpx.AsyncClient(timeout=self.settings.openrouter_timeout_seconds)
        try:
            response = await client.post(OPENROUTER_URL, headers=headers, json=body)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or "error" in payload:
                raise ValueError("Invalid OpenRouter response")
            output = payload["choices"][0]["message"]["content"]
            if isinstance(output, list):
                output = "".join(block["text"] for block in output if block["type"] == "text")
            if not isinstance(output, str) or not output.strip():
                raise ValueError("OpenRouter returned no text output")
            model = payload.get("model") or models[0]
            if not isinstance(model, str) or key in model or key in output:
                raise ValueError("Unsafe OpenRouter response")
            usage = payload.get("usage") or {}
            cost = float(usage.get("cost") or 0.0)
            return ExecutionResult(
                success=True,
                output=output.strip(),
                cost_usd=max(0.0, cost),
                executor_name=self.name,
                artifacts={
                    "provider": "openrouter",
                    "model": model,
                    "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                    "completion_tokens": int(usage.get("completion_tokens") or 0),
                },
            )
        except httpx.HTTPStatusError as exc:
            return ExecutionResult(
                success=False,
                error=f"OpenRouter request rejected with HTTP {exc.response.status_code}",
                exit_code=1,
                executor_name=self.name,
            )
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
            return ExecutionResult(
                success=False,
                error="OpenRouter request failed or returned an invalid response",
                exit_code=1,
                executor_name=self.name,
            )
        finally:
            if owns_client:
                await client.aclose()
