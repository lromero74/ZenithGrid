from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.market_stream.candle_builder import OneMinuteCandleBuilder
from app.market_stream.models import ClosedCandle, TradeEvent
from app.market_stream.supervisor import CLOSE_SWEEP_INTERVAL_SECONDS


BASE_TIME = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)


def _trade(
    trade_id: str,
    seconds: float,
    price: str,
    size: str = "1",
    *,
    snapshot: bool = False,
) -> TradeEvent:
    return TradeEvent(
        product_id="BTC-USD",
        trade_id=trade_id,
        price=Decimal(price),
        size=Decimal(size),
        side="BUY",
        event_time=BASE_TIME + timedelta(seconds=seconds),
        sequence_num=None,
        snapshot=snapshot,
    )


def test_builder_aligns_bucket_to_utc_minute_and_uses_event_order_for_ohlc():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)

    builder.ingest_trade(_trade("later", 40, "110", "2"), received_at=BASE_TIME + timedelta(seconds=40))
    builder.ingest_trade(_trade("first", 10, "90", "1"), received_at=BASE_TIME + timedelta(seconds=41))
    builder.ingest_trade(_trade("middle", 20, "100", "3"), received_at=BASE_TIME + timedelta(seconds=42))
    candles = builder.close_ready(now=BASE_TIME + timedelta(seconds=62))

    assert len(candles) == 1
    candle = candles[0]
    assert candle.start == int(BASE_TIME.timestamp())
    assert candle.timeframe == "ONE_MINUTE"
    assert candle.open == Decimal("90")
    assert candle.high == Decimal("110")
    assert candle.low == Decimal("90")
    assert candle.close == Decimal("110")
    assert candle.volume == Decimal("6")
    assert candle.trade_count == 3


def test_one_and_a_half_second_grace_with_close_sweep_meets_two_second_close_sla():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=1.5)
    builder.ingest_trade(_trade("boundary", 59.9, "100"), received_at=BASE_TIME + timedelta(seconds=59.9))

    assert builder.close_ready(now=BASE_TIME + timedelta(seconds=61.499)) == ()
    swept_at = BASE_TIME + timedelta(seconds=61.5 + CLOSE_SWEEP_INTERVAL_SECONDS)
    candles = builder.close_ready(now=swept_at)

    assert len(candles) == 1
    assert swept_at - (BASE_TIME + timedelta(seconds=60)) < timedelta(seconds=2)


def test_close_sweep_cadence_bounds_all_product_scan_rate_and_keeps_sla_margin():
    # The timer scans every eligible product and rollup target, so keep it at
    # 400ms or slower while staying below the 500ms SLA ceiling.
    assert 0.4 <= CLOSE_SWEEP_INTERVAL_SECONDS < 0.5


def test_builder_previews_at_the_sla_deadline_but_finalizes_after_the_settle_window():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=1.5, close_settle_delay_seconds=3.5)
    builder.ingest_trade(_trade("boundary", 59.9, "100"), received_at=BASE_TIME + timedelta(seconds=59.9))

    previewed = builder.preview_ready(now=BASE_TIME + timedelta(seconds=61.5))

    assert [candle.trade_count for candle in previewed] == [1]
    assert builder.close_ready(now=BASE_TIME + timedelta(seconds=61.5)) == ()

    late_but_settled = builder.ingest_trade(
        _trade("settled", 59.95, "101"),
        received_at=BASE_TIME + timedelta(seconds=62),
        source_published_at=BASE_TIME + timedelta(seconds=62),
    )
    finalized = builder.close_ready(now=BASE_TIME + timedelta(seconds=65))

    assert late_but_settled.late_after_close is False
    assert [candle.trade_count for candle in finalized] == [2]
    assert finalized[0].close == Decimal("101")


def test_builder_reports_maximum_late_source_overage():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=1.5)
    builder.ingest_trade(_trade("first", 1, "100"), received_at=BASE_TIME + timedelta(seconds=1))
    builder.close_ready(now=BASE_TIME + timedelta(seconds=61.5))

    result = builder.ingest_trade(
        _trade("late", 59, "101"),
        received_at=BASE_TIME + timedelta(seconds=62),
        source_published_at=BASE_TIME + timedelta(seconds=61.75),
    )

    assert result.late_after_close is True
    assert builder.dedup_telemetry()["max_late_source_overage_seconds"] == pytest.approx(0.25)


