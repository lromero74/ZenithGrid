"""ATR(14) on a deal's own candle timeframe, for the price-bar "frozen at N x ATR" scale.

The formula is the shared Wilder ``calculate_atr`` (strategies.safety_order_spacing);
this module only fetches public candles (cached per pair/timeframe) and feeds it.
Anything not computable yields None so the UI falls back to its percent scale.
"""

import asyncio
import logging
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.cache import SimpleCache
from app.coinbase_api import public_market_data
from app.constants import CANDLE_CACHE_DEFAULT_TTL, CANDLE_CACHE_TTL
from app.strategies.safety_order_spacing import ATR_PERIOD, calculate_atr
from app.utils.candle_utils import SYNTHETIC_TIMEFRAMES, timeframe_to_seconds
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)

DEFAULT_TIMEFRAME = "FIVE_MINUTE"  # same default as services.candle_requirements
ATR_CANDLE_COUNT = 100
_MAX_CONCURRENT_FETCHES = 4

_atr_cache = SimpleCache()


def atr_timeframe(config: Optional[Dict[str, Any]]) -> str:
    """The bot's own candle timeframe."""
    return (config or {}).get("timeframe") or DEFAULT_TIMEFRAME


def atr_14_from_raw_candles(raw_candles: Iterable[Dict[str, Any]]) -> Optional[float]:
    """ATR(14) from raw exchange candles (any order, numeric strings). None if too few."""
    try:
        ordered = sorted(raw_candles, key=lambda c: int(c["start"]))
        return calculate_atr(
            [float(c["high"]) for c in ordered],
            [float(c["low"]) for c in ordered],
            [float(c["close"]) for c in ordered],
            ATR_PERIOD,
        )
    except (KeyError, TypeError, ValueError):
        return None


async def _fetch_atr(product_id: str, timeframe: str) -> Optional[float]:
    if timeframe in SYNTHETIC_TIMEFRAMES:
        return None
    try:
        seconds = timeframe_to_seconds(timeframe)
        end = int(utcnow().timestamp())
        raw: List[Dict[str, Any]] = await public_market_data.get_candles(
            product_id, end - seconds * ATR_CANDLE_COUNT, end, timeframe
        )
    except Exception as exc:  # fail soft: the price bar just uses its percent scale
        logger.debug("ATR fetch failed for %s/%s: %s", product_id, timeframe, exc)
        return None
    return atr_14_from_raw_candles(raw)


async def load_atr_14_map(
    pairs: Iterable[Tuple[str, str]],
) -> Dict[Tuple[str, str], Optional[float]]:
    """ATR(14) per unique (product_id, timeframe); candles are public so the cache is shared."""
    unique = sorted(set(pairs))
    sem = asyncio.Semaphore(_MAX_CONCURRENT_FETCHES)

    async def one(pair: Tuple[str, str]) -> Optional[float]:
        key = f"atr14:{pair[0]}:{pair[1]}"
        cached = await _atr_cache.get(key)
        if cached is not None:
            return cached["atr"]
        async with sem:
            atr = await _fetch_atr(*pair)
        await _atr_cache.set(key, {"atr": atr}, CANDLE_CACHE_TTL.get(pair[1], CANDLE_CACHE_DEFAULT_TTL))
        return atr

    values = await asyncio.gather(*(one(p) for p in unique))
    return dict(zip(unique, values))
