"""APScheduler: mission + living + watchdog + company + POWER burst."""

from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler

from .config import get_settings
from .db import SessionLocal
from .models import utcnow
from .services.company_orchestrator import CompanyOrchestrator
from .services.diagnostics import record_tick, reset_ticks, snapshot
from .services.living_system import LivingSystem
from .services.orchestrator import Orchestrator
from .services.power_engine import PowerEngine, burst_parallel_isolated
from .services.upgrade_research import schedule_research
from .services.watchdog import Watchdog

logger = logging.getLogger(__name__)
_scheduler: BackgroundScheduler | None = None


def _mission_tick() -> None:
    db = SessionLocal()
    try:
        result = Orchestrator(db).tick()
        logger.info("mission tick: %s", result)
    except Exception:  # noqa: BLE001
        logger.exception("mission tick failed")
    finally:
        db.close()


def _living_tick() -> None:
    db = SessionLocal()
    try:
        orch = Orchestrator(db)
        living = LivingSystem(db)
        result = living.tick(bridge_online=orch.bridge_online())
        logger.info("living tick: %s", result)
    except Exception:  # noqa: BLE001
        logger.exception("living tick failed")
    finally:
        db.close()


def _watchdog_tick() -> None:
    db = SessionLocal()
    try:
        result = Watchdog(db).tick()
        record_tick("watchdog")
        if result.get("acted"):
            logger.info("watchdog: %s", result)
    except Exception:  # noqa: BLE001
        logger.exception("watchdog tick failed")
    finally:
        db.close()


def _company_tick() -> None:
    db = SessionLocal()
    try:
        orch = Orchestrator(db)
        result = CompanyOrchestrator(db).tick(bridge_online=orch.bridge_online())
        record_tick("company")
        logger.info("company tick: %s", result)
    except Exception:  # noqa: BLE001
        logger.exception("company tick failed")
    finally:
        db.close()


def _power_burst() -> None:
    settings = get_settings()
    try:
        if settings.power_parallel_burst:
            result = burst_parallel_isolated()
        else:
            db = SessionLocal()
            try:
                result = PowerEngine(db).burst()
            finally:
                db.close()
        if "company" in result and "error" not in result["company"]:
            record_tick("company")
        logger.info("power burst: %s", {k: (v.get("acted") if isinstance(v, dict) else v) for k, v in result.items()})
    except Exception:  # noqa: BLE001
        logger.exception("power burst failed")


def _market_watch() -> None:
    with SessionLocal() as db:
        try:
            count = schedule_research(db, get_settings().upgrade_research_days)
            if count:
                logger.info("Queued %d market research reviews", count)
        except Exception:
            logger.exception("Market research scheduling failed")


def _production_monitor() -> None:
    with SessionLocal() as db:
        report = snapshot(db, get_settings())
        alerts = report["alerts"]
        if alerts:
            logger.warning("agent_production_degraded alerts=%s", ",".join(alerts))
        else:
            logger.info("agent_production_healthy")


def _audit_export() -> None:
    try:
        from .services.audit_export import flush_bigquery_audit

        flush_bigquery_audit()
        record_tick("bigquery_audit")
    except Exception:  # noqa: BLE001 - the outbox is intentionally retryable
        logger.exception("BigQuery audit export failed")


def _cloud_archive() -> None:
    try:
        from .services.cloud_archive import archive_control_plane

        uri = archive_control_plane()
        if uri:
            logger.info("GCS control-plane archive created: %s", uri)
            record_tick("gcs_archive")
    except Exception:  # noqa: BLE001 - next scheduled archive retries
        logger.exception("GCS control-plane archive failed")


def start_scheduler() -> BackgroundScheduler | None:
    global _scheduler
    settings = get_settings()
    if not settings.enable_scheduler:
        logger.info("scheduler disabled")
        return None
    if _scheduler and _scheduler.running:
        return _scheduler
    reset_ticks()
    _scheduler = BackgroundScheduler()

    if settings.power_mode and settings.power_burst_enabled and not settings.agent_production_mode:
        # Single high-frequency burst replaces slower separate loops for max productivity
        _scheduler.add_job(
            _power_burst,
            "interval",
            seconds=settings.power_burst_seconds,
            id="power_burst",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # Keep a light watchdog on its own cadence
        if settings.watchdog_enabled:
            _scheduler.add_job(
                _watchdog_tick,
                "interval",
                seconds=settings.watchdog_tick_seconds,
                next_run_time=utcnow(),
                id="watchdog_tick",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
    else:
        if settings.legacy_mission_enabled:
            _scheduler.add_job(
                _mission_tick, "interval", seconds=settings.mission_tick_seconds, id="mission_tick",
                replace_existing=True, max_instances=1, coalesce=True,
            )
        if settings.living_system_enabled:
            _scheduler.add_job(
                _living_tick,
                "interval",
                seconds=settings.living_tick_seconds,
                id="living_tick",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
        if settings.watchdog_enabled:
            _scheduler.add_job(
                _watchdog_tick,
                "interval",
                seconds=settings.watchdog_tick_seconds,
                next_run_time=utcnow(),
                id="watchdog_tick",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
        if settings.company_enabled:
            _scheduler.add_job(
                _company_tick,
                "interval",
                seconds=settings.company_tick_seconds,
                next_run_time=utcnow(),
                id="company_tick",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )

    if settings.company_enabled and settings.upgrade_research_days > 0:
        _scheduler.add_job(
            _market_watch, "interval", hours=1, id="market_watch",
            replace_existing=True, max_instances=1, coalesce=True,
        )
    if settings.agent_production_mode:
        _scheduler.add_job(
            _production_monitor, "interval", seconds=60, id="production_monitor",
            replace_existing=True, max_instances=1, coalesce=True,
        )
    if settings.bigquery_enabled:
        _scheduler.add_job(
            _audit_export, "interval", seconds=settings.bigquery_flush_seconds,
            next_run_time=utcnow(), id="bigquery_audit",
            replace_existing=True, max_instances=1, coalesce=True,
        )
    if settings.gcs_archive_bucket:
        _scheduler.add_job(
            _cloud_archive, "interval", hours=settings.gcs_archive_hours,
            next_run_time=utcnow(), id="gcs_archive",
            replace_existing=True, max_instances=1, coalesce=True,
        )
    _scheduler.start()
    logger.info(
        "scheduler POWER=%s burst=%ss mission=%ss company=%ss living=%ss",
        settings.power_mode,
        settings.power_burst_seconds,
        settings.mission_tick_seconds,
        settings.company_tick_seconds,
        settings.living_tick_seconds,
    )
    return _scheduler


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
