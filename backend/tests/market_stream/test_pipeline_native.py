"""Unit tests for StreamNativeCanonicalMixin (money path: native slow candles).

Stubbed pipeline that records calls; real ClosedCandle objects. No network.
"""

import asyncio
from datetime import datetime, timezone, tzinfo
from decimal import Decimal

import pytest

from app.market_stream.models import ClosedCandle
from app.market_stream.pipeline_native import StreamNativeCanonicalMixin

P = "BTC-USD"
HOUR = "ONE_HOUR"
FIVE = "FIVE_MINUTE"
MIN = "ONE_MINUTE"
D = Decimal("1")


def candle(start, timeframe=HOUR, *, native=False, synthetic=False, product=P):
    return ClosedCandle(
        product_id=product, timeframe=timeframe, start=start,
        open=D, high=D, low=D, close=D, volume=D, trade_count=1,
        _synthetic=synthetic, _exchange_native=native,
    )


class _Store:
    def __init__(self, histories=None, candles=None):
        self.histories = histories or {}
        self.candles = candles or {}
        self.candle_at_calls = []

    def get_history(self, product_id, timeframe):
        return list(self.histories.get((product_id, timeframe), []))

    def candle_at(self, product_id, timeframe, start):
        self.candle_at_calls.append((product_id, timeframe, start))
        return self.candles.get((product_id, timeframe, start))


class _Host(StreamNativeCanonicalMixin):
    def __init__(self, store=None, requirements=None):
        self.store = store or _Store()
        self._requirements = requirements if requirements is not None else {
            (P, HOUR): 5, (P, FIVE): 5, (P, MIN): 5,
        }
        self._required_timeframes = {P: {HOUR, FIVE, MIN}}
        self._mutation_lock = asyncio.Lock()
        self.backfill_calls = []
        self.rollup_calls = []
        self.persisted = []
        self.queued = []
        self.children = ()

    async def apply_backfill(self, completed, *, recorded_at, repair_fences,
                             authoritative_empty_starts):
        self.backfill_calls.append({
            "completed": completed, "recorded_at": recorded_at,
            "repair_fences": repair_fences,
            "authoritative_empty_starts": authoritative_empty_starts,
        })

    def _rollup_ready_candles(self, natives, *, recorded_at, close_observed_at,
                              canonical_source):
        self.rollup_calls.append((tuple(natives), canonical_source))
        return tuple(self.children)

    def persist_closed_history(self, children):
        self.persisted.append(tuple(children))

    def _queue_checkpoints(self, candles):
        self.queued.append(tuple(candles))


def run(coro):
    return asyncio.run(coro)


NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
# window start of the last closed hour before NOW
LAST_HOUR_START = int(NOW.timestamp() // 3600) * 3600 - 3600


# --- apply_native_backfill guard ----------------------------------------

def test_one_minute_target_is_rejected():
    with pytest.raises(ValueError, match="only exchange-native slow"):
        run(_Host().apply_native_backfill(
            {(P, MIN): (candle(0, MIN),)}, recorded_at=NOW))


def test_non_native_timeframe_is_rejected():
    with pytest.raises(ValueError, match="only exchange-native slow"):
        run(_Host().apply_native_backfill(
            {(P, "THREE_MINUTE"): (candle(0, "THREE_MINUTE"),)},
            recorded_at=NOW))


def test_empty_input_is_accepted_and_returns_nothing():
    host = _Host()
    assert run(host.apply_native_backfill({}, recorded_at=NOW)) == ()
    assert host.rollup_calls == []


# --- stamping, fences and authoritative empties -------------------------

def test_candles_are_stamped_as_exchange_native():
    host = _Host()
    run(host.apply_native_backfill(
        {(P, HOUR): (candle(3600),)}, recorded_at=NOW))
    stamped = host.backfill_calls[0]["completed"][(P, HOUR)]
    assert stamped[0]._exchange_native is True


def test_already_native_candles_are_kept_as_is():
    host = _Host()
    original = candle(3600, native=True)
    run(host.apply_native_backfill({(P, HOUR): (original,)}, recorded_at=NOW))
    assert host.backfill_calls[0]["completed"][(P, HOUR)][0] is original


def test_repair_fence_is_the_latest_start_per_series():
    host = _Host()
    run(host.apply_native_backfill(
        {(P, HOUR): (candle(3600), candle(7200))}, recorded_at=NOW))
    assert host.backfill_calls[0]["repair_fences"] == {(P, HOUR): 7200}


def test_empty_series_gets_no_repair_fence():
    host = _Host()
    run(host.apply_native_backfill(
        {(P, HOUR): (candle(3600),), (P, FIVE): ()}, recorded_at=NOW))
    assert (P, FIVE) not in host.backfill_calls[0]["repair_fences"]


def test_synthetic_starts_are_authoritative_empties():
    host = _Host()
    run(host.apply_native_backfill(
        {(P, HOUR): (candle(3600), candle(7200, synthetic=True))},
        recorded_at=NOW))
    assert host.backfill_calls[0]["authoritative_empty_starts"] == {
        (P, HOUR): frozenset({7200}),
    }


# --- rollup and return value ---------------------------------------------

def test_no_natives_returns_empty_without_rollup():
    host = _Host()
    result = run(host.apply_native_backfill(
        {(P, HOUR): ()}, recorded_at=NOW))
    assert result == ()
    assert host.rollup_calls == []


def test_natives_are_rolled_from_canonical_sources_in_series_order():
    host = _Host()
    run(host.apply_native_backfill(
        {(P, HOUR): (candle(3600),), (P, FIVE): (candle(300, FIVE),)},
        recorded_at=NOW))
    natives, canonical = host.rollup_calls[0]
    assert canonical is True
    assert [c.timeframe for c in natives] == [FIVE, HOUR]


def test_return_is_natives_followed_by_children():
    host = _Host(store=_Store(histories={(P, HOUR): [candle(3600)]}))
    child = candle(7200, HOUR)
    host.children = (child,)
    result = run(host.apply_native_backfill(
        {(P, HOUR): (candle(3600),)}, recorded_at=NOW))
    assert result[-1] is child
    assert len(result) == 2


def test_children_are_persisted_only_when_present():
    host = _Host(store=_Store(histories={(P, HOUR): [candle(3600)]}))
    run(host.apply_native_backfill(
        {(P, HOUR): (candle(3600),)}, recorded_at=NOW))
    assert host.persisted == []
    host.children = (candle(7200, HOUR),)
    run(host.apply_native_backfill(
        {(P, HOUR): (candle(3600),)}, recorded_at=NOW))
    assert len(host.persisted) == 1


def test_checkpoints_are_queued_for_the_latest_history_of_each_child_series():
    store = _Store(histories={(P, HOUR): [candle(3600), candle(7200)]})
    host = _Host(store=store)
    host.children = (candle(7200, HOUR),)
    run(host.apply_native_backfill(
        {(P, HOUR): (candle(3600),)}, recorded_at=NOW))
    assert host.queued == [(candle(7200, HOUR),)]


# --- latest_native_closes ------------------------------------------------

def test_latest_closes_skip_one_minute_and_non_native_series():
    store = _Store(histories={(P, HOUR): [candle(3600), candle(7200)],
                              (P, MIN): [candle(60, MIN)]})
    host = _Host(store=store)
    closes = host.latest_native_closes([P])
    assert [c.start for c in closes] == [7200]


def test_latest_closes_skip_empty_histories():
    host = _Host(store=_Store(histories={}))
    assert host.latest_native_closes([P]) == ()


def test_latest_closes_only_for_requested_products():
    store = _Store(histories={(P, HOUR): [candle(3600)],
                              ("ETH-USD", HOUR): [
                                  candle(3600, product="ETH-USD")]})
    host = _Host(store=store)
    host._required_timeframes = {P: {HOUR}, "ETH-USD": {HOUR}}
    closes = host.latest_native_closes(["ETH-USD"])
    assert [c.product_id for c in closes] == ["ETH-USD"]


# --- native_close_snapshot ----------------------------------------------

def test_snapshot_rejects_naive_time():
    with pytest.raises(ValueError, match="timezone-aware"):
        _Host().native_close_snapshot([P], now=datetime(2026, 1, 1))


def test_snapshot_reads_the_last_closed_window_per_series():
    host = _Host(requirements={(P, HOUR): 5})
    host.native_close_snapshot([P], now=NOW)
    assert host.store.candle_at_calls == [(P, HOUR, LAST_HOUR_START)]


def test_snapshot_skips_unrequested_products_and_one_minute():
    host = _Host(requirements={
        (P, HOUR): 5, ("ETH-USD", HOUR): 5, (P, MIN): 5,
    })
    snap = host.native_close_snapshot([P], now=NOW)
    assert set(snap) == {(P, HOUR)}


def test_snapshot_value_is_the_stored_candle_or_none():
    stored = candle(39600)
    store = _Store(candles={(P, HOUR, LAST_HOUR_START): stored})
    host = _Host(store=store, requirements={(P, HOUR): 5})
    assert host.native_close_snapshot([P], now=NOW) == {(P, HOUR): stored}
    assert _Host(requirements={(P, HOUR): 5}).native_close_snapshot(
        [P], now=NOW) == {(P, HOUR): None}


def test_window_before_epoch_is_skipped():
    early = datetime(1970, 1, 1, 0, 30, tzinfo=timezone.utc)
    host = _Host(requirements={(P, HOUR): 5})
    assert host.native_close_snapshot([P], now=early) == {}


class _NoOffsetTz(tzinfo):
    """A tzinfo that claims to be aware but has no UTC offset."""

    def utcoffset(self, dt):
        return None

    def dst(self, dt):
        return None


def test_snapshot_rejects_tzinfo_without_an_offset():
    naive_looking = datetime(2026, 11, 30, 12, 0, tzinfo=_NoOffsetTz())
    with pytest.raises(ValueError, match="timezone-aware"):
        _Host().native_close_snapshot([P], now=naive_looking)


def test_window_starting_exactly_at_epoch_is_kept():
    # now 4000 s: last closed hour window is [0, 3600), start 0 is valid
    now = datetime.fromtimestamp(4000, tz=timezone.utc)
    host = _Host(requirements={(P, HOUR): 5})
    host.native_close_snapshot([P], now=now)
    assert host.store.candle_at_calls == [(P, HOUR, 0)]
