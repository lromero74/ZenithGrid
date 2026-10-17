"""Delisted products: held pairs and tickers stop hammering the exchange.

Complements test_known_dead_pairs.py (new-entry fail-closed). Once a product is
marked known-dead, its candles are not refetched until the cooldown expires, a
404 ticker is not repolled within the TTL, and open positions on it are never
closed or dropped (a rate-limited "stranded" warning names them instead).
"""

import logging
import time
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.constants import KNOWN_DEAD_HELD_REPROBE_SECONDS, KNOWN_DEAD_PAIR_COOLDOWN_SECONDS
from app.monitor.multi_bot_monitor import MultiBotMonitor
from app.monitor.pair_processor import _get_fallback_ticker_price, _note_stranded_positions
from tests.monitor.test_known_dead_pairs import (
    _ONE_CANDLE,
    _comp_btc_400,
    _make_exchange,
    _observe_cycle,
)
from app.coinbase_api.public_market_data import PublicProductNotFoundError


async def _mark_dead(monitor, product_id):
    monitor.exchange.get_candles = AsyncMock(side_effect=_comp_btc_400())
    for _ in range(3):
        await _observe_cycle(monitor, product_id)
    assert monitor._is_known_dead_pair(product_id)


def _ticker_404():
    request = httpx.Request("GET", "https://api.coinbase.com/market/products/STORJ-USD/ticker")
    response = httpx.Response(404, json={"error": "NOT_FOUND"}, request=request)
    return PublicProductNotFoundError(
        "Public API product not found (HTTP 404 NOT_FOUND)", request=request, response=response
    )


