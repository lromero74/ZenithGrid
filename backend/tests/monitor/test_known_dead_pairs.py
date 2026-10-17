"""Fail-closed for KNOWN-dead pairs.

A LISTED product whose REST candles keep failing — persistent 400s like prod
COMP-BTC (diagnosis seq1072: candles 400 "valid product_id is required"), or a
persistent empty backfill like prod XTZ-BTC — must be marked dead after N
consecutive failures and excluded from the scannable scan fail-closed, with a
cooldown, a single re-probe per cooldown expiry, and any success clearing the
mark. A live pair (single 400 then success) must NEVER be excluded.
"""

import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.coinbase_api.public_market_data import PublicProductNotFoundError
from app.monitor.multi_bot_monitor import MultiBotMonitor

_ONE_CANDLE = [
    {"open": 0.05, "high": 0.052, "low": 0.049, "close": 0.051, "volume": 100},
]


def _make_bot(product_ids=None):
    bot = MagicMock()
    bot.id = 1
    bot.name = "TestBot"
    bot.strategy_type = "macd_dca"
    bot.is_active = True
    bot.account_id = 10
    bot.user_id = 1
    bot.strategy_config = {"max_concurrent_deals": 2}
    bot.check_interval_seconds = 300
    bot.budget_percentage = 10.0
    bot.bot_rebalancer_enabled = False
    bot.bot_rebalancer_target_pct = 0.0
    bot.get_quote_currency = MagicMock(return_value="BTC")
    return bot


def _make_exchange():
    exchange = MagicMock()
    exchange.get_candles = AsyncMock(return_value=list(_ONE_CANDLE))
    return exchange


def _comp_btc_400():
    """Prod-derived COMP-BTC failure: candles 400 INVALID_ARGUMENT whose
    explanation lives only in the response body (verified 2026-10-02)."""
    request = httpx.Request(
        "GET",
        "https://api.coinbase.com/api/v3/brokerage/market/products/COMP-BTC/candles",
    )
    response = httpx.Response(
        400,
        json={"message": "valid product_id is required"},
        request=request,
    )
    return PublicProductNotFoundError(
        "Public API product not found for"
        " /api/v3/brokerage/market/products/COMP-BTC/candles"
        " (HTTP 400 INVALID_ARGUMENT)",
        request=request,
        response=response,
    )


def _generic_400():
    """A 400 WITHOUT the delisted-product body: our bug, never a dead pair."""
    request = httpx.Request("GET", "https://api.coinbase.com/some/endpoint")
    response = httpx.Response(
        400, json={"message": "INVALID_ARGUMENT bad request"}, request=request
    )
    return httpx.HTTPStatusError("bad request", request=request, response=response)


async def _observe_cycle(monitor, product_id):
    """Drive one monitor-cycle observation through the real fetch path.

    Clears the short negative-cache between rounds to model cycles spaced
    beyond EMPTY_CANDLE_CACHE_TTL (suppressed duplicates are neutral, they
    neither strike nor reset).
    """
    monitor._empty_candle_cache.clear()
    return await monitor.get_candles_cached(product_id, "ONE_HOUR", 100)


