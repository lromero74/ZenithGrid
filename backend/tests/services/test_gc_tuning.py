"""GC tuning: thresholds, periodic freeze cycle, restore, kill switch, telemetry."""
import asyncio
import gc
import logging
import time
import weakref

import pytest

from app.services.gc_tuning import GcTuner


@pytest.fixture(autouse=True)
def _gc_clean():
    before = gc.get_threshold()
    yield
    gc.unfreeze()
    gc.set_threshold(*before)


class _Cyc:
    def __init__(self):
        self.me = self


class TestGcTuner:
    def test_thresholds_applied_and_restored(self):
        before = gc.get_threshold()
        t = GcTuner(thresholds=(12345, 7, 9))
        t.apply_thresholds()
        t.apply_thresholds()  # idempotent
        assert gc.get_threshold() == (12345, 7, 9)
        t.restore()
        assert gc.get_threshold() == before

    def test_disabled_is_noop(self):
        before = gc.get_threshold()
        t = GcTuner(enabled=False, thresholds=(1, 2, 3))
        t.apply_thresholds()
        asyncio.run(t.run())
        assert gc.get_threshold() == before and gc.get_freeze_count() == 0 and t.freezes == 0

    def test_freeze_cycle_freezes_heap_and_counts(self):
        t = GcTuner()
        keep = [_Cyc() for _ in range(50)]
        took = t.freeze_cycle()
        assert t.freezes == 1 and took >= 0 and gc.get_freeze_count() >= 50
        assert t.snapshot()["frozen_objects"] == gc.get_freeze_count()
        del keep

    def test_cyclic_garbage_frozen_earlier_is_reclaimed_by_next_cycle(self):
        t = GcTuner()
        obj = _Cyc()
        ref = weakref.ref(obj)
        t.freeze_cycle()           # obj is alive and now frozen
        del obj
        gc.collect()               # frozen objects are invisible to the collector
        assert ref() is not None
        t.freeze_cycle()           # unfreeze + collect reclaims it
        assert ref() is None

    def test_snapshot_keys(self):
        snap = GcTuner().snapshot()
        assert set(snap) == {"enabled", "thresholds", "freezes", "last_freeze_age_seconds",
                             "last_collect_seconds", "max_collect_seconds", "frozen_objects"}
        assert snap["last_freeze_age_seconds"] is None

    def test_slow_collect_logs_warning(self, caplog, monkeypatch):
        import app.services.gc_tuning as mod
        monkeypatch.setattr(mod, "GC_FREEZE_COLLECT_WARN_SECONDS", -1.0)
        with caplog.at_level(logging.INFO, logger="app.services.gc_tuning"):
            GcTuner().freeze_cycle()
        rec = [r for r in caplog.records if "GC freeze cycle" in r.getMessage()]
        assert len(rec) == 1 and rec[0].levelno == logging.WARNING

    @pytest.mark.asyncio
    async def test_run_cycles_on_interval_and_restores_on_cancel(self):
        before = gc.get_threshold()
        t = GcTuner(thresholds=(11111, 11, 11), initial_delay=0.05, interval=0.05)
        task = asyncio.create_task(t.run())
        await asyncio.sleep(0.02)
        assert gc.get_threshold() == (11111, 11, 11) and t.freezes == 0
        # Each cycle does a real full gc.collect(), which takes as long as the process heap needs
        # (seconds inside a big test run): wait for the condition, not a fixed time.
        deadline = time.monotonic() + 30
        while t.freezes < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert t.freezes >= 2
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert gc.get_threshold() == before and gc.get_freeze_count() == 0

    def test_from_settings_and_health_payload(self):
        from app.config import settings
        from app.services.loop_health import health_snapshot
        t = GcTuner.from_settings(settings)
        assert t.thresholds == (settings.gc_threshold0, settings.gc_threshold1, settings.gc_threshold2)
        assert "gc_tuning" in health_snapshot()["event_loop_lag"]["stalls"]

    def test_settings_reject_non_positive_knobs(self):
        from pydantic import ValidationError
        from app.config import Settings
        with pytest.raises(ValidationError):
            Settings(gc_threshold0=0)
        with pytest.raises(ValidationError):
            Settings(gc_freeze_interval_seconds=-5)


class TestWindowsWithoutResourceModule:
    def test_module_imports_and_rss_degrades_without_resource(self, monkeypatch):
        """Windows has no stdlib `resource`: importing gc_tuning must not be
        fatal there, and _rss_mb() must degrade to None (its Optional contract)."""
        import builtins
        import importlib
        import sys

        real_import = builtins.__import__

        def _blocked(name, *args, **kwargs):
            if name == "resource":
                raise ImportError("No module named 'resource'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _blocked)
        monkeypatch.delitem(sys.modules, "app.services.gc_tuning", raising=False)
        module = importlib.import_module("app.services.gc_tuning")
        assert module.resource is None
        assert module._rss_mb() is None
