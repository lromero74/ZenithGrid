"""
Tests for backend/app/services/monitors/delisted_pair_monitor.py

Tests the TradingPairMonitor service that syncs trading pairs
with the exchange, removing delisted pairs and adding new ones.
"""

import pytest
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.monitors.delisted_pair_monitor import (
    TradingPairMonitor,
    STABLE_PAIRS,
    EXCLUDED_PAIRS,
)


# ---------------------------------------------------------------------------
# TradingPairMonitor.__init__ / lifecycle tests
# ---------------------------------------------------------------------------

class TestTradingPairMonitorInit:
    """Tests for TradingPairMonitor initialization."""

    def test_init_defaults(self):
        """Happy path: monitor initializes with expected defaults."""
        monitor = TradingPairMonitor()
        assert monitor._last_check is None
        assert monitor._available_products == set()
        assert monitor._btc_pairs == set()
        assert monitor._usd_pairs == set()
        assert monitor._entry_history_eligibility == {}


# ---------------------------------------------------------------------------
# _get_quote_currency tests
# ---------------------------------------------------------------------------

class TestGetQuoteCurrency:
    """Tests for TradingPairMonitor._get_quote_currency()."""

    def test_btc_pairs(self):
        """Happy path: identifies BTC quote currency."""
        monitor = TradingPairMonitor()
        result = monitor._get_quote_currency(["ETH-BTC", "SOL-BTC"])
        assert result == "BTC"

    def test_usd_pairs(self):
        """Happy path: identifies USD quote currency."""
        monitor = TradingPairMonitor()
        result = monitor._get_quote_currency(["ETH-USD", "SOL-USD"])
        assert result == "USD"

    def test_usdc_pairs(self):
        """USDC is a distinct supported quote currency."""
        monitor = TradingPairMonitor()
        result = monitor._get_quote_currency(["ETH-USDC", "SOL-USDC"])
        assert result == "USDC"

    def test_empty_list_returns_none(self):
        """Edge case: empty list returns None."""
        monitor = TradingPairMonitor()
        result = monitor._get_quote_currency([])
        assert result is None

    def test_unknown_quote_returns_none(self):
        """Edge case: pair with unknown quote currency."""
        monitor = TradingPairMonitor()
        result = monitor._get_quote_currency(["ETH-EUR"])
        assert result is None


# ---------------------------------------------------------------------------
# get_available_products tests
# ---------------------------------------------------------------------------

