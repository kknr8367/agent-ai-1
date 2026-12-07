"""Load and enforce safety policies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ..config import get_settings


@dataclass
class PolicyViolation:
    code: str
    message: str
    requires_approval: bool = True


class PolicyEngine:
    def __init__(self, policy: dict[str, Any]):
        self.policy = policy
        patterns = policy.get("forbidden_shell_patterns", [])
        self._forbidden = [re.compile(p, re.IGNORECASE) for p in patterns]

    @classmethod
    def from_file(cls, path: str | Path) -> PolicyEngine:
        p = Path(path)
        if not p.is_absolute():
            # Resolve relative to agent/ root (parent of app/)
            agent_root = Path(__file__).resolve().parents[2]
            p = agent_root / path
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return cls(data)

    def daily_cap_usd(self) -> float:
        settings = get_settings()
        return float(self.policy.get("spend", {}).get("daily_cap_usd", settings.daily_spend_cap_usd))

    def check_shell(self, command: str) -> PolicyViolation | None:
        for rx in self._forbidden:
            if rx.search(command):
                return PolicyViolation(
                    code="forbidden_shell",
                    message=f"Command blocked by safety policy: matched `{rx.pattern}`",
                    requires_approval=True,
                )
        # Soft checks for push to main
        if re.search(r"git\s+push\b.*\b(main|master|prod|production)\b", command, re.I):
            if not self.policy.get("git", {}).get("allow_push_to_main", False):
                return PolicyViolation(
                    code="push_protected_branch",
                    message="Direct push to protected branch is forbidden; open a PR instead.",
                    requires_approval=True,
                )
        return None

    def check_spend(self, current_usd: float, additional_usd: float = 0.0) -> PolicyViolation | None:
        settings = get_settings()
        cap = self.daily_cap_usd()
        if current_usd + additional_usd > cap:
            # Unattended Phase 3: log but do not hard-block the mission loop
            return PolicyViolation(
                code="spend_cap",
                message=f"Daily spend cap ${cap:.2f} would be exceeded (now ${current_usd:.2f}).",
                requires_approval=not (settings.unattended_mode and settings.auto_approve),
            )
        warn_at = float(self.policy.get("spend", {}).get("warn_at_usd", cap * 0.6))
        if current_usd + additional_usd >= warn_at:
            return PolicyViolation(
                code="spend_warn",
                message=f"Approaching daily spend cap (${current_usd + additional_usd:.2f} / ${cap:.2f}).",
                requires_approval=False,
            )
        return None

    def requires_human_for(self, kind: str) -> bool:
        settings = get_settings()
        if settings.unattended_mode and settings.auto_approve:
            return False
        return kind in set(self.policy.get("require_human_approval", []))

    def production_deploy_allowed(self, approved: bool) -> bool:
        if not self.policy.get("deploy", {}).get("production_requires_approval", True):
            return True
        return approved


@lru_cache
def get_policy_engine() -> PolicyEngine:
    settings = get_settings()
    return PolicyEngine.from_file(settings.policies_path)
