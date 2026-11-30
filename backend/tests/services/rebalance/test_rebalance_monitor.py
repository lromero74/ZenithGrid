"""
Tests for backend/app/services/rebalance/rebalance_monitor.py

Tests allocation calculation, drift detection, trade planning,
and the rebalance monitor lifecycle.
"""

import pytest
from app.utils.timeutil import utcnow
from unittest.mock import AsyncMock, MagicMock, patch
pytestmark = pytest.mark.usefixtures("offline_public_api")


@pytest.fixture(autouse=True)
def _stub_product_minimums():
    """The rebalancer now consults real per-product minimums (get_min_usd_by_currency)
    and validates orders against them. Stub the live product lookup with a realistic
    $1 minimum so unit tests using bare mock clients don't hit it."""
    fake = {
        "quote_min_size": "1.00",
        "base_min_size": "0.00000001",
        "quote_currency": "USD",
        "base_currency": "BTC",
        "quote_increment": "0.01",
        "base_increment": "0.00000001",
    }
    with patch("app.services.order_validation.get_product_minimums", AsyncMock(return_value=fake)):
        yield


def _pos(product_id, base=0.0, quote_spent=0.0):
    """Build a minimal open-position mock for rebalancer tests.

    Sets numeric total_base_acquired/total_quote_spent (a bare MagicMock attr
    would break the per-base summing the rebalancer now performs).
    """
    pos = MagicMock()
    pos.product_id = product_id
    pos.total_base_acquired = base
    pos.total_quote_spent = quote_spent
    return pos


# ---------------------------------------------------------------------------
# calculate_current_allocations
# ---------------------------------------------------------------------------


class TestCalculateCurrentAllocations:
    """Tests for calculate_current_allocations()."""

    def test_happy_path_three_currencies(self):
        """Happy path: USD/BTC/ETH balances converted to allocation percentages."""
        from app.services.rebalance.rebalance_monitor import calculate_current_allocations

        # free_balances: {currency: amount}, prices: {pair: price}
        free_balances = {"USD": 5000.0, "BTC": 0.05, "ETH": 2.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0}

        result = calculate_current_allocations(free_balances, prices)

        # USD: 5000, BTC: 0.05 * 100000 = 5000, ETH: 2 * 2500 = 5000
        # Total = 15000
        assert result["usd_pct"] == pytest.approx(33.33, rel=0.01)
        assert result["btc_pct"] == pytest.approx(33.33, rel=0.01)
        assert result["eth_pct"] == pytest.approx(33.33, rel=0.01)
        assert result["total_value_usd"] == pytest.approx(15000.0)

    def test_zero_total_returns_zero_pcts(self):
        """Edge case: all zero balances returns 0% for each."""
        from app.services.rebalance.rebalance_monitor import calculate_current_allocations

        free_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0}

        result = calculate_current_allocations(free_balances, prices)

        assert result["usd_pct"] == 0.0
        assert result["btc_pct"] == 0.0
        assert result["eth_pct"] == 0.0
        assert result["total_value_usd"] == 0.0

    def test_single_currency_100_pct(self):
        """Edge case: only USD held returns 100% USD."""
        from app.services.rebalance.rebalance_monitor import calculate_current_allocations

        free_balances = {"USD": 10000.0, "BTC": 0.0, "ETH": 0.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0}

        result = calculate_current_allocations(free_balances, prices)

        assert result["usd_pct"] == pytest.approx(100.0)
        assert result["btc_pct"] == 0.0
        assert result["eth_pct"] == 0.0


# ---------------------------------------------------------------------------
# needs_rebalance
# ---------------------------------------------------------------------------


