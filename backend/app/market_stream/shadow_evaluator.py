"""Authoritative, read-only strategy evaluation for immutable stream snapshots."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from app.database import async_session_maker
from app.market_stream.decision_comparison import (
    candle_input_fingerprint,
    decision_state_fingerprint,
    position_decision_context,
    strategy_decision_fingerprint,
    strategy_signal_names,
)
from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.shadow_state import MAX_SHADOW_RESULT_REASON_LENGTH, ShadowEvaluationResult
from app.models import Account, Bot, Position, Trade
from app.monitor.pair_filters import get_cached_available_trading_products
from app.services.account.account_access import manager_accounts_filter
from app.services.candle_requirements import build_bot_candle_requirements, build_phase_candle_requirements
from app.services.coin_category_filter import filter_pairs_by_allowed_categories
from app.services.monitors.delisted_pair_monitor import is_stable_pair
from app.services.rebalance.rebalancer_gates import (
    is_rebalancer_bot_overweight,
    is_rebalancer_gated,
)
from app.services.stream_account_service import stream_account_filter
from app.services.strategy_config import build_effective_strategy_config
from app.strategies import StrategyRegistry
from app.market_stream.ownership import stream_new_entry_unsupported_reason
from app.trading_engine.execution_mode import strategy_needs_live_spread, ticker_spread_pct
from app.trading_engine.position_manager import get_deal_cooldown_remaining


@dataclass(frozen=True)
class StreamSnapshotAnalysis:
    strategy: Any
    config: dict[str, Any]
    candles: list[dict[str, Any]]
    candles_by_timeframe: dict[str, list[dict[str, Any]]]
    current_price: float
    signal: dict[str, Any] | None
    comparison_fingerprints: dict[str, str] | None


@dataclass(frozen=True)
class StreamEvaluationContext:
    bot: Bot | None
    position: Position | None
    suppression: str | None
    positions: tuple[Position, ...] = ()
    open_position_count: int = 0


class ShadowStrategyEvaluator:
    """Reload current scope and evaluate a snapshot without exchange or DB writes."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] = async_session_maker,
        available_products_loader: Callable[[Any], Awaitable[set[str] | None]] = (
            get_cached_available_trading_products
        ),
        category_filter: Callable[..., Awaitable[list[str]]] = filter_pairs_by_allowed_categories,
        requirement_builder: Callable[..., dict[tuple[str, str], int]] = (
            build_bot_candle_requirements
        ),
        phase_requirement_builder: Callable[..., dict[tuple[str, str], int]] = (
            build_phase_candle_requirements
        ),
        stable_pair_predicate: Callable[[str], bool] = is_stable_pair,
        strategy_loader: Callable[[str, dict[str, Any]], Any] = StrategyRegistry.get_strategy,
        rebalancer_gate_predicate: Callable[[int], bool] = is_rebalancer_gated,
        rebalancer_overweight_predicate: Callable[[int], bool] = is_rebalancer_bot_overweight,
    ) -> None:
        dependencies = (
            session_factory,
            available_products_loader,
            category_filter,
            requirement_builder,
            phase_requirement_builder,
            stable_pair_predicate,
            strategy_loader,
            rebalancer_gate_predicate,
            rebalancer_overweight_predicate,
        )
        if any(not callable(dependency) for dependency in dependencies):
            raise ValueError("shadow evaluator dependencies must be callable")
        self.session_factory = session_factory
        self.available_products_loader = available_products_loader
        self.category_filter = category_filter
        self.requirement_builder = requirement_builder
        self.phase_requirement_builder = phase_requirement_builder
        self.stable_pair_predicate = stable_pair_predicate
        self.strategy_loader = strategy_loader
        self.rebalancer_gate_predicate = rebalancer_gate_predicate
        self.rebalancer_overweight_predicate = rebalancer_overweight_predicate

    async def __call__(self, work: ShadowEvaluationWork) -> ShadowEvaluationResult:
        if not isinstance(work, ShadowEvaluationWork):
            raise ValueError("shadow evaluator work is invalid")
        if not work.snapshot.ready:
            reasons = ",".join(work.snapshot.blocked_reasons)
            return self.suppressed(work, f"snapshot blocked: {reasons}")

        async with self.session_factory() as db:
            try:
                context = await self.prepare_current(db, work)
                if context.suppression:
                    return self.suppressed(work, context.suppression)
                return await self._analyze(context.bot, context.position, work)
            finally:
                await db.rollback()

    async def prepare_current(
        self,
        db: Any,
        work: ShadowEvaluationWork,
        *,
        base_order_only: bool = False,
    ) -> StreamEvaluationContext:
        bot = await self._load_scope(db, work)
        if bot is None:
            return StreamEvaluationContext(None, None, "authoritative bot/account scope no longer valid")
        positions = await self._load_positions(db, work)
        if len(positions) > 1 and not base_order_only:
            return StreamEvaluationContext(bot, None, "multiple same-pair positions are not shadow-safe")
        position = None if base_order_only else (positions[0] if positions else None)
        open_position_count = await self._load_open_position_count(db, work)
        suppression = await self._current_suppression(
            db, bot, position, open_position_count, work, base_order_only=base_order_only,
        )
        return StreamEvaluationContext(bot, position, suppression, positions, open_position_count)

    async def _load_scope(self, db: Any, work: ShadowEvaluationWork) -> Bot | None:
        subscription = work.subscription
        result = await db.execute(
            select(Bot)
            .join(Account, Bot.account_id == Account.id)
            .options(selectinload(Bot.products))
            .where(
                Bot.id == subscription.bot_id,
                Bot.account_id == subscription.account_id,
                Bot.user_id == subscription.category_user_id,
                Account.id == subscription.account_id,
                manager_accounts_filter(subscription.category_user_id),
                stream_account_filter(),
                Bot.exchange_type == "cex",
                or_(Bot.market_type == "spot", Bot.market_type.is_(None)),
            )
        )
        bot = result.scalars().one_or_none()
        if bot is None or bot.strategy_type != subscription.strategy_type:
            return None
        return bot

    async def _load_positions(self, db: Any, work: ShadowEvaluationWork) -> tuple[Position, ...]:
        result = await db.execute(
            select(Position)
            .options(selectinload(Position.trades))
            .where(
                Position.bot_id == work.subscription.bot_id,
                Position.account_id == work.subscription.account_id,
                Position.product_id == work.snapshot.product_id,
                Position.status == "open",
            )
            .order_by(Position.opened_at)
        )
        return tuple(result.scalars().all())

    async def _load_open_position_count(self, db: Any, work: ShadowEvaluationWork) -> int:
        result = await db.execute(
            select(func.count(Position.id)).where(
                Position.bot_id == work.subscription.bot_id,
                Position.account_id == work.subscription.account_id,
                Position.status == "open",
            )
        )
        return int(result.scalar() or 0)

    async def _current_suppression(
        self,
        db: Any,
        bot: Bot,
        position: Position | None,
        open_position_count: int,
        work: ShadowEvaluationWork,
        *,
        base_order_only: bool = False,
    ) -> str | None:
        product_id = work.snapshot.product_id
        if position is None:
            if not bot.is_active:
                return "stopped bot has no exact-account open position"
            if product_id not in bot.get_trading_pairs():
                return "product is no longer configured"
            config = bot.strategy_config or {}
            # Step 1c (B1): capacity counts against the deal-exchange
            # counting max (configured + net borrowed slots); the floor
            # of 1 applies to the configured basis before slots are added.
            from app.services.rebalance.deal_exchange_resolver import effective_counting_max
            configured_max = max(int(config.get("max_concurrent_deals", 1) or 1), 1)
            max_concurrent_deals = await effective_counting_max(db, bot, configured_max)
            if open_position_count >= max_concurrent_deals:
                return "bot has no capacity for a new position"
            if self.rebalancer_gate_predicate(bot.id) or self.rebalancer_overweight_predicate(bot.id):
                return "new entries blocked by current rebalancer gate"
            deal_cooldown = float(config.get("deal_cooldown_seconds", 0) or 0)
            if await get_deal_cooldown_remaining(db, bot, product_id, deal_cooldown) > 0:
                return "deal cooldown active for new entry"
            available_products = await self.available_products_loader(db)
            if available_products is None:
                return "listed-product cache is unavailable"
            if product_id not in available_products:
                return "product is no longer listed"
            if config.get("skip_stable_pairs", True) and self.stable_pair_predicate(product_id):
                return "stable product excluded by current policy"
            allowed_categories = config.get("allowed_categories")
            if allowed_categories:
                allowed = await self.category_filter(
                    db,
                    [product_id],
                    allowed_categories,
                    user_id=bot.user_id,
                )
                if product_id not in allowed:
                    return "product excluded by current category policy"

        queued_requirements_source = (
            work.subscription.evaluation_requirements
            if base_order_only
            else work.subscription.requirements
        )
        queued_requirements = {
            (required_product, timeframe): lookback
            for required_product, timeframe, lookback in queued_requirements_source
            if required_product == product_id
        }
        if base_order_only:
            current_requirements = self.phase_requirement_builder(bot, product_id, ())
            if not current_requirements:
                current_requirements = self.requirement_builder(bot, [product_id])
            if any(
                queued_requirements.get(key, 0) < lookback
                for key, lookback in current_requirements.items()
            ):
                return "current base-order candle requirements are unavailable"
        elif position and position.strategy_config_snapshot is not None:
            frozen_requirements = self.requirement_builder(
                bot,
                [product_id],
                strategy_config=position.strategy_config_snapshot,
            )
            if any(
                queued_requirements.get(key, 0) < lookback
                for key, lookback in frozen_requirements.items()
            ):
                return "frozen position candle requirements are unavailable"
        else:
            current_requirements = self.requirement_builder(bot, [product_id])
            if current_requirements != queued_requirements:
                return "strategy candle requirements changed after enqueue"
        config = (
            position.strategy_config_snapshot
            if position and position.strategy_config_snapshot is not None
            else bot.strategy_config
        )
        config = config or {}
        unsupported_reason = stream_new_entry_unsupported_reason(bot.strategy_type, config)
        if unsupported_reason:
            return unsupported_reason.replace("stream", "shadow")
        if strategy_needs_live_spread(bot.strategy_type, config) and (
            work.snapshot.best_bid is None or work.snapshot.best_ask is None
        ):
            return "live spread quote is unavailable"
        return None

    async def _analyze(
        self,
        bot: Bot,
        position: Position | None,
        work: ShadowEvaluationWork,
    ) -> ShadowEvaluationResult:
        analysis = await self.analyze_snapshot(bot, position, work)
        return self.result_from_analysis(work, analysis)

    @staticmethod
    def result_from_analysis(
        work: ShadowEvaluationWork,
        analysis: StreamSnapshotAnalysis,
        *,
        action: str = "hold",
        reason: str | None = None,
    ) -> ShadowEvaluationResult:
        if reason is None:
            strategy_signals, reason = ShadowStrategyEvaluator._signal_summary(analysis.signal)
        else:
            strategy_signals = strategy_signal_names(analysis.signal)
        return ShadowEvaluationResult(
            route=work.shadow_route,
            candle_start=work.trigger_start,
            status="evaluated",
            action=action,
            reason=reason,
            evaluated_at=datetime.now(timezone.utc),
            indicators=(
                dict(analysis.signal["indicators"])
                if analysis.signal and isinstance(analysis.signal.get("indicators"), dict)
                else None
            ),
            strategy_signals=strategy_signals,
            comparison_fingerprints=analysis.comparison_fingerprints,
        )

    async def analyze_snapshot(
        self,
        bot: Bot,
        position: Position | None,
        work: ShadowEvaluationWork,
    ) -> StreamSnapshotAnalysis:
        config = build_effective_strategy_config(bot, position)
        strategy_type = "indicator_based" if bot.strategy_type == "conditional_dca" else bot.strategy_type
        strategy = self.strategy_loader(strategy_type, config)
        candles_by_timeframe = {
            item.timeframe: [self._candle_mapping(candle) for candle in item.candles]
            for item in work.snapshot.series
        }
        fastest_candles = candles_by_timeframe[work.trigger_timeframe]
        current_price = float(fastest_candles[-1]["close"])
        position_projection = self._position_projection(position) if position else None
        previous_indicators = (
            dict(work.previous_indicators)
            if work.previous_indicators is not None
            else None
        )
        if position_projection is not None and previous_indicators is not None:
            position_projection.previous_indicators = dict(previous_indicators)
        effective_prior = previous_indicators
        if effective_prior is None and position_projection is not None:
            effective_prior = getattr(position_projection, "previous_indicators", None)
        effective_prior = effective_prior or None
        comparison_fingerprints = None
        if not config.get("max_hold_hours") and not config.get("speculative_max_hold_hours"):
            requirements = {
                timeframe: lookback
                for required_product, timeframe, lookback in work.subscription.evaluation_requirements
                if required_product == work.snapshot.product_id
            }
            comparison_fingerprints = {
                "input": candle_input_fingerprint(
                    work.snapshot.product_id,
                    {item.timeframe: item.candles for item in work.snapshot.series},
                    requirements,
                    as_of_end=work.snapshot.as_of_end,
                    current_price=current_price,
                ),
                "config": decision_state_fingerprint("config", config),
                "prior": decision_state_fingerprint("prior", effective_prior),
                "position": decision_state_fingerprint(
                    "position",
                    position_decision_context(position),
                ),
            }
        signal = await asyncio.to_thread(
            lambda: asyncio.run(
                strategy.analyze_signal(
                    fastest_candles,
                    current_price,
                    candles_by_timeframe,
                    position=position_projection,
                    previous_indicators_cache=previous_indicators,
                    db=None,
                    user_id=bot.user_id,
                    product_id=work.snapshot.product_id,
                    spread_pct=ticker_spread_pct({
                        "best_bid": work.snapshot.best_bid,
                        "best_ask": work.snapshot.best_ask,
                    }),
                )
            ),
        )
        if comparison_fingerprints is not None:
            comparison_fingerprints["decision"] = strategy_decision_fingerprint(signal)
        return StreamSnapshotAnalysis(
            strategy=strategy,
            config=config,
            candles=fastest_candles,
            candles_by_timeframe=candles_by_timeframe,
            current_price=current_price,
            signal=signal,
            comparison_fingerprints=comparison_fingerprints,
        )

    @staticmethod
    def _position_projection(position: Position) -> SimpleNamespace:
        values = {
            attribute.key: getattr(position, attribute.key)
            for attribute in sqlalchemy_inspect(Position).column_attrs
        }
        values["trades"] = tuple(
            SimpleNamespace(**{
                attribute.key: getattr(trade, attribute.key)
                for attribute in sqlalchemy_inspect(Trade).column_attrs
            })
            for trade in position.trades
        )
        return SimpleNamespace(**values)

    @staticmethod
    def _candle_mapping(candle: Any) -> dict[str, Any]:
        mapped = {
            "start": candle.start,
            "open": float(candle.open),
            "high": float(candle.high),
            "low": float(candle.low),
            "close": float(candle.close),
            "volume": float(candle.volume),
            "trade_count": candle.trade_count,
        }
        if candle._synthetic:
            mapped["_synthetic"] = True
        if candle._synthetic_count:
            mapped["_synthetic_count"] = candle._synthetic_count
            mapped["_synthetic_total"] = candle._synthetic_total
        return mapped

    @staticmethod
    def _signal_summary(signal: dict[str, Any] | None) -> tuple[tuple[str, ...], str]:
        if not signal:
            return (), "strategy returned no signal"
        signals = strategy_signal_names(signal)
        reason = f"raw strategy signals: {','.join(signals)}" if signals else "no raw strategy signals"
        return signals, reason

    @staticmethod
    def suppressed(work: ShadowEvaluationWork, reason: str) -> ShadowEvaluationResult:
        return ShadowEvaluationResult(
            route=work.shadow_route,
            candle_start=work.trigger_start,
            status="suppressed",
            action="skip",
            reason=reason[:MAX_SHADOW_RESULT_REASON_LENGTH],
            evaluated_at=datetime.now(timezone.utc),
        )
