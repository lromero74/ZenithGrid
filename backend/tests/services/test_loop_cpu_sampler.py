"""LoopCpuSampler: CPU-time driven (ITIMER_VIRTUAL) attribution of the main/loop thread."""
import asyncio
import importlib.util
import logging
import signal
import threading
import time

import pytest

from app.constants import LOOP_CPU_MAX_DISTINCT_KEYS
from app.services import loop_health
from app.services.loop_health import LoopCpuSampler, health_snapshot

BURN = """
import time
def {fn}(seconds, secret_token='unused'):
    secret_value = 'SECRET-LOCAL-12345'
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass
"""


def _load(tmp_path, subdir, name, body):
    d = tmp_path / subdir if subdir else tmp_path
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{name}.py"
    f.write_text(body)
    spec = importlib.util.spec_from_file_location(f"{name}_{abs(hash(str(f)))}", f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def sampler():
    s = LoopCpuSampler()
    yield s
    s.stop()
    assert signal.getitimer(signal.ITIMER_VIRTUAL) == (0.0, 0.0)  # pytest never keeps a timer running


def _run_loop(sampler, body, duration):
    """Run `body()` (a coroutine step) repeatedly on the main-thread loop for `duration` s."""
    async def main():
        sampler.start()
        end = time.monotonic() + duration
        while time.monotonic() < end:
            await body()
    asyncio.run(main())
    return sampler.snapshot()


class TestAcceptance:
    def test_bursts_with_awaits(self, tmp_path, sampler):
        mod = _load(tmp_path, "app/market_stream", "burner", BURN.format(fn="burn_cpu"))

        async def body():
            mod.burn_cpu(0.001)
            await asyncio.sleep(0.001)
        p = _run_loop(sampler, body, 2.5)
        assert 0.35 < p["since_start"]["busy_fraction"] < 0.65
        assert p["since_start"]["top_self"][0]["frame"].endswith("burner.py burn_cpu")
        assert p["since_start"]["top_inclusive"][0]["frame"].endswith("burner.py burn_cpu")
        assert p["since_start"]["by_subsystem"][0]["name"] == "market_stream"

    def test_spin_with_sleep_zero(self, tmp_path, sampler):
        mod = _load(tmp_path, "app/services", "burner5", BURN.format(fn="spin5"))

        async def body():
            mod.spin5(0.005)
            await asyncio.sleep(0)
        p = _run_loop(sampler, body, 2.5)["since_start"]
        assert p["busy_fraction"] >= 0.9
        assert p["top_self"][0]["frame"].endswith("burner5.py spin5")
        assert p["top_self"][0]["fraction_of_busy"] > 0.8

    def test_idle_loop(self, sampler):
        async def body():
            await asyncio.sleep(0.01)
        p = _run_loop(sampler, body, 2.5)["since_start"]
        assert p["busy_fraction"] < 0.05
        assert p["samples"] < 25

    def test_library_only_burn(self, tmp_path, sampler):
        mod = _load(tmp_path, "", "libburner", BURN.format(fn="lib_burn"))

        async def body():
            mod.lib_burn(0.005)
            await asyncio.sleep(0)
        p = _run_loop(sampler, body, 2.5)["since_start"]
        assert p["by_subsystem"][0]["name"] == "library only (no app frame)"
        assert p["top_library_leaf"][0]["frame"].endswith("libburner.py lib_burn")
        assert p["top_self"] == []

    def test_three_to_one_attribution(self, tmp_path, sampler):
        mod = _load(tmp_path, "app/services", "two", BURN.format(fn="big") + BURN.format(fn="small").replace(
            "import time", ""))

        async def body():
            mod.big(0.003)
            mod.small(0.001)
            await asyncio.sleep(0)
        p = _run_loop(sampler, body, 3.0)["since_start"]
        incl = {e["frame"].split()[-1]: e["fraction_of_busy"] for e in p["top_inclusive"]}
        assert 0.55 < incl["big"] < 0.9
        assert 0.1 < incl["small"] < 0.45

    def test_no_locals_leak(self, tmp_path, sampler, caplog):
        mod = _load(tmp_path, "app/services", "leaky", BURN.format(fn="leak_burn"))

        async def body():
            mod.leak_burn(0.005)
            await asyncio.sleep(0)
        p = _run_loop(sampler, body, 1.0)
        assert p["since_start"]["samples"] > 0
        assert "SECRET-LOCAL-12345" not in repr(p)
        assert "SECRET-LOCAL-12345" not in caplog.text

    def test_snapshot_during_signals_does_not_hang_or_raise(self, tmp_path, sampler):
        mod = _load(tmp_path, "app/services", "snapburn", BURN.format(fn="sb"))

        async def body():
            mod.sb(0.002)
            for _ in range(20):
                sampler.snapshot()
            await asyncio.sleep(0)
        p = _run_loop(sampler, body, 2.0)
        assert p["since_start"]["samples"] > 0

    def test_snapshot_blocks_sigvtalrm(self, sampler, monkeypatch):
        seen = []
        real = LoopCpuSampler._view

        def spy(self, *a, **k):
            seen.append(signal.SIGVTALRM in signal.pthread_sigmask(signal.SIG_BLOCK, []))
            return real(self, *a, **k)
        monkeypatch.setattr(LoopCpuSampler, "_view", spy)
        sampler.snapshot()
        assert seen and all(seen)
        assert signal.SIGVTALRM not in signal.pthread_sigmask(signal.SIG_BLOCK, [])


class TestHardening:
    def test_handler_exception_never_reaches_app_code(self, sampler, monkeypatch):
        def boom(_stack):
            raise RuntimeError("bug in record")
        monkeypatch.setattr(sampler, "record", boom)

        async def go():
            sampler.start()
            total = 0
            for i in range(1000):  # app-like code running when the signal lands
                total += i
                if i == 500:
                    signal.raise_signal(signal.SIGVTALRM)
            return total
        assert asyncio.run(go()) == sum(range(1000))
        snap = sampler.snapshot()
        assert snap["handler_errors"] == 1

    def test_worker_thread_snapshot_does_not_touch_tables(self, sampler, monkeypatch):
        async def go():
            sampler.start()
            sampler.snapshot()  # caches a main-thread snapshot
        asyncio.run(go())
        sampler.record([("app/a.py", 1, "f")])
        out = {}

        def worker():
            monkeypatch.setattr(sampler, "_merge", lambda *_: pytest.fail("worker touched live tables"))
            out["snap"] = sampler.snapshot()
            sampler.tick(wall=1e9, thread_cpu=1.0, proc_cpu=1.0)  # must be ignored too
        t = threading.Thread(target=worker)
        t.start()
        t.join()
        assert out["snap"]["reason"] == "snapshot only on main thread"
        assert sampler._total["wall"] == 0.0 or sampler._total["wall"] < 1e8


class TestLifecycle:
    def test_start_stop_idempotent_restores_handler(self, sampler):
        prev = signal.getsignal(signal.SIGVTALRM)

        async def go():
            sampler.start()
            sampler.start()
            assert sampler.snapshot()["enabled"] is True
            assert signal.getitimer(signal.ITIMER_VIRTUAL)[1] > 0
            sampler.stop()
            sampler.stop()
        asyncio.run(go())
        assert signal.getsignal(signal.SIGVTALRM) == prev
        assert sampler.snapshot()["enabled"] is False

    def test_not_main_thread_disables_cleanly(self, sampler, caplog):
        def go():
            sampler.start()
        with caplog.at_level(logging.WARNING, logger=loop_health.logger.name):
            t = threading.Thread(target=go)
            t.start()
            t.join()
        snap = sampler.snapshot()
        assert snap["enabled"] is False and "main thread" in snap["reason"]
        assert signal.getitimer(signal.ITIMER_VIRTUAL) == (0.0, 0.0)
        assert "main thread" in caplog.text

    def test_never_started_is_noop(self, sampler):
        snap = sampler.snapshot()
        assert snap["enabled"] is False
        assert snap["since_start"]["samples"] == 0

    def test_settings_flag_default(self):
        from app.config import settings
        assert settings.loop_cpu_sampler_enabled is True


class TestRolling:
    def test_old_buckets_roll_out(self):
        now = [1000.0]
        s = LoopCpuSampler(clock=lambda: now[0])
        s.record([("app/a.py", 1, "old")])
        now[0] += 16 * 60
        s.record([("app/a.py", 1, "new")])
        snap = s.snapshot()
        assert snap["recent"]["samples"] == 1
        assert snap["recent"]["top_self"][0]["frame"] == "app/a.py new"
        assert snap["since_start"]["samples"] == 2
        assert len(snap["busy_fraction_per_minute"]) == 15

    def test_memory_cap(self):
        s = LoopCpuSampler()
        for i in range(LOOP_CPU_MAX_DISTINCT_KEYS * 2):
            s.record([("app/a.py", 1, f"fn{i}")])
        assert len(s._total["self"]) <= LOOP_CPU_MAX_DISTINCT_KEYS
        assert len(s._total["inclusive"]) <= LOOP_CPU_MAX_DISTINCT_KEYS
        assert len(s.snapshot()["since_start"]["top_self"]) == 12

    def test_recursive_function_counts_once_inclusive(self):
        s = LoopCpuSampler()
        s.record([("app/services/x.py", 3, "f"), ("app/services/x.py", 5, "f"), ("app/main.py", 9, "g")])
        p = s.snapshot()["since_start"]
        incl = {e["frame"]: e["fraction_of_busy"] for e in p["top_inclusive"]}
        assert incl == {"app/services/x.py f": 1.0, "app/main.py g": 1.0}

    def test_thread_cpu_fields(self):
        now = [0.0]
        s = LoopCpuSampler(clock=lambda: now[0])
        s.tick(wall=now[0], thread_cpu=0.0, proc_cpu=0.0)
        now[0] += 10
        s.tick(wall=now[0], thread_cpu=4.0, proc_cpu=5.0)
        p = s.snapshot_at(now[0])
        assert p["recent"]["busy_fraction"] == 0.4
        assert p["recent"]["thread_cpu_vs_process_cpu"] == 0.8
        assert p["busy_fraction_per_minute"][-1] == 0.4


class TestWiring:
    def test_payload_keys_and_existing_unchanged(self):
        lag = health_snapshot()["event_loop_lag"]
        assert {"count", "top_frames", "top_leaf_frames", "gc"} <= set(lag["stalls"])
        prof = lag["profile"]
        assert {"enabled", "hz", "recent", "since_start", "busy_fraction_per_minute"} <= set(prof)
        for k in ("samples", "busy_fraction", "window_seconds", "thread_cpu_vs_process_cpu", "by_subsystem",
                  "top_self", "top_inclusive", "top_library_leaf"):
            assert k in prof["recent"] and k in prof["since_start"]
