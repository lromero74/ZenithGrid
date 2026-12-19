"""Bulk pricing for paper-trading aggregate valuations.

Extracted from PaperTradingClient (which sits at its file-size cap):
values a set of balances against a primary quote currency with a
fallback-quote second hop, plus the decision-29 exchange-feed fallback
for symbols missing from both bulk fetches.
"""

import asyncio
from typing import Dict, List

from app.coinbase_api.public_request_health import CALLER_PAPER, with_caller


@with_caller(CALLER_PAPER)
async def bulk_price_total(
    priceable: Dict[str, float],
    primary_quote: str,
    fallback_quote: str,
    fallback_rate: float,
    fallback_multiply: bool,
) -> float:
    """Value ``priceable`` balances against ``primary_quote``, two-hop
    falling back through ``fallback_quote`` for anything the primary bulk
    fetch doesn't cover.

    Exactly two bulk price fetches total, regardless of how many
    currencies are being priced — never one network call per currency for
    bulk-covered symbols.

    Decision 29: a coin STILL missing from both bulk fetches is priced
    from the per-product exchange feed (get_current_price, USD pair)
    instead of being silently valued at 0. This is NOT the serial
    per-coin fetch this method originally refused: the old path fetched
    every balance one at a time in sequence (a 267-balance account took
    ~123s to value). The fallback here is bounded to bulk-missing
    symbols only — ``priceable`` already excludes fiat/stables, dust and
    known-unresolvable coins — runs concurrently via asyncio.gather, and
    get_current_price is api_cache-cached (including negative results),
    so repeat valuations do not re-hit the exchange. A failed exchange
    fetch leaves that coin at 0. The return stays a bare float total:
    per-symbol source labeling is impossible at this seam and is handled
    on the portfolio surface (paper_valuation_service).
    """
    if not priceable:
        return 0.0

    from app.coinbase_api.public_endpoints import bulk_prices_for_products, get_current_price

    total = 0.0
    primary_map = await bulk_prices_for_products(
        [f"{currency}-{primary_quote}" for currency in priceable]
    )

    missing = [
        currency for currency in priceable
        if f"{currency}-{primary_quote}" not in primary_map
    ]
    fallback_map: Dict[str, float] = {}
    if missing and fallback_rate and fallback_rate > 0:
        fallback_map = await bulk_prices_for_products(
            [f"{currency}-{fallback_quote}" for currency in missing]
        )

    still_missing: List[str] = []
    for currency, balance in priceable.items():
        primary_price = primary_map.get(f"{currency}-{primary_quote}")
        if primary_price:
            total += balance * primary_price
            continue
        fallback_price = fallback_map.get(f"{currency}-{fallback_quote}")
        if fallback_price and fallback_rate and fallback_rate > 0:
            total += (
                balance * fallback_price * fallback_rate
                if fallback_multiply
                else balance * fallback_price / fallback_rate
            )
            continue
        still_missing.append(currency)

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
            exchange_price = exchange_results.get(currency)
            if not exchange_price or exchange_price <= 0:
                continue
            balance = priceable[currency]
            if primary_quote == "USD":
                # Exchange price is already denominated in the target.
                total += balance * exchange_price
            elif fallback_quote == "USD" and fallback_rate and fallback_rate > 0:
                # Exchange price is in the fallback (USD) denomination:
                # convert exactly like a fallback-bulk USD price.
                total += (
                    balance * exchange_price * fallback_rate
                    if fallback_multiply
                    else balance * exchange_price / fallback_rate
                )

    return total