class TestNeedsRebalance:
    """Tests for needs_rebalance()."""

    def test_within_threshold_returns_false(self):
        """Happy path: all currencies within ±5% drift — no rebalance needed."""
        from app.services.rebalance.rebalance_monitor import needs_rebalance

        current = {"usd_pct": 36.0, "btc_pct": 31.0, "eth_pct": 33.0, "usdc_pct": 0.0}
        targets = {"usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0}

        assert needs_rebalance(current, targets, threshold=5.0) is False

    def test_exceeds_threshold_returns_true(self):
        """Happy path: one currency drifts beyond ±5% — rebalance needed."""
        from app.services.rebalance.rebalance_monitor import needs_rebalance

        current = {"usd_pct": 45.0, "btc_pct": 30.0, "eth_pct": 25.0}
        targets = {"usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0}

        assert needs_rebalance(current, targets, threshold=5.0) is True

    def test_exact_match_returns_false(self):
        """Edge case: allocations exactly match targets."""
        from app.services.rebalance.rebalance_monitor import needs_rebalance

        current = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 20.0, "usdc_pct": 0.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 20.0, "usdc_pct": 0.0}

        assert needs_rebalance(current, targets, threshold=5.0) is False

    def test_boundary_at_threshold_returns_false(self):
        """Edge case: drift exactly at threshold — no rebalance (must exceed)."""
        from app.services.rebalance.rebalance_monitor import needs_rebalance

        current = {"usd_pct": 39.0, "btc_pct": 33.0, "eth_pct": 28.0, "usdc_pct": 0.0}
        targets = {"usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0}

        # USD drift = 5.0 exactly, ETH drift = -5.0 exactly
        assert needs_rebalance(current, targets, threshold=5.0) is False


# ---------------------------------------------------------------------------
# plan_trades
# ---------------------------------------------------------------------------


class TestPlanTrades:
    """Tests for plan_trades()."""

    def test_sell_overweight_buy_underweight(self):
        """Happy path: sells overweight currency and buys underweight."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        free_balances = {"USD": 10000.0, "BTC": 0.0, "ETH": 0.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 20.0, "usdc_pct": 0.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0}

        trades = plan_trades(free_balances, targets, prices)

        # Total = $10000. Target: USD=5000, BTC=3000, ETH=2000
        # Need to sell $5000 USD and buy $3000 BTC + $2000 ETH
        assert len(trades) == 2

        # Find BTC and ETH trades
        btc_trade = next(t for t in trades if t["to_currency"] == "BTC")
        eth_trade = next(t for t in trades if t["to_currency"] == "ETH")

        assert btc_trade["from_currency"] == "USD"
        assert btc_trade["usd_amount"] == pytest.approx(3000.0)
        assert eth_trade["from_currency"] == "USD"
        assert eth_trade["usd_amount"] == pytest.approx(2000.0)

    def test_respects_min_trade_pct(self):
        """Edge case: trades below min_trade_pct of portfolio are skipped."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        # Small portfolio — 5% of $190 = $9.50, below exchange floor of $10
        free_balances = {"USD": 100.0, "BTC": 0.00045, "ETH": 0.018}
        targets = {"usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0}

        # USD: 100, BTC: 45, ETH: 45 => total=190
        # 5% of 190 = $9.50, exchange floor = $10, so min = $10
        # Deltas ~$35 each, so trades should be planned (above $10)
        trades = plan_trades(free_balances, targets, prices, min_trade_pct=5.0)
        assert len(trades) > 0  # Deltas above $10 floor

        # With 20% min: 20% of 190 = $38, deltas ~$35 are below that
        trades_20 = plan_trades(free_balances, targets, prices, min_trade_pct=20.0)
        assert len(trades_20) == 0  # All deltas below 20% threshold

    def test_custom_min_trade_pct(self):
        """Edge case: custom min trade pct scales with portfolio."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        free_balances = {"USD": 10000.0, "BTC": 0.0, "ETH": 0.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 20.0, "usdc_pct": 0.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0}

        # Total = $10000. BTC trade = $3000 (30%), ETH trade = $2000 (20%)
        # With 5% min ($500), both qualify
        trades_5 = plan_trades(free_balances, targets, prices, min_trade_pct=5.0)
        assert len(trades_5) == 2

        # With 25% min ($2500), BTC ($3000) qualifies but ETH ($2000) doesn't
        trades_25 = plan_trades(free_balances, targets, prices, min_trade_pct=25.0)
        assert len(trades_25) == 1
        assert trades_25[0]["to_currency"] == "BTC"

    def test_skips_when_no_free_balance(self):
        """Edge case: zero free balances produces no trades."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        free_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0}
        targets = {"usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0}

        trades = plan_trades(free_balances, targets, prices)
        assert trades == []

    def test_three_way_rebalance(self):
        """Happy path: rebalance among all three currencies."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        # Heavy BTC, light USD and ETH
        free_balances = {"USD": 1000.0, "BTC": 0.08, "ETH": 0.4}
        targets = {"usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0}

        # USD: 1000, BTC: 8000, ETH: 1000 => total=10000
        # Target: USD=3400, BTC=3300, ETH=3300
        # BTC overweight by 4700
        # USD underweight by 2400
        # ETH underweight by 2300
        trades = plan_trades(free_balances, targets, prices)

        # Should sell BTC and buy USD + ETH
        assert len(trades) >= 1
        btc_sells = [t for t in trades if t["from_currency"] == "BTC"]
        assert len(btc_sells) > 0

    def test_sell_capped_to_free_balance(self):
        """Edge case: sell amount capped to available free balance."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        # Target says sell lots of USD, but only $200 free
        free_balances = {"USD": 200.0, "BTC": 0.0, "ETH": 0.0}
        targets = {"usd_pct": 0.0, "btc_pct": 50.0, "eth_pct": 50.0, "usdc_pct": 0.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0}

        # Total free = $200, all in USD
        # Target: 0% USD, so sell all $200
        trades = plan_trades(free_balances, targets, prices)

        total_sold = sum(t["usd_amount"] for t in trades)
        # Can never sell more than the $200 of free USD
        assert total_sold <= 200.0

    def test_with_aggregate_corrects_direction_when_free_diverges(self):
        """Bug fix: when bots hold BTC in positions, free BTC wallet is inflated.
        Aggregate BTC is LOW (underweight) but free BTC appears HIGH.
        Without aggregate, plan_trades would SELL BTC (wrong direction).
        With aggregate, it correctly BUYs BTC and SELLs overweight USDC.
        """
        from app.services.rebalance.rebalance_monitor import plan_trades

        BTC_PRICE = 100_000.0

        # Aggregate (free + locked-in-positions): BTC at 35%, USDC at 58%, USD at 7%
        # BTC: 0.35 BTC = $35K aggregate (ETH-BTC positions etc.)
        # USDC: 58_000 USDC aggregate (free $18K + $40K in BTC-USDC position values)
        # USD: $7K aggregate (free)
        aggregate = {"USD": 7_000.0, "BTC": 0.35, "ETH": 0.0, "USDC": 58_000.0}
        # Total aggregate = 7000 + 35000 + 58000 = $100K

        # Free balances: BTC is HIGH (wallet holds BTC from all bots, which is
        # DEDUCTED from aggregate to avoid double-counting)
        # USDC is LOW (spent buying BTC via BTC-USDC bots)
        free_balances = {
            "USD": 6_950.0,    # ~$7K (above min reserve)
            "BTC": 0.45,       # $45K free BTC in wallet (bots' acquired BTC)
            "ETH": 0.0,
            "USDC": 18_000.0,  # $18K free (40K was spent on BTC-USDC positions)
        }

        targets = {"usd_pct": 0.0, "btc_pct": 50.0, "eth_pct": 0.0, "usdc_pct": 50.0}
        prices = {"BTC-USD": BTC_PRICE, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        # Without aggregate: free BTC=45K/69950 = 64% >> target 50% → SELLS BTC (WRONG)
        #                    free USDC=18K/69950 = 26% << target 50% → BUYS USDC (WRONG)
        trades_wrong = plan_trades(free_balances, targets, prices)
        btc_sells_wrong = [t for t in trades_wrong if t["from_currency"] == "BTC"]
        usdc_buys_wrong = [t for t in trades_wrong if t["to_currency"] == "USDC"]
        # Confirms the old behavior was wrong
        assert len(btc_sells_wrong) > 0 or len(usdc_buys_wrong) > 0

        # With aggregate: aggregate BTC=35K/100K = 35% << target 50% → BUY BTC (CORRECT)
        #                 aggregate USDC=58K/100K = 58% >> target 50% → SELL USDC (CORRECT)
        trades = plan_trades(free_balances, targets, prices, aggregate=aggregate)

        # Must NOT sell BTC (aggregate BTC is underweight)
        btc_sells = [t for t in trades if t["from_currency"] == "BTC"]
        assert len(btc_sells) == 0, f"Should not sell BTC (underweight in aggregate): {trades}"

        # Must NOT buy USDC (aggregate USDC is overweight)
        usdc_buys = [t for t in trades if t["to_currency"] == "USDC"]
        assert len(usdc_buys) == 0, f"Should not buy USDC (overweight in aggregate): {trades}"

        # SHOULD buy BTC (aggregate underweight by $15K)
        btc_buys = [t for t in trades if t["to_currency"] == "BTC"]
        assert len(btc_buys) > 0, "Should buy BTC to close the aggregate gap"

        # SHOULD sell USDC (aggregate overweight by $8K, and free USDC is available)
        usdc_sells = [t for t in trades if t["from_currency"] == "USDC"]
        assert len(usdc_sells) > 0, "Should sell excess USDC to buy BTC"

    def test_with_aggregate_sells_cap_to_free_even_if_aggregate_overweight(self):
        """Edge case: aggregate says sell $50K of USDC but only $10K is free.
        Should sell only $10K (what's actually available).
        """
        from app.services.rebalance.rebalance_monitor import plan_trades

        aggregate = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 58_000.0}
        free_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 10_000.0}
        targets = {"usd_pct": 0.0, "btc_pct": 50.0, "eth_pct": 0.0, "usdc_pct": 50.0}
        prices = {"BTC-USD": 100_000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_trades(free_balances, targets, prices, aggregate=aggregate)

        total_sold = sum(t["usd_amount"] for t in trades if t["from_currency"] == "USDC")
        assert total_sold <= 10_000.0, "Cannot sell more USDC than is free"

    def test_without_aggregate_backward_compat(self):
        """Backward compat: aggregate=None falls back to free-balance-only mode (existing behavior)."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        free_balances = {"USD": 10_000.0, "BTC": 0.0, "ETH": 0.0, "USDC": 0.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 20.0, "usdc_pct": 0.0}
        prices = {"BTC-USD": 100_000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades_no_agg = plan_trades(free_balances, targets, prices)
        trades_none = plan_trades(free_balances, targets, prices, aggregate=None)

        # Both paths produce identical results
        assert len(trades_no_agg) == len(trades_none)
        for t1, t2 in zip(trades_no_agg, trades_none):
            assert t1["from_currency"] == t2["from_currency"]
            assert t1["to_currency"] == t2["to_currency"]
            assert t1["usd_amount"] == pytest.approx(t2["usd_amount"])


# ---------------------------------------------------------------------------
# Portfolio-composition view (portfolio_balances = free + locked in positions)
# ---------------------------------------------------------------------------


class TestPortfolioCompositionView:
    """Tests verifying that drift detection uses free_balances + locked capital,
    not calculate_market_budget (which returns a different, smaller value)."""

    @pytest.mark.asyncio
    async def test_portfolio_composition_sells_overweight_btc(self, public_catalog):
        # BTC-USD implied by the comment below: $411 / 0.005796 BTC
        public_catalog["BTC-USD"] = 70909.6
        """Regression: v2.141.3 used calculate_market_budget("BTC") which
        returned only the wallet account available_balance (~$59) instead of the
        true portfolio BTC value (~$411 from portfolio breakdown).
        The rebalancer incorrectly saw BTC as underweight and bought MORE BTC.

        Fix: build portfolio_balances = free_balances + total_quote_spent from
        open positions grouped by quote currency. This matches the UI view.
        With BTC=58% (overweight vs 50% target) the rebalancer must SELL BTC.
        """
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor
        from unittest.mock import MagicMock

        monitor = RebalanceMonitor()

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Coinbase Primary"
        account.rebalance_enabled = True
        account.rebalance_target_usd_pct = 0.0
        account.rebalance_target_btc_pct = 50.0
        account.rebalance_target_eth_pct = 0.0
        account.rebalance_target_usdc_pct = 50.0
        account.rebalance_drift_threshold_pct = 5.0
        account.rebalance_drift_over_pct = None  # legacy: use the threshold
        account.rebalance_drift_under_pct = None
        account.rebalance_min_trade_pct = 1.0
        account.min_balance_usd = 50.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_sweep_enabled = False
        account.dust_sweep_threshold_usd = 5.0
        account.dust_last_sweep_at = None

        BTC_PRICE = 70_900.0

        # Free balances: large free BTC (portfolio breakdown), tiny free USDC
        # (USDC capital is locked in open bot positions)
        mock_client = AsyncMock()
        mock_client.get_usd_balance = AsyncMock(return_value=50.78)
        mock_client.get_btc_balance = AsyncMock(return_value=0.005796)   # ~$411
        mock_client.get_eth_balance = AsyncMock(return_value=0.0)
        mock_client.get_usdc_balance = AsyncMock(return_value=0.36)
        mock_client.get_usdt_balance = AsyncMock(return_value=0.0)
        mock_client.get_current_price = AsyncMock(
            side_effect=lambda p: {
                "BTC-USD": BTC_PRICE, "ETH-USD": 1800.0, "USDC-USD": 1.0
            }.get(p, 0.0)
        )
        mock_client.create_market_order = AsyncMock(return_value={
            "success_response": {"order_id": "sell-btc-001"}
        })

        # Open positions: 22 USDC-pair positions locking up ~$244 of USDC capital
        mock_pos1 = MagicMock()
        mock_pos1.product_id = "ETH-USDC"
        mock_pos1.total_quote_spent = 100.0
        mock_pos1.total_base_acquired = 0.05  # ETH (free ETH is 0 → no effect)
        mock_pos1.entry_price = 0.0  # no ETH price in this test's world: values at 0 (free ETH is 0)

        mock_pos2 = MagicMock()
        mock_pos2.product_id = "SOL-USDC"
        mock_pos2.total_quote_spent = 144.0
        mock_pos2.total_base_acquired = 1.5  # SOL (not a target currency)
        mock_pos2.entry_price = 0.0  # no SOL price here: the test's totals (~$656) exclude it

        mock_pos3 = MagicMock()
        mock_pos3.product_id = "MORPHO-USDC"
        mock_pos3.total_quote_spent = 0.0  # Edge: zero spend handled gracefully
        mock_pos3.total_base_acquired = 0.0
        mock_pos3.entry_price = 0.0

        # DB mock: positions query returns our open positions
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [mock_pos1, mock_pos2, mock_pos3]
        db = AsyncMock()
        db.execute = AsyncMock(return_value=mock_result)

        with patch(
            "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account",
            return_value=mock_client
        ):
            await monitor._process_account(account, db)

        # Portfolio view after fix:
        #   free: BTC=$411, USDC=$0.36, USD=$50.78
        #   locked: USDC=$244
        #   portfolio_balances: BTC=0.005796 (~$411), USDC=244.36, USD=50.78
        #   rebalanceable_agg (minus USD reserve): BTC=$411, USDC=$244.36, USD=$0.78
        #   total rebalanceable = ~$656
        #   BTC% = 411/656 = 62.7% >> 50% target → SELL BTC ✓
        #   USDC% = 244.36/656 = 37.2% << 50% target → BUY USDC ✓

        # The fixed code must NOT call calculate_market_budget (that was the bug)
        mock_client.calculate_market_budget.assert_not_called()

        # Must place at least one trade (drift exceeds 5% threshold)
        assert mock_client.create_market_order.call_count >= 1, (
            "Should have executed at least one rebalance trade"
        )

        # All trades must be BTC sells (BTC→USDC), NOT BTC buys
        for call in mock_client.create_market_order.call_args_list:
            kwargs = call[1] if call[1] else {}
            args = call[0]
            product_id = kwargs.get("product_id") or (args[0] if args else "")
            side = kwargs.get("side") or (args[1] if len(args) > 1 else "")
            if product_id in ("BTC-USDC", "BTC-USD"):
                assert side == "SELL", (
                    f"BTC trade should be SELL (BTC overweight), got {side} for {product_id}"
                )

    @pytest.mark.asyncio
    async def test_portfolio_composition_with_no_open_positions(self):
        """When no open positions exist, portfolio_balances == free_balances."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()

        account = MagicMock()
        account.id = 2
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Fresh Account"
        account.rebalance_enabled = True
        account.rebalance_target_usd_pct = 50.0
        account.rebalance_target_btc_pct = 50.0
        account.rebalance_target_eth_pct = 0.0
        account.rebalance_target_usdc_pct = 0.0
        account.rebalance_drift_threshold_pct = 5.0
        account.rebalance_drift_over_pct = None  # legacy: use the threshold
        account.rebalance_drift_under_pct = None
        account.rebalance_min_trade_pct = 5.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.dust_sweep_enabled = False
        account.dust_sweep_threshold_usd = 5.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_last_sweep_at = None

        # Balanced account — should not trigger rebalance
        mock_client = AsyncMock()
        mock_client.get_usd_balance = AsyncMock(return_value=5000.0)
        mock_client.get_btc_balance = AsyncMock(return_value=0.05)   # $5000 at $100K
        mock_client.get_eth_balance = AsyncMock(return_value=0.0)
        mock_client.get_usdc_balance = AsyncMock(return_value=0.0)
        mock_client.get_current_price = AsyncMock(
            side_effect=lambda p: {
                "BTC-USD": 100_000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0
            }.get(p, 0.0)
        )

        # Empty positions result
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db = AsyncMock()
        db.execute = AsyncMock(return_value=mock_result)

        with patch(
            "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account",
            return_value=mock_client
        ):
            await monitor._process_account(account, db)

        # 50% USD / 50% BTC — perfectly balanced, no trades
        mock_client.buy_with_usd.assert_not_called()
        mock_client.create_market_order.assert_not_called()
        # Must not use the old calculate_market_budget approach
        mock_client.calculate_market_budget.assert_not_called()

    @pytest.mark.asyncio
    async def test_reserve_subtracted_from_portfolio_for_targets(self):
        """Min-balance reserves are excluded from the rebalanceable pool.
        With $50 USD reserve and BTC/USDC targets of 50% each, the targets
        should apply to (total - $50), not to total — so BTC and USDC each
        aim for 50% of ~$655, not 50% of ~$705.
        """
        from app.services.rebalance.rebalance_monitor import (
            plan_trades,
        )

        BTC_PRICE = 70_900.0
        prices = {"BTC-USD": BTC_PRICE, "ETH-USD": 1800.0, "USDC-USD": 1.0}

        # portfolio_balances after positions are added:
        portfolio_balances = {
            "USD": 50.78,
            "BTC": 0.005796,   # ~$411 at $70,900
            "ETH": 0.0,
            "USDC": 244.36,    # free $0.36 + $244 locked in positions
        }
        min_balances = {"USD": 50.0, "BTC": 0.0, "ETH": 0.0, "USDC": 0.0}
        free_balances = {
            "USD": 50.78,
            "BTC": 0.005796,
            "ETH": 0.0,
            "USDC": 0.36,
        }

        # rebalanceable_agg: portfolio minus reserves
        rebalanceable_agg = {
            c: max(0.0, portfolio_balances.get(c, 0.0) - min_balances.get(c, 0.0))
            for c in portfolio_balances
        }
        # rebalanceable: free minus reserves (what can actually be traded)
        rebalanceable = {
            c: max(0.0, free_balances.get(c, 0.0) - min_balances.get(c, 0.0))
            for c in free_balances
        }

        targets = {"usd_pct": 0.0, "btc_pct": 50.0, "eth_pct": 0.0, "usdc_pct": 50.0}

        trades = plan_trades(
            rebalanceable, targets, prices,
            min_trade_pct=1.0,
            aggregate=rebalanceable_agg,
        )

        # rebalanceable_agg total ≈ $0.78 + $411 + $244.36 = $656.14
        # BTC target = 50% of $656.14 = $328.07
        # Current BTC = $411 → overweight by ~$83 → should SELL BTC
        btc_sells = [t for t in trades if t["from_currency"] == "BTC"]
        assert len(btc_sells) > 0, f"Should sell BTC (overweight), got: {trades}"

        # USDC target = 50% of $656.14 = $328.07
        # Current USDC (rebalanceable) = $244.36 → underweight → should BUY USDC
        usdc_buys = [t for t in trades if t["to_currency"] == "USDC"]
        assert len(usdc_buys) > 0, f"Should buy USDC (underweight), got: {trades}"

        # Sell amount ≈ $83 (not $383 which would be wrong without reserve adjustment)
        total_sold_btc_usd = sum(t["usd_amount"] for t in btc_sells)
        assert total_sold_btc_usd < 200.0, (
            f"BTC sell amount ${total_sold_btc_usd:.0f} is too large — "
            "reserve adjustment is not being applied correctly"
        )


# ---------------------------------------------------------------------------
# RebalanceMonitor._process_account (integration-level)
# ---------------------------------------------------------------------------


class TestRebalanceMonitorProcess:
    """Tests for the monitor's account processing logic."""

    @pytest.mark.asyncio
    async def test_disabled_account_skipped(self):
        """Failure: account with rebalance_enabled=False is not processed."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.rebalance_enabled = False

        db = AsyncMock()

        # Mock the query to return an account with rebalance disabled
        with patch(
            "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account"
        ) as mock_get_client:
            await monitor._process_account(account, db)
            # Should not attempt to get exchange client
            mock_get_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_account_executes_trades(self):
        """Happy path: processes account and executes planned trades."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Test Account"
        account.rebalance_enabled = True
        account.rebalance_target_usd_pct = 50.0
        account.rebalance_target_btc_pct = 30.0
        account.rebalance_target_eth_pct = 20.0
        account.rebalance_target_usdc_pct = 0.0
        account.rebalance_drift_threshold_pct = 5.0
        account.rebalance_drift_over_pct = None  # legacy: use the threshold
        account.rebalance_drift_under_pct = None
        account.rebalance_min_trade_pct = 5.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.dust_sweep_enabled = False
        account.dust_sweep_threshold_usd = 5.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_last_sweep_at = None

        _empty = MagicMock()
        _empty.scalars.return_value.all.return_value = []
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_empty)

        mock_client = AsyncMock()
        # Free balances: all USD (used for both drift detection and trade planning)
        mock_client.get_usd_balance = AsyncMock(return_value=10000.0)
        mock_client.get_btc_balance = AsyncMock(return_value=0.0)
        mock_client.get_eth_balance = AsyncMock(return_value=0.0)
        mock_client.get_usdc_balance = AsyncMock(return_value=0.0)
        mock_client.get_current_price = AsyncMock(
            side_effect=lambda p: {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}.get(p, 0.0)
        )
        mock_client.buy_with_usd = AsyncMock(return_value={
            "success_response": {"order_id": "test-123"}
        })

        with patch(
            "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account",
            return_value=mock_client
        ):
            await monitor._process_account(account, db)

        # Should have placed orders (buy BTC and/or ETH)
        assert mock_client.buy_with_usd.call_count >= 1

    @pytest.mark.asyncio
    async def test_no_trades_within_threshold(self):
        """Edge case: balanced account within threshold triggers no trades."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Balanced Account"
        account.rebalance_enabled = True
        account.rebalance_target_usd_pct = 34.0
        account.rebalance_target_btc_pct = 33.0
        account.rebalance_target_eth_pct = 33.0
        account.rebalance_target_usdc_pct = 0.0
        account.rebalance_drift_threshold_pct = 5.0
        account.rebalance_drift_over_pct = None  # legacy: use the threshold
        account.rebalance_drift_under_pct = None
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.dust_sweep_enabled = False
        account.dust_sweep_threshold_usd = 5.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_last_sweep_at = None

        _empty = MagicMock()
        _empty.scalars.return_value.all.return_value = []
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_empty)

        mock_client = AsyncMock()
        mock_client.get_current_price = AsyncMock(
            side_effect=lambda p: {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}.get(p, 0.0)
        )
        # Free balances (no positions — balanced portfolio)
        mock_client.get_usd_balance = AsyncMock(return_value=3400.0)
        mock_client.get_btc_balance = AsyncMock(return_value=0.033)
        mock_client.get_eth_balance = AsyncMock(return_value=1.32)
        mock_client.get_usdc_balance = AsyncMock(return_value=0.0)

        with patch(
            "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account",
            return_value=mock_client
        ):
            await monitor._process_account(account, db)

        # No orders should be placed — within drift threshold
        # and no min balance reserves to top up
        mock_client.buy_with_usd.assert_not_called()
        mock_client.create_market_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_zero_pct_targets_not_treated_as_defaults(self):
        """Bug fix: 0.0 targets must not fall back to defaults via `or` operator."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "BTC Only"
        account.rebalance_enabled = True
        account.rebalance_target_usd_pct = 0.0   # Must stay 0, not default to 34
        account.rebalance_target_btc_pct = 100.0
        account.rebalance_target_eth_pct = 0.0    # Must stay 0, not default to 33
        account.rebalance_target_usdc_pct = 0.0
        account.rebalance_drift_threshold_pct = 5.0
        account.rebalance_drift_over_pct = None  # legacy: use the threshold
        account.rebalance_drift_under_pct = None
        account.rebalance_min_trade_pct = 0.0     # Must stay 0, not default
        account.min_balance_usd = 10.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_sweep_enabled = False
        account.dust_sweep_threshold_usd = 5.0
        account.dust_last_sweep_at = None

        _empty = MagicMock()
        _empty.scalars.return_value.all.return_value = []
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_empty)

        mock_client = AsyncMock()
        # Portfolio: $500 USD, 0 BTC — should sell $490 USD to BTC (keeping $10 reserve)
        mock_client.get_usd_balance = AsyncMock(return_value=500.0)
        mock_client.get_btc_balance = AsyncMock(return_value=0.0)
        mock_client.get_eth_balance = AsyncMock(return_value=0.0)
        mock_client.get_usdc_balance = AsyncMock(return_value=0.0)
        mock_client.get_current_price = AsyncMock(
            side_effect=lambda p: {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}.get(p, 0.0)
        )
        mock_client.buy_with_usd = AsyncMock(return_value={
            "success_response": {"order_id": "btc-buy-123"}
        })

        with patch(
            "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account",
            return_value=mock_client
        ):
            await monitor._process_account(account, db)

        # Should buy BTC with USD. If the bug existed (0.0 or 34.0 = 34.0),
        # targets would total 167% and produce wrong trades.
        assert mock_client.buy_with_usd.call_count >= 1
        # Should NOT buy ETH (target is 0%)
        for call in mock_client.buy_with_usd.call_args_list:
            # buy_with_usd(usd_amount, product_id)
            product_id = call[0][1] if len(call[0]) > 1 else call[1].get("product_id", "")
            assert product_id != "ETH-USD", "Should not buy ETH when ETH target is 0%"


# ---------------------------------------------------------------------------
# plan_topup_trades
# ---------------------------------------------------------------------------


class TestPlanTopupTrades:
    """Tests for plan_topup_trades() — minimum balance reserve top-ups."""

    def test_no_deficit_no_trades(self):
        """Happy path: all currencies above minimum — no top-up trades needed."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        free_balances = {"USD": 1000.0, "BTC": 0.1, "ETH": 2.0, "USDC": 500.0}
        min_balances = {"USD": 500.0, "BTC": 0.05, "ETH": 1.0, "USDC": 200.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)
        assert trades == []

    def test_single_currency_below_minimum(self):
        """Happy path: USDC below minimum, buy from all available donors."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        # USDC has $300, minimum is $500 → deficit of $200
        # USD=$500, BTC=0.003*100000=$300, ETH=0.08*2500=$200 → donors total $1000
        free_balances = {"USD": 500.0, "BTC": 0.003, "ETH": 0.08, "USDC": 300.0}
        min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 500.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)

        assert len(trades) > 0
        # All trades should be buying USDC
        for t in trades:
            assert t["to_currency"] == "USDC"
        # Total should be ~$200
        total = sum(t["usd_amount"] for t in trades)
        assert total == pytest.approx(200.0, rel=0.01)

    def test_sources_largest_donor_first(self):
        """Funds are sourced largest-donor-first so each order clears the exchange
        minimum (rather than split proportionally into sub-minimum pieces)."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        # USDC deficit = $200; donors USD=$500 (largest), BTC=$300, ETH=$200.
        free_balances = {"USD": 500.0, "BTC": 0.003, "ETH": 0.08, "USDC": 300.0}
        min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 500.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)

        # The largest donor (USD) covers the whole $200 in one order.
        assert len(trades) == 1
        assert trades[0]["from_currency"] == "USD"
        assert trades[0]["to_currency"] == "USDC"
        assert trades[0]["usd_amount"] == pytest.approx(200.0, rel=0.01)

    def test_deficit_larger_than_available(self):
        """Edge case: deficit exceeds total available — trades capped to what's available."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        # USDC deficit = $900 (need 1000, have 100)
        # Others: USD=$200, BTC=$100, ETH=$0 → total only $300
        free_balances = {"USD": 200.0, "BTC": 0.001, "ETH": 0.0, "USDC": 100.0}
        min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 1000.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)

        total = sum(t["usd_amount"] for t in trades)
        # Can't exceed total available ($300)
        assert total <= 300.0

    def test_multiple_currencies_below_minimum(self):
        """Edge case: two currencies below minimum — both get top-up trades."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        # USD deficit=$200 (need 500, have 300), USDC deficit=$100 (need 200, have 100)
        # Available donors: BTC=$5000, ETH=$2500
        free_balances = {"USD": 300.0, "BTC": 0.05, "ETH": 1.0, "USDC": 100.0}
        min_balances = {"USD": 500.0, "BTC": 0.0, "ETH": 0.0, "USDC": 200.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)

        # Should have trades buying both USD and USDC
        buy_targets = {t["to_currency"] for t in trades}
        assert "USD" in buy_targets
        assert "USDC" in buy_targets

    def test_sub_minimum_shortfall_rounds_up_to_exchange_min(self):
        """A 'minimum reserve' is honored even when the exact shortfall is below
        the exchange minimum: the top-up rounds UP to $1 and slightly overshoots."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        # USDC reserve 500.50, hold 500 → $0.50 short (below the $1 minimum).
        free_balances = {"USD": 1000.0, "BTC": 0.1, "ETH": 2.0, "USDC": 500.0}
        min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 500.50}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)

        assert len(trades) == 1
        assert trades[0]["to_currency"] == "USDC"
        assert trades[0]["usd_amount"] == pytest.approx(1.0)  # bought $1, → ~501 USDC

    def test_no_topup_when_cannot_afford_exchange_min(self):
        """Safety: if donor funds can't cover even one minimum order, do nothing —
        never drain the account chasing a reserve it can't reach."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        # USDC short by $0.70, but only $0.40 of spendable USD exists.
        free_balances = {"USD": 0.40, "BTC": 0.0, "ETH": 0.0, "USDC": 4.30}
        min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 5.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)
        assert trades == []

    def test_card_reserve_topup_after_spending(self):
        """Use case: a USDC card-spend reserve ($20) drawn down to $15 is topped
        back up to the reserve from USD within the rebalance window."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        free_balances = {"USD": 200.0, "BTC": 0.0, "ETH": 0.0, "USDC": 15.0}
        min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 20.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)

        assert len(trades) == 1
        assert trades[0]["from_currency"] == "USD"
        assert trades[0]["to_currency"] == "USDC"
        assert trades[0]["usd_amount"] == pytest.approx(5.0)  # refills 15 → 20

    def test_all_zeros_no_trades(self):
        """Edge case: all minimums at zero — no top-up needed."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        free_balances = {"USD": 100.0, "BTC": 0.001, "ETH": 0.04, "USDC": 50.0}
        min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 0.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)
        assert trades == []

    def test_individual_contribution_below_exchange_min_skipped(self):
        """Edge case: proportional contribution from a currency is below $1 — skip that source."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        # USDC deficit = $200
        # USD=$5000 (~99.8%), BTC=$0, ETH=$10 (~0.2%)
        # ETH's contribution: ~0.2% of $200 ≈ $0.40 → below $1, should be skipped
        free_balances = {"USD": 5000.0, "BTC": 0.0, "ETH": 0.004, "USDC": 300.0}
        min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 500.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)

        sources = {t["from_currency"] for t in trades}
        assert "ETH" not in sources  # Too small a contribution
        assert "USD" in sources


