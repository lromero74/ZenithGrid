"""
Rebalance portfolio allocation service.

Pure business logic for computing portfolio allocation percentages,
reserve values, and deployable pools. Extracted from accounts_router.py.
"""

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.coinbase_api.public_request_health import CALLER_REBALANCE, with_caller
from app.models import Account
from app.services.rebalance.rebalance_basis import (
    _compute_live_balances,
    _compute_paper_balances,
    compute_allocation,
    drift_allocation,
)

logger = logging.getLogger(__name__)


@with_caller(CALLER_REBALANCE)
async def get_public_prices() -> dict:
    """Fetch current prices from public Coinbase API (no auth needed)."""
    from app.coinbase_api import public_market_data
    try:
        all_products = await public_market_data.list_products()
        bulk = {p.get("product_id", ""): float(p.get("price") or 0) for p in all_products}
    except Exception:
        bulk = {}
    stables = {"USDC-USD", "USDT-USD"}
    return {
        pid: bulk.get(pid, 1.0 if pid in stables else 0.0)
        for pid in ("BTC-USD", "ETH-USD", "USDC-USD", "USDT-USD")
    }


def build_rebalance_response(
    account: Account, balances: dict, prices: dict, alloc: dict,
) -> dict:
    """Build the full rebalance status response dict from computed allocation data.

    Handles reserve subtraction, deployable pool, per-currency reserve percentages,
    and target defaults.
    """
    t_usd = account.rebalance_target_usd_pct
    t_btc = account.rebalance_target_btc_pct
    t_eth = account.rebalance_target_eth_pct
    t_usdc = account.rebalance_target_usdc_pct
    t_usdt = account.rebalance_target_usdt_pct

    drift = drift_allocation(account, balances, prices, total_value_usd=alloc.get("total_value_usd", 0.0))
    _reserve_usd = drift["reserve_value_usd"]
    _total = drift["total_value_usd"]
    _deployable = drift["deployable_value_usd"]
    _btc_p = prices.get("BTC-USD", 0.0) if isinstance(prices, dict) else 0.0
    _eth_p = prices.get("ETH-USD", 0.0) if isinstance(prices, dict) else 0.0
    _deploy_alloc = drift

    # Per-currency reserve as % of total portfolio (for chart display).
    def _pct_of_total(usd_val: float) -> float:
        return round(usd_val / _total * 100, 2) if _total > 0 else 0.0

    _reserve_pct_usd = _pct_of_total(
        min(account.min_balance_usd or 0.0, balances.get("USD", 0.0))
    )
    _reserve_pct_btc = _pct_of_total(
        min(account.min_balance_btc or 0.0, balances.get("BTC", 0.0)) * _btc_p
    )
    _reserve_pct_eth = _pct_of_total(
        min(account.min_balance_eth or 0.0, balances.get("ETH", 0.0)) * _eth_p
    )
    _reserve_pct_usdc = _pct_of_total(
        min(account.min_balance_usdc or 0.0, balances.get("USDC", 0.0))
    )
    _reserve_pct_usdt = _pct_of_total(
        min(account.min_balance_usdt or 0.0, balances.get("USDT", 0.0))
    )

    return {
        "account_id": account.id,
        "current_usd_pct": _deploy_alloc["current_usd_pct"],
        "current_btc_pct": _deploy_alloc["current_btc_pct"],
        "current_eth_pct": _deploy_alloc["current_eth_pct"],
        "current_usdc_pct": _deploy_alloc["current_usdc_pct"],
        "current_usdt_pct": _deploy_alloc["current_usdt_pct"],
        "total_value_usd": _total,
        "target_usd_pct": t_usd if t_usd is not None else 34.0,
        "target_btc_pct": t_btc if t_btc is not None else 33.0,
        "target_eth_pct": t_eth if t_eth is not None else 33.0,
        "target_usdc_pct": t_usdc if t_usdc is not None else 0.0,
        "target_usdt_pct": t_usdt if t_usdt is not None else 0.0,
        "rebalance_enabled": bool(account.rebalance_enabled),
        "min_balance_usd": account.min_balance_usd or 0.0,
        "min_balance_btc": account.min_balance_btc or 0.0,
        "min_balance_eth": account.min_balance_eth or 0.0,
        "min_balance_usdc": account.min_balance_usdc or 0.0,
        "min_balance_usdt": account.min_balance_usdt or 0.0,
        "reserve_value_usd": _reserve_usd,
        "deployable_value_usd": _deployable,
        "reserve_usd_pct": _reserve_pct_usd,
        "reserve_btc_pct": _reserve_pct_btc,
        "reserve_eth_pct": _reserve_pct_eth,
        "reserve_usdc_pct": _reserve_pct_usdc,
        "reserve_usdt_pct": _reserve_pct_usdt,
    }


async def compute_rebalance_status(
    db: AsyncSession, account: Account, get_coinbase_fn: Any = None,
    get_prices_fn: Any = None,
) -> dict:
    """Compute full rebalance status for an account.

    Args:
        db: Async database session
        account: The Account model instance
        get_coinbase_fn: Async callable that returns a coinbase client for the account
        get_prices_fn: Async callable that returns public prices dict

    Returns:
        Full rebalance status response dict
    """
    if account.is_paper_trading:
        if get_prices_fn is None:
            get_prices_fn = get_public_prices
        # The router's account lookup already opened a read transaction.
        # Release it before waiting on public market data.
        await db.commit()
        prices = await get_prices_fn()
        balances = await _compute_paper_balances(account, db, prices)
        alloc = compute_allocation(balances, prices)
    else:
        if get_coinbase_fn is None:
            from app.services.exchange_service import get_coinbase_for_account
            get_coinbase_fn = get_coinbase_for_account
        coinbase = await get_coinbase_fn(account)
        balances, prices = await _compute_live_balances(account, db, coinbase)
        alloc = compute_allocation(balances, prices)

    return build_rebalance_response(account, balances, prices, alloc)
