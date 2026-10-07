"""Free CoinGecko circulating/total-supply ratio for the collapse-risk score.

No API key. The free tier allows only ~10-30 calls/min, so we page through
/coins/markets (top coins by market cap, 250 per call -> a handful of calls per
day) instead of one call per coin, and cache the whole result for 24h.

Symbol mapping never guesses: a Coinbase symbol maps to a CoinGecko entry only
if exactly ONE listed entry carries that symbol, and (when the caller supplies
the Coinbase price) the CoinGecko price agrees within PRICE_TOLERANCE. Anything
ambiguous, unlisted or inconsistent yields no ratio, so the signal is skipped.
"""
import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)

COINGECKO_MARKETS_URL = "https://api.coingecko.com/api/v3/coins/markets"
PER_PAGE = 250
MAX_PAGES = 4                      # top ~1000 coins by market cap
PAGE_DELAY_SECONDS = 6.0           # ~10 calls/min, the free-tier floor
MAX_RETRIES = 3
BACKOFF_SECONDS = 15.0             # 429 retry base (doubles); Retry-After wins
CACHE_TTL_SECONDS = 24 * 60 * 60
PRICE_TOLERANCE = 0.25             # CoinGecko vs Coinbase price must agree within 25%

_cache: Optional[tuple] = None     # (monotonic_ts, {SYMBOL: SupplyInfo})


@dataclass(frozen=True)
class SupplyInfo:
    ratio: float                   # circulating / (max or total) supply
    price_usd: Optional[float]


def reset_supply_cache() -> None:
    """Forget the cached supply table (tests)."""
    global _cache
    _cache = None


def _ratio(entry: dict) -> Optional[float]:
    try:
        circ = float(entry.get("circulating_supply") or 0)
        denom = float(entry.get("max_supply") or entry.get("total_supply") or 0)
    except (TypeError, ValueError):
        return None
    if circ <= 0 or denom <= 0 or circ > denom * 1.05:
        return None
    return min(circ / denom, 1.0)


def build_supply_table(entries: List[dict]) -> Dict[str, SupplyInfo]:
    """symbol -> SupplyInfo, dropping any symbol that appears more than once."""
    counts: Dict[str, int] = {}
    for e in entries:
        sym = str(e.get("symbol") or "").upper()
        if sym:
            counts[sym] = counts.get(sym, 0) + 1
    table: Dict[str, SupplyInfo] = {}
    for e in entries:
        sym = str(e.get("symbol") or "").upper()
        if not sym or counts[sym] != 1:
            continue  # ambiguous symbol: never guess
        ratio = _ratio(e)
        if ratio is not None:
            price = e.get("current_price")
            table[sym] = SupplyInfo(ratio, float(price) if price else None)
    return table


def usable_ratio(info: Optional[SupplyInfo], local_price: Optional[float]) -> Optional[float]:
    """The ratio, unless CoinGecko's price contradicts Coinbase's (wrong coin)."""
    if info is None:
        return None
    if local_price and info.price_usd:
        if abs(info.price_usd - local_price) / local_price > PRICE_TOLERANCE:
            return None
    return info.ratio


async def _get_page(client: httpx.AsyncClient, page: int, sleep=asyncio.sleep) -> Optional[List[dict]]:
    params = {"vs_currency": "usd", "order": "market_cap_desc", "per_page": PER_PAGE, "page": page}
    for attempt in range(MAX_RETRIES):
        resp = await client.get(COINGECKO_MARKETS_URL, params=params)
        if resp.status_code == 429:
            try:
                wait = float(resp.headers.get("Retry-After", ""))
            except ValueError:
                wait = BACKOFF_SECONDS * (2 ** attempt)
            logger.info("CoinGecko rate limited (page %s); waiting %.0fs", page, wait)
            await sleep(wait)
            continue
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else None
    return None


async def fetch_supply_table(
    client: Optional[httpx.AsyncClient] = None, sleep=asyncio.sleep, force: bool = False,
) -> Dict[str, SupplyInfo]:
    """Cached (24h) symbol -> SupplyInfo. Failures return what was gathered (maybe {})."""
    global _cache
    if not force and _cache is not None and time.monotonic() - _cache[0] < CACHE_TTL_SECONDS:
        return _cache[1]
    entries: List[dict] = []
    own = client is None
    client = client or httpx.AsyncClient(timeout=20.0)
    try:
        for page in range(1, MAX_PAGES + 1):
            if page > 1:
                await sleep(PAGE_DELAY_SECONDS)
            batch = await _get_page(client, page, sleep)
            if batch is None:
                logger.warning("CoinGecko supply fetch gave up at page %s", page)
                break
            entries.extend(batch)
            if len(batch) < PER_PAGE:
                break
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning("CoinGecko supply fetch failed: %s", e)
    finally:
        if own:
            await client.aclose()
    table = build_supply_table(entries)
    if table:  # never cache a failed/empty fetch
        _cache = (time.monotonic(), table)
    return table
