"""Authoritative, read-only strategy evaluation for immutable stream snapshots."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app.database import async_session_maker
from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.shadow_state import ShadowEvaluationResult
from app.models import Account, Bot, Position, Trade
from app.monitor.pair_filters import get_cached_available_trading_products
from app.services.candle_requirements import build_bot_candle_requirements
from app.services.coin_category_filter import filter_pairs_by_allowed_categories
from app.services.monitors.delisted_pair_monitor import is_stable_pair
from app.strategies import StrategyRegistry
from app.strategies.indicator_based_helpers import needs_aggregate_indicators
from app.trading_engine.execution_mode import strategy_needs_live_spread


SUPPORTED_SHADOW_STRATEGIES = frozenset({"conditional_dca", "indicator_based"})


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
        stable_pair_predicate: Callable[[str], bool] = is_stable_pair,
        strategy_loader: Callable[[str, dict[str, Any]], Any] = StrategyRegistry.get_strategy,
    ) -> None:
        dependencies = (
            session_factory,
            available_products_loader,
            category_filter,
            requirement_builder,
            stable_pair_predicate,
            strategy_loader,
        )
        if any(not callable(dependency) for dependency in dependencies):
            raise ValueError("shadow evaluator dependencies must be callable")
        self.session_factory = session_factory
        self.available_products_loader = available_products_loader
        self.category_filter = category_filter
        self.requirement_builder = requirement_builder
        self.stable_pair_predicate = stable_pair_predicate
        self.strategy_loader = strategy_loader

    async def __call__(self, work: ShadowEvaluationWork) -> ShadowEvaluationResult:
        if not isinstance(work, ShadowEvaluationWork):
            raise ValueError("shadow evaluator work is invalid")
        if not work.snapshot.ready:
            reasons = ",".join(work.snapshot.blocked_reasons)
            return self._suppressed(work, f"snapshot blocked: {reasons}")

        async with self.session_factory() as db:
            try:
                bot = await self._load_scope(db, work)
                if bot is None:
                    return self._suppressed(work, "authoritative bot/account scope no longer valid")
                positions = await self._load_positions(db, work)
                if len(positions) > 1:
                    return self._suppressed(work, "multiple same-pair positions are not shadow-safe")
                position = positions[0] if positions else None
                suppression = await self._current_suppression(db, bot, position, work)
                if suppression:
                    return self._suppressed(work, suppression)
                return await self._analyze(bot, position, work)
            finally:
                await db.rollback()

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
                Account.is_active.is_(True),
                Account.type == "cex",
                or_(Account.exchange == "coinbase", Account.is_paper_trading.is_(True)),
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

    async def _current_suppression(
        self,
        db: Any,
        bot: Bot,
        position: Position | None,
        work: ShadowEvaluationWork,
    ) -> str | None:
        product_id = work.snapshot.product_id
        if position is None:
            if not bot.is_active:
                return "stopped bot has no exact-account open position"
            if product_id not in bot.get_trading_pairs():
                return "product is no longer configured"
            available_products = await self.available_products_loader(db)
            if available_products is None:
                return "listed-product cache is unavailable"
            if product_id not in available_products:
                return "product is no longer listed"
            config = bot.strategy_config or {}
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

        queued_requirements = {
            (required_product, timeframe): lookback
            for required_product, timeframe, lookback in work.subscription.requirements
            if required_product == product_id
        }
        if position and position.strategy_config_snapshot is not None:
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
        if bot.strategy_type not in SUPPORTED_SHADOW_STRATEGIES:
            return "strategy is not supported by shadow evaluation"
        config = (
            position.strategy_config_snapshot
            if position and position.strategy_config_snapshot is not None
            else bot.strategy_config
        )
        config = config or {}
        if strategy_needs_live_spread(bot.strategy_type, config):
            return "live spread is unavailable in shadow evaluation"
        if self._uses_external_indicators(config):
            return "external indicators are not shadow-safe"
        return None

    async def _analyze(
        self,
        bot: Bot,
        position: Position | None,
        work: ShadowEvaluationWork,
    ) -> ShadowEvaluationResult:
        config = (
            position.strategy_config_snapshot.copy()
            if position and position.strategy_config_snapshot is not None
            else (bot.strategy_config or {}).copy()
        )
        config["user_id"] = bot.user_id
        strategy = self.strategy_loader(bot.strategy_type, config)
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
        signal = await strategy.analyze_signal(
            fastest_candles,
            current_price,
            candles_by_timeframe,
            position=position_projection,
            previous_indicators_cache=previous_indicators,
            db=None,
            user_id=bot.user_id,
            product_id=work.snapshot.product_id,
            spread_pct=None,
        )
        strategy_signals, reason = self._signal_summary(signal)
        return ShadowEvaluationResult(
            route=work.shadow_route,
            candle_start=work.trigger_start,
            status="evaluated",
            action="hold",
            reason=reason,
            evaluated_at=datetime.now(timezone.utc),
            indicators=(
                dict(signal["indicators"])
                if signal and isinstance(signal.get("indicators"), dict)
                else None
            ),
            strategy_signals=strategy_signals,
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
        return {
            "start": candle.start,
            "open": float(candle.open),
            "high": float(candle.high),
            "low": float(candle.low),
            "close": float(candle.close),
            "volume": float(candle.volume),
            "trade_count": candle.trade_count,
        }

    @staticmethod
    def _signal_summary(signal: dict[str, Any] | None) -> tuple[tuple[str, ...], str]:
        if not signal:
            return (), "strategy returned no signal"
        signals = tuple(
            name
            for name, key in (
                ("base_order", "base_order_signal"),
                ("safety_order", "safety_order_signal"),
                ("take_profit", "take_profit_signal"),
            )
            if signal.get(key) is True
        )
        reason = f"raw strategy signals: {','.join(signals)}" if signals else "no raw strategy signals"
        return signals, reason

    @staticmethod
    def _uses_external_indicators(config: dict[str, Any]) -> bool:
        needs = needs_aggregate_indicators(
            config.get("base_order_conditions", []),
            config.get("safety_order_conditions", []),
            config.get("take_profit_conditions", []),
        )
        return needs["ai_buy"] or needs["ai_sell"] or needs["fear_greed"]

    @staticmethod
    def _suppressed(work: ShadowEvaluationWork, reason: str) -> ShadowEvaluationResult:
        return ShadowEvaluationResult(
            route=work.shadow_route,
            candle_start=work.trigger_start,
            status="suppressed",
            action="skip",
            reason=reason,
            evaluated_at=datetime.now(timezone.utc),
        )