# ---------------------------------------------------------------------------
# plan_dust_sweeps
# ---------------------------------------------------------------------------


class TestPlanDustSweeps:
    """Tests for plan_dust_sweeps() — identify non-target dust and sell into underweight currency."""

    TARGET_CURRENCIES = {"USD", "BTC", "ETH", "USDC"}

    def test_identifies_coins_above_threshold(self):
        """Happy path: finds sweepable dust coins above the USD threshold."""
        from app.services.rebalance.rebalance_monitor import plan_dust_sweeps

        all_balances = {
            "USD": 5000.0, "BTC": 0.05, "ETH": 2.0, "USDC": 500.0,
            "ADA": 73.5, "SOL": 0.06,
        }
        prices = {
            "BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0,
            "ADA-USD": 0.38, "SOL-USD": 163.0,
        }
        targets = {
            "usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0,
        }
        available_products = {"ADA-USD", "SOL-USD", "ADA-BTC", "SOL-BTC"}

        result = plan_dust_sweeps(
            all_balances, targets, prices, available_products, threshold_usd=5.0
        )

        swept_coins = {s["coin"] for s in result}
        assert "ADA" in swept_coins  # 73.5 * 0.38 = $27.93
        assert "SOL" in swept_coins  # 0.06 * 163 = $9.78

    def test_skips_below_threshold(self):
        """Edge case: coins below threshold are skipped."""
        from app.services.rebalance.rebalance_monitor import plan_dust_sweeps

        all_balances = {
            "USD": 5000.0, "BTC": 0.05, "ETH": 2.0, "USDC": 500.0,
            "ADA": 5.0,  # 5 * 0.38 = $1.90, below $5 threshold
        }
        prices = {
            "BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0,
            "ADA-USD": 0.38,
        }
        targets = {
            "usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0,
        }
        available_products = {"ADA-USD"}

        result = plan_dust_sweeps(
            all_balances, targets, prices, available_products, threshold_usd=5.0
        )
        assert len(result) == 0

    def test_targets_underweight_currency(self):
        """Happy path: sells dust into the most underweight target currency."""
        from app.services.rebalance.rebalance_monitor import plan_dust_sweeps

        # ETH is most underweight: current 10% vs target 33%
        all_balances = {
            "USD": 5000.0, "BTC": 0.04, "ETH": 0.4, "USDC": 500.0,
            "ADA": 100.0,
        }
        prices = {
            "BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0,
            "ADA-USD": 0.50,
        }
        targets = {
            "usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0,
        }
        available_products = {"ADA-USD", "ADA-ETH"}

        result = plan_dust_sweeps(
            all_balances, targets, prices, available_products, threshold_usd=5.0
        )

        assert len(result) == 1
        # Should target the most underweight currency
        assert result[0]["target_currency"] in {"USD", "BTC", "ETH", "USDC"}

    def test_skips_untradable_coins(self):
        """Edge case: coins with no available trading pair are skipped."""
        from app.services.rebalance.rebalance_monitor import plan_dust_sweeps

        all_balances = {
            "USD": 5000.0, "BTC": 0.05, "ETH": 2.0, "USDC": 500.0,
            "SHIB": 1000000.0,  # No trading pair available
        }
        prices = {
            "BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0,
        }
        targets = {
            "usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0,
        }
        available_products = set()  # No products for SHIB

        result = plan_dust_sweeps(
            all_balances, targets, prices, available_products, threshold_usd=5.0
        )
        assert len(result) == 0

    def test_empty_balances_returns_empty(self):
        """Edge case: no non-target currencies in balances."""
        from app.services.rebalance.rebalance_monitor import plan_dust_sweeps

        all_balances = {"USD": 5000.0, "BTC": 0.05, "ETH": 2.0, "USDC": 500.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}
        targets = {
            "usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0,
        }

        result = plan_dust_sweeps(
            all_balances, targets, prices, set(), threshold_usd=5.0
        )
        assert result == []

    def test_prefers_direct_pair_to_underweight_currency(self):
        """Happy path: uses direct pair to underweight currency if available."""
        from app.services.rebalance.rebalance_monitor import plan_dust_sweeps

        # BTC is most underweight
        all_balances = {
            "USD": 8000.0, "BTC": 0.01, "ETH": 2.0, "USDC": 0.0,
            "ADA": 200.0,
        }
        prices = {
            "BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0,
            "ADA-USD": 0.50, "ADA-BTC": 0.000005,
        }
        targets = {
            "usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0,
        }
        # ADA-BTC pair available
        available_products = {"ADA-USD", "ADA-BTC"}

        result = plan_dust_sweeps(
            all_balances, targets, prices, available_products, threshold_usd=5.0
        )

        assert len(result) == 1
        assert result[0]["coin"] == "ADA"
        # Should prefer ADA-BTC since BTC is underweight
        assert result[0]["product_id"] == "ADA-BTC"
        assert result[0]["target_currency"] == "BTC"