def test_duplicate_trade_is_suppressed_after_global_dedup_ring_eviction():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2, dedup_window_size=2)

    for trade in [
        _trade("one", 1, "100"),
        _trade("two", 2, "101"),
        _trade("three", 3, "102"),
        _trade("one", 1, "100"),
    ]:
        builder.ingest_trade(trade, received_at=BASE_TIME + timedelta(seconds=4))
    candle = builder.close_ready(now=BASE_TIME + timedelta(seconds=62))[0]

    assert candle.trade_count == 3
    assert candle.volume == Decimal("3")
    assert builder.duplicate_count == 1


def test_closed_bucket_duplicate_is_suppressed_after_ring_eviction_within_replay_retention():
    builder = OneMinuteCandleBuilder(
        allowed_lateness_seconds=2,
        dedup_window_size=2,
        closed_dedup_retention_seconds=600,
    )
    original = _trade("original", 1, "100")
    builder.ingest_trade(original, received_at=BASE_TIME + timedelta(seconds=1))
    builder.close_ready(now=BASE_TIME + timedelta(seconds=62))
    builder.ingest_trade(_trade("new-one", 61, "101"), received_at=BASE_TIME + timedelta(seconds=61))
    builder.ingest_trade(_trade("new-two", 62, "102"), received_at=BASE_TIME + timedelta(seconds=62))

    replay = builder.ingest_trade(original, received_at=BASE_TIME + timedelta(seconds=120))

    assert replay.duplicate is True
    assert replay.late_after_close is False
    assert builder.drain_repair_events() == ()


def test_default_closed_bucket_dedup_suppresses_replay_until_one_hour_boundary():
    builder = OneMinuteCandleBuilder(
        allowed_lateness_seconds=2,
        dedup_window_size=1,
    )
    original = _trade("original", 1, "100")
    builder.ingest_trade(original, received_at=BASE_TIME + timedelta(seconds=1))
    builder.close_ready(now=BASE_TIME + timedelta(seconds=62))
    builder.ingest_trade(_trade("evict", 61, "101"), received_at=BASE_TIME + timedelta(seconds=61))

    replay = builder.ingest_trade(original, received_at=BASE_TIME + timedelta(minutes=59))

    assert replay.duplicate is True
    assert replay.late_after_close is False
    assert builder.drain_repair_events() == ()


def test_closed_bucket_duplicate_past_replay_retention_fails_closed_as_late():
    builder = OneMinuteCandleBuilder(
        allowed_lateness_seconds=2,
        dedup_window_size=1,
        closed_dedup_retention_seconds=60,
    )
    original = _trade("original", 1, "100")
    builder.ingest_trade(original, received_at=BASE_TIME + timedelta(seconds=1))
    builder.close_ready(now=BASE_TIME + timedelta(seconds=62))
    builder.ingest_trade(_trade("evict", 61, "101"), received_at=BASE_TIME + timedelta(seconds=61))

    replay = builder.ingest_trade(original, received_at=BASE_TIME + timedelta(seconds=123))

    assert replay.duplicate is False
    assert replay.late_after_close is True
    assert builder.drain_repair_events()[0].reason == "late_after_close"


def test_closed_bucket_dedup_capacity_evicts_oldest_bucket_and_fails_closed():
    builder = OneMinuteCandleBuilder(
        allowed_lateness_seconds=2,
        dedup_window_size=1,
        closed_dedup_retention_seconds=600,
        max_closed_dedup_trade_ids=2,
    )
    original = _trade("original", 1, "100")
    builder.ingest_trade(original, received_at=BASE_TIME + timedelta(seconds=1))
    builder.ingest_trade(_trade("first-peer", 2, "101"), received_at=BASE_TIME + timedelta(seconds=2))
    builder.close_ready(now=BASE_TIME + timedelta(seconds=62))
    builder.ingest_trade(_trade("second-one", 61, "102"), received_at=BASE_TIME + timedelta(seconds=61))
    builder.ingest_trade(_trade("second-two", 62, "103"), received_at=BASE_TIME + timedelta(seconds=62))
    builder.close_ready(now=BASE_TIME + timedelta(seconds=122))

    replay = builder.ingest_trade(original, received_at=BASE_TIME + timedelta(seconds=123))
    telemetry = builder.dedup_telemetry()

    assert replay.late_after_close is True
    assert telemetry["closed_dedup_trade_ids"] == 2
    assert telemetry["max_closed_dedup_trade_ids"] == 2
    assert telemetry["closed_dedup_capacity_evictions"] == 1
    assert builder.drain_repair_events()[0].reason == "late_after_close"


