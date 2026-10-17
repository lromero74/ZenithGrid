"""
Tests for MultiBotMonitor class.

Tests orchestration logic: process_bot(), get_exchange_for_bot(),
get_active_bots(), get_candles_cached(), _should_skip/_handle_bot_error patterns,
and the clear_monitor_exchange_cache() helper.
"""

import asyncio
from app.utils.timeutil import utcnow, utcnow_epoch
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.monitor.multi_bot_monitor import (
    MultiBotMonitor,
    clear_monitor_exchange_cache,
)


@pytest.fixture(autouse=True)
def mock_bot_scan_telemetry():
    with patch("app.monitor.bot_runner.update_bot_scan_telemetry", new_callable=AsyncMock):
        yield


@pytest.fixture(autouse=True)
async def _isolate_bot_runner_sessions(monkeypatch, db_session):
    """Route bot_runner's own session maker to the test DB.

    _process_single_bot and pair tasks open sessions via app.monitor.bot_runner's
    module-level async_session_maker (production engine), not the
    multi_bot_monitor reference most tests patch — leaking real prod connections
    (RuntimeWarning: Connection._cancel never awaited)."""
    maker = MagicMock()
    maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
    maker.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr("app.monitor.bot_runner.async_session_maker", maker)
    yield


# ---------------------------------------------------------------------------
# Helpers — factory functions for mock objects
# ---------------------------------------------------------------------------


def _make_bot(
    bot_id=1,
    name="TestBot",
    strategy_type="macd_dca",
    is_active=True,
    account_id=10,
    user_id=1,
    strategy_config=None,
    product_ids=None,
    check_interval_seconds=300,
    budget_percentage=10.0,
    last_signal_check=None,
    last_ai_check=None,
    split_budget_across_pairs=False,
):
    bot = MagicMock()
    bot.id = bot_id
    bot.name = name
    bot.strategy_type = strategy_type
    bot.is_active = is_active
    bot.account_id = account_id
    bot.user_id = user_id
    bot.strategy_config = strategy_config or {"max_concurrent_deals": 2}
    bot.check_interval_seconds = check_interval_seconds
    bot.budget_percentage = budget_percentage
    bot.last_signal_check = last_signal_check
    bot.last_ai_check = last_ai_check
    bot.split_budget_across_pairs = split_budget_across_pairs
    # Rebalancer gate defaults — disabled so tests don't trip on MagicMock comparisons
    bot.bot_rebalancer_enabled = False
    bot.bot_rebalancer_target_pct = 0.0

    # products helper (junction table)
    products = []
    for pid in (product_ids or ["ETH-BTC"]):
        bp = MagicMock()
        bp.product_id = pid
        products.append(bp)
    bot.products = products
    bot.get_trading_pairs = MagicMock(return_value=[bp.product_id for bp in products])
    bot.get_quote_currency = MagicMock(return_value="BTC")
    bot.get_reserved_balance = MagicMock(return_value=0.05)
    return bot


def _make_position(pos_id=1, bot_id=1, product_id="ETH-BTC", status="open", total_quote_spent=0.01):
    pos = MagicMock()
    pos.id = pos_id
    pos.bot_id = bot_id
    pos.product_id = product_id
    pos.status = status
    pos.total_quote_spent = total_quote_spent
    pos.total_quantity = 1.5
    pos.trades = []
    return pos


def _make_exchange():
    exchange = MagicMock()
    exchange.get_candles = AsyncMock(return_value=[
        {"open": 0.05, "high": 0.052, "low": 0.049, "close": 0.051, "volume": 100}
    ])
    exchange.get_current_price = AsyncMock(return_value=0.051)
    exchange.get_btc_balance = AsyncMock(return_value=0.5)
    exchange.get_usd_balance = AsyncMock(return_value=1000.0)
    exchange.calculate_market_budget = AsyncMock(return_value=0.5)
    exchange.get_product_stats = AsyncMock(return_value={"volume_24h": 100.0})
    exchange.is_paper_trading = MagicMock(return_value=False)
    return exchange


# ===========================================================================
# Class: TestMultiBotMonitorInit
# ===========================================================================


class TestMultiBotMonitorInit:
    """Initialization and property tests."""

    def test_init_sets_defaults(self):
        monitor = MultiBotMonitor(exchange=None, interval_seconds=30)
        assert monitor.interval_seconds == 30
        assert monitor.running is False
        assert monitor.task is None
        assert monitor._candle_cache == {}
        assert monitor._empty_candle_cache == {}
        assert monitor._pair_quality_cache == {}
        assert monitor._exchange_cache == {}

    def test_init_sets_active_instance(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        from app.monitor.multi_bot_monitor import _active_monitor_instance
        assert _active_monitor_instance is monitor

    def test_init_with_fallback_exchange(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        assert monitor._fallback_exchange is exchange

    def test_exchange_property_returns_fallback(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        assert monitor.exchange is exchange


# ===========================================================================
# Class: TestPairSlicing
# ===========================================================================


class TestPairSlicing:
    """Tests for fair pair slicing of wide scanner bots."""

    def test_slice_new_entry_pairs_limits_wide_bot_and_advances_cursor(self):
        monitor = MultiBotMonitor()
        pairs = [f"COIN{i}-USD" for i in range(100)]

        first, first_meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=6,
        )
        second, second_meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=6,
        )

        assert first == pairs[:6]
        assert first_meta["pairs_deferred"] == 94
        assert first_meta["cursor_next"] == 6
        assert second == pairs[6:12]
        assert second_meta["pairs_deferred"] == 94
        assert second_meta["cursor_next"] == 12

    def test_slice_new_entry_pairs_wraps_cursor(self):
        monitor = MultiBotMonitor()
        pairs = [f"COIN{i}-USD" for i in range(10)]

        first, first_meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=4,
        )
        second, second_meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=4,
        )
        third, third_meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=4,
        )

        assert first == pairs[0:4]
        assert second == pairs[4:8]
        assert third == pairs[8:10]
        assert first_meta["cursor_next"] == 4
        assert second_meta["cursor_next"] == 8
        assert third_meta["cursor_next"] == 0

    def test_slice_new_entry_pairs_always_includes_open_position_pairs(self):
        monitor = MultiBotMonitor()
        pairs = [f"COIN{i}-USD" for i in range(100)]
        open_pairs = {"COIN50-USD", "COIN99-USD"}

        result, meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=open_pairs,
            max_new_pairs=5,
        )

        assert result[:2] == [pairs[50], pairs[99]]
        assert result[2:] == pairs[:5]
        assert len(result) == 7
        assert meta["open_position_pairs"] == 2
        assert meta["new_pairs_processed"] == 5

    def test_slice_new_entry_pairs_prioritizes_healthier_pairs(self):
        monitor = MultiBotMonitor()
        pairs = ["THIN-USD", "HEALTHY-USD", "MID-USD"]
        monitor._pair_quality_cache["THIN-USD"] = {"score": 0.9}
        monitor._pair_quality_cache["HEALTHY-USD"] = {"score": 0.1}
        monitor._pair_quality_cache["MID-USD"] = {"score": 0.4}

        result, meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=2,
        )

        assert result == ["HEALTHY-USD", "MID-USD"]
        assert meta["new_pairs_total"] == 3
        assert meta["new_pairs_processed"] == 2

    def test_timed_out_pairs_are_prioritized_and_deduped(self):
        monitor = MultiBotMonitor()
        monitor._record_timed_out_pair(47, "COIN7-USD")
        monitor._record_timed_out_pair(47, "COIN7-USD")
        monitor._record_timed_out_pair(47, "COIN8-USD")

        priority = monitor._pop_timed_out_pairs(47)

        assert priority == ["COIN7-USD", "COIN8-USD"]
        assert monitor._timed_out_pair_priority == {}

    def test_slice_new_entry_pairs_carries_timed_out_pairs_forward(self):
        monitor = MultiBotMonitor()
        pairs = [f"COIN{i}-USD" for i in range(6)]
        priority = ["COIN4-USD", "COIN5-USD"]

        first, first_meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=2,
            priority_pairs=priority,
        )

        second, second_meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=2,
            priority_pairs=first_meta["priority_pairs_remaining"],
        )

        assert first == ["COIN4-USD", "COIN0-USD"]
        assert first_meta["priority_pairs_processed"] == 1
        assert first_meta["priority_pairs_remaining"] == ["COIN5-USD"]
        assert second == ["COIN5-USD", "COIN1-USD"]
        assert second_meta["priority_pairs_processed"] == 1
        assert second_meta["priority_pairs_remaining"] == []

    def test_repeated_timeout_backlog_cannot_starve_single_pair_slice(self):
        monitor = MultiBotMonitor()
        pairs = ["RETRY-USD", "NORMAL-USD"]

        first, first_meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=1,
            priority_pairs=["RETRY-USD"],
        )
        second, second_meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=pairs,
            pairs_with_positions=set(),
            max_new_pairs=1,
            priority_pairs=["RETRY-USD"],
        )

        assert first == ["RETRY-USD"]
        assert first_meta["priority_pairs_processed"] == 1
        assert second == ["NORMAL-USD"]
        assert second_meta["priority_pairs_processed"] == 0
        assert second_meta["priority_pairs_remaining"] == ["RETRY-USD"]

    def test_slice_new_entry_pairs_discards_stale_timed_out_pairs(self):
        monitor = MultiBotMonitor()
        priority = ["STALE-USD"]

        result, meta = monitor._slice_new_entry_pairs(
            bot_id=47,
            trading_pairs=["COIN1-USD", "COIN2-USD"],
            pairs_with_positions=set(),
            max_new_pairs=2,
            priority_pairs=priority,
        )

        assert result == ["COIN1-USD", "COIN2-USD"]
        assert meta["priority_pairs_processed"] == 0
        assert meta["priority_pairs_remaining"] == []

    def test_apply_fair_pair_slice_clears_timeout_queue_when_all_pairs_fit(self):
        monitor = MultiBotMonitor()
        bot = _make_bot(product_ids=["COIN1-USD", "COIN2-USD"])
        monitor._record_timed_out_pair(bot.id, "COIN1-USD")

        from app.monitor.bot_runner import _apply_fair_pair_slice

        result = _apply_fair_pair_slice(
            monitor,
            bot,
            ["COIN1-USD", "COIN2-USD"],
            set(),
        )

        assert result == ["COIN1-USD", "COIN2-USD"]
        assert monitor._timed_out_pair_priority == {}

    def test_apply_fair_pair_slice_records_cycle_metrics(self):
        monitor = MultiBotMonitor()
        pairs = [f"COIN{i}-USD" for i in range(100)]
        open_pairs = {"COIN50-USD", "COIN99-USD"}
        bot = _make_bot(product_ids=pairs)

        from app.monitor.bot_runner import _apply_fair_pair_slice

        result = _apply_fair_pair_slice(monitor, bot, pairs, open_pairs)

        assert result[:2] == [pairs[50], pairs[99]]
        assert monitor._monitor_cycle_metrics["bots_scanned"] == 1
        assert monitor._monitor_cycle_metrics["pair_scans_requested"] == 100
        assert monitor._monitor_cycle_metrics["pair_scans_processed"] == 8
        assert monitor._monitor_cycle_metrics["pair_scans_deferred"] == 92
        assert monitor._monitor_cycle_metrics["pair_scans_open_position"] == 2

    def test_fast_one_minute_bots_get_a_wider_slice_when_pair_capacity_is_available(self):
        monitor = MultiBotMonitor()
        monitor._pair_concurrency = 4
        pairs = [f"COIN{i}-USD" for i in range(100)]
        bot = _make_bot(
            product_ids=pairs,
            strategy_config={"indicators": {"rsi": {"timeframe": "ONE_MINUTE"}}},
        )

        from app.monitor.bot_runner import _apply_fair_pair_slice

        with patch("app.monitor.bot_runner.get_timeframes_for_phases", return_value=["ONE_MINUTE"]):
            result = _apply_fair_pair_slice(monitor, bot, pairs, set())

        assert len(result) == 24
        assert monitor._monitor_cycle_metrics["pair_scans_processed"] == 24
        assert monitor._monitor_cycle_metrics["pair_scans_deferred"] == 76

