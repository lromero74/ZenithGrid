"""Rebalance drift basis: ONE calculation shared by the status screen and the monitor.

Low-level module (utilities -> services -> routers). Imports only planning helpers,
models and SQLAlchemy. Used by rebalance_service (status route) and rebalance_monitor.
Do not import services, exchange clients or the monitor here.
"""

import asyncio
import json
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Account
from app.models.trading_activity import Position
from app.services.rebalance.rebalance_planning import sum_locked_base_amounts

logger = logging.getLogger(__name__)


def compute_allocation(
    balances: dict, prices: dict, total_override: float | None = None,
) -> dict:
    """Compute USD-denominated allocation percentages from balances and prices.

    total_override: if provided, use this as the total instead of summing the
    four standard currencies. Used when the account holds altcoins that are
    priced separately.
    """
    usd_value = balances.get("USD", 0.0)
    btc_value = balances.get("BTC", 0.0) * prices.get("BTC-USD", 0.0)
    eth_value = balances.get("ETH", 0.0) * prices.get("ETH-USD", 0.0)
    usdc_value = balances.get("USDC", 0.0) * prices.get("USDC-USD", 1.0)
    usdt_value = balances.get("USDT", 0.0) * prices.get("USDT-USD", 1.0)
    total = total_override if total_override is not None else (
        usd_value + btc_value + eth_value + usdc_value + usdt_value
    )

    if total > 0:
        usd_pct = round(usd_value / total * 100, 2)
        btc_pct = round(btc_value / total * 100, 2)
        eth_pct = round(eth_value / total * 100, 2)
        usdc_pct = round(usdc_value / total * 100, 2)
        usdt_pct = round(usdt_value / total * 100, 2)
    else:
        usd_pct = btc_pct = eth_pct = usdc_pct = usdt_pct = 0.0

    return {
        "current_usd_pct": usd_pct,
        "current_btc_pct": btc_pct,
        "current_eth_pct": eth_pct,
        "current_usdc_pct": usdc_pct,
        "current_usdt_pct": usdt_pct,
        "total_value_usd": round(total, 2),
    }


async def _get_open_positions(db: AsyncSession, account_id: int) -> list:
    """Fetch open long positions for an account."""
    result = await db.execute(
        select(Position).where(
            Position.account_id == account_id,
            Position.status == "open",
            Position.direction == "long",
        )
    )
    return result.scalars().all()


async def _compute_paper_balances(
    account: Account, db: AsyncSession, prices: dict,
) -> dict:
    """Compute folded balances for a paper trading account.

    Folds altcoin free balances into their quote-currency bucket (USD, BTC, ETH,
    USDC) based on which pair the altcoin has an open position in.
    """
    from app.coinbase_api import public_market_data

    balances = json.loads(account.paper_balances) if account.paper_balances else {}

    # Build coin → quote-currency map from open positions and sum base amounts
    # held in each quote market.  Coins acquired by a position still sit in
    # paper_balances under their base currency; they must be moved from that
    # bucket into the deal's quote-currency bucket, otherwise the same value is
    # counted twice (once as ETH/BTC/etc and again as USDC/ETH/etc).
    open_positions = await _get_open_positions(db, account.id)
    await db.commit()
    coin_quote: dict = {}
    locked_base = sum_locked_base_amounts(open_positions)
    for pos in open_positions:
        parts = (pos.product_id or "").split("-")
        if len(parts) == 2:
            base, quote = parts
            coin_quote[base] = quote  # last open position wins; good enough

    # Subtract position-held base coins from their own buckets first.
    known_currencies = {"USD", "BTC", "ETH", "USDC", "USDT"}
    for base, qty in locked_base.items():
        if base in known_currencies and base in balances:
            balances[base] = max(0.0, balances.get(base, 0.0) - qty)

    # Collect any balance currency that needs to be folded into its quote-currency
    # bucket: non-known altcoins (no bucket of their own) and known base currencies
    # that are currently held by an open position (already subtracted above).
    foldable = [
        (currency, amount, coin_quote.get(currency, "USD"))
        for currency, amount in list(balances.items())
        if amount > 0 and (currency not in known_currencies or currency in locked_base)
    ]

    if not foldable:
        return balances

    # Fetch all prices in bulk (single API call, cached 1hr) — avoids N sequential
    # rate-limited ticker calls which cause timeouts on accounts with many altcoins.
    try:
        all_products = await public_market_data.list_products()
        bulk_prices = {
            p.get("product_id", ""): float(p.get("price") or 0)
            for p in all_products
        }
    except Exception:
        bulk_prices = {}

    primary_rates = [bulk_prices.get(f"{cur}-{quote}", 0.0) for cur, _, quote in foldable]

    # Fallback to USD pair for any that returned 0 with a non-USD quote
    for i, (cur, _amt, quote) in enumerate(foldable):
        if primary_rates[i] == 0.0 and quote != "USD":
            primary_rates[i] = bulk_prices.get(f"{cur}-USD", 0.0)

    # Fold priced altcoins into quote-currency buckets
    for (currency, amount, quote), rate in zip(foldable, primary_rates):
        if rate == 0.0:
            continue
        if quote in ("BTC", "ETH", "USDC"):
            balances[quote] = balances.get(quote, 0.0) + amount * rate
        else:
            balances["USD"] = balances.get("USD", 0.0) + amount * rate

    return balances


