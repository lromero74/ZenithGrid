import pytest
"""One rebalance measure: the monitor's drift basis and the status screen must agree.

Paper account shaped like prod acct 3: BTC and USDC free, altcoins folded into
quote buckets at market value (see _compute_paper_balances), reserves set.
"""

from unittest.mock import MagicMock

from app.services.rebalance.rebalance_basis import compute_allocation, drift_allocation
from app.services.rebalance.rebalance_service import build_rebalance_response
pytestmark = pytest.mark.usefixtures("offline_public_api")


def _account(**overrides):
    account = MagicMock()
    account.id = 3
    account.rebalance_target_usd_pct = 34.0
    account.rebalance_target_btc_pct = 33.0
    account.rebalance_target_eth_pct = 33.0
    account.rebalance_target_usdc_pct = 0.0
    account.rebalance_target_usdt_pct = 0.0
    account.rebalance_enabled = True
    account.min_balance_usd = 0.0
    account.min_balance_btc = 0.0
    account.min_balance_eth = 0.0
    account.min_balance_usdc = 0.0
    account.min_balance_usdt = 0.0
    for key, value in overrides.items():
        setattr(account, key, value)
    return account


PRICES = {"BTC-USD": 60_000.0, "ETH-USD": 1_800.0, "USDC-USD": 1.0, "USDT-USD": 1.0}


def test_drift_basis_equals_status_screen_with_altcoins_folded():
    # Folded balances as _compute_paper_balances returns them: altcoin market value
    # already added into the quote buckets.
    folded = {"USD": 4.94, "BTC": 0.0046, "ETH": 0.0138, "USDC": 204.405}
    account = _account()
    status = build_rebalance_response(account, folded, PRICES, compute_allocation(folded, PRICES))
    drift = drift_allocation(account, folded, PRICES)
    for key in ("current_usd_pct", "current_btc_pct", "current_eth_pct", "current_usdc_pct", "current_usdt_pct"):
        assert drift[key] == status[key], key


def test_drift_basis_applies_reserves_exactly_like_the_status_screen():
    folded = {"USD": 500.0, "BTC": 0.01, "ETH": 0.5, "USDC": 100.0}
    account = _account(min_balance_usd=50.0, min_balance_btc=0.001, min_balance_usdc=10.0)
    status = build_rebalance_response(account, folded, PRICES, compute_allocation(folded, PRICES))
    drift = drift_allocation(account, folded, PRICES)
    assert drift["reserve_value_usd"] == status["reserve_value_usd"]
    assert drift["deployable_value_usd"] == status["deployable_value_usd"]
    for key in ("current_usd_pct", "current_btc_pct", "current_eth_pct", "current_usdc_pct"):
        assert drift[key] == status[key], key


def test_drift_basis_is_zero_when_no_value():
    account = _account()
    drift = drift_allocation(account, {}, PRICES)
    assert drift["current_btc_pct"] == 0.0
    assert drift["deployable_value_usd"] == 0.0


def test_monitor_aggregate_is_the_status_screen_basis():
    """The monitor's agg_current (usd_pct/btc_pct/eth_pct/usdc_pct) must be the same
    numbers the status screen shows for the same balances and reserves."""
    from app.services.rebalance.rebalance_basis import aggregate_from_drift

    folded = {"USD": 4.94, "BTC": 0.0046, "ETH": 0.0138, "USDC": 204.405}
    account = _account(min_balance_usd=2.0)
    status = build_rebalance_response(account, folded, PRICES, compute_allocation(folded, PRICES))
    agg = aggregate_from_drift(drift_allocation(account, folded, PRICES))
    assert agg["usd_pct"] == status["current_usd_pct"]
    assert agg["btc_pct"] == status["current_btc_pct"]
    assert agg["eth_pct"] == status["current_eth_pct"]
    assert agg["usdc_pct"] == status["current_usdc_pct"]
    assert agg["total_value_usd"] == status["total_value_usd"]


