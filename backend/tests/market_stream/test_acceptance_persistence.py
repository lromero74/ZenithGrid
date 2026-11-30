"""Unit tests for the acceptance persistence mixin (money path: gate).

Fake redis and stubbed state helpers: restore_snapshot's decision logic and
_restore_counters' validation are exercised directly. No network.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.market_stream.acceptance_persistence import (
    StreamAcceptancePersistenceMixin,
)
from app.market_stream.acceptance_support import (
    ACCEPTANCE_REDIS_KEY,
    ACCEPTANCE_SCHEMA_VERSION,
    serialize_series,
)

K1 = ("BTC-USD", "ONE_MINUTE")
K2 = ("ETH-USD", "ONE_HOUR")
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


class _Redis:
    def __init__(self, raw=None):
        self.raw = raw
        self.set_calls = []

    async def get(self, key):
        assert key == ACCEPTANCE_REDIS_KEY
        return self.raw

    async def set(self, key, value, ex):
        self.set_calls.append((key, value, ex))


class _Host(StreamAcceptancePersistenceMixin):
    def __init__(self):
        self.restart_restore_max_age_seconds = 300
        self.configured = []
        self.restored = []
        self._restart_recovery_pending = False
        self._next_bucket = {}
        self._one_minute_products = ("BTC-USD",)
        self._snapshot = {"series": [], "version": ACCEPTANCE_SCHEMA_VERSION}
        self._pending_latency = {}
        self._gap_started_at = {}
        self._active_repair_sla_breaches = set()
        self._restart_recovery_gap_series = set()
        self._restart_recovery_seen_buckets = set()
        self._restart_boundary_buckets = set()
        self._initial_evidence_restart_bucket_ids = set()
        self._restart_gap_capture_pending = False
        self._restart_capture_next_bucket = True
        self._capture_initial_evidence_restart_gaps = True
        self._accrual_resumed_at = None
        self._last_observed_at = None
        self._last_trade_at = None

    def snapshot(self, now=None):
        return dict(self._snapshot)

    def configure_series(self, requirements, *, started_at, reset_reason):
        self.configured.append((reset_reason, started_at))

    def _retained_snapshot_payload(self, payload, *, checked_at):
        return payload

    def _restore_state(self, payload, *, checked_at, last_observed_at):
        self.restored.append((payload, last_observed_at))


def run(coro):
    return asyncio.run(coro)


def _payload(observed_at, *, version=ACCEPTANCE_SCHEMA_VERSION,
             series=None):
    return json.dumps({
        "version": version,
        "series": series if series is not None else [serialize_series(K1)],
        "last_observed_at": observed_at.isoformat(),
    })


# --- publish -------------------------------------------------------------

def test_publish_rejects_non_positive_ttl():
    host = _Host()
    with pytest.raises(ValueError, match="TTL must be positive"):
        run(host.publish(_Redis(), ttl_seconds=0))


def test_publish_writes_snapshot_with_ttl():
    host = _Host()
    redis = _Redis()
    run(host.publish(redis, ttl_seconds=90, now=NOW))
    key, value, ex = redis.set_calls[0]
    assert key == ACCEPTANCE_REDIS_KEY and ex == 90
    assert json.loads(value)["version"] == ACCEPTANCE_SCHEMA_VERSION


# --- restore decision branches -------------------------------------------

def test_missing_snapshot_resets_with_snapshot_missing():
    host = _Host()
    ok = run(host.restore_snapshot(_Redis(None), {K1: 5}, now=NOW))
    assert ok is False
    assert host.configured == [("snapshot_missing", NOW)]


def test_incompatible_version_resets():
    host = _Host()
    raw = _payload(NOW, version=ACCEPTANCE_SCHEMA_VERSION + 1)
    ok = run(host.restore_snapshot(_Redis(raw), {K1: 5}, now=NOW))
    assert ok is False
    assert host.configured[-1][0] == "snapshot_incompatible"


def test_non_list_series_resets_as_incompatible():
    host = _Host()
    raw = json.dumps({"version": ACCEPTANCE_SCHEMA_VERSION, "series": "x",
                      "last_observed_at": NOW.isoformat()})
    run(host.restore_snapshot(_Redis(raw), {K1: 5}, now=NOW))
    assert host.configured[-1][0] == "snapshot_incompatible"


def test_no_overlapping_series_resets_as_incompatible():
    host = _Host()
    raw = _payload(NOW, series=[serialize_series(K2)])
    run(host.restore_snapshot(_Redis(raw), {K1: 5}, now=NOW))
    assert host.configured[-1][0] == "snapshot_incompatible"


def test_overlap_of_one_series_is_enough_to_consider_restoring():
    host = _Host()
    raw = _payload(NOW, series=[serialize_series(K1), serialize_series(K2)])
    ok = run(host.restore_snapshot(_Redis(raw), {K1: 5}, now=NOW))
    assert ok is True


def test_snapshot_older_than_max_age_is_stale():
    host = _Host()
    old = NOW - timedelta(seconds=301)
    run(host.restore_snapshot(_Redis(_payload(old)), {K1: 5}, now=NOW))
    assert host.configured[-1][0] == "snapshot_stale"


def test_snapshot_exactly_at_max_age_is_restored():
    host = _Host()
    edge = NOW - timedelta(seconds=300)
    ok = run(host.restore_snapshot(_Redis(_payload(edge)), {K1: 5}, now=NOW))
    assert ok is True


def test_snapshot_from_the_future_is_stale():
    host = _Host()
    future = NOW + timedelta(seconds=1)
    run(host.restore_snapshot(_Redis(_payload(future)), {K1: 5}, now=NOW))
    assert host.configured[-1][0] == "snapshot_stale"


def test_restored_path_resets_runtime_and_arms_recovery():
    host = _Host()
    host._next_bucket = {"BTC-USD": 0}
    ok = run(host.restore_snapshot(_Redis(_payload(NOW)), {K1: 5}, now=NOW))
    assert ok is True
    assert host.configured[-1][0] == "restart_restore_prepare"
    assert len(host.restored) == 1
    assert host._restart_recovery_pending is True


def test_restored_path_starts_bucket_at_first_full_bucket_or_later():
    host = _Host()
    host._next_bucket = {"BTC-USD": 0}
    run(host.restore_snapshot(_Redis(_payload(NOW)), {K1: 5}, now=NOW))
    assert host._next_bucket["BTC-USD"] > 0


# --- counter validation --------------------------------------------------

COUNTER_FIELDS = (
    "expected_closes", "emitted_closes", "missing_closes",
    "on_time_closes",
    "early_closes", "dropped_pending_closes", "repair_sla_breach_count",
    "repaired_gap_count", "restart_recovery_count", "reconnect_recovery_count",
)


def _counters(**over):
    base = {f: 0 for f in COUNTER_FIELDS}
    base.update({
        "expected_closes": 10, "emitted_closes": 10, "missing_closes": 0,
        "on_time_closes": 6, "early_closes": 2,
    })
    base.update(over)
    base["product_expected_closes"] = {"BTC-USD": 10}
    base["product_canonical_finalized_closes"] = {"BTC-USD": 0}
    return base


class _CounterHost(_Host):
    pass


def _restore_counters(payload):
    host = _CounterHost()
    host._restore_counters(payload)
    return host


def test_valid_counters_are_restored():
    host = _restore_counters(_counters())
    assert host._expected_closes == 10
    assert host._product_expected_closes == {"BTC-USD": 10}


@pytest.mark.parametrize("field", COUNTER_FIELDS)
def test_negative_counter_is_rejected(field):
    with pytest.raises(ValueError, match=field):
        _restore_counters(_counters(**{field: -1}))


@pytest.mark.parametrize("field", COUNTER_FIELDS)
def test_bool_counter_is_rejected(field):
    with pytest.raises(ValueError, match=field):
        _restore_counters(_counters(**{field: True}))


def test_emitted_plus_missing_must_equal_expected():
    with pytest.raises(ValueError, match="close counters are inconsistent"):
        _restore_counters(_counters(emitted_closes=9, missing_closes=0))


def test_on_time_plus_early_cannot_exceed_emitted():
    with pytest.raises(ValueError, match="latency counters"):
        _restore_counters(_counters(on_time_closes=8, early_closes=5))


def test_on_time_plus_early_equal_to_emitted_is_valid():
    host = _restore_counters(_counters(on_time_closes=7, early_closes=3))
    assert host._on_time_closes == 7


def test_product_counts_must_cover_exactly_one_minute_products():
    payload = _counters()
    payload["product_expected_closes"] = {"ETH-USD": 10}
    with pytest.raises(ValueError, match="product close counters are invalid"):
        _restore_counters(payload)


def test_product_counts_cannot_exceed_total_expected():
    payload = _counters()
    payload["product_expected_closes"] = {"BTC-USD": 11}
    msg = "product close counters are inconsistent"
    with pytest.raises(ValueError, match=msg):
        _restore_counters(payload)


def test_canonical_counts_cannot_exceed_total_canonical():
    payload = _counters(canonical_finalized_closes=1)
    payload["product_canonical_finalized_closes"] = {"BTC-USD": 2}
    msg = "canonical product close counters are inconsistent"
    with pytest.raises(ValueError, match=msg):
        _restore_counters(payload)


def test_canonical_defaults_to_zero_when_absent():
    host = _restore_counters(_counters())
    assert host._canonical_finalized_closes == 0


# --- survivor-driven additions (mutation check) ---------------------------

def test_emitted_plus_nonzero_missing_must_sum_to_expected():
    # 7 emitted + 3 missing == 10 expected is consistent
    host = _restore_counters(_counters(emitted_closes=7, missing_closes=3,
                                       on_time_closes=4, early_closes=2))
    assert host._missing_closes == 3


def test_emitted_plus_missing_mismatch_with_nonzero_missing_is_rejected():
    with pytest.raises(ValueError, match="close counters are inconsistent"):
        _restore_counters(_counters(emitted_closes=7, missing_closes=2))


def test_canonical_counter_bool_is_rejected():
    with pytest.raises(ValueError, match="canonical_finalized_closes"):
        _restore_counters(_counters(canonical_finalized_closes=True))


def test_canonical_counter_negative_is_rejected():
    with pytest.raises(ValueError, match="canonical_skipped_closes"):
        _restore_counters(_counters(canonical_skipped_closes=-1))


def test_product_count_bool_is_rejected():
    payload = _counters()
    payload["product_expected_closes"] = {"BTC-USD": True}
    with pytest.raises(ValueError, match="product close counters are invalid"):
        _restore_counters(payload)


def test_product_count_negative_is_rejected():
    payload = _counters()
    payload["product_expected_closes"] = {"BTC-USD": -1}
    with pytest.raises(ValueError, match="product close counters are invalid"):
        _restore_counters(payload)


def test_canonical_product_counts_must_be_a_dict():
    payload = _counters()
    payload["product_canonical_finalized_closes"] = ["BTC-USD"]
    with pytest.raises(ValueError, match="canonical product close counters"):
        _restore_counters(payload)


def test_canonical_product_count_bool_is_rejected():
    payload = _counters()
    payload["product_canonical_finalized_closes"] = {"BTC-USD": True}
    with pytest.raises(ValueError, match="canonical product close counters"):
        _restore_counters(payload)


def test_zero_product_count_is_valid():
    payload = _counters()
    payload["product_expected_closes"] = {"BTC-USD": 0}
    host = _restore_counters(payload)
    assert host._product_expected_closes == {"BTC-USD": 0}


def test_zero_canonical_product_count_is_valid():
    payload = _counters()
    payload["product_canonical_finalized_closes"] = {"BTC-USD": 0}
    host = _restore_counters(payload)
    assert host._product_canonical_finalized_closes == {"BTC-USD": 0}


def test_negative_canonical_product_count_is_rejected():
    payload = _counters()
    payload["product_canonical_finalized_closes"] = {"BTC-USD": -1}
    with pytest.raises(ValueError, match="canonical product close counters"):
        _restore_counters(payload)


# --- return-value and cleared-state pins (T-test-gaps-6 NO-GO #16959) -----

def test_return_false_when_snapshot_missing():
    host = _Host()
    assert run(host.restore_snapshot(_Redis(None), {K1: 5}, now=NOW)) is False


def test_return_false_on_incompatible_version():
    host = _Host()
    raw = _payload(NOW, version=ACCEPTANCE_SCHEMA_VERSION + 1)
    assert run(host.restore_snapshot(_Redis(raw), {K1: 5}, now=NOW)) is False


def test_return_false_when_series_is_not_a_list():
    host = _Host()
    raw = json.dumps({"version": ACCEPTANCE_SCHEMA_VERSION, "series": "x",
                      "last_observed_at": NOW.isoformat()})
    assert run(host.restore_snapshot(_Redis(raw), {K1: 5}, now=NOW)) is False


def test_return_false_when_no_series_overlaps():
    host = _Host()
    raw = _payload(NOW, series=[serialize_series(K2)])
    assert run(host.restore_snapshot(_Redis(raw), {K1: 5}, now=NOW)) is False


def test_return_false_when_snapshot_is_stale():
    host = _Host()
    old = NOW - timedelta(seconds=301)
    assert run(host.restore_snapshot(_Redis(_payload(old)), {K1: 5},
                                     now=NOW)) is False


def test_return_true_on_the_restored_path():
    host = _Host()
    assert run(host.restore_snapshot(_Redis(_payload(NOW)), {K1: 5},
                                     now=NOW)) is True


def _dirty_host():
    host = _Host()
    host._pending_latency = {K1: 1.0}
    host._gap_started_at = {K1: NOW}
    host._active_repair_sla_breaches = {K1}
    host._restart_recovery_gap_series = {K1}
    host._restart_recovery_seen_buckets = {60}
    host._restart_boundary_buckets = {60}
    host._initial_evidence_restart_bucket_ids = {"x"}
    host._accrual_resumed_at = NOW
    host._last_observed_at = NOW
    host._last_trade_at = NOW
    host._restart_capture_next_bucket = True
    host._capture_initial_evidence_restart_gaps = True
    host._restart_gap_capture_pending = False
    return host


def test_restored_path_clears_latency_and_timestamps():
    host = _dirty_host()
    run(host.restore_snapshot(_Redis(_payload(NOW)), {K1: 5}, now=NOW))
    assert host._pending_latency == {}
    assert host._last_observed_at is None
    assert host._last_trade_at is None
    assert host._accrual_resumed_at is None


def test_restored_path_clears_gap_and_sla_tracking():
    host = _dirty_host()
    run(host.restore_snapshot(_Redis(_payload(NOW)), {K1: 5}, now=NOW))
    assert host._gap_started_at == {}
    assert host._active_repair_sla_breaches == set()


def test_restored_path_clears_restart_recovery_bookkeeping():
    host = _dirty_host()
    run(host.restore_snapshot(_Redis(_payload(NOW)), {K1: 5}, now=NOW))
    assert host._restart_recovery_gap_series == set()
    assert host._restart_recovery_seen_buckets == set()
    assert host._restart_boundary_buckets == set()
    assert host._initial_evidence_restart_bucket_ids == set()


def test_restored_path_resets_capture_flags_and_arms_gap_capture():
    host = _dirty_host()
    run(host.restore_snapshot(_Redis(_payload(NOW)), {K1: 5}, now=NOW))
    assert host._restart_capture_next_bucket is False
    assert host._capture_initial_evidence_restart_gaps is False
    assert host._restart_gap_capture_pending is True
    assert host._restart_recovery_pending is True