class TestGetAvailableProducts:
    """Tests for TradingPairMonitor.get_available_products()."""

    @pytest.mark.asyncio
    @patch('app.services.monitors.delisted_pair_monitor.get_exchange_client_for_account')
    async def test_fetches_and_categorizes_products(self, mock_get_client, db_session):
        """Happy path: fetches products and categorizes by quote currency."""
        mock_exchange = AsyncMock()
        mock_exchange.list_products = AsyncMock(return_value=[
            {"product_id": "ETH-BTC", "trading_disabled": False, "status": "online"},
            {"product_id": "SOL-BTC", "trading_disabled": False, "status": "online"},
            {"product_id": "BTC-USD", "trading_disabled": False, "status": "online"},
            {"product_id": "ETH-USD", "trading_disabled": False, "status": "online"},
        ])
        mock_get_client.return_value = mock_exchange

        # Mock account query
        mock_account = MagicMock()
        mock_account.id = 1
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_account
        db_session.execute = AsyncMock(return_value=mock_result)

        monitor = TradingPairMonitor()
        products = await monitor.get_available_products(db_session)

        assert "ETH-BTC" in products
        assert "SOL-BTC" in products
        assert "BTC-USD" in products
        assert "ETH-USD" in products
        assert "ETH-BTC" in monitor._btc_pairs
        assert "BTC-USD" in monitor._usd_pairs

    @pytest.mark.asyncio
    @patch('app.services.monitors.delisted_pair_monitor.get_exchange_client_for_account')
    async def test_excluded_pairs_filtered_out(self, mock_get_client, db_session):
        """Edge case: excluded pairs (stablecoins) are filtered out."""
        mock_exchange = AsyncMock()
        mock_exchange.list_products = AsyncMock(return_value=[
            {"product_id": "USDC-USD", "trading_disabled": False, "status": "online"},
            {"product_id": "ETH-BTC", "trading_disabled": False, "status": "online"},
        ])
        mock_get_client.return_value = mock_exchange

        mock_account = MagicMock()
        mock_account.id = 1
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_account
        db_session.execute = AsyncMock(return_value=mock_result)

        monitor = TradingPairMonitor()
        products = await monitor.get_available_products(db_session)

        assert "USDC-USD" not in products  # Excluded
        assert "ETH-BTC" in products

    @pytest.mark.asyncio
    @patch('app.services.monitors.delisted_pair_monitor.get_exchange_client_for_account')
    async def test_trading_disabled_pairs_filtered_out(self, mock_get_client, db_session):
        """Edge case: pairs with trading_disabled=True are filtered."""
        mock_exchange = AsyncMock()
        mock_exchange.list_products = AsyncMock(return_value=[
            {"product_id": "DEAD-BTC", "trading_disabled": True, "status": "online"},
            {"product_id": "ETH-BTC", "trading_disabled": False, "status": "online"},
        ])
        mock_get_client.return_value = mock_exchange

        mock_account = MagicMock()
        mock_account.id = 1
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_account
        db_session.execute = AsyncMock(return_value=mock_result)

        monitor = TradingPairMonitor()
        products = await monitor.get_available_products(db_session)

        assert "DEAD-BTC" not in products
        assert "ETH-BTC" in products

    @pytest.mark.asyncio
    async def test_no_active_account_returns_empty(self, db_session):
        """Failure: no active CEX account, returns empty set."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        db_session.execute = AsyncMock(return_value=mock_result)

        monitor = TradingPairMonitor()
        products = await monitor.get_available_products(db_session)

        assert products == set()

    @pytest.mark.asyncio
    @patch('app.services.monitors.delisted_pair_monitor.get_exchange_client_for_account')
    async def test_no_exchange_client_returns_empty(self, mock_get_client, db_session):
        """Failure: exchange client creation fails, returns empty set."""
        mock_get_client.return_value = None

        mock_account = MagicMock()
        mock_account.id = 1
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_account
        db_session.execute = AsyncMock(return_value=mock_result)

        monitor = TradingPairMonitor()
        products = await monitor.get_available_products(db_session)

        assert products == set()


# ---------------------------------------------------------------------------
# get_status tests
# ---------------------------------------------------------------------------

class TestGetStatus:
    """Tests for TradingPairMonitor.get_status()."""

    def test_status_before_any_check(self):
        """Happy path: status before any check runs."""
        monitor = TradingPairMonitor()
        status = monitor.get_status()
        assert status["last_check"] is None
        assert status["available_products_count"] == 0

    def test_status_after_products_loaded(self):
        """Happy path: status after products loaded."""
        monitor = TradingPairMonitor()
        monitor._available_products = {"ETH-BTC", "SOL-BTC", "BTC-USD"}
        monitor._btc_pairs = {"ETH-BTC", "SOL-BTC"}
        monitor._usd_pairs = {"BTC-USD"}
        monitor._last_check = datetime(2025, 1, 1, 12, 0, 0)

        status = monitor.get_status()
        assert status["available_products_count"] == 3
        assert status["btc_pairs_count"] == 2
        assert status["usd_pairs_count"] == 1


# ---------------------------------------------------------------------------
# check_and_sync_pairs tests
# ---------------------------------------------------------------------------

class TestCheckAndSyncPairs:
    """Tests for TradingPairMonitor.check_and_sync_pairs()."""

    @pytest.mark.asyncio
    @patch('app.database.async_session_maker')
    async def test_no_available_products_reports_error(self, mock_session_maker):
        """Failure: could not fetch products, error reported."""
        mock_db = AsyncMock()
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

        monitor = TradingPairMonitor()
        with patch.object(monitor, 'get_available_products', new_callable=AsyncMock, return_value=set()):
            results = await monitor.check_and_sync_pairs()

        assert "Could not fetch available products" in results["errors"]

    @pytest.mark.asyncio
    @patch('app.database.async_session_maker')
    async def test_delisted_pair_removed_from_bot(self, mock_session_maker):
        """Happy path: delisted pair removed from bot configuration."""
        mock_db = AsyncMock()
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

        # Bot with a delisted pair
        mock_bot = MagicMock()
        mock_bot.id = 1
        mock_bot.name = "TestBot"
        mock_bot.product_ids = ["ETH-BTC", "DELISTED-BTC", "SOL-BTC"]
        mock_bot.get_trading_pairs.return_value = list(mock_bot.product_ids)
        mock_bot.strategy_config = {"auto_add_new_pairs": False}
        bot_result = MagicMock()
        bot_result.scalars.return_value.all.return_value = [mock_bot]
        mock_db.execute = AsyncMock(return_value=bot_result)

        monitor = TradingPairMonitor()
        # Only ETH-BTC and SOL-BTC are available
        available = {"ETH-BTC", "SOL-BTC"}
        monitor._btc_pairs = {"ETH-BTC", "SOL-BTC"}
        monitor._usd_pairs = set()

        with patch.object(monitor, 'get_available_products', new_callable=AsyncMock, return_value=available):
            results = await monitor.check_and_sync_pairs()

        assert results["pairs_removed"] == 1
        assert "DELISTED-BTC" not in mock_bot.product_ids
        assert "ETH-BTC" in mock_bot.product_ids
        assert "SOL-BTC" in mock_bot.product_ids
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    @patch('app.database.async_session_maker')
    async def test_delisted_pair_removed_from_bot_products_junction(self, mock_session_maker):
        """Delisted pairs stored in bot_products must be removed too."""
        mock_db = AsyncMock()
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

        active_bp = MagicMock()
        active_bp.product_id = "ETH-USD"
        delisted_bp = MagicMock()
        delisted_bp.product_id = "MEDIA-USD"

        mock_bot = MagicMock()
        mock_bot.id = 1
        mock_bot.name = "JunctionBot"
        mock_bot.product_id = None
        mock_bot.product_ids = []
        mock_bot.products = [active_bp, delisted_bp]
        mock_bot.get_trading_pairs.return_value = ["ETH-USD", "MEDIA-USD"]
        mock_bot.strategy_config = {"auto_add_new_pairs": False}
        bot_result = MagicMock()
        bot_result.scalars.return_value.all.return_value = [mock_bot]
        mock_db.execute = AsyncMock(return_value=bot_result)
        mock_db.delete = AsyncMock()

        monitor = TradingPairMonitor()
        available = {"ETH-USD"}
        monitor._btc_pairs = set()
        monitor._usd_pairs = {"ETH-USD"}

        with patch.object(monitor, 'get_available_products', new_callable=AsyncMock, return_value=available):
            results = await monitor.check_and_sync_pairs()

        assert results["pairs_removed"] == 1
        mock_db.delete.assert_awaited_once_with(delisted_bp)
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    @patch('app.database.async_session_maker')
    async def test_new_pair_added_when_auto_add_enabled(self, mock_session_maker):
        """Happy path: new pair added when auto_add_new_pairs is enabled."""
        mock_db = AsyncMock()
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

        mock_bot = MagicMock()
        mock_bot.id = 1
        mock_bot.name = "TestBot"
        mock_bot.product_ids = ["ETH-BTC"]
        mock_bot.get_trading_pairs.return_value = list(mock_bot.product_ids)
        mock_bot.strategy_config = {"auto_add_new_pairs": True}
        bot_result = MagicMock()
        bot_result.scalars.return_value.all.return_value = [mock_bot]
        mock_db.execute = AsyncMock(return_value=bot_result)

        monitor = TradingPairMonitor()
        available = {"ETH-BTC", "SOL-BTC", "ADA-BTC"}
        monitor._btc_pairs = {"ETH-BTC", "SOL-BTC", "ADA-BTC"}
        monitor._usd_pairs = set()

        with patch.object(monitor, 'get_available_products', new_callable=AsyncMock, return_value=available):
            results = await monitor.check_and_sync_pairs()

        assert results["pairs_added"] == 2
        assert "SOL-BTC" in mock_bot.product_ids
        assert "ADA-BTC" in mock_bot.product_ids
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_auto_add_never_resurrects_deselected_pairs(self):
        """A deselected pair stays deselected across monitor passes.

        Regression (MACD, Dec 16 2026): a sync heal narrowed the bot to
        its 386 selected pairs; minutes later the monitor re-added the
        16 deselected pairs (candidates were simply every available
        pair not currently selected). Deselection is remembered on the
        junction row; only genuinely new listings auto-add.
        """
        deselected = MagicMock(product_id="GRASS-USDC", deselected=True)
        selected = MagicMock(product_id="ETH-USDC", deselected=False)
        bot = MagicMock()
        bot.id = 7
        bot.name = "MACD (USDC)"
        bot.product_id = "ETH-USDC"
        bot.product_ids = ["ETH-USDC"]
        bot.products = [selected, deselected]
        bot.get_trading_pairs.return_value = ["ETH-USDC"]
        bot.strategy_config = {"auto_add_new_pairs": True}
        db = MagicMock()
        db.delete = AsyncMock()
        monitor = TradingPairMonitor()
        results = {"pairs_removed": 0, "pairs_added": 0, "affected_bots": []}

        await monitor._sync_multi_pair_bot(
            db, bot, {"ETH-USDC", "GRASS-USDC", "NEWCOIN-USDC"}, results, set(),
        )

        assert bot.product_ids == ["ETH-USDC", "NEWCOIN-USDC"]
        assert results["pairs_added"] == 1
        added = {call.args[0].product_id for call in db.add.call_args_list}
        assert "GRASS-USDC" not in added

    @pytest.mark.asyncio
    async def test_sync_uses_canonical_usdc_pairs_instead_of_stale_usd_junction(self):
        """Stale USD rows must not steer auto-add maintenance for a USDC bot."""
        stale_product = MagicMock(product_id="BTC-USD", deselected=False)
        bot = MagicMock()
        bot.id = 1
        bot.name = "Converted USDC Bot"
        bot.product_id = "GONE-USDC"
        bot.product_ids = ["GONE-USDC", "ETH-USDC"]
        bot.products = [stale_product]
        bot.get_trading_pairs.return_value = ["GONE-USDC", "ETH-USDC"]
        bot.strategy_config = {"auto_add_new_pairs": True}
        db = MagicMock()
        db.delete = AsyncMock()
        monitor = TradingPairMonitor()
        results = {
            "pairs_removed": 0,
            "pairs_added": 0,
            "affected_bots": [],
        }

        with patch(
            "app.services.pending_order_cancel.cancel_pending_for_bots",
            new_callable=AsyncMock,
        ):
            await monitor._sync_multi_pair_bot(
                db,
                bot,
                {"BTC-USD", "ETH-USDC", "SOL-USDC"},
                results,
                set(),
            )

        bot.get_trading_pairs.assert_called_once_with()
        assert bot.product_id == "ETH-USDC"
        # Auto-add writes both pair stores: product_ids mirrors the
        # junction, so the selected set never lags stored rows.
        assert bot.product_ids == ["ETH-USDC", "SOL-USDC"]
        assert results["pairs_added"] == 1
        added_products = {
            (call.args[0].bot_id, call.args[0].product_id)
            for call in db.add.call_args_list
        }
        assert added_products == {
            (bot.id, "ETH-USDC"),
            (bot.id, "SOL-USDC"),
        }

    @pytest.mark.asyncio
    @patch('app.database.async_session_maker')
    async def test_auto_add_skips_pairs_without_required_daily_history(self, mock_session_maker):
        """Auto-add should not add products before ONE_DAY entry indicators are computable."""
        mock_db = AsyncMock()
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

        mock_bot = MagicMock()
        mock_bot.id = 1
        mock_bot.name = "DailyRsiBot"
        mock_bot.product_id = None
        mock_bot.product_ids = ["ETH-USD"]
        mock_bot.products = []
        mock_bot.get_trading_pairs.return_value = list(mock_bot.product_ids)
        mock_bot.strategy_config = {
            "auto_add_new_pairs": True,
            "base_order_conditions": [
                {"type": "rsi", "operator": "greater_than", "value": 30, "timeframe": "ONE_DAY"},
            ],
        }
        bot_result = MagicMock()
        bot_result.scalars.return_value.all.return_value = [mock_bot]
        mock_db.execute = AsyncMock(return_value=bot_result)

        monitor = TradingPairMonitor()
        available = {"ETH-USD", "O-USD", "EIGEN-USD"}
        monitor._btc_pairs = set()
        monitor._usd_pairs = {"ETH-USD", "O-USD", "EIGEN-USD"}
        monitor._exchange_client = AsyncMock()

        async def get_candles(product_id, start, end, granularity):
            del start, end
            assert granularity == "ONE_DAY"
            if product_id == "O-USD":
                return [{}] * 11
            return [{}] * 30

        monitor._exchange_client.get_candles.side_effect = get_candles

        with patch.object(monitor, 'get_available_products', new_callable=AsyncMock, return_value=available):
            results = await monitor.check_and_sync_pairs()

        assert results["pairs_added"] == 1
        assert "EIGEN-USD" in mock_bot.product_ids
        assert "O-USD" not in mock_bot.product_ids
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_entry_history_check_reuses_public_product_result_across_bots(self):
        """One maintenance pass must not repeat Coinbase candle calls per bot."""
        monitor = TradingPairMonitor()
        monitor._exchange_client = AsyncMock()
        monitor._exchange_client.get_candles.return_value = [{}] * 30
        first_bot = MagicMock(
            id=1,
            name="First USDC Bot",
            strategy_config={
                "base_order_conditions": [{"timeframe": "ONE_DAY"}],
            },
        )
        second_bot = MagicMock(
            id=2,
            name="Second USDC Bot",
            strategy_config={
                "base_order_conditions": [{"timeframe": "ONE_DAY"}],
            },
        )

        first = await monitor._filter_auto_add_pairs_by_entry_history(
            {"SOL-USDC"}, first_bot,
        )
        second = await monitor._filter_auto_add_pairs_by_entry_history(
            {"SOL-USDC"}, second_bot,
        )

        assert first == {"SOL-USDC"}
        assert second == {"SOL-USDC"}
        monitor._exchange_client.get_candles.assert_awaited_once()

    @pytest.mark.asyncio
    @patch('app.database.async_session_maker')
    async def test_no_changes_needed(self, mock_session_maker):
        """Edge case: all pairs match, no changes needed."""
        mock_db = AsyncMock()
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

        mock_bot = MagicMock()
        mock_bot.id = 1
        mock_bot.name = "TestBot"
        mock_bot.product_ids = ["ETH-BTC", "SOL-BTC"]
        mock_bot.strategy_config = {"auto_add_new_pairs": False}
        bot_result = MagicMock()
        bot_result.scalars.return_value.all.return_value = [mock_bot]
        mock_db.execute = AsyncMock(return_value=bot_result)

        monitor = TradingPairMonitor()
        available = {"ETH-BTC", "SOL-BTC"}
        monitor._btc_pairs = {"ETH-BTC", "SOL-BTC"}
        monitor._usd_pairs = set()

        with patch.object(monitor, 'get_available_products', new_callable=AsyncMock, return_value=available):
            results = await monitor.check_and_sync_pairs()

        assert results["pairs_removed"] == 0
        assert results["pairs_added"] == 0
        mock_db.commit.assert_not_awaited()


# ---------------------------------------------------------------------------
# EXCLUDED_PAIRS tests
# ---------------------------------------------------------------------------

class TestExcludedPairs:
    """Tests for the EXCLUDED_PAIRS constant."""

    def test_stablecoins_excluded(self):
        """Happy path: major stablecoins are in the excluded set."""
        assert "USDC-USD" in EXCLUDED_PAIRS
        assert "USDT-USD" in EXCLUDED_PAIRS
        assert "DAI-USD" in EXCLUDED_PAIRS

    def test_wrapped_tokens_excluded(self):
        """Happy path: wrapped token pairs are excluded."""
        assert "WBTC-BTC" in EXCLUDED_PAIRS
        assert "CBBTC-BTC" in EXCLUDED_PAIRS

    def test_normal_pairs_not_excluded(self):
        """Edge case: normal trading pairs should not be in excluded set."""
        assert "ETH-BTC" not in EXCLUDED_PAIRS
        assert "SOL-USD" not in EXCLUDED_PAIRS
        assert "BTC-USD" not in EXCLUDED_PAIRS


# ---------------------------------------------------------------------------
# _is_stable_candidate_by_price tests
# ---------------------------------------------------------------------------

class TestIsStableCandidateByPrice:
    """Tests for TradingPairMonitor._is_stable_candidate_by_price()."""

    def test_usd_stablecoin_at_one_dollar(self):
        """Happy path: USD pair priced at exactly $1.00 is a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "NEWSTABLE-USD", "price": "1.000"}
        assert monitor._is_stable_candidate_by_price(product) is True

    def test_usd_stablecoin_within_tolerance(self):
        """Happy path: USD pair priced at $1.004 (within 0.5%) is a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "NEWSTABLE-USD", "price": "1.004"}
        assert monitor._is_stable_candidate_by_price(product) is True

    def test_usd_pair_outside_tolerance(self):
        """Edge case: USD pair at $1.01 (outside 0.5%) is NOT a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "SOMECOIN-USD", "price": "1.01"}
        assert monitor._is_stable_candidate_by_price(product) is False

    def test_normal_usd_pair_not_candidate(self):
        """Happy path: normal coin like ETH-USD at $3000 is NOT a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "ETH-USD", "price": "3000.50"}
        assert monitor._is_stable_candidate_by_price(product) is False

    def test_wrapped_btc_pair_at_parity(self):
        """Happy path: wrapped BTC pair (WNEW-BTC) at price ~1.0 is a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "WNEW-BTC", "price": "1.001"}
        assert monitor._is_stable_candidate_by_price(product) is True

    def test_wrapped_eth_pair_at_parity(self):
        """Happy path: wrapped ETH pair (CBNEW-ETH) at price ~1.0 is a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "CBNEW-ETH", "price": "0.999"}
        assert monitor._is_stable_candidate_by_price(product) is True

    def test_wrapped_sol_pair_at_parity(self):
        """Happy path: wrapped SOL pair (MNEWSOL-SOL) at price ~1.0 is a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "MNEWSOL-SOL", "price": "1.002"}
        assert monitor._is_stable_candidate_by_price(product) is True

    def test_non_wrapped_btc_pair_not_candidate(self):
        """Edge case: non-wrapped BTC pair at price ~1.0 is NOT a candidate (no prefix match)."""
        monitor = TradingPairMonitor()
        product = {"product_id": "ETH-BTC", "price": "1.000"}
        assert monitor._is_stable_candidate_by_price(product) is False

    def test_already_known_stable_pair_skipped(self):
        """Edge case: pair already in STABLE_PAIRS is skipped (not double-counted)."""
        monitor = TradingPairMonitor()
        product = {"product_id": "USDC-USD", "price": "1.000"}
        assert monitor._is_stable_candidate_by_price(product) is False

    def test_zero_price_not_candidate(self):
        """Failure: pair with 0 price is not a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "BROKEN-USD", "price": "0"}
        assert monitor._is_stable_candidate_by_price(product) is False

    def test_invalid_price_string_not_candidate(self):
        """Failure: pair with invalid price string is not a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "BROKEN-USD", "price": "not_a_number"}
        assert monitor._is_stable_candidate_by_price(product) is False

    def test_missing_price_not_candidate(self):
        """Failure: pair with missing price key defaults to 0, not a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "NOPRICE-USD"}
        assert monitor._is_stable_candidate_by_price(product) is False

    def test_usd_pair_below_tolerance(self):
        """Edge case: USD pair at $0.994 (just outside lower bound) is NOT a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "LOWSTABLE-USD", "price": "0.994"}
        assert monitor._is_stable_candidate_by_price(product) is False

    def test_usd_pair_at_lower_boundary(self):
        """Edge case: USD pair at $0.9951 (just inside lower bound) is a candidate."""
        monitor = TradingPairMonitor()
        product = {"product_id": "EDGESTABLE-USD", "price": "0.9951"}
        assert monitor._is_stable_candidate_by_price(product) is True


