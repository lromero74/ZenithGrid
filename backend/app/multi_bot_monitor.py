"""
Multi-Bot Price Monitor

Monitors prices for all active bots and processes signals using their configured strategies.

Processing logic is split into focused modules:
- monitor/batch_analyzer.py    - process_bot_batch() for AI batch analysis
- monitor/pair_processor.py    - process_bot_pair() for single pair processing
- monitor/bull_flag_processor.py - process_bull_flag_bot() for bull flag strategy
"""

import asyncio
from app.utils.timeutil import utcnow
import contextvars
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.utils.db_corruption import is_db_corruption_error

from app.constants import (
    BOT_PAIR_SLICE_MAX,
    CANDLE_CACHE_DEFAULT_TTL,
    CANDLE_CACHE_TTL,
    PAIR_TASK_TIMEOUT_SECONDS,
    compute_bot_task_timeout,
    compute_dynamic_concurrency,
    compute_pair_processing_delay,
)
from app.services.rebalance_monitor import (
    get_account_gate_data as _get_account_gate_data,
    quote_is_overweight as _quote_is_overweight,
)
from app.database import async_session_maker
from app.exchange_clients.base import ExchangeClient
from app.exchange_clients.paper_trading_client import simulate_slippage_ctx
from app.models import Bot, Position
from app.performance_metrics import record_server_timing
from app.services.exchange_paper import exchange_is_paper
from app.services.realmoney_audit import set_subsystem
from app.trading_engine.cancel_safe import pair_deadline_ctx
from app.monitor.batch_analyzer import process_bot_batch as _process_bot_batch
from app.monitor.bull_flag_processor import process_bull_flag_bot as _process_bull_flag_bot
from app.monitor.pair_processor import process_bot_pair as _process_bot_pair
from app.monitor.pair_filters import (
    filter_pairs_by_allowed_categories,
    get_available_trading_products,
)
from app.services.rebalancer_gates import (
    clear_gated,
    clear_overweight,
    get_bot_rebalancer_group,
    mark_gated,
    mark_overweight,
)
from app.strategies import StrategyRegistry
from app.utils.candle_utils import (
    SYNTHETIC_TIMEFRAMES,
    aggregate_candles,
    calculate_bot_check_interval,
    fill_candle_gaps,
    next_check_time_aligned,
    timeframe_to_seconds,
)

logger = logging.getLogger(__name__)

# Module-level reference to the active monitor instance (set in __init__)
_active_monitor_instance: Optional["MultiBotMonitor"] = None


# Per-task exchange client context (each asyncio.Task gets its own copy)
# This allows parallel bot processing without shared mutable state
_ctx_exchange: contextvars.ContextVar[Optional["ExchangeClient"]] = contextvars.ContextVar(
    "_ctx_exchange", default=None
)


def clear_monitor_exchange_cache(account_id: Optional[int] = None):
    """Clear the monitor's exchange client cache (called when credentials change)."""
    if _active_monitor_instance is None:
        return
    if account_id is not None:
        _active_monitor_instance._exchange_cache.pop(account_id, None)
    else:
        _active_monitor_instance._exchange_cache.clear()


