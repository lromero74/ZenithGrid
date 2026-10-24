from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.market_stream.candle_store import CandleStore, PublishedCandleConflict
from app.market_stream.models import ClosedCandle, ProductStreamState


def _candle(start: int, close: str = "100", timeframe: str = "ONE_MINUTE") -> ClosedCandle:
    price = Decimal(close)
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe=timeframe,
        start=start,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal("1"),
        trade_count=1,
    )


def test_store_sizes_history_from_largest_live_requirement_plus_margin():
    store = CandleStore(safety_margin=2)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 3)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 4)

    for minute in range(7):
        store.append(_candle(minute * 60, str(100 + minute)))

    history = store.get_history("BTC-USD", "ONE_MINUTE")
    assert len(history) == 6
    assert history[0].start == 60
    assert history[-1].start == 360
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_store_stays_warming_until_required_history_is_available():
    store = CandleStore(safety_margin=1)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 3)

    store.append(_candle(0))
    store.append(_candle(60))

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.WARMING


def test_start_times_returns_only_the_requested_tail():
    store = CandleStore()
    for minute in range(10):
        store.append(_candle(minute * 60))

    assert store.start_times("BTC-USD", "ONE_MINUTE", limit=3) == (420, 480, 540)
    assert store.start_times("BTC-USD", "ONE_MINUTE", limit=0) == ()


def test_store_allows_sparse_trade_candles_without_inventing_transport_gap():
    store = CandleStore()
    store.append(_candle(0))
    store.append(_candle(120))

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_identical_duplicate_is_idempotent_but_conflict_is_rejected():
    store = CandleStore()
    candle = _candle(0)

    assert store.append(candle) is True
    assert store.append(candle) is False
    with pytest.raises(PublishedCandleConflict):
        store.append(_candle(0, "101"))


def test_identical_older_replay_is_idempotent():
    store = CandleStore()
    first = _candle(0)
    store.append(first)
    store.append(_candle(60))

    assert store.append(first) is False


def test_older_candle_cannot_mutate_published_history():
    store = CandleStore()
    store.append(_candle(60))

    with pytest.raises(PublishedCandleConflict):
        store.append(_candle(0))


def test_unknown_timeframe_reports_unsupported():
    store = CandleStore()

    assert store.get_health("BTC-USD", "NINETY_MINUTE") is ProductStreamState.UNSUPPORTED
    with pytest.raises(ValueError, match="timeframe"):
        store.set_requirement("BTC-USD", "NINETY_MINUTE", 10)


@pytest.mark.parametrize(
    ("start", "message"),
    [(-60, "non-negative"), (1, "aligned"), (61, "aligned")],
)
def test_store_rejects_negative_or_misaligned_candle_start(start, message):
    store = CandleStore()

    with pytest.raises(ValueError, match=message):
        store.append(_candle(start))


def test_requirement_can_shrink_and_is_bounded():
    store = CandleStore(safety_margin=1, max_history_candles=5)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 4)
    for minute in range(5):
        store.append(_candle(minute * 60))

    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)

    assert len(store.get_history("BTC-USD", "ONE_MINUTE")) == 3
    with pytest.raises(ValueError, match="maximum"):
        store.set_requirement("BTC-USD", "ONE_MINUTE", 5)


def test_replacement_clears_explicit_gap_even_when_reference_history_is_sparse():
    store = CandleStore(safety_margin=1)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)
    now = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
    store.append(_candle(0), recorded_at=now)
    store.append(_candle(120), recorded_at=now)
    store.mark_gap("BTC-USD", "ONE_MINUTE")
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP

    store.replace_history([_candle(0), _candle(60)], recorded_at=now)
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY

    store.replace_history([_candle(0), _candle(120)], recorded_at=now)
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.WARMING


def test_healthy_history_transitions_to_stale_by_recorded_age():
    store = CandleStore()
    recorded_at = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
    store.append(_candle(0), recorded_at=recorded_at)

    assert store.get_health(
        "BTC-USD", "ONE_MINUTE", now=recorded_at + timedelta(seconds=9), stale_after_seconds=10,
    ) is ProductStreamState.HEALTHY
    assert store.get_health(
        "BTC-USD", "ONE_MINUTE", now=recorded_at + timedelta(seconds=11), stale_after_seconds=10,
    ) is ProductStreamState.STALE


