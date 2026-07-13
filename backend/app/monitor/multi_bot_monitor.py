"""
Multi-Bot Price Monitor

Monitors prices for all active bots and processes signals using their configured strategies.

Processing logic is split into focused modules:
- monitor/batch_analyzer.py    - process_bot_batch() for AI batch analysis
- monitor/pair_processor.py    - process_bot_pair() for single pair processing
- monitor/bull_flag_processor.py - process_bull_flag_bot() for bull flag strategy
- monitor/candle_cache.py      - CandleCacheMixin (candle fetch + TTL cache)
- monitor/scannable_pairs.py   - ScannablePairsMixin (pair filters + gates + fair slice)
- monitor/bot_runner.py        - BotRunnerMixin (per-bot dispatch/processing)
"""

import asyncio
from app.utils.timeutil import utcnow
import logging
import time
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.utils.db_corruption import is_db_corruption_error

from app.constants import (
    CANDLE_CACHE_DEFAULT_TTL,
    CANDLE_CACHE_TTL,
    compute_bot_task_timeout,
    compute_dynamic_concurrency,
)
from app.database import async_session_maker
from app.exchange_clients.base import ExchangeClient
from app.models import Bot, Position
from app.monitor.bot_runner import BotRunnerMixin, _ctx_exchange
from app.monitor.batch_analyzer import _BATCH_TIMEFRAMES
from app.monitor.candle_cache import CandleCacheMixin
from app.monitor.scannable_pairs import ScannablePairsMixin
from app.performance_metrics import record_server_timing
from app.services.exchange_paper import exchange_is_paper
from app.strategies import StrategyRegistry
from app.utils.candle_utils import calculate_bot_check_interval, get_timeframes_for_phases

logger = logging.getLogger(__name__)

# Module-level reference to the active monitor instance (set in __init__)
_active_monitor_instance: Optional["MultiBotMonitor"] = None


def clear_monitor_exchange_cache(account_id: Optional[int] = None):
    """Clear the monitor's exchange client cache (called when credentials change)."""
    if _active_monitor_instance is None:
        return
    if account_id is not None:
        _active_monitor_instance._exchange_cache.pop(account_id, None)
    else:
        _active_monitor_instance._exchange_cache.clear()


_INDICATOR_WARMUP_LOOKBACKS: Dict[str, int] = {
    "ONE_MINUTE": 200,
    "THREE_MINUTE": 200,
    "FIVE_MINUTE": 200,
    "TEN_MINUTE": 150,
    "FIFTEEN_MINUTE": 150,
    "THIRTY_MINUTE": 100,
    "ONE_HOUR": 100,
    "TWO_HOUR": 100,
    "FOUR_HOUR": 100,
    "SIX_HOUR": 100,
    "ONE_DAY": 100,
}


def _build_candle_warmup_requests(bot: Bot, trading_pairs: List[str]) -> Dict[tuple[str, str], int]:
    """Return deduped candle warm-up requests for a due bot."""
    if bot.strategy_type == "bull_flag" or not trading_pairs:
        return {}

    config = bot.strategy_config or {}
    strategy = StrategyRegistry.get_strategy(bot.strategy_type, {**config, "user_id": bot.user_id})
    requests: Dict[tuple[str, str], int] = {}

    def _add_timeframe(product_id: str, granularity: str, lookback: int) -> None:
        key = (product_id, granularity)
        requests[key] = max(requests.get(key, 0), lookback)

    def _add_for_pairs(timeframes: List[str], lookback_map: Dict[str, int], fallback_lookback: int = 100) -> None:
        for product_id in trading_pairs:
            for granularity in timeframes:
                _add_timeframe(product_id, granularity, lookback_map.get(granularity, fallback_lookback))

    if hasattr(strategy, "analyze_multiple_pairs_batch") and len(trading_pairs) > 1:
        _add_for_pairs([granularity for granularity, _lookback in _BATCH_TIMEFRAMES], dict(_BATCH_TIMEFRAMES))
        return requests

    phases = ["base_order_conditions", "safety_order_conditions", "take_profit_conditions"]
    phase_timeframes = get_timeframes_for_phases(config, phases)
    if config.get("indicators") or any(config.get(phase) for phase in phases):
        if not phase_timeframes and config.get("timeframe"):
            phase_timeframes = [config["timeframe"]]
        _add_for_pairs(phase_timeframes, _INDICATOR_WARMUP_LOOKBACKS)
        return requests

    legacy_timeframe = config.get("timeframe", "FIVE_MINUTE")
    _add_for_pairs([legacy_timeframe], {})
    return requests