# ---------------------------------------------------------------------------
# _verify_stable_with_candles tests
# ---------------------------------------------------------------------------

class TestVerifyStableWithCandles:
    """Tests for TradingPairMonitor._verify_stable_with_candles()."""

    @pytest.mark.asyncio
    async def test_stable_candles_confirms_pair(self):
        """Happy path: all candles within 0.5% of 1.0 confirms stability."""
        monitor = TradingPairMonitor()
        mock_exchange = AsyncMock()
        mock_exchange.get_candles = AsyncMock(return_value=[
            {"low": "0.997", "high": "1.003", "open": "1.000", "close": "1.001"},
            {"low": "0.996", "high": "1.004", "open": "0.999", "close": "1.002"},
            {"low": "0.998", "high": "1.002", "open": "1.001", "close": "0.999"},
        ])
        monitor._exchange_client = mock_exchange

        result = await monitor._verify_stable_with_candles("NEWSTABLE-USD")
        assert result is True

    @pytest.mark.asyncio
    async def test_unstable_candle_rejects_pair(self):
        """Happy path: one candle outside tolerance rejects the pair."""
        monitor = TradingPairMonitor()
        mock_exchange = AsyncMock()
        mock_exchange.get_candles = AsyncMock(return_value=[
            {"low": "0.997", "high": "1.003", "open": "1.000", "close": "1.001"},
            {"low": "0.990", "high": "1.010", "open": "0.995", "close": "1.005"},  # Too wide
        ])
        monitor._exchange_client = mock_exchange

        result = await monitor._verify_stable_with_candles("FAKESTABLE-USD")
        assert result is False

    @pytest.mark.asyncio
    async def test_no_candle_data_returns_false(self):
        """Edge case: no candle data available, returns False."""
        monitor = TradingPairMonitor()
        mock_exchange = AsyncMock()
        mock_exchange.get_candles = AsyncMock(return_value=[])
        monitor._exchange_client = mock_exchange

        result = await monitor._verify_stable_with_candles("NOCANDLEDATA-USD")
        assert result is False

    @pytest.mark.asyncio
    async def test_no_exchange_client_returns_false(self):
        """Failure: no exchange client set, returns False."""
        monitor = TradingPairMonitor()
        monitor._exchange_client = None

        result = await monitor._verify_stable_with_candles("ANYTHING-USD")
        assert result is False

    @pytest.mark.asyncio
    async def test_candle_fetch_exception_returns_false(self):
        """Failure: exception during candle fetch, returns False gracefully."""
        monitor = TradingPairMonitor()
        mock_exchange = AsyncMock()
        mock_exchange.get_candles = AsyncMock(side_effect=Exception("API error"))
        monitor._exchange_client = mock_exchange

        result = await monitor._verify_stable_with_candles("ERROR-USD")
        assert result is False

    @pytest.mark.asyncio
    async def test_candle_with_zero_price_returns_false(self):
        """Failure: candle with zero low price rejects the pair."""
        monitor = TradingPairMonitor()
        mock_exchange = AsyncMock()
        mock_exchange.get_candles = AsyncMock(return_value=[
            {"low": "0", "high": "1.001", "open": "1.000", "close": "1.001"},
        ])
        monitor._exchange_client = mock_exchange

        result = await monitor._verify_stable_with_candles("ZEROLO-USD")
        assert result is False

    @pytest.mark.asyncio
    async def test_candle_with_invalid_value_returns_false(self):
        """Failure: candle with non-numeric value rejects the pair."""
        monitor = TradingPairMonitor()
        mock_exchange = AsyncMock()
        mock_exchange.get_candles = AsyncMock(return_value=[
            {"low": "bad", "high": "1.001", "open": "1.000", "close": "1.001"},
        ])
        monitor._exchange_client = mock_exchange

        result = await monitor._verify_stable_with_candles("BADVAL-USD")
        assert result is False


