"""Executor interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ExecutionResult:
    success: bool
    output: str = ""
    error: str = ""
    exit_code: int = 0
    cost_usd: float = 0.0
    artifacts: dict[str, Any] = field(default_factory=dict)
    executor_name: str = ""
    deferred: bool = False  # True when work handed to bridge and awaiting result


class Executor(ABC):
    name: str = "base"

    @abstractmethod
    async def run(self, prompt: str, *, cwd: str, task_id: int, meta: dict[str, Any] | None = None) -> ExecutionResult:
        raise NotImplementedError

    def available(self) -> bool:
        return True
