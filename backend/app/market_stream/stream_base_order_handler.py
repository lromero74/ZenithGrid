"""Exact-route stream base-order execution through the existing trading engine."""

from collections.abc import Awaitable, Callable
import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app.market_stream.entry_authorizer import (
    FinalEntryAuthorizer,
    build_stream_entry_authorization_session,
)
from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.execution_fence import ExecutionDecision
from app.market_stream.route_ownership import RouteOwnershipScope
from app.market_stream.shadow_evaluator import ShadowStrategyEvaluator
from app.services.candle_requirements import base_order_phase_is_applicable
from app.services.exchange_service import get_exchange_client_for_account
from app.services.indicator_log_service import log_indicator_evaluation
from app.trading_engine.trading_engine_v2 import StrategyTradingEngine

logger = logging.getLogger(__name__)


class StreamBaseOrderHandler:
    """Execute only fenced spot base orders; existing-position phases stay on REST."""

    def __init__(
        self,
        *,
        evaluator: ShadowStrategyEvaluator,
        ownership_controller: Any,
        authorizer: FinalEntryAuthorizer,
        exchange_loader: Callable[..., Awaitable[Any]] = get_exchange_client_for_account,
        engine_factory: Callable[..., Any] = StrategyTradingEngine,
    ) -> None:
        evaluator_methods = ("prepare_current", "analyze_snapshot", "suppressed", "result_from_analysis")
        if (
            any(not callable(getattr(evaluator, name, None)) for name in evaluator_methods)
            or not callable(getattr(evaluator, "session_factory", None))
        ):
            raise ValueError("stream base-order evaluator is invalid")
        if not callable(getattr(ownership_controller, "fence_for", None)):
            raise ValueError("stream base-order ownership controller is invalid")
        if not isinstance(authorizer, FinalEntryAuthorizer):
            raise ValueError("stream base-order authorizer is invalid")
        if not callable(exchange_loader) or not callable(engine_factory):
            raise ValueError("stream base-order execution dependencies are invalid")
        self.evaluator = evaluator
        self.ownership_controller = ownership_controller
        self.authorizer = authorizer
        self.exchange_loader = exchange_loader
        self.engine_factory = engine_factory

    async def __call__(self, work: ShadowEvaluationWork):
        if not isinstance(work, ShadowEvaluationWork):
            raise ValueError("stream base-order work is invalid")
        if not work.snapshot.ready:
            reasons = ",".join(work.snapshot.blocked_reasons)
            return self.evaluator.suppressed(work, f"snapshot blocked: {reasons}")
        scope = self._scope(work)
        fence = self.ownership_controller.fence_for(scope)
        if fence is None:
            return self.evaluator.suppressed(work, "stream route has no live ownership fence")

        async with self.evaluator.session_factory() as db:
            try:
                context = await self.evaluator.prepare_current(db, work, base_order_only=True)
                if context.suppression:
                    return self.evaluator.suppressed(work, context.suppression)
                bot = context.bot
                if bot is None or (
                    bot.id,
                    bot.account_id,
                    bot.user_id,
                ) != (
                    work.subscription.bot_id,
                    work.subscription.account_id,
                    work.subscription.category_user_id,
                ):
                    return self.evaluator.suppressed(work, "authoritative bot/account scope changed")
                positions = context.positions or ((context.position,) if context.position is not None else ())
                strategy_config = getattr(bot, "strategy_config", None) or {}
                if strategy_config.get("streaming_enabled") is False:
                    return self.evaluator.suppressed(work, "streaming disabled in current bot settings")
                if not base_order_phase_is_applicable(strategy_config, positions):
                    return self.evaluator.suppressed(
                        work, "existing positions remain REST-owned and no simultaneous base deal is eligible",
                    )
                analysis = await self.evaluator.analyze_snapshot(bot, None, work)
                signal = analysis.signal or {}
                base_details = (signal.get("condition_details") or {}).get("base_order")
                if base_details:
                    try:
                        candle_start = datetime.fromtimestamp(work.trigger_start, tz=timezone.utc).replace(tzinfo=None)
                        candle_close = datetime.fromtimestamp(
                            work.snapshot.as_of_end, tz=timezone.utc,
                        ).replace(tzinfo=None)
                        evaluation_latency_ms = max(
                            0.0,
                            (datetime.now(timezone.utc).replace(tzinfo=None) - candle_close).total_seconds() * 1000,
                        )
                        # Use the existing bounded diagnostic lane and an isolated
                        # session. Failed conditions are useful UI diagnostics too;
                        # only this live base phase belongs to the stream handler.
                        async with asyncio.timeout(2):
                            await log_indicator_evaluation(
                                db=db, bot_id=bot.id, account_id=bot.account_id, user_id=bot.user_id,
                                product_id=work.snapshot.product_id, phase="base_order",
                                evaluation_engine="stream",
                                candle_start=candle_start,
                                candle_close=candle_close,
                                evaluation_latency_ms=evaluation_latency_ms,
                                conditions_met=bool(signal.get("base_order_signal")),
                                conditions_detail=base_details, indicators_snapshot=signal.get("indicators"),
                                current_price=analysis.current_price,
                            )
                    except Exception as exc:
                        logger.warning("Stream indicator diagnostic write failed for bot %s: %s", bot.id, exc)
                has_base_conditions = bool(strategy_config.get("base_order_conditions"))
                if not analysis.signal or (
                    has_base_conditions and not bool(analysis.signal.get("base_order_signal"))
                ):
                    return self.evaluator.result_from_analysis(work, analysis)
                current_fence = self.ownership_controller.fence_for(scope)
                if current_fence != fence:
                    return self.evaluator.suppressed(work, "stream route ownership changed during analysis")
                exchange = await self.exchange_loader(db, bot.account_id)
                if exchange is None:
                    return self.evaluator.suppressed(work, "exact-account exchange client is unavailable")
                decision = ExecutionDecision(
                    account_id=bot.account_id,
                    bot_id=bot.id,
                    category_user_id=bot.user_id,
                    product_id=work.snapshot.product_id,
                    timeframe=work.trigger_timeframe,
                    candle_start=work.trigger_start,
                    phase="base_order",
                )
                entry_authorization = build_stream_entry_authorization_session(
                    self.authorizer, exchange, decision, fence,
                )
                if entry_authorization is None:
                    return self.evaluator.suppressed(
                        work, "exchange lacks stable stream order identity",
                    )
                engine = self.engine_factory(
                    db, exchange, bot, analysis.strategy, work.snapshot.product_id,
                )
                execution = await engine.process_signal(
                    analysis.candles,
                    analysis.current_price,
                    pre_analyzed_signal=analysis.signal,
                    candles_by_timeframe=analysis.candles_by_timeframe,
                    position_override=None,
                    entry_authorization=entry_authorization,
                )
                if bool(execution.get("retryable")):
                    raise RuntimeError(
                        f"stream execution remains pending: {execution.get('reason') or 'retry requested'}"
                    )
                action = "buy" if execution.get("action") == "buy" else "hold"
                reason = str(execution.get("reason") or "stream base-order evaluation completed")[:500]
                return self.evaluator.result_from_analysis(
                    work, analysis, action=action, reason=reason,
                )
            finally:
                await db.rollback()

    @staticmethod
    def _scope(work: ShadowEvaluationWork) -> RouteOwnershipScope:
        return RouteOwnershipScope(
            account_id=work.subscription.account_id,
            bot_id=work.subscription.bot_id,
            category_user_id=work.subscription.category_user_id,
            product_id=work.snapshot.product_id,
            timeframe=work.trigger_timeframe,
            phase="base_order",
        )
