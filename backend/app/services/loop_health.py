"""Event-loop starvation alarm.

The trader runs on a single asyncio loop. When that loop is CPU-starved, bot cycles stretch
from minutes to hours without any error. This module makes that visible:

* ``LoopLagSampler`` -- sleeps a fixed interval and measures the overshoot (event-loop lag).
* ``BotCycleTracker`` -- per-bot cycle duration and time since the last completed cycle.

Both expose a ``snapshot()`` for the trader ``/api/health`` payload and log a WARNING when the
loop lag is sustained or a bot's last completed cycle is older than
``BOT_CYCLE_STALE_INTERVAL_MULTIPLIER`` x its check interval.
"""
import asyncio
import gc
import logging
import signal
import sys
import threading
import time
from collections import Counter, deque
from typing import Any, Dict, List, Optional, Tuple

from app.constants import (
    GC_PAUSE_INTERVAL_MIN_SECONDS,
    GC_PAUSE_MAX_INTERVALS,
    GC_PAUSE_WARN_SECONDS,
    BOT_CYCLE_STALE_INTERVAL_MULTIPLIER,
    BOT_CYCLE_STALE_WARN_THROTTLE_SECONDS,
    LOOP_CPU_BUCKET_SECONDS,
    LOOP_CPU_LOG_INTERVAL_SECONDS,
    LOOP_CPU_LOG_TOP_N,
    LOOP_CPU_MAX_DISTINCT_KEYS,
    LOOP_CPU_SAMPLE_HZ,
    LOOP_CPU_TICK_SECONDS,
    LOOP_CPU_TOP_N,
    LOOP_CPU_WINDOW_BUCKETS,
    LOOP_LAG_SAMPLE_INTERVAL_SECONDS,
    LOOP_LAG_SUSTAINED_SAMPLES,
    LOOP_LAG_WARN_SECONDS,
    LOOP_STALL_CHECK_INTERVAL_SECONDS,
    LOOP_STALL_HEARTBEAT_INTERVAL_SECONDS,
    LOOP_STALL_LOG_APP_FRAMES,
    LOOP_STALL_LOG_LEAF_FRAMES,
    LOOP_STALL_LOG_MIN_INTERVAL_SECONDS,
    LOOP_STALL_LOG_ONGOING_AFTER_SECONDS,
    LOOP_STALL_MAX_DISTINCT_FRAMES,
    LOOP_STALL_MAX_DISTINCT_STACKS,
    LOOP_STALL_MAX_STACK_FRAMES,
    LOOP_STALL_THRESHOLD_SECONDS,
    LOOP_STALL_TOP_FRAMES,
)
from app.services.gc_tuning import gc_tuner

logger = logging.getLogger(__name__)

#: A bot that never completed a cycle reads stale once it has burned this many
#: full task-timeout budgets -- alive-yet-slow (or wedged) rather than merely young.
NEVER_COMPLETED_STALE_TIMEOUTS = 3


class LoopLagSampler:
    """Measures event-loop lag as the overshoot of a periodic ``asyncio.sleep``."""

    def __init__(self, interval: float = LOOP_LAG_SAMPLE_INTERVAL_SECONDS):
        self.interval = interval
        self.samples = 0
        self.last_lag = 0.0
        self.max_lag = 0.0
        self._over_streak = 0
        self._warned_in_streak = False

    def record(self, elapsed: float) -> float:
        """Record one sample (wall time a ``sleep(interval)`` really took); returns the lag."""
        lag = max(0.0, elapsed - self.interval)
        self.samples += 1
        self.last_lag = lag
        self.max_lag = max(self.max_lag, lag)
        if lag > LOOP_LAG_WARN_SECONDS:
            self._over_streak += 1
            if self._over_streak >= LOOP_LAG_SUSTAINED_SAMPLES and not self._warned_in_streak:
                self._warned_in_streak = True
                logger.warning(
                    "Event loop lag sustained: %.2fs over the last %d samples (limit %.1fs) -- "
                    "the trader loop is starved; bot cycles and exits will be delayed",
                    lag, self._over_streak, LOOP_LAG_WARN_SECONDS,
                )
        else:
            self._over_streak = 0
            self._warned_in_streak = False
        return lag

    async def run(self) -> None:
        while True:
            start = time.monotonic()
            await asyncio.sleep(self.interval)
            self.record(time.monotonic() - start)
            bot_cycles.check_stale()

    def snapshot(self) -> Dict[str, Any]:
        return {
            "samples": self.samples,
            "last_s": round(self.last_lag, 3),
            "max_s": round(self.max_lag, 3),
            "sustained": self._over_streak >= LOOP_LAG_SUSTAINED_SAMPLES,
        }


