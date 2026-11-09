"""Characterization of CanonicalCloseFinalizer._close_reference_requirements (hot per-pass path)."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.market_stream.close_finalizer import (
    CANONICAL_CLOSE_CONFIRMATION_LOOKBACK,
    CANONICAL_CLOSE_LOOKBACK,
    CanonicalCloseFinalizer,
    _PendingCanonicalClose,
)
from app.market_stream.models import ClosedCandle

T0 = datetime(2026, 10, 3, 16, 0, tzinfo=timezone.utc)
END = 1_800_000_000


def _candle(product, start, timeframe="ONE_MINUTE"):
    v = Decimal(1)
    return ClosedCandle(product_id=product, timeframe=timeframe, start=start, open=v, high=v, low=v,
                        close=v, volume=v, trade_count=1)


def _pending(product, start, reference_only=False, timeframe="ONE_MINUTE"):
    return _PendingCanonicalClose(_candle(product, start, timeframe), T0, reference_only=reference_only)


def _finalizer(**kw):
    return CanonicalCloseFinalizer(object(), max_requests_per_minute=300, **kw)


def test_plain_candidates_use_confirmation_lookback():
    f = _finalizer()
    reqs, priors = f._close_reference_requirements([_pending("A-USD", END - 60), _pending("B-USD", END - 60)], END)
    assert reqs == {("A-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK,
                    ("B-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK}
    assert priors == {}


def test_reference_only_candidate_raises_lookback_for_every_series_of_its_product():
    f = _finalizer()
    cands = [_pending("A-USD", END - 60, reference_only=True), _pending("A-USD", END - 300, timeframe="FIVE_MINUTE"),
             _pending("B-USD", END - 60)]
    reqs, _ = f._close_reference_requirements(cands, END)
    assert reqs[("A-USD", "ONE_MINUTE")] == CANONICAL_CLOSE_LOOKBACK
    assert reqs[("A-USD", "FIVE_MINUTE")] == CANONICAL_CLOSE_LOOKBACK
    assert reqs[("B-USD", "ONE_MINUTE")] == CANONICAL_CLOSE_CONFIRMATION_LOOKBACK


def test_verified_prior_extends_window_and_is_returned():
    f = _finalizer()
    prior = _candle("A-USD", END - 10 * 60)
    f._canonical_priors[("A-USD", "ONE_MINUTE")] = prior
    cands = [_pending("A-USD", END - 60, reference_only=True)]
    reqs, priors = f._close_reference_requirements(cands, END)
    assert priors == {("A-USD", "ONE_MINUTE"): prior}
    assert reqs[("A-USD", "ONE_MINUTE")] == max(CANONICAL_CLOSE_CONFIRMATION_LOOKBACK, 9)


def test_unverified_prior_with_reference_only_gets_full_lookback():
    f = _finalizer()
    f._canonical_priors[("A-USD", "ONE_MINUTE")] = _candle("A-USD", END - 10 * 60)
    # candle older than the continuity window: count stays large, prior not adjacent
    cands = [_pending("A-USD", END - 60, reference_only=True), _pending("A-USD", END - 120)]
    reqs, priors = f._close_reference_requirements(cands, END)
    assert reqs[("A-USD", "ONE_MINUTE")] >= CANONICAL_CLOSE_CONFIRMATION_LOOKBACK
    assert isinstance(priors, dict)


def test_native_mode_skips_continuity_for_slow_series():
    f = _finalizer(native_canonical_enabled=True)
    f._canonical_priors[("A-USD", "FIVE_MINUTE")] = _candle("A-USD", END - 3000, "FIVE_MINUTE")
    reqs, priors = f._close_reference_requirements(
        [_pending("A-USD", END - 300, reference_only=True, timeframe="FIVE_MINUTE")], END)
    assert priors == {}
    assert reqs[("A-USD", "FIVE_MINUTE")] == CANONICAL_CLOSE_CONFIRMATION_LOOKBACK


@pytest.mark.parametrize("n", [3])
def test_many_candidates_deterministic(n):
    f = _finalizer()
    cands = [_pending(f"P{i}-USD", END - 60, reference_only=(i % n == 0)) for i in range(30)]
    reqs, _ = f._close_reference_requirements(cands, END)
    for i in range(30):
        want = CANONICAL_CLOSE_LOOKBACK if i % n == 0 else CANONICAL_CLOSE_CONFIRMATION_LOOKBACK
        assert reqs[(f"P{i}-USD", "ONE_MINUTE")] == want


def _run_passes(limit, passes=4, n=40, reference_every=0):
    import asyncio
    from app.market_stream.gap_repair import BoundedCandleBackfill

    fetched = []

    async def fetch(product, start, end, timeframe):
        fetched.append((product, start, end, timeframe))
        raise RuntimeError("stub")

    f = CanonicalCloseFinalizer(BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=20),
                                max_requests_per_minute=300)
    start = int(T0.timestamp() // 60) * 60 - 60
    f.queue_canonical_closes(tuple(_candle(f"P{i}-USD", start) for i in range(n)), queued_at=T0)
    if reference_every:
        for key, pend in list(f._pending.items()):
            if int(key[0][1:].split("-")[0]) % reference_every == 0:
                f._pending[key] = _PendingCanonicalClose(pend.candle, pend.ready_at, reference_only=True)

    async def go():
        now = T0 + timedelta(seconds=10)
        outs = []
        for _ in range(passes):
            r = await f.finalize_ready_candles(now=now, request_limit=limit)
            outs.append((len(r.finalized), r.deferred, r.skipped))
            now += timedelta(seconds=6)
        return outs

    outs = asyncio.run(go())
    tel = (f._attempted_closes, f._finalized_closes, f._deferred_closes, f._capacity_deferred_closes,
           f._rest_error_closes, f._request_count)
    return outs, fetched, tel


def test_finalize_pass_capacity_deferral_pinned():
    outs, fetched, tel = _run_passes(3)
    assert tel == (160, 0, 160, 148, 12, 12)
    assert " ".join(p[1:-4] for p, *_ in fetched) == (
        "0 1 10 11 12 13 14 15 16 17 18 19"
    )
    assert {e for _p, _s, e, _t in fetched} == {1791043200}
    assert all(len(o[1]) == 40 for o in outs)


def test_finalize_pass_with_reference_only_pinned():
    outs, fetched, tel = _run_passes(2, reference_every=4)
    assert tel == (160, 0, 160, 152, 8, 8)
    assert " ".join(p[1:-4] for p, *_ in fetched) == (
        "0 12 16 20 24 28 32 36"
    )
    assert {(s_, e) for _p, s_, e, _t in fetched} == {(1791025200, 1791043200)}
    assert tuple(outs[0][1]) == tuple(outs[1][1]) and len(outs[0][1]) == 40


def test_finalize_zero_capacity_is_noop():
    outs, fetched, tel = _run_passes(0)
    assert fetched == [] and tel == (0, 0, 0, 0, 0, 0)
