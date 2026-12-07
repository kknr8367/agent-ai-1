"""Anthropic HTTP API executor — DISABLED for this product.

Brain is laptop Claude Code (subscription) via the bridge only.
This module remains so imports do not break; every call refuses.
"""

from __future__ import annotations

from typing import Any

from .base import ExecutionResult, Executor


class AnthropicApiExecutor(Executor):
    name = "anthropic_api"

    def available(self) -> bool:
        return False

    async def run(
        self,
        prompt: str,
        *,
        cwd: str,
        task_id: int,
        meta: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        return ExecutionResult(
            success=False,
            error=(
                "Anthropic API is disabled. Connect the laptop Claude Code bridge "
                "to the GCP VM agent (make bridge-prod). EXECUTOR_MODE=claude_code_local only."
            ),
            executor_name=self.name,
            deferred=False,
            artifacts={"disabled": True, "brain": "claude_code_local_required"},
        )