async def _compute_live_balances(
    account: Account, db: AsyncSession, coinbase: Any,
) -> tuple[dict, dict]:
    """Compute balances and prices for a live (non-paper) account.

    Returns (balances, prices) where balances include open position market values
    folded into their quote-currency buckets.
    """
    async def _safe_balance(getter, fallback: float = 0.0) -> float:
        try:
            return float(await getter())
        except Exception:
            return fallback

    # Load positions first, then release account/position read transactions
    # before waiting on exchange and public-market APIs.
    open_positions = await _get_open_positions(db, account.id)
    await db.commit()

    # Fetch all balances in parallel and all prices via single bulk API call
    # (bulk list_products is cached 1hr; avoids N sequential rate-limited ticker calls)
    from app.coinbase_api import public_market_data as pmd
    (
        usd_bal, btc_bal, eth_bal, usdc_bal, usdt_bal, all_products,
    ) = await asyncio.gather(
        _safe_balance(coinbase.get_usd_balance),
        _safe_balance(coinbase.get_btc_balance),
        _safe_balance(coinbase.get_eth_balance),
        _safe_balance(coinbase.get_usdc_balance),
        _safe_balance(coinbase.get_usdt_balance),
        pmd.list_products(),
    )

    bulk_prices = {
        p.get("product_id", ""): float(p.get("price") or 0)
        for p in (all_products or [])
    }

    def _bulk_price(product_id: str, fallback: float = 0.0) -> float:
        return bulk_prices.get(product_id, fallback)

    btc_price = _bulk_price("BTC-USD")
    eth_price = _bulk_price("ETH-USD")
    usdc_price = _bulk_price("USDC-USD", fallback=1.0)
    usdt_price = _bulk_price("USDT-USD", fallback=1.0)

    balances = {"USD": usd_bal, "BTC": btc_bal, "ETH": eth_bal, "USDC": usdc_bal, "USDT": usdt_bal}
    prices = {"BTC-USD": btc_price, "ETH-USD": eth_price, "USDC-USD": usdc_price, "USDT-USD": usdt_price}

    # Open-position base coins sit in the spot wallet as spendable balance (the
    # exchange does not hold filled coins).  Subtract them from their base-currency
    # wallet bucket before folding their value into the deal's quote-currency bucket;
    # otherwise the same capital is double-counted in the allocation view.
    positions_by_base = sum_locked_base_amounts(open_positions)
    for base_cur, qty in positions_by_base.items():
        if base_cur in balances:
            balances[base_cur] = max(0.0, balances.get(base_cur, 0.0) - qty)

    # Add open position market values to their quote-currency bucket
    for pos in open_positions:
        pid = pos.product_id or ""
        parts = pid.split("-") if pid else []
        if len(parts) != 2:
            continue
        base_qty = pos.total_base_acquired or 0.0
        if base_qty <= 0:
            continue
        quote_cur = parts[1]
        price_val = _bulk_price(pid, fallback=pos.entry_price or 0.0)
        if quote_cur in balances:
            balances[quote_cur] = balances.get(quote_cur, 0.0) + base_qty * price_val

    return balances, prices


def drift_allocation(account, balances: dict, prices: dict, total_value_usd: float | None = None) -> dict:
    """The ONE drift basis: reserve-subtracted current allocation for an account.

    Used by the status screen (build_rebalance_response) and the rebalance monitor,
    so both report the same percentages. Reserves (min_balance_*) are subtracted
    from the balances exactly as the status screen always did; percentages are of
    the deployable pool.
    """
    _p = prices if isinstance(prices, dict) else {}
    _btc_p = _p.get("BTC-USD", 0.0)
    _eth_p = _p.get("ETH-USD", 0.0)
    _reserve_usd = round(
        (account.min_balance_usd or 0.0)
        + (account.min_balance_btc or 0.0) * _btc_p
        + (account.min_balance_eth or 0.0) * _eth_p
        + (account.min_balance_usdc or 0.0)
        + (account.min_balance_usdt or 0.0),
        2,
    )
    _total = total_value_usd if total_value_usd is not None else compute_allocation(balances, prices)["total_value_usd"]
    _deployable = round(max(0.0, _total - _reserve_usd), 2)
    _deployable_balances = {
        "USD": max(0.0, balances.get("USD", 0.0) - (account.min_balance_usd or 0.0)),
        "BTC": max(0.0, balances.get("BTC", 0.0) - (account.min_balance_btc or 0.0)),
        "ETH": max(0.0, balances.get("ETH", 0.0) - (account.min_balance_eth or 0.0)),
        "USDC": max(0.0, balances.get("USDC", 0.0) - (account.min_balance_usdc or 0.0)),
        "USDT": max(0.0, balances.get("USDT", 0.0) - (account.min_balance_usdt or 0.0)),
    }
    alloc = compute_allocation(_deployable_balances, prices)
    return {
        **alloc,
        "total_value_usd": _total,
        "reserve_value_usd": _reserve_usd,
        "deployable_value_usd": _deployable,
    }


def aggregate_from_drift(drift: dict) -> dict:
    """Map drift_allocation's current_*_pct keys onto the planner's agg_current keys."""
    return {
        "usd_pct": drift["current_usd_pct"],
        "btc_pct": drift["current_btc_pct"],
        "eth_pct": drift["current_eth_pct"],
        "usdc_pct": drift["current_usdc_pct"],
        "total_value_usd": drift["total_value_usd"],
    }