# ---------------------------------------------------------------------------
# Dust sweep monthly cadence
# ---------------------------------------------------------------------------


class TestDustSweepCadence:
    """Tests for the monthly cadence check in dust sweeping."""

    def test_should_sweep_never_swept(self):
        """Happy path: account that has never been swept should be swept."""
        from app.services.rebalance.rebalance_monitor import should_dust_sweep

        assert should_dust_sweep(None) is True

    def test_should_sweep_after_30_days(self):
        """Happy path: sweep if last sweep was >30 days ago."""
        from datetime import timedelta
        from app.services.rebalance.rebalance_monitor import should_dust_sweep

        last_sweep = utcnow() - timedelta(days=31)
        assert should_dust_sweep(last_sweep) is True

    def test_should_not_sweep_within_30_days(self):
        """Edge case: skip sweep if last sweep was <30 days ago."""
        from datetime import timedelta
        from app.services.rebalance.rebalance_monitor import should_dust_sweep

        last_sweep = utcnow() - timedelta(days=15)
        assert should_dust_sweep(last_sweep) is False

    def test_should_sweep_exactly_30_days(self):
        """Edge case: sweep at exactly 30 days."""
        from datetime import timedelta
        from app.services.rebalance.rebalance_monitor import should_dust_sweep

        last_sweep = utcnow() - timedelta(days=30)
        assert should_dust_sweep(last_sweep) is True


# ---------------------------------------------------------------------------
# subtract_locked_amounts
# ---------------------------------------------------------------------------


