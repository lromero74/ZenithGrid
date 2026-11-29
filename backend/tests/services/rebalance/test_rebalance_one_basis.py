"""One rebalance measure: the monitor's drift basis and the status screen must agree.

Paper account shaped like prod acct 3: BTC and USDC free, altcoins folded into
quote buckets at market value (see _compute_paper_balances), reserves set.
"""

from unittest.mock import MagicMock

from app.services.rebalance.rebalance_basis import compute_allocation, drift_allocation
from app.services.rebalance.rebalance_service import build_rebalance_response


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
