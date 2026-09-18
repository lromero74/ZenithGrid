"""Immutable account-scoped routing for shadow candle evaluation."""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Iterable

from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.ownership import EvaluationEngine, get_bot_evaluation_engine
from app.services.candle_requirements import merge_candle_requirements
from app.utils.candle_utils import TIMEFRAME_MAP


DEFAULT_MAX_SHADOW_ROUTES = 5_000


def subscription_fingerprint(subscription: "BotStreamSubscription") -> str:
    if not isinstance(subscription, BotStreamSubscription):
        raise ValueError("stream subscription fingerprint requires a subscription")
    if subscription._fingerprint:
        return subscription._fingerprint
    payload = {
        "account_id": subscription.account_id,
        "bot_id": subscription.bot_id,
        "category_user_id": subscription.category_user_id,
        "evaluation_enabled": subscription.evaluation_enabled,
        "open_position_product_ids": sorted(subscription.open_position_product_ids),
        "evaluation_requirements": sorted(subscription.evaluation_requirements),
        "requirements": sorted(subscription.requirements),
        "strategy_type": subscription.strategy_type,
        "new_entry_supported": subscription.new_entry_supported,
        "streaming_enabled": subscription.streaming_enabled,
        "position_phases_supported": sorted(subscription.position_phases_supported),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    object.__setattr__(subscription, "_fingerprint", fingerprint)
    return fingerprint


@dataclass(frozen=True)
class BotStreamSubscription:
    bot_id: int
    category_user_id: int
    account_id: int
    strategy_type: str
    requirements: tuple[tuple[str, str, int], ...]
    open_position_product_ids: tuple[str, ...]
    evaluation_requirements: tuple[tuple[str, str, int], ...] | None = None
    evaluation_enabled: bool = True
    new_entry_supported: bool = False
    streaming_enabled: bool | None = None
    position_phases_supported: tuple[str, ...] = ()
    _fingerprint: str = field(init=False, default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        identities = (self.bot_id, self.category_user_id, self.account_id)
        if any(not isinstance(value, int) or isinstance(value, bool) for value in identities):
            raise ValueError("stream subscription identity values must be integers")
        if self.bot_id <= 0 or self.category_user_id <= 0 or self.account_id <= 0:
            raise ValueError("stream subscription requires positive bot, user, and account scope")
        if not isinstance(self.evaluation_enabled, bool):
            raise ValueError("stream subscription evaluation flag must be boolean")
        if self.streaming_enabled is not None and not isinstance(self.streaming_enabled, bool):
            raise ValueError("stream subscription streaming preference must be boolean")
        if not isinstance(self.new_entry_supported, bool):
            raise ValueError("stream subscription new-entry support flag must be boolean")
        if not isinstance(self.position_phases_supported, tuple):
            raise ValueError("stream subscription position phases must be a tuple")
        seen_phases = set()
        for phase in self.position_phases_supported:
            if phase not in ("safety_order", "take_profit"):
                raise ValueError(f"stream subscription position phase {phase!r} is invalid")
            if phase in seen_phases:
                raise ValueError(f"stream subscription position phase {phase!r} is duplicated")
            seen_phases.add(phase)
        if not self.strategy_type or not self.requirements:
            raise ValueError("stream subscription requires a strategy and candle requirements")
        retained_lookbacks = {}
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
            if key in retained_lookbacks:
                raise ValueError("stream subscription requirement is duplicated")
            retained_lookbacks[key] = lookback
            products.add(product_id)
        evaluation_requirements = self.evaluation_requirements
        if evaluation_requirements is None:
            evaluation_requirements = self.requirements
            object.__setattr__(self, "evaluation_requirements", evaluation_requirements)
        if not self.evaluation_enabled and evaluation_requirements:
            raise ValueError("stream subscription-only bot cannot have evaluation routes")
        evaluation_keys = set()
        evaluation_products = set()
        for product_id, timeframe, lookback in evaluation_requirements:
            key = (product_id, timeframe)
            if (
                key not in retained_lookbacks
                or key in evaluation_keys
                or lookback != retained_lookbacks[key]
            ):
                raise ValueError("stream evaluation requirement must match retained history")
            evaluation_keys.add(key)
            evaluation_products.add(product_id)
        if self.evaluation_enabled and evaluation_products != products:
            raise ValueError("stream evaluation requirements must route every retained product")
        if len(set(self.open_position_product_ids)) != len(self.open_position_product_ids):
            raise ValueError("stream subscription open-position products must be unique")
        if set(self.open_position_product_ids) - products:
            raise ValueError("stream subscription open-position product lacks candle requirements")
        subscription_fingerprint(self)

    def execution_enabled_for(self, config: StreamMarketDataConfig) -> bool:
        """Resolve execution only for eligible, locally supported scoped subscriptions."""
        return self.evaluation_enabled and self.new_entry_supported and get_bot_evaluation_engine(
            self.account_id, self.bot_id, self.category_user_id, config,
            strategy_type=self.strategy_type,
            strategy_config={"streaming_enabled": self.streaming_enabled},
            account_eligible=True,
        ) is EvaluationEngine.STREAM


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
            for product_id, timeframe, _lookback in subscription.evaluation_requirements:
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
            for required_product, required_timeframe, lookback in subscription.evaluation_requirements:
                if required_product != product_id:
                    continue
                requirements[required_timeframe] = max(
                    requirements.get(required_timeframe, 0),
                    lookback,
                )
        return requirements

    def requirements_for_routes(
        self,
        routes: Iterable[tuple[int, int, int]],
    ) -> dict[tuple[str, str], int]:
        """Return merged public candle requirements for exact account-scoped routes."""
        return self.for_routes(routes).requirements

    def for_routes(
        self,
        routes: Iterable[tuple[int, int, int]],
    ) -> "StreamSubscriptionIndex":
        """Return the exact account-scoped subset required for one shadow cohort."""
        selected = []
        seen_routes = set()
        for account_id, bot_id, category_user_id in routes:
            route = (account_id, bot_id, category_user_id)
            if route in seen_routes:
                raise ValueError("stream acceptance routes cannot contain duplicates")
            seen_routes.add(route)
            subscription = self._by_bot.get(bot_id)
            if subscription is None or (
                subscription.account_id,
                subscription.bot_id,
                subscription.category_user_id,
            ) != route:
                raise ValueError("stream acceptance route is not in the subscription index")
            selected.append(subscription)
        if not selected:
            raise ValueError("stream acceptance routes cannot be empty")
        return StreamSubscriptionIndex(selected)

    def for_present_routes(
        self,
        routes: Iterable[tuple[int, int, int]],
    ) -> "StreamSubscriptionIndex":
        """Return live canary subscriptions, skipping stopped/unindexed routes."""
        selected = []
        seen_routes = set()
        for account_id, bot_id, category_user_id in routes:
            route = (account_id, bot_id, category_user_id)
            if route in seen_routes:
                raise ValueError("stream execution routes cannot contain duplicates")
            seen_routes.add(route)
            subscription = self._by_bot.get(bot_id)
            if subscription is None or (
                subscription.account_id,
                subscription.bot_id,
                subscription.category_user_id,
            ) != route:
                continue
            selected.append(subscription)
        if not selected:
            raise ValueError("stream execution has no live canary subscriptions")
        return StreamSubscriptionIndex(selected)
