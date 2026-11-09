"""Guards for the event-loop starvation alarm (loop lag sampler + per-bot cycle staleness)."""
import asyncio
import logging
import time

import pytest

from app.constants import (
    BOT_CYCLE_STALE_INTERVAL_MULTIPLIER,
    LOOP_LAG_SUSTAINED_SAMPLES,
    LOOP_LAG_WARN_SECONDS,
)
from app.services.loop_health import BotCycleTracker, LoopLagSampler


class TestLoopLagMath:
    def test_lag_is_overshoot_never_negative(self):
        s = LoopLagSampler(interval=1.0)
        assert s.record(elapsed=1.25) == pytest.approx(0.25)
        assert s.record(elapsed=0.9) == 0.0

    def test_snapshot_reports_last_and_max(self):
        s = LoopLagSampler(interval=1.0)
        s.record(elapsed=3.0)
        s.record(elapsed=1.1)
        snap = s.snapshot()
        assert snap["last_s"] == pytest.approx(0.1)
        assert snap["max_s"] == pytest.approx(2.0)
        assert snap["sustained"] is False

    def test_sustained_requires_consecutive_samples_over_threshold(self):
        s = LoopLagSampler(interval=1.0)
        over = 1.0 + LOOP_LAG_WARN_SECONDS + 0.5
        for _ in range(LOOP_LAG_SUSTAINED_SAMPLES - 1):
            s.record(elapsed=over)
        assert s.snapshot()["sustained"] is False
        s.record(elapsed=1.0)  # a healthy sample resets the streak
        for _ in range(LOOP_LAG_SUSTAINED_SAMPLES - 1):
            s.record(elapsed=over)
        assert s.snapshot()["sustained"] is False
        s.record(elapsed=over)
        assert s.snapshot()["sustained"] is True

    def test_sustained_lag_logs_warning(self, caplog):
        s = LoopLagSampler(interval=1.0)
        over = 1.0 + LOOP_LAG_WARN_SECONDS + 0.5
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            for _ in range(LOOP_LAG_SUSTAINED_SAMPLES):
                s.record(elapsed=over)
        assert any("event loop lag" in r.message.lower() for r in caplog.records)

    def test_no_warning_below_threshold(self, caplog):
        s = LoopLagSampler(interval=1.0)
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            for _ in range(LOOP_LAG_SUSTAINED_SAMPLES * 2):
                s.record(elapsed=1.2)
        assert not caplog.records

    @pytest.mark.asyncio
    async def test_run_loop_samples_real_sleep(self):
        s = LoopLagSampler(interval=0.01)
        task = asyncio.create_task(s.run())
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert s.snapshot()["samples"] >= 2


class TestBotCycleTracker:
    def test_records_duration_and_age(self):
        t = BotCycleTracker()
        t.record_cycle(7, duration=2.5, interval=180, now=1000.0)
        snap = t.snapshot(now=1100.0)
        assert snap["7"]["last_duration_s"] == 2.5
        assert snap["7"]["seconds_since_last_cycle"] == pytest.approx(100.0)
        assert snap["7"]["stale"] is False

    def test_stale_after_n_intervals(self):
        t = BotCycleTracker()
        t.record_cycle(7, duration=1.0, interval=180, now=1000.0)
        limit = 180 * BOT_CYCLE_STALE_INTERVAL_MULTIPLIER
        assert t.snapshot(now=1000.0 + limit - 1)["7"]["stale"] is False
        assert t.snapshot(now=1000.0 + limit + 1)["7"]["stale"] is True

    def test_stale_warning_logged_once_per_throttle_window(self, caplog):
        t = BotCycleTracker()
        t.record_cycle(7, duration=1.0, interval=60, now=0.0)
        late = 60 * BOT_CYCLE_STALE_INTERVAL_MULTIPLIER + 10
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            t.check_stale(now=late)
            t.check_stale(now=late + 1)
        warnings = [r for r in caplog.records if "stale" in r.message.lower()]
        assert len(warnings) == 1

    def test_no_warning_when_fresh(self, caplog):
        t = BotCycleTracker()
        t.record_cycle(7, duration=1.0, interval=60, now=0.0)
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            t.check_stale(now=61)
        assert not caplog.records

    def test_forget_removes_bot(self):
        t = BotCycleTracker()
        t.record_cycle(7, duration=1.0, interval=60, now=0.0)
        t.forget(7)
        assert t.snapshot(now=1.0) == {}


