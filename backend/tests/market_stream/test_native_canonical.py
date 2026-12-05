"""Native-candle canonical (T-cutover2, epoch 3): exchange-native candle wins.

Contract (design doc native_canonical_design.md in the zenith-probe checkout, not in this repo,
Louis seq1031 "exchange's own candle should always win",
seq1038 "Exchange at close"): behind STREAM_NATIVE_CANONICAL, default OFF.
Flag-off behavior is byte-identical to current; flag-on paths are new.
"""

import json
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zlib import crc32

import pytest

from app.config import Settings
from app.market_stream.candle_encoding import _encode_candle, _encode_fields
from app.market_stream.checkpoint import CheckpointError, _decode_candle
from app.market_stream.close_finalizer import (
    CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
    CanonicalCloseFinalizer,
    _PendingCanonicalClose,
)
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.gap_repair import BoundedCandleBackfill, RequirementBackfillResult
from app.market_stream.models import ClosedCandle
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.supervisor import CoinbaseStreamSupervisor
from app.utils.candle_utils import NATIVE_TIMEFRAMES, SYNTHETIC_TIMEFRAMES, TIMEFRAME_MAP


def _candle(
    *,
    product_id="BTC-USD",
    timeframe="FIVE_MINUTE",
    start=1767268800,
    close="100",
    volume="2",
    trade_count=1,
    synthetic=False,
    exchange_native=False,
):
    close_d = Decimal(close)
    return ClosedCandle(
        product_id=product_id,
        timeframe=timeframe,
        start=start,
        open=Decimal("99"),
        high=max(Decimal("101"), close_d),
        low=min(Decimal("98"), close_d),
        close=close_d,
        volume=Decimal(volume),
        trade_count=trade_count,
        _synthetic=synthetic,
        _exchange_native=exchange_native,
    )


def _native_result(completed, *, request_count=1, errors=None):
    return RequirementBackfillResult(
        completed=completed, deferred=(), errors=errors or {}, request_count=request_count,
    )


def _fake_backfill(result=None, calls=None):
    recorded = [] if calls is None else calls
    backfill = SimpleNamespace(max_requests_per_run=100)

    async def _run(requirements, **kwargs):
        recorded.append((dict(requirements), kwargs.get("end")))
        if callable(result):
            return result(dict(requirements))
        return result

    backfill.backfill_requirements = _run
    return backfill, recorded


def _native_settle(timeframe):
    return 180 if TIMEFRAME_MAP[timeframe] >= 3600 else CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS


def _native_ready_at(product_id, timeframe, window_start):
    interval = TIMEFRAME_MAP[timeframe]
    jitter = crc32(f"{product_id}:{timeframe}".encode()) % 300
    return datetime.fromtimestamp(window_start + interval + _native_settle(timeframe) + jitter, tz=timezone.utc)


def test_native_timeframes_equal_all_non_synthetic():
    assert NATIVE_TIMEFRAMES == set(TIMEFRAME_MAP) - set(SYNTHETIC_TIMEFRAMES)
    assert "ONE_MINUTE" in NATIVE_TIMEFRAMES
    assert "FIVE_MINUTE" in NATIVE_TIMEFRAMES and "ONE_DAY" in NATIVE_TIMEFRAMES
    assert "THREE_MINUTE" not in NATIVE_TIMEFRAMES and "FOUR_HOUR" not in NATIVE_TIMEFRAMES


def test_closed_candle_exchange_native_defaults_false_and_validates_bool():
    assert _candle()._exchange_native is False
    assert _candle(exchange_native=True)._exchange_native is True
    with pytest.raises(ValueError):
        _candle(exchange_native="yes")


def test_encode_omits_e_when_false_and_matches_legacy_bytes():
    candle = _candle()
    expected = json.dumps(
        {
            "v": 2, "s": candle.start, "o": "99", "h": "101", "l": "98",
            "c": "100", "q": "2", "n": 1, "x": False, "xn": 0, "xt": 0,
        },
        separators=(",", ":"),
    )
    assert _encode_candle(candle) == expected
    assert '"e"' not in _encode_candle(candle)


