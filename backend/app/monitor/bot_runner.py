"""
Per-bot processing mixin for MultiBotMonitor.

Extracted from multi_bot_monitor.py: dispatching one bot through the right
processor (bull-flag / AI batch / concurrent per-pair), AI decision logging,
and the per-bot task wrapper that owns its DB session + exchange context.
Also owns the task-local exchange contextvar used by ``monitor.exchange``.
"""

import asyncio
import contextvars
import logging
import time
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import (
    BOT_PAIR_SLICE_MAX,
    EXIT_PHASE_TIMEOUT_SECONDS,
    NEW_PAIR_SCAN_TIMEOUT_SECONDS,
    PAIR_TASK_TIMEOUT_SECONDS,
    compute_pair_processing_delay,
)
from app.database import async_session_maker
from app.exchange_clients.base import ExchangeClient
from app.exchange_clients.paper_trading_client import simulate_slippage_ctx
from app.models import Bot
from app.config import settings
from app.market_stream.config import StreamMarketDataConfig
from app.services.stream_account_service import stream_account_eligible
from app.market_stream.ownership import rest_owns_new_entries
from app.services.bot_scan_telemetry import update_bot_scan_telemetry
from app.monitor.batch_analyzer import process_bot_batch as _process_bot_batch
from app.monitor.bull_flag_processor import process_bull_flag_bot as _process_bull_flag_bot
from app.monitor.pair_processor import _settle_pair_session
from app.monitor.pair_processor import process_bot_pair as _process_bot_pair
from app.services.loop_health import bot_cycles
from app.services.realmoney_audit import set_subsystem
from app.strategies import StrategyRegistry
from app.trading_engine.cancel_safe import pair_deadline_ctx
from app.utils.candle_utils import (
    calculate_bot_check_interval,
    get_timeframes_for_phases,
    next_check_time_aligned,
)
from app.utils.timeutil import utcnow, utcnow_epoch

logger = logging.getLogger(__name__)

# Per-task exchange client context (each asyncio.Task gets its own copy)
# This allows parallel bot processing without shared mutable state
_ctx_exchange: contextvars.ContextVar[Optional["ExchangeClient"]] = contextvars.ContextVar(
    "_ctx_exchange", default=None
)