def test_default_closed_bucket_dedup_capacity_covers_alias_heavy_live_peak():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)

    assert builder.dedup_telemetry()["max_closed_dedup_trade_ids"] == 1_000_000


def test_bucket_does_not_close_before_allowed_lateness_boundary():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    builder.ingest_trade(_trade("one", 1, "100"), received_at=BASE_TIME + timedelta(seconds=1))

    assert builder.close_ready(now=BASE_TIME + timedelta(seconds=61, milliseconds=999)) == ()
    assert len(builder.close_ready(now=BASE_TIME + timedelta(seconds=62))) == 1


def test_thirty_second_close_grace_keeps_source_delayed_trade_in_candle():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=30)
    builder.ingest_trade(_trade("first", 1, "100"), received_at=BASE_TIME + timedelta(seconds=1))

    assert builder.close_ready(now=BASE_TIME + timedelta(seconds=61)) == ()

    delayed = builder.ingest_trade(
        _trade("delayed", 59, "101", "2"),
        received_at=BASE_TIME + timedelta(seconds=65),
        source_published_at=BASE_TIME + timedelta(seconds=65),
    )
    candles = builder.close_ready(now=BASE_TIME + timedelta(seconds=90))

    assert delayed.accepted is True
    assert delayed.late_after_close is False
    assert len(candles) == 1
    assert candles[0].high == Decimal("101")
    assert candles[0].close == Decimal("101")
    assert candles[0].volume == Decimal("3")


def test_current_snapshot_trade_never_builds_candle_or_reserves_trade_id():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)

    snapshot = builder.ingest_trade(
        _trade("snapshot", 59, "100", snapshot=True),
        received_at=BASE_TIME + timedelta(seconds=61),
    )
    update = builder.ingest_trade(
        _trade("update", 59.5, "101"),
        received_at=BASE_TIME + timedelta(seconds=61.5),
    )
    candles = builder.close_ready(now=BASE_TIME + timedelta(seconds=62))

    assert snapshot.accepted is False
    assert snapshot.late_after_close is False
    assert update.accepted is True
    assert len(candles) == 1
    assert candles[0].open == Decimal("101")
    assert candles[0].close == Decimal("101")
    assert candles[0].volume == Decimal("1")
    assert candles[0].trade_count == 1


def test_stale_snapshot_does_not_reserve_trade_id_for_late_update():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)

    snapshot = builder.ingest_trade(
        _trade("shared", 1, "100", snapshot=True),
        received_at=BASE_TIME + timedelta(seconds=63),
    )
    update = builder.ingest_trade(
        _trade("shared", 1, "100"),
        received_at=BASE_TIME + timedelta(seconds=64),
    )

    assert snapshot.accepted is False
    assert snapshot.late_after_close is False
    assert update.duplicate is False
    assert update.late_after_close is True


def test_trade_after_close_deadline_emits_repair_event_without_mutating_candle():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    builder.ingest_trade(_trade("one", 1, "100"), received_at=BASE_TIME + timedelta(seconds=1))
    original = builder.close_ready(now=BASE_TIME + timedelta(seconds=62))[0]

    result = builder.ingest_trade(
        _trade("late", 30, "150"),
        received_at=BASE_TIME + timedelta(seconds=63),
    )

    assert result.accepted is False
    assert result.late_after_close is True
    assert builder.close_ready(now=BASE_TIME + timedelta(seconds=64)) == ()
    assert original.close == Decimal("100")
    late_events = builder.drain_repair_events()
    assert len(late_events) == 1
    assert late_events[0].trade_id == "late"
    assert late_events[0].bucket_start == original.start
    assert late_events[0].reason == "late_after_close"
    assert builder.drain_repair_events() == ()


