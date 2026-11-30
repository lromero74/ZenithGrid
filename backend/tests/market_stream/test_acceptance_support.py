"""Unit tests for acceptance_support helpers (money path: acceptance)."""

from datetime import datetime, timezone, tzinfo

import pytest

from app.market_stream import acceptance_support as s

MIN = 60


def test_constants_are_pinned():
    assert s.ACCEPTANCE_REDIS_KEY == "zenith:market-stream:acceptance"
    assert s.ACCEPTANCE_SCHEMA_VERSION == 22
    assert s.ACCEPTANCE_TTL_SECONDS == 15 * 24 * 60 * 60
    assert s.STARTUP_ACCEPTANCE_RESET_REASONS == {
        "snapshot_missing", "snapshot_incompatible",
        "snapshot_stale", "snapshot_restore_failed",
    }


# next_full_bucket: first minute boundary at or after the start

def test_on_boundary_is_its_own_next_bucket():
    t = datetime.fromtimestamp(600, tz=timezone.utc)
    assert s.next_full_bucket(t) == 600


def test_just_after_boundary_rounds_up_a_minute():
    t = datetime.fromtimestamp(601, tz=timezone.utc)
    assert s.next_full_bucket(t) == 660


def test_just_before_boundary_rounds_up_to_it():
    t = datetime.fromtimestamp(659.5, tz=timezone.utc)
    assert s.next_full_bucket(t) == 660


# serialize / deserialize

def test_series_round_trip():
    assert s.serialize_series(("BTC-USD", "ONE_HOUR")) == "BTC-USD|ONE_HOUR"


def test_bucket_round_trip():
    assert s.serialize_bucket(("BTC-USD", 120)) == "BTC-USD|120"
    assert s.deserialize_bucket("BTC-USD|120") == ("BTC-USD", 120)


@pytest.mark.parametrize("bad", [None, 5, b"BTC-USD|60"])
def test_bucket_must_be_a_string(bad):
    with pytest.raises(ValueError, match="bucket key is invalid"):
        s.deserialize_bucket(bad)


@pytest.mark.parametrize(
    "bad", ["BTC-USD", "|60", "BTC-USD|abc", "BTC-USD|-60", "BTC-USD|61"],
)
def test_bucket_shape_and_alignment_are_enforced(bad):
    with pytest.raises(ValueError, match="bucket key is invalid"):
        s.deserialize_bucket(bad)


def test_bucket_product_may_contain_a_pipe():
    # rpartition splits on the LAST pipe, so the product keeps earlier pipes
    assert s.deserialize_bucket("A|B|60") == ("A|B", 60)


def test_bucket_zero_start_is_valid():
    assert s.deserialize_bucket("BTC-USD|0") == ("BTC-USD", 0)


@pytest.mark.parametrize("bad", [None, 5])
def test_series_must_be_a_string(bad):
    with pytest.raises(ValueError, match="series key is invalid"):
        s.deserialize_series(bad)


@pytest.mark.parametrize("bad", ["BTC-USD", "|ONE_HOUR", "BTC-USD|"])
def test_series_needs_product_and_timeframe(bad):
    with pytest.raises(ValueError, match="series key is invalid"):
        s.deserialize_series(bad)


def test_series_splits_on_the_first_pipe():
    assert s.deserialize_series("BTC-USD|ONE_HOUR") == ("BTC-USD", "ONE_HOUR")


# parse_aware / require_aware

def test_parse_aware_none_is_none():
    assert s.parse_aware(None, "last_observed_at") is None


def test_parse_aware_rejects_non_string():
    with pytest.raises(ValueError, match="last_observed_at is invalid"):
        s.parse_aware(123, "last_observed_at")


def test_parse_aware_accepts_an_offset_timestamp():
    parsed = s.parse_aware("2026-11-30T12:00:00+00:00", "t")
    assert parsed == datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


def test_parse_aware_rejects_naive_timestamp():
    with pytest.raises(ValueError, match="timezone-aware"):
        s.parse_aware("2026-11-30T12:00:00", "t")


class _NoOffset(tzinfo):
    def utcoffset(self, dt):
        return None

    def dst(self, dt):
        return None


def test_require_aware_rejects_missing_tzinfo():
    with pytest.raises(ValueError, match="timezone-aware"):
        s.require_aware(datetime(2026, 1, 1), "field")


def test_require_aware_rejects_tzinfo_without_offset():
    with pytest.raises(ValueError, match="timezone-aware"):
        s.require_aware(datetime(2026, 1, 1, tzinfo=_NoOffset()), "field")


def test_require_aware_returns_the_same_value():
    value = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert s.require_aware(value, "field") is value


# ratio_pct

def test_ratio_is_a_percentage():
    assert s.ratio_pct(1, 4) == 25.0


def test_zero_denominator_is_none():
    assert s.ratio_pct(5, 0) is None


def test_zero_numerator_is_zero_percent():
    assert s.ratio_pct(0, 9) == 0.0


def test_full_ratio_is_one_hundred():
    assert s.ratio_pct(7, 7) == 100.0