def test_invalid_append_timestamp_does_not_mutate_history():
    store = CandleStore()

    with pytest.raises(ValueError, match="timezone-aware"):
        store.append(_candle(0), recorded_at=datetime(2026, 7, 12, 12, 0))

    assert store.get_history("BTC-USD", "ONE_MINUTE") == ()


def test_invalid_replacement_timestamp_preserves_existing_history():
    store = CandleStore()
    original = _candle(0)
    store.append(original)

    with pytest.raises(ValueError, match="timezone-aware"):
        store.replace_history([_candle(60)], recorded_at=datetime(2026, 7, 12, 12, 0))

    assert store.get_history("BTC-USD", "ONE_MINUTE") == (original,)


def test_sparse_history_retention_becomes_healthy_only_when_suffix_is_contiguous():
    store = CandleStore(safety_margin=0)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)
    store.append(_candle(0))
    store.append(_candle(120))
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.WARMING

    store.append(_candle(180))

    assert [candle.start for candle in store.get_history("BTC-USD", "ONE_MINUTE")] == [120, 180]
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_explicit_gap_marker_stays_until_replacement_repairs_history():
    store = CandleStore()
    store.append(_candle(0))

    store.mark_gap("BTC-USD", "ONE_MINUTE")
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP

    store.replace_history([_candle(0), _candle(60)])
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_bucket_specific_gap_requires_authoritative_replacement_for_that_bucket():
    store = CandleStore()
    store.append(_candle(0))
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)

    store.replace_history([_candle(0), _candle(120)])
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP

    store.replace_history([_candle(0), _candle(60), _candle(120)])
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_bucket_specific_gap_accepts_authoritative_no_trade_window_proof():
    store = CandleStore()
    store.append(_candle(0))
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)

    store.replace_history([_candle(0), _candle(120)], repaired_window=(0, 180))

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_rejected_replacement_does_not_prove_gap_through_its_repair_window():
    """An invalid replacement writes nothing, so its window must prove nothing:
    the gap stays until a valid repair lands (fail closed)."""
    store = CandleStore()
    store.append(_candle(0))
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)

    with pytest.raises(ValueError, match="authoritative empty starts"):
        store.replace_history(
            [_candle(0), _candle(120)],
            repaired_window=(0, 180),
            authoritative_empty_starts={120},  # not synthetic -> invalid proof
        )

    assert store.get_gap_bucket_starts("BTC-USD", "ONE_MINUTE") == frozenset({60})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    assert store.get_history("BTC-USD", "ONE_MINUTE") == (_candle(0),)


def test_replacement_with_invalid_window_leaves_gap_and_history_untouched():
    store = CandleStore()
    store.append(_candle(0))
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)

    with pytest.raises(ValueError, match="repair window"):
        store.replace_history([_candle(0), _candle(120)], repaired_window=(0, 90))

    assert store.get_gap_bucket_starts("BTC-USD", "ONE_MINUTE") == frozenset({60})
    assert store.get_history("BTC-USD", "ONE_MINUTE") == (_candle(0),)


def test_bucket_specific_gap_rejects_unrelated_authoritative_window():
    store = CandleStore()
    store.append(_candle(0))
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)

    store.replace_history([_candle(0), _candle(120)], repaired_window=(120, 180))

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


def test_oldest_gap_bucket_start_advances_only_after_each_gap_is_proven():
    store = CandleStore()
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=600)

    assert store.get_gap_bucket_start("BTC-USD", "ONE_MINUTE") == 60

    store.record_repair_window("BTC-USD", "ONE_MINUTE", (0, 120))

    assert store.get_gap_bucket_start("BTC-USD", "ONE_MINUTE") == 600