def test_source_timely_trade_survives_local_processing_delay_before_bucket_close():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)

    result = builder.ingest_trade(
        _trade("queued", 59, "100"),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=61),
    )
    candles = builder.close_ready(now=BASE_TIME + timedelta(seconds=63))

    assert result.accepted is True
    assert result.late_after_close is False
    assert [candle.trade_count for candle in candles] == [1]
    assert builder.drain_repair_events() == ()


def test_source_late_trade_still_requires_repair_when_local_processing_is_also_late():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)

    result = builder.ingest_trade(
        _trade("source-late", 59, "100"),
        received_at=BASE_TIME + timedelta(seconds=64),
        source_published_at=BASE_TIME + timedelta(seconds=63),
    )

    assert result.accepted is False
    assert result.late_after_close is True
    assert builder.dedup_telemetry()["late_deadline"] == 1
    assert builder.drain_repair_events()[0].reason == "late_after_close"


def test_source_publication_time_must_be_timezone_aware():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)

    with pytest.raises(ValueError, match="source_published_at must be timezone-aware"):
        builder.ingest_trade(
            _trade("naive-source", 59, "100"),
            received_at=BASE_TIME + timedelta(seconds=61),
            source_published_at=datetime(2026, 7, 12, 12, 1),
        )


def test_source_publication_time_cannot_reopen_an_already_published_bucket():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    builder.restore_closed(ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=int(BASE_TIME.timestamp()),
        open=Decimal("100"),
        high=Decimal("100"),
        low=Decimal("100"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    ))

    result = builder.ingest_trade(
        _trade("published", 59, "101"),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=61),
    )

    assert result.late_after_close is True
    telemetry = builder.dedup_telemetry()
    assert telemetry["late_published_source_timely"] == 1
    assert telemetry["late_published_source_late"] == 0
    assert telemetry["late_deadline"] == 0
    assert builder.drain_repair_events()[0].reason == "late_after_close"


def test_published_bucket_records_source_late_rejection_separately():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    builder.restore_closed(ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=int(BASE_TIME.timestamp()),
        open=Decimal("100"),
        high=Decimal("100"),
        low=Decimal("100"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    ))

    result = builder.ingest_trade(
        _trade("published-source-late", 59, "101"),
        received_at=BASE_TIME + timedelta(seconds=64),
        source_published_at=BASE_TIME + timedelta(seconds=63),
    )

    assert result.late_after_close is True
    telemetry = builder.dedup_telemetry()
    assert telemetry["late_published_source_timely"] == 0
    assert telemetry["late_published_source_late"] == 1
    assert telemetry["late_deadline"] == 0
    assert telemetry["late_after_close"] == sum(
        telemetry[key]
        for key in ("late_published_source_timely", "late_published_source_late", "late_deadline")
    )


def test_source_publication_time_does_not_weaken_local_future_skew_guard():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2, max_future_skew_seconds=5)

    result = builder.ingest_trade(
        _trade("future-source", 3600, "100"),
        received_at=BASE_TIME,
        source_published_at=BASE_TIME + timedelta(seconds=3600),
    )

    assert result.future_skew is True
    assert builder.drain_repair_events()[0].reason == "future_skew"


def test_trade_past_deadline_is_rejected_even_if_close_sweep_was_delayed():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)

    result = builder.ingest_trade(
        _trade("late", 20, "100"),
        received_at=BASE_TIME + timedelta(seconds=70),
    )

    assert result.late_after_close is True
    assert builder.close_ready(now=BASE_TIME + timedelta(seconds=70)) == ()


def test_trade_at_exact_deadline_records_deadline_late_cause():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)

    result = builder.ingest_trade(
        _trade("at-deadline", 59, "100"),
        received_at=BASE_TIME + timedelta(seconds=62),
        source_published_at=BASE_TIME + timedelta(seconds=62),
    )

    assert result.late_after_close is True
    telemetry = builder.dedup_telemetry()
    assert telemetry["late_deadline"] == 1
    assert telemetry["late_published_source_timely"] == 0
    assert telemetry["late_published_source_late"] == 0


def test_future_dated_trade_is_quarantined_without_creating_open_bucket():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2, max_future_skew_seconds=5)

    result = builder.ingest_trade(
        _trade("future", 3600, "100"),
        received_at=BASE_TIME,
    )

    assert result.accepted is False
    assert result.future_skew is True
    assert builder.close_ready(now=BASE_TIME + timedelta(hours=2)) == ()
    assert builder.drain_repair_events()[0].reason == "future_skew"