Frame = Tuple[str, int, str]  # (shortened filename, lineno, function) -- never locals or args


def _short_path(path: str) -> str:
    idx = path.rfind("/app/")
    return path[idx + 1:] if idx >= 0 else path.rsplit("/", 1)[-1]


def capture_stack(thread_id: int) -> List[Frame]:
    """Innermost-first frames of ``thread_id`` (filename, lineno, function only)."""
    frame = sys._current_frames().get(thread_id)
    out: List[Frame] = []
    while frame is not None and len(out) < LOOP_STALL_MAX_STACK_FRAMES:
        out.append((_short_path(frame.f_code.co_filename), frame.f_lineno, frame.f_code.co_name))
        frame = frame.f_back
    return out


def _fmt_frame(f: Frame) -> str:
    return f"{f[0]}:{f[1]} {f[2]}"


def _attribution_frame(stack: List[Frame]) -> Optional[Frame]:
    """Innermost frame under app/, else the innermost frame."""
    for f in stack:
        if f[0].startswith("app/"):
            return f
    return stack[0] if stack else None


class GcPauseTracker:
    """Measures cyclic-GC pauses per generation via ``gc.callbacks``.

    The callback does only a few arithmetic ops (it runs on every gen0 collection) and never
    logs; slow collections are flagged and logged by the watchdog thread.
    """

    def __init__(self, warn_seconds: float = GC_PAUSE_WARN_SECONDS) -> None:
        self.warn_seconds = warn_seconds
        self.count = [0, 0, 0]
        self.total = [0.0, 0.0, 0.0]
        self.max = [0.0, 0.0, 0.0]
        self.collected = [0, 0, 0]
        self.uncollectable = [0, 0, 0]
        self.in_gc = False
        self._t0 = 0.0
        self._long: deque = deque(maxlen=GC_PAUSE_MAX_INTERVALS)  # (start, end) of long collections
        self.pending_warn: Optional[Tuple[int, float, int]] = None
        self._registered = False

    def register(self) -> None:
        if not self._registered:
            gc.callbacks.append(self._callback)
            self._registered = True

    def unregister(self) -> None:
        if self._registered:
            try:
                gc.callbacks.remove(self._callback)
            except ValueError:
                pass
            self._registered = False

    def _callback(self, phase: str, info: Dict[str, int]) -> None:
        if phase == "start":
            self.in_gc = True
            self._t0 = time.monotonic()
            return
        end = time.monotonic()
        dur = end - self._t0
        self.in_gc = False
        g = info.get("generation", 0)
        if not 0 <= g <= 2:
            return
        self.count[g] += 1
        self.total[g] += dur
        if dur > self.max[g]:
            self.max[g] = dur
        self.collected[g] += info.get("collected", 0)
        self.uncollectable[g] += info.get("uncollectable", 0)
        if dur >= GC_PAUSE_INTERVAL_MIN_SECONDS:
            self._long.append((self._t0, end))
        if dur > self.warn_seconds:
            self.pending_warn = (g, dur, info.get("collected", 0))

    def overlap(self, start: float, end: float) -> float:
        """Seconds of ``[start, end]`` (time.monotonic) covered by long collections."""
        total = 0.0
        for s, e in list(self._long):
            total += max(0.0, min(e, end) - max(s, start))
        return total

    def snapshot(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            f"gen{g}": {
                "count": self.count[g],
                "total_seconds": round(self.total[g], 4),
                "max_seconds": round(self.max[g], 4),
                "collected": self.collected[g],
                "uncollectable": self.uncollectable[g],
            }
            for g in range(3)
        }
        out["threshold"] = list(gc.get_threshold())
        out["count_now"] = list(gc.get_count())
        out["stats"] = gc.get_stats()
        return out