class TestSubtractLockedAmounts:
    """Tests for subtract_locked_amounts() — exclude position-held coins from dust."""

    def test_subtracts_locked_from_balances(self):
        """Happy path: locked amounts are subtracted from total balances."""
        from app.services.rebalance.rebalance_monitor import subtract_locked_amounts

        balances = {"USD": 5000, "ADA": 100.0, "SOL": 5.0}
        locked = {"ADA": 60.0}  # 60 ADA in open positions

        free = subtract_locked_amounts(balances, locked)

        assert free["ADA"] == pytest.approx(40.0)
        assert free["SOL"] == pytest.approx(5.0)
        assert free["USD"] == pytest.approx(5000.0)

    def test_fully_locked_coin_excluded(self):
        """Edge case: coin fully locked in positions is excluded entirely."""
        from app.services.rebalance.rebalance_monitor import subtract_locked_amounts

        balances = {"ADA": 50.0, "SOL": 2.0}
        locked = {"ADA": 50.0}  # All ADA in positions

        free = subtract_locked_amounts(balances, locked)

        assert "ADA" not in free  # Zero free, excluded
        assert free["SOL"] == pytest.approx(2.0)

    def test_no_locked_returns_original(self):
        """Edge case: no locked positions returns original balances."""
        from app.services.rebalance.rebalance_monitor import subtract_locked_amounts

        balances = {"ADA": 100.0, "SOL": 5.0}
        free = subtract_locked_amounts(balances, {})

        assert free == balances

    def test_locked_more_than_balance_excluded(self):
        """Edge case: locked > balance (shouldn't happen, but handle gracefully)."""
        from app.services.rebalance.rebalance_monitor import subtract_locked_amounts

        balances = {"ADA": 30.0}
        locked = {"ADA": 50.0}  # Over-locked

        free = subtract_locked_amounts(balances, locked)
        assert "ADA" not in free


# ---------------------------------------------------------------------------
# _sweep_dust failure reporting
# ---------------------------------------------------------------------------


class TestSweepDustFailureReporting:
    """Tests that _sweep_dust reports failures in results."""

    @pytest.mark.asyncio
    async def test_failed_order_included_in_results(self):
        """When Coinbase returns an error response, it should appear in results."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Test"
        account.is_paper_trading = False
        account.dust_sweep_enabled = True
        account.dust_sweep_threshold_usd = 5.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_last_sweep_at = None
        account.rebalance_target_usd_pct = 34.0
        account.rebalance_target_btc_pct = 33.0
        account.rebalance_target_eth_pct = 33.0
        account.rebalance_target_usdc_pct = 0.0

        # Client with GRT dust and a failing market order
        client = AsyncMock()
        client.get_accounts.return_value = [
            {"currency": "USD", "available_balance": {"value": "5000"}},
            {"currency": "GRT", "available_balance": {"value": "100.5"}},
        ]
        client.get_current_price.return_value = "0.15"
        client.list_products.return_value = [{"product_id": "GRT-USD"}]
        # Simulate Coinbase error
        client.create_market_order.return_value = {
            "error_response": {"message": "Insufficient balance in source account"},
        }

        db = AsyncMock()

        with patch(
            "app.services.rebalance.rebalance_monitor.get_position_locked_amounts",
            return_value={},
        ):
            results = await monitor._sweep_dust(
                client, account, db,
                prices={"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0},
                free_balances={"USD": 5000.0},
            )

        assert len(results) == 1
        assert results[0]["coin"] == "GRT"
        assert results[0]["status"] == "failed"
        assert "Insufficient balance" in results[0]["error"]

    @pytest.mark.asyncio
    async def test_successful_order_has_success_status(self):
        """Successful orders should have status='success'."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Test"
        account.is_paper_trading = False
        account.dust_sweep_enabled = True
        account.dust_sweep_threshold_usd = 5.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_last_sweep_at = None
        account.rebalance_target_usd_pct = 34.0
        account.rebalance_target_btc_pct = 33.0
        account.rebalance_target_eth_pct = 33.0
        account.rebalance_target_usdc_pct = 0.0

        client = AsyncMock()
        client.get_accounts.return_value = [
            {"currency": "USD", "available_balance": {"value": "5000"}},
            {"currency": "LTC", "available_balance": {"value": "0.5"}},
        ]
        client.get_current_price.return_value = "80.0"
        client.list_products.return_value = [{"product_id": "LTC-USD"}]
        client.create_market_order.return_value = {
            "success_response": {"order_id": "order-123"},
        }

        db = AsyncMock()

        with patch(
            "app.services.rebalance.rebalance_monitor.get_position_locked_amounts",
            return_value={},
        ):
            results = await monitor._sweep_dust(
                client, account, db,
                prices={"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0},
                free_balances={"USD": 5000.0},
            )

        assert len(results) == 1
        assert results[0]["coin"] == "LTC"
        assert results[0]["status"] == "success"
        assert results[0]["order_id"] == "order-123"

    @pytest.mark.asyncio
    async def test_exception_during_order_included_as_failure(self):
        """If create_market_order raises, it should appear as a failure."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Test"
        account.is_paper_trading = False
        account.dust_sweep_enabled = True
        account.dust_sweep_threshold_usd = 5.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_last_sweep_at = None
        account.rebalance_target_usd_pct = 34.0
        account.rebalance_target_btc_pct = 33.0
        account.rebalance_target_eth_pct = 33.0
        account.rebalance_target_usdc_pct = 0.0

        client = AsyncMock()
        client.get_accounts.return_value = [
            {"currency": "USD", "available_balance": {"value": "5000"}},
            {"currency": "ETC", "available_balance": {"value": "2.0"}},
        ]
        client.get_current_price.return_value = "18.0"
        client.list_products.return_value = [{"product_id": "ETC-USD"}]
        client.create_market_order.side_effect = Exception("Network timeout")

        db = AsyncMock()

        with patch(
            "app.services.rebalance.rebalance_monitor.get_position_locked_amounts",
            return_value={},
        ):
            results = await monitor._sweep_dust(
                client, account, db,
                prices={"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0},
                free_balances={"USD": 5000.0},
            )

        assert len(results) == 1
        assert results[0]["coin"] == "ETC"
        assert results[0]["status"] == "failed"
        assert "Network timeout" in results[0]["error"]


# ---------------------------------------------------------------------------
# USD↔USDC convert in _execute_trade
# ---------------------------------------------------------------------------


class TestConvertCurrency:
    """Tests for USD↔USDC conversion via BTC intermediary in rebalancing."""

    @pytest.mark.asyncio
    async def test_execute_trade_usd_to_usdc_uses_btc_intermediary(self):
        """Happy path: USD→USDC goes USD→BTC→USDC (no direct market pair)."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()
        client = AsyncMock()
        client.buy_with_usd.return_value = {"success_response": {"order_id": "buy-btc-1"}}
        client.get_order.return_value = {
            "status": "FILLED",
            "filled_size": "0.00097500",
            "filled_value": "97.50",
            "average_filled_price": "100000",
            "total_fees": "1.50",
        }
        client.create_market_order.return_value = {"success_response": {"order_id": "sell-btc-usdc-1"}}

        account = MagicMock()
        account.name = "Test"

        trade = {
            "from_currency": "USD",
            "to_currency": "USDC",
            "usd_amount": 100.0,
            "product_id": "USDC-USD",
            "side": "BUY",
        }
        prices = {"BTC-USD": 100000.0}

        await monitor._execute_trade(client, account, trade, prices)

        # Step 1: buy BTC with USD (99% of 100 = 99.0)
        client.buy_with_usd.assert_called_once_with(99.0, "BTC-USD")
        # Step 2: sell BTC for USDC on BTC-USDC
        client.create_market_order.assert_called_once()
        call_kwargs = client.create_market_order.call_args
        assert call_kwargs[1]["product_id"] == "BTC-USDC" or call_kwargs[0][0] == "BTC-USDC"
        assert call_kwargs.kwargs["size"] == "0.00097402"
        client.convert_currency.assert_not_called()

    @pytest.mark.asyncio
    async def test_execute_trade_usdc_to_usd_uses_btc_intermediary(self):
        """Happy path: USDC→USD goes USDC→BTC→USD (no direct market pair)."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()
        client = AsyncMock()
        client.create_market_order.return_value = {"success_response": {"order_id": "buy-btc-usdc-1"}}
        client.get_order.return_value = {
            "status": "FILLED",
            "filled_size": "0.00097000",
            "filled_value": "48.50",
            "average_filled_price": "50000",
            "total_fees": "0.50",
        }
        client.sell_for_usd.return_value = {"success_response": {"order_id": "sell-btc-1"}}

        account = MagicMock()
        account.name = "Test"

        trade = {
            "from_currency": "USDC",
            "to_currency": "USD",
            "usd_amount": 50.0,
            "product_id": "USDC-USD",
            "side": "SELL",
        }
        prices = {"BTC-USD": 50000.0}

        await monitor._execute_trade(client, account, trade, prices)

        # Step 1: buy BTC with USDC on BTC-USDC
        client.create_market_order.assert_called_once()
        call_kwargs = client.create_market_order.call_args
        assert call_kwargs[1]["product_id"] == "BTC-USDC" or call_kwargs[0][0] == "BTC-USDC"
        # Step 2: sell BTC for USD
        client.sell_for_usd.assert_called_once()
        assert client.sell_for_usd.call_args.args[0] == pytest.approx(0.00096903)
        client.convert_currency.assert_not_called()

    @pytest.mark.asyncio
    async def test_usdc_to_usd_returned_second_leg_failure_sells_btc_back_to_usdc(self):
        """A non-raising Coinbase rejection must not strand intermediary BTC."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()
        client = AsyncMock()
        client.create_market_order.side_effect = [
            {"success_response": {"order_id": "buy-btc-usdc-1"}},
            {"success_response": {"order_id": "rollback-btc-usdc-1"}},
        ]
        client.get_order.return_value = {
            "status": "FILLED",
            "filled_size": "0.00305158",
            "filled_value": "195.706652229",
            "average_filled_price": "64132.89",
            "total_fees": "2.348479827",
        }
        client.sell_for_usd.return_value = {
            "error_response": {"message": "Insufficient balance in source account"}
        }
        account = MagicMock(name="account")
        account.name = "Test"
        trade = {
            "from_currency": "USDC",
            "to_currency": "USD",
            "usd_amount": 200.06,
            "product_id": "USDC-USD",
            "side": "SELL",
        }

        await monitor._execute_trade(
            client, account, trade, {"BTC-USD": 64130.565},
        )

        assert client.create_market_order.await_count == 2
        rollback = client.create_market_order.await_args_list[1]
        assert rollback.kwargs["product_id"] == "BTC-USDC"
        assert rollback.kwargs["side"] == "SELL"
        assert rollback.kwargs["size"] == "0.00304852"
        assert client.sell_for_usd.await_args.args[0] == pytest.approx(0.00304852)

    @pytest.mark.asyncio
    async def test_usd_to_usdc_returned_second_leg_failure_sells_btc_back_to_usd(self):
        """The reverse route also recovers from a returned order rejection."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        client = AsyncMock()
        client.buy_with_usd.return_value = {
            "success_response": {"order_id": "buy-btc-usd-1"}
        }
        client.get_order.return_value = {
            "status": "FILLED",
            "filled_size": "0.00195000",
            "filled_value": "195.00",
            "average_filled_price": "100000",
            "total_fees": "3.00",
        }
        client.create_market_order.return_value = {
            "error_response": {"message": "BTC-USDC temporarily unavailable"}
        }
        client.sell_for_usd.return_value = {
            "success_response": {"order_id": "rollback-btc-usd-1"}
        }
        account = MagicMock()
        account.name = "Test"
        trade = {
            "from_currency": "USD",
            "to_currency": "USDC",
            "usd_amount": 200.0,
            "product_id": "USDC-USD",
            "side": "BUY",
        }

        await RebalanceMonitor()._execute_trade(
            client, account, trade, {"BTC-USD": 100000.0},
        )

        failed_second_leg = client.create_market_order.await_args
        assert failed_second_leg.kwargs["side"] == "SELL"
        assert failed_second_leg.kwargs["size"] == "0.00194805"
        client.sell_for_usd.assert_awaited_once_with(
            pytest.approx(0.00194805), "BTC-USD",
        )

    @pytest.mark.asyncio
    async def test_intermediary_fill_and_orders_remain_on_exact_account_client(self):
        """Same-user and different-user account clients must remain untouched."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        target = MagicMock()
        target.id = 101
        target.user_id = 7
        target.name = "Target"
        target.rebalance_enabled = True
        target.rebalance_target_usd_pct = 100.0
        target.rebalance_target_btc_pct = 0.0
        target.rebalance_target_eth_pct = 0.0
        target.rebalance_target_usdc_pct = 0.0
        target.rebalance_drift_threshold_pct = 2.0
        target.rebalance_drift_over_pct = None  # legacy: use the threshold
        target.rebalance_drift_under_pct = None
        target.rebalance_min_trade_pct = 2.0
        target.min_balance_usd = 0.0
        target.min_balance_btc = 0.0
        target.min_balance_eth = 0.0
        target.min_balance_usdc = 0.0
        target.min_balance_usdt = 0.0
        target.dust_sweep_enabled = False
        target.is_paper_trading = False  # live account: the monitor reads the exchange client

        same_user_foreign = MagicMock(id=102, user_id=7)
        different_user_foreign = MagicMock(id=201, user_id=8)
        target_client = AsyncMock()
        target_client.get_usd_balance.return_value = 0.0
        target_client.get_btc_balance.return_value = 0.0
        target_client.get_eth_balance.return_value = 0.0
        target_client.get_usdc_balance.return_value = 200.0
        target_client.get_current_price.side_effect = lambda product: {
            "BTC-USD": 50_000.0,
            "ETH-USD": 2_000.0,
            "USDC-USD": 1.0,
        }[product]
        target_client.create_market_order.return_value = {
            "success_response": {"order_id": "target-first-leg"}
        }
        target_client.get_order.return_value = {
            "status": "FILLED",
            "filled_size": "0.00390000",
            "filled_value": "195.00",
            "average_filled_price": "50000",
            "total_fees": "3.00",
        }
        target_client.sell_for_usd.return_value = {
            "success_response": {"order_id": "target-second-leg"}
        }
        same_user_client = AsyncMock()
        different_user_client = AsyncMock()
        clients = {
            target.id: target_client,
            same_user_foreign.id: same_user_client,
            different_user_foreign.id: different_user_client,
        }

        async def exact_account_client(_db, account_id, **_kwargs):
            return clients[account_id]

        positions = MagicMock()
        positions.scalars.return_value.all.return_value = []
        db = AsyncMock()
        db.execute.return_value = positions

        with (
            patch(
                "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account",
                side_effect=exact_account_client,
            ) as get_client,
            patch(
                "app.services.rebalance.rebalance_monitor.get_min_usd_by_currency",
                return_value={"USD": 1.0, "BTC": 1.0, "ETH": 1.0, "USDC": 1.0},
            ),
            patch(
                "app.services.order_validation.validate_order_size",
                return_value=(True, None),
            ),
        ):
            await RebalanceMonitor()._process_account(target, db)

        assert get_client.await_args.args[1] == target.id
        target_client.get_order.assert_awaited_once_with("target-first-leg")
        target_client.sell_for_usd.assert_awaited_once()
        assert same_user_client.mock_calls == []
        assert different_user_client.mock_calls == []

    @pytest.mark.asyncio
    async def test_usd_to_usdc_first_leg_failure_aborts(self):
        """Failure case: if USD→BTC step fails, USDC leg is not attempted."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()
        client = AsyncMock()
        client.buy_with_usd.return_value = {
            "error_response": {"message": "Insufficient funds"}
        }

        account = MagicMock()
        account.name = "Test"

        trade = {
            "from_currency": "USD",
            "to_currency": "USDC",
            "usd_amount": 100.0,
            "product_id": "USDC-USD",
            "side": "BUY",
        }
        prices = {"BTC-USD": 100000.0}

        # Should not raise — failures are logged, not thrown
        await monitor._execute_trade(client, account, trade, prices)

        client.buy_with_usd.assert_called_once()
        client.create_market_order.assert_not_called()  # second leg aborted

    def test_plan_topup_usd_donates_to_usdc(self):
        """Happy path: USD is a valid donor for USDC top-ups (via convert)."""
        from app.services.rebalance.rebalance_monitor import plan_topup_trades

        # Only USD has funds, USDC needs top-up
        free_balances = {"USD": 1000.0, "BTC": 0.0, "ETH": 0.0, "USDC": 0.0}
        min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 100.0}
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_topup_trades(free_balances, min_balances, prices)

        assert len(trades) == 1
        assert trades[0]["from_currency"] == "USD"
        assert trades[0]["to_currency"] == "USDC"
        assert trades[0]["usd_amount"] == pytest.approx(100.0, rel=0.01)

    def test_plan_trades_usd_usdc_pair_included(self):
        """Happy path: plan_trades generates USD→USDC when USDC is underweight."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        # USD is 100% of portfolio, target is 50% USD / 50% USDC
        free_balances = {"USD": 1000.0, "BTC": 0.0, "ETH": 0.0, "USDC": 0.0}
        targets = {
            "usd_pct": 50.0, "btc_pct": 0.0,
            "eth_pct": 0.0, "usdc_pct": 50.0,
        }
        prices = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}

        trades = plan_trades(free_balances, targets, prices)

        assert len(trades) >= 1
        usd_to_usdc = [
            t for t in trades
            if t["from_currency"] == "USD" and t["to_currency"] == "USDC"
        ]
        assert len(usd_to_usdc) == 1
        assert usd_to_usdc[0]["usd_amount"] == pytest.approx(500.0, abs=50)


