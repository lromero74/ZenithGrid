"""
Shared paper-account valuation helpers.

Keeps paper summary totals and full paper portfolio holdings on the same
batched pricing path so the dashboard and Portfolio page stay in sync
without hammering Coinbase.
"""

import asyncio
import json
import logging
from typing import Any

from app.coinbase_api.public_endpoints import (
    bulk_prices_for_products,
    get_btc_usd_price as get_public_btc_usd_price,
    get_current_price,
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
) -> tuple[dict[str, float], dict[str, str], list[str]]:
    """Price a list of non-fiat, non-BTC currencies in USD.

    Exactly two bulk_prices_for_products() calls total (USD pairs, then a
    BTC-pair fallback for whatever's missing) regardless of how many
    currencies are being priced — never one network call per currency. This
    replaced a bounded-concurrency-but-still-serial-per-coin path: confirmed
    live on fedora.local at 123s for a demo account with 267 balances.

    Decision 29: a currency STILL missing after both bulk hops is priced
    from the per-product exchange feed (get_current_price) instead of being
    silently valued at $0. The fallback is bounded to bulk-missing symbols
    only — the caller passes just nonzero balances — runs concurrently, and
    get_current_price is itself api_cache-cached (including negative
    results), so repeat valuations do not re-hit the exchange. A failed
    exchange fetch leaves the currency unpriced (source "none", value $0).

    Returns (price_map, source_map, fallback_priced_symbols) where each
    source is "bulk" | "exchange" | "none".
    """
    if not currencies:
        return {}, {}, []

    usd_prices = await bulk_prices_for_products([f"{c}-USD" for c in currencies])

    missing = [c for c in currencies if f"{c}-USD" not in usd_prices]
    btc_prices: dict[str, float] = {}
    if missing and btc_usd_price and btc_usd_price > 0:
        btc_prices = await bulk_prices_for_products([f"{c}-BTC" for c in missing])

    price_map: dict[str, float] = {}
    source_map: dict[str, str] = {}
    still_missing: list[str] = []
    for currency in currencies:
        usd_price = usd_prices.get(f"{currency}-USD")
        if usd_price:
            price_map[currency] = usd_price
            source_map[currency] = "bulk"
            continue
        btc_price = btc_prices.get(f"{currency}-BTC")
        if btc_price and btc_usd_price and btc_usd_price > 0:
            price_map[currency] = btc_price * btc_usd_price
            source_map[currency] = "bulk"
            continue
        still_missing.append(currency)

    fallback_priced: list[str] = []
    if still_missing:
        async def _exchange_price(currency: str):
            try:
                return currency, await get_current_price(f"{currency}-USD")
            except Exception:
                return currency, None

        exchange_results = dict(
            await asyncio.gather(*[_exchange_price(c) for c in still_missing])
        )
        for currency in still_missing:
            price = exchange_results.get(currency)
            if price and price > 0:
                price_map[currency] = price
                source_map[currency] = "exchange"
                fallback_priced.append(currency)
            else:
                source_map[currency] = "none"

    return price_map, source_map, fallback_priced


async def build_paper_holdings_and_totals(account: Any) -> dict[str, Any]:
    """Build holdings and totals for a paper account."""
    balances = load_paper_balances(account)
    btc_usd_price = await get_public_btc_usd_price()

    altcoins = [
        currency for currency, amount in balances.items()
        if amount >= _DUST_THRESHOLD and currency != "BTC" and currency not in _STABLES
    ]
    altcoin_usd_prices, altcoin_sources, fallback_priced = await _price_altcoins_usd(
        altcoins, btc_usd_price
    )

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
            # BTC's price comes from the exchange ticker feed, not the bulk list
            price_source = "exchange"
        elif currency in _STABLES:
            current_price_usd = 1.0
            usd_value = amount
            btc_value = amount / btc_usd_price if btc_usd_price > 0 else 0.0
            # Valued at par on the standard path — no feed lookup involved
            price_source = "bulk"
        else:
            current_price_usd = altcoin_usd_prices.get(currency, 0.0)
            usd_value = amount * current_price_usd
            btc_value = usd_value / btc_usd_price if btc_usd_price > 0 else 0.0
            price_source = altcoin_sources.get(currency, "none")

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
            "price_source": price_source,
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
        "fallback_priced_symbols": fallback_priced,
    }
