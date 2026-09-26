#!/usr/bin/env python3
"""Golden fixture for the stream's shared public-REST budget
(market_stream/rest_budget.StreamRestRequestBudget): the global per-minute
cap, per-owner sub-budgets, minimum spacing, 429 feedback (cooldown, 80%
throttle, stepwise recovery) and owner reallocation. Python is authoritative.

Driven on a fake clock where sleeping advances time, so every grant time is
deterministic.

    backend/venv/bin/python3 parity/stream/gen_rest_budget_golden.py
Writes parity/stream/rest_budget_golden.json.gz
"""

import asyncio
import gzip
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.market_stream.rest_budget import StreamRestRequestBudget  # noqa: E402

OWNERS = ["repair", "canonical", "parity", "replay"]


async def run_case(rng):
    t = [1000.0]

    async def sleep(seconds):
        t[0] += seconds

    cap = rng.choice([5, 12, 48, 60])
    replay = rng.choice([0, 0, 1, 3]) if cap > 3 else 0
    kwargs = {"max_requests_per_minute": cap, "min_interval_seconds": rng.choice([0.25, 1.0, 60 / cap]),
              "rate_limit_cooldown_seconds": rng.choice([10.0, 60.0]),
              "recovery_interval_seconds": rng.choice([30.0, 600.0]), "replay_requests_per_minute": replay}
    remaining = cap - replay
    if rng.random() < 0.6:
        repair = rng.randint(0, remaining)
        parity = rng.randint(0, remaining - repair)
        canonical = rng.randint(0, remaining - repair - parity)
        kwargs.update(repair_requests_per_minute=repair, parity_requests_per_minute=parity,
                      canonical_requests_per_minute=canonical)
    if rng.random() < 0.3:
        kwargs["min_requests_per_minute"] = rng.randint(1, cap)
    invalid = rng.random()
    if invalid < 0.03:
        kwargs["replay_requests_per_minute"] = cap  # leaves no capacity
    elif invalid < 0.06:
        kwargs["repair_requests_per_minute"] = cap  # sub-budgets overflow the cap
        kwargs["parity_requests_per_minute"] = 1
    elif invalid < 0.08:
        kwargs["min_requests_per_minute"] = cap + 1
    record = {"constructor": kwargs, "ops": []}
    try:
        budget = StreamRestRequestBudget(clock=lambda: t[0], sleep=sleep, **kwargs)
    except ValueError:
        record["rejected"] = True
        return record
    for _ in range(rng.randint(20, 120)):
        roll = rng.random()
        if roll < 0.75:
            owners = [o for o in OWNERS if budget.owner_limits[o] > 0]
            if not owners:
                break
            owner = rng.choice(owners)
            await budget.reserve_request(owner)
            op = {"op": "reserve", "owner": owner, "granted_at": t[0]}
        elif roll < 0.83:
            budget.record_rate_limit()
            op = {"op": "rate_limit"}
        elif roll < 0.9:
            limits = [rng.randint(0, cap) for _ in range(4)]
            while sum(limits) > cap:
                limits[rng.randrange(4)] //= 2
            try:
                budget.set_owner_limits(repair=limits[0], canonical=limits[1], parity=limits[2], replay=limits[3])
                op = {"op": "set_limits", "limits": limits}
            except ValueError:
                op = {"op": "set_limits", "limits": limits, "rejected": True}
        else:
            dt = rng.choice([0.5, 5.0, 61.0, 700.0])
            t[0] += dt
            op = {"op": "advance", "seconds": dt}
        op["snapshot"] = budget.snapshot()
        record["ops"].append(op)
    return record


async def recovery_case(rng):
    """Scripted: a 429 throttles the cap; bursts after each recovery step must
    saturate the recovered limit exactly."""
    t = [1000.0]

    async def sleep(seconds):
        t[0] += seconds

    kwargs = {"max_requests_per_minute": 12, "min_interval_seconds": 0.25, "rate_limit_cooldown_seconds": 10.0,
              "recovery_interval_seconds": rng.choice([20.0, 30.0]), "replay_requests_per_minute": 0,
              "repair_requests_per_minute": 12, "parity_requests_per_minute": 0, "canonical_requests_per_minute": 0}
    budget = StreamRestRequestBudget(clock=lambda: t[0], sleep=sleep, **kwargs)
    record = {"constructor": kwargs, "ops": []}
    for _ in range(rng.randint(1, 3)):
        budget.record_rate_limit()
        record["ops"].append({"op": "rate_limit", "snapshot": budget.snapshot()})
    for _ in range(60):
        await budget.reserve_request("repair")
        record["ops"].append({"op": "reserve", "owner": "repair", "granted_at": t[0], "snapshot": budget.snapshot()})
    return record


def main():
    rng = random.Random(20260926)
    cases = [asyncio.run(run_case(rng)) for _ in range(300)]
    cases += [asyncio.run(recovery_case(rng)) for _ in range(6)]
    with gzip.open(HERE / "rest_budget_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(cases, separators=(",", ":")) + "\n")
    ops = [o for c in cases for o in c["ops"]]
    print(f"cases={len(cases)} rejected={sum('rejected' in c for c in cases)} ops={len(ops)} "
          f"reserves={sum(o['op'] == 'reserve' for o in ops)} rate_limits={sum(o['op'] == 'rate_limit' for o in ops)}")


if __name__ == "__main__":
    main()
