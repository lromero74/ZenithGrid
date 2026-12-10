"""
APScheduler configuration for ZenithGrid background jobs.

Tier 2 (near-real-time) and Tier 3 (batch) tasks are registered here.
Tier 1 tasks (trading monitors) remain as asyncio.create_task() in main.py.

Jobs are registered via register_jobs(startup_time) called from startup_event().
The scheduler uses AsyncIOScheduler so it shares the FastAPI event loop.
"""

import logging
import asyncio
from datetime import datetime, timedelta, timezone

from apscheduler.events import EVENT_JOB_ERROR
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)

# MemoryJobStore (APScheduler default) — jobs run fresh each restart.
# RedisJobStore was attempted but APScheduler pickles the entire job object
# (including bound-method targets), which fails when those objects hold
# threading.Lock attributes.  The interval-based jobs here tolerate missing
# one cycle at restart, so in-memory state is sufficient.


def build_scheduler() -> AsyncIOScheduler:
    """Construct the process scheduler, pinned to UTC.

    Every startup offset is built from naive-UTC ``utcnow()``; APScheduler reads
    a naive ``next_run_time`` in the scheduler's timezone, which defaults to the
    host's. On a non-UTC host (fedora.local is PDT) that pushed each offset job
    ~7h out, so jobs like the daily delist-risk classifier never fired between
    deploys.
    """
    # misfire_grace_time: the trader's loop routinely runs 1-3s late; with
    # APScheduler's 1s default a late fire is dropped and the job slips a full
    # interval (a weekly job by a week). coalesce collapses any backlog into
    # a single run. Jobs that set their own grace keep it.
    return AsyncIOScheduler(
        timezone=timezone.utc,
        job_defaults={"misfire_grace_time": 300, "coalesce": True},
    )


scheduler = build_scheduler()


def _utc_interval_trigger(**interval: int) -> IntervalTrigger:
    """Build interval triggers in UTC, independent of the host's local zone."""
    return IntervalTrigger(timezone=timezone.utc, **interval)


def _job_error_handler(event):
    if event.exception:
        if isinstance(event.exception, asyncio.CancelledError):
            logger.debug("APScheduler job '%s' cancelled during shutdown", event.job_id)
            return
        logger.error(
            f"APScheduler job '{event.job_id}' raised {type(event.exception).__name__}: {event.exception}",
            exc_info=(type(event.exception), event.exception, event.traceback),
        )


def register_jobs(
    startup_time: datetime,
    scheduler: AsyncIOScheduler = scheduler,
    *,
    process_role: str = "combined",
) -> None:
    """Register only the jobs owned by this process role."""
    if process_role not in {"combined", "web", "trader"}:
        raise ValueError("scheduler process role must be combined, web, or trader")
    scheduler.add_listener(_job_error_handler, EVENT_JOB_ERROR)
    if process_role == "web":
        _register_content_jobs(scheduler)
        _register_memory_cleanup_job(startup_time, scheduler)  # each process prunes its own memory
        logger.info("APScheduler: registered %s web jobs", len(scheduler.get_jobs()))
        return
    _register_tier2_jobs(startup_time, scheduler)
    _register_tier3_jobs(startup_time, scheduler, include_content=process_role == "combined")
    _register_cleanup_jobs(startup_time, scheduler)
    logger.info("APScheduler: registered %s %s jobs", len(scheduler.get_jobs()), process_role)


def _register_tier2_jobs(startup_time: datetime, scheduler: AsyncIOScheduler) -> None:
    """Tier 2: near-real-time monitors (seconds-to-minutes cadence)."""
    from app.services.monitors.auto_buy_monitor import auto_buy_monitor
    scheduler.add_job(
        auto_buy_monitor.run_once,
        _utc_interval_trigger(seconds=10),
        id="auto_buy_monitor",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )

    from app.services.rebalance.rebalance_monitor import rebalance_monitor
    scheduler.add_job(
        rebalance_monitor.run_once,
        _utc_interval_trigger(seconds=30),
        id="rebalance_monitor",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )

    from app.services.alert_rules_service import evaluate_alert_rules
    scheduler.add_job(
        evaluate_alert_rules,
        _utc_interval_trigger(minutes=10),
        id="alert_rules_evaluator",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )

    from app.services.transfer_sync_service import run_transfer_sync_once
    scheduler.add_job(
        run_transfer_sync_once,
        _utc_interval_trigger(hours=24),
        id="transfer_sync",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=20),
    )

    from app.services.account.account_snapshot_service import run_account_snapshot_once
    scheduler.add_job(
        run_account_snapshot_once,
        _utc_interval_trigger(hours=24),
        id="account_snapshot",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=5),
        # Post-restart startups saturate the loop for minutes (stream
        # backfills, reconciliation retries). Without grace the startup+5min
        # fire misfires and the next run lands 24h later, silently starving
        # the 7D/14D chart.
        misfire_grace_time=3600,
    )

    from app.services.delist_risk.classifier import run_delist_risk_classifier_once
    scheduler.add_job(
        run_delist_risk_classifier_once,
        _utc_interval_trigger(hours=1),
        id="delist_risk_classifier",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=30),
        kwargs={"initialize_missing_cadence": True},
    )

    from app.services.monitors.ban_monitor import run_ban_monitor_once
    scheduler.add_job(
        run_ban_monitor_once,
        _utc_interval_trigger(hours=24),
        id="ban_monitor",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(seconds=30),
    )

    from app.services.monitors.blacklist_liquidation_monitor import run_blacklist_liquidation_once
    scheduler.add_job(
        run_blacklist_liquidation_once,
        _utc_interval_trigger(minutes=5),
        id="blacklist_liquidation",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=3),
    )

    from app.services.reports.report_scheduler import run_report_scheduler_once
    scheduler.add_job(
        run_report_scheduler_once,
        _utc_interval_trigger(minutes=15),
        id="report_scheduler",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )


def _register_content_jobs(scheduler: AsyncIOScheduler) -> None:
    """Keep external content fan-out off the split trading event loop."""
    from app.services.content_refresh_service import content_refresh_service
    scheduler.add_job(
        content_refresh_service.refresh_news,
        _utc_interval_trigger(minutes=30),
        id="content_refresh_news",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        content_refresh_service.refresh_videos,
        _utc_interval_trigger(hours=1),
        id="content_refresh_videos",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )


def _register_tier3_jobs(
    startup_time: datetime,
    scheduler: AsyncIOScheduler,
    *,
    include_content: bool,
) -> None:
    """Tier 3: batch jobs (hours-to-weeks cadence)."""
    if include_content:
        _register_content_jobs(scheduler)

    from app.services.domain_blacklist_service import domain_blacklist_service
    scheduler.add_job(
        domain_blacklist_service.run_once,
        _utc_interval_trigger(weeks=1),
        id="domain_blacklist",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )

    from app.services.monitors.debt_ceiling_monitor import debt_ceiling_monitor
    scheduler.add_job(
        debt_ceiling_monitor.run_once,
        _utc_interval_trigger(weeks=1),
        id="debt_ceiling_monitor",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )

    from app.services.coin_review_service import run_coin_review_once
    scheduler.add_job(
        run_coin_review_once,
        _utc_interval_trigger(days=7),
        id="coin_review",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=60),
    )

    from app.services.monitors.delisted_pair_monitor import trading_pair_monitor
    scheduler.add_job(
        trading_pair_monitor.run_once,
        _utc_interval_trigger(hours=24),
        id="trading_pair_monitor",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(seconds=45),
    )

    # Seasonality mode transitions (risk_on ↔ risk_off) — not only on toggle enable
    from app.services.seasonality_service import run_seasonality_mode_check_job
    scheduler.add_job(
        run_seasonality_mode_check_job,
        _utc_interval_trigger(hours=1),
        id="seasonality_mode_check",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=5),
    )

    # AI provider drift: dead models / dead keys surfaced as settings-UI dots.
    # Inference-free (free list-models endpoints + local failure rollup).
    from app.services.ai_drift_monitor import run_ai_drift_check_once
    scheduler.add_job(
        run_ai_drift_check_once,
        _utc_interval_trigger(hours=24),
        id="ai_drift_check",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=50),
        misfire_grace_time=3600,
    )


def _register_memory_cleanup_job(startup_time: datetime, scheduler: AsyncIOScheduler) -> None:
    """Prune this process's in-memory caches (chat/websocket limiters, game
    rooms, monitor caches); parts owned by the other role are no-ops here."""
    from app.cleanup_jobs import cleanup_in_memory_caches

    scheduler.add_job(
        cleanup_in_memory_caches,
        _utc_interval_trigger(minutes=5),
        id="cleanup_memory_caches",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=2),
    )


def _register_cleanup_jobs(startup_time: datetime, scheduler: AsyncIOScheduler) -> None:
    """Periodic database/cache hygiene jobs."""
    from app.cleanup_jobs import (
        cleanup_expired_revoked_tokens,
        cleanup_expired_sessions,
        cleanup_failed_condition_logs,
        cleanup_old_ai_opinion_logs,
        cleanup_old_decision_logs,
        cleanup_old_failed_orders,
        cleanup_old_rate_limit_attempts,
        cleanup_old_reports,
    )

    scheduler.add_job(
        cleanup_old_decision_logs,
        _utc_interval_trigger(hours=24),
        id="cleanup_decision_logs",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=10),
    )
    scheduler.add_job(
        cleanup_failed_condition_logs,
        _utc_interval_trigger(hours=6),
        id="cleanup_failed_condition_logs",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=15),
    )
    scheduler.add_job(
        cleanup_old_failed_orders,
        _utc_interval_trigger(hours=6),
        id="cleanup_failed_orders",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=20),
    )
    scheduler.add_job(
        cleanup_expired_revoked_tokens,
        _utc_interval_trigger(hours=24),
        id="cleanup_revoked_tokens",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=30),
    )
    scheduler.add_job(
        cleanup_old_reports,
        _utc_interval_trigger(weeks=1),
        id="cleanup_old_reports",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=45),
    )
    scheduler.add_job(
        cleanup_expired_sessions,
        _utc_interval_trigger(hours=24),
        id="cleanup_sessions",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=35),
    )
    scheduler.add_job(
        cleanup_old_rate_limit_attempts,
        _utc_interval_trigger(hours=1),
        id="cleanup_rate_limit_attempts",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    _register_memory_cleanup_job(startup_time, scheduler)
    scheduler.add_job(
        cleanup_old_ai_opinion_logs,
        _utc_interval_trigger(hours=24),
        id="cleanup_ai_opinion_logs",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
        next_run_time=startup_time + timedelta(minutes=40),
    )
