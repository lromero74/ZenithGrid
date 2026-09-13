from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.market_stream.models import (
    ClosedCandle,
    ProductStatusEvent,
    ProductStreamHealth,
    ProductStreamState,
    TickerEvent,
    TradeEvent,
)


def test_trade_event_preserves_decimal_market_values():
    event = TradeEvent(
        product_id="BTC-USD",
        trade_id="123",
        price=Decimal("123.4500"),
        size=Decimal("0.001"),
        side="BUY",
        event_time=datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc),
        sequence_num=7,
    )

    assert event.price == Decimal("123.4500")
    assert event.size == Decimal("0.001")


def test_market_events_are_immutable():
    event = TickerEvent(
        product_id="ETH-USD",
        price=Decimal("3000"),
        best_bid=Decimal("2999.99"),
        best_ask=Decimal("3000.01"),
        event_time=datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc),
    )

    with pytest.raises(FrozenInstanceError):
        event.price = Decimal("1")


def test_closed_candle_rejects_negative_trade_count():
    with pytest.raises(ValueError, match="trade_count"):
        ClosedCandle(
            product_id="ETH-USD",
            timeframe="ONE_MINUTE",
            start=1783857600,
            open=Decimal("3000"),
            high=Decimal("3001"),
            low=Decimal("2999"),
            close=Decimal("3000.5"),
            volume=Decimal("2"),
            trade_count=-1,
        )


@pytest.mark.parametrize("field,value", [("price", Decimal("NaN")), ("size", Decimal("0"))])
def test_trade_event_rejects_invalid_numeric_inputs(field, value):
    values = {
        "product_id": "BTC-USD",
        "trade_id": "123",
        "price": Decimal("120000"),
        "size": Decimal("0.001"),
        "side": "BUY",
        "event_time": datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc),
        "sequence_num": 1,
    }
    values[field] = value

    with pytest.raises(ValueError, match="finite and positive"):
        TradeEvent(**values)


def test_trade_event_rejects_naive_timestamp():
    with pytest.raises(ValueError, match="timezone-aware"):
        TradeEvent(
            product_id="BTC-USD",
            trade_id="123",
            price=Decimal("120000"),
            size=Decimal("0.001"),
            side="BUY",
            event_time=datetime(2026, 7, 12, 12, 0),
            sequence_num=1,
        )


def test_ticker_rejects_crossed_market():
    with pytest.raises(ValueError, match="best_bid"):
        TickerEvent(
            product_id="BTC-USD",
            price=Decimal("120000"),
            best_bid=Decimal("120001"),
            best_ask=Decimal("120000"),
            event_time=datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc),
        )


def test_closed_candle_rejects_inconsistent_ohlc():
    with pytest.raises(ValueError, match="OHLC"):
        ClosedCandle(
            product_id="ETH-USD",
            timeframe="ONE_MINUTE",
            start=1783857600,
            open=Decimal("3000"),
            high=Decimal("2999"),
            low=Decimal("2998"),
            close=Decimal("3000.5"),
            volume=Decimal("2"),
            trade_count=1,
        )


def test_product_health_accepts_timezone_aware_state():
    health = ProductStreamHealth(
        product_id="BTC-USD",
        state=ProductStreamState.HEALTHY,
        last_event_at=datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc),
        last_sequence_num=12,
    )

    assert health.state is ProductStreamState.HEALTHY


@pytest.mark.parametrize(
    "values,match",
    [
        ({"product_id": ""}, "product_id"),
        ({"last_event_at": datetime(2026, 7, 12, 12, 0)}, "timezone-aware"),
        ({"last_sequence_num": -1}, "negative"),
    ],
)
def test_product_health_rejects_invalid_boundary_values(values, match):
    defaults = {"product_id": "BTC-USD", "state": ProductStreamState.HEALTHY}

    with pytest.raises(ValueError, match=match):
        ProductStreamHealth(**(defaults | values))


def test_product_status_rejects_non_boolean_trading_disabled():
    with pytest.raises(ValueError, match="boolean"):
        ProductStatusEvent(
            product_id="BTC-USD",
            status="online",
            trading_disabled="false",
            event_time=datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc),
        )


def test_ready_snapshot_rejects_fragmented_candles_even_with_required_count_and_latest_close():
    from app.market_stream.models import AsOfCandleSeries, AsOfCandleSnapshot

    candles = tuple(ClosedCandle(
        product_id='BTC-USD', timeframe='THREE_MINUTE', start=start,
        open=Decimal(1), high=Decimal(1), low=Decimal(1), close=Decimal(1), volume=Decimal(1), trade_count=1,
    ) for start in (180, 540, 720))
    series = AsOfCandleSeries('THREE_MINUTE', 3, ProductStreamState.HEALTHY, candles)
    with pytest.raises(ValueError, match='complete healthy latest series'):
        AsOfCandleSnapshot('BTC-USD', 900, (series,), ())
