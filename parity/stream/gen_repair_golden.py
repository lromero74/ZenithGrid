#!/usr/bin/env python3
"""Golden fixture for stream repair coordination
(market_stream/repair_coordination): REST owner rebalancing, due-repair
selection, retry backoff and live-gap telemetry. Python is authoritative.

The pipeline is represented by the three answers rebalance_rest_budget reads
from it (gap, restart-gap and repair requirements); the Rust port takes the
same sets from its own pipeline.

    backend/venv/bin/python3 parity/stream/gen_repair_golden.py
Writes parity/stream/repair_golden.json.gz
"""

import gzip
import json
import logging
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.market_stream.repair_coordination import (  # noqa: E402
    LiveRepairTelemetry,
    rebalance_rest_budget,
    select_due_repairs,
    stuck_live_gaps,
    update_repair_backoff,
    update_unhealed_live_gaps,
)
from app.market_stream.rest_budget import StreamRestRequestBudget  # noqa: E402

TIMEFRAMES = ["ONE_MINUTE", "FIVE_MINUTE", "ONE_HOUR", "FOUR_HOUR"]
NOW = datetime(2026, 9, 27, 12, 0, 30, tzinfo=timezone.utc)


def keys(rng, n):
    products = [f"P{i}-USD" for i in range(rng.randint(1, 6))]
    return sorted({(rng.choice(products), rng.choice(TIMEFRAMES)) for _ in range(n)})


def subset(rng, items, p):
    return [k for k in items if rng.random() < p]


def key_list(ks):
    return [list(k) for k in sorted(ks)]


def pairs(d):
    return sorted([p, t, v] for (p, t), v in d.items())


class FakePipeline:
    def __init__(self, gaps, restart_gaps, pending):
        self.gaps, self.restart_gaps, self.pending = gaps, restart_gaps, pending

    def get_gap_requirements(self, *, restart_only=False):
        return {k: 1 for k in (self.restart_gaps if restart_only else self.gaps)}

    def get_repair_requirements(self, *, now=None):
        return dict(self.pending)


def rebalance_case(rng):
    t = [1000.0]
    cap = rng.choice([4, 5, 12, 48, 60, 360])
    budget = StreamRestRequestBudget(max_requests_per_minute=cap, min_interval_seconds=60 / cap,
                                     clock=lambda: t[0], recovery_interval_seconds=30.0)
    clock_ops = []  # [rate-limit time, seconds advanced after it]
    for _ in range(rng.choice([0, 0, 0, 1, 2])):  # a 429 throttles the effective cap
        budget.record_rate_limit()
        advance = rng.choice([0.0, 31.0, 95.0])
        clock_ops.append([t[0], advance])
        t[0] += advance
    universe = keys(rng, rng.randint(0, 25))
    gaps = subset(rng, universe, 0.3)
    restart_gaps = subset(rng, gaps, 0.5)
    pending = {k: rng.randint(1, 300) for k in subset(rng, universe, 0.6)}
    now_ts = NOW.timestamp()
    not_before = {k: now_ts + rng.choice([-30, 0, 1, 600]) for k in subset(rng, universe, 0.5)}
    flags = {
        "stuck_live_gap_keys": set(subset(rng, gaps, 0.3)),
        "restart_recovery_pending": rng.random() < 0.3,
        "recovery_exercise_pending": rng.random() < 0.15,
        "canonical_product_count": rng.choice([0, 0, 1, 3, 40, 400]),
        "warmup_boost_enabled": rng.random() < 0.5,
        "warmup_canonical_reserve_per_minute": rng.choice([0, 12, 500]),
    }
    record = {"kind": "rebalance", "cap": cap, "clock_start": 1000.0, "rate_limits": clock_ops,
              "budget_now": t[0], "budget_before": budget.snapshot(),
              "gaps": key_list(gaps), "restart_gaps": key_list(restart_gaps), "pending": pairs(pending),
              "not_before": pairs(not_before), "at": NOW.isoformat(),
              **{k: (key_list(v) if k == "stuck_live_gap_keys" else v) for k, v in flags.items()}}
    try:
        rebalance_rest_budget(budget, FakePipeline(gaps, restart_gaps, pending), not_before, at=NOW, **flags)
        record["owner_limits"] = budget.snapshot()["owner_limits"]
    except ValueError as exc:
        record["error"] = str(exc)
    return record


