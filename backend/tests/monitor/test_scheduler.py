"""
Tests for APScheduler configuration.

TDD: Written before implementing app/monitor/scheduler.py
"""

from datetime import timedelta
from app.utils.timeutil import utcnow
from unittest import mock

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger


class TestSchedulerSetup:
    """Tests for basic scheduler lifecycle."""

    @pytest.mark.asyncio
    async def test_scheduler_starts(self):
        """Happy path: scheduler can be started within a running event loop."""
        sched = AsyncIOScheduler()
        assert not sched.running
        sched.start()
        assert sched.running
        sched.shutdown(wait=False)

    def test_register_jobs_adds_expected_job_count(self):
        """register_jobs() registers the expected number of jobs."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        startup_time = utcnow()
        register_jobs(startup_time, scheduler=sched)

        # We expect exactly 22 jobs:
        # Tier 2: auto_buy, rebalance, transfer_sync, account_snapshot, ban_monitor, report_scheduler (6)
        # Tier 3: content_news, content_videos, domain_blacklist, debt_ceiling, coin_review,
        #          trading_pair (6)
        # Cleanup: decision_logs, failed_condition_logs, failed_orders, revoked_tokens,
        #           old_reports, sessions, rate_limit_attempts, memory_caches (8)
        # Total: 20 jobs
        # (May vary by 1-2 based on final design)
        jobs = sched.get_jobs()
        assert len(jobs) >= 18, f"Expected at least 18 jobs, got {len(jobs)}: {[j.id for j in jobs]}"

    def test_job_ids_are_unique(self):
        """All registered job IDs are unique strings."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        startup_time = utcnow()
        register_jobs(startup_time, scheduler=sched)

        job_ids = [j.id for j in sched.get_jobs()]
        assert len(job_ids) == len(set(job_ids)), f"Duplicate job IDs: {job_ids}"

    def test_interval_trigger_seconds_for_auto_buy(self):
        """auto_buy_monitor job uses IntervalTrigger with seconds=10."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        startup_time = utcnow()
        register_jobs(startup_time, scheduler=sched)

        job = sched.get_job("auto_buy_monitor")
        assert job is not None, "auto_buy_monitor job not found"
        assert isinstance(job.trigger, IntervalTrigger)
        assert job.trigger.interval.total_seconds() == 10

    def test_interval_trigger_seconds_for_rebalance(self):
        """rebalance_monitor job uses IntervalTrigger with seconds=30."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        startup_time = utcnow()
        register_jobs(startup_time, scheduler=sched)

        job = sched.get_job("rebalance_monitor")
        assert job is not None, "rebalance_monitor job not found"
        assert isinstance(job.trigger, IntervalTrigger)
        assert job.trigger.interval.total_seconds() == 30

    def test_cleanup_jobs_have_max_instances_1(self):
        """All cleanup jobs have max_instances=1 to prevent overlapping."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        startup_time = utcnow()
        register_jobs(startup_time, scheduler=sched)

        cleanup_job_ids = [
            "cleanup_decision_logs", "cleanup_failed_condition_logs",
            "cleanup_failed_orders", "cleanup_revoked_tokens",
            "cleanup_old_reports", "cleanup_sessions",
            "cleanup_rate_limit_attempts", "cleanup_memory_caches",
        ]
        for job_id in cleanup_job_ids:
            job = sched.get_job(job_id)
            assert job is not None, f"Job {job_id} not found"
            assert job.max_instances == 1, f"Job {job_id} should have max_instances=1"

    def test_startup_delay_applied_for_snapshot_job(self):
        """account_snapshot job fires at startup + 5 minutes (not immediately)."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        startup_time = utcnow()
        register_jobs(startup_time, scheduler=sched)

        job = sched.get_job("account_snapshot")
        assert job is not None
        # next_run_time should be ~5 minutes after startup_time
        expected_min = startup_time + timedelta(minutes=4, seconds=50)
        expected_max = startup_time + timedelta(minutes=5, seconds=10)
        nrt = job.next_run_time
        # Strip timezone for comparison (job uses UTC, startup_time is naive)
        if nrt.tzinfo is not None:
            nrt = nrt.replace(tzinfo=None)
        assert expected_min <= nrt <= expected_max, (
            f"account_snapshot next_run_time {nrt} not in expected range"
        )

    def test_register_jobs_single_call_produces_unique_ids(self):
        """A single register_jobs() call produces no duplicate job IDs."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        startup_time = utcnow()
        register_jobs(startup_time, scheduler=sched)
        job_ids = [j.id for j in sched.get_jobs()]
        assert len(job_ids) == len(set(job_ids)), (
            f"Duplicate job IDs found: {[jid for jid in job_ids if job_ids.count(jid) > 1]}"
        )

    @pytest.mark.parametrize("job_id", ["content_refresh_news", "content_refresh_videos", "cleanup_memory_caches"])
    def test_split_web_role_owns_content_refresh_and_its_own_memory_cleanup(self, job_id):
        """The web process holds chat/websocket, game-room and request-limiter
        memory; only a job in that process can prune it (the trader's copy of
        the cleanup job prunes the trader's own, unrelated memory)."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        register_jobs(utcnow(), scheduler=sched, process_role="web")

        assert {job.id for job in sched.get_jobs()} == {
            "content_refresh_news",
            "content_refresh_videos",
            "cleanup_memory_caches",
        }
        assert sched.get_job(job_id) is not None

    def test_split_trader_role_excludes_content_refresh_jobs(self):
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        register_jobs(utcnow(), scheduler=sched, process_role="trader")

        assert sched.get_job("auto_buy_monitor") is not None
        assert sched.get_job("content_refresh_news") is None
        assert sched.get_job("content_refresh_videos") is None

    def test_register_jobs_rejects_unknown_process_role(self):
        from app.monitor.scheduler import register_jobs

        with pytest.raises(ValueError, match="scheduler process role"):
            register_jobs(utcnow(), scheduler=AsyncIOScheduler(), process_role="unknown")

    def test_trading_pair_monitor_runs_shortly_after_startup(self):
        """Delisted configured pairs are pruned soon after app startup."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        startup_time = utcnow()
        register_jobs(startup_time, scheduler=sched)

        job = sched.get_job("trading_pair_monitor")
        assert job is not None
        expected_min = startup_time + timedelta(seconds=35)
        expected_max = startup_time + timedelta(seconds=55)
        nrt = job.next_run_time
        if nrt.tzinfo is not None:
            nrt = nrt.replace(tzinfo=None)
        assert expected_min <= nrt <= expected_max, (
            f"trading_pair_monitor next_run_time {nrt} not in expected range"
        )

    def test_delist_risk_job_bootstraps_missing_durable_cadence(self):
        """The first release with durable cadence must not reclassify after restart."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        register_jobs(utcnow(), scheduler=sched)

        job = sched.get_job("delist_risk_classifier")
        assert job is not None
        assert job.kwargs == {"initialize_missing_cadence": True}
        assert isinstance(job.trigger, IntervalTrigger)
        assert job.trigger.interval == timedelta(hours=1)


class TestErrorListener:
    """Tests for the error listener behavior."""

    def test_error_listener_logs_on_job_exception(self):
        """Error listener logs to logger.error when a job raises."""
        from app.monitor.scheduler import _job_error_handler

        mock_event = mock.MagicMock()
        mock_event.exception = ValueError("test error")
        mock_event.job_id = "test_job"
        mock_event.traceback = None

        with mock.patch("app.monitor.scheduler.logger") as mock_logger:
            _job_error_handler(mock_event)
            mock_logger.error.assert_called_once()
            call_args = mock_logger.error.call_args[0][0]
            assert "test_job" in call_args
            assert "ValueError" in call_args

    def test_error_listener_silent_when_no_exception(self):
        """Error listener does nothing when event.exception is None/falsy."""
        from app.monitor.scheduler import _job_error_handler

        mock_event = mock.MagicMock()
        mock_event.exception = None

        with mock.patch("app.monitor.scheduler.logger") as mock_logger:
            _job_error_handler(mock_event)
            mock_logger.error.assert_not_called()

    def test_error_listener_ignores_cancelled_shutdown_jobs(self):
        """Cancelled jobs during service shutdown should not log noisy tracebacks."""
        import asyncio
        from app.monitor.scheduler import _job_error_handler

        mock_event = mock.MagicMock()
        mock_event.exception = asyncio.CancelledError()
        mock_event.job_id = "auto_buy_monitor"
        mock_event.traceback = "cancelled while shutting down"

        with mock.patch("app.monitor.scheduler.logger") as mock_logger:
            _job_error_handler(mock_event)
            mock_logger.error.assert_not_called()
            mock_logger.debug.assert_called_once()


class TestAccountSnapshotScheduling:
    """The daily snapshot must survive slow post-restart startups.

    Regression: after crash-loop restarts the event loop stays saturated for
    minutes (stream backfills, reconciliation retries). With APScheduler's
    default ~1s misfire grace the startup+5min fire is skipped as a misfire
    and the next run lands 24h later — silently starving the 7D/14D chart.
    """

    def test_account_snapshot_job_tolerates_slow_startup(self):
        """account_snapshot must carry a generous misfire grace time."""
        from app.monitor.scheduler import register_jobs

        sched = AsyncIOScheduler()
        register_jobs(utcnow(), scheduler=sched, process_role="trader")

        job = sched.get_job("account_snapshot")
        assert job is not None
        assert isinstance(job.trigger, IntervalTrigger)
        assert job.trigger.interval == timedelta(hours=24)
        assert (job.misfire_grace_time or 0) >= 3600, (
            f"misfire_grace_time={job.misfire_grace_time} — a saturated "
            "post-restart loop would misfire the daily snapshot"
        )


class TestSchedulerTimezone:
    """Startup offsets are naive UTC (utcnow()); the scheduler must read them as UTC."""

    @pytest.mark.asyncio
    async def test_all_interval_triggers_are_utc_on_a_non_utc_host(self, monkeypatch):
        from datetime import timezone
        from zoneinfo import ZoneInfo

        import apscheduler.triggers.interval as interval_module
        from app.monitor import scheduler as scheduler_mod

        monkeypatch.setattr(
            interval_module, "get_localzone", lambda: ZoneInfo("America/Los_Angeles")
        )
        sched = scheduler_mod.build_scheduler()
        sched.start(paused=True)
        try:
            scheduler_mod.register_jobs(utcnow(), scheduler=sched, process_role="combined")
            triggers = [job.trigger for job in sched.get_jobs()]
            assert len(triggers) == 25, f"expected all 25 interval jobs, got {len(triggers)}"
            non_utc = [trigger for trigger in triggers if trigger.timezone != timezone.utc]
            assert not non_utc, (
                "interval triggers must pin their timezone instead of inheriting the host local zone: "
                f"{[(trigger, trigger.timezone) for trigger in non_utc]}"
            )
        finally:
            sched.shutdown(wait=False)

    @pytest.mark.asyncio
    async def test_startup_offsets_fire_on_time_on_a_non_utc_host(self):
        """On a PDT host a naive-UTC next_run_time read as local time fired every
        startup-offset job ~7h late (prod: delist classifier starved 3 weeks)."""
        import datetime as dt
        from zoneinfo import ZoneInfo

        from app.monitor import scheduler as scheduler_mod

        with mock.patch(
            "apscheduler.schedulers.base.get_localzone", return_value=ZoneInfo("America/Los_Angeles"),
        ):
            sched = scheduler_mod.build_scheduler()
        sched.start(paused=True)
        try:
            scheduler_mod.register_jobs(utcnow(), scheduler=sched, process_role="trader")
            now = dt.datetime.now(dt.timezone.utc)
            # A first run is either a startup offset (minutes) or one full
            # interval away (jobs without an offset); a 7h skew is neither.
            late = {
                j.id: j.next_run_time - now for j in sched.get_jobs()
                if j.next_run_time - now > timedelta(hours=2)
                and abs(j.next_run_time - now - j.trigger.interval) > timedelta(minutes=1)
            }
            assert not late, f"jobs scheduled hours late: {late}"
        finally:
            sched.shutdown(wait=False)


class TestSchedulerMisfireGrace:
    """A busy trader loop runs 1-3s late; the default 1s grace dropped runs."""

    @pytest.mark.asyncio
    async def test_every_job_tolerates_event_loop_lag(self):
        from app.monitor import scheduler as scheduler_mod

        sched = scheduler_mod.build_scheduler()
        scheduler_mod.register_jobs(utcnow(), scheduler=sched, process_role="trader")
        # Pending jobs get scheduler defaults applied on start; resolve them now.
        sched.start(paused=True)
        try:
            short = {j.id: j.misfire_grace_time for j in sched.get_jobs()
                     if j.misfire_grace_time is not None and j.misfire_grace_time < 60}
            assert not short, f"jobs that drop runs when the loop lags: {short}"
        finally:
            sched.shutdown(wait=False)