class TestTimeoutMarkers:
    """Timed-out cycles must read as slow (backing off), not loop starvation."""

    def test_stale_with_recent_timeout_warns_slow_not_starvation(self, caplog):
        t = BotCycleTracker()
        t.record_cycle(7, duration=1.0, interval=60, now=0.0)
        t.record_timeout(7, interval=60, now=100.0)
        late = 60 * BOT_CYCLE_STALE_INTERVAL_MULTIPLIER + 10
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            t.check_stale(now=late)
        assert any("slow" in r.message.lower() for r in caplog.records)
        assert not any("starvation" in r.message.lower() for r in caplog.records)

    def test_stale_without_timeout_warns_starvation(self, caplog):
        t = BotCycleTracker()
        t.record_cycle(7, duration=1.0, interval=60, now=0.0)
        late = 60 * BOT_CYCLE_STALE_INTERVAL_MULTIPLIER + 10
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            t.check_stale(now=late)
        assert any("starvation" in r.message.lower() for r in caplog.records)

    def test_old_timeouts_read_as_dead_not_slow(self, caplog):
        t = BotCycleTracker()
        t.record_cycle(7, duration=1.0, interval=60, now=0.0)
        t.record_timeout(7, interval=60, now=10.0)
        much_later = 60 * BOT_CYCLE_STALE_INTERVAL_MULTIPLIER + 10_000.0
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            t.check_stale(now=much_later)
        assert any("starvation" in r.message.lower() for r in caplog.records)
        assert not any("slow" in r.message.lower() for r in caplog.records)

    def test_successful_cycle_clears_timeout_streak(self):
        t = BotCycleTracker()
        t.record_cycle(7, duration=1.0, interval=60, now=0.0)
        t.record_timeout(7, interval=60, now=10.0)
        t.record_cycle(7, duration=1.0, interval=60, now=20.0)
        snap = t.snapshot(now=30.0)
        assert snap["7"]["timeout_count"] == 0
        assert snap["7"]["stale"] is False

    def test_timeout_only_bot_visible_with_zero_completed_cycles(self):
        t = BotCycleTracker()
        t.record_timeout(7, interval=60, now=100.0)
        snap = t.snapshot(now=110.0)
        assert snap["7"]["timeout_count"] == 1
        assert snap["7"]["completed_cycles"] == 0

    def test_forget_clears_timeouts(self):
        t = BotCycleTracker()
        t.record_cycle(7, duration=1.0, interval=60, now=0.0)
        t.record_timeout(7, interval=60, now=10.0)
        t.forget(7)
        assert t.snapshot(now=20.0) == {}


class TestNeverCompletedStaleness:
    """Bots that never completed a cycle must not read stale:false forever."""

    def test_never_completed_with_3_timeouts_is_stale(self):
        t = BotCycleTracker()
        t.record_timeout(7, interval=60, now=100.0)
        t.record_timeout(7, interval=60, now=200.0)
        t.record_timeout(7, interval=60, now=300.0)
        snap = t.snapshot(now=310.0)
        assert snap["7"]["completed_cycles"] == 0
        assert snap["7"]["seconds_since_last_cycle"] is None
        assert snap["7"]["stale"] is True

    def test_never_completed_with_fewer_than_3_timeouts_not_stale(self):
        t = BotCycleTracker()
        t.record_timeout(7, interval=60, now=100.0)
        t.record_timeout(7, interval=60, now=200.0)
        assert t.snapshot(now=210.0)["7"]["stale"] is False

    def test_never_completed_stale_warning_logged(self, caplog):
        t = BotCycleTracker()
        t.record_timeout(7, interval=60, now=100.0)
        t.record_timeout(7, interval=60, now=200.0)
        t.record_timeout(7, interval=60, now=300.0)
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            t.check_stale(now=310.0)
        assert any("stale" in r.message.lower() or "never completed" in r.message.lower() for r in caplog.records)