def select_case(rng):
    universe = keys(rng, rng.randint(0, 20))
    pending = {k: rng.randint(1, 50) for k in universe}
    live = set(subset(rng, universe, 0.3))
    quiet = set(subset(rng, universe, 0.2))
    now_ts = NOW.timestamp()
    not_before = {k: now_ts + rng.choice([-5, 0, 0.5, 60]) for k in subset(rng, universe, 0.6)}
    due = select_due_repairs(pending, live_gap_keys=live, quiet_keys=quiet, not_before=not_before,
                             now_timestamp=now_ts)
    return {"kind": "select", "pending": pairs(pending), "live": key_list(live), "quiet": key_list(quiet),
            "not_before": pairs(not_before), "now": now_ts, "due": pairs(due)}


def backoff_case(rng):
    universe = keys(rng, rng.randint(1, 20))
    failures = {k: rng.randint(1, 9) for k in subset(rng, universe, 0.4)}
    not_before = {k: NOW.timestamp() + rng.choice([-10, 30]) for k in subset(rng, universe, 0.4)}
    initial = {"failures": pairs(failures), "not_before": pairs(not_before)}
    ops = []
    for step in range(rng.randint(1, 6)):
        checked_at = NOW + timedelta(seconds=step * rng.choice([1, 5, 60]))
        attempted = set(subset(rng, universe, 0.6))
        degraded = {k: 1 for k in subset(rng, universe, 0.5)}
        live = set(subset(rng, universe, 0.3)) if rng.random() < 0.8 else None
        quiet = set(subset(rng, universe, 0.2)) if rng.random() < 0.8 else None
        interval = rng.choice([1, 5, 60, 300])
        update_repair_backoff(attempted, degraded, failures=failures, not_before=not_before,
                              interval_seconds=interval, checked_at=checked_at, live_gap_keys=live, quiet_keys=quiet)
        ops.append({"checked_at": checked_at.isoformat(), "attempted": key_list(attempted),
                    "degraded": key_list(degraded), "live": None if live is None else key_list(live),
                    "quiet": None if quiet is None else key_list(quiet), "interval": interval,
                    "failures": pairs(failures), "not_before": pairs(not_before)})
    return {"kind": "backoff", "initial": initial, "ops": ops}


def unhealed_case(rng):
    universe = keys(rng, rng.randint(1, 15))
    unhealed = {}
    ops = []
    for _ in range(rng.randint(1, 10)):
        live = set(subset(rng, universe, 0.5))
        completed = set(subset(rng, universe, 0.6))
        degraded = set(subset(rng, universe, 0.6))
        update_unhealed_live_gaps(unhealed, live_gap_keys=live, completed=completed, degraded=degraded)
        ops.append({"live": key_list(live), "completed": key_list(completed), "degraded": key_list(degraded),
                    "unhealed": pairs(unhealed), "stuck": key_list(stuck_live_gaps(unhealed))})
    return {"kind": "unhealed", "ops": ops}


def telemetry_case(rng):
    telemetry = LiveRepairTelemetry(logger=logging.getLogger("golden"))
    universe = keys(rng, rng.randint(1, 30))
    ops = []
    for step in range(rng.randint(1, 12)):
        checked_at = NOW + timedelta(seconds=step * 5)
        live = set(subset(rng, universe, 0.4))
        windows = {k: (1000 * i, 1000 * i + 60) for i, k in enumerate(subset(rng, sorted(live), 0.7))}
        roll = rng.random()
        if roll < 0.2:
            telemetry.retain(live)
            op = {"op": "retain", "live": key_list(live)}
        elif roll < 0.35:
            attempted = set(subset(rng, sorted(live), 0.5))
            telemetry.record_iteration_failure(live_gap_keys=live, attempted_live_keys=attempted,
                                               gap_windows=windows, checked_at=checked_at)
            op = {"op": "failure", "live": key_list(live), "attempted": key_list(attempted)}
        else:
            completed = set(subset(rng, universe, 0.5))
            deferred = set(subset(rng, universe, 0.2))
            errors = set(subset(rng, universe, 0.15)) - completed
            degraded = set(subset(rng, universe, 0.4))
            telemetry.record_result(live_gap_keys=live, gap_windows=windows, completed=completed,
                                    deferred=deferred, errors=errors, degraded=degraded, checked_at=checked_at)
            op = {"op": "result", "live": key_list(live), "completed": key_list(completed),
                  "deferred": key_list(deferred), "errors": key_list(errors), "degraded": key_list(degraded)}
        op["checked_at"] = checked_at.isoformat()
        op["windows"] = sorted([p, t, a, b] for (p, t), (a, b) in windows.items())
        op["snapshot"] = telemetry()
        ops.append(op)
    return {"kind": "telemetry", "ops": ops}


