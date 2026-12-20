"""Adaptive bot-budget reallocation inside a rebalancer currency group.

The slider targets stay the anchor: every pass recomputes effective budgets
from the targets, so reversibility is structural — when contention disappears
the outputs equal the targets again.

A pass moves percentage points from idle bots to full bots:

- A *borrower* is at capacity (open deals >= effective max deals) and asks
  for one more soft-ceiling-sized deal.
- A *lender* is below capacity and offers its unused target share down to a
  floor of one soft-ceiling deal (``required_per_deal_pct`` — the same
  per-deal cost the soft-ceiling calculation uses, so there is exactly one
  formula for "what a deal costs").
- Totals are conserved by construction, so the group can never exceed
  ``max_total_pct``. No borrowers or no spare means no-op.

The engine is pure (no DB, no exchange); the caller in this module gathers
inputs and computes the allocations, but persists nothing to any bot row:
``Bot.budget_percentage`` is user-owned config (set on the bot create/edit
form) and the rebalancer never writes it. The slider target lives in
``bot_rebalancer_target_pct``.
"""

import logging
import time
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, Optional, Sequence

from app.services.rebalance.dynamic_max import (
    compute_group_stress,
    position_so_depth,
    resolve_dynamic_max,
    scale_targets_to_effective_max,
    stamp_dynamic_max_status,
)
from app.trading_engine.dynamic_ceiling import apply_stored_dynamic_cap

logger = logging.getLogger(__name__)

# Adjustments smaller than this (percentage points) snap back to target so
# consecutive passes do not churn the live budget over noise.
ADAPTIVE_SNAP_PCT = 0.05

# Minimum seconds between adaptive passes per (account, currency) group.
ADAPTIVE_PASS_MIN_INTERVAL_SECONDS = 300

# Only count (and log) computed allocations that moved at least this far
# from the live value (percentage points) — gates the computed-moved
# count/log so a converged pass stays quiet.
ADAPTIVE_WRITE_EPSILON_PCT = 0.05

# Lender/borrower intensity: how strongly idle share is lent each pass.
# Light lenders keep a two-deal reserve; heavy borrowers ask two deals.
# Unknown values fail closed to medium (today's behavior).
ADAPTIVE_INTENSITIES = ("light", "medium", "heavy")
ADAPTIVE_ASK_DEALS = {"light": 1, "medium": 1, "heavy": 2}
ADAPTIVE_RESERVE_DEALS = {"light": 2, "medium": 1, "heavy": 1}

_last_pass_at: dict[tuple[int, str], float] = {}


@dataclass(frozen=True)
class AdaptiveBotState:
    """One participating bot's snapshot for a single adaptive pass."""

    bot_id: int
    target_pct: float
    open_deals: int
    effective_max: int
    # One soft-ceiling deal as % of aggregate (the lender floor basis).
    # Unknown/zero means the bot sits out this pass (fail closed).
    required_per_deal_pct: float
    # Fraction 0..1 of the target-based budget currently deployed.
    # None = unknown -> the bot may borrow but never lends.
    utilization: Optional[float]