def test_encode_emits_e_only_when_true_and_cache_keys_it():
    assert '"e":true' in _encode_candle(_candle(exchange_native=True))
    assert _encode_fields(
        60, "99", "101", "98", "100", "2", 1, False, 0, 0,
    ) == _encode_fields(60, "99", "101", "98", "100", "2", 1, False, 0, 0, False)
    assert _encode_fields(
        60, "99", "101", "98", "100", "2", 1, False, 0, 0, True,
    ) != _encode_fields(60, "99", "101", "98", "100", "2", 1, False, 0, 0, False)


def test_decode_legacy_checkpoint_without_e_is_provisional():
    raw = json.dumps(
        {
            "v": 2, "s": 1767268800, "o": "99", "h": "101", "l": "98",
            "c": "100", "q": "2", "n": 1, "x": False, "xn": 0, "xt": 0,
        }
    )
    assert _decode_candle("BTC-USD", "FIVE_MINUTE", raw)._exchange_native is False


def test_decode_e_true_round_trip_and_rejects_non_bool():
    encoded = _encode_candle(_candle(exchange_native=True))
    assert _decode_candle("BTC-USD", "FIVE_MINUTE", encoded)._exchange_native is True
    bad = json.dumps(
        {
            "v": 2, "s": 1767268800, "o": "99", "h": "101", "l": "98",
            "c": "100", "q": "2", "n": 1, "x": False, "xn": 0, "xt": 0, "e": 1,
        }
    )
    with pytest.raises(CheckpointError):
        _decode_candle("BTC-USD", "FIVE_MINUTE", bad)


def test_native_canonical_flags_default_off():
    assert StreamMarketDataConfig().native_canonical_enabled is False
    assert Settings().stream_native_canonical is False
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    assert pipeline._native_canonical_enabled is False
    finalizer = CanonicalCloseFinalizer(BoundedCandleBackfill(fetch_candles=AsyncMock()))
    assert finalizer._native_canonical_enabled is False
    assert BoundedCandleBackfill(fetch_candles=AsyncMock())._native_canonical_enabled is False
    with pytest.raises(ValueError):
        StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock(), native_canonical_enabled="yes")
    with pytest.raises(ValueError):
        CanonicalCloseFinalizer(BoundedCandleBackfill(fetch_candles=AsyncMock()), native_canonical_enabled=1)
    with pytest.raises(ValueError):
        BoundedCandleBackfill(fetch_candles=AsyncMock(), native_canonical_enabled="yes")


def test_config_from_settings_reads_stream_native_canonical():
    base = dict(
        stream_market_data_enabled=True, stream_shadow_mode=True, stream_shadow_evaluation_enabled=False,
        stream_execution_enabled=False, stream_connection_shards=12, stream_evaluation_workers=8,
        stream_market_trade_sources=2, stream_subscribe_chunk_size=50, stream_subscribe_delay_seconds=0.25,
        stream_allowed_lateness_seconds=1.5, stream_repair_interval_seconds=60,
        stream_subscription_reconcile_seconds=60, stream_product_reconcile_seconds=3600,
        stream_stale_after_seconds=10, stream_reconnect_max_seconds=60, stream_parity_sample_size=20,
        stream_canonical_close_requests_per_minute=48, stream_rest_profile="conservative",
        get_stream_canary_bot_ids=lambda: (), get_stream_canary_routes=lambda: (),
        get_stream_acceptance_routes=lambda: (),
    )
    assert StreamMarketDataConfig.from_settings(SimpleNamespace(**base)).native_canonical_enabled is False
    assert (
        StreamMarketDataConfig.from_settings(
            SimpleNamespace(**{**base, "stream_native_canonical": True})
        ).native_canonical_enabled
        is True
    )
    assert Settings(stream_native_canonical=True).stream_native_canonical is True


def _one_minute(start, *, close="100", volume="2"):
    close_d = Decimal(close)
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("99"),
        high=max(Decimal("101"), close_d),
        low=min(Decimal("98"), close_d),
        close=close_d,
        volume=Decimal(volume),
        trade_count=1,
    )


async def _pipeline_with_rolled_fives(*, minutes=10, native=True):
    base = (1767268800 // 300) * 300
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), native_canonical_enabled=native,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): minutes, ("BTC-USD", "FIVE_MINUTE"): 2})
    raw = tuple(_one_minute(base + index * 60, close=str(100 + index)) for index in range(minutes))
    observed = datetime.fromtimestamp(base + minutes * 60 + 5, tz=timezone.utc)
    await pipeline.apply_backfill({("BTC-USD", "ONE_MINUTE"): raw}, recorded_at=observed, repair_fences={})
    await pipeline.process_trades((), received_at=observed, product_ids=("BTC-USD",))
    return pipeline, base, observed