class TestKnownDeadMarking:
    @pytest.mark.asyncio
    async def test_persistent_400s_mark_pair_dead(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(side_effect=_comp_btc_400())
        assert await _observe_cycle(monitor, "COMP-BTC") == []
        assert await _observe_cycle(monitor, "COMP-BTC") == []
        assert not monitor._is_known_dead_pair("COMP-BTC")
        assert await _observe_cycle(monitor, "COMP-BTC") == []
        assert monitor._is_known_dead_pair("COMP-BTC")

    @pytest.mark.asyncio
    async def test_persistent_empty_backfill_marks_pair_dead(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(return_value=[])
        for _ in range(3):
            assert await _observe_cycle(monitor, "XTZ-BTC") == []
        assert monitor._is_known_dead_pair("XTZ-BTC")

    @pytest.mark.asyncio
    async def test_transient_errors_never_mark_dead(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(side_effect=RuntimeError("api down"))
        for _ in range(5):
            assert await _observe_cycle(monitor, "ETH-BTC") == []
        assert not monitor._is_known_dead_pair("ETH-BTC")

    @pytest.mark.asyncio
    async def test_other_400s_never_mark_dead(self):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(side_effect=_generic_400())
        for _ in range(5):
            assert await _observe_cycle(monitor, "ETH-BTC") == []
        assert not monitor._is_known_dead_pair("ETH-BTC")

    @pytest.mark.asyncio
    async def test_reprobe_success_after_expiry_clears_dead_mark(self):
        # Inside the cooldown a dead pair is not fetched at all (see
        # test_known_dead_held_pairs); the re-probe at expiry is the success path.
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(return_value=[])
        for _ in range(3):
            await _observe_cycle(monitor, "XTZ-BTC")
        assert monitor._is_known_dead_pair("XTZ-BTC")
        monitor._known_dead_pair_until["XTZ-BTC"] = time.monotonic() - 1.0
        monitor.exchange.get_candles = AsyncMock(return_value=list(_ONE_CANDLE))
        assert await _observe_cycle(monitor, "XTZ-BTC") != []
        assert not monitor._is_known_dead_pair("XTZ-BTC")
        assert "XTZ-BTC" not in monitor._known_dead_rest_failures

    @pytest.mark.asyncio
    async def test_single_400_then_success_never_marks_dead(self):
        """Guard: a live pair with one bad fetch stays healthy."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(side_effect=_comp_btc_400())
        assert await _observe_cycle(monitor, "ETH-BTC") == []
        monitor.exchange.get_candles = AsyncMock(return_value=list(_ONE_CANDLE))
        assert await _observe_cycle(monitor, "ETH-BTC") != []
        assert not monitor._is_known_dead_pair("ETH-BTC")
        assert monitor._known_dead_rest_failures.get("ETH-BTC", 0) == 0


class TestKnownDeadScannableFailClosed:
    @pytest.mark.asyncio
    async def test_dead_pair_excluded_live_pair_kept(self, db_session):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(return_value=[])
        for _ in range(3):
            await _observe_cycle(monitor, "COMP-BTC")
        assert monitor._is_known_dead_pair("COMP-BTC")
        bot = _make_bot()
        with patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"COMP-BTC", "ETH-BTC"},
        ):
            pairs, early = await monitor._resolve_scannable_pairs(
                db_session, bot, ["COMP-BTC", "ETH-BTC"], set()
            )
        assert early is None
        assert "COMP-BTC" not in pairs
        assert "ETH-BTC" in pairs

    @pytest.mark.asyncio
    async def test_live_pair_single_400_then_success_stays_scannable(self, db_session):
        """Guard: the pair from the single-400-then-success path is scanned."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(side_effect=_comp_btc_400())
        assert await _observe_cycle(monitor, "ETH-BTC") == []
        monitor.exchange.get_candles = AsyncMock(return_value=list(_ONE_CANDLE))
        assert await _observe_cycle(monitor, "ETH-BTC") != []
        bot = _make_bot()
        with patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"ETH-BTC"},
        ):
            pairs, early = await monitor._resolve_scannable_pairs(
                db_session, bot, ["ETH-BTC"], set()
            )
        assert early is None
        assert pairs == ["ETH-BTC"]

    @pytest.mark.asyncio
    async def test_dead_pair_with_open_position_still_scanned(self, db_session):
        """Risk management never goes blind: held pairs survive the dead mark."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(return_value=[])
        for _ in range(3):
            await _observe_cycle(monitor, "COMP-BTC")
        assert monitor._is_known_dead_pair("COMP-BTC")
        bot = _make_bot()
        with patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"COMP-BTC", "ETH-BTC"},
        ):
            pairs, early = await monitor._resolve_scannable_pairs(
                db_session, bot, ["COMP-BTC", "ETH-BTC"], {"COMP-BTC"}
            )
        assert early is None
        assert "COMP-BTC" in pairs

    @pytest.mark.asyncio
    async def test_reprobe_once_per_cooldown_expiry(self, db_session):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        monitor.exchange.get_candles = AsyncMock(return_value=[])
        for _ in range(3):
            await _observe_cycle(monitor, "XTZ-BTC")
        bot = _make_bot()
        with patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"XTZ-BTC", "ETH-BTC"},
        ):
            pairs, _ = await monitor._resolve_scannable_pairs(
                db_session, bot, ["XTZ-BTC", "ETH-BTC"], set()
            )
            assert "XTZ-BTC" not in pairs
            # Cooldown expires: the pair is let through for a single re-probe.
            monitor._known_dead_pair_until["XTZ-BTC"] = time.monotonic() - 1.0
            pairs, early = await monitor._resolve_scannable_pairs(
                db_session, bot, ["XTZ-BTC", "ETH-BTC"], set()
            )
            assert early is None
            assert "XTZ-BTC" in pairs
            # The re-probe fails: re-marked with a fresh cooldown, excluded again.
            await _observe_cycle(monitor, "XTZ-BTC")
            assert monitor._is_known_dead_pair("XTZ-BTC")
            assert monitor._known_dead_pair_until["XTZ-BTC"] > time.monotonic()
            pairs, _ = await monitor._resolve_scannable_pairs(
                db_session, bot, ["XTZ-BTC", "ETH-BTC"], set()
            )
            assert "XTZ-BTC" not in pairs