def test_bounded_gap_bucket_window_spans_every_required_bucket():
    store = CandleStore()
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=120)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=600)

    assert store.get_gap_bucket_starts("BTC-USD", "ONE_MINUTE") == frozenset({60, 120, 600})
    assert store.get_gap_bucket_window("BTC-USD", "ONE_MINUTE") == (60, 660)


def test_unbounded_gap_has_no_bucket_anchor():
    store = CandleStore()
    store.mark_gap("BTC-USD", "ONE_MINUTE")

    assert store.get_gap_bucket_start("BTC-USD", "ONE_MINUTE") is None
    assert store.get_gap_bucket_starts("BTC-USD", "ONE_MINUTE") is None


def test_empty_authoritative_window_clears_only_ordinary_gap_proof():
    store = CandleStore()
    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)

    store.record_repair_window("BTC-USD", "ONE_MINUTE", (0, 120))

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.WARMING


def test_empty_authoritative_window_does_not_clear_content_change_gap():
    store = CandleStore()
    original = _candle(60)
    store.append(original)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60, require_change=True)

    store.record_repair_window("BTC-USD", "ONE_MINUTE", (0, 120))

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


def test_rest_confirmed_empty_bucket_settles_synthetic_content_change_gap():
    store = CandleStore()
    original = ClosedCandle(**{
        **_candle(60).__dict__,
        "_synthetic": True,
    })
    store.append(original)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60, require_change=True)
    canonical_empty = ClosedCandle(**{
        **original.__dict__,
        "open": Decimal("101"),
        "high": Decimal("101"),
        "low": Decimal("101"),
        "close": Decimal("101"),
    })

    store.replace_history(
        [canonical_empty],
        repaired_starts={60},
        authoritative_empty_starts={60},
    )

    assert store.get_history("BTC-USD", "ONE_MINUTE") == (canonical_empty,)
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_rest_confirmed_empty_bucket_does_not_settle_real_content_change_gap():
    store = CandleStore()
    original = _candle(60)
    store.append(original)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60, require_change=True)

    synthetic = ClosedCandle(**{
        **original.__dict__,
        "_synthetic": True,
    })
    store.replace_history(
        [synthetic],
        repaired_starts={60},
        authoritative_empty_starts={60},
    )

    assert store.get_history("BTC-USD", "ONE_MINUTE") == (original,)
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


def test_bounded_repair_span_clears_ordinary_buckets_but_retains_unchanged_content_gap():
    store = CandleStore()
    original = _candle(120)
    store.append(original)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=120, require_change=True)

    store.replace_history(
        [original],
        repaired_starts={120},
        repaired_window=(60, 180),
    )

    assert store.get_gap_bucket_window("BTC-USD", "ONE_MINUTE") == (120, 180)
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


def test_synthetic_span_fill_cannot_overwrite_or_prove_content_change_gap():
    store = CandleStore()
    original = _candle(60)
    store.append(original)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60, require_change=True)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=120)
    synthetic = ClosedCandle(
        **{
            **original.__dict__,
            "open": Decimal("90"),
            "high": Decimal("90"),
            "low": Decimal("90"),
            "close": Decimal("90"),
            "volume": Decimal("0"),
            "trade_count": 0,
            "_synthetic": True,
            "_synthetic_count": 1,
            "_synthetic_total": 1,
        }
    )

    store.replace_history(
        [synthetic, _candle(120)],
        repaired_starts={60, 120},
        repaired_window=(60, 180),
    )

    assert store.get_history("BTC-USD", "ONE_MINUTE")[0] == original
    assert store.get_gap_bucket_window("BTC-USD", "ONE_MINUTE") == (60, 120)