def test_equal_timestamp_numeric_trade_ids_use_numeric_order():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    timestamp = 10

    builder.ingest_trade(_trade("10", timestamp, "100"), received_at=BASE_TIME + timedelta(seconds=11))
    builder.ingest_trade(_trade("9", timestamp, "90"), received_at=BASE_TIME + timedelta(seconds=11))
    candle = builder.close_ready(now=BASE_TIME + timedelta(seconds=62))[0]

    assert candle.open == Decimal("90")
    assert candle.close == Decimal("100")


def test_restored_closed_boundary_rejects_restart_time_late_trade():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    restored = ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=int(BASE_TIME.timestamp()),
        open=Decimal("100"),
        high=Decimal("100"),
        low=Decimal("100"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    )

    builder.restore_closed(restored)
    result = builder.ingest_trade(_trade("late", 30, "101"), received_at=BASE_TIME + timedelta(seconds=90))

    assert result.late_after_close is True
    assert builder.close_ready(now=BASE_TIME + timedelta(seconds=90)) == ()


def test_close_ready_can_be_limited_to_products_owned_by_one_shard():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    btc = _trade("btc", 1, "100")
    eth = TradeEvent(
        product_id="ETH-USD",
        trade_id="eth",
        price=Decimal("200"),
        size=Decimal("1"),
        side="BUY",
        event_time=BASE_TIME + timedelta(seconds=1),
        sequence_num=None,
    )
    builder.ingest_trade(btc, received_at=BASE_TIME + timedelta(seconds=1))
    builder.ingest_trade(eth, received_at=BASE_TIME + timedelta(seconds=1))

    btc_closed = builder.close_ready(
        now=BASE_TIME + timedelta(seconds=62),
        product_ids=("BTC-USD",),
    )

    assert [candle.product_id for candle in btc_closed] == ["BTC-USD"]
    assert [candle.product_id for candle in builder.close_ready(now=BASE_TIME + timedelta(seconds=62))] == [
        "ETH-USD",
    ]


def test_quarantine_open_drops_only_disconnected_shard_products():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    builder.ingest_trade(_trade("btc", 1, "100"), received_at=BASE_TIME + timedelta(seconds=1))
    eth = TradeEvent(
        product_id="ETH-USD",
        trade_id="eth",
        price=Decimal("200"),
        size=Decimal("1"),
        side="BUY",
        event_time=BASE_TIME + timedelta(seconds=1),
        sequence_num=None,
    )
    builder.ingest_trade(eth, received_at=BASE_TIME + timedelta(seconds=1))

    assert builder.quarantine_open(("BTC-USD",)) == (("BTC-USD", int(BASE_TIME.timestamp())),)

    closed = builder.close_ready(now=BASE_TIME + timedelta(seconds=62))
    assert [candle.product_id for candle in closed] == ["ETH-USD"]


def test_readiness_scans_treat_set_and_tuple_product_ids_identically():
    first = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    second = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    for builder in (first, second):
        builder.ingest_trade(_trade("btc", 1, "100"), received_at=BASE_TIME + timedelta(seconds=1))
    now = BASE_TIME + timedelta(seconds=62)

    assert first.close_ready(now=now, product_ids={"BTC-USD"}) == second.close_ready(
        now=now, product_ids=("BTC-USD",)
    )
    assert first.preview_ready(now=now, product_ids={"BTC-USD"}) == second.preview_ready(
        now=now, product_ids=("BTC-USD",)
    )


def test_readiness_scans_track_minimum_deadline_and_skip_early_calls():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    builder.ingest_trade(_trade("btc", 1, "100"), received_at=BASE_TIME + timedelta(seconds=1))

    bucket_start = int(BASE_TIME.timestamp()) // 60 * 60
    assert builder._min_preview_deadline == bucket_start + 60 + 2

    assert builder.preview_ready(now=BASE_TIME + timedelta(seconds=30)) == ()
    assert builder.close_ready(now=BASE_TIME + timedelta(seconds=30)) == ()
    assert builder._min_preview_deadline == bucket_start + 60 + 2

    now = BASE_TIME + timedelta(seconds=95)
    assert [c.product_id for c in builder.preview_ready(now=now)] == ["BTC-USD"]
    assert [c.product_id for c in builder.close_ready(now=now)] == ["BTC-USD"]
    assert builder._min_preview_deadline is None


