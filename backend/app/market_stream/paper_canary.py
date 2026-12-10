"""Fail-closed admission checks for one exact paper execution canary."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.models import is_valid_product_id
from app.market_stream.ownership import stream_new_entry_unsupported_reason
from app.market_stream.route_ownership import OwnershipEngine, RouteOwnershipRecord, RouteOwnershipScope
from app.market_stream.subscriptions import BotStreamSubscription
from app.models.trading import Account, Bot
from app.models.trading_activity import Position


MINIMUM_PAPER_CANARY_PRODUCTS = 20
QUANTITATIVE_PAPER_CANARY_WAIVERS = frozenset({
    "evidence_window",
    "sample_volume",
    "product_sample_coverage_95",
    "canonical_sample_volume",
    "restart_recovery_observed",
    "reconnect_recovery_observed",
    "candle_progress_fresh",
    "availability_99_9",
    "on_time_99_9",
    "gap_recovery_observed",
})


@dataclass(frozen=True)
class PaperCanaryRoute:
    account_id: int
    bot_id: int
    category_user_id: int
    product_ids: tuple[str, ...]
    product_count: int


def parse_paper_canary_route(raw: str) -> tuple[int, int, int]:
    """Parse an exact account, bot, and category-user route."""
    try:
        parts = tuple(int(part.strip()) for part in raw.split(":"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("paper canary route must use account_id:bot_id:category_user_id") from exc
    if len(parts) != 3 or any(value <= 0 for value in parts):
        raise ValueError("paper canary route must use positive account_id:bot_id:category_user_id values")
    return parts


def validate_paper_canary_admission(
    config: StreamMarketDataConfig,
    acceptance: dict[str, Any],
    *,
    resource_budget_reviewed: bool,
    stream_owned: int,
    accept_incomplete_quantitative_evidence: bool = False,
) -> None:
    """Require a completed shadow gate and a clean transition source state."""
    if not isinstance(config, StreamMarketDataConfig):
        raise ValueError("paper canary admission requires validated stream configuration")
    if not isinstance(accept_incomplete_quantitative_evidence, bool):
        raise ValueError("quantitative evidence waiver must be boolean")
    shadow_only = (
        config.enabled
        and config.shadow_mode
        and config.shadow_evaluation_enabled
        and not config.execution_enabled
        and not config.canary_routes
        and not config.canary_bot_ids
    )
    if not shadow_only:
        raise ValueError("paper canary admission requires clean shadow-only stream configuration")
    if resource_budget_reviewed is not True:
        raise ValueError("paper canary admission requires explicit resource budget review")
    if not isinstance(acceptance, dict):
        raise ValueError("paper canary admission requires the complete Phase 3 gate: acceptance_not_ready")
    if acceptance.get("ready_for_phase_4") is not True:
        failed = acceptance.get("blocking_failed_checks", acceptance.get("failed_checks", []))
        failed_names = {str(value) for value in failed} if isinstance(failed, list) else set()
        if (
            not accept_incomplete_quantitative_evidence
            or not failed_names
            or not failed_names <= QUANTITATIVE_PAPER_CANARY_WAIVERS
        ):
            detail = ",".join(str(value) for value in failed) if isinstance(failed, list) else "acceptance_not_ready"
            raise ValueError(f"paper canary admission requires the complete Phase 3 gate: {detail}")
    if not isinstance(stream_owned, int) or isinstance(stream_owned, bool) or stream_owned < 0:
        raise ValueError("paper canary stream-owned route count is invalid")
    if stream_owned:
        raise ValueError("paper canary admission requires zero pre-existing stream-owned routes")


def validate_paper_canary_activation(
    config: StreamMarketDataConfig,
    execution_health: dict[str, Any],
    ownership_records: tuple[RouteOwnershipRecord, ...],
    *,
    route: tuple[int, int, int],
    expected_products: int,
    expected_subscription_fingerprint: str,
    leased_scopes: set[RouteOwnershipScope],
) -> None:
    """Require complete, leased ownership for exactly one configured paper route."""
    if not isinstance(config, StreamMarketDataConfig) or not (
        config.enabled
        and not config.shadow_mode
        and not config.shadow_evaluation_enabled
        and config.execution_enabled
        and route in config.canary_routes
        and not config.canary_bot_ids
    ):
        raise ValueError("paper canary activation configuration is not exact")
    if (
        len(route) != 3
        or any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in route)
        or not isinstance(expected_products, int)
        or isinstance(expected_products, bool)
        or expected_products <= 0
        or not isinstance(expected_subscription_fingerprint, str)
        or len(expected_subscription_fingerprint) != 64
        or any(character not in "0123456789abcdef" for character in expected_subscription_fingerprint)
    ):
        raise ValueError("paper canary activation expectation is invalid")
    if not isinstance(execution_health, dict):
        raise ValueError("paper canary execution health is unavailable")
    expected_health = {
        "enabled": True,
        "renewal_running": True,
        "activation_failures": 0,
        "renewal_failures": 0,
        "renewal_losses": 0,
        "handback_failures": 0,
    }
    for name, expected in expected_health.items():
        if execution_health.get(name) != expected:
            raise ValueError(f"paper canary execution health failed: {name}")
    target_routes = execution_health.get("target_routes")
    active_routes = execution_health.get("active_routes")
    if (
        target_routes != active_routes
        or not isinstance(target_routes, int)
        or isinstance(target_routes, bool)
        or target_routes < expected_products
    ):
        raise ValueError("paper canary execution health failed: target_routes")

    if any(not isinstance(record, RouteOwnershipRecord) for record in ownership_records):
        raise ValueError("paper canary ownership state is invalid")
    stream_records = tuple(
        record for record in ownership_records if record.engine is not OwnershipEngine.REST
    )
    if any(
        (record.scope.account_id, record.scope.bot_id, record.scope.category_user_id) not in config.canary_routes
        for record in stream_records
    ):
        raise ValueError("stream ownership exists outside the exact canary route")
    route_records = tuple(
        record for record in stream_records
        if (record.scope.account_id, record.scope.bot_id, record.scope.category_user_id) == route
    )
    scopes = {record.scope for record in route_records}
    products = {record.scope.product_id for record in route_records}
    if (
        len(route_records) != expected_products
        or len(scopes) != expected_products
        or len(products) != expected_products
        or any(record.engine is not OwnershipEngine.STREAM for record in route_records)
    ):
        raise ValueError("paper canary stream-owned route activation failed")
    if any(
        record.subscription_fingerprint != expected_subscription_fingerprint
        for record in route_records
    ):
        raise ValueError("paper canary subscription fingerprint changed during activation")
    if leased_scopes != scopes:
        raise ValueError("paper canary stream lease coverage is incomplete")


async def validate_paper_canary_route(
    db: Any,
    *,
    account_id: int,
    bot_id: int,
    category_user_id: int,
    minimum_products: int = MINIMUM_PAPER_CANARY_PRODUCTS,
    require_flat: bool = True,
    allow_real: bool = False,
    require_active: bool = True,
) -> PaperCanaryRoute:
    """Validate one active, flat, exact-account paper bot for stream execution."""
    scope = (account_id, bot_id, category_user_id)
    if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in scope):
        raise ValueError("paper canary scope ids must be positive integers")
    if not isinstance(minimum_products, int) or isinstance(minimum_products, bool) or minimum_products <= 0:
        raise ValueError("paper canary minimum product count must be a positive integer")
    if not isinstance(require_flat, bool):
        raise ValueError("paper canary flat-position requirement must be boolean")
    if not isinstance(allow_real, bool) or not isinstance(require_active, bool):
        raise ValueError("paper canary real/active flags must be boolean")

    result = await db.execute(
        select(Account, Bot)
        .join(Bot, Bot.account_id == Account.id)
        .where(
            Account.id == account_id,
            Account.user_id == category_user_id,
            Bot.id == bot_id,
            Bot.account_id == account_id,
            Bot.user_id == category_user_id,
        )
    )
    row = result.one_or_none()
    if row is None:
        raise ValueError("paper canary exact account/bot/category-user route was not found")
    account, bot = row
    if not account.is_active or account.type != "cex":
        raise ValueError("stream canary requires an active CEX account")
    if account.is_paper_trading is not True:
        if not allow_real:
            raise ValueError("paper canary requires an active CEX paper-trading account")
        if account.exchange not in (None, "coinbase"):
            raise ValueError("real stream canary requires a Coinbase CEX account")
    if bot.exchange_type != "cex" or bot.market_type != "spot":
        raise ValueError("stream canary requires a CEX spot bot")
    if require_active and not bot.is_active:
        raise ValueError("paper canary requires an active bot using CEX spot execution")
    unsupported = stream_new_entry_unsupported_reason(bot.strategy_type, bot.strategy_config)
    if unsupported is not None:
        raise ValueError(f"paper canary bot is not stream-compatible: {unsupported}")

    products = tuple(bot.product_ids or ())
    if (
        len(products) < minimum_products
        or len(set(products)) != len(products)
        or any(not is_valid_product_id(product_id) for product_id in products)
    ):
        raise ValueError(f"paper canary requires at least {minimum_products} unique products")

    if require_flat:
        open_position = await db.execute(
            select(Position.id)
            .where(
                Position.account_id == account_id,
                Position.bot_id == bot_id,
                Position.status == "open",
            )
            .limit(1)
        )
        if open_position.scalar_one_or_none() is not None:
            raise ValueError("paper canary requires zero exact-scope open positions")
    return PaperCanaryRoute(
        account_id=account_id,
        bot_id=bot_id,
        category_user_id=category_user_id,
        product_ids=products,
        product_count=len(products),
    )


def validate_paper_canary_subscription(
    candidate: PaperCanaryRoute,
    subscription: BotStreamSubscription | None,
) -> tuple[str, ...]:
    """Return the authoritative filtered products that would transfer ownership."""
    if not isinstance(candidate, PaperCanaryRoute) or not isinstance(subscription, BotStreamSubscription):
        raise ValueError("paper canary subscription is unavailable")
    if (
        subscription.account_id,
        subscription.bot_id,
        subscription.category_user_id,
    ) != (
        candidate.account_id,
        candidate.bot_id,
        candidate.category_user_id,
    ):
        raise ValueError("paper canary subscription does not match the exact route")
    if not subscription.evaluation_enabled or not subscription.new_entry_supported:
        raise ValueError("paper canary subscription is not executable")
    routed = {
        product_id for product_id, _timeframe, _lookback in subscription.evaluation_requirements
    }
    filtered = tuple(product_id for product_id in candidate.product_ids if product_id in routed)
    if len(filtered) < MINIMUM_PAPER_CANARY_PRODUCTS:
        raise ValueError(
            f"paper canary requires at least {MINIMUM_PAPER_CANARY_PRODUCTS} filtered products"
        )
    return filtered