# ===========================================================================
# Class: TestCandleScheduling
# ===========================================================================


class TestCandleScheduling:
    """Tests that scheduling does not fetch candles before eligibility filtering."""

    @pytest.mark.asyncio
    async def test_collect_due_bots_schedules_wide_bot_without_eager_candle_plan(self):
        monitor = MultiBotMonitor()
        pairs = [f"COIN{i}-USD" for i in range(100)]
        bot = _make_bot(bot_id=47, account_id=10, product_ids=pairs)
        monitor._record_timed_out_pair(bot.id, "COIN98-USD")
        db = MagicMock()
        open_positions = MagicMock()
        open_positions.all.return_value = [(bot.id, bot.account_id, "COIN99-USD")]
        db.execute = AsyncMock(return_value=open_positions)

        bots_to_process = await monitor._collect_due_bots(db, [bot])

        assert len(bots_to_process) == 1
        assert bots_to_process[0][0] == bot.id
        assert monitor._bot_pair_scan_cursor == {}
        assert monitor._timed_out_pair_priority[bot.id] == ["COIN98-USD"]

# ===========================================================================
# Class: TestClearMonitorExchangeCache
# ===========================================================================


class TestClearMonitorExchangeCache:
    """Tests for the module-level clear_monitor_exchange_cache() function."""

    def test_clear_all_when_no_monitor(self):
        """No-op when no active monitor instance exists."""
        import app.monitor.multi_bot_monitor as mod
        original = mod._active_monitor_instance
        mod._active_monitor_instance = None
        try:
            clear_monitor_exchange_cache()  # Should not raise
        finally:
            mod._active_monitor_instance = original

    def test_clear_specific_account(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        monitor._exchange_cache[10] = _make_exchange()
        monitor._exchange_cache[20] = _make_exchange()
        clear_monitor_exchange_cache(account_id=10)
        assert 10 not in monitor._exchange_cache
        assert 20 in monitor._exchange_cache

    def test_clear_all_accounts(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        monitor._exchange_cache[10] = _make_exchange()
        monitor._exchange_cache[20] = _make_exchange()
        clear_monitor_exchange_cache()
        assert len(monitor._exchange_cache) == 0


# ===========================================================================
# Class: TestGetExchangeForBot
# ===========================================================================


class TestGetExchangeForBot:
    """Tests for MultiBotMonitor.get_exchange_for_bot()."""

    @pytest.mark.asyncio
    async def test_returns_cached_client(self, db_session):
        monitor = MultiBotMonitor()
        bot = _make_bot(account_id=10)
        cached_exchange = _make_exchange()
        monitor._exchange_cache[10] = cached_exchange

        result = await monitor.get_exchange_for_bot(db_session, bot)
        assert result is cached_exchange

    @pytest.mark.asyncio
    async def test_fetches_and_caches_client(self, db_session):
        """When not cached, fetches from service and caches."""
        new_exchange = _make_exchange()

        monitor = MultiBotMonitor()
        bot = _make_bot(account_id=42)

        with patch(
            "app.services.exchange_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=new_exchange,
        ):
            result = await monitor.get_exchange_for_bot(db_session, bot)

        assert result is new_exchange

    @pytest.mark.asyncio
    async def test_does_not_cache_paper_trading_client(self, db_session):
        """Paper trading clients hold stale DB refs, should not be cached."""
        paper_exchange = _make_exchange()
        paper_exchange.is_paper_trading = MagicMock(return_value=True)

        with patch(
            "app.services.exchange_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=paper_exchange,
        ):
            monitor = MultiBotMonitor()
            bot = _make_bot(account_id=99)
            result = await monitor.get_exchange_for_bot(db_session, bot)

        assert result is paper_exchange
        assert 99 not in monitor._exchange_cache

    @pytest.mark.asyncio
    async def test_orphan_bot_without_account_id_returns_none(self, db_session):
        """Bots without account_id must not borrow user-default or global exchange."""
        bot = _make_bot(account_id=None, user_id=5)
        global_exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=global_exchange)

        with patch(
            "app.services.exchange_service.get_exchange_client_for_user",
            new_callable=AsyncMock,
        ) as mock_user:
            result = await monitor.get_exchange_for_bot(db_session, bot)
        assert result is None
        mock_user.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_returns_none_when_no_exchange_available(self, db_session):
        bot = _make_bot(account_id=None, user_id=None)
        monitor = MultiBotMonitor(exchange=None)
        result = await monitor.get_exchange_for_bot(db_session, bot)
        assert result is None


# ===========================================================================
# Class: TestGetCandlesCached
# ===========================================================================


class TestGetCandlesCached:
    """Tests for MultiBotMonitor.get_candles_cached()."""

    @pytest.mark.asyncio
    async def test_cache_miss_fetches_and_caches(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        candles = [{"open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 100}]
        exchange.get_candles = AsyncMock(return_value=candles)

        with patch("app.monitor.candle_cache.fill_candle_gaps", return_value=candles), \
             patch("app.monitor.candle_cache.timeframe_to_seconds", return_value=300):
            result = await monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100)

        assert result == candles
        assert "ETH-BTC:FIVE_MINUTE" in monitor._candle_cache
        cached_entry = monitor._candle_cache["ETH-BTC:FIVE_MINUTE"]
        assert cached_entry[2] == 100
        assert monitor._monitor_cycle_metrics["candle_cache_misses"] == 1
        assert monitor._monitor_cycle_metrics["candle_cache_fresh_fetches"] == 1

    @pytest.mark.asyncio
    async def test_cache_hit_returns_cached(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        cached = [{"close": 99}]
        # Set a fresh timestamp
        monitor._candle_cache["ETH-BTC:FIVE_MINUTE"] = (utcnow_epoch(), cached, 100)

        result = await monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100)
        assert result is cached
        # Should not have called exchange
        exchange.get_candles.assert_not_called()
        assert monitor._monitor_cycle_metrics["candle_cache_hits"] == 1
        assert monitor._monitor_cycle_metrics["candle_cache_slice_hits"] == 0

    @pytest.mark.asyncio
    async def test_larger_lookback_not_served_from_smaller_cache(self):
        """A 200-candle request must not reuse a fresh 100-candle cache."""
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        small = [{"close": 1}] * 100
        monitor._candle_cache["ETH-BTC:FIVE_MINUTE"] = (utcnow_epoch(), small, 100)
        big = [{"open": 1, "high": 2, "low": 0.5, "close": 2, "volume": 5}] * 200
        exchange.get_candles = AsyncMock(return_value=big)

        with patch("app.monitor.candle_cache.fill_candle_gaps", return_value=big), \
             patch("app.monitor.candle_cache.timeframe_to_seconds", return_value=300):
            result = await monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 200)

        assert len(result) == 200            # got the larger set, not the cached 100
        exchange.get_candles.assert_awaited()  # a real fetch happened for the 200 key
        assert monitor._monitor_cycle_metrics["candle_cache_misses"] == 1
        assert monitor._monitor_cycle_metrics["candle_cache_fresh_fetches"] == 1

    @pytest.mark.asyncio
    async def test_smaller_lookback_reuses_larger_cache(self):
        """A smaller request can be served from a fresher larger cache."""
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        large = [{"close": i} for i in range(200)]
        monitor._candle_cache["ETH-BTC:FIVE_MINUTE"] = (utcnow_epoch(), large, 200)

        result = await monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100)

        assert len(result) == 100
        assert result == large[-100:]
        exchange.get_candles.assert_not_called()
        assert monitor._monitor_cycle_metrics["candle_cache_hits"] == 1
        assert monitor._monitor_cycle_metrics["candle_cache_slice_hits"] == 1

    @pytest.mark.asyncio
    async def test_cache_expired_fetches_new(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        old_candles = [{"close": 99}]
        # Set an old timestamp (10 minutes ago)
        expired_time = utcnow_epoch() - 600
        monitor._candle_cache["ETH-BTC:FIVE_MINUTE"] = (expired_time, old_candles, 100)

        new_candles = [{"open": 1, "high": 2, "low": 0.5, "close": 2, "volume": 50}]
        exchange.get_candles = AsyncMock(return_value=new_candles)

        with patch("app.monitor.candle_cache.fill_candle_gaps", return_value=new_candles), \
             patch("app.monitor.candle_cache.timeframe_to_seconds", return_value=300):
            result = await monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100)

        assert result == new_candles

    @pytest.mark.asyncio
    async def test_empty_candle_response_is_briefly_suppressed_then_refetched(self):
        """An empty candle response should suppress immediate retries, then refresh soon."""
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        new_candles = [{"open": 1, "high": 2, "low": 0.5, "close": 2, "volume": 50}]
        exchange.get_candles = AsyncMock(side_effect=[[], new_candles])

        monotonic = MagicMock(side_effect=[100.0, 100.0, 121.0])

        with patch("app.monitor.candle_cache.fill_candle_gaps", return_value=new_candles), \
             patch("app.monitor.candle_cache.timeframe_to_seconds", return_value=300), \
             patch("app.monitor.candle_cache.time.monotonic", monotonic):
            first = await monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100)
            second = await monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100)
            third = await monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100)

        assert first == []
        assert second == []
        assert third == new_candles
        assert exchange.get_candles.await_count == 2
        assert monitor._empty_candle_cache == {}
        assert monitor._pair_quality_cache["ETH-BTC"]["empty_hits"] == 1
        assert monitor._pair_quality_cache["ETH-BTC"]["successful_hits"] == 1
        assert monitor._pair_quality_cache["ETH-BTC"]["score"] == pytest.approx(0.16)

    @pytest.mark.asyncio
    async def test_synthetic_timeframe_aggregates(self):
        """Synthetic timeframes (e.g., THREE_MINUTE) aggregate from base candles."""
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        base_candles = [{"open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 100}] * 30
        aggregated = [{"open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 300}] * 10

        with patch("app.monitor.candle_cache.SYNTHETIC_TIMEFRAMES", {"THREE_MINUTE": ("ONE_MINUTE", 3)}), \
             patch.object(monitor, "get_candles_cached", new_callable=AsyncMock, return_value=base_candles), \
             patch("app.monitor.candle_cache.fill_candle_gaps", return_value=base_candles), \
             patch("app.monitor.candle_cache.aggregate_candles", return_value=aggregated), \
             patch("app.monitor.candle_cache.timeframe_to_seconds", return_value=60):
            # Call the real method by using the original class method bound to monitor
            result = await MultiBotMonitor.get_candles_cached(monitor, "ETH-BTC", "THREE_MINUTE", 100)

        assert result == aggregated

    @pytest.mark.asyncio
    async def test_synthetic_timeframe_aligns_groups_to_exchange_boundaries(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        base_candles = [
            {
                "start": start,
                "open": 1,
                "high": 1,
                "low": 1,
                "close": 1,
                "volume": 1,
            }
            for start in range(60, 600, 60)
        ]

        with (
            patch.object(
                monitor,
                "get_candles_cached",
                new_callable=AsyncMock,
                return_value=base_candles,
            ) as base_fetch,
            patch("app.monitor.candle_cache.fill_candle_gaps", return_value=base_candles),
        ):
            result = await MultiBotMonitor.get_candles_cached(
                monitor,
                "ETH-BTC",
                "THREE_MINUTE",
                2,
            )

        assert len(result) == 2
        assert all(int(candle["start"]) % 180 == 0 for candle in result)
        assert all(candle.get("_partial") is not True for candle in result)
        base_fetch.assert_awaited_once_with("ETH-BTC", "ONE_MINUTE", 8)

    @pytest.mark.asyncio
    async def test_synthetic_timeframe_caps_and_caches_single_request_capacity(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        exchange.get_candles = AsyncMock(return_value=[
            {
                "start": start,
                "open": 1,
                "high": 1,
                "low": 1,
                "close": 1,
                "volume": 1,
            }
            for start in range(60, 18_000, 60)
        ])

        with patch("app.monitor.candle_cache.time.time", return_value=18_000):
            first = await monitor.get_candles_cached("ETH-BTC", "THREE_MINUTE", 200)
            second = await monitor.get_candles_cached("ETH-BTC", "THREE_MINUTE", 200)

        assert len(first) == 99
        assert second == first
        assert monitor._candle_cache["ETH-BTC:THREE_MINUTE"][2] == 99
        exchange.get_candles.assert_awaited_once_with(
            product_id="ETH-BTC",
            start=60,
            end=18_000,
            granularity="ONE_MINUTE",
        )

    @pytest.mark.asyncio
    async def test_native_timeframe_discards_inclusive_forming_boundary(self):
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        exchange.get_candles = AsyncMock(return_value=[
            {"start": 120, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1},
            {"start": 180, "open": 2, "high": 2, "low": 2, "close": 2, "volume": 1},
        ])

        with patch("app.monitor.candle_cache.time.time", return_value=210):
            result = await monitor.get_candles_cached("ETH-BTC", "ONE_MINUTE", 1)

        assert result == [
            {"start": 120, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1},
        ]
        exchange.get_candles.assert_awaited_once_with(
            product_id="ETH-BTC",
            start=120,
            end=180,
            granularity="ONE_MINUTE",
        )

    @pytest.mark.asyncio
    async def test_returns_empty_on_exchange_error(self):
        exchange = _make_exchange()
        exchange.get_candles = AsyncMock(side_effect=Exception("API timeout"))
        monitor = MultiBotMonitor(exchange=exchange)

        with patch("app.monitor.candle_cache.SYNTHETIC_TIMEFRAMES", {}), \
             patch("app.monitor.candle_cache.timeframe_to_seconds", return_value=300):
            result = await monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100)

        assert result == []

    @pytest.mark.asyncio
    async def test_concurrent_misses_same_key_coalesce_into_one_fetch(self):
        """N concurrent callers for the same pair/timeframe share ONE exchange
        call. Critical for the exchange rate budget — pairs are processed
        concurrently, so without coalescing a cold cache fans out N identical
        API requests."""
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        candles = [{"open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 100}]

        async def slow_fetch(**kwargs):
            await asyncio.sleep(0.02)
            return list(candles)

        exchange.get_candles = AsyncMock(side_effect=slow_fetch)

        with patch("app.monitor.candle_cache.fill_candle_gaps", return_value=candles), \
             patch("app.monitor.candle_cache.timeframe_to_seconds", return_value=300):
            results = await asyncio.gather(*[
                monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100)
                for _ in range(5)
            ])

        assert all(r == candles for r in results)
        assert exchange.get_candles.await_count == 1

    @pytest.mark.asyncio
    async def test_concurrent_misses_different_keys_fetch_independently(self):
        """Coalescing is per pair/timeframe — distinct keys still fetch in
        parallel rather than serializing behind one global lock."""
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        candles = [{"open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 100}]

        async def slow_fetch(**kwargs):
            await asyncio.sleep(0.02)
            return list(candles)

        exchange.get_candles = AsyncMock(side_effect=slow_fetch)

        with patch("app.monitor.candle_cache.fill_candle_gaps", return_value=candles), \
             patch("app.monitor.candle_cache.timeframe_to_seconds", return_value=300):
            await asyncio.gather(
                monitor.get_candles_cached("ETH-BTC", "FIVE_MINUTE", 100),
                monitor.get_candles_cached("ADA-BTC", "FIVE_MINUTE", 100),
            )

        assert exchange.get_candles.await_count == 2


# ===========================================================================
# Class: TestProcessBot
# ===========================================================================


class TestProcessBot:
    """Tests for MultiBotMonitor.process_bot() dispatch logic."""

    @pytest.mark.asyncio
    async def test_dispatches_to_bull_flag_processor(self, db_session):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(strategy_type="bull_flag")

        with patch(
            "app.monitor.bot_runner._process_bull_flag_bot",
            new_callable=AsyncMock,
            return_value={"scanned": 5},
        ) as mock_bf:
            result = await monitor.process_bot(db_session, bot)

        mock_bf.assert_called_once_with(monitor, db_session, bot)
        assert result == {"scanned": 5}

    @pytest.mark.asyncio
    async def test_dispatches_to_batch_analysis(self, db_session):
        """When strategy supports batch analysis and >1 pairs, use batch mode."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(product_ids=["ETH-BTC", "SOL-BTC"], strategy_config={"max_concurrent_deals": 5})

        mock_strategy = MagicMock()
        mock_strategy.analyze_multiple_pairs_batch = AsyncMock()

        # Mock the DB query for open positions
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        with patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=mock_strategy,
        ), patch(
            "app.monitor.bot_runner._process_bot_batch",
            new_callable=AsyncMock,
            return_value={"ETH-BTC": {}, "SOL-BTC": {}},
        ) as mock_batch, patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"ETH-BTC", "SOL-BTC"},
        ):
            result = await monitor.process_bot(db_session, bot)

        mock_batch.assert_called_once()
        assert "ETH-BTC" in result

    @pytest.mark.asyncio
    async def test_sequential_processing_single_pair(self, db_session):
        """Single-pair bot uses sequential processing (not batch)."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(product_ids=["ETH-BTC"], strategy_config={"max_concurrent_deals": 1})

        mock_strategy = MagicMock(spec=[])  # no analyze_multiple_pairs_batch attr

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        with patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=mock_strategy,
        ), patch(
            "app.monitor.bot_runner._process_bot_pair",
            new_callable=AsyncMock,
            return_value={"action": "none"},
        ) as mock_pair, patch(
            "app.monitor.multi_bot_monitor.asyncio.sleep",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"ETH-BTC"},
        ):
            result = await monitor.process_bot(db_session, bot)

        mock_pair.assert_called_once()
        assert "ETH-BTC" in result

    @pytest.mark.asyncio
    async def test_stream_owned_bot_only_rest_scans_open_position_pairs(self, db_session):
        """REST retains DCA/exit coverage without fetching stream-owned new-entry pairs."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(
            strategy_type="indicator_based",
            product_ids=["ETH-USD", "SOL-USD"],
            strategy_config={"base_order_conditions": [{"type": "rsi"}]},
        )
        bot.market_type = "spot"
        bot.exchange_type = "cex"
        position = _make_position(product_id="ETH-USD")
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [position]
        db_session.execute = AsyncMock(return_value=mock_result)

        processed_pairs = []

        async def fake_pair(_monitor, _db, _bot, product_id, **_kwargs):
            processed_pairs.append(product_id)
            return {"action": "none", "pair": product_id}

        with (
            patch("app.monitor.bot_runner.rest_owns_new_entries", return_value=False) as ownership,
            patch("app.monitor.bot_runner.stream_account_eligible",
                  new_callable=AsyncMock, return_value=True) as eligibility,
            patch("app.monitor.bot_runner.StrategyRegistry.get_strategy", return_value=MagicMock(spec=[])),
            patch(
                "app.monitor.scannable_pairs.get_available_trading_products",
                new_callable=AsyncMock,
                return_value={"ETH-USD", "SOL-USD"},
            ),
            patch("app.monitor.bot_runner._process_bot_pair", side_effect=fake_pair),
            patch("app.monitor.multi_bot_monitor.asyncio.sleep", new_callable=AsyncMock),
        ):
            result = await monitor.process_bot(db_session, bot)

        assert processed_pairs == ["ETH-USD"]
        assert set(result) == {"ETH-USD"}
        eligibility.assert_awaited_once_with(db_session, bot.account_id)
        ownership.assert_called_once()
        assert ownership.call_args.args[:3] == (bot.account_id, bot.id, bot.user_id)
        assert ownership.call_args.kwargs == {
            "strategy_type": "indicator_based",
            "strategy_config": bot.strategy_config,
            "account_eligible": True,
            "bot_market_type": "spot",
            "bot_exchange_type": "cex",
        }

    @pytest.mark.asyncio
    async def test_wide_bot_processes_only_pair_slice_per_cycle(self, db_session):
        """Wide scanner bots yield after a bounded pair slice."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        product_ids = [f"COIN{i}-USD" for i in range(60)]
        bot = _make_bot(product_ids=product_ids, strategy_config={"max_concurrent_deals": 100})

        mock_strategy = MagicMock(spec=[])  # no batch analyzer attr
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        processed_pairs = []

        async def fake_pair(_monitor, _db, _bot, product_id, **_kwargs):
            processed_pairs.append(product_id)
            return {"action": "none", "pair": product_id}

        with patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=mock_strategy,
        ), patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value=set(product_ids),
        ), patch(
            "app.monitor.bot_runner._process_bot_pair",
            side_effect=fake_pair,
        ), patch(
            "app.monitor.multi_bot_monitor.asyncio.sleep",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.multi_bot_monitor.async_session_maker"
        ) as mock_session_maker:
            mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await monitor.process_bot(db_session, bot)

        assert processed_pairs == product_ids[:6]
        assert set(result) == set(product_ids[:6])
        assert monitor._bot_pair_scan_cursor[bot.id] == 6

    @pytest.mark.asyncio
    async def test_wide_bot_fetches_candles_only_for_post_filter_slice(self, db_session):
        """Unavailable configured pairs must not consume speculative candle requests."""
        exchange = _make_exchange()
        monitor = MultiBotMonitor(exchange=exchange)
        product_ids = [f"COIN{i}-USD" for i in range(40)]
        eligible_pairs = product_ids[20:]
        bot = _make_bot(product_ids=product_ids, strategy_config={"max_concurrent_deals": 100})

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        async def fetch_selected_pair(monitor_self, _db, _bot, product_id, **_kwargs):
            await monitor_self.get_candles_cached(product_id, "FIVE_MINUTE", 1)
            return {"action": "none", "pair": product_id}

        with (
            patch("app.monitor.bot_runner.StrategyRegistry.get_strategy", return_value=MagicMock(spec=[])),
            patch(
                "app.monitor.scannable_pairs.get_available_trading_products",
                new_callable=AsyncMock,
                return_value=set(eligible_pairs),
            ),
            patch("app.monitor.bot_runner._process_bot_pair", side_effect=fetch_selected_pair),
            patch("app.monitor.multi_bot_monitor.asyncio.sleep", new_callable=AsyncMock),
            patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_session_maker,
        ):
            mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await monitor.process_bot(db_session, bot)

        fetched_products = [call.kwargs["product_id"] for call in exchange.get_candles.await_args_list]
        assert len(fetched_products) == 6
        assert set(fetched_products) == set(eligible_pairs[:6])
        assert set(result) == set(eligible_pairs[:6])

    @pytest.mark.asyncio
    async def test_stopped_bot_only_monitors_open_positions(self, db_session):
        """Stopped bot (is_active=False) filters to pairs with open positions only."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(is_active=False, product_ids=["ETH-BTC", "SOL-BTC"])

        pos = _make_position(product_id="ETH-BTC")
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])

        with patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=mock_strategy,
        ), patch(
            "app.monitor.bot_runner._process_bot_pair",
            new_callable=AsyncMock,
            return_value={"action": "none"},
        ) as mock_pair, patch(
            "app.monitor.multi_bot_monitor.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            await monitor.process_bot(db_session, bot)

        # Should only process ETH-BTC (the one with an open position)
        assert mock_pair.call_count == 1
        call_args = mock_pair.call_args
        assert call_args[0][3] == "ETH-BTC"  # product_id argument

    @pytest.mark.asyncio
    async def test_stopped_bot_no_positions_returns_skip(self, db_session):
        """Stopped bot with no open positions returns skip."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(is_active=False, product_ids=["ETH-BTC"])

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        result = await monitor.process_bot(db_session, bot)
        assert result.get("action") == "skip"

    @pytest.mark.asyncio
    async def test_unavailable_configured_pair_is_skipped_before_processing(self, db_session):
        """Configured pairs missing from the product cache should not hit candles/API."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(
            product_ids=["AAVE-USD", "MEDIA-USD", "SOL-USD"],
            strategy_config={"max_concurrent_deals": 5},
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])
        processed_pairs = []

        async def fake_pair(monitor_self, db, bot_, product_id, **kwargs):
            processed_pairs.append(product_id)
            return {"action": "none", "pair": product_id}

        with patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=mock_strategy,
        ), patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"AAVE-USD", "SOL-USD"},
        ), patch(
            "app.monitor.bot_runner._process_bot_pair",
            side_effect=fake_pair,
        ), patch(
            "app.monitor.multi_bot_monitor.asyncio.sleep",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.multi_bot_monitor.async_session_maker"
        ) as mock_session_maker:
            mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await monitor.process_bot(db_session, bot)

        assert set(processed_pairs) == {"AAVE-USD", "SOL-USD"}
        assert "MEDIA-USD" not in result

    @pytest.mark.asyncio
    async def test_unavailable_pair_with_open_position_is_still_processed(self, db_session):
        """Existing positions must remain manageable even if the pair leaves listings."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(
            product_ids=["AAVE-USD", "MEDIA-USD"],
            strategy_config={"max_concurrent_deals": 5},
        )

        pos = _make_position(product_id="MEDIA-USD")
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])
        processed_pairs = []

        async def fake_pair(monitor_self, db, bot_, product_id, **kwargs):
            processed_pairs.append(product_id)
            return {"action": "none", "pair": product_id}

        with patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=mock_strategy,
        ), patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"AAVE-USD"},
        ), patch(
            "app.monitor.bot_runner._process_bot_pair",
            side_effect=fake_pair,
        ), patch(
            "app.monitor.multi_bot_monitor.asyncio.sleep",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.multi_bot_monitor.async_session_maker"
        ) as mock_session_maker:
            mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await monitor.process_bot(db_session, bot)

        assert set(processed_pairs) == {"AAVE-USD", "MEDIA-USD"}
        assert "MEDIA-USD" in result

    @pytest.mark.asyncio
    async def test_process_bot_returns_error_on_exception(self, db_session):
        """Exceptions in processing are caught and returned as error dict."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(strategy_type="unknown_strategy")
        # get_trading_pairs raises
        bot.get_trading_pairs = MagicMock(side_effect=RuntimeError("boom"))

        result = await monitor.process_bot(db_session, bot)
        assert "error" in result

    @pytest.mark.asyncio
    async def test_at_max_capacity_only_analyzes_position_pairs(self, db_session):
        """When open_count >= max_concurrent_deals, only pairs with positions are analyzed."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(
            product_ids=["ETH-BTC", "SOL-BTC", "ADA-BTC"],
            strategy_config={"max_concurrent_deals": 1},
        )

        pos = _make_position(product_id="SOL-BTC")
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])  # no batch method

        with patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=mock_strategy,
        ), patch(
            "app.monitor.bot_runner._process_bot_pair",
            new_callable=AsyncMock,
            return_value={"action": "hold"},
        ) as mock_pair, patch(
            "app.monitor.multi_bot_monitor.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            await monitor.process_bot(db_session, bot)

        # Only SOL-BTC should be processed (has position, at capacity)
        assert mock_pair.call_count == 1


# ===========================================================================
# Class: TestLogAiDecision
# ===========================================================================


class TestLogAiDecision:
    """Tests for MultiBotMonitor.log_ai_decision()."""

    @pytest.mark.asyncio
    async def test_creates_log_entry(self):
        monitor = MultiBotMonitor()
        bot = _make_bot()
        mock_db = MagicMock()
        mock_db.add = MagicMock()

        signal_data = {"signal_type": "buy", "confidence": 85, "reasoning": "Bullish MACD crossover"}
        pair_data = {"current_price": 0.051}

        with patch("app.models.AIBotLog") as MockLog:
            mock_entry = MagicMock()
            MockLog.return_value = mock_entry
            result = await monitor.log_ai_decision(mock_db, bot, "ETH-BTC", signal_data, pair_data)

        assert result is mock_entry
        mock_db.add.assert_called_once_with(mock_entry)

    @pytest.mark.asyncio
    async def test_log_links_existing_position(self):
        monitor = MultiBotMonitor()
        bot = _make_bot()
        mock_db = MagicMock()
        mock_db.add = MagicMock()

        pos = _make_position(product_id="ETH-BTC")
        signal_data = {"signal_type": "sell", "confidence": 90, "reasoning": "TP hit"}
        pair_data = {"current_price": 0.060}

        with patch("app.models.AIBotLog") as MockLog:
            mock_entry = MagicMock()
            MockLog.return_value = mock_entry
            await monitor.log_ai_decision(mock_db, bot, "ETH-BTC", signal_data, pair_data, [pos])

        # Verify position_id was set on the log entry
        assert MockLog.call_args[1]["position_id"] == pos.id

    @pytest.mark.asyncio
    async def test_log_returns_none_on_exception(self):
        """Exception in logging should not propagate — returns None."""
        monitor = MultiBotMonitor()
        bot = _make_bot()
        mock_db = MagicMock()
        mock_db.add = MagicMock(side_effect=Exception("DB error"))

        with patch("app.models.AIBotLog") as MockLog:
            MockLog.return_value = MagicMock()
            result = await monitor.log_ai_decision(
                mock_db, bot, "ETH-BTC",
                {"signal_type": "hold", "confidence": 50, "reasoning": "test"},
                {"current_price": 0.05},
            )
        assert result is None


# ===========================================================================
# Class: TestStartStop
# ===========================================================================


class TestStartStop:
    """Tests for start/stop lifecycle."""

    def test_start_sets_running(self):
        monitor = MultiBotMonitor()
        # monitor_loop must not produce a real coroutine here — create_task is
        # mocked, so the coroutine would never be awaited
        monitor.monitor_loop = MagicMock()
        with patch("app.monitor.multi_bot_monitor.asyncio.create_task"):
            monitor.start()
        assert monitor.running is True

    def test_start_ignores_duplicate(self):
        monitor = MultiBotMonitor()
        monitor.running = True
        with patch("app.monitor.multi_bot_monitor.asyncio.create_task") as mock_create:
            monitor.start()
        mock_create.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_sets_running_false(self):
        monitor = MultiBotMonitor()
        monitor.running = True

        async def _noop():
            pass

        monitor.task = asyncio.ensure_future(_noop())
        await monitor.task  # let it complete first
        await monitor.stop()
        assert monitor.running is False

    @pytest.mark.asyncio
    async def test_stop_stops_order_monitor(self):
        monitor = MultiBotMonitor()
        monitor.running = True

        async def _noop():
            pass

        monitor.task = asyncio.ensure_future(_noop())
        await monitor.task  # let it complete first
        mock_order_monitor = MagicMock()
        mock_order_monitor.stop = AsyncMock()
        monitor.order_monitor = mock_order_monitor

        await monitor.stop()
        mock_order_monitor.stop.assert_called_once()


# ===========================================================================
# Class: TestConcurrentPairProcessing
# ===========================================================================


class TestConcurrentPairProcessing:
    """
    Tests that sequential pair processing uses asyncio.gather() for concurrency
    while honouring the per-bot semaphore.
    """

    @pytest.mark.asyncio
    async def test_all_pairs_processed_concurrently(self, db_session):
        """All pairs in a multi-pair bot are processed and results returned."""
        pairs = ["ETH-BTC", "SOL-BTC", "ADA-BTC", "DOT-BTC", "LINK-BTC", "MATIC-BTC"]
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(
            product_ids=pairs,
            strategy_config={"max_concurrent_deals": 10},
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])  # no batch method

        call_order = []

        async def fake_pair(monitor_self, db, bot_, product_id, **kwargs):
            call_order.append(product_id)
            return {"action": "none", "pair": product_id}

        with patch("app.monitor.bot_runner.StrategyRegistry.get_strategy", return_value=mock_strategy), \
             patch("app.monitor.bot_runner._process_bot_pair", side_effect=fake_pair), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new_callable=AsyncMock), \
             patch("app.monitor.scannable_pairs.get_available_trading_products",
                   new_callable=AsyncMock, return_value=set(pairs)), \
             patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_session_maker:
            # Each pair call to async_session_maker yields a usable session context manager
            mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await monitor.process_bot(db_session, bot)

        assert set(result.keys()) == set(pairs), "All pairs must appear in results"
        assert len(call_order) == len(pairs), "Each pair must be processed exactly once"

    @pytest.mark.asyncio
    async def test_semaphore_limits_concurrent_pairs(self, db_session):
        """Pairs run concurrently (> 1 at once) but no more than PAIR_CONCURRENCY at a time.

        Uses real asyncio.sleep(0) by patching compute_pair_processing_delay=0 so tasks
        actually yield to the event loop and we can observe true concurrency.
        """
        pairs = [f"COIN{i}-BTC" for i in range(10)]
        monitor = MultiBotMonitor(exchange=_make_exchange())
        # Force a known concurrency level — compute_dynamic_concurrency() is
        # RAM-sensitive and returns 1 on low-memory hosts (e.g. t2.micro CI),
        # which makes this test flaky. Fix it to 5 for deterministic behavior.
        monitor._pair_concurrency = 5
        bot = _make_bot(product_ids=pairs, strategy_config={"max_concurrent_deals": 20})

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])

        # Track max concurrent executions
        concurrent_count = 0
        max_concurrent = 0

        async def fake_pair(monitor_self, db, bot_, product_id, **kwargs):
            nonlocal concurrent_count, max_concurrent
            concurrent_count += 1
            max_concurrent = max(max_concurrent, concurrent_count)
            await asyncio.sleep(0)  # real yield — lets other tasks advance
            concurrent_count -= 1
            return {"action": "none"}

        pair_concurrency = monitor._pair_concurrency

        # Patch constant to 0 so asyncio.sleep(0) is used in _process_pair_task,
        # which is a real yield and allows other tasks to interleave.
        with patch("app.monitor.bot_runner.StrategyRegistry.get_strategy", return_value=mock_strategy), \
             patch("app.monitor.bot_runner._process_bot_pair", side_effect=fake_pair), \
             patch("app.monitor.bot_runner.compute_pair_processing_delay", return_value=0), \
             patch("app.monitor.scannable_pairs.get_available_trading_products",
                   new_callable=AsyncMock, return_value=set(pairs)), \
             patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_session_maker:
            mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

            await monitor.process_bot(db_session, bot)

        # Upper bound: semaphore must not be exceeded
        assert max_concurrent <= pair_concurrency, (
            f"Semaphore exceeded: expected max {pair_concurrency}, got {max_concurrent}"
        )
        # Lower bound: must achieve actual concurrency (> 1 pair at a time)
        assert max_concurrent > 1, (
            f"Expected concurrent pair execution (> 1), but max was {max_concurrent} — "
            "pairs appear to be processing sequentially"
        )

    @pytest.mark.asyncio
    async def test_one_pair_error_does_not_block_others(self, db_session):
        """An exception in one pair task returns error dict but lets other pairs complete."""
        pairs = ["ETH-BTC", "FAIL-BTC", "SOL-BTC"]
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(product_ids=pairs, strategy_config={"max_concurrent_deals": 5})

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])

        async def fake_pair(monitor_self, db, bot_, product_id, **kwargs):
            if product_id == "FAIL-BTC":
                raise ValueError("simulated API failure")
            return {"action": "none", "pair": product_id}

        with patch("app.monitor.bot_runner.StrategyRegistry.get_strategy", return_value=mock_strategy), \
             patch("app.monitor.bot_runner._process_bot_pair", side_effect=fake_pair), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new_callable=AsyncMock), \
             patch("app.monitor.scannable_pairs.get_available_trading_products",
                   new_callable=AsyncMock, return_value=set(pairs)), \
             patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_session_maker:
            mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await monitor.process_bot(db_session, bot)

        assert "error" in result.get("FAIL-BTC", {})
        assert result.get("ETH-BTC", {}).get("action") == "none"
        assert result.get("SOL-BTC", {}).get("action") == "none"

    @pytest.mark.asyncio
    async def test_cancelled_pair_does_not_break_result_collection(self, db_session):
        """A cancelled pair task must not be unpacked as a successful pair result."""
        from app.monitor.bot_runner import _process_pairs_sequentially

        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(
            product_ids=["CANCELLED-BTC", "SOL-BTC"],
            strategy_config={"max_concurrent_deals": 5},
        )

        async def fake_pair(_monitor, _db, _bot, product_id, **_kwargs):
            if product_id == "CANCELLED-BTC":
                raise asyncio.CancelledError()
            return {"action": "none", "pair": product_id}

        with (
            patch("app.monitor.bot_runner._process_bot_pair", side_effect=fake_pair),
            patch("app.monitor.bot_runner.compute_pair_processing_delay", return_value=0),
            patch("app.monitor.bot_runner.async_session_maker") as mock_session_maker,
        ):
            mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await _process_pairs_sequentially(
                monitor,
                bot,
                ["CANCELLED-BTC", "SOL-BTC"],
                [],
                skip_ai_analysis=False,
            )

        assert result == {"SOL-BTC": {"action": "none", "pair": "SOL-BTC"}}

    @pytest.mark.asyncio
    async def test_hung_pair_times_out_does_not_block_others(self, db_session):
        """A pair task that hangs must time out and let other pairs complete."""
        pairs = ["ETH-BTC", "HANG-BTC", "SOL-BTC"]
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(product_ids=pairs, strategy_config={"max_concurrent_deals": 5})

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])

        # Use a real event (asyncio.Event) to simulate a hang that never sets,
        # so the wait_for timeout fires.  We can't use asyncio.sleep because
        # it's patched to a no-op in this test.
        hang_event = asyncio.Event()

        async def fake_pair(monitor_self, db, bot_, product_id, **kwargs):
            if product_id == "HANG-BTC":
                await hang_event.wait()  # never set — hangs forever
            return {"action": "none", "pair": product_id}

        with patch("app.monitor.bot_runner.PAIR_TASK_TIMEOUT_SECONDS", 0.5), \
             patch("app.monitor.bot_runner.StrategyRegistry.get_strategy", return_value=mock_strategy), \
             patch("app.monitor.bot_runner._process_bot_pair", side_effect=fake_pair), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new_callable=AsyncMock), \
             patch("app.monitor.scannable_pairs.get_available_trading_products",
                   new_callable=AsyncMock, return_value=set(pairs)), \
             patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_session_maker:
            mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await monitor.process_bot(db_session, bot)

        # Hung pair must return an error (timeout), not block forever
        assert "error" in result.get("HANG-BTC", {})
        assert "timed out" in result["HANG-BTC"]["error"]
        assert result.get("ETH-BTC", {}).get("action") == "none"
        assert result.get("SOL-BTC", {}).get("action") == "none"


