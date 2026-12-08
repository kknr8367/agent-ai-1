"""Anthropic HTTP coding executor — disabled.

Coding runs on the bridge. The workbench's optional, text-only inference
adapter is separate and cannot execute coding packets.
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
                "The Anthropic API coding executor is disabled. Connect the laptop Claude Code bridge "
                "to the GCP VM agent (make bridge-prod). EXECUTOR_MODE=claude_code_local only."
            ),
            executor_name=self.name,
            deferred=False,
            artifacts={"disabled": True, "brain": "claude_code_local_required"},
        )