class MultiBotMonitor:
    """
    Monitor prices and signals for multiple active bots.

    Each bot can use a different strategy and trade a different product pair.
    Supports multi-user with per-account exchange clients.
    """

    def __init__(self, exchange: Optional[ExchangeClient] = None, interval_seconds: int = 60):
        """
        Initialize multi-bot monitor

        Args:
            exchange: Optional fallback exchange client (for backwards compatibility)
            interval_seconds: How often to check signals (default: 60s)
        """
        global _active_monitor_instance
        _active_monitor_instance = self
        self._fallback_exchange = exchange  # Fallback for bots without account_id
        self.interval_seconds = interval_seconds
        self.running = False
        self.task: Optional[asyncio.Task] = None

        # Current exchange client (legacy — used by serial fallback path)
        self._current_exchange: Optional[ExchangeClient] = None
        self._current_account_id: Optional[int] = None

        # Semaphore to limit concurrent bot processing (protects API rate limits + t2.micro CPU).
        # Seeded from current RAM; recomputed each monitor cycle via compute_dynamic_concurrency().
        self._bot_concurrency, self._pair_concurrency = compute_dynamic_concurrency()
        self._bot_semaphore = asyncio.Semaphore(self._bot_concurrency)

        # Initialize order monitor (will get exchange per-bot)
        self.order_monitor = None  # Initialized lazily when needed

        # Cache for candle data (to avoid fetching same data multiple times)
        # Shared across all bots monitoring the same product_id:granularity
        # TTL is per-timeframe (e.g., 15-min candles cached for 15 minutes)
        self._candle_cache: Dict[str, tuple] = {}  # product_id:granularity -> (timestamp, candles)
        # Per-key fetch locks: concurrent cache misses for the same key share
        # one exchange call (request coalescing) instead of fanning out
        # identical API requests — pairs are processed concurrently.
        self._candle_fetch_locks: Dict[str, asyncio.Lock] = {}

        # Cache for exchange clients per account (with lock for concurrent safety)
        self._exchange_cache: Dict[int, ExchangeClient] = {}
        self._exchange_cache_lock = asyncio.Lock()

        # Cache for previous indicators (for crossing detection)
        # Key: (bot_id, product_id) -> Dict of indicator values
        # This enables crossing_above/crossing_below operators for ENTRY conditions
        # (Position-based storage only works for open positions)
        self._previous_indicators_cache: Dict[tuple, Dict] = {}

        # Per-bot next check time tracking (Phase 2 optimization)
        # Key: bot_id -> next_check_timestamp
        # Bots check only when their fastest indicator timeframe closes
        self._bot_next_check: Dict[int, int] = {}

        # Per-bot cursor for wide scanner fairness. Wide bots only scan a slice
        # of new-entry pairs per monitor cycle so they yield slots promptly.
        self._bot_pair_scan_cursor: Dict[int, int] = {}

    def cleanup_caches(self) -> dict:
        """Evict expired/stale entries from all in-memory caches. Returns counts."""
        now = utcnow().timestamp()

        # Candle cache — remove expired entries (and their fetch locks). Use the
        # PER-GRANULARITY TTL (keys are "product:granularity:lookback") to match
        # _cached_candles_if_fresh; the flat default would prematurely evict still-
        # valid hourly/daily candles and force needless refetches.
        stale_candles = []
        for k, (ts, _) in self._candle_cache.items():
            parts = k.split(":")
            granularity = parts[1] if len(parts) >= 2 else ""
            if now - ts > CANDLE_CACHE_TTL.get(granularity, CANDLE_CACHE_DEFAULT_TTL):
                stale_candles.append(k)
        for k in stale_candles:
            del self._candle_cache[k]
            self._candle_fetch_locks.pop(k, None)

        # Previous indicators — remove entries for bots not in _bot_next_check
        active_bot_ids = set(self._bot_next_check.keys())
        stale_indicators = [
            k for k in self._previous_indicators_cache
            if k[0] not in active_bot_ids
        ] if active_bot_ids else []
        for k in stale_indicators:
            del self._previous_indicators_cache[k]
        stale_pair_cursors = [
            bot_id for bot_id in self._bot_pair_scan_cursor
            if bot_id not in active_bot_ids
        ] if active_bot_ids else []
        for bot_id in stale_pair_cursors:
            del self._bot_pair_scan_cursor[bot_id]

        # Exchange cache — remove clients for accounts with no active bots
        stale_exchange = []
        if active_bot_ids:
            # Build set of account IDs with active bots (from _bot_next_check keys)
            # We can't know account_id from bot_id without DB, so just cap the cache
            if len(self._exchange_cache) > 20:
                # Keep only the 10 most recently used (by insertion order)
                excess = list(self._exchange_cache.keys())[:-10]
                for aid in excess:
                    client = self._exchange_cache.pop(aid)
                    stale_exchange.append(aid)
                    if hasattr(client, 'close'):
                        try:
                            import asyncio
                            asyncio.get_running_loop().create_task(client.close())
                        except RuntimeError:
                            logger.debug("stale exchange client close skipped (no running loop)")

        return {
            "candles_evicted": len(stale_candles),
            "candles_remaining": len(self._candle_cache),
            "indicators_evicted": len(stale_indicators),
            "indicators_remaining": len(self._previous_indicators_cache),
            "pair_cursors_evicted": len(stale_pair_cursors),
            "pair_cursors_remaining": len(self._bot_pair_scan_cursor),
            "exchange_evicted": len(stale_exchange),
            "exchange_remaining": len(self._exchange_cache),
            "bot_next_check": len(self._bot_next_check),
        }

    def _slice_new_entry_pairs(
        self,
        bot_id: int,
        trading_pairs: List[str],
        pairs_with_positions: set,
        max_new_pairs: int = BOT_PAIR_SLICE_MAX,
    ) -> Tuple[List[str], Dict[str, Any]]:
        """Return open-position pairs plus a rotating slice of new-entry pairs.

        Wide scanner bots can have hundreds of configured products. This keeps
        each monitor pass bounded while preserving risk-management checks for
        pairs that already have open positions.
        """
        if max_new_pairs <= 0:
            max_new_pairs = 1

        open_pairs = [p for p in trading_pairs if p in pairs_with_positions]
        new_pairs = [p for p in trading_pairs if p not in pairs_with_positions]

        if len(new_pairs) <= max_new_pairs:
            self._bot_pair_scan_cursor[bot_id] = 0
            result = open_pairs + list(new_pairs)
            return result, {
                "pairs_total": len(trading_pairs),
                "open_position_pairs": len(open_pairs),
                "new_pairs_total": len(new_pairs),
                "new_pairs_processed": len(new_pairs),
                "pairs_processed": len(result),
                "pairs_deferred": 0,
                "cursor_next": 0,
            }

        start = self._bot_pair_scan_cursor.get(bot_id, 0) % len(new_pairs)
        end = min(start + max_new_pairs, len(new_pairs))
        new_slice = new_pairs[start:end]
        cursor_next = 0 if end >= len(new_pairs) else end
        self._bot_pair_scan_cursor[bot_id] = cursor_next

        result = open_pairs + list(new_slice)
        return result, {
            "pairs_total": len(trading_pairs),
            "open_position_pairs": len(open_pairs),
            "new_pairs_total": len(new_pairs),
            "new_pairs_processed": len(new_slice),
            "pairs_processed": len(result),
            "pairs_deferred": len(new_pairs) - len(new_slice),
            "cursor_next": cursor_next,
        }

    async def get_exchange_for_bot(self, db: AsyncSession, bot: Bot) -> Optional[ExchangeClient]:
        """
        Get the exchange client for a specific bot based on its account.

        Args:
            db: Database session
            bot: The bot to get exchange for

        Returns:
            ExchangeClient or None if no account/credentials configured
        """
        from app.services.exchange_service import get_exchange_client_for_account

        # Fail closed: bots without account_id must not borrow the user's default
        # or a global fallback exchange (wrong wallet / budget contamination).
        if not bot.account_id:
            logger.error(
                "ORPHAN BOT skipped: bot %s (id=%s) has no account_id — "
                "cannot trade without an explicit exchange account "
                "(fix legacy row or re-create the bot on an account)",
                bot.name, bot.id,
            )
            return None

        # Check cache first (lock-free fast path)
        if bot.account_id in self._exchange_cache:
            return self._exchange_cache[bot.account_id]

        async with self._exchange_cache_lock:
            # Double-check after acquiring lock
            if bot.account_id in self._exchange_cache:
                return self._exchange_cache[bot.account_id]

            client = await get_exchange_client_for_account(db, bot.account_id)
            if client:
                # Don't cache paper trading clients — they hold a reference
                # to the caller's DB session, which becomes stale after the
                # processing cycle ends. A fresh client is created each cycle.
                is_paper = await exchange_is_paper(client)
                if is_paper:
                    return client
                self._exchange_cache[bot.account_id] = client
                return client

        logger.warning(
            "No exchange client available for bot %s (id=%s account_id=%s)",
            bot.name, bot.id, bot.account_id,
        )
        return None

    @property
    def exchange(self) -> Optional[ExchangeClient]:
        """Returns current exchange client (per-bot task context) or fallback"""
        return _ctx_exchange.get() or self._current_exchange or self._fallback_exchange

    async def get_active_bots(self, db: AsyncSession) -> List[Bot]:
        """
        Fetch all bots that need processing:
        - Active bots (is_active == True) - can open new positions and manage existing ones
        - Inactive bots with open positions - only manage existing positions, no new ones
        """
        from app.models import Position

        # Get all active bots. Tolerate physical DB corruption (bad blocks) by
        # degrading to an empty result for the affected query rather than aborting
        # the entire monitor cycle — other bots stay manageable.
        try:
            active_query = select(Bot).where(Bot.is_active)
            active_result = await db.execute(active_query)
            active_bots = list(active_result.scalars().all())
        except DBAPIError as e:
            if not is_db_corruption_error(e):
                raise
            logger.warning(f"Database corruption reading active bots; skipping them this cycle: {e}")
            # The failed statement aborts the PG transaction — roll back so the
            # next query on this session doesn't die with InFailedSQLTransaction.
            await db.rollback()
            active_bots = []

        # Get inactive bots that have open positions
        # Use subquery to avoid DISTINCT on JSON columns (PG can't compare JSON for equality)
        try:
            inactive_bot_ids = (
                select(Bot.id)
                .join(Position, Position.bot_id == Bot.id)
                .where(Bot.is_active == False, Position.status == "open")  # noqa: E712
                .distinct()
            )
            inactive_with_positions_query = select(Bot).where(Bot.id.in_(inactive_bot_ids))
            inactive_result = await db.execute(inactive_with_positions_query)
            inactive_bots_with_positions = list(inactive_result.scalars().all())
        except DBAPIError as e:
            if not is_db_corruption_error(e):
                raise
            logger.warning(
                f"Database corruption reading stopped bots with open positions; "
                f"skipping them this cycle: {e}"
            )
            # Roll back the aborted transaction so the rest of the monitor
            # cycle can keep using this session.
            await db.rollback()
            inactive_bots_with_positions = []

        # Combine both lists
        all_bots = active_bots + inactive_bots_with_positions

        if inactive_bots_with_positions:
            logger.info(f"Including {len(inactive_bots_with_positions)} stopped bot(s) with open positions")

        return all_bots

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
        # Candle data is public (same for all users/accounts). The cache key includes
        # lookback_candles so a 200-candle indicator request is never served a cached
        # 100-candle price fetch (each size is cached/coalesced independently — and a
        # sparse pair that returns fewer than requested is still cached, not re-fetched
        # every call).
        cache_key = f"{product_id}:{granularity}:{lookback_candles}"

        cached = self._cached_candles_if_fresh(cache_key, product_id, granularity)
        if cached is not None:
            return cached

        # Coalesce concurrent misses for the same key into ONE fetch — pairs
        # are processed concurrently, and duplicate fetches burn exchange
        # rate budget for identical public data.
        lock = self._candle_fetch_locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            cached = self._cached_candles_if_fresh(cache_key, product_id, granularity)
            if cached is not None:
                return cached
            return await self._fetch_candles(cache_key, product_id, granularity, lookback_candles)

    def _cached_candles_if_fresh(
        self, cache_key: str, product_id: str, granularity: str
    ) -> Optional[List[Dict[str, Any]]]:
        """Return cached candles if present and within their TTL, else None.

        (Distinct lookback sizes are kept under distinct cache keys, so this no longer
        needs a length check — a given key always holds the size it was fetched for.)"""
        if cache_key not in self._candle_cache:
            return None
        now = utcnow().timestamp()
        cached_time, cached_candles = self._candle_cache[cache_key]
        # Get TTL for this specific timeframe (falls back to default for unknown timeframes)
        cache_ttl = CANDLE_CACHE_TTL.get(granularity, CANDLE_CACHE_DEFAULT_TTL)
        age_seconds = now - cached_time
        if age_seconds >= cache_ttl:
            return None
        # Cache hit - log occasionally for monitoring (every ~5 minutes)
        if int(now) % 300 < 10:  # Log for 10 seconds every 5 minutes
            logger.debug(
                f"📦 Cache hit: {product_id} {granularity} (age: {int(age_seconds)}s, TTL: {cache_ttl}s)"
            )
        return cached_candles

    async def _fetch_candles(
        self, cache_key: str, product_id: str, granularity: str, lookback_candles: int
    ) -> List[Dict[str, Any]]:
        """Fetch candles from the exchange (or aggregate a synthetic timeframe) and cache them."""
        now = utcnow().timestamp()
        try:
            import time

            # Check if this is a synthetic timeframe that needs aggregation
            if granularity in SYNTHETIC_TIMEFRAMES:
                base_timeframe, aggregation_factor = SYNTHETIC_TIMEFRAMES[granularity]

                # Need N x base candles to create the requested number of synthetic candles
                # Coinbase API limit is 300 candles max per request, so we cap accordingly
                base_candles_needed = min(lookback_candles * aggregation_factor, 300)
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

                    candles = aggregate_candles(base_candles, aggregation_factor)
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
                    self._candle_cache[cache_key] = (now, candles)
                    return candles
                logger.debug(f"No {base_timeframe} candles for {product_id}, {granularity} empty")
                return []

            # Calculate time range based on granularity
            granularity_seconds = timeframe_to_seconds(granularity)
            end_time = int(time.time())
            start_time = end_time - (lookback_candles * granularity_seconds)

            candles = await self.exchange.get_candles(
                product_id=product_id, start=start_time, end=end_time, granularity=granularity
            )

            # All exchange adapters now return candles oldest-first (chronological)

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
                self._candle_cache[cache_key] = (now, candles)
            else:
                logger.warning(
                    "Empty candle response for %s %s (%s requested); not caching",
                    product_id, granularity, lookback_candles,
                )

            return candles

        except Exception as e:
            logger.error(f"Error fetching candles for {product_id} ({granularity}): {e}")
            return []

    async def _resolve_scannable_pairs(
        self, db: AsyncSession, bot: Bot, trading_pairs: list, pairs_with_positions: set,
    ) -> Tuple[list, Optional[Dict[str, Any]]]:
        """Narrow a bot's trading pairs to those that should be scanned this
        cycle: drop delisted/stable/disallowed pairs (keeping pairs with open
        positions), then apply the stopped-bot and rebalancer/overweight gates.

        Returns (trading_pairs, early_result); when early_result is not None the
        caller returns it immediately (nothing to scan).
        """
        # Skip configured products Coinbase no longer lists before reaching candle
        # fetches. Existing positions are preserved so they can still be managed.
        available_products = await get_available_trading_products(db)
        if available_products:
            before_count = len(trading_pairs)
            trading_pairs = [
                p for p in trading_pairs
                if p in available_products or p in pairs_with_positions
            ]
            skipped = before_count - len(trading_pairs)
            if skipped:
                logger.warning(
                    "  Skipped %d unavailable/delisted configured pair(s) for %s",
                    skipped, bot.name,
                )
            if not trading_pairs:
                logger.info("  No listed trading pairs to scan after availability filter")
                return trading_pairs, {"action": "skip", "reason": "No listed trading pairs to scan"}

        # Filter out stable/pegged pairs if bot config says to skip them
        skip_stable = bot.strategy_config.get("skip_stable_pairs", True) if bot.strategy_config else True
        if skip_stable:
            from app.services.delisted_pair_monitor import is_stable_pair
            before_count = len(trading_pairs)
            trading_pairs = [
                p for p in trading_pairs
                if not is_stable_pair(p) or p in pairs_with_positions
            ]
            skipped = before_count - len(trading_pairs)
            if skipped:
                logger.info(f"  Skipped {skipped} stable/pegged pairs")

        # Filter pairs by allowed categories (bot-level control)
        # BUT always include pairs with existing positions
        allowed_categories = bot.strategy_config.get("allowed_categories") if bot.strategy_config else None
        if allowed_categories:
            filtered_pairs = await filter_pairs_by_allowed_categories(
                db, trading_pairs, allowed_categories, user_id=bot.user_id
            )
            # Add back any pairs with open positions (must monitor existing positions!)
            trading_pairs = list(set(filtered_pairs) | pairs_with_positions)
            logger.debug(f"After category filter: {len(trading_pairs)} trading pairs: {trading_pairs}")
            if pairs_with_positions - set(filtered_pairs):
                extra = len(pairs_with_positions - set(filtered_pairs))
                logger.info(
                    f"  Including {extra} pairs with open positions"
                    " despite category filter"
                )

        logger.info(
            f"Processing bot: {bot.name} with {len(trading_pairs)} pair(s): {trading_pairs} ({bot.strategy_type})"
        )

        # If bot is stopped, filter to only pairs with open positions (for DCA/exit)
        if not bot.is_active:
            trading_pairs = [p for p in trading_pairs if p in pairs_with_positions]
            logger.info(f"  ⏸️  Bot is STOPPED - filtered to {len(trading_pairs)} pairs with open positions")
            if len(trading_pairs) == 0:
                logger.info("  ℹ️  No open positions to manage - skipping analysis")
                return trading_pairs, {"action": "skip", "reason": "Bot stopped with no open positions"}

        # Rebalancer gate: if the account is rebalancing and this bot's quote
        # currency is overweight, block new base orders by restricting to pairs
        # with existing positions only (DCA safety orders + take-profits still run).
        # Grid bots are exempt — their entry range is planned at creation time.
        if (bot.strategy_type != "grid"
                and bot.account_id is not None
                and trading_pairs):
            # Extract quote currency from the first trading pair (e.g. "BTC-USDC" → "USDC")
            _first_pair = trading_pairs[0] if trading_pairs else ""
            _parts = _first_pair.split("-")
            _quote_cur = _parts[1] if len(_parts) == 2 else None
            # Only act when fresh allocation data is available from the rebalancer.
            # If the cache has expired (e.g., between check intervals), leave the
            # gated state unchanged rather than failing open and dropping the badge.
            _gate_data = _get_account_gate_data(bot.account_id) if _quote_cur else None
            if _gate_data is not None and _quote_cur:
                if _quote_is_overweight(bot.account_id, _quote_cur):
                    before = len(trading_pairs)
                    trading_pairs = [p for p in trading_pairs if p in pairs_with_positions]
                    mark_gated(bot.id)
                    if len(trading_pairs) < before:
                        logger.info(
                            f"  ⏸ Rebalancer gate: {bot.name} — {_quote_cur} is overweight, "
                            f"blocking new base orders ({before - len(trading_pairs)} pair(s) held back)"
                        )
                        # Write a scanner log entry so the user can see gate activity
                        from app.models import ScannerLog
                        db.add(ScannerLog(
                            bot_id=bot.id,
                            product_id=_quote_cur,
                            scan_type="rebalancer_gate",
                            decision="blocked",
                            reason=f"{_quote_cur} overweight — new base orders blocked until rebalanced",
                        ))
                        await db.flush()
                    if not trading_pairs:
                        return trading_pairs, {
                            "action": "skip",
                            "reason": "Rebalancer gate: no open positions to manage",
                        }
                else:
                    # Fresh data says not overweight — clear the gate
                    clear_gated(bot.id)

        # Bot-level rebalancer overweight gate
        # Blocks new base orders when this bot's actual deployed capital exceeds
        # its target allocation + tolerance.  Grid bots and bots with no target are exempt.
        if (bot.bot_rebalancer_enabled
                and bot.strategy_type != "grid"
                and bot.bot_rebalancer_target_pct > 0
                and bot.account_id is not None):
            _group = await get_bot_rebalancer_group(
                db, bot.account_id, bot.get_quote_currency()
            )
            _tolerance = _group.overweight_tolerance_pct if _group else 5.0
            # Utilization is set by process_bot from open positions / reserved.
            # None = unknown (API blip / no reserved) → soft fail-open for this
            # cycle: do not mark overweight permanently; leave pairs unscanned
            # for new-base gate only when util is known and overweight.
            _budget_util = getattr(bot, "_monitor_budget_utilization", None)
            if _budget_util is None:
                logger.warning(
                    f"  ⚠ Bot rebalancer: {bot.name} — utilization unknown, "
                    f"soft fail-open (not blocking new base orders this cycle)"
                )
            else:
                _actual_pct = (
                    float(_budget_util) * (bot.budget_percentage / 100.0)
                    if bot.budget_percentage > 0 else 0.0
                )
                if _actual_pct > bot.bot_rebalancer_target_pct + _tolerance:
                    mark_overweight(bot.id)
                    trading_pairs = [p for p in trading_pairs if p in pairs_with_positions]
                    logger.info(
                        f"  ⏸ Bot rebalancer: {bot.name} is overweight "
                        f"({_actual_pct:.1f}% > target {bot.bot_rebalancer_target_pct:.1f}%"
                        f" + tolerance {_tolerance:.1f}%), blocking new base orders"
                    )
                    if not trading_pairs:
                        return trading_pairs, {
                            "action": "skip",
                            "reason": "Bot rebalancer: overweight — awaiting position wind-down",
                        }
                else:
                    clear_overweight(bot.id)

        return trading_pairs, None

    async def process_bot(self, db: AsyncSession, bot: Bot, skip_ai_analysis: bool = False) -> Dict[str, Any]:
        """
        Process signals for a single bot across all its trading pairs.
        Dispatches to specialized processors based on strategy type and pair count.

        Args:
            db: Database session
            bot: Bot instance to process
            skip_ai_analysis: If True, skip expensive AI analysis and use recent AI opinions from database

        Returns:
            Result dictionary with action/signal info for all pairs
        """
        try:
            logger.debug(f"process_bot() ENTERED for {bot.name}")

            # Bull flag strategy uses a different processing flow
            if bot.strategy_type == "bull_flag":
                return await _process_bull_flag_bot(self, db, bot)
            # Get all trading pairs for this bot (supports multi-pair)
            trading_pairs = bot.get_trading_pairs()
            logger.debug(f"Got {len(trading_pairs)} trading pairs: {trading_pairs}")

            # Get pairs with open positions (always need to monitor these)
            from app.models import Position
            open_pos_query = select(Position).where(Position.bot_id == bot.id, Position.status == "open")
            open_pos_result = await db.execute(open_pos_query)
            open_positions = list(open_pos_result.scalars().all())
            pairs_with_positions = {p.product_id for p in open_positions if p.product_id}

            # Feed bot-rebalancer gate: util of reserved capital from open positions.
            # Reserved must use the same SSOT as the rest of the app (budget_percentage
            # × aggregate via get_reserved_balance), not only legacy reserved_* columns.
            if getattr(bot, "bot_rebalancer_enabled", False):
                from app.trading_engine.position_quote import deployed_quote

                quote = bot.get_quote_currency() if hasattr(bot, "get_quote_currency") else "USD"
                reserved = None
                try:
                    exchange = self.exchange
                    if exchange is not None and hasattr(exchange, "calculate_market_budget"):
                        aggregate = await exchange.calculate_market_budget(quote)
                        if hasattr(bot, "get_reserved_balance"):
                            reserved = bot.get_reserved_balance(aggregate)
                        else:
                            bot_pct = float(getattr(bot, "budget_percentage", 0) or 0)
                            if bot_pct > 0 and aggregate is not None:
                                reserved = float(aggregate) * (bot_pct / 100.0)
                    if reserved is None or float(reserved or 0) <= 0:
                        # Fallback to legacy columns when aggregate unavailable
                        col = (
                            (bot.reserved_btc_balance or 0.0)
                            if quote == "BTC"
                            else (bot.reserved_usd_balance or 0.0)
                        )
                        if col and float(col) > 0:
                            reserved = float(col)
                except Exception as e:
                    logger.warning(
                        "Bot rebalancer: could not compute reserved for %s: %s",
                        bot.name, e,
                    )
                    reserved = None

                if reserved is not None and float(reserved) > 0:
                    total_spent = sum(deployed_quote(p) for p in open_positions)
                    bot._monitor_budget_utilization = (total_spent / float(reserved)) * 100.0
                else:
                    # Truly unknown → soft fail-open in the overweight gate
                    bot._monitor_budget_utilization = None

            trading_pairs, _early = await self._resolve_scannable_pairs(
                db, bot, trading_pairs, pairs_with_positions
            )
            if _early is not None:
                return _early

            if len(trading_pairs) > BOT_PAIR_SLICE_MAX:
                original_pair_count = len(trading_pairs)
                trading_pairs, slice_meta = self._slice_new_entry_pairs(
                    bot_id=bot.id,
                    trading_pairs=trading_pairs,
                    pairs_with_positions=pairs_with_positions,
                    max_new_pairs=BOT_PAIR_SLICE_MAX,
                )
                if slice_meta["pairs_deferred"] > 0:
                    logger.info(
                        "  Fair pair slice: bot=%s account=%s processed=%s/%s "
                        "(open=%s new=%s deferred=%s cursor=%s)",
                        bot.id,
                        bot.account_id,
                        slice_meta["pairs_processed"],
                        original_pair_count,
                        slice_meta["open_position_pairs"],
                        slice_meta["new_pairs_processed"],
                        slice_meta["pairs_deferred"],
                        slice_meta["cursor_next"],
                    )

            # Check if strategy supports batch analysis (AI strategies)
            # Note: For batch mode, we use bot's current config since batch mode only applies to new analysis
            # Individual positions will still use frozen config in process_bot_pair
            logger.debug(f"Getting strategy instance for {bot.strategy_type}...")
            # Inject user_id into strategy config for per-user AI API key lookup
            strategy_config_with_user = {**bot.strategy_config, "user_id": bot.user_id}
            strategy = StrategyRegistry.get_strategy(bot.strategy_type, strategy_config_with_user)
            logger.debug("Strategy instance created")

            supports_batch = hasattr(strategy, "analyze_multiple_pairs_batch") and len(trading_pairs) > 1
            logger.debug(f"Supports batch: {supports_batch}")

            if supports_batch:
                logger.debug("Calling process_bot_batch()...")
                logger.info(f"🚀 Using BATCH analysis mode - {len(trading_pairs)} pairs in 1 API call!")
                result = await _process_bot_batch(self, db, bot, trading_pairs, strategy, skip_ai_analysis)
                logger.debug("process_bot_batch() returned")
                return result
            else:
                logger.info("Using sequential analysis mode")
                # Original sequential processing logic

                # Reuse open_positions from above (already fetched at line 429)
                open_count = len(open_positions)
                max_concurrent_deals = bot.strategy_config.get("max_concurrent_deals", 1)

                if open_count >= max_concurrent_deals:
                    # At max capacity - only analyze pairs with open positions (for DCA/exit signals)
                    pairs_with_positions = {p.product_id for p in open_positions if p.product_id}
                    original_count = len(trading_pairs)
                    trading_pairs = [p for p in trading_pairs if p in pairs_with_positions]
                    logger.info(f"  📊 Bot at max capacity ({open_count}/{max_concurrent_deals} positions)")
                    logger.info(f"  🎯 Analyzing only {len(trading_pairs)} pairs with open positions")
                    if original_count > len(trading_pairs):
                        skipped = original_count - len(trading_pairs)
                        logger.info(
                            f"  ⏭️  Skipping {skipped} pairs without"
                            " positions (no room for new entries)"
                        )
                else:
                    logger.info(f"  📊 Bot below capacity ({open_count}/{max_concurrent_deals} positions)")

                # Process pairs concurrently — each task gets its own DB session.
                # pair_semaphore is sized from self._pair_concurrency (sigmoid-scaled to RAM),
                # capped so bot_concurrency × (1 + pair_concurrency) fits within the DB pool.
                pair_semaphore = asyncio.Semaphore(self._pair_concurrency)
                logger.info(f"  Processing {len(trading_pairs)} pairs (max {self._pair_concurrency} concurrent)")

                async def _process_pair_task(product_id: str) -> tuple[str, dict]:
                    async with pair_semaphore:
                        async with async_session_maker() as pair_db:
                            try:
                                # Publish the watchdog deadline task-locally so buy
                                # paths can defer entries that can't finalize in the
                                # remaining budget (wait_for's inner task copies this
                                # context at creation). Sells never defer.
                                pair_deadline_ctx.set(
                                    asyncio.get_running_loop().time() + PAIR_TASK_TIMEOUT_SECONDS
                                )
                                result = await asyncio.wait_for(
                                    _process_bot_pair(
                                        self, pair_db, bot, product_id,
                                        skip_ai_analysis=skip_ai_analysis,
                                        open_positions_count=open_count,
                                    ),
                                    timeout=PAIR_TASK_TIMEOUT_SECONDS,
                                )
                            except asyncio.TimeoutError:
                                logger.warning(
                                    f"  ⏱ Pair task timed out after {PAIR_TASK_TIMEOUT_SECONDS}s: {product_id}"
                                )
                                result = {"error": f"pair task timed out after {PAIR_TASK_TIMEOUT_SECONDS}s"}
                            except Exception as e:
                                logger.error(f"  Error processing {product_id}: {e}")
                                result = {"error": str(e)}
                            await asyncio.sleep(compute_pair_processing_delay())
                            return product_id, result

                task_list = [_process_pair_task(pid) for pid in trading_pairs]
                pair_results = await asyncio.gather(*task_list, return_exceptions=True)

                results = {}
                for item in pair_results:
                    if isinstance(item, Exception):
                        logger.error(f"  Pair task raised unexpected exception: {item}")
                    else:
                        product_id, result = item
                        results[product_id] = result

                return results

        except Exception as e:
            logger.error(f"Error processing bot {bot.name}: {e}", exc_info=True)
            return {"error": str(e)}

    async def log_ai_decision(
        self, db: AsyncSession, bot: Bot, product_id: str,
        signal_data: Dict[str, Any], pair_data: Dict[str, Any],
        open_positions: List = None
    ):
        """Log AI decision to database and return the log entry"""
        try:
            from app.models import AIBotLog

            logger.info(
                f"  📝 Logging AI decision for Bot #{bot.id} {product_id}:"
                f" {signal_data.get('signal_type')}"
                f" ({signal_data.get('confidence')}%)"
            )
            if logger.isEnabledFor(logging.DEBUG):
                import traceback
                stack = "".join(traceback.format_stack()[-5:-1])
                logger.debug(f"  Call stack:\n{stack}")

            # Extract only additional context (avoid duplicating fields already in columns)
            additional_context = signal_data.get("context", {})  # Get nested context if exists
            if not additional_context and isinstance(signal_data, dict):
                # Build minimal context from signal_data, excluding fields that have dedicated columns
                excluded_fields = {"reasoning", "signal_type", "confidence"}
                additional_context = {k: v for k, v in signal_data.items() if k not in excluded_fields}

            # Determine position status from open positions
            position_status = "none"
            existing_position = None
            if open_positions:
                existing_position = next((p for p in open_positions if p.product_id == product_id), None)
                if existing_position:
                    position_status = existing_position.status  # "open" or "closed"

            log_entry = AIBotLog(
                bot_id=bot.id,
                thinking=signal_data.get("reasoning", ""),
                decision=signal_data.get("signal_type", "hold"),
                confidence=signal_data.get("confidence", 0),
                current_price=pair_data.get("current_price"),
                position_status=position_status,
                position_id=existing_position.id if existing_position else None,
                product_id=product_id,
                context=additional_context,  # Only store additional context, not duplicate fields
            )
            db.add(log_entry)
            # Don't flush here - let the session commit handle it to avoid greenlet async issues
            return log_entry

        except Exception as e:
            logger.error(f"Error logging AI decision for {product_id}: {e}")
            # Don't rollback here - let the outer transaction handle it
            # Rolling back mid-batch corrupts the async session state
            return None

    async def execute_trading_logic(
        self, db: AsyncSession, bot: Bot, product_id: str, signal_data: Dict[str, Any], pair_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Execute trading logic for a single pair based on AI signal"""
        # Reuse existing process_bot_pair logic but with pre-analyzed signal
        # This avoids code duplication
        # Pass commit=False to prevent mid-batch commits that corrupt the session
        return await _process_bot_pair(
            self, db, bot, product_id, pre_analyzed_signal=signal_data, pair_data=pair_data, commit=False
        )

    async def _process_single_bot(
        self, bot_id: int, bot_name: str, needs_ai_analysis: bool, bot_check_interval: int = None,
    ) -> None:
        """
        Process a single bot with its own DB session and exchange context.

        Designed to run as a concurrent task — each invocation gets its own
        DB session and sets the exchange client via contextvars so that
        self.exchange returns the correct client for this bot. The caller
        owns bot-concurrency semaphore acquisition so queued bots do not burn
        their processing timeout before they start.
        """
        async with async_session_maker() as db:
            try:
                # Re-fetch bot in this task's session. The scheduler's parent
                # session is intentionally closed before concurrent work starts.
                result = await db.execute(select(Bot).where(Bot.id == bot_id))
                local_bot = result.scalar_one_or_none()
                if not local_bot:
                    logger.warning(f"Bot {bot_id} not found in DB")
                    return

                # Get exchange client for this bot (per-user/per-account)
                exchange = await self.get_exchange_for_bot(db, local_bot)
                if not exchange:
                    logger.warning(
                        f"No exchange client for bot {local_bot.name}"
                        f" (account_id={local_bot.account_id})"
                    )
                    return

                # Set exchange in task-local context (each asyncio.Task gets its own copy)
                _ctx_exchange.set(exchange)

                # Set per-task slippage simulation flag for paper trading
                simulate_slippage_ctx.set(
                    (local_bot.strategy_config or {}).get('simulate_slippage', False)
                )

                # Tag any real-money order placed during this bot's run with
                # the initiating subsystem (consumed by realmoney_audit).
                set_subsystem(f"bot:{local_bot.strategy_type}:{local_bot.id}")

                # Update timestamp BEFORE processing to prevent race condition
                local_bot.last_signal_check = utcnow()
                if needs_ai_analysis:
                    local_bot.last_ai_check = utcnow()
                await db.commit()

                logger.debug(f"Calling process_bot for {local_bot.name} (AI: {needs_ai_analysis})...")
                await self.process_bot(db, local_bot, skip_ai_analysis=not needs_ai_analysis)
                logger.debug(f"Finished processing {local_bot.name}")

                # Calculate and store next check time (aligned to candle boundaries)
                if bot_check_interval is None:
                    bot_check_interval = calculate_bot_check_interval(local_bot.strategy_config or {})
                current_timestamp = int(utcnow().timestamp())
                next_check_timestamp = next_check_time_aligned(bot_check_interval, current_timestamp)
                self._bot_next_check[bot_id] = next_check_timestamp
                next_check_in = next_check_timestamp - current_timestamp
                logger.debug(
                    f"📅 {local_bot.name}: Next check in {next_check_in}s "
                    f"(interval: {bot_check_interval}s, aligned to candle close)"
                )

            except Exception as e:
                logger.error(f"Error processing bot {bot_name}: {e}", exc_info=True)

    async def monitor_loop(self):
        """Main monitoring loop for all active bots"""
        logger.info("monitor_loop() ENTERED - starting multi-bot monitor loop")
        # Note: self.running is set to True in start() to prevent race conditions

        while self.running:
            loop_started_at = time.perf_counter()
            logger.debug(f"Monitor loop iteration, self.running={self.running}")
            # Recompute concurrency from current available RAM each cycle.
            # Sigmoid scaling keeps us within DB pool budget while adapting to
            # memory pressure or hardware upgrades without manual config changes.
            new_bot, new_pair = compute_dynamic_concurrency()
            if (new_bot, new_pair) != (self._bot_concurrency, self._pair_concurrency):
                logger.info(
                    f"Concurrency adjusted: bot {self._bot_concurrency}→{new_bot}, "
                    f"pair {self._pair_concurrency}→{new_pair}"
                )
                self._bot_concurrency = new_bot
                self._pair_concurrency = new_pair
                self._bot_semaphore = asyncio.Semaphore(self._bot_concurrency)
            try:
                # (bot_id, bot_name, needs_ai_analysis, bot_check_interval, task_timeout)
                bots_to_process: List[tuple] = []
                active_bot_ids: set[int] = set()
                active_pairs: set[tuple] = set()
                all_active_pairs: set[str] = set()
                has_active_bots = False

                async with async_session_maker() as db:
                    # Get all active bots
                    logger.debug("Calling get_active_bots()...")
                    bots = await self.get_active_bots(db)
                    logger.debug(f"Got {len(bots)} bots from get_active_bots()")

                    if not bots:
                        logger.warning("No active bots to monitor")
                    else:
                        has_active_bots = True
                        logger.debug(f"Monitoring {len(bots)} active bot(s)")

                        # On first iteration after restart, stagger bots to avoid
                        # SQLite lock contention from all bots writing at once.
                        if not self._bot_next_check and len(bots) > 5:
                            current_ts = int(utcnow().timestamp())
                            for i, bot in enumerate(bots):
                                # Spread bots across the first 30 seconds (groups of 5 every 2s)
                                delay = (i // 5) * 2
                                self._bot_next_check[bot.id] = current_ts + delay
                            logger.info(
                                f"Staggered {len(bots)} bots across "
                                f"{(len(bots) // 5) * 2}s to reduce startup DB contention"
                            )

                        # Determine which bots are due for processing. Build a
                        # scalar work list so the parent DB session can close
                        # before the expensive per-bot/pair tasks run.
                        bot_ids = [bot.id for bot in bots]
                        account_ids = [bot.account_id for bot in bots if bot.account_id is not None]
                        open_position_pairs_by_bot_account: dict[tuple[int, int], set[str]] = {}
                        if bot_ids and account_ids:
                            open_pos_result = await db.execute(
                                select(Position.bot_id, Position.account_id, Position.product_id)
                                .where(
                                    Position.status == "open",
                                    Position.bot_id.in_(bot_ids),
                                    Position.account_id.in_(account_ids),
                                    Position.product_id.is_not(None),
                                )
                            )
                            for bot_id, account_id, product_id in open_pos_result.all():
                                open_position_pairs_by_bot_account.setdefault(
                                    (bot_id, account_id), set(),
                                ).add(product_id)

                        for bot in bots:
                            try:
                                logger.debug(f"Checking bot: {bot.name} (ID: {bot.id})")

                                # Phase 2 Optimization: Smart check scheduling
                                bot_check_interval = calculate_bot_check_interval(bot.strategy_config or {})
                                current_timestamp = int(utcnow().timestamp())

                                # Check if this bot is due for a check
                                if bot.id in self._bot_next_check:
                                    next_check = self._bot_next_check[bot.id]
                                    if current_timestamp < next_check:
                                        seconds_until = next_check - current_timestamp
                                        logger.debug(
                                            f"Skipping {bot.name} - not due yet "
                                            f"(next check in {seconds_until}s, interval: {bot_check_interval}s)"
                                        )
                                        continue

                                # Determine if we need AI analysis
                                ai_check_interval = bot.check_interval_seconds or self.interval_seconds
                                needs_ai_analysis = True
                                now = utcnow()

                                if bot.last_ai_check:
                                    time_since_last_ai_check = (now - bot.last_ai_check).total_seconds()
                                    if time_since_last_ai_check < ai_check_interval:
                                        needs_ai_analysis = False
                                        logger.debug(
                                            f"{bot.name}: Technical-only check "
                                            f"(last AI: {time_since_last_ai_check:.0f}s ago, "
                                            f"AI interval: {ai_check_interval}s, "
                                            f"candle interval: {bot_check_interval}s)"
                                        )
                                    else:
                                        logger.debug(
                                            f"{bot.name}: Full check with AI analysis "
                                            f"(AI: {ai_check_interval}s, candle: {bot_check_interval}s)"
                                        )
                                else:
                                    logger.debug(
                                        f"{bot.name}: First-time AI analysis "
                                        f"(candle interval: {bot_check_interval}s)"
                                    )

                                # Budget the bot's wall clock from its real slice-bounded
                                # workload (wide bots at low pair concurrency legitimately
                                # exceed a flat 300s — see compute_bot_task_timeout).
                                task_timeout = compute_bot_task_timeout(
                                    pair_count=len(bot.get_trading_pairs()),
                                    max_concurrent_deals=int(
                                        (bot.strategy_config or {}).get("max_concurrent_deals", 1) or 1
                                    ),
                                    pair_concurrency=self._pair_concurrency,
                                    open_position_pair_count=len(
                                        open_position_pairs_by_bot_account.get((bot.id, bot.account_id), set())
                                    ),
                                )
                                bots_to_process.append(
                                    (bot.id, bot.name, needs_ai_analysis, bot_check_interval, task_timeout)
                                )
                            except Exception as e:
                                logger.error(f"Error scheduling bot {bot.name}: {e}")
                                continue

                        # Snapshot active IDs/pairs while ORM relationships are
                        # still attached; pruning happens after the session closes.
                        active_bot_ids = {b.id for b in bots}
                        for b in bots:
                            for p in b.get_trading_pairs():
                                active_pairs.add((b.id, p))
                                all_active_pairs.add(p)

                # Process bots concurrently only after the scheduler's parent
                # session has closed. Each bot task opens its own short-lived
                # session and each pair task still uses its own isolated session.
                if bots_to_process:
                    logger.debug(
                        f"Processing {len(bots_to_process)} bot(s) concurrently "
                        f"(max {self._bot_concurrency} parallel)"
                    )

                    async def _run_bot_task(bot_id, bot_name, needs_ai, bot_check_interval, task_timeout):
                        async with self._bot_semaphore:
                            try:
                                await asyncio.wait_for(
                                    self._process_single_bot(
                                        bot_id, bot_name, needs_ai,
                                        bot_check_interval=bot_check_interval,
                                    ),
                                    timeout=task_timeout,
                                )
                            except asyncio.TimeoutError:
                                logger.warning(
                                    f"⏱ Bot task timed out after {task_timeout}s (budgeted): "
                                    f"bot-{bot_id}-{bot_name}"
                                )

                    tasks = [
                        asyncio.create_task(
                            _run_bot_task(
                                bot_id, bot_name, needs_ai, bot_check_interval, task_timeout,
                            ),
                            name=f"bot-{bot_id}-{bot_name}"
                        )
                        for bot_id, bot_name, needs_ai, bot_check_interval, task_timeout in bots_to_process
                    ]
                    await asyncio.gather(*tasks, return_exceptions=True)
                    logger.debug(f"Finished processing {len(bots_to_process)} bot(s)")

                if has_active_bots:
                    # Prune stale entries from unbounded caches

                    # Prune _previous_indicators_cache
                    stale_indicator_keys = [
                        k for k in self._previous_indicators_cache
                        if k not in active_pairs
                    ]
                    for k in stale_indicator_keys:
                        del self._previous_indicators_cache[k]
                    if stale_indicator_keys:
                        logger.debug(
                            f"Pruned {len(stale_indicator_keys)} stale "
                            "entries from indicators cache"
                        )

                    # Prune _bot_next_check for deleted/deactivated bots
                    stale_schedule_keys = [
                        bid for bid in self._bot_next_check
                        if bid not in active_bot_ids
                    ]
                    for bid in stale_schedule_keys:
                        del self._bot_next_check[bid]
                    stale_pair_cursor_keys = [
                        bid for bid in self._bot_pair_scan_cursor
                        if bid not in active_bot_ids
                    ]
                    for bid in stale_pair_cursor_keys:
                        del self._bot_pair_scan_cursor[bid]

                    # Prune _candle_cache for pairs no longer tracked by any bot
                    # Cache keys are "product:granularity:lookback"; the
                    # product id is the FIRST segment. (rsplit(":",1)[0] left
                    # "product:granularity", which never matched the bare
                    # product in all_active_pairs, so the cache was pruned
                    # entirely every cycle → a fresh fetch per pair per tick.)
                    stale_candle_keys = [
                        k for k in self._candle_cache
                        if k.split(":", 1)[0] not in all_active_pairs
                    ]
                    for k in stale_candle_keys:
                        del self._candle_cache[k]
                        self._candle_fetch_locks.pop(k, None)
                    if stale_candle_keys:
                        logger.debug(
                            f"Pruned {len(stale_candle_keys)} stale "
                            "entries from candle cache"
                        )

                record_server_timing("TRADER", "monitor_loop", (time.perf_counter() - loop_started_at) * 1000)

                # Wait for next interval - check frequently so bots with short intervals are responsive
                logger.debug("Sleeping 10 seconds before next iteration...")
                await asyncio.sleep(10)  # Check every 10 seconds for bots that need processing

            except asyncio.CancelledError:
                logger.info("Monitor loop cancelled — exiting cleanly")
                raise  # propagate so the task is marked cancelled
            except Exception as e:
                if is_db_corruption_error(e):
                    logger.warning(f"Database corruption in monitor loop; retrying next cycle: {e}")
                else:
                    logger.error(f"Error in monitor loop: {e}", exc_info=True)
                record_server_timing("TRADER", "monitor_loop", (time.perf_counter() - loop_started_at) * 1000)
                # Wait a bit before retrying
                await asyncio.sleep(10)

        logger.info("Multi-bot monitor loop EXITED")
        logger.info("Multi-bot monitor stopped")

    def start(self):
        """Start the monitoring task (synchronous - for backward compatibility)"""
        if not self.running:
            self.running = True  # Set IMMEDIATELY to prevent race condition (double-start)
            self.task = asyncio.create_task(self.monitor_loop())
            # Start order monitor alongside bot monitor (if available)
            if self.order_monitor:
                asyncio.create_task(self.order_monitor.start())
            logger.info("Multi-bot monitor task started")
        else:
            logger.warning("Monitor already running, ignoring duplicate start() call")

    async def start_async(self):
        """Start the monitoring task (async - preferred method)"""
        logger.debug(f"start_async() called, self.running={self.running}")
        if not self.running:
            logger.debug("Setting self.running=True and creating tasks")
            self.running = True  # Set IMMEDIATELY to prevent race condition (double-start)
            self.task = asyncio.create_task(self.monitor_loop())
            # Start order monitor alongside bot monitor (if available)
            if self.order_monitor:
                asyncio.create_task(self.order_monitor.start())
            logger.info("Multi-bot monitor task started")
            # Give the task a moment to actually start
            await asyncio.sleep(0.1)
            logger.debug("Multi-bot monitor loop should be running now")
        else:
            logger.warning("Monitor already running, ignoring duplicate start() call")

    async def stop(self):
        """Stop the monitoring task.

        Cancels the monitor loop task so shutdown completes in seconds instead
        of waiting for the current cycle to finish (which can take 20+ seconds
        due to reconciliation and exchange API calls).
        """
        self.running = False
        # Stop order monitor (if available)
        if self.order_monitor:
            await self.order_monitor.stop()
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            logger.info("Multi-bot monitor task stopped")

    async def get_status(self) -> Dict[str, Any]:
        """Get monitor status"""
        try:
            async with async_session_maker() as db:
                bots = await self.get_active_bots(db)
                return {
                    "running": self.running,
                    "interval_seconds": self.interval_seconds,
                    "active_bots": len(bots),
                    "bots": [
                        {
                            "id": bot.id,
                            "name": bot.name,
                            "product_ids": (pairs := bot.get_trading_pairs()),  # Multi-pair support
                            "product_id": pairs[0] if pairs else None,  # Legacy compatibility
                            "strategy": bot.strategy_type,
                            "last_check": bot.last_signal_check.isoformat() if bot.last_signal_check else None,
                        }
                        for bot in bots
                    ],
                }
        except Exception as e:
            logger.error(f"Error getting status: {e}")
            return {"running": self.running, "interval_seconds": self.interval_seconds, "error": str(e)}
