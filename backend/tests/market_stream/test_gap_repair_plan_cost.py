"""Characterization of BoundedCandleBackfill planning/selection outputs (pins behavior across perf work)."""
import asyncio

import pytest

from app.market_stream.gap_repair import BoundedCandleBackfill

END = 1_800_000_000


def _backfill(**kw):
    calls = []

    async def fetch(product, start, end, timeframe):
        calls.append((product, start, end, timeframe))
        return []

    kw.setdefault("max_requests_per_run", 20)
    return BoundedCandleBackfill(fetch_candles=fetch, **kw), calls


def _plans(b, reqs, **kw):
    return tuple(b._plan_source(p, t, lb, END, **kw) for (p, t), lb in sorted(reqs.items()))


def _fields(plan):
    return (
        plan.product_id, plan.transport_product_id, plan.timeframe, plan.lookback, plan.source_timeframe,
        plan.source_start, plan.source_end, plan.fetch_start, plan.aggregation_factor, plan.request_count,
        plan.seed_request_window,
    )


def test_plan_source_values_pinned():
    b, _ = _backfill()
    p = b._plan_source("BTC-USD", "ONE_HOUR", 10, END)
    assert _fields(p) == (
        "BTC-USD", "BTC-USD", "ONE_HOUR", 10, "ONE_HOUR", 1799964000, 1800000000, 1798920000, 1, 1, None,
    )


def test_plan_source_gap_anchor_and_window():
    b, _ = _backfill()
    anchor = END - END % 3600 - 5 * 3600
    p = b._plan_source("BTC-USD", "ONE_HOUR", 10, END, gap_anchor=anchor)
    assert _fields(p) == (
        "BTC-USD", "BTC-USD", "ONE_HOUR", 10, "ONE_MINUTE", 1799982000, 1799985600, 1799967600, 60, 1, None,
    )
    w = b._plan_source("BTC-USD", "TEN_MINUTE", 10, END, gap_window=(anchor, anchor + 2 * 3600))
    assert _fields(w) == (
        "BTC-USD", "BTC-USD", "TEN_MINUTE", 10, "ONE_MINUTE", 1799982000, 1799989200, 1799971200, 10, 1, None,
    )


@pytest.mark.parametrize("args,kw", [
    (("", "ONE_HOUR", 5, END), {}),
    (("BTC-USD", "BOGUS", 5, END), {}),
    (("BTC-USD", "ONE_HOUR", 0, END), {}),
    (("BTC-USD", "ONE_HOUR", 5, 0), {}),
    (("BTC-USD", "ONE_HOUR", 5, END), {"gap_anchor": 7}),
    (("BTC-USD", "ONE_HOUR", 5, END), {"gap_window": (7200, 3600)}),
])
def test_plan_source_invalid_input_raises(args, kw):
    b, _ = _backfill()
    with pytest.raises(ValueError):
        b._plan_source(*args, **kw)


def test_plan_is_immutable():
    b, _ = _backfill()
    p = b._plan_source("BTC-USD", "ONE_HOUR", 10, END)
    with pytest.raises((AttributeError, TypeError)):
        p.product_id = "X"


def _reqs():
    tfs = ["ONE_MINUTE", "FIVE_MINUTE", "TEN_MINUTE", "ONE_HOUR", "SIX_HOUR", "ONE_DAY"]
    return {(f"P{i}-USD", tf): 3 + i % 5 for i in range(12) for tf in tfs}


def _run(b, reqs, **kw):
    r = asyncio.run(b.backfill_requirements(reqs, end=END, **kw))
    return (
        sorted(r.completed), tuple(r.deferred), dict(r.errors), r.request_count,
        (b._selection_next_keys if hasattr(b, "_selection_next_keys") else None),
    )


@pytest.mark.parametrize("limit", [1, 3, 20])
def test_backfill_requirements_selection_stable_across_runs(limit):
    b1, c1 = _backfill()
    b2, c2 = _backfill()
    reqs = _reqs()
    r1 = [_run(b1, reqs, request_limit=limit) for _ in range(3)]
    r2 = [_run(b2, reqs, request_limit=limit) for _ in range(3)]
    assert r1 == r2 and c1 == c2
    assert all(r[3] <= limit for r in r1)


def test_backfill_requirements_priority_and_batch_limit():
    reqs = _reqs()
    pk = {("P5-USD", "ONE_HOUR")}
    b, calls = _backfill()
    r = _run(b, reqs, priority_keys=pk, request_limit=2, batch_request_limit=2)
    assert any(c[0] == "P5-USD" and c[3] == "ONE_HOUR" for c in calls)
    assert r[3] <= 2
    assert len(r[1]) > 0


def test_backfill_requirements_gap_anchor_and_window_and_empty_and_invalid():
    b, calls = _backfill()
    anchor = END - END % 3600 - 3 * 3600
    reqs = {("BTC-USD", "ONE_HOUR"): 5}
    asyncio.run(b.backfill_requirements(reqs, end=END, gap_anchors={("BTC-USD", "ONE_HOUR"): anchor}))
    assert calls and calls[0][2] <= END
    assert asyncio.run(b.backfill_requirements({}, end=END)).request_count == 0
    with pytest.raises(ValueError):
        asyncio.run(b.backfill_requirements({("BTC-USD", "BOGUS"): 5}, end=END))
    with pytest.raises(ValueError):
        asyncio.run(b.backfill_requirements(reqs, end=END, request_limit=0))
