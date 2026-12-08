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


# High-blast-radius actions on a production system. These always require a human,
# regardless of unattended/auto-approve settings — a denylist of "never silently
# automate this" that defense-in-depth keeps even if someone opts into autonomy.
# spend_override is included so lifting the daily spend cap can never be
# auto-cleared, matching safety.yaml's require_human_approval list.
ALWAYS_HUMAN_KINDS: frozenset[str] = frozenset(
    {"secrets", "iam", "deploy_prod", "dangerous_command", "spend_override"}
)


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
        cap = self.daily_cap_usd()
        if current_usd + additional_usd > cap:
            # A spend cap that does not block is not a cap. Exceeding it always
            # requires explicit approval, even in unattended mode.
            return PolicyViolation(
                code="spend_cap",
                message=f"Daily spend cap ${cap:.2f} would be exceeded (now ${current_usd:.2f}).",
                requires_approval=True,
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
        # High-blast-radius kinds always need an independent release authority,
        # even when routine engineering work runs unattended.
        if kind in ALWAYS_HUMAN_KINDS:
            return True
        if settings.unattended_mode and settings.auto_approve:
            return False
        return kind in set(self.policy.get("require_human_approval", []))

    def auto_approvable(self, kind: str) -> bool:
        """Whether the agent may clear this gate without a human.

        By default only genuinely low-risk gates qualify: high-blast-radius kinds
        (secrets/IAM/prod deploy) and anything the policy lists under
        require_human_approval (e.g. spend overrides) always wait for a human.
        """
        if kind in ALWAYS_HUMAN_KINDS:
            return False
        return kind not in set(self.policy.get("require_human_approval", []))

    def production_deploy_allowed(self, approved: bool) -> bool:
        if not self.policy.get("deploy", {}).get("production_requires_approval", True):
            return True
        return approved

    def staging_auto_deploy_allowed(self) -> bool:
        """Two independent opt-ins are required: this policy file flag, and the
        VM's AUTO_DEPLOY_STAGING setting. Neither alone enables unattended staging
        deploys."""
        return bool(self.policy.get("deploy", {}).get("staging_allowed_without_approval", False))


@lru_cache
def get_policy_engine() -> PolicyEngine:
    settings = get_settings()
    return PolicyEngine.from_file(settings.policies_path)