@pytest.mark.asyncio
async def test_flag_off_canonical_rollup_still_overwrites_provisional():
    pipeline, base, observed = await _pipeline_with_rolled_fives(native=False)
    before = pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
    assert len(before) == 2 and all(not candle._exchange_native for candle in before)
    correction = replace(
        pipeline.store.get_history("BTC-USD", "ONE_MINUTE")[4], volume=Decimal("99"),
    )

    published = await pipeline.apply_canonical_backfill(
        {("BTC-USD", "ONE_MINUTE"): (correction,)}, recorded_at=observed,
    )

    after = pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
    assert after[0].volume != before[0].volume
    assert any(candle.start == after[0].start for candle in published)


@pytest.mark.asyncio
async def test_rollup_never_overwrites_exchange_native_candle():
    pipeline, base, observed = await _pipeline_with_rolled_fives(native=True)
    native_five = replace(pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")[-1], _exchange_native=True)
    pipeline.store.replace_history(
        tuple(
            native_five if candle.start == native_five.start else candle
            for candle in pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
        ),
        recorded_at=observed,
        repaired_starts=set(),
    )
    correction = replace(
        pipeline.store.get_history("BTC-USD", "ONE_MINUTE")[-1], volume=Decimal("99"),
    )

    published = await pipeline.apply_canonical_backfill(
        {("BTC-USD", "ONE_MINUTE"): (correction,)}, recorded_at=observed,
    )

    after = pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
    assert after[-1] == native_five
    assert all(candle.start != native_five.start for candle in published)


@pytest.mark.asyncio
async def test_canonical_rollup_skips_native_but_rebuilds_synthetic_three_minute():
    base = (1767268800 // 300) * 300
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), native_canonical_enabled=True,
    )
    pipeline.configure_requirements(
        {("BTC-USD", "ONE_MINUTE"): 10, ("BTC-USD", "THREE_MINUTE"): 4, ("BTC-USD", "FIVE_MINUTE"): 2},
    )
    raw = tuple(_one_minute(base + index * 60, close=str(100 + index)) for index in range(10))
    observed = datetime.fromtimestamp(base + 605, tz=timezone.utc)
    await pipeline.apply_backfill({("BTC-USD", "ONE_MINUTE"): raw}, recorded_at=observed, repair_fences={})
    await pipeline.process_trades((), received_at=observed, product_ids=("BTC-USD",))
    native_five = replace(
        pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")[-1], _exchange_native=True,
    )
    pipeline.store.replace_history(
        tuple(
            native_five if candle.start == native_five.start else candle
            for candle in pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
        ),
        recorded_at=observed,
        repaired_starts=set(),
    )
    before_three = pipeline.store.get_history("BTC-USD", "THREE_MINUTE")
    assert len(before_three) == 3
    # Correct a 1m inside the latest 3m window and the latest 5m window.
    correction = replace(
        next(candle for candle in pipeline.store.get_history("BTC-USD", "ONE_MINUTE") if candle.start == base + 420),
        volume=Decimal("77"),
    )

    await pipeline.apply_canonical_backfill({("BTC-USD", "ONE_MINUTE"): (correction,)}, recorded_at=observed)

    after_three = pipeline.store.get_history("BTC-USD", "THREE_MINUTE")
    assert after_three[-1].volume != before_three[-1].volume
    assert pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")[-1] == native_five


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [True, False])
async def test_provenance_check_before_replace_history(native):
    """The design's explicit seq1031 check: an exchange-native stored candle
    survives a canonical re-roll when the flag is on, and is replaced (status
    quo) when the flag is off."""
    base = (1767268800 // 300) * 300
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), native_canonical_enabled=native,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 6, ("BTC-USD", "THREE_MINUTE"): 2})
    raw = tuple(_one_minute(base + index * 60, close=str(100 + index)) for index in range(6))
    observed = datetime.fromtimestamp(base + 365, tz=timezone.utc)
    await pipeline.apply_backfill({("BTC-USD", "ONE_MINUTE"): raw}, recorded_at=observed, repair_fences={})
    await pipeline.process_trades((), received_at=observed, product_ids=("BTC-USD",))
    assert len(pipeline.store.get_history("BTC-USD", "THREE_MINUTE")) == 2
    stamped = replace(pipeline.store.get_history("BTC-USD", "THREE_MINUTE")[-1], _exchange_native=True)
    pipeline.store.replace_history(
        tuple(
            stamped if candle.start == stamped.start else candle
            for candle in pipeline.store.get_history("BTC-USD", "THREE_MINUTE")
        ),
        recorded_at=observed,
        repaired_starts=set(),
    )
    correction = replace(
        next(candle for candle in pipeline.store.get_history("BTC-USD", "ONE_MINUTE") if candle.start == base + 240),
        volume=Decimal("77"),
    )

    published = await pipeline.apply_canonical_backfill(
        {("BTC-USD", "ONE_MINUTE"): (correction,)}, recorded_at=observed,
    )

    after = pipeline.store.get_history("BTC-USD", "THREE_MINUTE")[-1]
    if native:
        assert after == stamped
        # Kept, not replaced: anything published for the window is value-equal.
        assert all(candle == stamped for candle in published if candle.start == stamped.start)
    else:
        assert after != stamped and after.volume != stamped.volume


