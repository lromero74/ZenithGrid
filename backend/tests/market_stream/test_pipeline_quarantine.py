"""Unit tests for pipeline quarantine bookkeeping (money path: bad candles).

Pure container tests plus a fake host for the mixin. No network.
"""

import asyncio
from datetime import datetime, timezone

import pytest

from app.market_stream.pipeline_quarantine import (
    QuarantinedBuckets,
    StreamQuarantineMixin,
)

M0 = 0
M1 = 60
M2 = 120


# --- QuarantinedBuckets: container -----------------------------------------

def test_empty_container_is_falsy_and_zero_length():
    q = QuarantinedBuckets()
    assert len(q) == 0 and not q


def test_update_counts_distinct_pairs_once():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0), ("BTC-USD", M0), ("ETH-USD", M0)])
    assert len(q) == 2
    assert ("BTC-USD", M0) in q and ("ETH-USD", M0) in q


def test_membership_is_exact_on_product_and_start():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M1)])
    assert ("BTC-USD", M0) not in q
    assert ("ETH-USD", M1) not in q


def test_iteration_yields_every_pair():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0), ("ETH-USD", M1)])
    assert set(q) == {("BTC-USD", M0), ("ETH-USD", M1)}


def test_remove_products_drops_only_those_products():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0), ("ETH-USD", M0), ("ETH-USD", M1)])
    q.remove_products(["ETH-USD"])
    assert set(q) == {("BTC-USD", M0)}
    assert len(q) == 1


def test_remove_products_empty_is_noop():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0)])
    q.remove_products([])
    assert len(q) == 1


def test_removing_last_product_at_a_start_deletes_the_start():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0)])
    q.remove_products(["BTC-USD"])
    assert len(q) == 0 and not q
    assert ("BTC-USD", M0) not in q


# --- QuarantinedBuckets: expiry ---------------------------------------------

NOW_LATE = datetime.fromtimestamp(10**6, tz=timezone.utc)
NOW_EARLY = datetime.fromtimestamp(1_000, tz=timezone.utc)


def _deadline(start):
    return float(start) + 100.0  # final close is 100 s after bucket start


def test_expiry_happens_when_now_reaches_the_deadline():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0)])
    # deadline is 100; the sweep keeps entries only while deadline > now
    assert q.pop_expired({"BTC-USD"}, _deadline, 100.0) == {("BTC-USD", M0)}


def test_not_yet_expired_stays_quarantined():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0)])
    assert q.pop_expired({"BTC-USD"}, _deadline, 99.0) == set()
    assert ("BTC-USD", M0) in q


def test_expired_bucket_for_unpermitted_product_stays():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0), ("ETH-USD", M0)])
    expired = q.pop_expired({"BTC-USD"}, _deadline, 500.0)
    assert expired == {("BTC-USD", M0)}
    assert ("ETH-USD", M0) in q
    assert len(q) == 1


def test_expiry_removes_and_reports_pairs():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0), ("BTC-USD", M1)])
    expired = q.pop_expired({"BTC-USD"}, _deadline, 1_000.0)
    assert expired == {("BTC-USD", M0), ("BTC-USD", M1)}
    assert len(q) == 0


def test_later_bucket_not_yet_due_survives_earlier_expiry():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0), ("BTC-USD", M2)])
    # deadline(0)=100 has passed at now=150; deadline(120)=220 has not
    expired = q.pop_expired({"BTC-USD"}, _deadline, 150.0)
    assert expired == {("BTC-USD", M0)}
    assert ("BTC-USD", M2) in q


def test_empty_permitted_set_expires_nothing():
    q = QuarantinedBuckets()
    q.update([("BTC-USD", M0)])
    assert q.pop_expired(set(), _deadline, 1_000.0) == set()
    assert len(q) == 1


# --- mixin host ---------------------------------------------------------

class _Store:
    def __init__(self, gaps=None):
        self.gaps = gaps or {}
        self.marked = []

    def get_gap_bucket_starts(self, product_id, timeframe):
        return self.gaps.get((product_id, timeframe))

    def mark_gap(self, product_id, timeframe, *, bucket_start):
        self.marked.append((product_id, timeframe, bucket_start))


class _Builder:
    def __init__(self):
        self.quarantined_open = []
        self.quarantine_calls = []

    def final_close_deadline(self, bucket_start):
        return float(bucket_start) + 100.0

    def quarantine_open(self, products):
        return set(self.quarantined_open)

    def quarantine_buckets(self, requested):
        self.quarantine_calls.append(frozenset(requested))
        return set(requested)


