"""Stream execution for existing-position phases (safety/DCA and take-profit)."""

from collections.abc import Awaitable, Callable
import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app.market_stream.entry_authorizer import (
    EntryAuthorizationOutcome,
    FinalEntryAuthorizer,
    build_stream_phase_authorization_session,
)
from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.execution_fence import ExecutionDecision, execution_decision_from_candles
from app.market_stream.ownership import stream_supports_position_phase
from app.market_stream.route_ownership import RouteOwnershipScope
from app.market_stream.route_ownership_controller import StreamRouteFence
from app.market_stream.shadow_evaluator import ShadowStrategyEvaluator, StreamEvaluationContext
from app.market_stream.subscriptions import BotStreamSubscription
from app.services.candle_requirements import base_order_phase_is_applicable
from app.services.exchange_service import get_exchange_client_for_account
from app.services.indicator_log_service import log_indicator_evaluation
from app.trading_engine.trading_engine_v2 import StrategyTradingEngine

logger = logging.getLogger(__name__)


class StreamPositionPhaseHandler:
    """Execute one existing-position phase through the stream path.

    Unlike the base-order handler, this handler:
    - requires exactly one open position for the product,
    - passes that position into the trading engine as an override,
    - commits the DB session on a successful trade (it does not roll back),
    - only supports ``safety_order`` and ``take_profit`` phases.
    """

    def __init__(
        self,
        *,
        phase: str,
        evaluator: ShadowStrategyEvaluator,
        ownership_controller: Any,
        authorizer: FinalEntryAuthorizer,
        exchange_loader: Callable[..., Awaitable[Any]] = get_exchange_client_for_account,
        engine_factory: Callable[..., Any] = StrategyTradingEngine,
    ) -> None:
        if phase not in ("safety_order", "take_profit"):
            raise ValueError("stream position phase handler phase must be safety_order or take_profit")
        evaluator_methods = ("prepare_current", "analyze_snapshot", "suppressed", "result_from_analysis")
        if (
            any(not callable(getattr(evaluator, name, None)) for name in evaluator_methods)
            or not callable(getattr(evaluator, "session_factory", None))
        ):
            raise ValueError("stream position phase evaluator is invalid")
        if not callable(getattr(ownership_controller, "fence_for", None)):
            raise ValueError("stream position phase ownership controller is invalid")
        if not isinstance(authorizer, FinalEntryAuthorizer):
            raise ValueError("stream position phase authorizer is invalid")
        if not callable(exchange_loader) or not callable(engine_factory):
            raise ValueError("stream position phase execution dependencies are invalid")
        self.phase = phase
        self.evaluator = evaluator
        self.ownership_controller = ownership_controller
        self.authorizer = authorizer
        self.exchange_loader = exchange_loader
        self.engine_factory = engine_factory

    async def __call__(self, work: ShadowEvaluationWork):
        if not isinstance(work, ShadowEvaluationWork):
            raise ValueError("stream position phase work is invalid")
        if not work.snapshot.ready:
            reasons = ",".join(work.snapshot.blocked_reasons)
            return self.evaluator.suppressed(work, f"snapshot blocked: {reasons}")
        scope = self._scope(work)
        fence = self.ownership_controller.fence_for(scope)
        if fence is None:
            return self.evaluator.suppressed(work, "stream route has no live ownership fence")

        async with self.evaluator.session_factory() as db:
            try:
                context = await self.evaluator.prepare_current(db, work, base_order_only=False)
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
                strategy_config = getattr(bot, "strategy_config", None) or {}
                if not stream_supports_position_phase(strategy_config, self.phase):
                    return self.evaluator.suppressed(work, f"stream phase {self.phase} not enabled")
                positions = context.positions or (tuple(context.position) if context.position is not None else ())
                open_positions = tuple(pos for pos in positions if getattr(pos, "status", None) == "open")
                if not open_positions:
                    return self.evaluator.suppressed(work, "no open position for stream phase")
                if len(open_positions) > 1:
                    return self.evaluator.suppressed(work, "multiple open positions for stream phase")
                position = open_positions[0]
                analysis = await self.evaluator.analyze_snapshot(bot, position, work)
                signal = analysis.signal or {}
                phase_details = (signal.get("condition_details") or {}).get(self.phase)
                await self._log_phase_decision(work, bot, analysis, phase_details)
                phase_signal_key = self._phase_signal_key()
                if not bool(signal.get(phase_signal_key)):
                    return self.evaluator.result_from_analysis(work, analysis)
                current_fence = self.ownership_controller.fence_for(scope)
                if current_fence != fence:
                    return self.evaluator.suppressed(work, "stream route ownership changed during analysis")
                exchange = await self.exchange_loader(db, bot.account_id)
                if exchange is None:
                    return self.evaluator.suppressed(work, "exact-account exchange client is unavailable")
                decision = execution_decision_from_candles(
                    account_id=bot.account_id,
                    bot_id=bot.id,
                    category_user_id=bot.user_id,
                    product_id=work.snapshot.product_id,
                    candles_by_timeframe=analysis.candles_by_timeframe,
                    as_of_timestamp=work.snapshot.as_of_end,
                    phase=self.phase,
                    allow_trailing_open=True,
                )
                entry_authorization = build_stream_phase_authorization_session(
                    self.authorizer, exchange, decision, fence,
                )
                if entry_authorization is None:
                    return self.evaluator.suppressed(
                        work, "exchange lacks stable stream order identity",
                    )
                authorize_outcome = await entry_authorization.authorize()
                if authorize_outcome not in {EntryAuthorizationOutcome.ACQUIRED, EntryAuthorizationOutcome.RESUMED, EntryAuthorizationOutcome.REENTERED}:
                    return self.evaluator.suppressed(
                        work, f"stream phase authorization {authorize_outcome.value}",
                    )
                engine = self.engine_factory(
                    db, exchange, bot, analysis.strategy, work.snapshot.product_id,
                )
                execution = await engine.process_signal(
                    analysis.candles,
                    analysis.current_price,
                    pre_analyzed_signal=analysis.signal,
                    candles_by_timeframe=analysis.candles_by_timeframe,
                    position_override=position,
                    entry_authorization=entry_authorization,
                )
                if bool(execution.get("retryable")):
                    raise RuntimeError(
                        f"stream phase execution remains pending: {execution.get('reason') or 'retry requested'}"
                    )
                action = self._normalize_action(execution.get("action"))
                if action in {"buy", "sell"}:
                    await db.commit()
                else:
                    await db.rollback()
                reason = str(execution.get("reason") or f"stream {self.phase} evaluation completed")[:500]
                return self.evaluator.result_from_analysis(
                    work, analysis, action=action, reason=reason,
                )
            except Exception:
                try:
                    await db.rollback()
                except Exception as rollback_exc:
                    logger.warning("Stream position phase rollback failed: %s", rollback_exc)
                raise

    def _scope(self, work: ShadowEvaluationWork) -> RouteOwnershipScope:
        return RouteOwnershipScope(
            account_id=work.subscription.account_id,
            bot_id=work.subscription.bot_id,
            category_user_id=work.subscription.category_user_id,
            product_id=work.snapshot.product_id,
            timeframe=work.trigger_timeframe,
            phase=self.phase,
        )

    def _phase_signal_key(self) -> str:
        return f"{self.phase}_signal"

    def _normalize_action(self, action: Any) -> str:
        if action in {"buy", "sell", "hold"}:
            return action
        return "hold"

    async def _log_phase_decision(
        self,
        work: ShadowEvaluationWork,
        bot: Any,
        analysis: Any,
        phase_details: Any,
    ) -> None:
        if not phase_details:
            return
        try:
            candle_start = datetime.fromtimestamp(work.trigger_start, tz=timezone.utc).replace(tzinfo=None)
            candle_close = datetime.fromtimestamp(
                work.snapshot.as_of_end, tz=timezone.utc,
            ).replace(tzinfo=None)
            evaluation_latency_ms = max(
                0.0,
                (datetime.now(timezone.utc).replace(tzinfo=None) - candle_close).total_seconds() * 1000,
            )
            async with asyncio.timeout(2):
                await log_indicator_evaluation(
                    db=None, bot_id=bot.id, account_id=bot.account_id, user_id=bot.user_id,
                    product_id=work.snapshot.product_id, phase=self.phase,
                    evaluation_engine="stream",
                    candle_start=candle_start,
                    candle_close=candle_close,
                    evaluation_latency_ms=evaluation_latency_ms,
                    conditions_met=bool((analysis.signal or {}).get(self._phase_signal_key())),
                    conditions_detail=phase_details, indicators_snapshot=(analysis.signal or {}).get("indicators"),
                    current_price=analysis.current_price,
                )
        except Exception as exc:
            logger.warning("Stream phase indicator diagnostic write failed for bot %s: %s", bot.id, exc)