class LoopStallWatchdog:
    """Attributes event-loop stalls to the code that blocks the loop.

    A loop-side task touches a heartbeat; a daemon thread watches its age. While the heartbeat
    is older than the threshold the watchdog samples the loop thread's stack (frames only).
    """

    def __init__(
        self,
        check_interval: float = LOOP_STALL_CHECK_INTERVAL_SECONDS,
        threshold: float = LOOP_STALL_THRESHOLD_SECONDS,
        heartbeat_interval: float = LOOP_STALL_HEARTBEAT_INTERVAL_SECONDS,
        log_min_interval: float = LOOP_STALL_LOG_MIN_INTERVAL_SECONDS,
        log_ongoing_after: float = LOOP_STALL_LOG_ONGOING_AFTER_SECONDS,
    ) -> None:
        self.check_interval = check_interval
        self.threshold = threshold
        self.heartbeat_interval = heartbeat_interval
        self.log_min_interval = log_min_interval
        self.log_ongoing_after = log_ongoing_after
        self.count = 0
        self.total_seconds = 0.0
        self.max_seconds = 0.0
        self._frame_seconds: Dict[str, float] = {}  # app attribution
        self._leaf_seconds: Dict[str, float] = {}   # innermost frame
        self._heartbeat = time.monotonic()
        self._loop_thread_id: Optional[int] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last_log = float("-inf")
        self._last_gc_log = float("-inf")
        self.gc = GcPauseTracker()
        self.gc_overlap_seconds = 0.0
        # per-stall state (watchdog thread only)
        self._stall_hb: Optional[float] = None
        self._stall_stacks: Counter = Counter()
        self._stall_logged = False
        self._last_sample = 0.0

    def touch(self) -> None:
        self._heartbeat = time.monotonic()

    def start(self) -> None:
        """Call from the loop thread: records its id and starts the daemon watcher."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._loop_thread_id = threading.get_ident()
        self.touch()
        self._stop.clear()
        self.gc.register()
        self._thread = threading.Thread(target=self._run_thread, name="loop-stall-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.gc.unregister()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None

    async def run(self) -> None:
        """Loop-side heartbeat; starts the watcher thread and stops it on cancellation."""
        self.start()
        try:
            while True:
                self.touch()
                await asyncio.sleep(self.heartbeat_interval)
        finally:
            self.stop()

    def _run_thread(self) -> None:
        while not self._stop.wait(self.check_interval):
            try:
                self.check()
            except Exception:  # the watchdog must never take anything down
                logger.exception("loop stall watchdog check failed")

    def check(self, now: Optional[float] = None) -> None:
        """One watchdog wake-up (called from the watchdog thread; public for tests)."""
        now = time.monotonic() if now is None else now
        self._log_gc_pause()
        hb = self._heartbeat
        stalled = now - hb > self.threshold
        if stalled:
            if self._stall_hb is not None and hb != self._stall_hb:
                self._finish_stall(hb)  # a stall ended and another began between wakes
            if self._stall_hb is None:
                self._stall_hb = hb
                self._last_sample = hb + self.threshold
            self._sample(now)
            if not self._stall_logged and now - self._stall_hb >= self.log_ongoing_after:
                self._log_stall(now - self._stall_hb)
        elif self._stall_hb is not None:
            self._finish_stall(hb)

    def _sample(self, now: float) -> None:
        if self._loop_thread_id is None:
            return
        stack = capture_stack(self._loop_thread_id)
        if not stack:
            return
        st = tuple(stack)
        if st in self._stall_stacks or len(self._stall_stacks) < LOOP_STALL_MAX_DISTINCT_STACKS:
            self._stall_stacks[st] += 1
        attr = _attribution_frame(stack)
        dt = max(0.0, now - self._last_sample)
        self._last_sample = now
        with self._lock:
            self._add_seconds(self._frame_seconds, _fmt_frame(attr), dt)
            self._add_seconds(self._leaf_seconds, _fmt_frame(stack[0]), dt)

    @staticmethod
    def _add_seconds(bucket: Dict[str, float], key: str, dt: float) -> None:
        if key not in bucket and len(bucket) >= LOOP_STALL_MAX_DISTINCT_FRAMES:
            del bucket[min(bucket, key=bucket.get)]
        bucket[key] = bucket.get(key, 0.0) + dt

    def _finish_stall(self, new_hb: float) -> None:
        duration = max(0.0, new_hb - (self._stall_hb or new_hb))
        with self._lock:
            self.count += 1
            self.total_seconds += duration
            self.max_seconds = max(self.max_seconds, duration)
            self.gc_overlap_seconds += min(duration, self.gc.overlap(self._stall_hb or new_hb, new_hb))
        if not self._stall_logged:
            self._log_stall(duration)
        self._stall_hb = None
        self._stall_stacks = Counter()
        self._stall_logged = False

    def _log_gc_pause(self) -> None:
        pending = self.gc.pending_warn
        if pending is None:
            return
        self.gc.pending_warn = None
        now = time.monotonic()
        if now - self._last_gc_log < self.log_min_interval:
            return
        self._last_gc_log = now
        logger.warning("Slow GC collection: generation %d took %.2fs (collected %d objects)", *pending)

    def _log_stall(self, duration: float) -> None:
        self._stall_logged = True
        now = time.monotonic()
        if now - self._last_log < self.log_min_interval or not self._stall_stacks:
            return
        self._last_log = now
        stack = self._stall_stacks.most_common(1)[0][0]
        app_frames = [f for f in stack if f[0].startswith("app/")][:LOOP_STALL_LOG_APP_FRAMES]
        app_txt = " <- ".join(_fmt_frame(f) for f in app_frames) or "none"
        leaf_txt = " <- ".join(_fmt_frame(f) for f in stack[:LOOP_STALL_LOG_LEAF_FRAMES])
        logger.warning("Event loop stalled %.2fs; app: %s; leaf: %s", duration, app_txt, leaf_txt)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "count": self.count,
                "total_seconds": round(self.total_seconds, 3),
                "max_seconds": round(self.max_seconds, 3),
                "top_frames": self._top(self._frame_seconds),
                "top_leaf_frames": self._top(self._leaf_seconds),
                "gc_overlap_seconds": round(self.gc_overlap_seconds, 3),
                "gc": self.gc.snapshot(),
                "gc_tuning": gc_tuner.snapshot(),
            }

    @staticmethod
    def _top(bucket: Dict[str, float]) -> List[Dict[str, Any]]:
        top = sorted(bucket.items(), key=lambda kv: kv[1], reverse=True)[:LOOP_STALL_TOP_FRAMES]
        return [{"frame": k, "seconds": round(v, 3)} for k, v in top]


_LIBRARY_ONLY = "library only (no app frame)"
_TABLES = ("subsystem", "self", "inclusive", "leaf")


def _subsystem(path: str) -> str:
    parts = path.split("/")
    return parts[1] if len(parts) > 1 else path


def _new_bucket() -> Dict[str, Any]:
    return {"samples": 0, "selector": 0, "wall": 0.0, "tcpu": 0.0, "pcpu": 0.0, **{t: {} for t in _TABLES}}


def _bump(table: Dict[str, int], key: str, n: int = 1) -> None:
    if key not in table and len(table) >= LOOP_CPU_MAX_DISTINCT_KEYS:
        del table[min(table, key=table.get)]
    table[key] = table.get(key, 0) + n


def _fraction_list(table: Dict[str, int], total: int, key_name: str) -> List[Dict[str, Any]]:
    top = sorted(table.items(), key=lambda kv: kv[1], reverse=True)[:LOOP_CPU_TOP_N]
    return [{key_name: k, "fraction_of_busy": round(v / total, 4) if total else 0.0} for k, v in top]


class LoopCpuSampler:
    """CPU-time driven attribution of the main (event-loop) thread's busy time.

    ``setitimer(ITIMER_VIRTUAL)`` raises SIGVTALRM every ``1/hz`` seconds of process USER CPU time;
    the handler (run by Python on the main thread between bytecodes) walks the interrupted frame
    chain (filename, lineno, function only; never locals or args). Idle time consumes no CPU so it
    is never sampled: every sample is busy CPU, and attribution fractions are fractions of sampled
    CPU. Aggregates: self (innermost app frame), inclusive (each distinct app function once per
    sample), subsystem, and the innermost library frame for samples with no app frame; kept since
    start and in a ring of 1-minute buckets (last 15 min).

    The exact busy fraction comes from the loop thread's own CPU clock (``time.thread_time`` in
    ``tick``), sampled on the loop side. Caveat: the process-wide timer also fires for CPU burned by OTHER
    threads, and the
    handler attributes that to the main thread's frame; ``thread_cpu_vs_process_cpu`` (loop-thread
    CPU delta / process CPU delta) makes that error visible.

    Concurrency: the handler runs on the SAME thread as ``snapshot()``, so no lock is used (a
    Lock would deadlock if the signal fired while snapshot held it). ``snapshot()`` instead blocks
    SIGVTALRM with ``pthread_sigmask`` while it reads the tables; a blocked signal is delivered
    right after unblocking.

    Delivery skew: on some kernels (macOS) the virtual timer is charged at kernel entry, so CPU burned
    in Python code can be sampled at the next syscall, i.e. inside the selector wait. Real CPU spent in
    ``select`` is microseconds, so samples whose innermost frame is the selector wait are counted
    separately (``selector_samples``) and excluded from the attribution tables.
    """

    def __init__(self, hz: float = LOOP_CPU_SAMPLE_HZ, clock=time.monotonic) -> None:
        self.hz = hz
        self._clock = clock
        self._total = _new_bucket()
        self._ring: deque = deque()  # (bucket_index, bucket), oldest first
        self._started_at = clock()
        self._last_log = clock()
        self._loop_thread_id: Optional[int] = None
        self._last_tick: Optional[Tuple[float, float, float]] = None  # wall, thread cpu, process cpu
        self._prev_handler: Any = None
        self._active = False
        self.reason: Optional[str] = None
        self.handler_errors = 0
        self._cached: Optional[Dict[str, Any]] = None

    # -- lifecycle -------------------------------------------------------------------------------
    def start(self) -> None:
        """Call from the loop thread; installs the timer + handler (main thread only)."""
        if self._active:
            return
        if threading.current_thread() is not threading.main_thread():
            self.reason = "loop CPU sampler needs the main thread (signal handlers); disabled"
            logger.warning(self.reason)
            return
        self._loop_thread_id = threading.get_ident()
        self._started_at = self._last_log = self._clock()
        self._last_tick = None
        self.tick()
        self._prev_handler = signal.signal(signal.SIGVTALRM, self._handler)
        signal.setitimer(signal.ITIMER_VIRTUAL, 1.0 / self.hz, 1.0 / self.hz)
        self._active = True
        self.reason = None

    def stop(self) -> None:
        if not self._active:
            return
        self._active = False
        signal.setitimer(signal.ITIMER_VIRTUAL, 0, 0)
        signal.signal(signal.SIGVTALRM, self._prev_handler if self._prev_handler is not None else signal.SIG_DFL)
        self._prev_handler = None

    async def run(self) -> None:
        """Loop-side task: starts sampling, ticks the thread CPU clock, logs; stops on cancellation."""
        self.start()
        try:
            while self._active:
                await asyncio.sleep(LOOP_CPU_TICK_SECONDS)
                self.tick()
                self._maybe_log()
            await asyncio.Event().wait()  # disabled: stay a quiet task until cancelled
        finally:
            self.stop()

    # -- sampling --------------------------------------------------------------------------------
    def _handler(self, _signum, frame) -> None:
        if frame is None:
            return
        try:  # an error here would raise INTO the interrupted application code: count it, never re-raise
            stack: List[Frame] = []
            while frame is not None and len(stack) < LOOP_STALL_MAX_STACK_FRAMES:
                stack.append((_short_path(frame.f_code.co_filename), frame.f_lineno, frame.f_code.co_name))
                frame = frame.f_back
            self.record(stack)
        except Exception:
            self.handler_errors += 1

    def _bucket(self, now: float) -> Dict[str, Any]:
        idx = int(now // LOOP_CPU_BUCKET_SECONDS)
        if not self._ring or self._ring[-1][0] != idx:
            self._ring.append((idx, _new_bucket()))
        while self._ring[0][0] <= idx - LOOP_CPU_WINDOW_BUCKETS:
            self._ring.popleft()
        return self._ring[-1][1]

    def record(self, stack: List[Frame]) -> None:
        """Account one innermost-first stack sample (always busy CPU)."""
        if not stack:
            return
        if stack[0][0].endswith("selectors.py") and stack[0][2] == "select":
            for b in (self._total, self._bucket(self._clock())):
                b["selector"] += 1
            return
        app = [f for f in stack if f[0].startswith("app/")]
        incl = {f"{f[0]} {f[2]}" for f in app}
        for b in (self._total, self._bucket(self._clock())):
            b["samples"] += 1
            for k in incl:
                _bump(b["inclusive"], k)
            if app:
                _bump(b["self"], f"{app[0][0]} {app[0][2]}")
                _bump(b["subsystem"], _subsystem(app[0][0]))
            else:
                _bump(b["subsystem"], _LIBRARY_ONLY)
                _bump(b["leaf"], f"{stack[0][0]} {stack[0][2]}")

    def tick(self, wall: Optional[float] = None, thread_cpu: Optional[float] = None,
             proc_cpu: Optional[float] = None) -> None:
        """Loop-side: add wall / loop-thread CPU / process CPU deltas since the last tick."""
        if threading.current_thread() is not threading.main_thread():
            return  # pthread_sigmask only shields the tables from the handler on the main thread
        wall = self._clock() if wall is None else wall
        if thread_cpu is None:
            if threading.get_ident() != self._loop_thread_id:
                return  # time.thread_time() is per calling thread: only the loop thread may tick
            thread_cpu = time.thread_time()
        proc_cpu = time.process_time() if proc_cpu is None else proc_cpu
        last, self._last_tick = self._last_tick, (wall, thread_cpu, proc_cpu)
        if last is None:
            return
        signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGVTALRM])
        try:
            for b in (self._total, self._bucket(wall)):
                b["wall"] += max(0.0, wall - last[0])
                b["tcpu"] += max(0.0, thread_cpu - last[1])
                b["pcpu"] += max(0.0, proc_cpu - last[2])
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGVTALRM])

    # -- reporting -------------------------------------------------------------------------------
    @staticmethod
    def _merge(buckets: List[Dict[str, Any]]) -> Dict[str, Any]:
        out = _new_bucket()
        for b in buckets:
            for k in ("samples", "selector", "wall", "tcpu", "pcpu"):
                out[k] += b[k]
            for t in _TABLES:
                for k, v in b[t].items():
                    out[t][k] = out[t].get(k, 0) + v
        return out

    def _view(self, b: Dict[str, Any]) -> Dict[str, Any]:
        n = b["samples"]
        return {
            "samples": n,
            "selector_samples": b["selector"],
            "busy_fraction": round(min(1.0, b["tcpu"] / b["wall"]), 4) if b["wall"] else 0.0,
            "thread_cpu_vs_process_cpu": round(min(1.0, b["tcpu"] / b["pcpu"]), 4) if b["pcpu"] else None,
            "window_seconds": round(b["wall"], 1),
            "by_subsystem": _fraction_list(b["subsystem"], n, "name"),
            "top_self": _fraction_list(b["self"], n, "frame"),
            "top_inclusive": _fraction_list(b["inclusive"], n, "frame"),
            "top_library_leaf": _fraction_list(b["leaf"], n, "frame"),
        }

    def snapshot(self) -> Dict[str, Any]:
        return self.snapshot_at(self._clock())

    def snapshot_at(self, now: float) -> Dict[str, Any]:
        if threading.current_thread() is not threading.main_thread():
            # the live tables are only safe to read on the main thread (where the handler runs)
            base = self._cached or {
                "enabled": self._active, "hz": self.hz, "handler_errors": self.handler_errors,
                "recent": self._view(_new_bucket()), "since_start": self._view(_new_bucket()),
                "busy_fraction_per_minute": [0.0] * LOOP_CPU_WINDOW_BUCKETS,
            }
            return {**base, "reason": "snapshot only on main thread"}
        if self._active:
            self.tick()
        signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGVTALRM])
        try:
            idx = int(now // LOOP_CPU_BUCKET_SECONDS)
            live = {i: b for i, b in self._ring if i > idx - LOOP_CPU_WINDOW_BUCKETS}
            per_min = [
                round(min(1.0, live[i]["tcpu"] / live[i]["wall"]), 4) if i in live and live[i]["wall"] else 0.0
                for i in range(idx - LOOP_CPU_WINDOW_BUCKETS + 1, idx + 1)
            ]
            recent = self._view(self._merge(list(live.values())))
            since = self._view(self._merge([self._total]))
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGVTALRM])
        self._cached = {
            "enabled": self._active,
            "reason": self.reason,
            "hz": self.hz,
            "handler_errors": self.handler_errors,
            "recent": recent,
            "since_start": since,
            "busy_fraction_per_minute": per_min,
        }
        return self._cached

    def _maybe_log(self) -> None:
        now = self._clock()
        if now - self._last_log < LOOP_CPU_LOG_INTERVAL_SECONDS:
            return
        self._last_log = now
        recent = self.snapshot_at(now)["recent"]
        if not recent["samples"]:
            return
        top = ", ".join(f"{e['frame']} {e['fraction_of_busy']:.0%}"
                        for e in recent["top_inclusive"][:LOOP_CPU_LOG_TOP_N])
        logger.info("Loop CPU profile (last %d min): busy %.0f%%; top inclusive: %s",
                    LOOP_CPU_WINDOW_BUCKETS, 100.0 * recent["busy_fraction"], top or "none")


class BotCycleTracker:
    """Per-bot last-completed-cycle bookkeeping and staleness detection."""

    def __init__(self) -> None:
        self._cycles: Dict[int, Dict[str, Any]] = {}
        self._last_warned: Dict[int, float] = {}

    def record_cycle(self, bot_id: int, duration: float, interval: float, now: float | None = None) -> None:
        prev = self._cycles.get(bot_id, {})
        self._cycles[bot_id] = {
            "completed_at": time.time() if now is None else now,
            "duration": duration,
            "interval": interval,
            "timeout_count": 0,
            "completed_cycles": int(prev.get("completed_cycles", 0)) + 1,
            "last_timeout_at": None,
        }
        self._last_warned.pop(bot_id, None)

    def record_timeout(self, bot_id: int, interval: float, now: float | None = None) -> None:
        """Record a budgeted bot-task timeout: no cycle completed, but the bot
        provably burned its full wait_for budget this wave — alive-yet-slow,
        not loop-starved. Re-arms the stale warning so the next check_stale
        re-reads the bot as slow rather than dead."""
        prev = self._cycles.get(bot_id, {})
        self._cycles[bot_id] = {
            "completed_at": prev.get("completed_at"),
            "duration": prev.get("duration"),
            "interval": prev.get("interval", 0) if interval is None else interval,
            "timeout_count": int(prev.get("timeout_count", 0)) + 1,
            "completed_cycles": int(prev.get("completed_cycles", 0)),
            "last_timeout_at": time.time() if now is None else now,
        }
        self._last_warned.pop(bot_id, None)

    def forget(self, bot_id: int) -> None:
        self._cycles.pop(bot_id, None)
        self._last_warned.pop(bot_id, None)

    @staticmethod
    def _stale_after(interval: float) -> float:
        return interval * BOT_CYCLE_STALE_INTERVAL_MULTIPLIER

    def snapshot(self, now: float | None = None) -> Dict[str, Dict[str, Any]]:
        now = time.time() if now is None else now
        out: Dict[str, Dict[str, Any]] = {}
        for bot_id, c in self._cycles.items():
            completed_at = c.get("completed_at")
            duration = c.get("duration")
            if completed_at is None:
                age = None
                stale = int(c.get("timeout_count", 0)) >= NEVER_COMPLETED_STALE_TIMEOUTS
            else:
                age = now - completed_at
                stale = age > self._stale_after(c["interval"])
            out[str(bot_id)] = {
                "last_duration_s": None if duration is None else round(duration, 3),
                "interval_s": c["interval"],
                "seconds_since_last_cycle": None if age is None else round(age, 1),
                "stale": stale,
                "timeout_count": c.get("timeout_count", 0),
                "completed_cycles": c.get("completed_cycles", 0),
            }
        return out

    def _recent_timeout_age(self, bot_id: int, now: float) -> float | None:
        """Seconds since the bot's last recorded timeout, or None when there is
        none recent enough to explain staleness (older than one stale window)."""
        entry = self._cycles.get(bot_id, {})
        last_timeout_at = entry.get("last_timeout_at")
        if last_timeout_at is None:
            return None
        age = now - last_timeout_at
        if age > self._stale_after(entry.get("interval") or 0):
            return None
        return age

    def check_stale(self, now: float | None = None) -> None:
        """Log a (throttled) WARNING for each bot whose last completed cycle is too old."""
        now = time.time() if now is None else now
        for bot_id, info in self.snapshot(now).items():
            if not info["stale"]:
                continue
            bid = int(bot_id)
            if now - self._last_warned.get(bid, float("-inf")) < BOT_CYCLE_STALE_WARN_THROTTLE_SECONDS:
                continue
            self._last_warned[bid] = now
            timeout_age = self._recent_timeout_age(bid, now)
            if info["seconds_since_last_cycle"] is None:
                # Never completed a cycle (stale via repeated timeouts): the
                # %.0fs template below cannot format a None age, so warn here.
                if timeout_age is not None:
                    logger.warning(
                        "Bot %s never completed a cycle (%s timeouts, check interval %ss) "
                        "but a task timeout fired %.0fs ago -- bot is slow and backing off",
                        bid, info["timeout_count"], info["interval_s"],
                        timeout_age,
                    )
                    continue
                logger.warning(
                    "Bot %s never completed a cycle (%s timeouts, check interval %ss) -- "
                    "possible event-loop starvation",
                    bid, info["timeout_count"], info["interval_s"],
                )
                continue
            if timeout_age is not None:
                logger.warning(
                    "Bot %s cycle is stale: last completed %.0fs ago (check interval %ss) "
                    "but a task timeout fired %.0fs ago -- bot is slow and backing off",
                    bid, info["seconds_since_last_cycle"], info["interval_s"],
                    timeout_age,
                )
                continue
            logger.warning(
                "Bot %s cycle is stale: last completed %.0fs ago (check interval %ss, limit %dx) -- "
                "possible event-loop starvation",
                bid, info["seconds_since_last_cycle"], info["interval_s"],
                BOT_CYCLE_STALE_INTERVAL_MULTIPLIER,
            )


bot_cycles = BotCycleTracker()
lag_sampler = LoopLagSampler()
stall_watchdog = LoopStallWatchdog()
cpu_sampler = LoopCpuSampler()


def health_snapshot() -> Dict[str, Any]:
    """Payload fragment for the trader /api/health response."""
    lag = lag_sampler.snapshot()
    lag["stalls"] = stall_watchdog.snapshot()
    lag["profile"] = cpu_sampler.snapshot()
    return {"event_loop_lag": lag, "bot_cycles": bot_cycles.snapshot()}