def _blocking_function_for_stall_test(seconds):
    import time
    time.sleep(seconds)


class TestLoopStallWatchdog:
    @staticmethod
    def _make():
        from app.services.loop_health import LoopStallWatchdog
        return LoopStallWatchdog(check_interval=0.05, threshold=0.3, heartbeat_interval=0.02,
                                 log_min_interval=0.0, log_ongoing_after=100)

    @pytest.mark.asyncio
    async def test_blocked_loop_is_attributed_to_blocking_function(self, caplog):
        wd = self._make()
        task = asyncio.create_task(wd.run())
        await asyncio.sleep(0.3)
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            _blocking_function_for_stall_test(1.2)
            await asyncio.sleep(0.4)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        snap = wd.snapshot()
        assert snap["count"] == 1
        assert 1.0 <= snap["max_seconds"] <= 1.6
        assert any("_blocking_function_for_stall_test" in f["frame"] for f in snap["top_frames"])
        assert set(snap) == {"count", "total_seconds", "max_seconds", "top_frames", "top_leaf_frames",
                             "gc_overlap_seconds", "gc", "gc_tuning"}
        msgs = [r.getMessage() for r in caplog.records if "stalled" in r.getMessage()]
        assert len(msgs) == 1 and "_blocking_function_for_stall_test" in msgs[0]

    @pytest.mark.asyncio
    async def test_no_stall_for_normal_ticks_and_two_stalls_aggregate(self):
        wd = self._make()
        task = asyncio.create_task(wd.run())
        await asyncio.sleep(0.5)
        assert wd.snapshot()["count"] == 0
        for _ in range(2):
            _blocking_function_for_stall_test(0.8)
            await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        snap = wd.snapshot()
        assert snap["count"] == 2
        assert snap["total_seconds"] >= 1.4

    @pytest.mark.asyncio
    async def test_thread_is_daemon_and_stops(self):
        wd = self._make()
        task = asyncio.create_task(wd.run())
        await asyncio.sleep(0.1)
        thread = wd._thread
        assert thread.daemon and thread.is_alive()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not thread.is_alive()

    @pytest.mark.asyncio
    async def test_log_has_no_argument_values(self, caplog):
        wd = self._make()
        task = asyncio.create_task(wd.run())
        await asyncio.sleep(0.2)

        def leaky(secret_token):
            _blocking_function_for_stall_test(0.8)

        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            leaky("SUPER-SECRET-VALUE-123")
            await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        text = " ".join(r.getMessage() for r in caplog.records)
        assert "stalled" in text and "SUPER-SECRET-VALUE-123" not in text

    def test_health_snapshot_adds_stalls_and_keeps_existing_keys(self):
        from app.services.loop_health import health_snapshot
        snap = health_snapshot()
        assert {"samples", "last_s", "max_s", "sustained", "stalls"} <= set(snap["event_loop_lag"])
        assert set(snap["event_loop_lag"]["stalls"]) == {
            "count", "total_seconds", "max_seconds", "top_frames", "top_leaf_frames",
            "gc_overlap_seconds", "gc", "gc_tuning"}