# ===========================================================================
# Class: TestCleanupCaches
# ===========================================================================


class TestCleanupCaches:
    """Tests for MultiBotMonitor.cleanup_caches() eviction."""

    def test_cleanup_evicts_expired_candles(self):
        monitor = MultiBotMonitor()
        now = utcnow_epoch()
        # Fresh entry: should stay
        monitor._candle_cache["ETH-BTC:FIVE_MINUTE"] = (now, [{"close": 1}], 100)
        # Old entry: should evict (TTL is CANDLE_CACHE_DEFAULT_TTL; use huge age)
        monitor._candle_cache["BTC-USD:ONE_HOUR"] = (now - 10_000_000, [{"close": 2}], 100)
        monitor._empty_candle_cache["ETH-BTC:FIVE_MINUTE"] = 101.0
        monitor._empty_candle_cache["BTC-USD:ONE_HOUR"] = 0.0

        with patch("app.monitor.multi_bot_monitor.time.monotonic", return_value=100.0):
            result = monitor.cleanup_caches()
        assert result["candles_evicted"] >= 1
        assert result["empty_candles_evicted"] >= 1
        assert "ETH-BTC:FIVE_MINUTE" in monitor._candle_cache
        assert "ETH-BTC:FIVE_MINUTE" in monitor._empty_candle_cache

    def test_cleanup_evicts_stale_indicators(self):
        monitor = MultiBotMonitor()
        # Active bot id=1 in _bot_next_check
        monitor._bot_next_check[1] = 9999999999
        # Indicator key for active bot (stays) and stale bot (evicted)
        monitor._previous_indicators_cache[(10, 1, "ETH-BTC")] = {"rsi": 50}
        monitor._previous_indicators_cache[(20, 99, "DEAD-BTC")] = {"rsi": 70}

        result = monitor.cleanup_caches()
        assert (10, 1, "ETH-BTC") in monitor._previous_indicators_cache
        assert (20, 99, "DEAD-BTC") not in monitor._previous_indicators_cache
        assert result["indicators_evicted"] >= 1

    def test_cleanup_returns_remaining_counts(self):
        monitor = MultiBotMonitor()
        result = monitor.cleanup_caches()
        assert "candles_remaining" in result
        assert "empty_candles_remaining" in result
        assert "indicators_remaining" in result
        assert "exchange_remaining" in result
        assert "bot_next_check" in result