# ---------------------------------------------------------------------------
# detect_stable_pairs tests
# ---------------------------------------------------------------------------

class TestDetectStablePairs:
    """Tests for TradingPairMonitor.detect_stable_pairs()."""

    @pytest.mark.asyncio
    async def test_detects_new_stable_usd_pair(self):
        """Happy path: detects a new stablecoin-USD pair and adds to STABLE_PAIRS."""
        monitor = TradingPairMonitor()
        test_pair = "TESTSTABLE-USD"
        # Clean up in case a previous test added it
        STABLE_PAIRS.discard(test_pair)

        monitor._raw_products = [
            {"product_id": test_pair, "price": "1.001",
             "trading_disabled": False, "status": "online"},
        ]

        mock_exchange = AsyncMock()
        mock_exchange.get_candles = AsyncMock(return_value=[
            {"low": "0.998", "high": "1.003", "open": "1.000", "close": "1.001"},
            {"low": "0.997", "high": "1.004", "open": "0.999", "close": "1.002"},
        ])
        monitor._exchange_client = mock_exchange

        detected = await monitor.detect_stable_pairs()

        assert test_pair in detected
        assert test_pair in STABLE_PAIRS

        # Clean up
        STABLE_PAIRS.discard(test_pair)

    @pytest.mark.asyncio
    async def test_detects_new_wrapped_btc_pair(self):
        """Happy path: detects a new wrapped-BTC pair and adds to STABLE_PAIRS."""
        monitor = TradingPairMonitor()
        test_pair = "WNEWBTC-BTC"
        STABLE_PAIRS.discard(test_pair)

        monitor._raw_products = [
            {"product_id": test_pair, "price": "1.002",
             "trading_disabled": False, "status": "online"},
        ]

        mock_exchange = AsyncMock()
        mock_exchange.get_candles = AsyncMock(return_value=[
            {"low": "0.998", "high": "1.004", "open": "1.001", "close": "1.002"},
        ])
        monitor._exchange_client = mock_exchange

        detected = await monitor.detect_stable_pairs()

        assert test_pair in detected
        assert test_pair in STABLE_PAIRS

        # Clean up
        STABLE_PAIRS.discard(test_pair)

    @pytest.mark.asyncio
    async def test_no_candidates_returns_empty(self):
        """Edge case: no products match the candidate criteria."""
        monitor = TradingPairMonitor()
        monitor._raw_products = [
            {"product_id": "ETH-USD", "price": "3000.00",
             "trading_disabled": False, "status": "online"},
            {"product_id": "BTC-USD", "price": "90000.00",
             "trading_disabled": False, "status": "online"},
        ]
        monitor._exchange_client = AsyncMock()

        detected = await monitor.detect_stable_pairs()
        assert detected == []

    @pytest.mark.asyncio
    async def test_empty_raw_products_returns_empty(self):
        """Edge case: no raw products available."""
        monitor = TradingPairMonitor()
        monitor._raw_products = []

        detected = await monitor.detect_stable_pairs()
        assert detected == []

    @pytest.mark.asyncio
    async def test_candidate_fails_candle_verification(self):
        """Edge case: candidate has right price but candles show instability."""
        monitor = TradingPairMonitor()
        test_pair = "FAKESTABLE-USD"
        STABLE_PAIRS.discard(test_pair)

        monitor._raw_products = [
            {"product_id": test_pair, "price": "1.000",
             "trading_disabled": False, "status": "online"},
        ]

        mock_exchange = AsyncMock()
        mock_exchange.get_candles = AsyncMock(return_value=[
            {"low": "0.98", "high": "1.02", "open": "1.000", "close": "0.99"},  # Too wide
        ])
        monitor._exchange_client = mock_exchange

        detected = await monitor.detect_stable_pairs()

        assert test_pair not in detected
        assert test_pair not in STABLE_PAIRS

    @pytest.mark.asyncio
    async def test_skips_disabled_products(self):
        """Edge case: disabled products are skipped."""
        monitor = TradingPairMonitor()
        monitor._raw_products = [
            {"product_id": "DISABLED-USD", "price": "1.000",
             "trading_disabled": True, "status": "online"},
        ]
        monitor._exchange_client = AsyncMock()

        detected = await monitor.detect_stable_pairs()
        assert detected == []

    @pytest.mark.asyncio
    async def test_skips_offline_products(self):
        """Edge case: offline products are skipped."""
        monitor = TradingPairMonitor()
        monitor._raw_products = [
            {"product_id": "OFFLINE-USD", "price": "1.000",
             "trading_disabled": False, "status": "delisted"},
        ]
        monitor._exchange_client = AsyncMock()

        detected = await monitor.detect_stable_pairs()
        assert detected == []

    @pytest.mark.asyncio
    async def test_exception_during_detection_returns_empty(self):
        """Failure: exception during detection is caught, returns empty list."""
        monitor = TradingPairMonitor()
        # Force an exception by making _raw_products not iterable
        monitor._raw_products = None  # Will cause TypeError in the for loop

        detected = await monitor.detect_stable_pairs()
        assert detected == []

    @pytest.mark.asyncio
    @patch('app.database.async_session_maker')
    async def test_check_and_sync_includes_detected_stable_pairs(self, mock_session_maker):
        """Integration: check_and_sync_pairs includes detected_stable_pairs in results."""
        mock_db = AsyncMock()
        mock_session_maker.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_maker.return_value.__aexit__ = AsyncMock(return_value=False)

        mock_bot = MagicMock()
        mock_bot.id = 1
        mock_bot.name = "TestBot"
        mock_bot.product_ids = ["ETH-BTC"]
        mock_bot.strategy_config = {"auto_add_new_pairs": False}
        bot_result = MagicMock()
        bot_result.scalars.return_value.all.return_value = [mock_bot]
        mock_db.execute = AsyncMock(return_value=bot_result)

        monitor = TradingPairMonitor()
        available = {"ETH-BTC"}
        monitor._btc_pairs = {"ETH-BTC"}
        monitor._usd_pairs = set()

        with patch.object(monitor, 'get_available_products',
                          new_callable=AsyncMock, return_value=available):
            with patch.object(monitor, 'detect_stable_pairs',
                              new_callable=AsyncMock, return_value=["NEWSTABLE-USD"]):
                results = await monitor.check_and_sync_pairs()

        assert results["detected_stable_pairs"] == ["NEWSTABLE-USD"]
