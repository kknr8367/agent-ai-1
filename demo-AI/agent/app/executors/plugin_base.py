"""Base for pluggable AI coding backends (OpenHands, Aider, …).

Claude Code local remains the primary executor. Plugins implement this interface
so agent_adopter can wire them without changing the company/living loops.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class CodingAgentPlugin(ABC):
    plugin_id: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        ...

    @abstractmethod
    def submit(self, *, prompt: str, workspace: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        """Enqueue or run work; return {status, external_id?, log?}."""
        ...


class StubPlugin(CodingAgentPlugin):
    """Placeholder until a backend is vendored under vendor/oss."""

    def __init__(self, plugin_id: str, reason: str = "not installed"):
        self.plugin_id = plugin_id
        self.reason = reason

    def is_available(self) -> bool:
        return False

    def submit(self, *, prompt: str, workspace: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "status": "unavailable",
            "plugin_id": self.plugin_id,
            "reason": self.reason,
            "hint": "Vendor OSS with SPDX via company OSS import, then implement submit()",
        }