@pytest.mark.asyncio
async def test_apply_backfill_stamps_native_rest_and_wins_settled_window():
    pipeline, base, observed = await _pipeline_with_rolled_fives(native=True)
    provisional = pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
    ws1, ws2 = provisional[0].start, provisional[1].start
    rest = replace(provisional[1], close=Decimal("105"), volume=Decimal("9"))
    settled = datetime.fromtimestamp(ws2 + 300 + 120 + 5, tz=timezone.utc)

    await pipeline.apply_backfill(
        {("BTC-USD", "FIVE_MINUTE"): (rest,)},
        recorded_at=settled,
        repair_fences={("BTC-USD", "FIVE_MINUTE"): ws1},
    )

    stored = pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
    assert stored[0] == provisional[0]
    assert stored[1].close == Decimal("105") and stored[1]._exchange_native is True
    assert pipeline._authoritative_candles[("BTC-USD", "FIVE_MINUTE")][ws2] == stored[1]


@pytest.mark.asyncio
async def test_apply_backfill_flag_off_keeps_live_close_over_rest():
    pipeline, base, observed = await _pipeline_with_rolled_fives(native=False)
    provisional = pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
    ws1, ws2 = provisional[0].start, provisional[1].start
    rest = replace(provisional[1], close=Decimal("105"), volume=Decimal("9"))
    settled = datetime.fromtimestamp(ws2 + 300 + 120 + 5, tz=timezone.utc)

    await pipeline.apply_backfill(
        {("BTC-USD", "FIVE_MINUTE"): (rest,)},
        recorded_at=settled,
        repair_fences={("BTC-USD", "FIVE_MINUTE"): ws1},
    )

    stored = pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
    assert stored[1] == provisional[1]
    assert ws2 not in pipeline._authoritative_candles.get(("BTC-USD", "FIVE_MINUTE"), {})


@pytest.mark.asyncio
async def test_apply_backfill_native_rest_loses_unsettled_window():
    pipeline, base, observed = await _pipeline_with_rolled_fives(native=True)
    provisional = pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
    ws1, ws2 = provisional[0].start, provisional[1].start
    rest = replace(provisional[1], close=Decimal("105"), volume=Decimal("9"))
    unsettled = datetime.fromtimestamp(ws2 + 300 + 10, tz=timezone.utc)

    await pipeline.apply_backfill(
        {("BTC-USD", "FIVE_MINUTE"): (rest,)},
        recorded_at=unsettled,
        repair_fences={("BTC-USD", "FIVE_MINUTE"): ws1},
    )

    assert pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")[1] == provisional[1]