class TestKnownDeadSkipsNetwork:
    @pytest.mark.asyncio
    async def test_marked_pair_candles_not_refetched(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        await _mark_dead(monitor, "COMP-BTC")
        monitor.exchange.get_candles.reset_mock()
        monitor._empty_candle_cache.clear()
        assert await monitor.get_candles_cached("COMP-BTC", "ONE_HOUR", 100) == []
        monitor.exchange.get_candles.assert_not_called()

    @pytest.mark.asyncio
    async def test_ttl_expiry_rechecks_exchange(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        await _mark_dead(monitor, "COMP-BTC")
        monitor._known_dead_pair_until["COMP-BTC"] = time.monotonic() - 1.0
        monitor.exchange.get_candles = AsyncMock(return_value=list(_ONE_CANDLE))
        monitor._empty_candle_cache.clear()
        assert await monitor.get_candles_cached("COMP-BTC", "ONE_HOUR", 100)
        monitor.exchange.get_candles.assert_called_once()
        assert not monitor._is_known_dead_pair("COMP-BTC")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [429, 500, 503])
    async def test_429_and_5xx_never_mark_dead(self, status):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        request = httpx.Request("GET", "https://api.coinbase.com/x")
        err = httpx.HTTPStatusError(
            "boom", request=request, response=httpx.Response(status, text="slow down", request=request)
        )
        monitor.exchange.get_candles = AsyncMock(side_effect=err)
        for _ in range(5):
            await _observe_cycle(monitor, "GRT-BTC")
        assert not monitor._is_known_dead_pair("GRT-BTC")
        assert monitor.exchange.get_candles.await_count == 5


class TestTickerAndStranded:
    @pytest.mark.asyncio
    async def test_ticker_404_not_repolled_within_ttl(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_current_price = AsyncMock(side_effect=_ticker_404())
        assert await _get_fallback_ticker_price(monitor, "STORJ-USD") == 0.0
        assert await _get_fallback_ticker_price(monitor, "STORJ-USD") == 0.0
        assert monitor.exchange.get_current_price.await_count == 1
        monitor._ticker_unavailable_until["STORJ-USD"] = time.monotonic() - 1.0
        assert await _get_fallback_ticker_price(monitor, "STORJ-USD") == 0.0
        assert monitor.exchange.get_current_price.await_count == 2

    @pytest.mark.asyncio
    async def test_ticker_5xx_not_marked(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_current_price = AsyncMock(side_effect=RuntimeError("HTTP 503 upstream"))
        with pytest.raises(RuntimeError):
            await _get_fallback_ticker_price(monitor, "IP-USD")
        assert "IP-USD" not in monitor._ticker_unavailable_until

    @pytest.mark.asyncio
    async def test_open_position_on_dead_pair_logged_stranded_once(self, caplog):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        await _mark_dead(monitor, "COMP-BTC")
        pos = MagicMock()
        pos.id = 4242
        pos.status = "open"
        with caplog.at_level(logging.WARNING, logger="app.monitor.pair_processor"):
            _note_stranded_positions(monitor, "COMP-BTC", [pos])
            _note_stranded_positions(monitor, "COMP-BTC", [pos])
            msgs = [r.getMessage() for r in caplog.records if "stranded" in r.getMessage()]
            assert len(msgs) == 1 and "4242" in msgs[0] and "COMP-BTC" in msgs[0]
            assert pos.status == "open"  # never closed or dropped
            monitor._stranded_logged_until["COMP-BTC"] = time.monotonic() - 1.0
            _note_stranded_positions(monitor, "COMP-BTC", [pos])
            assert len([r for r in caplog.records if "stranded" in r.getMessage()]) == 2

    def test_live_pair_not_logged_stranded(self, caplog):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        with caplog.at_level(logging.WARNING, logger="app.monitor.pair_processor"):
            _note_stranded_positions(monitor, "ETH-BTC", [MagicMock(id=1)])
        assert not [r for r in caplog.records if "stranded" in r.getMessage()]


class TestSellsNeverBlockedByHeuristic:
    @pytest.mark.asyncio
    async def test_held_pair_with_empty_marks_still_fetched(self):
        """Soft (empty-only) marks never suppress candles: exits stay fed."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(return_value=[])
        for _ in range(3):
            await _observe_cycle(monitor, "XTZ-BTC")
        assert monitor._is_known_dead_pair("XTZ-BTC")  # scan-excluded for new entries
        monitor.exchange.get_candles = AsyncMock(return_value=list(_ONE_CANDLE))
        assert await _observe_cycle(monitor, "XTZ-BTC") != []
        monitor.exchange.get_candles.assert_called_once()
        assert not monitor._is_known_dead_pair("XTZ-BTC")

    @pytest.mark.asyncio
    async def test_held_hard_dead_reprobes_after_short_interval_and_clears(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        await _mark_dead(monitor, "COMP-BTC")
        pos = MagicMock(id=7)
        _note_stranded_positions(monitor, "COMP-BTC", [pos])
        remaining = monitor._known_dead_pair_until["COMP-BTC"] - time.monotonic()
        assert remaining <= KNOWN_DEAD_HELD_REPROBE_SECONDS + 1
        monitor.exchange.get_candles = AsyncMock(return_value=list(_ONE_CANDLE))
        monitor._empty_candle_cache.clear()
        assert await monitor.get_candles_cached("COMP-BTC", "ONE_HOUR", 100) == []  # suppressed
        monitor.exchange.get_candles.assert_not_called()
        monitor._known_dead_pair_until["COMP-BTC"] = time.monotonic() - 1.0  # interval elapsed
        assert await monitor.get_candles_cached("COMP-BTC", "ONE_HOUR", 100) != []
        assert not monitor._is_known_dead_pair("COMP-BTC")

    @pytest.mark.asyncio
    async def test_non_held_hard_dead_keeps_full_cooldown(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        await _mark_dead(monitor, "COMP-BTC")
        _note_stranded_positions(monitor, "COMP-BTC", [])
        remaining = monitor._known_dead_pair_until["COMP-BTC"] - time.monotonic()
        assert remaining > KNOWN_DEAD_PAIR_COOLDOWN_SECONDS - 60
        monitor.exchange.get_candles.reset_mock()
        assert await monitor.get_candles_cached("COMP-BTC", "ONE_HOUR", 100) == []
        monitor.exchange.get_candles.assert_not_called()


class TestTickerMarkHeldClamp:
    @pytest.mark.asyncio
    async def test_held_ticker_404_repolled_after_short_interval(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_current_price = AsyncMock(side_effect=_ticker_404())
        await _get_fallback_ticker_price(monitor, "GRT-BTC")
        _note_stranded_positions(monitor, "GRT-BTC", [MagicMock(id=9)])
        remaining = monitor._ticker_unavailable_until["GRT-BTC"] - time.monotonic()
        assert remaining <= KNOWN_DEAD_HELD_REPROBE_SECONDS + 1
        await _get_fallback_ticker_price(monitor, "GRT-BTC")
        assert monitor.exchange.get_current_price.await_count == 1  # still suppressed
        monitor._ticker_unavailable_until["GRT-BTC"] = time.monotonic() - 1.0  # 15 min elapsed
        await _get_fallback_ticker_price(monitor, "GRT-BTC")
        assert monitor.exchange.get_current_price.await_count == 2

    @pytest.mark.asyncio
    async def test_ticker_only_mark_gets_clamp_without_candle_mark(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_current_price = AsyncMock(side_effect=_ticker_404())
        await _get_fallback_ticker_price(monitor, "IP-USD")
        assert not monitor._is_known_dead_pair("IP-USD")
        _note_stranded_positions(monitor, "IP-USD", [MagicMock(id=3)])
        remaining = monitor._ticker_unavailable_until["IP-USD"] - time.monotonic()
        assert remaining <= KNOWN_DEAD_HELD_REPROBE_SECONDS + 1

    @pytest.mark.asyncio
    async def test_non_held_ticker_mark_keeps_full_ttl(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_current_price = AsyncMock(side_effect=_ticker_404())
        await _get_fallback_ticker_price(monitor, "STORJ-USD")
        _note_stranded_positions(monitor, "STORJ-USD", [])
        remaining = monitor._ticker_unavailable_until["STORJ-USD"] - time.monotonic()
        assert remaining > KNOWN_DEAD_PAIR_COOLDOWN_SECONDS - 60