# ===========================================================================
# Class: TestGetActiveBots
# ===========================================================================


class TestGetActiveBots:
    """Tests for MultiBotMonitor.get_active_bots()."""

    @pytest.mark.asyncio
    async def test_returns_active_bots_only(self, db_session):
        """Happy path: returns active bots plus inactive ones with open positions."""
        from app.models import Bot as BotModel
        active = BotModel(
            id=1, name="Active", user_id=1, strategy_type="macd_dca",
            is_active=True, strategy_config={}, check_interval_seconds=300,
            budget_percentage=10.0, product_ids=["ETH-BTC"],
        )
        inactive_no_pos = BotModel(
            id=2, name="Inactive", user_id=1, strategy_type="macd_dca",
            is_active=False, strategy_config={}, check_interval_seconds=300,
            budget_percentage=10.0, product_ids=["SOL-BTC"],
        )
        db_session.add_all([active, inactive_no_pos])
        await db_session.flush()

        monitor = MultiBotMonitor()
        result = await monitor.get_active_bots(db_session)
        ids = {b.id for b in result}
        assert 1 in ids
        assert 2 not in ids  # inactive with no positions is excluded

    @pytest.mark.asyncio
    async def test_empty_when_no_bots(self, db_session):
        """Edge case: no bots returns empty list."""
        monitor = MultiBotMonitor()
        result = await monitor.get_active_bots(db_session)
        assert result == []

    @pytest.mark.asyncio
    async def test_active_bots_are_prioritized_by_oldest_signal_check(self, db_session):
        """Long-starved active bots must enter a constrained monitor wave first."""
        from app.models import Bot as BotModel

        newest = BotModel(
            id=1, name="Newest", user_id=1, strategy_type="macd_dca", is_active=True,
            strategy_config={}, check_interval_seconds=300, budget_percentage=10.0,
            product_ids=["ETH-BTC"], last_signal_check=utcnow(),
        )
        oldest = BotModel(
            id=2, name="Oldest", user_id=1, strategy_type="macd_dca", is_active=True,
            strategy_config={}, check_interval_seconds=300, budget_percentage=10.0,
            product_ids=["SOL-BTC"], last_signal_check=utcnow() - timedelta(days=1),
        )
        never_checked = BotModel(
            id=3, name="Never", user_id=1, strategy_type="macd_dca", is_active=True,
            strategy_config={}, check_interval_seconds=300, budget_percentage=10.0,
            product_ids=["ADA-BTC"], last_signal_check=None,
        )
        db_session.add_all([newest, oldest, never_checked])
        await db_session.flush()

        result = await MultiBotMonitor().get_active_bots(db_session)

        assert [bot.id for bot in result] == [3, 2, 1]


