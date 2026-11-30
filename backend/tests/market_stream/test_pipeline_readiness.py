"""Unit tests for StreamPipelineReadinessMixin (money path: candle readiness).

Mocks only: a fake store and host attributes, no network.
"""

import asyncio
import pytest

from app.market_stream.models import ProductStreamState
from app.market_stream.pipeline_readiness import StreamPipelineReadinessMixin

K1 = ("BTC-USD", "ONE_MINUTE")
K2 = ("ETH-USD", "ONE_HOUR")


class _Store:
    def __init__(self, health=None, gaps=None, contiguous=None):
        self._health = health or {}
        self._gaps = gaps or {}
        self._contig = contiguous or {}

    def get_health(self, product_id, timeframe,
                   include_parity_quarantine=True):
        default = ProductStreamState.HEALTHY
        return self._health.get((product_id, timeframe), default)

    def get_gap_bucket_starts(self, product_id, timeframe):
        return self._gaps.get((product_id, timeframe))

    def contiguous_count(self, product_id, timeframe, lookback):
        return self._contig.get((product_id, timeframe), lookback)


class _Pipe(StreamPipelineReadinessMixin):
    def __init__(self, store, requirements=None, gap_reqs=(), warm_reqs=()):
        self.store = store
        self._mutation_lock = asyncio.Lock()
        self._requirements = requirements or {K1: 5, K2: 5}
        self._reconnect_inherited_gap_buckets = {}
        self._restart_quarantined_buckets = set()
        self._restart_gap_buckets = {}
        self._gap_reqs = set(gap_reqs)
        self._warm_reqs = set(warm_reqs)

    def get_gap_requirements(self, restart_only=False):
        return set(self._gap_reqs)

    def get_warming_requirements(self):
        return set(self._warm_reqs)


def run(coro):
    return asyncio.run(coro)


# --- input validation ---------------------------------------------------

@pytest.mark.parametrize("bad", [
    {("NOPE-USD", "ONE_MINUTE"): 5},  # not subscribed
    {K1: 0},                              # zero lookback
    {K1: -1},                             # negative lookback
    {K1: True},                           # bool is not a lookback
    {K1: 2.5},                            # float is not a lookback
])
def test_invalid_requirements_are_rejected(bad):
    p = _Pipe(_Store())
    with pytest.raises(ValueError, match="subscribed positive lookbacks"):
        run(p.get_acceptance_state_for(bad))


def test_restart_state_rejects_invalid_requirements():
    p = _Pipe(_Store())
    with pytest.raises(ValueError):
        run(p.get_restart_quarantine_state_for({K1: 0}))


def test_baseline_rejects_invalid_requirements():
    p = _Pipe(_Store())
    with pytest.raises(ValueError):
        run(p.get_initial_evidence_gap_baseline_for({K1: True}))


# --- gaps ----------------------------------------------------------------

def test_gap_health_without_inheritance_is_current():
    store = _Store(health={K1: ProductStreamState.GAP}, gaps={K1: {1, 2}})
    p = _Pipe(store)
    gaps, _, _ = run(p.get_acceptance_state_for({K1: 5}))
    assert gaps == {K1}


def test_healthy_stream_is_not_a_gap_with_bucket_record():
    store = _Store(health={K1: ProductStreamState.HEALTHY}, gaps={K1: {1}})
    gaps, _, _ = run(_Pipe(store).get_acceptance_state_for({K1: 5}))
    assert gaps == set()


def test_gap_inherited_from_reconnect_is_not_current():
    store = _Store(health={K1: ProductStreamState.GAP}, gaps={K1: {1, 2}})
    p = _Pipe(store)
    p._reconnect_inherited_gap_buckets = {K1: {1, 2}}
    gaps, _, _ = run(p.get_acceptance_state_for({K1: 5}))
    assert gaps == set()


def test_partly_inherited_gap_is_still_current():
    store = _Store(health={K1: ProductStreamState.GAP}, gaps={K1: {1, 2, 3}})
    p = _Pipe(store)
    p._reconnect_inherited_gap_buckets = {K1: {1, 2}}
    gaps, _, _ = run(p.get_acceptance_state_for({K1: 5}))
    assert gaps == {K1}


def test_gap_with_no_bucket_record_counts_as_current():
    store = _Store(health={K1: ProductStreamState.GAP}, gaps={K1: None})
    gaps, _, _ = run(_Pipe(store).get_acceptance_state_for({K1: 5}))
    assert gaps == {K1}


# --- warm-up -------------------------------------------------------------

def test_short_history_is_warming():
    store = _Store(contiguous={K1: 4})
    _, warming, _ = run(_Pipe(store).get_acceptance_state_for({K1: 5}))
    assert warming == {K1}


def test_exactly_enough_history_is_not_warming():
    store = _Store(contiguous={K1: 5})
    _, warming, _ = run(_Pipe(store).get_acceptance_state_for({K1: 5}))
    assert warming == set()


def test_current_gap_is_not_also_warming():
    store = _Store(health={K1: ProductStreamState.GAP}, contiguous={K1: 0},
                   gaps={K1: {1}})
    gaps, warming, _ = run(_Pipe(store).get_acceptance_state_for({K1: 5}))
    assert gaps == {K1} and warming == set()