class BotRunnerMixin:
    """Per-bot dispatch/processing methods shared into MultiBotMonitor."""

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
                await update_bot_scan_telemetry(
                    bot.account_id,
                    bot.id,
                    configured_pairs=len(bot.get_trading_pairs()),
                    eligible_pairs=0,
                    selected_pairs=0,
                    completed_pairs=0,
                    timed_out_pairs=0,
                    error_pairs=0,
                    not_completed_pairs=0,
                    deferred_pairs=0,
                    started_at=utcnow().isoformat(),
                    finished_at=utcnow().isoformat(),
                    unsupported_reason="Bull flag uses scanner coverage logs",
                )
                return await _process_bull_flag_bot(self, db, bot)
            # Get all trading pairs for this bot (supports multi-pair)
            trading_pairs = bot.get_trading_pairs()
            configured_pair_count = len(trading_pairs)
            await update_bot_scan_telemetry(
                bot.account_id,
                bot.id,
                configured_pairs=configured_pair_count,
                eligible_pairs=0,
                selected_pairs=0,
                completed_pairs=0,
                timed_out_pairs=0,
                error_pairs=0,
                not_completed_pairs=0,
                deferred_pairs=0,
                started_at=utcnow().isoformat(),
                finished_at=None,
            )
            logger.debug(f"Got {len(trading_pairs)} trading pairs: {trading_pairs}")

            open_positions, pairs_with_positions = await _load_positions_and_feed_gate(
                self, db, bot
            )

            try:
                trading_pairs, _early = await self._resolve_scannable_pairs(
                    db, bot, trading_pairs, pairs_with_positions
                )
            except Exception as e:
                # One bad pair's fault (e.g. ticker 404) escaping pair
                # resolution must not starve the whole bot: fail closed to
                # pairs with open positions so exits stay managed.
                logger.error(f"Pair resolution failed for {bot.name} ({e}); falling back to open-position pairs")
                trading_pairs = [p for p in trading_pairs if p in pairs_with_positions]
                _early = None
            if _early is not None:
                await update_bot_scan_telemetry(bot.account_id, bot.id, finished_at=utcnow().isoformat())
                return _early

            # Resolve stream eligibility ONCE per bot cycle and reuse it for
            # every pair below. A per-pair SELECT here would open a DB
            # transaction in each pair session right before trading network
            # calls (idle in transaction, pool exhaustion).
            bot_account_eligible = await stream_account_eligible(db, bot.account_id)
            if not rest_owns_new_entries(
                bot.account_id,
                bot.id,
                bot.user_id,
                StreamMarketDataConfig.from_settings(settings),
                strategy_type=bot.strategy_type,
                strategy_config=bot.strategy_config or {},
                account_eligible=bot_account_eligible,
                bot_market_type=bot.market_type or "spot",
                bot_exchange_type=bot.exchange_type,
            ):
                before_count = len(trading_pairs)
                trading_pairs = [pair for pair in trading_pairs if pair in pairs_with_positions]
                logger.info(
                    "Streaming owns new entries for bot %s; REST retained %d open-position pair(s)"
                    " and removed %d new-entry pair(s) before fair slicing",
                    bot.id,
                    len(trading_pairs),
                    before_count - len(trading_pairs),
                )

            eligible_pair_count = len(trading_pairs)
            trading_pairs = _apply_fair_pair_slice(
                self, bot, trading_pairs, pairs_with_positions
            )
            await update_bot_scan_telemetry(
                bot.account_id,
                bot.id,
                eligible_pairs=eligible_pair_count,
                selected_pairs=len(trading_pairs),
                deferred_pairs=max(0, eligible_pair_count - len(trading_pairs)),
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
                result = await _process_bot_batch(
                    self, db, bot, trading_pairs, strategy, skip_ai_analysis,
                    account_eligible=bot_account_eligible,
                )
                logger.debug("process_bot_batch() returned")
            else:
                logger.info("Using sequential analysis mode")
                # Each pair opens its own session; end the parent's read
                # transaction so it is not idle-in-transaction for the whole
                # pair phase (pins write-pool connections).
                await _settle_pair_session(db)
                result = await _process_pairs_sequentially(
                    self, bot, trading_pairs, open_positions, skip_ai_analysis,
                    account_eligible=bot_account_eligible,
                )

            top_level_error = str(result.get("error", "")) if isinstance(result, dict) else ""
            result_values = result.values() if isinstance(result, dict) and not top_level_error else []
            pair_results = [value for value in result_values if isinstance(value, dict)]
            errors = [str(value.get("error", "")) for value in pair_results if value.get("error")]
            timed_out = sum("timed out" in error.lower() for error in errors)
            await update_bot_scan_telemetry(
                bot.account_id,
                bot.id,
                completed_pairs=max(0, len(pair_results) - len(errors)),
                timed_out_pairs=timed_out,
                error_pairs=max(0, len(errors) - timed_out) + (1 if top_level_error else 0),
                not_completed_pairs=max(0, len(trading_pairs) - len(pair_results)),
                finished_at=utcnow().isoformat(),
            )
            return result

        except Exception as e:
            logger.error(f"Error processing bot {bot.name}: {e}", exc_info=True)
            await update_bot_scan_telemetry(
                bot.account_id,
                bot.id,
                error_pairs=1,
                finished_at=utcnow().isoformat(),
            )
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
        self, db: AsyncSession, bot: Bot, product_id: str, signal_data: Dict[str, Any], pair_data: Dict[str, Any],
        account_eligible: bool | None = None,
    ) -> Dict[str, Any]:
        """Execute trading logic for a single pair based on AI signal"""
        # Reuse existing process_bot_pair logic but with pre-analyzed signal
        # This avoids code duplication
        # Pass commit=False to prevent mid-batch commits that corrupt the session
        return await _process_bot_pair(
            self, db, bot, product_id, pre_analyzed_signal=signal_data, pair_data=pair_data, commit=False,
            account_eligible=account_eligible,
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
                    # No cycle or next check was recorded: back off so the bot
                    # is not re-dispatched on every 10s tick (hot-retry).
                    self._back_off_due_check(bot_id, bot_check_interval)
                    return

                # Get exchange client for this bot (per-user/per-account)
                exchange = await self.get_exchange_for_bot(db, local_bot)
                if not exchange:
                    logger.warning(
                        f"No exchange client for bot {local_bot.name}"
                        f" (account_id={local_bot.account_id})"
                    )
                    # A credential-less bot never completes a cycle: without
                    # this it stays due and hot-retries every 10s tick,
                    # reading stale forever. Back off instead.
                    self._back_off_due_check(bot_id, bot_check_interval)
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
                cycle_started = time.monotonic()
                await self.process_bot(db, local_bot, skip_ai_analysis=not needs_ai_analysis)
                logger.debug(f"Finished processing {local_bot.name}")

                # Calculate and store next check time (aligned to candle boundaries)
                if bot_check_interval is None:
                    bot_check_interval = calculate_bot_check_interval(local_bot.strategy_config or {})
                current_timestamp = int(utcnow_epoch())
                next_check_timestamp = next_check_time_aligned(bot_check_interval, current_timestamp)
                self._bot_next_check[bot_id] = next_check_timestamp
                bot_cycles.record_cycle(
                    bot_id, duration=time.monotonic() - cycle_started, interval=bot_check_interval,
                )
                next_check_in = next_check_timestamp - current_timestamp
                logger.debug(
                    f"📅 {local_bot.name}: Next check in {next_check_in}s "
                    f"(interval: {bot_check_interval}s, aligned to candle close)"
                )

            except Exception as e:
                logger.error(f"Error processing bot {bot_name}: {e}", exc_info=True)
                # The cycle never completed and no next check was stored: back
                # off (bounded by the bot's own interval) and leave the
                # slow-vs-dead marker, or the bot hot-retries every 10s tick.
                self._back_off_due_check(bot_id, bot_check_interval)
                bot_cycles.record_timeout(bot_id, interval=bot_check_interval)


async def _load_positions_and_feed_gate(runner, db: AsyncSession, bot: Bot):
    """Load the bot's open positions and feed the bot-rebalancer gate.

    Returns (open_positions, pairs_with_positions).
    """
    # Get pairs with open positions (always need to monitor these)
    from app.trading_engine.position_manager import get_active_positions
    open_positions = await get_active_positions(db, bot)
    pairs_with_positions = {p.product_id for p in open_positions if p.product_id}

    # Feed bot-rebalancer gate: util of reserved capital from open positions
    # (compute_budget_utilization is the single formula — None = unknown,
    # soft fail-open in the overweight gate).
    if getattr(bot, "bot_rebalancer_enabled", False):
        from app.trading_engine.position_quote import compute_budget_utilization

        bot._monitor_budget_utilization = await compute_budget_utilization(
            runner.exchange, bot, open_positions,
        )

        # Adaptive budgets: throttled group pass that lends idle bots' unused
        # share to full bots (best-effort; never breaks this bot's cycle).
        from app.services.rebalance.adaptive_budgets import maybe_run_adaptive_pass

        await maybe_run_adaptive_pass(runner, db, bot)

    return open_positions, pairs_with_positions


def _apply_fair_pair_slice(runner, bot: Bot, trading_pairs, pairs_with_positions):
    """Cap new-entry pairs per cycle so large bots can't starve others."""
    original_pair_count = len(trading_pairs)
    priority_pairs = runner._pop_timed_out_pairs(bot.id)
    if original_pair_count <= BOT_PAIR_SLICE_MAX:
        runner._record_monitor_cycle_metrics(
            pairs_requested=original_pair_count,
            pairs_processed=original_pair_count,
            pairs_deferred=0,
            open_position_pairs=len([p for p in trading_pairs if p in pairs_with_positions]),
            pair_ids=trading_pairs,
        )
        return trading_pairs

    configured_slice = (bot.strategy_config or {}).get("max_new_pairs_per_cycle")
    if configured_slice is not None:
        try:
            max_new_pairs = max(1, int(configured_slice))
        except (TypeError, ValueError):
            max_new_pairs = BOT_PAIR_SLICE_MAX
    else:
        bot_check_interval = calculate_bot_check_interval(bot.strategy_config or {})
        config = bot.strategy_config or {}
        has_explicit_timeframes = any(config.get(phase) for phase in (
            "base_order_conditions",
            "safety_order_conditions",
            "take_profit_conditions",
        )) or bool(config.get("indicators"))
        timeframes = get_timeframes_for_phases(
            config,
            ["base_order_conditions", "safety_order_conditions", "take_profit_conditions"],
        )
        pair_concurrency = max(1, getattr(runner, "_pair_concurrency", 1))
        if has_explicit_timeframes and any(tf in {"ONE_MINUTE", "THREE_MINUTE"} for tf in timeframes):
            max_new_pairs = max(BOT_PAIR_SLICE_MAX, min(36, pair_concurrency * 6))
        elif has_explicit_timeframes and any(tf in {"FIVE_MINUTE", "TEN_MINUTE"} for tf in timeframes):
            max_new_pairs = max(BOT_PAIR_SLICE_MAX, min(18, pair_concurrency * 3))
        elif has_explicit_timeframes and bot_check_interval <= 900:
            max_new_pairs = max(BOT_PAIR_SLICE_MAX, min(12, pair_concurrency * 2))
        else:
            max_new_pairs = BOT_PAIR_SLICE_MAX

    if len(trading_pairs) <= max_new_pairs:
        runner._record_monitor_cycle_metrics(
            pairs_requested=original_pair_count,
            pairs_processed=len(trading_pairs),
            pairs_deferred=0,
            open_position_pairs=len([p for p in trading_pairs if p in pairs_with_positions]),
            pair_ids=trading_pairs,
        )
        return trading_pairs

    trading_pairs, slice_meta = runner._slice_new_entry_pairs(
        bot_id=bot.id,
        trading_pairs=trading_pairs,
        pairs_with_positions=pairs_with_positions,
        max_new_pairs=max_new_pairs,
        priority_pairs=priority_pairs,
    )
    if slice_meta["priority_pairs_remaining"]:
        runner._push_timed_out_pairs(bot.id, slice_meta["priority_pairs_remaining"])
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
    runner._record_monitor_cycle_metrics(
        pairs_requested=original_pair_count,
        pairs_processed=slice_meta["pairs_processed"],
        pairs_deferred=slice_meta["pairs_deferred"],
        open_position_pairs=slice_meta["open_position_pairs"],
        pair_ids=trading_pairs,
    )
    return trading_pairs


async def _run_pair_phase(label, pairs, task_factory, results: Dict[str, Any], budget_seconds: float) -> None:
    """Run one phase of pair tasks under its own wall-clock budget.

    Results are written into ``results`` as each task finishes, so a budget expiry
    (which cancels unfinished tasks) keeps everything already completed.
    """
    if not pairs:
        return

    async def _collect(pid: str) -> None:
        product_id, result = await task_factory(pid)
        results[product_id] = result

    try:
        outcomes = await asyncio.wait_for(
            asyncio.gather(*[_collect(pid) for pid in pairs], return_exceptions=True),
            timeout=budget_seconds,
        )
    except asyncio.TimeoutError:
        logger.warning(
            f"  ⏱ {label} phase budget of {budget_seconds}s exhausted: "
            f"{sum(1 for p in pairs if p in results)}/{len(pairs)} pairs completed"
        )
        return
    for item in outcomes:
        if isinstance(item, asyncio.CancelledError):
            logger.warning("  Pair task was cancelled before producing a result")
        elif isinstance(item, Exception):
            logger.error(f"  Pair task raised unexpected exception: {item}")


async def _process_pairs_sequentially(
    runner, bot: Bot, trading_pairs, open_positions, skip_ai_analysis: bool,
    account_eligible: bool | None = None,
) -> Dict[str, Any]:
    """Sequential (non-batch) pair processing with bounded concurrency."""
    open_count = len(open_positions)
    # Step 1c (B1): the capacity count uses the deal-exchange counting
    # max (configured + net borrowed slots); non-participants resolve to
    # the configured value unchanged. A short-lived session serves the
    # resolver read only — pair tasks keep their own sessions below.
    from app.services.rebalance.deal_exchange_resolver import effective_counting_max
    configured_max = bot.strategy_config.get("max_concurrent_deals", 1)
    async with async_session_maker() as resolver_db:
        max_concurrent_deals = await effective_counting_max(resolver_db, bot, configured_max)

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
    # pair_semaphore is sized from runner._pair_concurrency (sigmoid-scaled to RAM),
    # capped so bot_concurrency × (1 + pair_concurrency) fits within the DB pool.
    pair_semaphore = asyncio.Semaphore(runner._pair_concurrency)
    logger.info(f"  Processing {len(trading_pairs)} pairs (max {runner._pair_concurrency} concurrent)")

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
                            runner, pair_db, bot, product_id,
                            skip_ai_analysis=skip_ai_analysis,
                            open_positions_count=open_count,
                            account_eligible=account_eligible,
                        ),
                        timeout=PAIR_TASK_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        f"  ⏱ Pair task timed out after {PAIR_TASK_TIMEOUT_SECONDS}s: {product_id}"
                    )
                    runner._record_timed_out_pair(bot.id, product_id)
                    result = {"error": f"pair task timed out after {PAIR_TASK_TIMEOUT_SECONDS}s"}
                except Exception as e:
                    logger.error(f"  Error processing {product_id}: {e}")
                    result = {"error": str(e)}
                await asyncio.sleep(compute_pair_processing_delay())
                return product_id, result

    # Exits first: open-position pairs (take-profit / safety orders) are evaluated in
    # their own phase with their own budget BEFORE the scan for new base orders, so a
    # slow or timing-out new-pair scan can never starve exits.
    held = {p.product_id for p in open_positions if p.product_id}
    exit_pairs = [pid for pid in trading_pairs if pid in held]
    scan_pairs = [pid for pid in trading_pairs if pid not in held]

    results: Dict[str, Any] = {}
    await _run_pair_phase("exits", exit_pairs, _process_pair_task, results, EXIT_PHASE_TIMEOUT_SECONDS)
    await _run_pair_phase(
        "new-pair scan", scan_pairs, _process_pair_task, results, NEW_PAIR_SCAN_TIMEOUT_SECONDS,
    )
    return results