class _Host(StreamQuarantineMixin):
    def __init__(self, store=None, requirements=None):
        self.store = store or _Store()
        self.builder = _Builder()
        self._mutation_lock = asyncio.Lock()
        self._requirements = requirements or {("BTC-USD", "ONE_MINUTE"): 5}
        self._quarantined_buckets = QuarantinedBuckets()
        self._restart_quarantined_buckets = set()
        self._reconnect_quarantined_buckets = set()
        self._reconnect_live_gap_buckets = {}
        self._reconnect_inherited_gap_buckets = {}
        self._required_timeframes = {"BTC-USD": {"ONE_MINUTE"}}
        self._restart_gap_buckets = {}
        self._restart_gap_capacity_exhausted = False
        self._settled_restart_gap_buckets = set()
        self.begun = []

    async def begin_observation(self, products, *, observed_at):
        self.begun.append((tuple(products), observed_at))


def run(coro):
    return asyncio.run(coro)


# --- quarantine_buckets validation and bookkeeping ----------------------

@pytest.mark.parametrize("bad", [("", M0), ("BTC-USD", -60), ("BTC-USD", 61)])
def test_invalid_bucket_is_rejected(bad):
    with pytest.raises(ValueError, match="minute-aligned"):
        run(_Host().quarantine_buckets([bad]))


def test_valid_buckets_are_recorded_and_counted():
    host = _Host()
    count = run(host.quarantine_buckets([("BTC-USD", M0), ("BTC-USD", M1)]))
    assert count == 2
    assert ("BTC-USD", M0) in host._quarantined_buckets


def test_restart_flag_records_restart_quarantine():
    host = _Host()
    run(host.quarantine_buckets([("BTC-USD", M0)], restart=True))
    assert ("BTC-USD", M0) in host._restart_quarantined_buckets


def test_plain_quarantine_is_not_a_restart_quarantine():
    host = _Host()
    run(host.quarantine_buckets([("BTC-USD", M0)]))
    assert host._restart_quarantined_buckets == set()


# --- expiry marks gaps with the affected timeframe start ---------------

def test_expiry_marks_the_minute_gap_itself():
    host = _Host()
    host._quarantined_buckets.update([("BTC-USD", M0)])
    host._expire_quarantined_buckets(["BTC-USD"], NOW_EARLY)
    assert host.store.marked == [("BTC-USD", "ONE_MINUTE", M0)]
    assert len(host._quarantined_buckets) == 0


def test_expiry_maps_a_minute_into_the_hour_it_closes():
    # minute start 3540 ends at 3600, so it belongs to the hour starting 0
    host = _Host(requirements={("BTC-USD", "ONE_HOUR"): 5})
    host._required_timeframes = {"BTC-USD": {"ONE_HOUR"}}
    host._quarantined_buckets.update([("BTC-USD", 3540)])
    host._expire_quarantined_buckets(["BTC-USD"], NOW_LATE)
    assert host.store.marked == [("BTC-USD", "ONE_HOUR", 0)]


def test_minute_not_closing_an_hour_is_not_marked_for_it():
    host = _Host()
    host._required_timeframes = {"BTC-USD": {"ONE_HOUR"}}
    host._quarantined_buckets.update([("BTC-USD", 3660)])
    host._expire_quarantined_buckets(["BTC-USD"], NOW_LATE)
    assert host.store.marked == []


def test_restart_bucket_is_recorded_as_restart_gap_on_expiry():
    host = _Host()
    host._quarantined_buckets.update([("BTC-USD", M0)])
    host._restart_quarantined_buckets = {("BTC-USD", M0)}
    host._expire_quarantined_buckets(["BTC-USD"], NOW_LATE)
    assert host._restart_gap_buckets == {("BTC-USD", "ONE_MINUTE"): {M0}}
    assert host._restart_quarantined_buckets == set()


def test_restart_gap_capacity_exhaustion_drops_recording():
    host = _Host()
    host._restart_gap_capacity_exhausted = True
    host._record_restart_gap_bucket(("BTC-USD", "ONE_MINUTE"), M0)
    assert host._restart_gap_buckets == {}


def test_settled_restart_gap_is_not_re_recorded():
    host = _Host()
    host._settled_restart_gap_buckets = {("BTC-USD", "ONE_MINUTE", M0)}
    host._record_restart_gap_bucket(("BTC-USD", "ONE_MINUTE"), M0)
    assert host._restart_gap_buckets == {}


def test_reconnect_bucket_adds_live_gap_on_expiry():
    host = _Host()
    host._quarantined_buckets.update([("BTC-USD", M0)])
    host._reconnect_quarantined_buckets = {("BTC-USD", M0)}
    host._expire_quarantined_buckets(["BTC-USD"], NOW_LATE)
    assert host._reconnect_live_gap_buckets == {
        ("BTC-USD", "ONE_MINUTE"): {M0},
    }
    assert host._reconnect_quarantined_buckets == set()


# --- quarantine_products ------------------------------------------------

def test_quarantine_products_drops_open_candles_for_products():
    host = _Host()
    host.builder.quarantined_open = [("BTC-USD", M0)]
    observed = datetime.fromtimestamp(1_000, tz=timezone.utc)
    dropped = run(host.quarantine_products(["BTC-USD"], observed_at=observed))
    assert dropped == 1
    assert ("BTC-USD", M0) in host._quarantined_buckets
    assert host.begun == [(("BTC-USD",), observed)]