# ---------------------------------------------------------------------------
# Paper trading convert
# ---------------------------------------------------------------------------


class TestPaperConvert:
    """Tests for paper trading USD↔USDC conversion."""

    @pytest.mark.asyncio
    async def test_paper_convert_usd_to_usdc_success(self):
        """Happy path: paper convert moves balances 1:1."""
        import json
        from app.exchange_clients.paper_trading_client import PaperTradingClient

        account = MagicMock()
        account.id = 99
        account.is_paper_trading = True  # paper account: PaperTradingClient
        account.paper_balances = json.dumps({"USD": 500.0, "USDC": 100.0})

        client = PaperTradingClient(account)
        # Mock DB operations — unit test, no real DB
        client._reload_balances = AsyncMock()
        client._save_balances = AsyncMock()

        result = await client.convert_currency("USD", "USDC", 200.0)

        assert result.get("success_response", {}).get("order_id")
        assert client.balances["USD"] == pytest.approx(300.0)
        assert client.balances["USDC"] == pytest.approx(300.0)
        client._save_balances.assert_called_once()

    @pytest.mark.asyncio
    async def test_paper_convert_insufficient_balance_fails(self):
        """Failure case: not enough source currency returns error."""
        import json
        from app.exchange_clients.paper_trading_client import PaperTradingClient

        account = MagicMock()
        account.id = 100
        account.is_paper_trading = True  # paper account: PaperTradingClient
        account.paper_balances = json.dumps({"USD": 50.0, "USDC": 0.0})

        client = PaperTradingClient(account)
        # Mock DB operations — unit test, no real DB
        client._reload_balances = AsyncMock()
        client._save_balances = AsyncMock()

        result = await client.convert_currency("USD", "USDC", 200.0)

        assert "error_response" in result
        assert "Insufficient" in result["error_response"]["message"]
        # Balances unchanged
        assert client.balances["USD"] == pytest.approx(50.0)
        client._save_balances.assert_not_called()


# ---------------------------------------------------------------------------
# Position-held coins must not be sold by the rebalancer
# ---------------------------------------------------------------------------


class TestSumLockedBaseAmounts:
    """sum_locked_base_amounts: per-base-coin totals held in open positions.

    Coins acquired by an open position sit in the spot wallet as spendable
    balance (the exchange holds nothing on filled coins), so they must be
    excluded from rebalanceable funds. Every position counts toward its base
    coin here (and toward its QUOTE currency via total_quote_spent elsewhere).
    """

    def test_sums_per_base_currency_across_positions(self):
        """User's examples: BTC-USD, BTC-ETH, ETH-USDC.

        BTC bought via BTC-USD and BTC-ETH both lock BTC; ETH-USDC locks ETH.
        """
        from app.services.rebalance.rebalance_monitor import sum_locked_base_amounts

        positions = [
            _pos("BTC-USD", base=0.4),
            _pos("BTC-ETH", base=0.1),
            _pos("ETH-USDC", base=2.0),
        ]
        locked = sum_locked_base_amounts(positions)
        assert locked == {"BTC": pytest.approx(0.5), "ETH": pytest.approx(2.0)}

    def test_ignores_zero_and_none_base(self):
        """Edge: zero / None / missing product_id contribute nothing."""
        from app.services.rebalance.rebalance_monitor import sum_locked_base_amounts

        positions = [
            _pos("BTC-USD", base=0.0),
            _pos("ETH-USD", base=None),
            _pos("", base=1.0),
            _pos("SOL-USDC", base=3.0),
        ]
        locked = sum_locked_base_amounts(positions)
        assert locked == {"SOL": pytest.approx(3.0)}

    def test_empty_positions_returns_empty(self):
        """Edge: no positions -> nothing locked."""
        from app.services.rebalance.rebalance_monitor import sum_locked_base_amounts

        assert sum_locked_base_amounts([]) == {}

    def test_adjustment_protects_each_quote_market_base(self):
        """The free-balance adjustment (as _process_account applies it) subtracts
        each position's base coin while leaving coins with no position untouched."""
        from app.services.rebalance.rebalance_monitor import sum_locked_base_amounts

        free = {"USD": 100.0, "BTC": 1.0, "ETH": 5.0, "USDC": 0.0}
        locked = sum_locked_base_amounts([
            _pos("BTC-USD", base=0.4),
            _pos("BTC-ETH", base=0.1),
            _pos("ETH-USDC", base=2.0),
        ])
        adjusted = {
            c: max(0.0, free[c] - locked.get(c, 0.0)) for c in free
        }
        assert adjusted["BTC"] == pytest.approx(0.5)   # 1.0 - 0.5 locked
        assert adjusted["ETH"] == pytest.approx(3.0)   # 5.0 - 2.0 locked
        assert adjusted["USD"] == pytest.approx(100.0)  # no BTC/ETH base here
        assert adjusted["USDC"] == pytest.approx(0.0)


