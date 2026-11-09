"""LoopCpuSampler: always-on low-rate busy-time attribution of the loop thread."""
import importlib.util
import logging
import threading
import time


from app.constants import LOOP_CPU_MAX_DISTINCT_KEYS
from app.services import loop_health
from app.services.loop_health import LoopCpuSampler, health_snapshot


def _load(tmp_path, subdir, name, body):
    d = tmp_path / subdir if subdir else tmp_path
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{name}.py"
    f.write_text(body)
    spec = importlib.util.spec_from_file_location(f"{name}_{abs(hash(str(f)))}", f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BURN = """
import time
def {fn}(seconds, secret_token='unused'):
    secret_value = 'SECRET-LOCAL-12345'
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass
"""


class _LoopThread:
    """A thread that alternates: burn for `burn` s via fn, then idle in a selector wait."""

    def __init__(self, fn, burn, idle):
        self.fn, self.burn, self.idle = fn, burn, idle
        self.done = threading.Event()
        self.ready = threading.Event()
        self.tid = None
        self.t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        import asyncio
        self.tid = threading.get_ident()

        async def main():
            self.ready.set()
            t0 = time.monotonic()
            while time.monotonic() - t0 < self.burn + self.idle:
                if self.fn and time.monotonic() - t0 < self.burn:
                    self.fn(self.burn)
                else:
                    await asyncio.sleep(0.05)
        asyncio.run(main())
        self.done.set()


def _drive(sampler, lt, duration):
    lt.t.start()
    lt.ready.wait(2)
    sampler._loop_thread_id = lt.tid
    end = time.monotonic() + duration
    while time.monotonic() < end:
        sampler.sample()
        time.sleep(0.01)
    lt.done.wait(5)


class TestAttribution:
    def test_busy_in_app_function(self, tmp_path):
        mod = _load(tmp_path, "app/market_stream", "burner", BURN.format(fn="burn_cpu"))
        s = LoopCpuSampler()
        _drive(s, _LoopThread(mod.burn_cpu, 1.0, 1.0), 2.0)
        p = s.snapshot()["since_start"]
        assert 0.25 < p["busy_fraction"] < 0.8
        assert p["top_self"][0]["frame"].endswith("burner.py burn_cpu")
        assert p["top_self"][0]["fraction_of_busy"] > 0.8
        assert p["by_subsystem"][0]["name"] == "market_stream"
        assert p["top_inclusive"][0]["frame"].endswith("burn_cpu")

    def test_idle_loop_is_not_busy(self):
        s = LoopCpuSampler()
        _drive(s, _LoopThread(None, 0.0, 0.6), 0.5)
        p = s.snapshot()["since_start"]
        assert p["samples"] > 10
        assert p["busy_fraction"] < 0.1

    def test_library_only_busy(self, tmp_path):
        mod = _load(tmp_path, "", "libburner", BURN.format(fn="lib_burn"))
        s = LoopCpuSampler()
        _drive(s, _LoopThread(mod.lib_burn, 0.6, 0.0), 0.5)
        p = s.snapshot()["since_start"]
        assert p["by_subsystem"][0]["name"] == "library only (no app frame)"
        assert p["top_library_leaf"][0]["frame"].endswith("libburner.py lib_burn")
        assert p["top_self"] == []

    def test_recursive_function_counts_once_inclusive(self):
        s = LoopCpuSampler()
        stack = [("app/services/x.py", 3, "f"), ("app/services/x.py", 5, "f"), ("app/main.py", 9, "g")]
        s.record(stack)
        p = s.snapshot()["since_start"]
        incl = {e["frame"]: e["fraction_of_busy"] for e in p["top_inclusive"]}
        assert incl == {"app/services/x.py f": 1.0, "app/main.py g": 1.0}
        assert p["top_self"][0]["fraction_of_busy"] == 1.0

    def test_no_locals_leak(self, tmp_path, caplog):
        mod = _load(tmp_path, "app/services", "leaky", BURN.format(fn="leak_burn"))
        s = LoopCpuSampler()
        _drive(s, _LoopThread(mod.leak_burn, 0.5, 0.0), 0.4)
        assert "SECRET-LOCAL-12345" not in repr(s.snapshot())
        assert "SECRET-LOCAL-12345" not in caplog.text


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
        assert snap["busy_fraction_per_minute"][-1] == 1.0

    def test_per_minute_shape(self):
        now = [60.0]
        s = LoopCpuSampler(clock=lambda: now[0])
        s.record([("app/a.py", 1, "f")])
        s.record([("selectors.py", 1, "select")])
        now[0] += 60
        s.record([("app/a.py", 1, "f")])
        per = s.snapshot()["busy_fraction_per_minute"]
        assert per[-2:] == [0.5, 1.0] and sum(per[:-2]) == 0

    def test_memory_cap(self):
        s = LoopCpuSampler()
        for i in range(LOOP_CPU_MAX_DISTINCT_KEYS * 2):
            s.record([("app/a.py", 1, f"fn{i}")])
        assert len(s._total["self"]) <= LOOP_CPU_MAX_DISTINCT_KEYS
        assert len(s._total["inclusive"]) <= LOOP_CPU_MAX_DISTINCT_KEYS
        assert len(s.snapshot()["since_start"]["top_self"]) == 12


class TestWiring:
    def test_payload_keys_and_existing_unchanged(self):
        lag = health_snapshot()["event_loop_lag"]
        assert {"stalls"} <= set(lag)
        assert {"count", "top_frames", "top_leaf_frames", "gc"} <= set(lag["stalls"])
        prof = lag["profile"]
        assert {"enabled", "hz", "recent", "since_start", "busy_fraction_per_minute"} <= set(prof)
        for k in ("samples", "busy_samples", "busy_fraction", "window_seconds", "by_subsystem",
                  "top_self", "top_inclusive", "top_library_leaf"):
            assert k in prof["recent"] and k in prof["since_start"]

    def test_start_stop_and_disabled_noop(self):
        s = LoopCpuSampler(hz=50)
        assert s.snapshot()["enabled"] is False
        s.sample()  # no loop thread id: no-op
        assert s.snapshot()["since_start"]["samples"] == 0
        s.start()
        time.sleep(0.2)
        assert s.snapshot()["enabled"] is True
        s.stop()
        assert s.snapshot()["enabled"] is False

    def test_info_log_line(self, caplog):
        now = [0.0]
        s = LoopCpuSampler(clock=lambda: now[0])
        s.record([("app/a.py", 1, "f")])
        now[0] = 601.0
        with caplog.at_level(logging.INFO, logger=loop_health.logger.name):
            s._maybe_log()
        assert "Loop CPU profile" in caplog.text and "app/a.py f" in caplog.text

    def test_settings_flag_default(self):
        from app.config import settings
        assert settings.loop_cpu_sampler_enabled is True
