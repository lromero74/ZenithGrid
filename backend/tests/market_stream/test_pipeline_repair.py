"""Unit tests for StreamRepairIntrospectionMixin (money path: gap repair).

Mocks and a fake store only; no network.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.market_stream.models import ProductStreamState
from app.market_stream.pipeline_repair import StreamRepairIntrospectionMixin

K1 = ("BTC-USD", "ONE_MINUTE")
K5 = ("BTC-USD", "FIVE_MINUTE")
HOUR = ("ETH-USD", "ONE_HOUR")
MIN_S = 60
FIVE_S = 300


def candle(start, synthetic=False):
    return SimpleNamespace(start=start, _synthetic=synthetic)


class _Store:
    def __init__(self, histories=None, gaps=None, windows=None,
                 contig=None, health=None):
        self.histories = histories or {}
        self.gaps = gaps or {}
        self.windows = windows or {}
        self.contig = contig or {}
        self.health = health or {}

    def get_history(self, product_id, timeframe, limit=None, contiguous=False):
        hist = list(self.histories.get((product_id, timeframe), []))
        return hist[-limit:] if limit else hist

    def get_gap_bucket_starts(self, product_id, timeframe):
        return self.gaps.get((product_id, timeframe))

    def get_gap_bucket_window(self, product_id, timeframe):
        return self.windows.get((product_id, timeframe))

    def contiguous_count(self, product_id, timeframe, lookback):
        return self.contig.get((product_id, timeframe), lookback)

    def get_health(self, product_id, timeframe, **kwargs):
        default = ProductStreamState.HEALTHY
        return self.health.get((product_id, timeframe), default)


class _Host(StreamRepairIntrospectionMixin):
    def __init__(self, store, requirements=None):
        self.store = store
        self.builder = SimpleNamespace(allowed_lateness_seconds=0)
        self._requirements = requirements or {K1: 5, K5: 5}
        self._product_close_watermarks = {}
        self._reconnect_inherited_gap_buckets = {}
        self._restart_gap_buckets = {}
        self._restart_gap_capacity_exhausted = False


# --- fences and anchors ---------------------------------------------------

def test_fence_is_last_history_start():
    store = _Store(histories={K1: [candle(0), candle(60)]})
    fences = _Host(store).get_repair_fences({K1: 5})
    assert fences == {K1: 60}


def test_fence_is_none_without_history():
    assert _Host(_Store()).get_repair_fences({K1: 5}) == {K1: None}


def test_anchor_is_earliest_gap_bucket():
    store = _Store(gaps={K1: {180, 60, 120}})
    assert _Host(store).get_repair_gap_anchors({K1: 5}) == {K1: 60}


def test_no_gap_means_no_anchor():
    assert _Host(_Store()).get_repair_gap_anchors({K1: 5}) == {}


# --- gap buckets (inherited subtraction) ---------------------------------

def test_inherited_buckets_are_subtracted_from_gaps():
    store = _Store(gaps={K1: {60, 120}})
    host = _Host(store)
    host._reconnect_inherited_gap_buckets = {K1: {60}}
    assert host._repair_gap_buckets(K1) == {120}


def test_fully_inherited_gap_falls_back_to_full_set():
    store = _Store(gaps={K1: {60}})
    host = _Host(store)
    host._reconnect_inherited_gap_buckets = {K1: {60}}
    assert host._repair_gap_buckets(K1) == {60}


def test_empty_gap_record_returns_none():
    assert _Host(_Store(gaps={K1: set()}))._repair_gap_buckets(K1) is None


# --- gap windows -----------------------------------------------------------

def test_gap_window_spans_first_bucket_to_last_plus_interval():
    store = _Store(gaps={K5: {300, 600}})
    windows = _Host(store).get_repair_gap_windows({K5: 5})
    assert windows == {K5: (300, 600 + FIVE_S)}


def test_minute_gap_window_uses_one_minute_interval():
    store = _Store(gaps={K1: {60}})
    windows = _Host(store).get_repair_gap_windows({K1: 5})
    assert windows == {K1: (60, 60 + MIN_S)}


def test_mature_tail_fills_window_only_without_a_gap():
    starts = [-600, -300, 0, 300, 600]
    store = _Store(histories={K5: [candle(t) for t in starts]})
    host = _Host(store)
    host._product_close_watermarks = {"BTC-USD": datetime(
        1970, 1, 1, 2, 0, tzinfo=timezone.utc)}
    now = datetime(1970, 1, 1, 2, 30, tzinfo=timezone.utc)
    windows = host.get_repair_gap_windows({K5: 5}, now=now)
    assert windows[K5][0] == 900


def test_minute_keys_never_get_a_mature_tail():
    host = _Host(_Store())
    host._product_close_watermarks = {
        "BTC-USD": datetime(1970, 1, 1, tzinfo=timezone.utc),
    }
    now = datetime(1970, 1, 2, tzinfo=timezone.utc)
    assert host._mature_missing_candle_window(K1, now=now) is None


def test_mature_tail_needs_a_watermark():
    store = _Store(histories={K5: [candle(0)] * 5})
    now = datetime(1970, 1, 2, tzinfo=timezone.utc)
    assert _Host(store)._mature_missing_candle_window(K5, now=now) is None


def test_mature_tail_needs_a_now():
    store = _Store(histories={K5: [candle(0)] * 5})
    host = _Host(store)
    host._product_close_watermarks = {
        "BTC-USD": datetime(1970, 1, 1, tzinfo=timezone.utc),
    }
    assert host._mature_missing_candle_window(K5, now=None) is None


def test_mature_tail_needs_a_complete_history():
    store = _Store(histories={K5: [candle(0)] * 4})
    host = _Host(store)
    host._product_close_watermarks = {
        "BTC-USD": datetime(1970, 1, 2, tzinfo=timezone.utc),
    }
    now = datetime(1970, 1, 3, tzinfo=timezone.utc)
    assert host._mature_missing_candle_window(K5, now=now) is None


def test_mature_tail_is_none_when_nothing_is_missing():
    # watermark too early: mature_end == last start + interval, so no window
    store = _Store(histories={K5: [candle(0)] * 5})
    host = _Host(store)
    host._product_close_watermarks = {
        "BTC-USD": datetime(1970, 1, 1, tzinfo=timezone.utc),
    }
    now = datetime(1970, 1, 1, 0, 10, tzinfo=timezone.utc)
    assert host._mature_missing_candle_window(K5, now=now) is None


# --- restart prior candles -----------------------------------------------

def test_restart_prior_is_the_candle_just_before_the_gap():
    store = _Store(
        histories={K1: [candle(0), candle(60), candle(120)]},
        windows={K1: (180, 240)},
    )
    store.gaps = {K1: {180}}
    host = _Host(store)
    host._restart_gap_buckets = {K1: {180}}
    prior = host.get_restart_repair_prior_candles([K1])
    assert prior[K1].start == 120


def test_synthetic_prior_is_never_a_seed():
    store = _Store(
        histories={K1: [candle(120, synthetic=True)]},
        windows={K1: (180, 240)},
    )
    store.gaps = {K1: {180}}
    host = _Host(store)
    host._restart_gap_buckets = {K1: {180}}
    assert host.get_restart_repair_prior_candles([K1]) == {}


def test_only_one_minute_keys_get_restart_seeds():
    store = _Store(histories={K5: [candle(0)]}, windows={K5: (300, 600)})
    host = _Host(store)
    host._restart_gap_buckets = {K5: set()}
    store.gaps = {K5: {300}}
    assert host.get_restart_repair_prior_candles([K5]) == {}


def test_no_restart_window_means_no_seed():
    store = _Store(histories={K1: [candle(60)]})
    host = _Host(store)
    host._restart_gap_buckets = {K1: set()}
    store.gaps = {K1: {120}}
    assert host.get_restart_repair_prior_candles([K1]) == {}


# --- requirement and gap selectors ------------------------------------

def test_short_history_key_needs_repair():
    store = _Store(contig={K1: 3})
    reqs = _Host(store).get_repair_requirements()
    assert K1 in reqs


def test_healthy_complete_key_needs_no_repair():
    reqs = _Host(_Store()).get_repair_requirements()
    assert reqs == {}


@pytest.mark.parametrize(
    "state", [ProductStreamState.GAP, ProductStreamState.WARMING]
)
def test_degraded_states_need_repair(state):
    store = _Store(health={K1: state})
    assert K1 in _Host(store).get_repair_requirements()


def test_restart_gaps_empty_when_capacity_exhausted():
    host = _Host(_Store())
    host._restart_gap_capacity_exhausted = True
    host._restart_gap_buckets = {K1: {60}}
    assert host.get_gap_requirements(restart_only=True) == {}


def test_restart_gap_included_only_when_subset_of_restart_buckets():
    store = _Store(gaps={K1: {60}, K5: {300, 600}})
    host = _Host(store)
    host._restart_gap_buckets = {K1: {60, 120}, K5: {300}}
    assert host.get_gap_requirements(restart_only=True) == {K1: 5}


def test_gap_requirements_are_gap_health_keys():
    store = _Store(health={
        K1: ProductStreamState.GAP, K5: ProductStreamState.HEALTHY,
    })
    assert _Host(store).get_gap_requirements() == {K1: 5}


def test_warming_excludes_gap_keys_and_full_history():
    store = _Store(
        contig={K1: 2, K5: 2},
        health={K1: ProductStreamState.GAP},
    )
    assert _Host(store).get_warming_requirements() == {K5: 5}


# --- survivor-driven additions (mutation check) ---------------------------

from app.market_stream.close_finalizer import (  # noqa: E402
    CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS as GRACE,
)


def _mature_host(lateness, watermark_ts, histories):
    store = _Store(histories={K5: [candle(t) for t in histories]})
    host = _Host(store)
    host.builder = SimpleNamespace(allowed_lateness_seconds=lateness)
    host._product_close_watermarks = {
        "BTC-USD": datetime.fromtimestamp(watermark_ts, tz=timezone.utc),
    }
    return host


def test_mature_end_subtracts_grace_and_lateness_from_now():
    # watermark far in the future, so the clock term decides
    now_ts = 10_000_000
    host = _mature_host(120, 99_999_999, [0, 300, 600, 900, 1200])
    now = datetime.fromtimestamp(now_ts, tz=timezone.utc)
    window = host._mature_missing_candle_window(K5, now=now)
    expected_clock = now_ts - GRACE - 120
    expected_end = int(expected_clock // FIVE_S) * FIVE_S
    assert window == (1500, expected_end)


def test_mature_end_is_capped_by_watermark():
    now_ts = 10_000_000
    host = _mature_host(0, 1_500 + FIVE_S * 3, [0, 300, 600, 900, 1200])
    now = datetime.fromtimestamp(now_ts, tz=timezone.utc)
    window = host._mature_missing_candle_window(K5, now=now)
    assert window == (1500, 1500 + FIVE_S * 3)


def test_missing_start_equal_to_mature_end_is_no_window():
    # watermark puts mature_end exactly at the first missing bucket
    host = _mature_host(0, 1_500, [0, 300, 600, 900, 1200])
    now = datetime.fromtimestamp(10_000_000, tz=timezone.utc)
    assert host._mature_missing_candle_window(K5, now=now) is None


class _HealthRecorder(_Store):
    def __init__(self):
        super().__init__()
        self.stale_after = []

    def get_health(self, product_id, timeframe, **kwargs):
        self.stale_after.append(kwargs.get("stale_after_seconds"))
        return ProductStreamState.HEALTHY


def test_stale_threshold_is_twice_interval_plus_lateness():
    store = _HealthRecorder()
    host = _Host(store, requirements={HOUR: 5})
    host.builder = SimpleNamespace(allowed_lateness_seconds=120)
    now = datetime.fromtimestamp(10_000_000, tz=timezone.utc)
    host.get_repair_requirements(now=now)
    assert store.stale_after == [2 * 3600 + 120]


def test_stale_threshold_has_a_300_second_floor():
    store = _HealthRecorder()
    host = _Host(store, requirements={K5: 5})
    host.builder = SimpleNamespace(allowed_lateness_seconds=0)
    now = datetime.fromtimestamp(10_000_000, tz=timezone.utc)
    host.get_repair_requirements(now=now)
    assert store.stale_after == [max(300, 2 * FIVE_S)]


def test_full_history_at_exact_lookback_is_not_warming():
    store = _Store(contig={K5: 5})
    assert _Host(store).get_warming_requirements() == {}
