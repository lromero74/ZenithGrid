"""
Candle fetch + cache mixin for MultiBotMonitor.

Extracted from multi_bot_monitor.py: per-timeframe TTL caching, request
coalescing, synthetic-timeframe aggregation, and gap-filling. Mixed into
MultiBotMonitor — methods operate on the monitor's shared cache state
(``self._candle_cache`` / ``self._candle_fetch_locks``) and ``self.exchange``.
"""

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from app.constants import CANDLE_CACHE_DEFAULT_TTL, CANDLE_CACHE_TTL, EMPTY_CANDLE_CACHE_TTL
from app.utils.candle_utils import (
    MAX_COINBASE_CANDLES_PER_REQUEST,
    SYNTHETIC_LOOKBACK_LIMITS,
    SYNTHETIC_TIMEFRAMES,
    aggregate_candles,
    fill_candle_gaps,
    timeframe_to_seconds,
)
from app.utils.timeutil import utcnow_epoch

logger = logging.getLogger(__name__)

# Candle-cache TTL jitter window (seconds). Co-populated pairs would otherwise
# expire in lockstep and stampede the public-REST lane together; a stable
# per-key offset spreads re-fetches. Deterministic per key (hash-based, stable
# within the process) so a cached entry never flaps between fresh and stale.
CANDLE_CACHE_TTL_JITTER_SECONDS = 60


def _candle_cache_ttl_jitter_seconds(cache_key: str) -> int:
    """Return the stable per-key TTL jitter offset for a candle cache entry.

    Note: worst-case effective staleness is TTL + full jitter window (2x TTL
    when they match) — accepted deliberately to break lockstep expiry.
    """
    return hash(cache_key) % (CANDLE_CACHE_TTL_JITTER_SECONDS + 1)