class MultiBotMonitor(CandleCacheMixin, ScannablePairsMixin, BotRunnerMixin):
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
        self._candle_cache: Dict[str, tuple] = {}  # product_id:granularity -> (timestamp, candles, lookback)
        # Short-lived negative cache for empty candle responses. This keeps
        # dead markets from being re-queried every cycle while still retrying
        # soon if candles start appearing again.
        self._empty_candle_cache: Dict[str, float] = {}
        # Lightweight live pair-quality score keyed by product_id. Higher
        # scores mean the pair has been producing more empty candle windows
        # recently, so the fair slice can deprioritize it.
        self._pair_quality_cache: Dict[str, Dict[str, Any]] = {}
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
        # Per-bot carry-forward queue for pairs that timed out in the previous
        # cycle. These get retried ahead of the normal fair slice so hot pairs
        # are not stranded behind broad scan breadth.
        self._timed_out_pair_priority: Dict[int, List[str]] = {}
        self._timeout_retry_only_last_cycle: set[int] = set()

        # Per-cycle observability for scan fairness and candle cache behavior.
        self._monitor_cycle_metrics: Dict[str, int] = self._empty_monitor_cycle_metrics()
        self._monitor_cycle_unique_pairs_seen: set[str] = set()
        self._last_monitor_cycle_summary: Dict[str, Any] = {}
        self._last_monitor_cycle_finished_at: Optional[str] = None
        # Per-cycle snapshot of prefetched candle bundles keyed by product_id.
        self._cycle_market_data_cache: Dict[str, Dict[str, Any]] = {}

    def cleanup_caches(self) -> dict:
        """Evict expired/stale entries from all in-memory caches. Returns counts."""
        now = utcnow().timestamp()

        # Candle cache — remove expired entries (and their fetch locks). Use the
        # PER-GRANULARITY TTL so still-valid hourly/daily candles are not evicted
        # early and forced to refetch needlessly.
        stale_candles = []
        for k, cached_entry in self._candle_cache.items():
            ts = cached_entry[0]
            parts = k.split(":")
            granularity = parts[1] if len(parts) >= 2 else ""
            if now - ts > CANDLE_CACHE_TTL.get(granularity, CANDLE_CACHE_DEFAULT_TTL):
                stale_candles.append(k)
        for k in stale_candles:
            del self._candle_cache[k]
            self._candle_fetch_locks.pop(k, None)

        now_monotonic = time.monotonic()
        stale_empty_candles = [
            k for k, expiry in self._empty_candle_cache.items()
            if now_monotonic >= expiry
        ]
        for k in stale_empty_candles:
            del self._empty_candle_cache[k]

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
        stale_timeout_priorities = [
            bot_id for bot_id in self._timed_out_pair_priority
            if bot_id not in active_bot_ids
        ] if active_bot_ids else []
        for bot_id in stale_timeout_priorities:
            del self._timed_out_pair_priority[bot_id]
            self._timeout_retry_only_last_cycle.discard(bot_id)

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
            "empty_candles_evicted": len(stale_empty_candles),
            "empty_candles_remaining": len(self._empty_candle_cache),
            "pair_quality_remaining": len(self._pair_quality_cache),
            "indicators_evicted": len(stale_indicators),
            "indicators_remaining": len(self._previous_indicators_cache),
            "pair_cursors_evicted": len(stale_pair_cursors),
            "pair_cursors_remaining": len(self._bot_pair_scan_cursor),
            "timeout_priority_evicted": len(stale_timeout_priorities),
            "timeout_priority_remaining": len(self._timed_out_pair_priority),
            "exchange_evicted": len(stale_exchange),
            "exchange_remaining": len(self._exchange_cache),
            "bot_next_check": len(self._bot_next_check),
        }

    def _empty_monitor_cycle_metrics(self) -> Dict[str, int]:
        return {
            "bots_due": 0,
            "bots_scanned": 0,
            "pair_scans_requested": 0,
            "pair_scans_processed": 0,
            "pair_scans_deferred": 0,
            "pair_scans_open_position": 0,
            "candle_cache_hits": 0,
            "candle_cache_empty_hits": 0,
            "candle_cache_slice_hits": 0,
            "candle_cache_misses": 0,
            "candle_cache_fresh_fetches": 0,
        }

    def _record_pair_quality(self, product_id: str, *, empty: bool, granularity: Optional[str] = None) -> None:
        """Update the live pair-quality score for a product.

        Higher scores mean the product has been returning more empty candle
        windows recently, so it should be scanned later within the fair slice.
        """
        stats = self._pair_quality_cache.get(product_id)
        if stats is None:
            stats = {
                "score": 0.0,
                "empty_hits": 0,
                "successful_hits": 0,
                "last_granularity": None,
                "last_updated_at": None,
            }
        score = float(stats.get("score", 0.0) or 0.0)
        observed = 1.0 if empty else 0.0
        score = (score * 0.8) + (observed * 0.2)
        stats["score"] = min(1.0, max(0.0, score))
        stats["last_granularity"] = granularity
        stats["last_updated_at"] = utcnow().isoformat()
        if empty:
            stats["empty_hits"] = int(stats.get("empty_hits", 0) or 0) + 1
        else:
            stats["successful_hits"] = int(stats.get("successful_hits", 0) or 0) + 1
        self._pair_quality_cache[product_id] = stats

    def _reset_monitor_cycle_metrics(self, bots_due: int) -> None:
        self._monitor_cycle_metrics = self._empty_monitor_cycle_metrics()
        self._monitor_cycle_metrics["bots_due"] = max(0, bots_due)
        self._monitor_cycle_unique_pairs_seen = set()

    def _record_monitor_cycle_metrics(
        self,
        *,
        pairs_requested: int,
        pairs_processed: int,
        pairs_deferred: int,
        open_position_pairs: int,
        pair_ids: Optional[List[str]] = None,
    ) -> None:
        stats = getattr(self, "_monitor_cycle_metrics", None)
        if not isinstance(stats, dict):
            return
        stats["bots_scanned"] += 1
        stats["pair_scans_requested"] += max(0, pairs_requested)
        stats["pair_scans_processed"] += max(0, pairs_processed)
        stats["pair_scans_deferred"] += max(0, pairs_deferred)
        stats["pair_scans_open_position"] += max(0, open_position_pairs)
        if pair_ids:
            self._monitor_cycle_unique_pairs_seen.update(p for p in pair_ids if p)

    def _record_monitor_cycle_candle_cache(
        self,
        *,
        hit: bool | None = None,
        empty_hit: bool = False,
        slice_hit: bool = False,
        fresh_fetch: bool = False,
    ) -> None:
        stats = getattr(self, "_monitor_cycle_metrics", None)
        if not isinstance(stats, dict):
            return
        if hit is True:
            stats["candle_cache_hits"] += 1
        elif hit is False:
            stats["candle_cache_misses"] += 1
        if empty_hit:
            stats["candle_cache_empty_hits"] += 1
        if slice_hit:
            stats["candle_cache_slice_hits"] += 1
        if fresh_fetch:
            stats["candle_cache_fresh_fetches"] += 1

    def _log_monitor_cycle_metrics(self, bots_processed: int) -> None:
        stats = getattr(self, "_monitor_cycle_metrics", None)
        if not isinstance(stats, dict):
            return
        finished_at = utcnow().isoformat()
        self._last_monitor_cycle_summary = {
            **stats,
            "bots_processed": max(0, bots_processed),
            "unique_pairs_seen": len(getattr(self, "_monitor_cycle_unique_pairs_seen", set())),
            "empty_candles_remaining": len(self._empty_candle_cache),
            "pair_quality_tracked": len(self._pair_quality_cache),
            "finished_at": finished_at,
        }
        self._last_monitor_cycle_finished_at = finished_at
        logger.info(
            "  📊 Cycle summary: bots=%s/%s scanned, pairs=%s requested -> %s processed"
            " (%s open-position, %s deferred, %s unique), candle cache=%s hits / %s misses"
            " / %s empty hits / %s fresh fills / %s slice reuses, empty-candle cache=%s, pair-quality=%s",
            bots_processed,
            stats.get("bots_due", 0),
            stats.get("pair_scans_requested", 0),
            stats.get("pair_scans_processed", 0),
            stats.get("pair_scans_open_position", 0),
            stats.get("pair_scans_deferred", 0),
            len(getattr(self, "_monitor_cycle_unique_pairs_seen", set())),
            stats.get("candle_cache_hits", 0),
            stats.get("candle_cache_misses", 0),
            stats.get("candle_cache_empty_hits", 0),
            stats.get("candle_cache_fresh_fetches", 0),
            stats.get("candle_cache_slice_hits", 0),
            len(self._empty_candle_cache),
            len(self._pair_quality_cache),
        )

    async def get_exchange_for_bot(self, db: AsyncSession, bot: Bot) -> Optional[ExchangeClient]:
        """
        Get the exchange client for a specific bot based on its account.

        Args:
            db: Database session
            bot: The bot to get exchange for

        Returns:
            ExchangeClient or None if no account/credentials configured
        """
        # local import: breaks cycle with app.services.exchange_service — do NOT lift to top-level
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
                bots_to_process, candle_warmup_requests = await self._collect_due_bots(db, bots)
                logger.info(
                    "  🧭 Monitor cycle prep: due_bots=%s warmup_requests=%s pair_concurrency=%s bot_concurrency=%s",
                    len(bots_to_process),
                    len(candle_warmup_requests),
                    self._pair_concurrency,
                    self._bot_concurrency,
                )

                if candle_warmup_requests:
                    await self._warm_candle_cache_for_cycle(
                        db,
                        bots,
                        candle_warmup_requests,
                    )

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
                    await self._run_bot_wave(bots_to_process)

                if has_active_bots:
                    self._prune_monitor_caches(active_bot_ids, active_pairs, all_active_pairs)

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

    async def _collect_due_bots(
        self, db: AsyncSession, bots: List[Bot]
    ) -> tuple[List[tuple], Dict[tuple[str, str], int]]:
        """Build the (bot_id, name, needs_ai, interval, timeout) work list of bots
        due this cycle — scalars only, so the parent session can close first."""
        bots_to_process: List[tuple] = []
        warmup_requests: Dict[tuple[str, str], int] = {}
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
                bot_open_pairs = open_position_pairs_by_bot_account.get((bot.id, bot.account_id), set())
                bot_pairs = bot.get_trading_pairs()
                if bot_open_pairs or bot_pairs:
                    bot_warmup_requests = _build_candle_warmup_requests(bot, bot_pairs)
                    for key, lookback in bot_warmup_requests.items():
                        warmup_requests[key] = max(warmup_requests.get(key, 0), lookback)
            except Exception as e:
                logger.error(f"Error scheduling bot {bot.name}: {e}")
                continue
        return bots_to_process, warmup_requests

    async def _warm_candle_cache_for_cycle(
        self,
        db: AsyncSession,
        bots: List[Bot],
        warmup_requests: Dict[tuple[str, str], int],
    ) -> None:
        """Preload shared candle cache entries needed by due bots."""
        if not warmup_requests:
            return

        exchange = self._fallback_exchange or self._current_exchange
        if exchange is None:
            for bot in bots:
                if bot.account_id is None:
                    continue
                exchange = await self.get_exchange_for_bot(db, bot)
                if exchange is not None:
                    break
        if exchange is None:
            logger.debug("Skipping candle warm-up: no exchange client available")
            return

        self._cycle_market_data_cache = {}
        warmup_concurrency = max(1, min(8, self._pair_concurrency * 2))
        warmup_semaphore = asyncio.Semaphore(warmup_concurrency)
        requests = list(warmup_requests.items())
        logger.info(
            "Warming shared candle cache for %s unique request(s) across %s bot(s) "
            "(max %s concurrent)",
            len(requests),
            len(bots),
            warmup_concurrency,
        )

        previous_exchange = self._current_exchange
        self._current_exchange = exchange
        try:
            async def _warm_request(product_id: str, granularity: str, lookback_candles: int) -> None:
                async with warmup_semaphore:
                    await self.get_candles_cached(
                        product_id=product_id,
                        granularity=granularity,
                        lookback_candles=lookback_candles,
                    )

            await asyncio.gather(*[
                _warm_request(product_id, granularity, lookback)
                for (product_id, granularity), lookback in requests
            ], return_exceptions=True)
            product_requests: Dict[str, List[tuple[str, int]]] = {}
            for (product_id, granularity), lookback in requests:
                product_requests.setdefault(product_id, []).append((granularity, lookback))

            candle_priority = (
                "ONE_MINUTE",
                "THREE_MINUTE",
                "FIVE_MINUTE",
                "TEN_MINUTE",
                "FIFTEEN_MINUTE",
                "THIRTY_MINUTE",
                "ONE_HOUR",
                "TWO_HOUR",
                "FOUR_HOUR",
                "SIX_HOUR",
                "ONE_DAY",
            )
            for product_id, granularity_requests in product_requests.items():
                candles_by_timeframe: Dict[str, Any] = {}
                current_price = 0.0
                primary_candles: List[Dict[str, Any]] = []
                for granularity, _lookback in granularity_requests:
                    cache_key = f"{product_id}:{granularity}"
                    cached_entry = self._candle_cache.get(cache_key)
                    if not cached_entry:
                        continue
                    cached_candles = cached_entry[1]
                    if not cached_candles:
                        continue
                    candles_by_timeframe[granularity] = cached_candles
                    if not primary_candles:
                        primary_candles = cached_candles
                for granularity in candle_priority:
                    tf_candles = candles_by_timeframe.get(granularity)
                    if not tf_candles:
                        continue
                    last = tf_candles[-1]
                    try:
                        if isinstance(last, dict):
                            current_price = float(last.get("close", 0) or 0)
                        elif len(last) > 4:
                            current_price = float(last[4])
                    except (TypeError, ValueError, IndexError):
                        current_price = 0.0
                    if current_price > 0:
                        break
                if candles_by_timeframe:
                    self._cycle_market_data_cache[product_id] = {
                        "current_price": current_price,
                        "candles": primary_candles or next(iter(candles_by_timeframe.values())),
                        "candles_by_timeframe": candles_by_timeframe,
                    }
            logger.info(
                "Primed cycle market data for %s product(s)",
                len(self._cycle_market_data_cache),
            )
        finally:
            self._current_exchange = previous_exchange

    async def _run_bot_wave(self, bots_to_process: List[tuple]) -> None:
        """Dispatch the due bots concurrently under the bot semaphore, budgeting
        each task's wall clock only after its slot is acquired."""
        self._reset_monitor_cycle_metrics(len(bots_to_process))
        logger.debug(
            f"Processing {len(bots_to_process)} bot(s) concurrently "
            f"(max {self._bot_concurrency} parallel)"
        )
        logger.info(
            "  🚦 Running bot wave: due_bots=%s bot_concurrency=%s pair_concurrency=%s",
            len(bots_to_process),
            self._bot_concurrency,
            self._pair_concurrency,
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
        self._log_monitor_cycle_metrics(len(bots_to_process))
        logger.debug(f"Finished processing {len(bots_to_process)} bot(s)")

    def _prune_monitor_caches(self, active_bot_ids, active_pairs, all_active_pairs) -> None:
        """Prune stale entries from unbounded caches after each cycle."""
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

        # Prune _candle_cache for pairs no longer tracked by any bot.
        # Cache keys are "product:granularity"; the product id is the
        # first segment.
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

        stale_empty_candle_keys = [
            k for k in self._empty_candle_cache
            if k.split(":", 1)[0] not in all_active_pairs
        ]
        for k in stale_empty_candle_keys:
            del self._empty_candle_cache[k]
        if stale_empty_candle_keys:
            logger.debug(
                f"Pruned {len(stale_empty_candle_keys)} stale "
                "entries from empty candle cache"
            )

        stale_pair_quality_keys = [
            product_id for product_id in self._pair_quality_cache
            if product_id not in all_active_pairs
        ]
        for product_id in stale_pair_quality_keys:
            del self._pair_quality_cache[product_id]
        if stale_pair_quality_keys:
            logger.debug(
                f"Pruned {len(stale_pair_quality_keys)} stale "
                "entries from pair quality cache"
            )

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
                    "bot_concurrency": self._bot_concurrency,
                    "pair_concurrency": self._pair_concurrency,
                    "active_bots": len(bots),
                    "cycle_metrics": dict(getattr(self, "_monitor_cycle_metrics", {}) or {}),
                    "last_cycle_summary": dict(getattr(self, "_last_monitor_cycle_summary", {}) or {}),
                    "last_cycle_finished_at": self._last_monitor_cycle_finished_at,
                    "empty_candles_remaining": len(self._empty_candle_cache),
                    "pair_quality_tracked": len(self._pair_quality_cache),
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