# ===========================================================================
# Class: TestGetStatus
# ===========================================================================


class TestGetStatus:
    """Tests for MultiBotMonitor.get_status()."""

    @pytest.mark.asyncio
    async def test_get_status_returns_summary(self, db_session):
        """Happy path: returns running state and bot summary."""
        from app.models import Bot as BotModel
        active = BotModel(
            id=10, name="StatusBot", user_id=1, strategy_type="macd_dca",
            is_active=True, strategy_config={}, check_interval_seconds=300,
            budget_percentage=10.0, product_ids=["ETH-BTC"],
        )
        db_session.add(active)
        await db_session.flush()

        monitor = MultiBotMonitor()
        monitor.running = True
        monitor._monitor_cycle_metrics["bots_due"] = 3
        monitor._monitor_cycle_metrics["pair_scans_requested"] = 42
        monitor._empty_candle_cache["ETH-BTC:ONE_MINUTE"] = 123.0
        monitor._pair_quality_cache["ETH-BTC"] = {"score": 0.6}
        monitor._monitor_cycle_unique_pairs_seen.update({"ETH-BTC", "SOL-BTC"})
        monitor._last_monitor_cycle_summary = {
            "bots_due": 3,
            "bots_scanned": 2,
            "pair_scans_requested": 42,
            "pair_scans_processed": 18,
            "pair_scans_deferred": 24,
            "candle_cache_hits": 9,
            "candle_cache_misses": 3,
            "candle_cache_fresh_fetches": 2,
            "candle_cache_slice_hits": 7,
            "bots_processed": 2,
            "unique_pairs_seen": 2,
            "empty_candles_remaining": 1,
            "pair_quality_tracked": 1,
            "finished_at": "2024-01-01T00:00:00Z",
        }
        monitor._last_monitor_cycle_finished_at = "2024-01-01T00:00:00Z"

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm:
            mock_sm.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_sm.return_value.__aexit__ = AsyncMock(return_value=False)
            result = await monitor.get_status()

        assert result["running"] is True
        assert result["bot_concurrency"] >= 1
        assert result["pair_concurrency"] >= 1
        assert result["active_bots"] >= 1
        assert result["cycle_metrics"]["bots_due"] == 3
        assert result["cycle_metrics"]["pair_scans_requested"] == 42
        assert result["last_cycle_summary"]["pair_scans_processed"] == 18
        assert result["last_cycle_summary"]["unique_pairs_seen"] == 2
        assert result["last_cycle_summary"]["pair_quality_tracked"] == 1
        assert result["last_cycle_summary"]["empty_candles_remaining"] == 1
        assert result["last_cycle_finished_at"] == "2024-01-01T00:00:00Z"
        assert result["empty_candles_remaining"] == 1
        assert result["pair_quality_tracked"] == 1
        assert any(b["name"] == "StatusBot" for b in result["bots"])

    @pytest.mark.asyncio
    async def test_log_cycle_summary_tracks_unique_pairs(self):
        """Cycle summary should expose breadth via unique pair counts."""
        monitor = MultiBotMonitor()
        monitor._reset_monitor_cycle_metrics(2)
        monitor._record_monitor_cycle_metrics(
            pairs_requested=5,
            pairs_processed=3,
            pairs_deferred=2,
            open_position_pairs=1,
            pair_ids=["ETH-USD", "SOL-USD", "ETH-USD"],
        )
        monitor._record_monitor_cycle_metrics(
            pairs_requested=4,
            pairs_processed=4,
            pairs_deferred=0,
            open_position_pairs=0,
            pair_ids=["BTC-USD", "SOL-USD"],
        )

        with patch("app.monitor.multi_bot_monitor.logger") as mock_logger:
            monitor._log_monitor_cycle_metrics(bots_processed=2)

        summary = monitor._last_monitor_cycle_summary
        assert summary["unique_pairs_seen"] == 3
        assert summary["pair_quality_tracked"] == 0
        assert summary["empty_candles_remaining"] == 0
        assert mock_logger.info.called

    @pytest.mark.asyncio
    async def test_get_status_catches_exception(self):
        """Failure case: DB exception does not propagate (returns falsy / error dict)."""
        monitor = MultiBotMonitor()

        broken_sm = MagicMock()
        broken_sm.return_value.__aenter__ = AsyncMock(side_effect=RuntimeError("DB down"))
        broken_sm.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch("app.monitor.multi_bot_monitor.async_session_maker", broken_sm):
            # Should not raise
            result = await monitor.get_status()
        # Method returns None on exception (logger.error path); assert it didn't raise
        assert result is None or isinstance(result, dict)