class CandleCacheMixin:
    """Candle fetching/caching methods shared into MultiBotMonitor."""

    async def get_candles_cached(
        self, product_id: str, granularity: str, lookback_candles: int = 100
    ) -> List[Dict[str, Any]]:
        """
        Get historical candles with caching

        Args:
            product_id: Trading pair (e.g., "ETH-BTC")
            granularity: Candle interval (e.g., "FIVE_MINUTE", "ONE_HOUR", "THREE_MINUTE")
            lookback_candles: Number of candles to fetch

        Note: THREE_MINUTE is not natively supported by Coinbase, so it's synthesized
        by aggregating ONE_MINUTE candles.

        Caching: Uses per-timeframe TTL (e.g., 15-min candles cached for 15 minutes).
        This dramatically reduces API calls since candles don't change until the next
        candle closes.
        """
        lookback_candles = min(
            lookback_candles,
            SYNTHETIC_LOOKBACK_LIMITS.get(granularity, lookback_candles),
        )
        # Candle data is public (same for all users/accounts). Use one canonical
        # cache entry per product/timeframe so the freshest candle history can
        # serve multiple lookback sizes without duplicating exchange calls.
        cache_key = f"{product_id}:{granularity}"

        cached = self._cached_candles_if_fresh(cache_key, product_id, granularity, lookback_candles)
        if cached is not None:
            candles, slice_hit = cached
            self._record_pair_quality(product_id, empty=False, granularity=granularity)
            self._record_monitor_cycle_candle_cache(hit=True, slice_hit=slice_hit)
            return candles
        if self._empty_candle_response_is_fresh(cache_key):
            self._record_monitor_cycle_candle_cache(empty_hit=True)
            return []
        # HARD-dead (exchange says no such product) inside its cooldown: no network call at
        # all, and neutral for quality bookkeeping. The first call after the
        # cooldown expires falls through as the single re-probe.
        if self._is_hard_dead_pair(product_id):
            return []

        # Coalesce concurrent misses for the same key into ONE fetch — pairs
        # are processed concurrently, and duplicate fetches burn exchange
        # rate budget for identical public data.
        lock = self._candle_fetch_locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            cached = self._cached_candles_if_fresh(cache_key, product_id, granularity, lookback_candles)
            if cached is not None:
                candles, slice_hit = cached
                self._record_pair_quality(product_id, empty=False, granularity=granularity)
                self._record_monitor_cycle_candle_cache(hit=True, slice_hit=slice_hit)
                return candles
            if self._empty_candle_response_is_fresh(cache_key):
                self._record_monitor_cycle_candle_cache(empty_hit=True)
                return []
            self._record_monitor_cycle_candle_cache(hit=False)
            return await self._fetch_candles(cache_key, product_id, granularity, lookback_candles)

    def _cached_candles_if_fresh(
        self, cache_key: str, product_id: str, granularity: str, lookback_candles: int
    ) -> Optional[tuple[List[Dict[str, Any]], bool]]:
        """Return cached candles if present and within their TTL, else None.

        A cache hit is only valid when the cached history is at least as long as
        the requested lookback. When the cached history is longer, return a tail
        slice so smaller callers can reuse the same fresh data."""
        if cache_key not in self._candle_cache:
            return None
        now = utcnow_epoch()
        cached_entry = self._candle_cache[cache_key]
        cached_time = cached_entry[0]
        cached_candles = cached_entry[1]
        cached_lookback = cached_entry[2] if len(cached_entry) >= 3 else len(cached_candles)
        # Get TTL for this specific timeframe (falls back to default for unknown timeframes),
        # plus a stable per-key jitter offset so co-populated pairs don't expire in lockstep.
        cache_ttl = (
            CANDLE_CACHE_TTL.get(granularity, CANDLE_CACHE_DEFAULT_TTL)
            + _candle_cache_ttl_jitter_seconds(cache_key)
        )
        age_seconds = now - cached_time
        if age_seconds >= cache_ttl:
            return None
        if cached_lookback < lookback_candles:
            return None
        # Cache hit - log occasionally for monitoring (every ~5 minutes)
        if int(now) % 300 < 10:  # Log for 10 seconds every 5 minutes
            logger.debug(
                f"📦 Cache hit: {product_id} {granularity} (age: {int(age_seconds)}s, TTL: {cache_ttl}s)"
            )
        if len(cached_candles) > lookback_candles:
            return cached_candles[-lookback_candles:], True
        return cached_candles, False

    def _empty_candle_response_is_fresh(self, cache_key: str) -> bool:
        """Return True when a recent empty candle response should suppress refetches."""
        expiry = self._empty_candle_cache.get(cache_key)
        if expiry is None:
            return False
        if time.monotonic() >= expiry:
            del self._empty_candle_cache[cache_key]
            return False
        return True

    def _record_empty_candle_response(self, cache_key: str) -> None:
        """Mark an empty candle response as briefly fresh so we retry soon, not every cycle."""
        self._empty_candle_cache[cache_key] = time.monotonic() + EMPTY_CANDLE_CACHE_TTL

    async def _fetch_candles(
        self, cache_key: str, product_id: str, granularity: str, lookback_candles: int
    ) -> List[Dict[str, Any]]:
        """Fetch candles from the exchange (or aggregate a synthetic timeframe) and cache them."""
        now = utcnow_epoch()
        try:
            # Check if this is a synthetic timeframe that needs aggregation
            if granularity in SYNTHETIC_TIMEFRAMES:
                base_timeframe, aggregation_factor = SYNTHETIC_TIMEFRAMES[granularity]

                # Need N x base candles to create the requested number of synthetic candles
                # Coinbase API limit is 300 candles max per request, so we cap accordingly
                base_candles_needed = min(
                    lookback_candles * aggregation_factor + aggregation_factor - 1,
                    MAX_COINBASE_CANDLES_PER_REQUEST,
                )
                base_candles = await self.get_candles_cached(
                    product_id, base_timeframe, base_candles_needed
                )
                if base_candles:
                    # Gap-fill the base candles first (for sparse BTC pairs)
                    # This ensures continuous data like charting platforms show
                    base_interval_seconds = timeframe_to_seconds(base_timeframe)
                    original_count = len(base_candles)
                    base_candles = fill_candle_gaps(base_candles, base_interval_seconds, base_candles_needed)
                    filled_count = len(base_candles)

                    candles = aggregate_candles(
                        base_candles,
                        aggregation_factor,
                        base_interval_seconds=base_interval_seconds,
                        include_partial=False,
                    )[-lookback_candles:]
                    if filled_count > original_count:
                        logger.info(
                            f"  📊 Gap-filled {product_id}: {original_count}→{filled_count} {base_timeframe}, "
                            f"aggregated to {len(candles)} {granularity}"
                        )
                    else:
                        logger.debug(
                            f"Aggregated {len(base_candles)} {base_timeframe} into "
                            f"{len(candles)} {granularity} for {product_id}"
                        )
                    # Cache the aggregated result
                    self._candle_cache[cache_key] = (now, candles, lookback_candles)
                    self._record_pair_quality(product_id, empty=False, granularity=granularity)
                    self._record_monitor_cycle_candle_cache(hit=None, fresh_fetch=True)
                    return candles
                logger.debug(f"No {base_timeframe} candles for {product_id}, {granularity} empty")
                self._record_pair_quality(product_id, empty=True, granularity=granularity)
                self._record_empty_candle_response(cache_key)
                return []

            # Calculate time range based on granularity
            granularity_seconds = timeframe_to_seconds(granularity)
            end_time = (int(time.time()) // granularity_seconds) * granularity_seconds
            start_time = end_time - (lookback_candles * granularity_seconds)

            candles = await self.exchange.get_candles(
                product_id=product_id, start=start_time, end=end_time, granularity=granularity
            )

            # All exchange adapters now return candles oldest-first (chronological)
            if candles:
                candles = [
                    candle
                    for candle in candles
                    if candle.get("start", candle.get("time")) is None
                    or int(candle.get("start", candle.get("time"))) < end_time
                ]

            # Gap-fill sparse candles (BTC pairs often have low volume)
            # This ensures indicators have continuous data like charting platforms
            if candles and len(candles) > 0:
                original_count = len(candles)
                candles = fill_candle_gaps(candles, granularity_seconds, lookback_candles)
                if len(candles) > original_count:
                    logger.info(
                        f"  📊 Gap-filled {product_id} {granularity}: {original_count}→{len(candles)} candles"
                    )
                # Cache successful results only. An empty exchange response can
                # be transient; caching it suppresses indicator checks until TTL.
                self._candle_cache[cache_key] = (now, candles, lookback_candles)
                self._record_pair_quality(product_id, empty=False, granularity=granularity)
                self._record_monitor_cycle_candle_cache(hit=None, fresh_fetch=True)
            else:
                logger.warning(
                    "Empty candle response for %s %s (%s requested); suppressing retries for %ss",
                    product_id, granularity, lookback_candles, EMPTY_CANDLE_CACHE_TTL,
                )
                self._record_pair_quality(product_id, empty=True, granularity=granularity)
                self._record_empty_candle_response(cache_key)

            return candles

        except Exception as e:
            logger.error(f"Error fetching candles for {product_id} ({granularity}): {e}")
            # A 400-class "no such product" failure (e.g. delisted COMP-BTC)
            # observes exactly like an empty response: it ticks the
            # consecutive-failure count toward a known-dead mark and is
            # briefly suppressed like other empties. Anything transient
            # (transport, 429, generic 400s) stays neutral — it must never
            # park a live pair. Lazy import: market_stream must not be a
            # module-level dependency of the monitor mixins.
            from app.market_stream.repair_coordination import is_unfillable_error
            response_text = getattr(getattr(e, "response", None), "text", "")
            if is_unfillable_error(e) or is_unfillable_error(response_text):
                self._record_pair_quality(product_id, empty=True, granularity=granularity, hard=True)
                self._record_empty_candle_response(cache_key)
            return []