def workconserving_case(*, tag, cap, n_gaps, reserve, rate_limit_advances=(), boost=False,
                        product_count=0):
    """Targeted work-conserving allowance vector (T-rest-budget-workconserving).

    Same vectors as TestWorkconservingRepairAllowance in
    backend/tests/market_stream/test_repair_coordination.py. Schema matches
    rebalance_case plus a tag; kind is distinct so the pre-existing golden
    test ignores these and the targeted Rust test owns them.
    """
    t = [1000.0]
    budget = StreamRestRequestBudget(max_requests_per_minute=cap, min_interval_seconds=60 / cap,
                                     clock=lambda: t[0], recovery_interval_seconds=30.0)
    clock_ops = []
    for advance in rate_limit_advances:
        budget.record_rate_limit()
        clock_ops.append([t[0], advance])
        t[0] += advance
    gaps = [(f"GAP{i}-USD", "ONE_MINUTE") for i in range(n_gaps)]
    pending = {k: 20 for k in gaps}
    flags = {
        "stuck_live_gap_keys": [],
        "restart_recovery_pending": False,
        "recovery_exercise_pending": False,
        "canonical_product_count": product_count,
        "warmup_boost_enabled": boost,
        "warmup_canonical_reserve_per_minute": reserve,
    }
    record = {"kind": "rebalance_workconserving", "tag": tag, "cap": cap, "clock_start": 1000.0,
              "rate_limits": clock_ops, "budget_now": t[0], "budget_before": budget.snapshot(),
              "gaps": key_list(gaps), "restart_gaps": [], "pending": pairs(pending),
              "not_before": [], "at": NOW.isoformat(),
              **{k: (key_list(v) if k == "stuck_live_gap_keys" else v) for k, v in flags.items()}}
    try:
        rebalance_rest_budget(budget, FakePipeline(gaps, [], pending), {}, at=NOW, **flags)
        record["owner_limits"] = budget.snapshot()["owner_limits"]
    except ValueError as exc:
        record["error"] = str(exc)
    return record


def workconserving_cases():
    return [
        # Base 12 + 8 (one per waiting gap beyond base, headroom allows it).
        workconserving_case(tag="twenty", cap=300, n_gaps=20, reserve=0),
        # Demand 88 capped by EXTRA_MAX: 12 + 12.
        workconserving_case(tag="hundred", cap=300, n_gaps=100, reserve=0),
        # Tight cap: available 27, base 12, reserve 12 -> extra capped at 3.
        workconserving_case(tag="tight", cap=30, n_gaps=30, reserve=12, boost=True),
        # 429 feedback (cooldown still active) fails closed to the base 12.
        workconserving_case(tag="throttled", cap=300, n_gaps=20, reserve=0,
                            rate_limit_advances=(0.0,)),
        # One waiting gap never exceeds the base, on either profile.
        workconserving_case(tag="single", cap=300, n_gaps=1, reserve=0, product_count=150),
        workconserving_case(tag="single_boost", cap=300, n_gaps=1, reserve=12, boost=True,
                            product_count=150),
    ]


def main():
    rng = random.Random(20260927)
    cases = [rebalance_case(rng) for _ in range(1500)]
    cases += workconserving_cases()
    cases += [select_case(rng) for _ in range(400)]
    cases += [backoff_case(rng) for _ in range(400)]
    cases += [telemetry_case(rng) for _ in range(150)]
    cases += [unhealed_case(rng) for _ in range(300)]
    with gzip.open(HERE / "repair_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(cases, separators=(",", ":")) + "\n")
    limits = {json.dumps(c["owner_limits"], sort_keys=True) for c in cases if c.get("owner_limits")}
    print(f"cases={len(cases)} rebalance_errors={sum('error' in c for c in cases)} "
          f"distinct_allocations={len(limits)}")


if __name__ == "__main__":
    main()
