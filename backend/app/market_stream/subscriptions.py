"""Immutable account-scoped routing for shadow candle evaluation."""

import hashlib
import json
from dataclasses import dataclass
from typing import Iterable

from app.services.candle_requirements import merge_candle_requirements
from app.utils.candle_utils import TIMEFRAME_MAP


DEFAULT_MAX_SHADOW_ROUTES = 5_000


def subscription_fingerprint(subscription: "BotStreamSubscription") -> str:
    if not isinstance(subscription, BotStreamSubscription):
        raise ValueError("stream subscription fingerprint requires a subscription")
    payload = {
        "account_id": subscription.account_id,
        "bot_id": subscription.bot_id,
        "category_user_id": subscription.category_user_id,
        "open_position_product_ids": sorted(subscription.open_position_product_ids),
        "requirements": sorted(subscription.requirements),
        "strategy_type": subscription.strategy_type,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BotStreamSubscription:
    bot_id: int
    category_user_id: int
    account_id: int
    strategy_type: str
    requirements: tuple[tuple[str, str, int], ...]
    open_position_product_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        identities = (self.bot_id, self.category_user_id, self.account_id)
        if any(not isinstance(value, int) or isinstance(value, bool) for value in identities):
            raise ValueError("stream subscription identity values must be integers")
        if self.bot_id <= 0 or self.category_user_id <= 0 or self.account_id <= 0:
            raise ValueError("stream subscription requires positive bot, user, and account scope")
        if not self.strategy_type or not self.requirements:
            raise ValueError("stream subscription requires a strategy and candle requirements")
        requirement_keys = set()
        products = set()
        for product_id, timeframe, lookback in self.requirements:
            if (
                not product_id
                or timeframe not in TIMEFRAME_MAP
                or not isinstance(lookback, int)
                or isinstance(lookback, bool)
                or lookback <= 0
            ):
                raise ValueError("stream subscription requirement is invalid")
            key = (product_id, timeframe)
            if key in requirement_keys:
                raise ValueError("stream subscription requirement is duplicated")
            requirement_keys.add(key)
            products.add(product_id)
        if len(set(self.open_position_product_ids)) != len(self.open_position_product_ids):
            raise ValueError("stream subscription open-position products must be unique")
        if set(self.open_position_product_ids) - products:
            raise ValueError("stream subscription open-position product lacks candle requirements")


class StreamSubscriptionIndex:
    def __init__(self, subscriptions: Iterable[BotStreamSubscription]) -> None:
        ordered = tuple(sorted(subscriptions, key=lambda subscription: subscription.bot_id))
        by_bot = {}
        by_close: dict[tuple[str, str], list[BotStreamSubscription]] = {}
        requirement_sets = []
        route_count = 0
        for subscription in ordered:
            if subscription.bot_id in by_bot:
                raise ValueError("stream subscription index contains a duplicate bot")
            by_bot[subscription.bot_id] = subscription
            per_product: dict[str, list[str]] = {}
            requirements = {}
            for product_id, timeframe, lookback in subscription.requirements:
                requirements[(product_id, timeframe)] = lookback
                per_product.setdefault(product_id, []).append(timeframe)
            requirement_sets.append(requirements)
            route_count += len(per_product)
            for product_id, timeframes in per_product.items():
                fastest = min(timeframes, key=TIMEFRAME_MAP.__getitem__)
                by_close.setdefault((product_id, fastest), []).append(subscription)
        self._subscriptions = ordered
        self._by_bot = by_bot
        self._by_close = {
            key: tuple(sorted(values, key=lambda subscription: subscription.bot_id))
            for key, values in by_close.items()
        }
        self._requirements = merge_candle_requirements(requirement_sets)
        self._route_count = route_count

    @property
    def subscriptions(self) -> tuple[BotStreamSubscription, ...]:
        return self._subscriptions

    @property
    def requirements(self) -> dict[tuple[str, str], int]:
        return dict(self._requirements)

    @property
    def route_count(self) -> int:
        return self._route_count

    def subscription_for_bot(self, bot_id: int) -> BotStreamSubscription | None:
        return self._by_bot.get(bot_id)

    def subscriptions_for_close(
        self,
        product_id: str,
        timeframe: str,
    ) -> tuple[BotStreamSubscription, ...]:
        return self._by_close.get((product_id, timeframe), ())

    def requirements_for_close(self, product_id: str, timeframe: str) -> dict[str, int]:
        requirements = {}
        for subscription in self.subscriptions_for_close(product_id, timeframe):
            for required_product, required_timeframe, lookback in subscription.requirements:
                if required_product != product_id:
                    continue
                requirements[required_timeframe] = max(
                    requirements.get(required_timeframe, 0),
                    lookback,
                )
        return requirements
