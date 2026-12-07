"""
POWER MODE — high-throughput end-to-end delivery.

- Burst: run company + living + mission ticks in one cycle
- Parallel goals across products
- Collapse non-coding roles in one tick (CEO…TechLead handoffs without waiting)
- Keep Claude Code as the only coding brain
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from .company_orchestrator import CompanyOrchestrator
from .living_system import LivingSystem
from .orchestrator import Orchestrator
from .watchdog import Watchdog

log = logging.getLogger("power")


class PowerEngine:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()

    def status(self) -> dict[str, Any]:
        s = self.settings
        orch = Orchestrator(self.db)
        return {
            "power_mode": s.power_mode,
            "bridge_online": orch.bridge_online(),
            "parallel_goals": s.power_parallel_goals,
            "parallel_bridge_workers": s.power_bridge_workers,
            "collapse_roles": s.power_collapse_roles,
            "burst_enabled": s.power_burst_enabled,
            "intervals": {
                "mission": s.mission_tick_seconds,
                "company": s.company_tick_seconds,
                "living": s.living_tick_seconds,
                "watchdog": s.watchdog_tick_seconds,
                "power_burst": s.power_burst_seconds,
            },
        }

    def burst(self) -> dict[str, Any]:
        """Run all engines once — company can fan out multiple goals."""
        results: dict[str, Any] = {"power_mode": self.settings.power_mode}
        orch = Orchestrator(self.db)
        online = orch.bridge_online()

        # Apply bridge results / company / living first (sequential for DB safety)
        results["mission"] = orch.tick()
        company = CompanyOrchestrator(self.db)
        if self.settings.company_enabled:
            results["company"] = company.tick_power(bridge_online=online)
        if self.settings.living_system_enabled:
            results["living"] = LivingSystem(self.db).tick(bridge_online=online)
        if self.settings.watchdog_enabled:
            results["watchdog"] = Watchdog(self.db).tick()
        results["acted"] = any(
            isinstance(v, dict) and v.get("acted") for v in results.values() if isinstance(v, dict)
        )
        return results


def burst_parallel_isolated() -> dict[str, Any]:
    """
    Optional parallel burst using isolated DB sessions (mission/company/living/watchdog).
    Used by scheduler when POWER_MODE + POWER_PARALLEL_BURST.
    """
    settings = get_settings()
    out: dict[str, Any] = {}

    def _run(name: str, fn) -> tuple[str, Any]:  # type: ignore[no-untyped-def]
        db = SessionLocal()
        try:
            return name, fn(db)
        except Exception as exc:  # noqa: BLE001
            log.exception("power parallel %s failed", name)
            return name, {"acted": False, "error": str(exc)}
        finally:
            db.close()

    jobs = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = []
        futures.append(pool.submit(_run, "mission", lambda db: Orchestrator(db).tick()))
        if settings.company_enabled:
            futures.append(
                pool.submit(
                    _run,
                    "company",
                    lambda db: CompanyOrchestrator(db).tick_power(
                        bridge_online=Orchestrator(db).bridge_online()
                    ),
                )
            )
        if settings.living_system_enabled:
            futures.append(
                pool.submit(
                    _run,
                    "living",
                    lambda db: LivingSystem(db).tick(bridge_online=Orchestrator(db).bridge_online()),
                )
            )
        if settings.watchdog_enabled:
            futures.append(pool.submit(_run, "watchdog", lambda db: Watchdog(db).tick()))
        for fut in as_completed(futures):
            name, result = fut.result()
            out[name] = result
            jobs.append(name)
    out["parallel_jobs"] = jobs
    out["power_mode"] = settings.power_mode
    return out