def test_gap_repair_native_targets_keep_native_granularity_when_flag_on():
    repair_off = BoundedCandleBackfill(fetch_candles=AsyncMock())
    repair_on = BoundedCandleBackfill(fetch_candles=AsyncMock(), native_canonical_enabled=True)
    five = dict(product_id="BTC-USD", timeframe="FIVE_MINUTE", lookback=2, end=1800, gap_anchor=1500)
    assert repair_off._plan_source(**five).source_timeframe == "ONE_MINUTE"
    assert repair_on._plan_source(**five).source_timeframe == "FIVE_MINUTE"
    ten = dict(product_id="BTC-USD", timeframe="TEN_MINUTE", lookback=1, end=3600, gap_anchor=3000)
    assert repair_off._plan_source(**ten).source_timeframe == "ONE_MINUTE"
    assert repair_on._plan_source(**ten).source_timeframe == "FIVE_MINUTE"
    four_hour = dict(product_id="BTC-USD", timeframe="FOUR_HOUR", lookback=1, end=28800, gap_anchor=14400)
    assert repair_on._plan_source(**four_hour).source_timeframe == "ONE_HOUR"


@pytest.mark.asyncio
async def test_restore_reseeds_authoritative_only_from_exchange_native_when_flag_on():
    base = (1767268800 // 300) * 300
    native_five = _candle(start=base, exchange_native=True)
    for native in (True, False):
        checkpoints = AsyncMock()
        checkpoints.load_checkpoint = AsyncMock(return_value=None)
        checkpoints.load_history = AsyncMock(side_effect=[[native_five], ()])
        pipeline = StreamCandlePipeline(
            redis=AsyncMock(), checkpoint_store=checkpoints, native_canonical_enabled=native,
        )
        pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 2, ("BTC-USD", "FIVE_MINUTE"): 1})

        restored = await pipeline.restore(("BTC-USD",), started_at=datetime.fromtimestamp(base, tz=timezone.utc))

        assert restored == 1
        proof = pipeline._authoritative_candles.get(("BTC-USD", "FIVE_MINUTE"), {})
        if native:
            assert proof[base] == native_five
        else:
            assert proof == {}


NOW_5M = datetime(2026, 1, 5, 12, 7, tzinfo=timezone.utc)
WS_5M = (int(NOW_5M.timestamp()) // 300) * 300 - 300


def _make_ready(finalizer, *, now=NOW_5M):
    for key, pending in list(finalizer._pending.items()):
        if key[1] != "ONE_MINUTE":
            finalizer._pending[key] = replace(pending, ready_at=now)


def test_queue_native_closes_enqueues_last_closed_window():
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=AsyncMock()), native_canonical_enabled=True,
    )
    provisional = _candle(start=WS_5M)

    finalizer.queue_native_closes({("BTC-USD", "FIVE_MINUTE"): provisional}, now=NOW_5M)

    key = ("BTC-USD", "FIVE_MINUTE", WS_5M)
    assert set(finalizer._pending) == {key}
    assert finalizer._pending[key].candle == provisional
    assert finalizer._pending[key].ready_at == _native_ready_at("BTC-USD", "FIVE_MINUTE", WS_5M)
    finalizer.queue_native_closes({("BTC-USD", "FIVE_MINUTE"): provisional}, now=NOW_5M)
    assert set(finalizer._pending) == {key}


def test_queue_native_closes_skips_settled_native_and_uses_marker():
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=AsyncMock()), native_canonical_enabled=True,
    )
    settled = _candle(start=WS_5M, exchange_native=True)
    finalizer.queue_native_closes({("BTC-USD", "FIVE_MINUTE"): settled}, now=NOW_5M)
    assert finalizer._pending == {}

    finalizer.queue_native_closes({("BTC-USD", "FIVE_MINUTE"): None}, now=NOW_5M)
    key = ("BTC-USD", "FIVE_MINUTE", WS_5M)
    marker = finalizer._pending[key]
    assert marker.reference_only is True and marker.candle.start == WS_5M

    other = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=AsyncMock()), native_canonical_enabled=True,
    )
    other.queue_native_closes({("BTC-USD", "FIVE_MINUTE"): _candle(start=WS_5M - 300)}, now=NOW_5M)
    assert other._pending[key].reference_only is True
    other.queue_native_closes({("BTC-USD", "ONE_MINUTE"): None}, now=NOW_5M)
    assert set(other._pending) == {key}
    with pytest.raises(ValueError):
        other.queue_native_closes(
            {("BTC-USD", "FIVE_MINUTE"): None}, now=datetime(2026, 1, 5, 12, 7),
        )
    with pytest.raises(ValueError):
        other.queue_native_closes({("BTC-USD", "NOPE"): None}, now=NOW_5M)


