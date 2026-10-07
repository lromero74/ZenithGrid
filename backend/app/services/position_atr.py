"""ATR(14) on a deal's own candle timeframe, for the price-bar "frozen at N x ATR" scale.

The formula is the shared Wilder ``calculate_atr`` (strategies.safety_order_spacing).
Candles come ONLY from the market-stream candle history already in Redis (the same
``CandleCheckpointStore.load_history`` reader the trader uses, read-only, in the
stream's own namespace). There are no exchange/HTTP calls here: the web process shares
the host IP and REST budget with the trader. Missing or short history -> None, and the
UI falls back to its percent scale.
"""

import asyncio
import logging
from typing import Any, Dict, Iterable, Optional, Tuple

from app.config import settings
from app.market_stream.checkpoint import CandleCheckpointStore
from app.market_stream.external_source import ExternalSourceConfig
from app.strategies.safety_order_spacing import ATR_PERIOD, calculate_atr

logger = logging.getLogger(__name__)

DEFAULT_TIMEFRAME = "FIVE_MINUTE"  # same default as services.candle_requirements
ATR_HISTORY_CAPACITY = 100
ATR_LOAD_TIMEOUT_SECONDS = 0.5  # whole ATR step; a stalled Redis must not stall the positions list


def atr_timeframe(config: Optional[Dict[str, Any]]) -> str:
    """The bot's own candle timeframe."""
    return (config or {}).get("timeframe") or DEFAULT_TIMEFRAME


def atr_14_from_candles(candles: Iterable[Any]) -> Optional[float]:
    """ATR(14) from chronological stream candles (high/low/close). None if too few."""
    rows = list(candles)
    return calculate_atr(
        [float(c.high) for c in rows],
        [float(c.low) for c in rows],
        [float(c.close) for c in rows],
        ATR_PERIOD,
    )


def _history_store(redis: Any) -> CandleCheckpointStore:
    external = ExternalSourceConfig.from_settings(settings)
    return CandleCheckpointStore(
        redis, namespace=None if external is None else external.namespace, read_only=True
    )


async def load_atr_14_map(
    redis: Any,
    pairs: Iterable[Tuple[str, str]],
) -> Dict[Tuple[str, str], Optional[float]]:
    """ATR(14) per unique (product_id, timeframe) from Redis stream history; no network."""
    store = _history_store(redis)
    unique = sorted(set(pairs))

    async def _one(pair: Tuple[str, str]) -> Optional[float]:
        try:
            history = await store.load_history(pair[0], pair[1], capacity=ATR_HISTORY_CAPACITY)
            return atr_14_from_candles(history)
        except Exception as exc:  # fail soft: the price bar just uses its percent scale
            logger.debug("ATR history unavailable for %s/%s: %s", pair[0], pair[1], exc)
            return None

    try:
        values = await asyncio.wait_for(
            asyncio.gather(*(_one(p) for p in unique)), timeout=ATR_LOAD_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        logger.warning("ATR history load timed out after %.2fs; using percent scale", ATR_LOAD_TIMEOUT_SECONDS)
        return {p: None for p in unique}
    return dict(zip(unique, values))