class TestStallAttributionDeepStacks:
    @pytest.mark.asyncio
    async def test_app_frame_found_beneath_70_library_frames(self, caplog, tmp_path):
        import importlib.util
        import time as _time
        lib = tmp_path / "libish.py"  # path has no /app/ component
        lib.write_text("def deep(n, f):\n    return f() if n == 0 else deep(n - 1, f)\n")
        spec = importlib.util.spec_from_file_location("libish", lib)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        src = app_dir / "svc.py"
        src.write_text("def app_caller(deep, n, f):\n    return deep(n, f)\n")
        spec = importlib.util.spec_from_file_location("svc_mod", src)
        svc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(svc)

        wd = TestLoopStallWatchdog._make()
        task = asyncio.create_task(wd.run())
        await asyncio.sleep(0.2)
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            svc.app_caller(mod.deep, 80, lambda: _time.sleep(1.0))
            await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        snap = wd.snapshot()
        assert "app/svc.py" in snap["top_frames"][0]["frame"] and "app_caller" in snap["top_frames"][0]["frame"]
        assert "<lambda>" in snap["top_leaf_frames"][0]["frame"]
        msg = next(r.getMessage() for r in caplog.records if "stalled" in r.getMessage())
        assert msg.index("app: app/svc.py") < msg.index("leaf:") and "app_caller" in msg


class TestGcPauseTelemetry:
    def test_forced_collect_records_gen2_and_register_is_idempotent(self):
        import gc
        from app.services.loop_health import GcPauseTracker
        t = GcPauseTracker()
        n = gc.callbacks.count(t._callback)
        t.register()
        t.register()
        assert gc.callbacks.count(t._callback) == n + 1
        try:
            gc.collect()
        finally:
            t.unregister()
        assert gc.callbacks.count(t._callback) == n
        snap = t.snapshot()
        assert snap["gen2"]["count"] == 1 and snap["gen2"]["total_seconds"] > 0
        assert snap["gen2"]["max_seconds"] > 0
        assert {"gen0", "gen1", "gen2", "threshold", "count_now", "stats"} <= set(snap)
        assert t.in_gc is False

    def test_slow_collection_sets_pending_warning_not_logged_in_callback(self, caplog):
        import gc
        from app.services.loop_health import GcPauseTracker
        t = GcPauseTracker(warn_seconds=0.0)
        t.register()
        try:
            with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
                gc.collect()
        finally:
            t.unregister()
        assert t.pending_warn is not None and t.pending_warn[0] == 2
        assert not [r for r in caplog.records if "Slow GC" in r.getMessage()]

    def test_watchdog_logs_slow_gc_once_and_overlap_is_measured(self, caplog):
        wd = TestLoopStallWatchdog._make()
        wd.log_min_interval = 10.0
        wd.gc.pending_warn = (2, 0.5, 7)
        with caplog.at_level(logging.WARNING, logger="app.services.loop_health"):
            wd.check()
            wd.gc.pending_warn = (2, 0.5, 7)
            wd.check()  # rate limited
        msgs = [r.getMessage() for r in caplog.records if "Slow GC" in r.getMessage()]
        assert len(msgs) == 1 and "generation 2" in msgs[0] and "0.50s" in msgs[0]
        wd.gc._long.append((10.0, 11.0))
        assert wd.gc.overlap(10.5, 12.0) == pytest.approx(0.5)
        assert wd.gc.overlap(20.0, 21.0) == 0.0

    @pytest.mark.asyncio
    async def test_stall_during_gc_counts_overlap_and_stop_unregisters(self):
        import gc
        wd = TestLoopStallWatchdog._make()
        task = asyncio.create_task(wd.run())
        await asyncio.sleep(0.2)
        assert wd.gc._callback in gc.callbacks
        start = time.monotonic()
        _blocking_function_for_stall_test(0.8)
        wd.gc._long.append((start, start + 0.8))  # simulate a collection that filled the stall
        await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert wd.gc._callback not in gc.callbacks
        snap = wd.snapshot()
        assert snap["count"] == 1 and snap["gc_overlap_seconds"] >= 0.6