# ===========================================================================
# Class: TestProcessSingleBot
# ===========================================================================


class TestProcessSingleBot:
    """Tests for MultiBotMonitor._process_single_bot() error handling."""

    @pytest.mark.asyncio
    async def test_skips_when_no_exchange_available(self, db_session):
        """No exchange client = early return, no error."""
        monitor = MultiBotMonitor()
        bot = _make_bot(account_id=99)

        from app.models import Bot as BotModel
        real_bot = BotModel(
            id=bot.id, name=bot.name, user_id=bot.user_id,
            strategy_type=bot.strategy_type, is_active=True,
            account_id=bot.account_id, strategy_config={}, check_interval_seconds=300,
            budget_percentage=10.0, product_ids=["ETH-BTC"],
        )
        db_session.add(real_bot)
        await db_session.flush()

        with patch.object(monitor, "get_exchange_for_bot", new_callable=AsyncMock, return_value=None), \
             patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm:
            mock_sm.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_sm.return_value.__aexit__ = AsyncMock(return_value=False)
            # Should not raise despite missing exchange
            await monitor._process_single_bot(bot.id, bot.name, needs_ai_analysis=False)

    @pytest.mark.asyncio
    async def test_catches_exception_in_processing(self, db_session):
        """Any inner exception is caught — method does not raise."""
        monitor = MultiBotMonitor()
        bot = _make_bot(account_id=99)
        exchange = _make_exchange()

        with patch.object(monitor, "get_exchange_for_bot", new_callable=AsyncMock, return_value=exchange), \
             patch.object(monitor, "process_bot", new_callable=AsyncMock, side_effect=RuntimeError("boom")), \
             patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm:
            mock_sm.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_sm.return_value.__aexit__ = AsyncMock(return_value=False)

            # DB has no matching bot row → local_bot is None → returns early gracefully
            # But we still want to test the try/except path. Insert a matching bot row.
            from app.models import Bot as BotModel
            real_bot = BotModel(
                id=bot.id, name=bot.name, user_id=bot.user_id,
                strategy_type=bot.strategy_type, is_active=True,
                account_id=bot.account_id, strategy_config={}, check_interval_seconds=300,
                budget_percentage=10.0, product_ids=["ETH-BTC"],
            )
            db_session.add(real_bot)
            await db_session.flush()

            # Should not raise
            await monitor._process_single_bot(bot.id, bot.name, needs_ai_analysis=True)


# ===========================================================================
# Class: TestMonitorLoop
# ===========================================================================


