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
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import (
    BOT_PAIR_SLICE_MAX,
    PAIR_TASK_TIMEOUT_SECONDS,
    compute_pair_processing_delay,
)
from app.database import async_session_maker
from app.exchange_clients.base import ExchangeClient
from app.exchange_clients.paper_trading_client import simulate_slippage_ctx
from app.models import Bot
from app.monitor.batch_analyzer import process_bot_batch as _process_bot_batch
from app.monitor.bull_flag_processor import process_bull_flag_bot as _process_bull_flag_bot
from app.monitor.pair_processor import process_bot_pair as _process_bot_pair
from app.services.realmoney_audit import set_subsystem
from app.strategies import StrategyRegistry
from app.trading_engine.cancel_safe import pair_deadline_ctx
from app.utils.candle_utils import calculate_bot_check_interval, next_check_time_aligned
from app.utils.timeutil import utcnow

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