def _is_finite_positive(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def normalize_adaptive_intensity(value: Any) -> str:
    """Map a stored intensity to light/medium/heavy; unknown fails closed to medium."""
    text = str(value or "").strip().lower()
    return text if text in ADAPTIVE_INTENSITIES else "medium"


def compute_adaptive_allocations(
    bots: Sequence[AdaptiveBotState],
    max_total_pct: float,
    intensity: str = "medium",
) -> dict[int, float]:
    """Return the effective budget % per bot for this pass.

    Every bot maps to at least its target when there is nothing to move;
    borrowers rise above target and lenders fall toward (never below) their
    reserve floor, with the moved total conserved. Intensity scales both
    sides: light lenders keep a two-deal reserve, heavy borrowers ask two
    deals per pass; the one-deal floor is inviolable at every level.
    """
    intensity = normalize_adaptive_intensity(intensity)
    ask_deals = ADAPTIVE_ASK_DEALS[intensity]
    reserve_deals = ADAPTIVE_RESERVE_DEALS[intensity]
    result = {b.bot_id: b.target_pct for b in bots}
    valid = [
        b for b in bots
        if b.target_pct > 0 and b.effective_max >= 1 and _is_finite_positive(b.required_per_deal_pct)
    ]
    if not valid:
        return result
    borrowers = [b for b in valid if b.open_deals >= b.effective_max]
    lenders = [
        b for b in valid
        if b.open_deals < b.effective_max and b.utilization is not None
    ]
    if not borrowers or not lenders:
        return result

    floor = {b.bot_id: min(b.target_pct, b.required_per_deal_pct * reserve_deals) for b in valid}
    spare = {
        b.bot_id: max(0.0, b.target_pct * (1.0 - b.utilization) - floor[b.bot_id])  # type: ignore[operator]
        for b in lenders
    }
    need = {b.bot_id: b.required_per_deal_pct * ask_deals for b in borrowers}
    total_spare = sum(spare.values())
    total_need = sum(need.values())
    if total_spare <= 0 or total_need <= 0:
        return result

    give = min(total_need, total_spare)
    for b in borrowers:
        result[b.bot_id] = b.target_pct + need[b.bot_id] * (give / total_need)
    for b in lenders:
        if spare[b.bot_id] > 0:
            result[b.bot_id] = b.target_pct - spare[b.bot_id] * (give / total_spare)

    for bot_id, target in ((b.bot_id, b.target_pct) for b in bots):
        if abs(result[bot_id] - target) < ADAPTIVE_SNAP_PCT:
            result[bot_id] = target
        elif result[bot_id] < 0:
            result[bot_id] = 0.0

    # Conservation: every point lent is a point borrowed, so the group total
    # still equals the slider total (which the save path already caps at
    # max_total_pct) up to snap dust.
    return result


def adaptive_pass_due(account_id: int, base_currency: str, *, now: Optional[float] = None) -> bool:
    """Throttle gate: at most one adaptive pass per group per interval."""
    key = (account_id, base_currency)
    at = now if now is not None else time.monotonic()
    last = _last_pass_at.get(key)
    # No recorded pass means due: defaulting to 0.0 would read as "just ran"
    # whenever the monotonic clock is younger than the interval (fresh CI
    # runners, hosts rebooted moments before the trader starts).
    if last is not None and at - last < ADAPTIVE_PASS_MIN_INTERVAL_SECONDS:
        return False
    _last_pass_at[key] = at
    return True


def reset_adaptive_pass_throttle() -> None:
    """Forget throttle state (tests)."""
    _last_pass_at.clear()


async def maybe_run_adaptive_pass(runner: Any, db: Any, bot: Any) -> None:
    """Best-effort group adaptive pass, throttled per (account, currency).

    Called once per bot cycle; the first bot crossing the throttle runs the
    group pass. Never raises — a failed pass must not break the bot cycle.
    """
    try:
        if not getattr(bot, "bot_rebalancer_enabled", False):
            return
        if not getattr(bot, "is_active", False):
            return
        if getattr(bot, "strategy_type", None) == "grid":
            return
        account_id = getattr(bot, "account_id", None)
        if account_id is None:
            return
        get_quote = getattr(bot, "get_quote_currency", None)
        currency = get_quote() if callable(get_quote) else None
        if not currency:
            return
        if not adaptive_pass_due(account_id, currency):
            return
        exchange = getattr(runner, "exchange", None)
        if exchange is None:
            return
        await run_adaptive_budget_pass(db, exchange, account_id, currency)
    except Exception as exc:
        logger.warning(
            "Adaptive budget pass skipped for account %s: %s",
            getattr(bot, "account_id", None), exc,
        )


async def run_adaptive_budget_pass(db: Any, exchange: Any, account_id: int, base_currency: str) -> int:
    """Recompute one group's effective budgets from slider targets.

    Returns the number of bots whose computed allocation differs from their
    live ``budget_percentage`` beyond ``ADAPTIVE_WRITE_EPSILON_PCT``. The
    pass persists nothing to any bot row — ``budget_percentage`` is
    user-owned config; only the dynamic-max status stamp on the group row
    is committed. Scoped strictly to ``account_id`` — a second account
    (same user or not) is never read or written.
    """
    from sqlalchemy import select
    from sqlalchemy.exc import DBAPIError

    from app.services.rebalance.rebalancer_gates import get_bot_rebalancer_group

    group = await get_bot_rebalancer_group(db, account_id, base_currency)
    if group is None or not getattr(group, "enabled", True):
        return 0
    if getattr(group, "deal_exchange_enabled", False):
        # Mutual exclusion (deal-exchange synthesis): an exchange group
        # never receives adaptive treatment; the exchange pass owns it.
        return 0
    if not getattr(group, "adaptive_enabled", False):
        return 0
    # Extract plain values up front: a mid-pass recovery rollback expires
    # every ORM instance, and expired attribute reads raise MissingGreenlet
    # under AsyncSession (participants are reloaded by the handler itself).
    # Intensity is group config; getattr keeps pre-migration rows working.
    max_total_pct = float(getattr(group, "max_total_pct", 0.0) or 0.0)
    intensity = normalize_adaptive_intensity(getattr(group, "adaptive_intensity", "medium"))

    from app.models import Bot

    bots_q = await db.execute(
        select(Bot).where(
            Bot.account_id == account_id,
            Bot.bot_rebalancer_enabled.is_(True),
            Bot.is_active.is_(True),
            Bot.bot_rebalancer_target_pct > 0,
        )
    )
    participants = [
        b for b in bots_q.scalars().all()
        if getattr(b, "strategy_type", None) != "grid"
        and callable(getattr(b, "get_quote_currency", None))
        and b.get_quote_currency() == base_currency
    ]
    if not participants:
        return 0

    aggregate = await exchange.calculate_market_budget(base_currency)
    if aggregate is None or float(aggregate) <= 0:
        logger.warning("Adaptive budget pass skipped for account %s: unknown aggregate", account_id)
        return 0

    from app.strategies.safety_order_calculator import get_total_multiplier
    from app.trading_engine.position_manager import get_active_positions
    from app.trading_engine.position_quote import compute_budget_utilization
    from app.trading_engine.soft_ceiling_config import (
        get_configured_max_concurrent_deals,
        is_soft_ceiling_enabled,
        largest_quote_minimum,
        soft_ceiling_max,
    )

    states: list[AdaptiveBotState] = []
    live_by_id: dict[int, float] = {}
    so_depths: list[float] = []
    for bot in participants:
        try:
            open_positions = await get_active_positions(db, bot)
            # Group-wide SO-depth stress: every open deal with a locked plan
            # contributes; grid bots never reach here (excluded above), and
            # plan-less deals are skipped (fail closed). Never raises.
            for position in open_positions or []:
                depth = position_so_depth(position)
                if depth is not None:
                    so_depths.append(depth)
            config = bot.strategy_config or {}
            target_pct = float(bot.bot_rebalancer_target_pct)
            live_pct = float(bot.budget_percentage or 0.0)
            # One deal costs exactly what the soft ceiling charges for it.
            max_min_quote = await largest_quote_minimum(
                exchange, bot.product_ids or ([bot.product_id] if bot.product_id else []),
            )
            if max_min_quote <= 0:
                continue  # Cannot price one deal — fail closed.
            required_per_deal = max_min_quote * get_total_multiplier(config)
            user_max = get_configured_max_concurrent_deals(config)
            # Capacity is measured at the TARGET budget, not the live one: a
            # bumped borrower's live ceiling already includes its loan, so
            # judging it there would revert the loan every other pass.
            if is_soft_ceiling_enabled(bot):
                effective_max = soft_ceiling_max(
                    float(aggregate) * target_pct / 100.0, required_per_deal, user_max,
                )
            else:
                effective_max = user_max
            # Dynamic decay: the stored trailing-peak cap (default off; grid skips).
            effective_max = apply_stored_dynamic_cap(bot, effective_max, user_max)
            # Utilization comes back as % of the LIVE budget; the engine
            # contract is a fraction of the TARGET budget.
            utilization = await compute_budget_utilization(exchange, bot, open_positions)
            target_util = (
                (utilization / 100.0) * live_pct / target_pct
                if utilization is not None and live_pct > 0 else None
            )
            states.append(AdaptiveBotState(
                bot_id=bot.id,
                target_pct=target_pct,
                open_deals=len(open_positions),
                effective_max=int(effective_max),
                required_per_deal_pct=required_per_deal / float(aggregate) * 100.0,
                utilization=target_util,
            ))
            live_by_id[bot.id] = live_pct
        except Exception as exc:
            # Reset the shared session before the next bot: a dead query
            # aborts the transaction and every sibling would otherwise
            # cascade 'invalid transaction' (the per-bot body above is
            # read-only, so discarding its transaction state is safe).
            # Driver-level deaths keep their traceback for diagnosis.
            # A rollback expires every ORM instance, and expired attribute
            # reads raise MissingGreenlet under AsyncSession — so reload all
            # participants before continuing, or the "reset" just trades one
            # cascade for another.
            logger.warning(
                "Adaptive pass skipped bot %s: %s",
                getattr(bot, "id", None), exc,
                exc_info=isinstance(exc, DBAPIError),
            )
            try:
                await db.rollback()
                for other in participants:
                    await db.refresh(other)
            except Exception:
                logger.debug("Adaptive pass: session reset failed for account %s", account_id)

    if not states:
        return 0
    # Dynamic max throttle: scale slider targets to fit the stress-derived
    # effective max BEFORE the lender/borrower move (conservation then holds
    # at the scaled total). Suggest-only computes/surfaces/logs but enforces
    # scale 1.0. Any failure here fails closed to today's behavior.
    # getattr keeps pre-migration rows working (disabled, floor = ceiling).
    scaled_states = states
    cap_pct = max_total_pct
    stamped = False
    try:
        dynamic_enabled = bool(getattr(group, "dynamic_max_enabled", False))
        suggest_only = getattr(group, "dynamic_max_suggest_only", True)
        if suggest_only is None:
            suggest_only = True
        floor_pct = getattr(group, "max_floor_pct", None) or max_total_pct
        stress = compute_group_stress(so_depths)
        try:
            reserved = sum(float(aggregate) * float(live) / 100.0 for live in live_by_id.values())
            idle_cash: Optional[float] = float(aggregate) - reserved
        except (TypeError, ValueError):
            idle_cash = None
        status = resolve_dynamic_max(
            account_id, base_currency,
            ceiling_pct=max_total_pct, floor_pct=floor_pct,
            stress=stress, idle_cash=idle_cash, enabled=dynamic_enabled,
        )
        # Persist the computed status on the group row so web GETs serve
        # live values; rides the existing commit below, never a new one.
        # The cached group above is an immutable snapshot (rebalancer_gates
        # never hands out live rows), so stamp the live row in THIS session.
        from app.models.trading import BotRebalancerGroup

        live_group = (await db.execute(
            select(BotRebalancerGroup).where(
                BotRebalancerGroup.account_id == account_id,
                BotRebalancerGroup.base_currency == base_currency,
            )
        )).scalar_one_or_none()
        if live_group is not None:
            stamp_dynamic_max_status(live_group, status)
            stamped = True
        if dynamic_enabled:
            cap_pct = status.effective_max_pct
            if not suggest_only:
                targets = {s.bot_id: s.target_pct for s in states}
                scaled_map, _ = scale_targets_to_effective_max(targets, status.effective_max_pct)
                scaled_states = [replace(s, target_pct=scaled_map[s.bot_id]) for s in states]
    except Exception as exc:
        logger.warning("Dynamic max skipped for account %s: %s", account_id, exc)
        scaled_states = states
        cap_pct = max_total_pct
    allocations = compute_adaptive_allocations(scaled_states, cap_pct, intensity)
    # Computed only, never persisted: budget_percentage is user-owned config.
    computed_moved = 0
    for bot_id, effective in allocations.items():
        if abs(effective - live_by_id[bot_id]) > ADAPTIVE_WRITE_EPSILON_PCT:
            computed_moved += 1
    if stamped:
        await db.commit()
    if computed_moved:
        moved = {bid: round(eff, 2) for bid, eff in allocations.items() if abs(eff - live_by_id[bid]) > 0}
        logger.info(
            "Adaptive budgets computed account=%s %s (%s): %s (not persisted)",
            account_id, base_currency, intensity, moved,
        )
    return computed_moved


async def run_due_adaptive_passes(
    db: Any,
    exchange_factory: Callable[[int], Awaitable[Any]],
) -> int:
    """Run one adaptive pass for every due adaptive-enabled group.

    The monitor loop calls this once per iteration so a group adapts even
    when none of its member bots cycled recently (slow waves, long scans).
    ``exchange_factory`` builds the per-account exchange client (or None
    when the account has no credentials). Per-group throttling still bounds
    passes to one per interval. Never raises — returns the number of groups
    whose computed allocations moved (nothing is persisted to bot rows).
    """
    from sqlalchemy import or_, select

    from app.models.trading import BotRebalancerGroup

    try:
        # NOTE: no session reset here — the caller (monitor loop) may hold
        # uncommitted work on this session and a rollback would discard it.
        # Resilience against a poisoned transaction lives one level down, in
        # the pass's per-bot handler, which only resets after a failure (an
        # already-aborted transaction holds nothing committable).
        result = await db.execute(
            select(BotRebalancerGroup).where(
                BotRebalancerGroup.enabled.is_(True),
                or_(
                    BotRebalancerGroup.adaptive_enabled.is_(True),
                    BotRebalancerGroup.deal_exchange_enabled.is_(True),
                ),
            )
        )
        groups = result.scalars().all()
    except Exception as exc:
        logger.warning("Adaptive group scan skipped: %s", exc)
        return 0
    moved_groups = 0
    for group in groups:
        account_id = getattr(group, "account_id", None)
        currency = getattr(group, "base_currency", None)
        try:
            if account_id is None or not currency:
                continue
            if not adaptive_pass_due(account_id, currency):
                continue
            exchange = await exchange_factory(account_id)
            if exchange is None:
                continue
            if getattr(group, "deal_exchange_enabled", False):
                # Mutual exclusion (deal-exchange synthesis): an
                # exchange-enabled group runs the exchange pass INSTEAD
                # of the adaptive pass; adaptive_enabled is ignored for
                # it. A disabled group (enabled = false) never reaches
                # here — the scan filters it out — so its open loans
                # simply freeze while disabled.
                from app.services.rebalance.deal_exchange_pass import (
                    run_deal_exchange_pass,
                )

                # Throttle-window bucket, matching the adaptive pass cadence.
                cycle_id = f"tick-{int(time.time() // ADAPTIVE_PASS_MIN_INTERVAL_SECONDS)}"
                outcome = await run_deal_exchange_pass(
                    db, exchange, account_id, currency, cycle_id=cycle_id)
                if outcome.get("events"):
                    moved_groups += 1
            elif await run_adaptive_budget_pass(db, exchange, account_id, currency):
                moved_groups += 1
        except Exception as exc:
            logger.warning(
                "Adaptive group pass skipped for account %s: %s", account_id, exc,
            )
    return moved_groups