class TestRebalancerProtectsPositionCoins:
    """The rebalancer must never sell coins held inside open bot positions.

    Scenario: a USD bot bought BTC on BTC-USD; that BTC is in the spot wallet so
    get_btc_balance() returns it. With a ~100%-USD target, the pre-fix rebalancer
    sold the bot's BTC. After the fix only genuinely-free BTC is sellable.
    """

    def _account(self):
        account = MagicMock()
        account.id = 77
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "USD-target account"
        account.rebalance_enabled = True
        account.rebalance_target_usd_pct = 100.0
        account.rebalance_target_btc_pct = 0.0
        account.rebalance_target_eth_pct = 0.0
        account.rebalance_target_usdc_pct = 0.0
        account.rebalance_drift_threshold_pct = 5.0
        account.rebalance_drift_over_pct = None  # legacy: use the threshold
        account.rebalance_drift_under_pct = None
        account.rebalance_min_trade_pct = 1.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.dust_sweep_enabled = False
        account.dust_sweep_threshold_usd = 5.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_last_sweep_at = None
        return account

    def _client(self, btc_wallet):
        BTC_PRICE = 100_000.0
        client = AsyncMock()
        client.get_usd_balance = AsyncMock(return_value=10.0)
        client.get_btc_balance = AsyncMock(return_value=btc_wallet)
        client.get_eth_balance = AsyncMock(return_value=0.0)
        client.get_usdc_balance = AsyncMock(return_value=0.0)
        client.get_current_price = AsyncMock(
            side_effect=lambda p: {
                "BTC-USD": BTC_PRICE, "ETH-USD": 1800.0, "USDC-USD": 1.0
            }.get(p, 0.0)
        )
        client.sell_for_usd = AsyncMock(
            return_value={"success_response": {"order_id": "sell-1"}}
        )
        client.buy_with_usd = AsyncMock(
            return_value={"success_response": {"order_id": "buy-1"}}
        )
        client.create_market_order = AsyncMock(
            return_value={"success_response": {"order_id": "mkt-1"}}
        )
        return client

    def _db(self, positions):
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = positions
        db = AsyncMock()
        db.execute = AsyncMock(return_value=mock_result)
        return db

    @pytest.mark.asyncio
    async def test_position_held_btc_not_sold_toward_usd_target(self):
        """Regression: 1.0 BTC in wallet but 0.9 locked in an open BTC-USD
        position; target 100% USD. Only the 0.1 free BTC may be sold."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()
        account = self._account()
        client = self._client(btc_wallet=1.0)
        # 0.9 BTC locked in an open BTC-USD position (cost $90k)
        db = self._db([_pos("BTC-USD", base=0.9, quote_spent=90_000.0)])

        with patch(
            "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account",
            return_value=client,
        ):
            await monitor._process_account(account, db)

        # Sum BTC sold across every sell path. Must be <= the 0.1 free BTC,
        # never the 0.9 in the open position.
        btc_sold = 0.0
        for call in client.sell_for_usd.call_args_list:
            args, kwargs = call[0], call[1]
            btc_sold += float(kwargs.get("base_amount", args[0] if args else 0.0))
        assert btc_sold <= 0.1 + 1e-6, (
            f"Rebalancer sold {btc_sold} BTC — must not exceed the 0.1 free BTC "
            "(the 0.9 BTC in the open position must be protected)"
        )

    @pytest.mark.asyncio
    async def test_fully_committed_btc_not_sold_and_no_error(self):
        """Edge: all 0.9 wallet BTC is locked in a position -> nothing free to
        sell; the cycle completes without error and sells no BTC."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        monitor = RebalanceMonitor()
        account = self._account()
        client = self._client(btc_wallet=0.9)
        db = self._db([_pos("BTC-USD", base=0.9, quote_spent=90_000.0)])

        with patch(
            "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account",
            return_value=client,
        ):
            await monitor._process_account(account, db)

        client.sell_for_usd.assert_not_called()


class TestPriceDustCoins:
    """RebalanceMonitor._price_dust_coins — bounded-concurrent dust pricing."""

    async def test_happy_populates_prices(self):
        """Each priceable coin gets a {coin}-USD entry from the client."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        client = MagicMock()
        client.get_current_price = AsyncMock(side_effect=lambda pid: {
            "ADA-USD": 0.5, "DOGE-USD": 0.1,
        }[pid])

        prices = {}
        await RebalanceMonitor()._price_dust_coins(client, ["ADA", "DOGE"], prices)
        assert prices == {"ADA-USD": 0.5, "DOGE-USD": 0.1}

    async def test_failure_skips_unpriceable_coin(self):
        """A coin whose price lookup raises is skipped; others still land."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        async def _price(pid):
            if pid == "BADCOIN-USD":
                raise ValueError("no market")
            return 2.0

        client = MagicMock()
        client.get_current_price = AsyncMock(side_effect=_price)

        prices = {}
        await RebalanceMonitor()._price_dust_coins(client, ["GOOD", "BADCOIN"], prices)
        assert prices == {"GOOD-USD": 2.0}

    async def test_empty_makes_no_calls(self):
        """Edge: no coins -> no API calls, prices untouched."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        client = MagicMock()
        client.get_current_price = AsyncMock()

        prices = {"BTC-USD": 1.0}
        await RebalanceMonitor()._price_dust_coins(client, [], prices)
        client.get_current_price.assert_not_called()
        assert prices == {"BTC-USD": 1.0}

    async def test_concurrency_is_bounded(self):
        """Concurrency never exceeds DUST_PRICE_CONCURRENCY even with many coins."""
        import asyncio
        from app.services.rebalance import rebalance_monitor as rm

        active = 0
        max_active = 0

        async def _price(pid):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.005)
            active -= 1
            return 1.0

        client = MagicMock()
        client.get_current_price = AsyncMock(side_effect=_price)

        coins = [f"C{i}" for i in range(rm.DUST_PRICE_CONCURRENCY * 3)]
        prices = {}
        await rm.RebalanceMonitor()._price_dust_coins(client, coins, prices)
        assert len(prices) == len(coins)
        assert max_active <= rm.DUST_PRICE_CONCURRENCY


class TestGetMinUsdByCurrency:
    """get_min_usd_by_currency() — real per-product minimums, floored."""

    @pytest.mark.asyncio
    async def test_floors_at_exchange_min(self):
        """A sub-floor exchange quote_min_size is raised to EXCHANGE_MIN_USD."""
        from app.services.rebalance.rebalance_monitor import get_min_usd_by_currency, EXCHANGE_MIN_USD

        tiny = {"quote_min_size": "0.00000001", "base_min_size": "0.00000001",
                "quote_currency": "USD", "base_currency": "BTC"}
        with patch("app.services.order_validation.get_product_minimums", AsyncMock(return_value=tiny)):
            mins = await get_min_usd_by_currency(AsyncMock())
        assert mins["BTC"] == EXCHANGE_MIN_USD
        assert mins["USD"] == EXCHANGE_MIN_USD

    @pytest.mark.asyncio
    async def test_uses_higher_real_min_when_present(self):
        """A genuinely higher per-product minimum is respected over the floor."""
        from app.services.rebalance.rebalance_monitor import get_min_usd_by_currency

        big = {"quote_min_size": "3.00", "base_min_size": "0.001",
               "quote_currency": "USD", "base_currency": "BTC"}
        with patch("app.services.order_validation.get_product_minimums", AsyncMock(return_value=big)):
            mins = await get_min_usd_by_currency(AsyncMock())
        assert mins["BTC"] == 3.0

    @pytest.mark.asyncio
    async def test_client_error_falls_back_to_floor(self):
        """A lookup failure leaves that currency at the safety floor, not crashing."""
        from app.services.rebalance.rebalance_monitor import get_min_usd_by_currency, EXCHANGE_MIN_USD

        with patch("app.services.order_validation.get_product_minimums",
                   AsyncMock(side_effect=RuntimeError("boom"))):
            mins = await get_min_usd_by_currency(AsyncMock())
        assert mins["BTC"] == EXCHANGE_MIN_USD


class TestPlanTradesRealMinimums:
    """plan_trades honors per-currency real minimums (the small-holding fix)."""

    # The reported scenario: ~$51 portfolio, target 100% USD, small BTC/USDC.
    PRICES = {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}
    TARGETS = {"usd_pct": 100.0, "btc_pct": 0.0, "eth_pct": 0.0, "usdc_pct": 0.0}
    # $40.35 USD + $6.35 BTC + $4.30 USDC = $51.00
    BALANCES = {"USD": 40.35, "BTC": 6.35 / 100000.0, "ETH": 0.0, "USDC": 4.30}

    def test_sells_small_holding_above_real_min(self):
        """$6.35 BTC and $4.30 USDC sell when the real min is ~$1 (2% churn ≈ $1.02)."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        trades = plan_trades(
            self.BALANCES, self.TARGETS, self.PRICES,
            min_trade_pct=2.0,
            min_usd_by_currency={"USD": 1.0, "BTC": 1.0, "ETH": 1.0, "USDC": 1.0},
        )
        sold = {t["from_currency"] for t in trades}
        assert "BTC" in sold
        assert "USDC" in sold

    def test_skips_holding_below_real_min(self):
        """If the exchange genuinely required $10 for BTC, the $6.35 would be skipped."""
        from app.services.rebalance.rebalance_monitor import plan_trades

        trades = plan_trades(
            self.BALANCES, self.TARGETS, self.PRICES,
            min_trade_pct=2.0,
            min_usd_by_currency={"USD": 1.0, "BTC": 10.0, "ETH": 1.0, "USDC": 1.0},
        )
        sold = {t["from_currency"] for t in trades}
        assert "BTC" not in sold   # $6.35 < $10 real min
        assert "USDC" in sold      # $4.30 > $1 real min still sells