def test_late_trade_gap_requires_authoritative_bucket_content_to_change():
    store = CandleStore()
    original = _candle(0)
    store.append(original)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0, require_change=True)

    rest_equivalent = ClosedCandle(**{**original.__dict__, "trade_count": 0})
    store.replace_history([rest_equivalent], repaired_starts={0})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP

    corrected = ClosedCandle(**{**rest_equivalent.__dict__, "volume": Decimal("2")})
    store.replace_history([corrected], repaired_starts={0})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_settled_authoritative_equivalent_can_prove_content_change_gap():
    store = CandleStore()
    original = _candle(0)
    store.append(original)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0, require_change=True)

    rest_equivalent = ClosedCandle(**{**original.__dict__, "trade_count": 0})
    store.replace_history([rest_equivalent], repaired_starts={0})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    store.replace_history([rest_equivalent], repaired_starts={0})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    store.replace_history([rest_equivalent], repaired_starts={0})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_settled_synthetic_equivalent_cannot_prove_content_change_gap():
    store = CandleStore()
    original = _candle(0)
    store.append(original)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0, require_change=True)
    synthetic = ClosedCandle(**{
        **original.__dict__,
        "trade_count": 0,
        "_synthetic": True,
        "_synthetic_count": 1,
        "_synthetic_total": 1,
    })

    for _attempt in range(3):
        store.replace_history([synthetic], repaired_starts={0})

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    for _attempt in range(2):
        store.replace_history([original], repaired_starts={0})
        assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    store.replace_history([original], repaired_starts={0})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_mixed_synthetic_and_real_span_confirms_only_exact_real_bucket():
    store = CandleStore()
    first = _candle(0)
    second = _candle(60)
    store.replace_history([first, second])
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0, require_change=True)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60, require_change=True)
    synthetic_first = ClosedCandle(**{
        **first.__dict__,
        "_synthetic": True,
        "_synthetic_count": 1,
        "_synthetic_total": 1,
    })

    for _attempt in range(3):
        store.replace_history(
            [synthetic_first, second],
            repaired_starts={0, 60},
        )

    assert store.get_gap_bucket_starts("BTC-USD", "ONE_MINUTE") == frozenset({0})


def test_authoritative_confirmations_are_scoped_to_exact_content_gap_bucket():
    store = CandleStore()
    first = _candle(0)
    second = _candle(60)
    store.replace_history([first, second])
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0, require_change=True)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60, require_change=True)

    changed_first = ClosedCandle(**{**first.__dict__, "volume": Decimal("2")})
    rest_equivalent_second = ClosedCandle(**{**second.__dict__, "trade_count": 0})
    for _attempt in range(2):
        store.replace_history(
            [changed_first, rest_equivalent_second],
            repaired_starts={0, 60},
        )

    assert store.get_gap_bucket_starts("BTC-USD", "ONE_MINUTE") == frozenset({60})

    store.replace_history([rest_equivalent_second], repaired_starts={60})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_resolved_confirmation_count_does_not_leak_to_new_gap_generation():
    store = CandleStore()
    original = _candle(0)
    store.append(original)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0, require_change=True)
    rest_equivalent = ClosedCandle(**{**original.__dict__, "trade_count": 0})
    for _attempt in range(3):
        store.replace_history([rest_equivalent], repaired_starts={0})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY

    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0, require_change=True)
    store.replace_history([rest_equivalent], repaired_starts={0})

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


def test_configuration_removal_discards_content_confirmation_generation():
    store = CandleStore()
    key = ("BTC-USD", "ONE_MINUTE")
    original = _candle(0)
    store.replace_configuration({key: 1}, {})
    store.append(original)
    store.mark_gap(*key, bucket_start=0, require_change=True)
    for _attempt in range(2):
        store.replace_history([original], repaired_starts={0})

    store.replace_configuration({}, {})
    store.replace_configuration({key: 1}, {})
    store.append(original)
    store.mark_gap(*key, bucket_start=0, require_change=True)
    store.replace_history([original], repaired_starts={0})

    assert store.get_health(*key) is ProductStreamState.GAP


def test_late_trade_gap_rejects_no_trade_window_proof_without_changed_content():
    store = CandleStore()
    store.append(_candle(0))
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0, require_change=True)

    store.replace_history([_candle(0), _candle(60)], repaired_window=(0, 120))

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


