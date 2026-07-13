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


def test_store_marks_gap_when_closed_candle_sequence_skips_bucket():
    store = CandleStore()
    store.append(_candle(0))
    store.append(_candle(120))

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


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


@pytest.mark.parametrize("start", [-60, 1, 61])
def test_store_rejects_negative_or_misaligned_candle_start(start):
    store = CandleStore()

    with pytest.raises(ValueError, match="aligned"):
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
