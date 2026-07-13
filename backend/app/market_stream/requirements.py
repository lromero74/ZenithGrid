"""Standing public candle requirements for active Coinbase-account bots."""

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from sqlalchemy import or_, select, tuple_
from sqlalchemy.orm import selectinload

from app.database import async_session_maker
from app.models import Account, Bot, Position
from app.services.candle_requirements import build_bot_candle_requirements, merge_candle_requirements
from app.services.coin_category_filter import filter_pairs_by_allowed_categories
from app.services.monitors.delisted_pair_monitor import is_stable_pair


class StreamRequirementLoader:
    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] = async_session_maker,
        category_filter: Callable[..., Awaitable[list[str]]] = filter_pairs_by_allowed_categories,
        requirement_builder: Callable[[Bot, Iterable[str]], dict[tuple[str, str], int]] = (
            build_bot_candle_requirements
        ),
        stable_pair_predicate: Callable[[str], bool] = is_stable_pair,
    ) -> None:
        self.session_factory = session_factory
        self.category_filter = category_filter
        self.requirement_builder = requirement_builder
        self.stable_pair_predicate = stable_pair_predicate

    async def load_requirements(self, eligible_product_ids: Iterable[str]) -> dict[tuple[str, str], int]:
        eligible = set(eligible_product_ids)
        if not eligible:
            return {}
        async with self.session_factory() as db:
            result = await db.execute(
                select(Bot)
                .join(Account, Bot.account_id == Account.id)
                .options(selectinload(Bot.products))
                .where(
                    Bot.is_active.is_(True),
                    Account.is_active.is_(True),
                    Account.type == "cex",
                    or_(Account.exchange == "coinbase", Account.is_paper_trading.is_(True)),
                )
                .order_by(Bot.id)
            )
            bots = list(result.scalars().all())
            bot_accounts = [(bot.id, bot.account_id) for bot in bots]
            open_pairs_by_bot: dict[int, set[str]] = {bot.id: set() for bot in bots}
            if bot_accounts:
                position_result = await db.execute(
                    select(Position.bot_id, Position.product_id).where(
                        tuple_(Position.bot_id, Position.account_id).in_(bot_accounts),
                        Position.status == "open",
                        Position.product_id.in_(eligible),
                    )
                )
                for bot_id, product_id in position_result.all():
                    if product_id:
                        open_pairs_by_bot[bot_id].add(product_id)
            requirement_sets = []
            for bot in bots:
                pairs = await self._eligible_pairs(db, bot, eligible, open_pairs_by_bot[bot.id])
                requirement_sets.append(self.requirement_builder(bot, pairs))
        return merge_candle_requirements(requirement_sets)

    async def _eligible_pairs(
        self,
        db: Any,
        bot: Bot,
        eligible: set[str],
        open_position_pairs: set[str],
    ) -> list[str]:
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
        return pairs + sorted(open_position_pairs - set(pairs))
