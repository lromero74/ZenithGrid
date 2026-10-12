"""Python==Rust parity pins for the native-canonical mirror (T-native-mirror).

Every literal here is ALSO asserted by the Rust side
(backend-rs/src/stream/close_finalizer.rs, pipeline.rs, checkpoint.rs
`native_canonical_parity_tests`). Both suites execute their own real code
against the same vectors, so green on both sides proves Python==Rust on:
pass-sizing math, native-close queueing (jitter/window/ready_at),
end ordering, attested-empty closes, provenance stamping, the snapshot,
and the `e` codec bytes.
"""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from zlib import crc32

from app.market_stream.candle_encoding import _encode_fields
from app.market_stream.checkpoint import _decode_candle
from app.market_stream.close_finalizer import (
    _canonical_pass_budgets,
    _PendingCanonicalClose,
    CanonicalCloseFinalizer,
)
from app.market_stream.gap_repair import RequirementBackfillResult
from app.market_stream.models import ClosedCandle

T12 = datetime(2026, 10, 4, 12, 0, tzinfo=timezone.utc)


def _candle(product_id="BTC-USD", timeframe="FIVE_MINUTE", start=1791114900, close="100"):
    value = Decimal(close)
    return ClosedCandle(
        product_id=product_id, timeframe=timeframe, start=start, open=value,
        high=value, low=value, close=value, volume=Decimal(1), trade_count=1,
    )


def _finalizer():
    return CanonicalCloseFinalizer(
        SimpleNamespace(max_requests_per_run=100), native_canonical_enabled=True,
    )


def test_parity_pass_budgets():
    assert _canonical_pass_budgets(24, native_ends_pending=True) == (12, 12)
    assert _canonical_pass_budgets(24, native_ends_pending=False) == (24, 12)
    assert _canonical_pass_budgets(1, native_ends_pending=True) == (1, 0)


def test_parity_native_queue_math():
    assert crc32(b"BTC-USD:FIVE_MINUTE") == 3485929798
    assert crc32(b"BTC-USD:FIVE_MINUTE") % 300 == 298
    assert crc32(b"ETH-USD:ONE_HOUR") == 898721357
    assert crc32(b"ETH-USD:ONE_HOUR") % 300 == 257

    finalizer = _finalizer()
    finalizer.queue_native_closes(
        {("BTC-USD", "FIVE_MINUTE"): None, ("ETH-USD", "ONE_HOUR"): None}, now=T12,
    )
    btc = finalizer._pending[("BTC-USD", "FIVE_MINUTE", 1791114900)]
    eth = finalizer._pending[("ETH-USD", "ONE_HOUR", 1791111600)]
    assert btc.ready_at == datetime(2026, 10, 4, 12, 6, 58, tzinfo=timezone.utc)
    assert btc.reference_only is True
    assert eth.ready_at == datetime(2026, 10, 4, 12, 7, 17, tzinfo=timezone.utc)
    assert eth.reference_only is True


def test_parity_already_native_windows_are_not_requeued():
    finalizer = _finalizer()
    stored = replace(_candle(), _exchange_native=True)
    finalizer.queue_native_closes({("BTC-USD", "FIVE_MINUTE"): stored}, now=T12)
    assert dict(finalizer._pending) == {}


def test_parity_end_ordering():
    finalizer = _finalizer()

    def pending(timeframe, start):
        return _PendingCanonicalClose(
            _candle("X", timeframe, start), datetime(2020, 1, 1, tzinfo=timezone.utc),
        )

    by_end = {
        1000: [pending("ONE_MINUTE", 940)],
        1200: [pending("FIVE_MINUTE", 900)],
        3600: [pending("ONE_HOUR", 0)],
    }
    assert finalizer._ordered_close_ends(by_end) == [1000, 3600, 1200]


async def test_parity_quiet_native_window_attested():
    async def empty_run(requirements, **kwargs):
        return RequirementBackfillResult(
            completed={}, deferred=tuple(sorted(requirements)),
            errors={key: f"REST backfill returned no candles for {key[0]} {key[1]}"
                    for key in requirements},
            request_count=1,
        )

    backfill = SimpleNamespace(max_requests_per_run=100)
    backfill.backfill_requirements = empty_run
    finalizer = CanonicalCloseFinalizer(backfill, native_canonical_enabled=True)
    prior = replace(_candle(start=1791114600, close="101"), _exchange_native=True)
    assert finalizer.seed_canonical_priors([prior]) == 1
    finalizer.queue_native_closes({("BTC-USD", "FIVE_MINUTE"): None}, now=T12)

    result = await finalizer.finalize_ready_candles(
        now=datetime(2026, 10, 4, 13, 0, tzinfo=timezone.utc))

    assert result.deferred == () and len(result.finalized) == 1
    attested = result.finalized[0]
    assert (attested.product_id, attested.timeframe, attested.start) == (
        "BTC-USD", "FIVE_MINUTE", 1791114900)
    assert (attested.open, attested.high, attested.low, attested.close) == (
        Decimal("101"),) * 4
    assert attested.volume == 0 and attested.trade_count == 0
    assert attested._synthetic is True and attested._exchange_native is True


def test_parity_exchange_native_codec_bytes():
    assert _encode_fields(
        1767268800, "99", "101", "98", "100", "2", 1, False, 0, 0, True,
    ) == ('{"v":2,"s":1767268800,"o":"99","h":"101","l":"98","c":"100",'
          '"q":"2","n":1,"x":false,"xn":0,"xt":0,"e":true}')
    assert _encode_fields(
        1767268800, "99", "101", "98", "100", "2", 1, False, 0, 0, False,
    ) == ('{"v":2,"s":1767268800,"o":"99","h":"101","l":"98","c":"100",'
          '"q":"2","n":1,"x":false,"xn":0,"xt":0}')

    native = _decode_candle(
        "BTC-USD", "FIVE_MINUTE",
        '{"v":2,"s":1767268800,"o":"99","h":"101","l":"98","c":"100",'
        '"q":"2","n":1,"x":false,"xn":0,"xt":0,"e":true}')
    assert native._exchange_native is True
    legacy = _decode_candle(
        "BTC-USD", "FIVE_MINUTE",
        '{"v":2,"s":1767268800,"o":"99","h":"101","l":"98","c":"100",'
        '"q":"2","n":1,"x":false,"xn":0,"xt":0}')
    assert legacy._exchange_native is False