class TestDustSweepFloor:
    """Dust sweep floors at the exchange minimum (sweeps everything sellable)."""

    TARGETS = {"usd_pct": 100.0, "btc_pct": 0.0, "eth_pct": 0.0, "usdc_pct": 0.0}

    def test_sweeps_coin_above_exchange_minimum(self):
        """A $2 free coin — left behind by the old $5 threshold — now sweeps."""
        from app.services.rebalance.rebalance_monitor import plan_dust_sweeps

        sweeps = plan_dust_sweeps(
            {"USD": 100.0, "ADA": 4.0}, self.TARGETS,   # ADA $2 at $0.50
            {"ADA-USD": 0.50}, {"ADA-USD"}, threshold_usd=1.0,
        )
        assert any(s["coin"] == "ADA" for s in sweeps)

    def test_skips_coin_below_exchange_minimum(self):
        """A coin worth under the floor isn't swept (can't place the order)."""
        from app.services.rebalance.rebalance_monitor import plan_dust_sweeps

        sweeps = plan_dust_sweeps(
            {"USD": 100.0, "ADA": 1.0}, self.TARGETS,   # ADA $0.50
            {"ADA-USD": 0.50}, {"ADA-USD"}, threshold_usd=1.0,
        )
        assert not any(s["coin"] == "ADA" for s in sweeps)


class TestDustSweepRespectsReserves:
    """The dust sweep must not liquidate minimum-balance reserves."""

    @pytest.mark.asyncio
    async def test_reserved_usdt_not_swept_but_free_dust_is(self):
        """A fully-reserved USDT balance is left untouched; an unreserved altcoin
        still gets swept."""
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Test"
        account.is_paper_trading = False
        account.dust_sweep_enabled = True
        account.dust_sweep_threshold_usd = 0.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 20.0      # reserve all 20 USDT
        account.dust_last_sweep_at = None
        account.rebalance_target_usd_pct = 100.0
        account.rebalance_target_btc_pct = 0.0
        account.rebalance_target_eth_pct = 0.0
        account.rebalance_target_usdc_pct = 0.0

        client = AsyncMock()
        client.get_accounts.return_value = [
            {"currency": "USD", "available_balance": {"value": "5000"}},
            {"currency": "USDT", "available_balance": {"value": "20"}},   # all reserved
            {"currency": "GRT", "available_balance": {"value": "100"}},   # $15 free dust
        ]
        client.get_current_price.return_value = "0.15"
        client.list_products.return_value = [
            {"product_id": "GRT-USD"}, {"product_id": "USDT-USD"},
        ]
        client.create_market_order.return_value = {"success_response": {"order_id": "x"}}

        db = AsyncMock()
        with patch(
            "app.services.rebalance.rebalance_monitor.get_position_locked_amounts",
            return_value={},
        ):
            results = await RebalanceMonitor()._sweep_dust(
                client, account, db,
                prices={"USDT-USD": 1.0, "BTC-USD": 100000.0,
                        "ETH-USD": 2500.0, "USDC-USD": 1.0},
                free_balances={"USD": 5000.0},
            )

        swept = {r["coin"] for r in results}
        assert "USDT" not in swept   # fully reserved → protected
        assert "GRT" in swept        # free dust → swept


class TestDustSweepRespectsOpenPositions:
    """Regression guard: the dust sweep must NEVER liquidate coins a bot is
    actively holding in an open position. This is the exact failure that left
    positions unable to sell (INSUFFICIENT_FUND): the wallet 'free' balance
    includes a position's filled coins, and an unguarded sweep would sell them
    out from under the bot. Non-masking — it asserts the specific coin is NOT in
    the executed sweep set, and that a genuine surplus IS still swept.
    """

    @pytest.mark.asyncio
    async def test_fully_held_position_coin_not_swept(self):
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Test"
        account.is_paper_trading = False
        account.dust_sweep_enabled = True
        account.dust_sweep_threshold_usd = 0.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_last_sweep_at = None
        account.rebalance_target_usd_pct = 100.0
        account.rebalance_target_btc_pct = 0.0
        account.rebalance_target_eth_pct = 0.0
        account.rebalance_target_usdc_pct = 0.0

        client = AsyncMock()
        # Wallet shows 865 FOX free — but it's all held by an open FOX position.
        client.get_accounts.return_value = [
            {"currency": "USD", "available_balance": {"value": "5000"}},
            {"currency": "FOX", "available_balance": {"value": "865.8"}},
        ]
        client.get_current_price.return_value = "0.05"
        client.list_products.return_value = [{"product_id": "FOX-USD"}]
        client.create_market_order.return_value = {"success_response": {"order_id": "x"}}

        db = AsyncMock()
        with patch(
            "app.services.rebalance.rebalance_monitor.get_position_locked_amounts",
            return_value={"FOX": 865.8},   # the open position holds all of it
        ):
            results = await RebalanceMonitor()._sweep_dust(
                client, account, db,
                prices={"FOX-USD": 0.05, "BTC-USD": 100000.0,
                        "ETH-USD": 2500.0, "USDC-USD": 1.0},
                free_balances={"USD": 5000.0},
            )

        assert "FOX" not in {r["coin"] for r in results}
        # And prove it non-maskingly: no FOX sell order was ever placed.
        for call in client.create_market_order.call_args_list:
            assert "FOX" not in str(call)

    @pytest.mark.asyncio
    async def test_only_surplus_above_position_is_swept(self):
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Test"
        account.is_paper_trading = False
        account.dust_sweep_enabled = True
        account.dust_sweep_threshold_usd = 0.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_last_sweep_at = None
        account.rebalance_target_usd_pct = 100.0
        account.rebalance_target_btc_pct = 0.0
        account.rebalance_target_eth_pct = 0.0
        account.rebalance_target_usdc_pct = 0.0

        client = AsyncMock()
        # Wallet has 1000 GRT; position holds 900; 100 GRT (~$15) is genuine surplus.
        client.get_accounts.return_value = [
            {"currency": "USD", "available_balance": {"value": "5000"}},
            {"currency": "GRT", "available_balance": {"value": "1000"}},
        ]
        client.get_current_price.return_value = "0.15"
        client.list_products.return_value = [{"product_id": "GRT-USD"}]
        client.create_market_order.return_value = {"success_response": {"order_id": "x"}}

        db = AsyncMock()
        with patch(
            "app.services.rebalance.rebalance_monitor.get_position_locked_amounts",
            return_value={"GRT": 900.0},
        ):
            results = await RebalanceMonitor()._sweep_dust(
                client, account, db,
                prices={"GRT-USD": 0.15, "BTC-USD": 100000.0,
                        "ETH-USD": 2500.0, "USDC-USD": 1.0},
                free_balances={"USD": 5000.0},
            )

        grt = [r for r in results if r["coin"] == "GRT"]
        assert grt, "the 100-GRT surplus above the position should still sweep"
        # Never sweeps more than the unlocked surplus (100 GRT, minus haircut).
        assert grt[0]["amount"] <= 100.0


class TestRebalancerRespectsOpenPositions:
    """Regression guard (v2.168.12): the MAIN rebalancer — not just the dust
    sweep — must leave coins held in open positions alone. A position's filled
    coins settle into the spot wallet as spendable balance, so an unguarded
    rebalancer with an off-target allocation would sell them out from under the
    bot. Non-masking: it drives a heavy drift that WOULD sell the BTC if it were
    treated as free, and asserts no BTC-selling order is ever placed.
    """

    @pytest.mark.asyncio
    async def test_position_held_btc_not_sold_under_drift(self):
        from app.services.rebalance.rebalance_monitor import RebalanceMonitor

        account = MagicMock()
        account.id = 1
        account.is_paper_trading = False  # live account: the monitor reads the exchange client
        account.name = "Test"
        account.rebalance_enabled = True
        # Target 100% USDC while the wallet's only non-USD asset (BTC) is fully
        # locked in an open position — maximal pressure to liquidate it.
        account.rebalance_target_usd_pct = 0.0
        account.rebalance_target_btc_pct = 0.0
        account.rebalance_target_eth_pct = 0.0
        account.rebalance_target_usdc_pct = 100.0
        account.rebalance_drift_threshold_pct = 5.0
        account.rebalance_drift_over_pct = None  # legacy: use the threshold
        account.rebalance_drift_under_pct = None
        account.rebalance_min_trade_pct = 1.0
        account.min_balance_usd = 0.0
        account.min_balance_btc = 0.0
        account.min_balance_eth = 0.0
        account.min_balance_usdc = 0.0
        account.min_balance_usdt = 0.0
        account.dust_sweep_enabled = False
        account.dust_sweep_threshold_usd = 5.0
        account.dust_last_sweep_at = None

        position = MagicMock()
        position.product_id = "BTC-USD"
        position.total_base_acquired = 0.1        # all 0.1 BTC in the wallet
        position.total_quote_spent = 10000.0
        position.status = "open"
        position.account_id = 1

        pos_result = MagicMock()
        pos_result.scalars.return_value.all.return_value = [position]
        db = AsyncMock()
        db.execute = AsyncMock(return_value=pos_result)

        client = AsyncMock()
        client.get_usd_balance = AsyncMock(return_value=0.0)
        client.get_btc_balance = AsyncMock(return_value=0.1)   # held by the position
        client.get_eth_balance = AsyncMock(return_value=0.0)
        client.get_usdc_balance = AsyncMock(return_value=0.0)
        client.get_current_price = AsyncMock(
            side_effect=lambda p: {"BTC-USD": 100000.0, "ETH-USD": 2500.0, "USDC-USD": 1.0}.get(p, 0.0)
        )
        client.sell_for_usd = AsyncMock(return_value={"success_response": {"order_id": "x"}})
        client.create_market_order = AsyncMock(return_value={"success_response": {"order_id": "x"}})
        client.buy_with_usd = AsyncMock(return_value={"success_response": {"order_id": "x"}})

        # Spy on the PLANNED trades, not the downstream exchange calls — a doomed
        # order can fail at validation before reaching sell_for_usd, which would
        # mask the bug. We assert the rebalancer never even PLANS to sell BTC.
        planned = []

        async def _spy_execute_trade(self_, _client, _account, trade, _prices):
            planned.append(trade)

        with patch(
            "app.services.rebalance.rebalance_monitor.get_exchange_client_for_account",
            return_value=client,
        ), patch.object(
            RebalanceMonitor, "_execute_trade", _spy_execute_trade,
        ):
            await RebalanceMonitor()._process_account(account, db)

        btc_sells = [t for t in planned if t.get("from_currency") == "BTC"]
        assert not btc_sells, (
            f"rebalancer planned to sell position-held BTC: {btc_sells}"
        )