def test_retention_capacity_can_exceed_health_lookback_requirement():
    store = CandleStore(safety_margin=0)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)
    store.set_retention("BTC-USD", "ONE_MINUTE", 4)

    for minute in range(4):
        store.append(_candle(minute * 60))

    assert len(store.get_history("BTC-USD", "ONE_MINUTE")) == 4
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_parity_quarantine_is_independent_from_repair_gap_state():
    store = CandleStore()
    store.append(_candle(0))

    store.set_parity_quarantine("BTC-USD", "ONE_MINUTE", True)
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP

    store.mark_gap("BTC-USD", "ONE_MINUTE")
    store.set_parity_quarantine("BTC-USD", "ONE_MINUTE", False)
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP

    store.replace_history([_candle(0), _candle(60)])
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_trim_forgets_forced_gaps_older_than_retained_history():
    store = CandleStore(safety_margin=0)
    store.set_requirement("BTC-USD", "FIVE_MINUTE", 2)
    old = _candle(0, timeframe="FIVE_MINUTE")
    store.append(old)
    store.append(_candle(300, timeframe="FIVE_MINUTE"))
    store.mark_gap("BTC-USD", "FIVE_MINUTE", bucket_start=0, require_change=True)
    live = _candle(600, timeframe="FIVE_MINUTE")
    store.mark_gap("BTC-USD", "FIVE_MINUTE", bucket_start=300, require_change=True)

    store.append(live)

    history_starts = [candle.start for candle in store.get_history("BTC-USD", "FIVE_MINUTE")]
    assert history_starts == [300, 600]
    assert store.get_gap_bucket_starts("BTC-USD", "FIVE_MINUTE") == frozenset({300})
    assert store.get_health("BTC-USD", "FIVE_MINUTE") is ProductStreamState.GAP


def test_trim_clears_health_when_only_stale_content_change_gap_remains():
    store = CandleStore(safety_margin=0)
    store.set_requirement("BTC-USD", "FIVE_MINUTE", 2)
    store.append(_candle(0, timeframe="FIVE_MINUTE"))
    store.append(_candle(300, timeframe="FIVE_MINUTE"))
    store.mark_gap("BTC-USD", "FIVE_MINUTE", bucket_start=0, require_change=True)

    store.append(_candle(600, timeframe="FIVE_MINUTE"))

    assert store.get_gap_bucket_starts("BTC-USD", "FIVE_MINUTE") is None
    assert store.get_health("BTC-USD", "FIVE_MINUTE") is ProductStreamState.HEALTHY


def test_replace_history_forgets_forced_gaps_older_than_retained_history():
    store = CandleStore(safety_margin=0)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)
    store.append(_candle(0))
    store.append(_candle(60))
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0, require_change=True)
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60, require_change=True)

    store.replace_history([_candle(60), _candle(120)])

    assert [candle.start for candle in store.get_history("BTC-USD", "ONE_MINUTE")] == [60, 120]
    assert store.get_gap_bucket_starts("BTC-USD", "ONE_MINUTE") == frozenset({60})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


def test_trim_keeps_ordinary_gaps_older_than_retained_history():
    store = CandleStore(safety_margin=0)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)
    store.append(_candle(0))
    store.append(_candle(60))
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=0)

    store.append(_candle(120))

    assert [candle.start for candle in store.get_history("BTC-USD", "ONE_MINUTE")] == [60, 120]
    assert store.get_gap_bucket_starts("BTC-USD", "ONE_MINUTE") == frozenset({0})
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


def test_trim_does_not_clear_unbounded_gap_markers():
    store = CandleStore(safety_margin=0)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)
    store.append(_candle(0))
    store.append(_candle(60))
    store.mark_gap("BTC-USD", "ONE_MINUTE")

    store.append(_candle(120))

    assert [candle.start for candle in store.get_history("BTC-USD", "ONE_MINUTE")] == [60, 120]
    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    assert store.get_gap_bucket_starts("BTC-USD", "ONE_MINUTE") is None