def test_acct3_like_monitor_path_matches_status_and_sizes_from_shared_basis():
    """End-to-end (balances -> monitor drift -> plan_trades) on an acct-3-shaped paper account:
    BTC + USDC free, an altcoin (DOGE) held by an open USDC position at market value != cost."""
    import asyncio
    import json
    from unittest.mock import AsyncMock, patch

    from app.services.rebalance.rebalance_monitor import RebalanceMonitor, drift_views
    from app.services.rebalance.rebalance_planning import plan_trades

    prices = {"BTC-USD": 59_961.0, "ETH-USD": 1_800.0, "USDC-USD": 1.0, "USDT-USD": 1.0}
    account = _account(
        id=3, is_paper_trading=True,
        rebalance_target_usd_pct=0.0, rebalance_target_btc_pct=30.0,
        rebalance_target_eth_pct=0.0, rebalance_target_usdc_pct=70.0,
        rebalance_drift_threshold_pct=5.0, rebalance_min_trade_pct=1.0,
        paper_balances=json.dumps({"USD": 4.94, "BTC": 0.0046, "ETH": 0.0, "USDC": 204.405, "DOGE": 500.0}),
    )
    position = MagicMock()
    position.product_id = "DOGE-USDC"
    position.total_base_acquired = 500.0   # held by the position, market 0.20 vs cost 80
    position.total_quote_spent = 80.0
    db = AsyncMock()
    listing = [{"product_id": "DOGE-USDC", "price": "0.2"}, {"product_id": "BTC-USDC", "price": "59961"}]

    async def run():
        with patch("app.services.rebalance.rebalance_basis._get_open_positions",
                   AsyncMock(return_value=[position])), \
             patch("app.coinbase_api.public_market_data.list_products", AsyncMock(return_value=listing)):
            shared = await RebalanceMonitor()._drift_balances(db, account, None, prices)
        return shared

    shared = asyncio.run(run())
    min_balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 0.0}
    agg_current, aggregate = drift_views(account, shared, min_balances, prices)

    # (a) monitor drift == the status screen's current percentages for the same inputs
    status = build_rebalance_response(account, shared, prices, compute_allocation(shared, prices))
    assert agg_current["usd_pct"] == status["current_usd_pct"]
    assert agg_current["btc_pct"] == status["current_btc_pct"]
    assert agg_current["usdc_pct"] == status["current_usdc_pct"]
    assert agg_current["total_value_usd"] == status["total_value_usd"]

    # (b) the trade is sized from the shared basis: BTC is overweight (~47% vs 30%), so SELL
    # roughly (47%-30%) of the market-value total, not the cost-basis figure.
    rebalanceable = {"USD": 4.94, "BTC": 0.0046, "ETH": 0.0, "USDC": 204.405}  # sell cap
    trades = plan_trades(rebalanceable, {"usd_pct": 0.0, "btc_pct": 30.0, "eth_pct": 0.0, "usdc_pct": 70.0},
                         prices, min_trade_pct=1.0, aggregate=aggregate)
    btc_sells = [t for t in trades if t["product_id"].startswith("BTC-") and t["side"] == "SELL"]
    assert btc_sells, trades
    total = agg_current["total_value_usd"]
    expected_usd = (agg_current["btc_pct"] - 30.0) / 100.0 * total
    sold_usd = sum(t.get("usd_amount", t.get("notional_usd", 0.0)) for t in btc_sells)
    assert abs(sold_usd - expected_usd) <= 0.1 * expected_usd, (sold_usd, expected_usd)


def test_live_branch_accepts_the_monitor_exchange_client():
    """Live accounts: _drift_balances must work with the monitor's exchange client (the same
    get_*_balance / get_current_price surface the monitor already uses for free balances)."""
    import asyncio
    from unittest.mock import AsyncMock, patch

    from app.services.rebalance.rebalance_monitor import RebalanceMonitor

    account = _account(id=1, is_paper_trading=False)
    client = AsyncMock()
    client.get_usd_balance = AsyncMock(return_value=50.0)
    client.get_btc_balance = AsyncMock(return_value=0.005)
    client.get_eth_balance = AsyncMock(return_value=0.0)
    client.get_usdc_balance = AsyncMock(return_value=200.0)
    client.get_usdt_balance = AsyncMock(return_value=0.0)
    db = AsyncMock()

    async def run():
        with patch("app.services.rebalance.rebalance_basis._get_open_positions", AsyncMock(return_value=[])):
            return await RebalanceMonitor()._drift_balances(db, account, client, PRICES)

    balances = asyncio.run(run())
    assert balances["USD"] == 50.0
    assert balances["BTC"] == 0.005
    assert balances["USDC"] == 200.0