# --- preview_ready cache: unchanged buckets must not be re-sorted per call ---

def _pt(product: str, trade_id: str, seconds: float, price: str) -> TradeEvent:
    return TradeEvent(
        product_id=product, trade_id=trade_id, price=Decimal(price), size=Decimal("1"),
        side="BUY", event_time=BASE_TIME + timedelta(seconds=seconds), sequence_num=None,
    )


def _ingest(builder, trade):
    return builder.ingest_trade(trade, received_at=trade.event_time + timedelta(seconds=1))


PREVIEW_NOW = BASE_TIME + timedelta(seconds=63)


def test_preview_ready_repeated_calls_return_equal_candles():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2, close_settle_delay_seconds=5)
    for product in ("ETH-USD", "BTC-USD"):
        _ingest(builder, _pt(product, "2", 20, "101"))
        _ingest(builder, _pt(product, "1", 10, "99"))
    first = builder.preview_ready(now=PREVIEW_NOW)
    assert [c.product_id for c in first] == ["BTC-USD", "ETH-USD"]
    assert builder.preview_ready(now=PREVIEW_NOW) == first
    only = builder.preview_ready(now=PREVIEW_NOW, product_ids=["ETH-USD"])
    assert only == (first[1],)


def test_preview_ready_deadline_not_reached_is_empty():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    _ingest(builder, _pt("BTC-USD", "1", 10, "99"))
    assert builder.preview_ready(now=BASE_TIME + timedelta(seconds=61)) == ()


def test_preview_ready_reflects_trade_added_after_preview():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2, close_settle_delay_seconds=5)
    _ingest(builder, _pt("BTC-USD", "1", 10, "99"))
    before = builder.preview_ready(now=PREVIEW_NOW)[0]
    assert before.trade_count == 1 and before.close == Decimal("99")
    _ingest(builder, _pt("BTC-USD", "2", 30, "120"))
    after = builder.preview_ready(now=PREVIEW_NOW)[0]
    assert after.trade_count == 2
    assert after.close == Decimal("120") and after.high == Decimal("120")
    assert builder.close_ready(now=BASE_TIME + timedelta(seconds=70))[0] == after


def test_preview_ready_duplicate_trade_id_does_not_change_candle():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2, close_settle_delay_seconds=5)
    _ingest(builder, _pt("BTC-USD", "1", 10, "99"))
    before = builder.preview_ready(now=PREVIEW_NOW)
    result = _ingest(builder, _pt("BTC-USD", "1", 12, "500"))
    assert result.duplicate
    assert builder.preview_ready(now=PREVIEW_NOW) == before


def test_preview_ready_non_numeric_trade_ids_sort_after_numeric():
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2, close_settle_delay_seconds=5)
    _ingest(builder, _pt("BTC-USD", "abc", 10, "50"))
    _ingest(builder, _pt("BTC-USD", "7", 10, "60"))
    candle = builder.preview_ready(now=PREVIEW_NOW)[0]
    assert candle.open == Decimal("60") and candle.close == Decimal("50")


def test_preview_ready_does_not_resort_unchanged_buckets(monkeypatch):
    from app.market_stream import candle_builder

    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2, close_settle_delay_seconds=5)
    for product in ("BTC-USD", "ETH-USD"):
        for i in range(5):
            _ingest(builder, _pt(product, str(i + 1), 10 + i, "100"))
    calls = []
    real = candle_builder._trade_sort_key
    monkeypatch.setattr(candle_builder, "_trade_sort_key", lambda t: calls.append(1) or real(t))
    builder.preview_ready(now=PREVIEW_NOW)
    first_calls = len(calls)
    assert first_calls == 10
    for _ in range(5):
        builder.preview_ready(now=PREVIEW_NOW)
    assert len(calls) == first_calls
    _ingest(builder, _pt("BTC-USD", "9", 40, "130"))
    builder.preview_ready(now=PREVIEW_NOW)
    assert len(calls) == first_calls + 6