@pytest.mark.asyncio
async def test_finalize_native_close_fetches_native_granularity():
    ref = _candle(start=WS_5M, close="105", exchange_native=True)
    backfill, calls = _fake_backfill(_native_result({("BTC-USD", "FIVE_MINUTE"): (ref,)}))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0, native_canonical_enabled=True)
    provisional = _candle(start=WS_5M)
    finalizer.queue_native_closes({("BTC-USD", "FIVE_MINUTE"): provisional}, now=NOW_5M)
    _make_ready(finalizer)

    result = await finalizer.finalize_ready_candles(now=NOW_5M)

    assert calls == [({("BTC-USD", "FIVE_MINUTE"): 1}, WS_5M + 300)]
    assert result.finalized == (ref,)
    assert result.comparisons == ((provisional, ref),)


@pytest.mark.asyncio
async def test_finalizer_serves_one_minute_first_and_caps_native_share():
    s1m = (int(NOW_5M.timestamp()) // 60) * 60 - 60
    ws1h = (int(NOW_5M.timestamp()) // 3600) * 3600 - 3600
    ref1m = _one_minute(s1m, close="101")
    ref1h = _candle(timeframe="ONE_HOUR", start=ws1h, close="105", exchange_native=True)

    def _route(requirements):
        if ("BTC-USD", "ONE_MINUTE") in requirements:
            return _native_result({("BTC-USD", "ONE_MINUTE"): (ref1m,)}, request_count=1)
        if ("BTC-USD", "ONE_HOUR") in requirements:
            return _native_result({("BTC-USD", "ONE_HOUR"): (ref1h,)}, request_count=5)
        raise AssertionError(requirements)

    backfill, calls = _fake_backfill(_route)
    finalizer = CanonicalCloseFinalizer(
        backfill, settle_delay_seconds=0, max_requests_per_minute=10, native_canonical_enabled=True,
    )
    finalizer.queue_canonical_closes((_one_minute(s1m),), queued_at=NOW_5M)
    finalizer.queue_native_closes(
        {("BTC-USD", "FIVE_MINUTE"): _candle(start=WS_5M), ("BTC-USD", "ONE_HOUR"): _candle(
            timeframe="ONE_HOUR", start=ws1h,
        )},
        now=NOW_5M,
    )
    _make_ready(finalizer)

    result = await finalizer.finalize_ready_candles(now=NOW_5M)

    assert [requirements for requirements, _end in calls] == [
        {("BTC-USD", "ONE_MINUTE"): 1},
        {("BTC-USD", "ONE_HOUR"): 1},
    ]
    assert ref1m in result.finalized and ref1h in result.finalized
    assert ("BTC-USD", "FIVE_MINUTE", WS_5M) in finalizer._pending
    assert ("BTC-USD", "FIVE_MINUTE", WS_5M) not in result.deferred


@pytest.mark.asyncio
async def test_quiet_native_window_publishes_flat_exchange_attested_candle():
    prior = _candle(start=WS_5M - 300, close="103", exchange_native=True)
    backfill, _calls = _fake_backfill(_native_result(
        {}, errors={("BTC-USD", "FIVE_MINUTE"): "REST backfill returned no candles for BTC-USD"},
    ))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0, native_canonical_enabled=True)
    finalizer.seed_canonical_priors([prior])
    finalizer.queue_native_closes({("BTC-USD", "FIVE_MINUTE"): None}, now=NOW_5M)
    _make_ready(finalizer)

    result = await finalizer.finalize_ready_candles(now=NOW_5M)

    assert len(result.finalized) == 1
    flat = result.finalized[0]
    assert (flat.product_id, flat.timeframe, flat.start) == ("BTC-USD", "FIVE_MINUTE", WS_5M)
    assert flat.open == flat.high == flat.low == flat.close == Decimal("103")
    assert flat.volume == 0 and flat.trade_count == 0
    assert flat._synthetic is True and flat._exchange_native is True
    assert result.comparisons == () and finalizer._pending == {}


@pytest.mark.asyncio
async def test_quiet_native_window_without_prior_stays_deferred():
    backfill, _calls = _fake_backfill(_native_result(
        {}, errors={("ETH-USD", "FIVE_MINUTE"): "REST backfill returned no candles for ETH-USD"},
    ))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0, native_canonical_enabled=True)
    finalizer.queue_native_closes({("ETH-USD", "FIVE_MINUTE"): None}, now=NOW_5M)
    _make_ready(finalizer)

    first = await finalizer.finalize_ready_candles(now=NOW_5M)

    assert first.finalized == ()
    assert first.deferred == (("ETH-USD", "FIVE_MINUTE", WS_5M),)
    assert ("ETH-USD", "FIVE_MINUTE", WS_5M) in finalizer._pending


