"""Characterization of the exact rows persist_series_batch writes (pins behavior across the ORM-free rewrite)."""

from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.market_stream.candle_history_store import persist_one_series, persist_series_batch
from app.market_stream.models import ClosedCandle
from app.models.trading_activity import StreamCandleHistory

BASE = 1783857600


def _factory(engine):
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _c(start, product="BTC-USD", tf="FIVE_MINUTE", close="100.5", synthetic=False):
    return ClosedCandle(
        product_id=product, timeframe=tf, start=start,
        open=Decimal("100.123456789012345678"), high=Decimal("101.2"), low=Decimal("99.9"),
        close=Decimal(close), volume=Decimal("1.25000001"), trade_count=12,
        _synthetic=synthetic, _synthetic_count=3 if synthetic else 0, _synthetic_total=5 if synthetic else 0,
    )


async def _rows(factory):
    async with factory() as session:
        result = await session.execute(select(*StreamCandleHistory.__table__.c).order_by(
            StreamCandleHistory.exchange, StreamCandleHistory.product_id,
            StreamCandleHistory.timeframe, StreamCandleHistory.start))
        return [dict(r._mapping) for r in result]


class TestRowCharacterization:
    @pytest.mark.asyncio
    async def test_exact_columns_values_and_synthetic_flags(self, async_engine):
        f = _factory(async_engine)
        await persist_one_series(f, "BTC-USD", "FIVE_MINUTE",
                                 [_c(BASE), _c(BASE + 300, synthetic=True)], lookback=5)
        rows = await _rows(f)
        assert [r["start"] for r in rows] == [BASE, BASE + 300]
        r0, r1 = rows
        for r in rows:
            assert r["exchange"] == "coinbase" and r["product_id"] == "BTC-USD"
            assert r["timeframe"] == "FIVE_MINUTE" and r["trade_count"] == 12
            assert r["updated_at"] is not None
        assert (r0["is_synthetic"], r0["synthetic_count"], r0["synthetic_total"]) == (False, 0, 0)
        assert (r1["is_synthetic"], r1["synthetic_count"], r1["synthetic_total"]) == (True, 3, 5)
        # Postgres NUMERIC is exact; SQLite stores floats -- compare through float there.
        assert float(r0["open"]) == pytest.approx(100.123456789012345678)
        assert float(r0["volume"]) == pytest.approx(1.25000001)
        assert float(r0["close"]) == pytest.approx(100.5)

    @pytest.mark.asyncio
    async def test_conflict_overwrites_and_duplicate_input_last_wins(self, async_engine):
        f = _factory(async_engine)
        await persist_one_series(f, "BTC-USD", "FIVE_MINUTE", [_c(BASE, close="100")], lookback=5)
        written = await persist_one_series(
            f, "BTC-USD", "FIVE_MINUTE", [_c(BASE, close="100.7"), _c(BASE, close="101", synthetic=True)], lookback=5)
        rows = await _rows(f)
        assert written == 2 and len(rows) == 1
        assert float(rows[0]["close"]) == 101.0 and rows[0]["is_synthetic"] is True

    @pytest.mark.asyncio
    async def test_batch_multi_series_counts_trim_and_custom_exchange(self, async_engine):
        f = _factory(async_engine)
        out = await persist_series_batch(
            f,
            {("ETH-USD", "FIVE_MINUTE"): [_c(BASE + 300 * i, "ETH-USD") for i in range(5)],
             ("BTC-USD", "ONE_HOUR"): [_c(BASE, "BTC-USD", "ONE_HOUR")],
             ("SOL-USD", "FIVE_MINUTE"): []},
            {("ETH-USD", "FIVE_MINUTE"): 2, ("BTC-USD", "ONE_HOUR"): 3, ("SOL-USD", "FIVE_MINUTE"): 3},
            exchange="kraken",
        )
        assert out == {("ETH-USD", "FIVE_MINUTE"): 5, ("BTC-USD", "ONE_HOUR"): 1, ("SOL-USD", "FIVE_MINUTE"): 0}
        rows = await _rows(f)
        assert {r["exchange"] for r in rows} == {"kraken"}
        eth = [r["start"] for r in rows if r["product_id"] == "ETH-USD"]
        assert eth == [BASE + 300 * i for i in (2, 3, 4)]  # lookback 2 + forming candle kept
        assert [r["product_id"] for r in rows if r["timeframe"] == "ONE_HOUR"] == ["BTC-USD"]

    @pytest.mark.asyncio
    async def test_invalid_exchange_and_missing_lookback_raise_before_writing(self, async_engine):
        f = _factory(async_engine)
        with pytest.raises(ValueError):
            await persist_one_series(f, "BTC-USD", "FIVE_MINUTE", [_c(BASE)], 5, exchange="")
        with pytest.raises(ValueError):
            await persist_series_batch(f, {("BTC-USD", "FIVE_MINUTE"): [_c(BASE)]}, {})
        assert await _rows(f) == []

    @pytest.mark.asyncio
    async def test_failure_mid_batch_rolls_back_everything(self, async_engine):
        f = _factory(async_engine)
        bad = _c(BASE + 300)
        object.__setattr__(bad, "close", None)  # NOT NULL violation after earlier rows
        with pytest.raises(Exception):
            await persist_one_series(f, "BTC-USD", "FIVE_MINUTE", [_c(BASE), bad], lookback=5)
        assert await _rows(f) == []
