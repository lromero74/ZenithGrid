"""
Shared paper-account valuation helpers.

Keeps paper summary totals and full paper portfolio holdings on the same
batched pricing path so the dashboard and Portfolio page stay in sync
without hammering Coinbase.
"""

import json
import logging
from typing import Any

from app.coinbase_api.public_market_data import (
    bulk_prices_for_products,
    get_btc_usd_price as get_public_btc_usd_price,
)

logger = logging.getLogger(__name__)

_STABLES = {"USD", "USDC", "USDT"}
_DUST_THRESHOLD = 1e-4


def load_paper_balances(account: Any) -> dict[str, float]:
    """Return normalized paper balances for an account-like object."""
    if account.paper_balances:
        raw_balances = json.loads(account.paper_balances)
    else:
        raw_balances = {"BTC": 0.0, "ETH": 0.0, "USD": 0.0, "USDC": 0.0, "USDT": 0.0}

    return {currency: float(amount or 0.0) for currency, amount in raw_balances.items()}


async def _price_altcoins_usd(
    currencies: list[str], btc_usd_price: float
) -> dict[str, float]:
    """Price a list of non-fiat, non-BTC currencies in USD.

    Exactly two bulk_prices_for_products() calls total (USD pairs, then a
    BTC-pair fallback for whatever's missing) regardless of how many
    currencies are being priced — never one network call per currency. This
    replaced a bounded-concurrency-but-still-serial-per-coin path: confirmed
    live on fedora.local at 123s for a demo account with 267 balances.
    """
    if not currencies:
        return {}

    usd_prices = await bulk_prices_for_products([f"{c}-USD" for c in currencies])

    missing = [c for c in currencies if f"{c}-USD" not in usd_prices]
    btc_prices: dict[str, float] = {}
    if missing and btc_usd_price and btc_usd_price > 0:
        btc_prices = await bulk_prices_for_products([f"{c}-BTC" for c in missing])

    price_map: dict[str, float] = {}
    for currency in currencies:
        usd_price = usd_prices.get(f"{currency}-USD")
        if usd_price:
            price_map[currency] = usd_price
            continue
        btc_price = btc_prices.get(f"{currency}-BTC")
        if btc_price and btc_usd_price and btc_usd_price > 0:
            price_map[currency] = btc_price * btc_usd_price
    return price_map


async def build_paper_holdings_and_totals(account: Any) -> dict[str, Any]:
    """Build holdings and totals for a paper account."""
    balances = load_paper_balances(account)
    btc_usd_price = await get_public_btc_usd_price()

    altcoins = [
        currency for currency, amount in balances.items()
        if amount >= _DUST_THRESHOLD and currency != "BTC" and currency not in _STABLES
    ]
    altcoin_usd_prices = await _price_altcoins_usd(altcoins, btc_usd_price)

    holdings = []
    total_usd_value = 0.0
    total_btc_value = 0.0
    for currency, amount in balances.items():
        if amount < _DUST_THRESHOLD:
            continue

        if currency == "BTC":
            current_price_usd = btc_usd_price
            usd_value = amount * btc_usd_price
            btc_value = amount
        elif currency in _STABLES:
            current_price_usd = 1.0
            usd_value = amount
            btc_value = amount / btc_usd_price if btc_usd_price > 0 else 0.0
        else:
            current_price_usd = altcoin_usd_prices.get(currency, 0.0)
            usd_value = amount * current_price_usd
            btc_value = usd_value / btc_usd_price if btc_usd_price > 0 else 0.0

        total_usd_value += usd_value
        total_btc_value += btc_value
        holdings.append({
            "asset": currency,
            "total_balance": amount,
            "available": amount,
            "hold": 0.0,
            "current_price_usd": current_price_usd,
            "usd_value": usd_value,
            "btc_value": btc_value,
            "percentage": 0.0,
        })

    for holding in holdings:
        if total_usd_value > 0:
            holding["percentage"] = (holding["usd_value"] / total_usd_value) * 100

    return {
        "btc_usd_price": btc_usd_price,
        "total_usd_value": total_usd_value,
        "total_btc_value": total_btc_value,
        "holdings": holdings,
        "holdings_count": len(holdings),
    }