@pytest.mark.asyncio
async def test_apply_native_backfill_stamps_native_and_rolls_synthetic_child():
    base = (1767268800 // 14400) * 14400
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), native_canonical_enabled=True,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_HOUR"): 4, ("BTC-USD", "FOUR_HOUR"): 1})
    hours = tuple(
        ClosedCandle(
            product_id="BTC-USD", timeframe="ONE_HOUR", start=base + index * 3600,
            open=Decimal("99"), high=Decimal(str(101 + index)), low=Decimal("98"),
            close=Decimal(str(100 + index)), volume=Decimal("7"), trade_count=3,
        )
        for index in range(4)
    )
    recorded_at = datetime.fromtimestamp(base + 4 * 3600 + 200, tz=timezone.utc)

    published = await pipeline.apply_native_backfill({("BTC-USD", "ONE_HOUR"): hours}, recorded_at=recorded_at)

    stored_hours = pipeline.store.get_history("BTC-USD", "ONE_HOUR")
    assert [candle.start for candle in stored_hours] == [candle.start for candle in hours]
    assert all(candle._exchange_native for candle in stored_hours)
    children = [candle for candle in published if candle.timeframe == "FOUR_HOUR"]
    assert len(children) == 1 and children[0].start == base
    assert children[0]._exchange_native is False
    assert pipeline.store.get_history("BTC-USD", "FOUR_HOUR") == tuple(children)


@pytest.mark.asyncio
async def test_apply_native_backfill_rejects_one_minute_and_empties():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), native_canonical_enabled=True,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 2})
    with pytest.raises(ValueError):
        await pipeline.apply_native_backfill(
            {("BTC-USD", "ONE_MINUTE"): (_one_minute(60),)},
            recorded_at=datetime.fromtimestamp(120, tz=timezone.utc),
        )
    assert await pipeline.apply_native_backfill(
        {}, recorded_at=datetime.fromtimestamp(120, tz=timezone.utc),
    ) == ()


@pytest.mark.asyncio
async def test_supervisor_routes_finalized_native_to_native_backfill():
    published_at = datetime(2026, 8, 9, 13, 20, tzinfo=timezone.utc)
    ws = (int(published_at.timestamp()) // 300) * 300 - 300
    provisional = _candle(start=ws)
    reference = _candle(start=ws, close="105", exchange_native=True)
    reference_backfill = AsyncMock()
    reference_backfill.backfill_requirements = AsyncMock(
        return_value=_native_result({("BTC-USD", "FIVE_MINUTE"): (reference,)}, request_count=1),
    )
    pipeline = AsyncMock()
    pipeline.drain_parity_invalidations.return_value = ()
    pipeline.apply_canonical_backfill.return_value = ()
    pipeline.apply_native_backfill.return_value = (reference,)
    pipeline.native_close_snapshot = MagicMock(return_value={})
    parity = MagicMock()
    parity.canonical_reference_backfill = reference_backfill
    parity.max_requests_per_minute = 1
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, native_canonical_enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=MagicMock(),
        backfill=AsyncMock(),
        parity_service=parity,
        acceptance_tracker=MagicMock(),
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 2, ("BTC-USD", "FIVE_MINUTE"): 2}
    supervisor.canonical_close_finalizer._pending[("BTC-USD", "FIVE_MINUTE", ws)] = _PendingCanonicalClose(
        provisional, published_at,
    )

    await supervisor.finalize_canonical_closes(now=published_at)

    pipeline.native_close_snapshot.assert_called_once()
    pipeline.apply_native_backfill.assert_awaited_once_with(
        {("BTC-USD", "FIVE_MINUTE"): (reference,)},
        recorded_at=published_at,
    )
    pipeline.apply_canonical_backfill.assert_not_awaited()