# --- restart recovery ----------------------------------------------------

def test_restart_buckets_are_reported_for_required_keys_only():
    p = _Pipe(_Store())
    p._restart_gap_buckets = {K1: {7}, K2: {9}}
    buckets, _ = run(p.get_restart_quarantine_state_for({K1: 5}))
    assert buckets == {K1: frozenset({7})}


def test_quarantine_pending_for_required_product():
    p = _Pipe(_Store())
    p._restart_quarantined_buckets = {("BTC-USD", 60)}
    _, pending = run(p.get_restart_quarantine_state_for({K1: 5}))
    assert pending is True


def test_quarantine_for_other_product_is_not_pending():
    p = _Pipe(_Store())
    p._restart_quarantined_buckets = {("SOL-USD", 60)}
    _, pending = run(p.get_restart_quarantine_state_for({K1: 5}))
    assert pending is False


def test_minute_ending_on_hour_maps_to_that_hour():
    p = _Pipe(_Store())
    # minute bucket 3540 ends at 3600, so it belongs to the hour starting 0
    p._restart_quarantined_buckets = {("ETH-USD", 3540)}
    buckets, _ = run(p.get_restart_quarantine_state_for({K2: 5}))
    assert buckets == {K2: frozenset({0})}


def test_quarantined_minute_off_hour_is_not_attributed():
    p = _Pipe(_Store())
    p._restart_quarantined_buckets = {("ETH-USD", 3660)}
    buckets, _ = run(p.get_restart_quarantine_state_for({K2: 5}))
    assert buckets == {}


def test_one_minute_quarantine_is_not_realigned():
    p = _Pipe(_Store())
    p._restart_quarantined_buckets = {("BTC-USD", 3660)}
    buckets, _ = run(p.get_restart_quarantine_state_for({K1: 5}))
    assert buckets == {K1: frozenset({3660})}


# --- initial evidence baseline ------------------------------------------

def test_baseline_returns_only_gap_health_keys():
    store = _Store(health={K1: ProductStreamState.GAP,
                           K2: ProductStreamState.HEALTHY})
    req = {K1: 5, K2: 5}
    baseline = run(_Pipe(store).get_initial_evidence_gap_baseline_for(req))
    assert baseline == {K1}


def test_baseline_empty_when_all_healthy():
    req = {K1: 5}
    baseline = run(_Pipe(_Store()).get_initial_evidence_gap_baseline_for(req))
    assert baseline == set()


# --- survivor-driven additions (mutation check) ---------------------------

def test_unscoped_state_reports_gap_with_no_bucket_record():
    store = _Store(gaps={K1: None})
    p = _Pipe(store, gap_reqs={K1})
    gaps, _, _ = run(p.get_acceptance_state())
    assert gaps == {K1}


def test_unscoped_state_clears_gap_fully_inherited_from_reconnect():
    store = _Store(gaps={K1: {1, 2}})
    p = _Pipe(store, gap_reqs={K1})
    p._reconnect_inherited_gap_buckets = {K1: {1, 2}}
    gaps, _, _ = run(p.get_acceptance_state())
    assert gaps == set()


def test_unscoped_state_keeps_gap_with_uninherited_bucket():
    store = _Store(gaps={K1: {1, 2, 3}})
    p = _Pipe(store, gap_reqs={K1})
    p._reconnect_inherited_gap_buckets = {K1: {1, 2}}
    gaps, _, _ = run(p.get_acceptance_state())
    assert gaps == {K1}


def test_unscoped_restart_buckets_report_only_recorded_keys():
    store = _Store(gaps={K1: {7}, K2: None})
    p = _Pipe(store, gap_reqs={K1, K2})
    _, _, (restart, _) = run(p.get_acceptance_state())
    assert restart == {K1: {7}}


def test_scoped_restart_skips_keys_outside_requirements():
    store = _Store(gaps={K1: {7}, K2: {9}})
    p = _Pipe(store, gap_reqs={K1, K2})
    _, _, (restart, _) = run(p.get_acceptance_state_for({K1: 5}))
    assert restart == {K1: {7}}


def test_scoped_restart_skips_keys_without_bucket_record():
    store = _Store(gaps={K1: None})
    p = _Pipe(store, gap_reqs={K1})
    _, _, (restart, _) = run(p.get_acceptance_state_for({K1: 5}))
    assert restart == {}


def test_scoped_quarantine_ignores_other_products():
    p = _Pipe(_Store())
    p._restart_quarantined_buckets = {("SOL-USD", 60)}
    _, _, (_, pending) = run(p.get_acceptance_state_for({K1: 5}))
    assert pending is False


def test_scoped_quarantine_pending_for_required_product():
    p = _Pipe(_Store())
    p._restart_quarantined_buckets = {("BTC-USD", 60)}
    _, _, (_, pending) = run(p.get_acceptance_state_for({K1: 5}))
    assert pending is True


def test_baseline_rejects_zero_lookback():
    p = _Pipe(_Store())
    with pytest.raises(ValueError, match="subscribed positive lookbacks"):
        run(p.get_initial_evidence_gap_baseline_for({K1: 0}))