def test_reconnect_recovery_inherits_only_unseen_gap_buckets():
    store = _Store(gaps={("BTC-USD", "ONE_MINUTE"): {M0, M1}})
    host = _Host(store=store)
    host._reconnect_live_gap_buckets = {("BTC-USD", "ONE_MINUTE"): {M1}}
    run(host.quarantine_products(
        ["BTC-USD"], observed_at=NOW_EARLY,
        reconnect_recovery=True,
    ))
    assert host._reconnect_inherited_gap_buckets == {
        ("BTC-USD", "ONE_MINUTE"): {M0},
    }
    # observed at 1000 s, so the reconnect bucket is the minute start 960
    assert host._reconnect_quarantined_buckets == {("BTC-USD", 960)}


def test_non_reconnect_recovery_inherits_nothing():
    store = _Store(gaps={("BTC-USD", "ONE_MINUTE"): {M0}})
    host = _Host(store=store)
    run(host.quarantine_products(
        ["BTC-USD"], observed_at=NOW_EARLY,
    ))
    assert host._reconnect_inherited_gap_buckets == {}
    assert host._reconnect_quarantined_buckets == set()


# --- aligned affected_start values (T-test-gaps-5 NO-GO follow-up) ---------

# last minute of the hour starting 14400
HOUR_LAST_MINUTE = 3600 * 5 - 60
HOUR_START = 3600 * 4                   # 14400
# last minute of the quarter starting 1800
QUARTER_LAST_MINUTE = 2700 - 60
QUARTER_START = 1800


def _expire_with(host, timeframe, bucket_start):
    host._required_timeframes = {"BTC-USD": {timeframe}}
    host._quarantined_buckets.update([("BTC-USD", bucket_start)])
    host._expire_quarantined_buckets(["BTC-USD"], NOW_LATE)


def test_hour_mark_uses_exact_aligned_integer_start():
    host = _Host()
    _expire_with(host, "ONE_HOUR", HOUR_LAST_MINUTE)
    assert host.store.marked == [("BTC-USD", "ONE_HOUR", HOUR_START)]
    (_, _, value), = host.store.marked
    assert type(value) is int and value == HOUR_START


def test_quarter_hour_mark_uses_exact_aligned_integer_start():
    host = _Host()
    _expire_with(host, "FIFTEEN_MINUTE", QUARTER_LAST_MINUTE)
    assert host.store.marked == [("BTC-USD", "FIFTEEN_MINUTE", QUARTER_START)]
    (_, _, value), = host.store.marked
    assert type(value) is int and value == QUARTER_START


def test_minute_mark_keeps_the_bucket_start_unchanged():
    host = _Host()
    _expire_with(host, "ONE_MINUTE", HOUR_LAST_MINUTE)
    assert host.store.marked == [("BTC-USD", "ONE_MINUTE", HOUR_LAST_MINUTE)]


def test_reconnect_live_gap_uses_the_same_aligned_hour_start():
    host = _Host()
    host._required_timeframes = {"BTC-USD": {"ONE_HOUR"}}
    host._quarantined_buckets.update([("BTC-USD", HOUR_LAST_MINUTE)])
    host._reconnect_quarantined_buckets = {("BTC-USD", HOUR_LAST_MINUTE)}
    host._expire_quarantined_buckets(["BTC-USD"], NOW_LATE)
    assert host._reconnect_live_gap_buckets == {
        ("BTC-USD", "ONE_HOUR"): {HOUR_START},
    }


def test_restart_gap_bookkeeping_uses_the_same_aligned_hour_start():
    host = _Host()
    host._required_timeframes = {"BTC-USD": {"ONE_HOUR"}}
    host._quarantined_buckets.update([("BTC-USD", HOUR_LAST_MINUTE)])
    host._restart_quarantined_buckets = {("BTC-USD", HOUR_LAST_MINUTE)}
    host._expire_quarantined_buckets(["BTC-USD"], NOW_LATE)
    assert host._restart_gap_buckets == {("BTC-USD", "ONE_HOUR"): {HOUR_START}}


def test_restart_gap_bookkeeping_uses_the_aligned_quarter_start():
    host = _Host()
    host._required_timeframes = {"BTC-USD": {"FIFTEEN_MINUTE"}}
    host._quarantined_buckets.update([("BTC-USD", QUARTER_LAST_MINUTE)])
    host._restart_quarantined_buckets = {("BTC-USD", QUARTER_LAST_MINUTE)}
    host._expire_quarantined_buckets(["BTC-USD"], NOW_LATE)
    assert host._restart_gap_buckets == {
        ("BTC-USD", "FIFTEEN_MINUTE"): {QUARTER_START},
    }
