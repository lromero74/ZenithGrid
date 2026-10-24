"""Standing public candle requirements for active Coinbase-account bots."""

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from sqlalchemy import case, exists, func, or_, select, tuple_
from sqlalchemy.orm import selectinload

from app.database import async_session_maker
from app.models import Account, Bot, Position, Trade
from app.services.stream_account_service import stream_account_filter
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex
from app.market_stream.ownership import stream_supports_new_entries
from app.services.account.account_access import manager_accounts_filter
from app.services.candle_requirements import (
    base_order_phase_is_applicable,
    build_bot_candle_requirements,
    build_phase_candle_requirements,
    merge_candle_requirements,
)
from app.services.coin_category_filter import filter_pairs_by_allowed_categories
from app.services.monitors.delisted_pair_monitor import is_stable_pair


class StreamRequirementLoader:
    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] = async_session_maker,
        category_filter: Callable[..., Awaitable[list[str]]] = filter_pairs_by_allowed_categories,
        requirement_builder: Callable[..., dict[tuple[str, str], int]] = (
            build_bot_candle_requirements
        ),
        frozen_requirement_builder: Callable[..., dict[tuple[str, str], int]] = (
            build_bot_candle_requirements
        ),
        phase_requirement_builder: Callable[..., dict[tuple[str, str], int]] = (
            build_phase_candle_requirements
        ),
        stable_pair_predicate: Callable[[str], bool] = is_stable_pair,
        subscription_only_bot_ids: Iterable[int] = (),
    ) -> None:
        stopped_ids = tuple(subscription_only_bot_ids)
        if any(not isinstance(bot_id, int) or isinstance(bot_id, bool) or bot_id <= 0 for bot_id in stopped_ids):
            raise ValueError("subscription-only stream bot ids must be positive integers")
        self.session_factory = session_factory
        self.category_filter = category_filter
        self.requirement_builder = requirement_builder
        self.frozen_requirement_builder = frozen_requirement_builder
        self.phase_requirement_builder = phase_requirement_builder
        self.stable_pair_predicate = stable_pair_predicate
        self.subscription_only_bot_ids = frozenset(stopped_ids)

    async def load_requirements(self, eligible_product_ids: Iterable[str]) -> dict[tuple[str, str], int]:
        return (await self.load_subscription_index(eligible_product_ids)).requirements

    async def load_subscription_index(self, eligible_product_ids: Iterable[str]) -> StreamSubscriptionIndex:
        eligible = set(eligible_product_ids)
        if not eligible:
            return StreamSubscriptionIndex(())
        async with self.session_factory() as db:
            has_open_position = exists(
                select(Position.id).where(
                    Position.bot_id == Bot.id,
                    Position.account_id == Bot.account_id,
                    Position.status == "open",
                )
            )
            result = await db.execute(
                select(Bot)
                .join(Account, Bot.account_id == Account.id)
                .options(selectinload(Bot.products))
                .where(
                    or_(
                        Bot.is_active.is_(True),
                        has_open_position,
                        Bot.id.in_(self.subscription_only_bot_ids),
                    ),
                    Bot.user_id.is_not(None),
                    Bot.account_id.is_not(None),
                    manager_accounts_filter(Bot.user_id),
                    stream_account_filter(),
                    Bot.exchange_type == "cex",
                    or_(Bot.market_type == "spot", Bot.market_type.is_(None)),
                )
                .order_by(Bot.id)
            )
            bots = list(result.scalars().all())
            bot_accounts = [(bot.id, bot.account_id) for bot in bots]
            open_positions_by_bot: dict[int, list[Position]] = {bot.id: [] for bot in bots}
            bots_with_open_positions = set()
            entry_trade_level_totals: dict[int, int] = {}
            if bot_accounts:
                position_result = await db.execute(
                    select(Position).where(
                        tuple_(Position.bot_id, Position.account_id).in_(bot_accounts),
                        Position.status == "open",
                    )
                )
                positions = list(position_result.scalars().all())
                for position in positions:
                    bots_with_open_positions.add(position.bot_id)
                    if position.product_id in eligible:
                        open_positions_by_bot[position.bot_id].append(position)
                if positions:
                    entry_side = case((Position.direction == "short", "sell"), else_="buy")
                    entry_levels = case(
                        (or_(Trade.dca_levels.is_(None), Trade.dca_levels == 0), 1),
                        else_=Trade.dca_levels,
                    )
                    levels_result = await db.execute(
                        select(Trade.position_id, func.sum(entry_levels))
                        .join(Position, Trade.position_id == Position.id)
                        .where(
                            tuple_(Position.bot_id, Position.account_id).in_(bot_accounts),
                            Position.status == "open",
                            Position.id.in_([position.id for position in positions]),
                            Trade.side == entry_side,
                        )
                        .group_by(Trade.position_id)
                    )
                    entry_trade_level_totals = {
                        int(position_id): int(total_levels or 0)
                        for position_id, total_levels in levels_result.all()
                    }
            subscriptions = []
            for bot in bots:
                open_positions = open_positions_by_bot[bot.id]
                open_position_pairs = {position.product_id for position in open_positions}
                subscription_only = (
                    not bot.is_active
                    and bot.id not in bots_with_open_positions
                    and bot.id in self.subscription_only_bot_ids
                )
                entry_pairs = await self._eligible_pairs(
                    db,
                    bot,
                    eligible,
                    open_position_pairs,
                    include_stopped=subscription_only,
                )
                requirement_sets = []
                if entry_pairs:
                    requirement_sets.append(self.requirement_builder(bot, entry_pairs))
                for position in open_positions:
                    product_id = position.product_id
                    frozen_config = position.strategy_config_snapshot
                    if frozen_config is not None:
                        requirement_sets.append(self.frozen_requirement_builder(
                            bot,
                            [product_id],
                            strategy_config=frozen_config,
                        ))
                    else:
                        requirement_sets.append(self.requirement_builder(bot, [product_id]))
                requirements = merge_candle_requirements(requirement_sets)
                if not requirements:
                    continue
                positions_by_product = {
                    product_id: [position for position in open_positions if position.product_id == product_id]
                    for product_id in {product for product, _timeframe in requirements}
                }
                evaluation_sets = []
                if not subscription_only:
                    for product_id in sorted(positions_by_product):
                        pair_positions = positions_by_product[product_id]
                        frozen_config = (
                            pair_positions[0].strategy_config_snapshot
                            if pair_positions and pair_positions[0].strategy_config_snapshot is not None
                            else None
                        )
                        evaluation_sets.append(self.phase_requirement_builder(
                            bot,
                            product_id,
                            pair_positions,
                            strategy_config=frozen_config,
                            entry_trade_level_totals=entry_trade_level_totals,
                        ))
                        if bot.is_active and base_order_phase_is_applicable(
                            bot.strategy_config or {}, pair_positions,
                            entry_trade_level_totals=entry_trade_level_totals,
                        ):
                            evaluation_sets.append(self.phase_requirement_builder(bot, product_id, ()))
                evaluation_requirements = merge_candle_requirements(evaluation_sets)
                if not subscription_only and not evaluation_requirements:
                    evaluation_requirements = requirements
                elif not subscription_only:
                    evaluation_requirements = {
                        key: requirements[key]
                        for key in evaluation_requirements
                        if key in requirements
                    }
                    if not evaluation_requirements:
                        evaluation_requirements = requirements
                subscriptions.append(BotStreamSubscription(
                    bot_id=bot.id,
                    category_user_id=bot.user_id,
                    account_id=bot.account_id,
                    strategy_type=bot.strategy_type,
                    requirements=tuple(
                        (product_id, timeframe, lookback)
                        for (product_id, timeframe), lookback in sorted(requirements.items())
                    ),
                    open_position_product_ids=tuple(sorted(open_position_pairs)),
                    evaluation_requirements=tuple(
                        (product_id, timeframe, lookback)
                        for (product_id, timeframe), lookback in sorted(evaluation_requirements.items())
                    ),
                    evaluation_enabled=not subscription_only,
                    streaming_enabled=(bot.strategy_config or {}).get("streaming_enabled"),
                    new_entry_supported=stream_supports_new_entries(
                        bot.strategy_type,
                        bot.strategy_config or {},
                    ),
                ))
        return StreamSubscriptionIndex(subscriptions)

    async def _eligible_pairs(
        self,
        db: Any,
        bot: Bot,
        eligible: set[str],
        open_position_pairs: set[str],
        *,
        include_stopped: bool = False,
    ) -> list[str]:
        if not bot.is_active and not include_stopped:
            return []
        pairs = list(dict.fromkeys(pair for pair in bot.get_trading_pairs() if pair in eligible))
        config = bot.strategy_config or {}
        if config.get("skip_stable_pairs", True):
            pairs = [pair for pair in pairs if not self.stable_pair_predicate(pair)]
        allowed_categories = config.get("allowed_categories")
        if pairs and allowed_categories:
            pairs = await self.category_filter(
                db,
                pairs,
                allowed_categories,
                user_id=bot.user_id,
            )
        return pairs