class TestMonitorLoop:
    """Tests for MultiBotMonitor.monitor_loop() — the top-level scheduler.

    Strategy: patch async_session_maker so the loop uses a mocked db,
    patch asyncio.sleep to a no-op so the 10s interval doesn't block
    the test, and stop the loop after one iteration by flipping
    self.running=False inside a side_effect on get_active_bots.
    """

    @staticmethod
    async def _noop_sleep(*_args, **_kwargs):
        """Stand-in for asyncio.sleep so the test doesn't wait 10s."""
        return None

    def _mock_session_maker(self, mock_sm, db_session):
        mock_sm.return_value.__aenter__ = AsyncMock(return_value=db_session)
        mock_sm.return_value.__aexit__ = AsyncMock(return_value=False)

    @pytest.mark.asyncio
    async def test_empty_bot_list_logs_warning_and_continues(self, db_session):
        """Happy path: no active bots → logs warning, sleeps, exits cleanly
        when running flips to False."""
        monitor = MultiBotMonitor()
        monitor.running = True

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return []

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new=self._noop_sleep):
            self._mock_session_maker(mock_sm, db_session)
            await monitor.monitor_loop()

        assert monitor.running is False

    @pytest.mark.asyncio
    async def test_processes_due_bot_skips_not_due_bot(self, db_session):
        """Due bots (current_ts >= _bot_next_check) get scheduled; bots
        with future _bot_next_check are skipped with no _process_single_bot
        call for them."""
        monitor = MultiBotMonitor()
        monitor.running = True

        due_bot = _make_bot(bot_id=1, name="Due")
        not_due_bot = _make_bot(bot_id=2, name="NotDue")

        current_ts = int(utcnow_epoch())
        monitor._bot_next_check = {
            due_bot.id: current_ts - 60,        # 60s overdue
            not_due_bot.id: current_ts + 600,   # 10min in the future
        }

        process_calls = []

        async def _track_process(bot_id, bot_name, needs_ai_analysis, **_kwargs):
            process_calls.append(bot_id)

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return [due_bot, not_due_bot]

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch.object(monitor, "_process_single_bot", side_effect=_track_process), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new=self._noop_sleep):
            self._mock_session_maker(mock_sm, db_session)
            await monitor.monitor_loop()

        assert due_bot.id in process_calls
        assert not_due_bot.id not in process_calls

    @pytest.mark.asyncio
    async def test_parent_session_closes_before_processing_due_bots(self, db_session):
        """Trader scheduler should not hold the parent DB transaction while
        per-bot processing runs in isolated sessions."""
        monitor = MultiBotMonitor()
        monitor.running = True
        due_bot = _make_bot(bot_id=1, name="Due")
        session_exited = {"value": False}

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return [due_bot]

        async def _track_process(bot_id, bot_name, needs_ai_analysis, **_kwargs):
            assert session_exited["value"] is True
            assert bot_id == due_bot.id
            assert bot_name == due_bot.name

        async def _exit(*_args, **_kwargs):
            session_exited["value"] = True
            return False

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch.object(monitor, "_process_single_bot", side_effect=_track_process), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new=self._noop_sleep):
            mock_sm.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_sm.return_value.__aexit__ = AsyncMock(side_effect=_exit)
            await monitor.monitor_loop()

        assert session_exited["value"] is True

    @pytest.mark.asyncio
    async def test_collects_due_bots_before_parent_session_closes(self, db_session):
        """The due-bot query needs the parent session before worker dispatch."""
        monitor = MultiBotMonitor()
        monitor.running = True
        due_bot = _make_bot(bot_id=1, name="Due")
        session_exited = {"value": False}

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return [due_bot]

        async def _collect_due_bots(db, bots):
            assert db is db_session
            assert bots == [due_bot]
            assert session_exited["value"] is False
            return [(due_bot.id, due_bot.name, True, 300, 60)]

        async def _track_process(bot_id, bot_name, needs_ai_analysis, **_kwargs):
            assert session_exited["value"] is True
            assert (bot_id, bot_name, needs_ai_analysis) == (due_bot.id, due_bot.name, True)

        async def _exit(*_args, **_kwargs):
            session_exited["value"] = True
            return False

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch.object(monitor, "_collect_due_bots", side_effect=_collect_due_bots), \
             patch.object(monitor, "_process_single_bot", side_effect=_track_process), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new=self._noop_sleep):
            mock_sm.return_value.__aenter__ = AsyncMock(return_value=db_session)
            mock_sm.return_value.__aexit__ = AsyncMock(side_effect=_exit)
            await monitor.monitor_loop()

        assert session_exited["value"] is True

    @pytest.mark.asyncio
    async def test_staggers_first_iteration_when_many_bots(self, db_session):
        """Edge case: first iteration with >5 bots and empty _bot_next_check
        staggers bots in groups of 5 every 2s to avoid DB contention."""
        monitor = MultiBotMonitor()
        monitor.running = True
        monitor._bot_next_check = {}  # empty = first iteration

        bots = [_make_bot(bot_id=i, name=f"B{i}") for i in range(1, 12)]  # 11 bots

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return bots

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch.object(monitor, "_process_single_bot", new_callable=AsyncMock), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new=self._noop_sleep):
            self._mock_session_maker(mock_sm, db_session)
            await monitor.monitor_loop()

        # All 11 bots got scheduled entries
        assert len(monitor._bot_next_check) == 11
        # First 5 bots scheduled immediately (delay = 0), next 5 at +2s, 11th at +4s
        timestamps = sorted(monitor._bot_next_check.values())
        # Three distinct stagger groups: 0s, 2s, 4s offsets
        unique_offsets = len(set(t - timestamps[0] for t in timestamps))
        assert unique_offsets == 3

    @pytest.mark.asyncio
    async def test_adjusts_concurrency_when_capacity_changes(self, db_session):
        """Dynamic concurrency branch: when compute_dynamic_concurrency
        returns different values than cached, monitor rebuilds the
        bot semaphore and logs the adjustment."""
        monitor = MultiBotMonitor()
        monitor.running = True
        # Seed with known starting concurrency
        monitor._bot_concurrency = 3
        monitor._pair_concurrency = 5

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return []

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch("app.monitor.multi_bot_monitor.compute_dynamic_concurrency", return_value=(7, 9)), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new=self._noop_sleep):
            self._mock_session_maker(mock_sm, db_session)
            await monitor.monitor_loop()

        assert monitor._bot_concurrency == 7
        assert monitor._pair_concurrency == 9
        # Semaphore rebuilt with new bot concurrency value
        assert isinstance(monitor._bot_semaphore, asyncio.Semaphore)

    @pytest.mark.asyncio
    async def test_scheduling_error_on_one_bot_does_not_break_loop(self, db_session):
        """Failure case: if per-bot scheduling logic throws, the bot is
        skipped (logged) but other bots still get processed and the loop
        continues normally."""
        monitor = MultiBotMonitor()
        monitor.running = True

        good_bot = _make_bot(bot_id=1, name="Good")
        bad_bot = _make_bot(bot_id=2, name="Bad")
        # Sabotage calculate_bot_check_interval by making strategy_config
        # non-dict — a TypeError will raise inside the scheduling try block.
        bad_bot.strategy_config = "not-a-dict"

        process_calls = []

        async def _track_process(bot_id, bot_name, needs_ai_analysis, **_kwargs):
            process_calls.append(bot_id)

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return [good_bot, bad_bot]

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch.object(monitor, "_process_single_bot", side_effect=_track_process), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new=self._noop_sleep):
            self._mock_session_maker(mock_sm, db_session)
            await monitor.monitor_loop()

        assert good_bot.id in process_calls
        assert bad_bot.id not in process_calls

    @pytest.mark.asyncio
    async def test_bot_timeout_starts_after_semaphore_slot_acquired(self, db_session):
        """Queued bots must not spend their processing timeout while waiting
        behind the bot semaphore."""
        from app.models import Bot as BotModel

        monitor = MultiBotMonitor()
        monitor.running = True
        monitor._bot_concurrency = 1
        monitor._pair_concurrency = 1
        monitor._bot_semaphore = asyncio.Semaphore(1)

        first = _make_bot(bot_id=1, name="Slow")
        second = _make_bot(bot_id=2, name="Queued")

        db_session.add_all([
            BotModel(
                id=first.id, name=first.name, user_id=first.user_id,
                strategy_type=first.strategy_type, is_active=True,
                account_id=first.account_id, strategy_config={},
                check_interval_seconds=300, budget_percentage=10.0,
                product_ids=["ETH-BTC"],
            ),
            BotModel(
                id=second.id, name=second.name, user_id=second.user_id,
                strategy_type=second.strategy_type, is_active=True,
                account_id=second.account_id, strategy_config={},
                check_interval_seconds=300, budget_percentage=10.0,
                product_ids=["ADA-BTC"],
            ),
        ])
        await db_session.flush()

        process_calls = []
        completed = []

        # Budget (0.8s) leaves >=0.2s above DB/setup jitter so a cancel can never
        # land mid-query and poison the shared session. Counted from slot
        # acquisition the queued bot needs 0.5s (< 0.8s); counted from queue
        # time it would need 0.6 + 0.5 (> 0.8s) and time out.
        async def _process_bot(_db, bot, *_args, **_kwargs):
            process_calls.append(bot.id)
            await asyncio.sleep(0.6 if bot.id == first.id else 0.5)
            completed.append(bot.id)
            return {"action": "hold"}

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return [first, second]

        real_sleep = asyncio.sleep

        async def _sleep(delay, *_args, **_kwargs):
            if delay < 1:
                await real_sleep(delay)

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch("app.monitor.bot_runner.async_session_maker") as mock_runner_sm, \
             patch("app.monitor.multi_bot_monitor.compute_dynamic_concurrency", return_value=(1, 1)), \
             patch("app.monitor.multi_bot_monitor.compute_bot_task_timeout", return_value=0.8), \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch.object(monitor, "get_exchange_for_bot", new_callable=AsyncMock, return_value=_make_exchange()), \
             patch.object(monitor, "process_bot", side_effect=_process_bot), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", side_effect=_sleep):
            self._mock_session_maker(mock_sm, db_session)
            self._mock_session_maker(mock_runner_sm, db_session)
            await monitor.monitor_loop()

        assert first.id in process_calls
        assert second.id in process_calls
        assert completed == [first.id, second.id]

    @pytest.mark.asyncio
    async def test_scheduler_budgets_bot_timeout_from_workload(self, db_session):
        """The bot-task timeout is computed per bot from its pair count,
        max_concurrent_deals, and current pair concurrency — not a flat 300s."""
        from app.models import Bot as BotModel, Position

        monitor = MultiBotMonitor()
        monitor.running = True
        monitor._bot_concurrency = 1
        monitor._pair_concurrency = 2
        monitor._bot_semaphore = asyncio.Semaphore(1)

        bot = _make_bot(bot_id=1, name="Wide", product_ids=["ETH-BTC", "ADA-BTC", "SOL-BTC"])
        bot.strategy_config = {"max_concurrent_deals": 4}
        bot.get_trading_pairs = lambda: ["ETH-BTC", "ADA-BTC", "SOL-BTC"]

        db_session.add(BotModel(
            id=bot.id, name=bot.name, user_id=bot.user_id,
            strategy_type=bot.strategy_type, is_active=True,
            account_id=bot.account_id, strategy_config={"max_concurrent_deals": 4},
            check_interval_seconds=300, budget_percentage=10.0,
            product_ids=["ETH-BTC", "ADA-BTC", "SOL-BTC"],
        ))
        db_session.add_all([
            Position(
                bot_id=bot.id, user_id=bot.user_id, account_id=bot.account_id,
                product_id="ETH-BTC", status="open",
            ),
            Position(
                bot_id=bot.id, user_id=bot.user_id, account_id=bot.account_id,
                product_id="ADA-BTC", status="open",
            ),
            Position(
                bot_id=bot.id, user_id=bot.user_id, account_id=bot.account_id,
                product_id="ADA-BTC", status="open",
            ),
        ])
        await db_session.flush()

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return [bot]

        real_sleep = asyncio.sleep

        async def _sleep(delay, *_args, **_kwargs):
            if delay < 1:
                await real_sleep(delay)

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch("app.monitor.multi_bot_monitor.compute_dynamic_concurrency", return_value=(1, 2)), \
             patch("app.monitor.multi_bot_monitor.compute_bot_task_timeout", return_value=333) as mock_budget, \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch.object(monitor, "get_exchange_for_bot", new_callable=AsyncMock, return_value=_make_exchange()), \
             patch.object(monitor, "process_bot", new_callable=AsyncMock, return_value={"action": "hold"}), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", side_effect=_sleep):
            self._mock_session_maker(mock_sm, db_session)
            await monitor.monitor_loop()

        mock_budget.assert_called_once_with(
            pair_count=3, max_concurrent_deals=4, pair_concurrency=2,
            open_position_pair_count=2,
        )

    @pytest.mark.asyncio
    async def test_prunes_caches_for_inactive_bots(self, db_session):
        """Cache hygiene: stale entries for bots/pairs no longer active
        are removed from _previous_indicators_cache, _bot_next_check,
        and _candle_cache each iteration."""
        monitor = MultiBotMonitor()
        monitor.running = True

        active_bot = _make_bot(bot_id=1, name="Active", product_ids=["ETH-BTC"])
        current_ts = int(utcnow_epoch())

        # Seed caches with stale entries that no active bot references
        monitor._previous_indicators_cache = {
            (active_bot.account_id, 1, "ETH-BTC"): "keep-me",
            (20, 99, "OLD-PAIR"): "drop-me",  # bot 99 not active
        }
        monitor._bot_next_check = {
            1: current_ts - 10,     # active bot, past due
            77: current_ts + 500,   # deleted bot
        }
        monitor._candle_cache = {
            "ETH-BTC:ONE_HOUR": (current_ts, [{"close": 1}], 100),
            "DEAD-PAIR:ONE_HOUR": (current_ts - 10_000_000, [{"close": 2}], 100),
        }

        async def _get_bots_then_stop(*_args, **_kwargs):
            monitor.running = False
            return [active_bot]

        with patch("app.monitor.multi_bot_monitor.async_session_maker") as mock_sm, \
             patch.object(monitor, "get_active_bots", side_effect=_get_bots_then_stop), \
             patch.object(monitor, "_process_single_bot", new_callable=AsyncMock), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new=self._noop_sleep):
            self._mock_session_maker(mock_sm, db_session)
            await monitor.monitor_loop()

        # Stale entries dropped
        assert (20, 99, "OLD-PAIR") not in monitor._previous_indicators_cache
        assert 77 not in monitor._bot_next_check
        assert "DEAD-PAIR:ONE_HOUR" not in monitor._candle_cache
        # Active entries retained
        assert (active_bot.account_id, 1, "ETH-BTC") in monitor._previous_indicators_cache
        assert "ETH-BTC:ONE_HOUR" in monitor._candle_cache

    @pytest.mark.asyncio
    async def test_outer_exception_logged_and_loop_continues(self, db_session):
        """Failure case: if async_session_maker itself raises, the outer
        try/except catches it, sleeps, and the loop continues. We flip
        running=False on the second call so the test terminates."""
        monitor = MultiBotMonitor()
        monitor.running = True
        call_count = {"n": 0}

        def _flaky_session_maker():
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise RuntimeError("database exploded")
            # Second iteration: flip running off and return a normal ctx mgr
            monitor.running = False
            ctx = MagicMock()
            ctx.__aenter__ = AsyncMock(return_value=db_session)
            ctx.__aexit__ = AsyncMock(return_value=False)
            return ctx

        with patch("app.monitor.multi_bot_monitor.async_session_maker", side_effect=_flaky_session_maker), \
             patch.object(monitor, "get_active_bots", new_callable=AsyncMock, return_value=[]), \
             patch("app.monitor.multi_bot_monitor.asyncio.sleep", new=self._noop_sleep):
            await monitor.monitor_loop()

        # Reached iteration 2 → outer except branch worked
        assert call_count["n"] == 2


class TestGetActiveBotsCorruption:
    """get_active_bots() degrades gracefully on PostgreSQL data corruption.

    A corrupt block in one query must not blank out the whole monitor cycle:
    the other query's results still come through, and unrelated DB errors
    still propagate (fail fast).
    """

    def _ok_result(self, items):
        result = MagicMock()
        result.scalars.return_value.all.return_value = items
        return result

    def _corruption_error(self):
        from sqlalchemy.exc import OperationalError
        return OperationalError(
            "SELECT", {},
            Exception('could not read block 3 in file "base/1/2": Input/output error'),
        )

    @pytest.mark.asyncio
    async def test_corruption_on_active_query_returns_inactive_only(self, db_session):
        """Corruption on the active-bots query → active dropped, inactive still returned."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        inactive_bot = _make_bot(bot_id=2, is_active=False)

        db_session.execute = AsyncMock(side_effect=[
            self._corruption_error(),
            self._ok_result([inactive_bot]),
        ])

        bots = await monitor.get_active_bots(db_session)
        assert bots == [inactive_bot]

    @pytest.mark.asyncio
    async def test_corruption_on_both_queries_returns_empty(self, db_session):
        """Corruption on both queries → empty list, no crash."""
        monitor = MultiBotMonitor(exchange=_make_exchange())

        db_session.execute = AsyncMock(side_effect=[
            self._corruption_error(),
            self._corruption_error(),
        ])

        bots = await monitor.get_active_bots(db_session)
        assert bots == []

    @pytest.mark.asyncio
    async def test_non_corruption_db_error_propagates(self, db_session):
        """A non-corruption DB error must NOT be swallowed (fail fast)."""
        from sqlalchemy.exc import ProgrammingError

        monitor = MultiBotMonitor(exchange=_make_exchange())
        db_session.execute = AsyncMock(side_effect=ProgrammingError(
            "SELECT", {}, Exception("relation \"bots\" does not exist"),
        ))

        with pytest.raises(ProgrammingError):
            await monitor.get_active_bots(db_session)


class _AbortedTransactionSession:
    """Fake session mimicking PostgreSQL aborted-transaction semantics.

    On real PostgreSQL a failed statement aborts the transaction: every
    subsequent statement raises InFailedSQLTransaction until rollback().
    AsyncMock side-effect lists can't express that, so the earlier corruption
    tests would pass even without a rollback in get_active_bots().
    """

    def __init__(self, outcomes):
        self._outcomes = list(outcomes)  # per-execute: an Exception to raise or a result
        self._aborted = False
        self.rollback_count = 0

    async def execute(self, *args, **kwargs):
        from sqlalchemy.exc import OperationalError
        if self._aborted:
            raise OperationalError(
                "SELECT", {},
                Exception("current transaction is aborted, commands ignored until end of transaction block"),
            )
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            self._aborted = True
            raise outcome
        return outcome

    async def rollback(self):
        self._aborted = False
        self.rollback_count += 1


class TestGetActiveBotsCorruptionRollback:
    """get_active_bots() must roll back after a corruption error.

    Without the rollback, the aborted PG transaction makes the second query
    (and everything else the monitor cycle does with the same session) fail
    with InFailedSQLTransaction — defeating the graceful degradation.
    """

    def _ok_result(self, items):
        result = MagicMock()
        result.scalars.return_value.all.return_value = items
        return result

    def _corruption_error(self):
        from sqlalchemy.exc import OperationalError
        return OperationalError(
            "SELECT", {},
            Exception('could not read block 3 in file "base/1/2": Input/output error'),
        )

    @pytest.mark.asyncio
    async def test_corruption_on_first_query_rolls_back_so_second_query_runs(self):
        """Corruption on the active-bots query → rollback → inactive query still succeeds."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        inactive_bot = _make_bot(bot_id=2, is_active=False)

        session = _AbortedTransactionSession([
            self._corruption_error(),
            self._ok_result([inactive_bot]),
        ])

        bots = await monitor.get_active_bots(session)
        assert bots == [inactive_bot]
        assert session.rollback_count == 1

    @pytest.mark.asyncio
    async def test_corruption_on_second_query_rolls_back_leaving_session_usable(self):
        """Corruption on the inactive query → rollback → caller's next query on the
        same session (the rest of the monitor cycle) still works."""
        monitor = MultiBotMonitor(exchange=_make_exchange())
        active_bot = _make_bot(bot_id=1, is_active=True)

        session = _AbortedTransactionSession([
            self._ok_result([active_bot]),
            self._corruption_error(),
            self._ok_result([]),  # the monitor cycle's next query
        ])

        bots = await monitor.get_active_bots(session)
        assert bots == [active_bot]

        follow_up = await session.execute("SELECT 1")
        assert follow_up.scalars().all() == []