def test_bisect_accessors_match_linear_scans_on_gappy_history():
    """bounds/candle_at/window/last_before replace linear scans on the rollup
    hot path; they must return exactly what the scans returned."""
    import random
    from decimal import Decimal as D

    from app.market_stream.candle_store import CandleStore
    from app.market_stream.models import ClosedCandle as C

    rng = random.Random(7)
    store = CandleStore(max_history_candles=5000)
    store.set_requirement("ETH-USD", "ONE_MINUTE", 2000)
    starts, t = [], 60 * 1000
    for _ in range(600):
        t += 60 * rng.choice((1, 1, 1, 2, 5))  # gaps on purpose
        starts.append(t)
        store.append(C(product_id="ETH-USD", timeframe="ONE_MINUTE", start=t, open=D("1"), high=D("1"),
                       low=D("1"), close=D("1"), volume=D("1"), trade_count=1))
    history = store.get_history("ETH-USD", "ONE_MINUTE")
    assert store.bounds("ETH-USD", "ONE_MINUTE") == (history[0], history[-1])
    assert store.bounds("ETH-USD", "FIVE_MINUTE") is None
    probes = [starts[0] - 60, starts[-1] + 60] + [rng.randint(starts[0] - 120, starts[-1] + 120) for _ in range(300)]
    for p in probes:
        assert store.candle_at("ETH-USD", "ONE_MINUTE", p) == next((c for c in history if c.start == p), None)
        assert store.last_before("ETH-USD", "ONE_MINUTE", p) == next(
            (c for c in reversed(history) if c.start < p), None)
        end = p + 60 * rng.choice((1, 3, 5, 15))
        assert store.window("ETH-USD", "ONE_MINUTE", p, end) == tuple(c for c in history if p <= c.start < end)
    assert store.window("ETH-USD", "FIVE_MINUTE", 0, 10**12) == ()
    assert store.candle_at("ETH-USD", "FIVE_MINUTE", 60) is None
    assert store.last_before("ETH-USD", "FIVE_MINUTE", 60) is None


def _mk(start, product="ETH-USD"):
    from decimal import Decimal as D

    from app.market_stream.models import ClosedCandle as C

    return C(product_id=product, timeframe="ONE_MINUTE", start=start, open=D("1"), high=D("1"), low=D("1"),
             close=D("1"), volume=D("1"), trade_count=1)


def test_contiguous_count_matches_suffix_scan_across_mutations():
    """contiguous_count replaces building a contiguous-suffix copy just to
    measure it (35% of the trader's CPU after v3.54.5). It must equal
    len(get_history(limit=L, contiguous=True)) after every kind of mutation."""
    import random

    from app.market_stream.candle_store import CandleStore

    rng = random.Random(11)
    store = CandleStore(safety_margin=5, max_history_candles=400)
    store.set_requirement("ETH-USD", "ONE_MINUTE", 150)
    t = 60 * 100

    def check():
        for limit in (1, 5, 40, 150, 10_000):
            expected = len(store.get_history("ETH-USD", "ONE_MINUTE", limit=limit, contiguous=True))
            assert store.contiguous_count("ETH-USD", "ONE_MINUTE", limit) == expected

    for step in range(900):  # far past capacity: exercises trimming
        t += 60 * rng.choice((1, 1, 1, 1, 2, 7))
        store.append(_mk(t))
        check()
        if step % 150 == 149:  # rewrite history wholesale, with a gap
            history = list(store.get_history("ETH-USD", "ONE_MINUTE"))
            del history[len(history) // 2]
            store.replace_history(tuple(history), recorded_at=None, repaired_starts=set())
            check()
    assert store.contiguous_count("SOL-USD", "ONE_MINUTE", 10) == 0


def test_health_cost_does_not_scale_with_requirement():
    import time

    from app.market_stream.candle_store import CandleStore

    def cost(required):
        store = CandleStore(max_history_candles=50_000)
        store.set_requirement("ETH-USD", "ONE_MINUTE", required)
        for i in range(required + 10):
            store.append(_mk(60 * (i + 1)))
        started = time.perf_counter()
        for _ in range(2000):
            store.get_health("ETH-USD", "ONE_MINUTE")
        return time.perf_counter() - started

    small = min(cost(50) for _ in range(3))
    large = min(cost(5000) for _ in range(3))
    assert large < small * 4, f"get_health scales with requirement: 50->{small:.4f}s 5000->{large:.4f}s"