# ===========================================================================
# Class: TestBotRebalancerUtil
# ===========================================================================


class TestBotRebalancerUtil:
    """Rebalancer util must use get_reserved_balance(aggregate), not only legacy columns."""

    @pytest.mark.asyncio
    async def test_percent_budget_bot_sets_util_from_aggregate(self, db_session):
        """budget_percentage>0 with reserved_usd_balance=0 still computes util."""
        exchange = _make_exchange()
        exchange.calculate_market_budget = AsyncMock(return_value=10000.0)
        monitor = MultiBotMonitor(exchange=exchange)

        bot = _make_bot(
            product_ids=["ETH-USD"],
            budget_percentage=20.0,
            strategy_config={"max_concurrent_deals": 2},
        )
        bot.bot_rebalancer_enabled = True
        bot.bot_rebalancer_target_pct = 25.0
        bot.reserved_usd_balance = 0.0
        bot.reserved_btc_balance = 0.0
        bot.get_quote_currency = MagicMock(return_value="USD")
        # 20% of 10000 = 2000 reserved; 500 spent → 25% util
        bot.get_reserved_balance = MagicMock(return_value=2000.0)

        pos = _make_position(product_id="ETH-USD", total_quote_spent=500.0)
        pos.direction = "long"
        pos.short_total_sold_quote = None
        pos.total_base_acquired = 1.0

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [pos]
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])

        with patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=mock_strategy,
        ), patch(
            "app.monitor.bot_runner._process_bot_pair",
            new_callable=AsyncMock,
            return_value={"action": "none"},
        ), patch(
            "app.monitor.multi_bot_monitor.asyncio.sleep",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"ETH-USD"},
        ), patch(
            "app.monitor.scannable_pairs.get_bot_rebalancer_group",
            new_callable=AsyncMock,
            return_value=None,
        ):
            await monitor.process_bot(db_session, bot)

        assert bot._monitor_budget_utilization is not None
        assert abs(bot._monitor_budget_utilization - 25.0) < 0.01
        bot.get_reserved_balance.assert_called()
        exchange.calculate_market_budget.assert_awaited()

    @pytest.mark.asyncio
    async def test_util_unknown_when_budget_fetch_fails(self, db_session):
        """When aggregate cannot be computed, util is None (soft fail-open)."""
        exchange = _make_exchange()
        exchange.calculate_market_budget = AsyncMock(side_effect=RuntimeError("api down"))
        monitor = MultiBotMonitor(exchange=exchange)

        bot = _make_bot(product_ids=["ETH-USD"], budget_percentage=20.0)
        bot.bot_rebalancer_enabled = True
        bot.bot_rebalancer_target_pct = 25.0
        bot.reserved_usd_balance = 0.0
        bot.reserved_btc_balance = 0.0
        bot.get_quote_currency = MagicMock(return_value="USD")
        bot.get_reserved_balance = MagicMock(return_value=0.0)

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        mock_strategy = MagicMock(spec=[])

        with patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=mock_strategy,
        ), patch(
            "app.monitor.bot_runner._process_bot_pair",
            new_callable=AsyncMock,
            return_value={"action": "none"},
        ), patch(
            "app.monitor.multi_bot_monitor.asyncio.sleep",
            new_callable=AsyncMock,
        ), patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"ETH-USD"},
        ), patch(
            "app.monitor.scannable_pairs.get_bot_rebalancer_group",
            new_callable=AsyncMock,
            return_value=None,
        ):
            await monitor.process_bot(db_session, bot)

        assert bot._monitor_budget_utilization is None


# ===========================================================================
# Class: TestBotTaskTimeoutBackoff
# ===========================================================================


class TestBotTaskTimeoutBackoff:
    """A bot task that exhausts its wait_for budget must back off, not hot-retry."""

    @pytest.mark.asyncio
    async def test_timeout_advances_next_check_and_skips_next_due_list(self, db_session):
        """RED: the TimeoutError arm must advance _bot_next_check, record a
        timed-out cycle marker, and keep the bot out of the next due-work list."""
        from app.services.loop_health import bot_cycles

        monitor = MultiBotMonitor()
        hung = asyncio.Event()

        async def _hang_forever(bot_id, bot_name, needs_ai_analysis, **_kwargs):
            await hung.wait()  # never set — the task_timeout budget fires

        bot = _make_bot(bot_id=1, name="Slow", strategy_config={"max_concurrent_deals": 1})
        before = int(utcnow_epoch())
        try:
            with patch.object(monitor, "_process_single_bot", side_effect=_hang_forever):
                await monitor._run_bot_wave([(bot.id, bot.name, False, 300, 0.05)])

            # Backed off: not due again on the next 10s loop tick ...
            assert monitor._bot_next_check[bot.id] > before
            # ... but not parked past its own check interval either.
            assert monitor._bot_next_check[bot.id] <= before + 300
            # Absent from the next due-work list.
            due = await monitor._collect_due_bots(db_session, [bot])
            assert [entry[0] for entry in due] == []
            # Timed-out cycle marker recorded for slow-vs-dead triage.
            assert bot_cycles.snapshot()[str(bot.id)]["timeout_count"] == 1
        finally:
            bot_cycles.forget(bot.id)


# ===========================================================================
# Class: TestBotErrorBackoff
# ===========================================================================


class TestBotErrorBackoff:
    """A bot task that fails fast (error, no exchange) must back off, not hot-retry.

    F1 covered wait_for TimeoutError; the error and no-exchange paths still
    left _bot_next_check untouched, so a deterministically-broken bot stayed
    due and re-dispatched on every 10s tick without ever completing a cycle
    (stuck stale + hot-retry hammering).
    """

    @pytest.mark.asyncio
    async def test_error_escapes_wave_with_backoff(self, db_session):
        """RED: a non-timeout exception from _process_single_bot must advance
        _bot_next_check, record a timed-out cycle marker, and keep the bot out
        of the next due-work list."""
        from app.services.loop_health import bot_cycles

        monitor = MultiBotMonitor()

        async def _boom(bot_id, bot_name, needs_ai_analysis, **_kwargs):
            raise RuntimeError("exchange exploded")

        bot = _make_bot(bot_id=1, name="Broken", strategy_config={"max_concurrent_deals": 1})
        before = int(utcnow_epoch())
        try:
            with patch.object(monitor, "_process_single_bot", side_effect=_boom):
                await monitor._run_bot_wave([(bot.id, bot.name, False, 300, 60)])

            # Backed off: not due again on the next 10s loop tick ...
            assert monitor._bot_next_check[bot.id] > before
            # ... but not parked past its own check interval either.
            assert monitor._bot_next_check[bot.id] <= before + 300
            # Absent from the next due-work list.
            due = await monitor._collect_due_bots(db_session, [bot])
            assert [entry[0] for entry in due] == []
            # Slow-vs-dead marker recorded so check_stale does not cry starvation.
            assert bot_cycles.snapshot()[str(bot.id)]["timeout_count"] == 1
        finally:
            bot_cycles.forget(bot.id)

    @pytest.mark.asyncio
    async def test_no_exchange_backs_off(self, db_session):
        """RED: _process_single_bot with no exchange client must advance
        _bot_next_check instead of staying due every 10s tick."""
        from app.models import Bot as BotModel

        monitor = MultiBotMonitor()
        row = BotModel(name="NoCreds", strategy_type="macd_dca", strategy_config={})
        db_session.add(row)
        await db_session.flush()
        before = int(utcnow_epoch())
        with patch.object(monitor, "get_exchange_for_bot", new=AsyncMock(return_value=None)):
            await monitor._process_single_bot(row.id, row.name, False, bot_check_interval=300)
        assert monitor._bot_next_check[row.id] > before
        assert monitor._bot_next_check[row.id] <= before + 300

    @pytest.mark.asyncio
    async def test_process_error_backs_off(self, db_session):
        """RED: _process_single_bot's own except-Exception arm must advance
        _bot_next_check and record the slow-vs-dead marker."""
        from app.models import Bot as BotModel
        from app.services.loop_health import bot_cycles

        monitor = MultiBotMonitor()
        row = BotModel(name="Crashy", strategy_type="macd_dca", strategy_config={})
        db_session.add(row)
        await db_session.flush()
        before = int(utcnow_epoch())
        try:
            with patch.object(
                monitor, "get_exchange_for_bot", new=AsyncMock(return_value=_make_exchange())
            ), patch.object(monitor, "process_bot", side_effect=RuntimeError("pair scan exploded")):
                await monitor._process_single_bot(row.id, row.name, False, bot_check_interval=300)
            assert monitor._bot_next_check[row.id] > before
            assert monitor._bot_next_check[row.id] <= before + 300
            assert bot_cycles.snapshot()[str(row.id)]["timeout_count"] == 1
        finally:
            bot_cycles.forget(row.id)


# ===========================================================================
# Class: TestUnknownListingFailClosed
# ===========================================================================


class TestUnknownListingFailClosed:
    """An empty product listing (unknown, not confirmed-empty) must fail closed."""

    @pytest.mark.asyncio
    async def test_unknown_listing_keeps_only_pairs_with_positions(self, db_session):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(product_ids=["STORJ-USD", "OMNI-USD", "ETH-USD"])
        with patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value=set(),
        ):
            pairs, early = await monitor._resolve_scannable_pairs(
                db_session, bot, ["STORJ-USD", "OMNI-USD", "ETH-USD"], {"ETH-USD"}
            )
        assert set(pairs) == {"ETH-USD"}
        assert early is None

    @pytest.mark.asyncio
    async def test_unknown_listing_without_positions_skips_bot(self, db_session):
        monitor = MultiBotMonitor(exchange=_make_exchange())
        bot = _make_bot(product_ids=["STORJ-USD", "OMNI-USD"])
        with patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value=set(),
        ):
            pairs, early = await monitor._resolve_scannable_pairs(
                db_session, bot, ["STORJ-USD", "OMNI-USD"], set()
            )
        assert pairs == []
        assert early is not None and early["action"] == "skip"
