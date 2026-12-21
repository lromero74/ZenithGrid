"""In-memory rebalancer gate state and the bot-rebalancer-group cache.

The portfolio/bot rebalancer "gates" a bot (blocks new base orders) when its
quote currency, or the bot itself, is overweight. That gate state is
process-local (resets on restart) and shared between the monitor — which sets it
each cycle via the mark_*/clear_* helpers — and the API routers, which read it
via is_rebalancer_gated / is_rebalancer_bot_overweight.

Extracted from multi_bot_monitor to keep that module under the size limit.
"""

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# A gate held longer than this without a fresh mark is stale (monitor stopped
# marking): the funnel releases it with a loud log rather than holding new
# base orders forever. Hours-scale on purpose — well under the 25h the
# deposit-overallocation contract advances its clocks by.
REBALANCER_GATE_TIMEOUT_SECONDS = 6 * 3600

# Bot IDs gated by the rebalancer on their most recent cycle (resets on restart)
_gated_bots: set = set()

# time.monotonic() of the last mark_gated per bot (refreshed every mark, so an
# actively-maintained gate never goes stale; reset on restart like the sets)
_gated_at: Dict[int, float] = {}

# Bot IDs currently overweight per the bot budget rebalancer (resets on restart)
_overweight_bots: set = set()

# Short-TTL cache of BotRebalancerGroup SNAPSHOTS to avoid per-bot DB hits
# every cycle. Snapshots, never live ORM rows: the populating session is
# short-lived (per-cycle in the monitor), and a cached ORM row detaches and
# expires with it — every later attribute read then raises
# DetachedInstanceError (production v5.0.21, trader cycle crash loop).
_group_cache: Dict[tuple, Any] = {}
_GROUP_CACHE_TTL = 60  # seconds


@dataclass(frozen=True)
class BotRebalancerGroupSnapshot:
    """Immutable scalar snapshot of a BotRebalancerGroup row.

    Carries every scalar column of the row, copied while the row is still
    bound to its session. Safe to read from any session, thread, or cycle
    after the originating session has closed or rolled back.
    """

    id: Optional[int] = None
    account_id: Optional[int] = None
    base_currency: Optional[str] = None
    max_total_pct: Optional[float] = None
    overweight_tolerance_pct: Optional[float] = None
    enabled: Optional[bool] = None
    adaptive_enabled: Optional[bool] = None
    deal_exchange_enabled: Optional[bool] = None
    adaptive_intensity: Optional[str] = None
    max_floor_pct: Optional[float] = None
    dynamic_max_enabled: Optional[bool] = None
    dynamic_max_suggest_only: Optional[bool] = None
    dm_effective_max_pct: Optional[float] = None
    dm_stress: Optional[float] = None
    dm_calm_streak: Optional[int] = None
    dm_state: Optional[str] = None
    dm_computed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


_GROUP_SNAPSHOT_FIELDS = tuple(BotRebalancerGroupSnapshot.__dataclass_fields__)


def _snapshot_group(group: Any) -> Optional[BotRebalancerGroupSnapshot]:
    """Copy a live group row's scalar fields into an immutable snapshot.

    Must be called while the row is still bound to its session (the loader
    does so immediately after its query). ``getattr`` with a None default
    keeps pre-migration rows (missing newer columns) working.
    """
    if group is None:
        return None
    return BotRebalancerGroupSnapshot(
        **{field: getattr(group, field, None) for field in _GROUP_SNAPSHOT_FIELDS}
    )


def is_rebalancer_gated(bot_id: int) -> bool:
    """Return True if this bot is currently gated by the rebalancer."""
    return bot_id in _gated_bots


def is_rebalancer_bot_overweight(bot_id: int) -> bool:
    """Return True if this bot is currently overweight per the bot budget rebalancer."""
    return bot_id in _overweight_bots


def mark_gated(bot_id: int) -> None:
    """Gate a bot — block its new base orders until the quote rebalances."""
    _gated_bots.add(bot_id)
    _gated_at[bot_id] = time.monotonic()


def clear_gated(bot_id: int) -> None:
    """Un-gate a bot (fresh data says its quote is no longer overweight)."""
    _gated_bots.discard(bot_id)
    _gated_at.pop(bot_id, None)


def is_rebalancer_gate_expired(bot_id: int) -> bool:
    """True when a held gate is stale (no fresh mark within the timeout).

    Unknown age (gated without a timestamp) fails closed → not expired.
    Per-bot keying keeps paper/real and cross-account gates independent.
    """
    if bot_id not in _gated_bots:
        return False
    marked = _gated_at.get(bot_id)
    if marked is None:
        return False
    return (time.monotonic() - marked) >= REBALANCER_GATE_TIMEOUT_SECONDS


def release_stale_rebalancer_gate(bot_id: int) -> bool:
    """Clear a stale gate with a loud log. Returns True when released."""
    if not is_rebalancer_gate_expired(bot_id):
        return False
    clear_gated(bot_id)
    logger.warning(
        "Rebalancer gate timeout expired for bot %s — releasing stale fence "
        "so new base orders are admitted again",
        bot_id,
    )
    return True


def mark_overweight(bot_id: int) -> None:
    """Mark a bot as overweight per the bot budget rebalancer."""
    _overweight_bots.add(bot_id)


def clear_overweight(bot_id: int) -> None:
    """Clear a bot's overweight flag."""
    _overweight_bots.discard(bot_id)


async def clear_rebalancer_gates_for_account(
    db: AsyncSession,
    account_id: int,
) -> int:
    """Drop in-memory rebalancer gate state for one account.

    Called when the user disables portfolio rebalancing so the monitor
    stops blocking bots that were gated by stale or now-irrelevant data.
    Looks up the account's bot IDs from the DB so the in-memory sets are
    only cleared for this account (no cross-account leaks).

    Returns the number of bot IDs removed from the gated sets.
    """
    from app.models import Bot
    res = await db.execute(
        select(Bot.id).where(Bot.account_id == account_id)
    )
    bot_ids = {row[0] for row in res.all()}
    removed = 0
    for bid in bot_ids:
        if bid in _gated_bots:
            _gated_bots.discard(bid)
            _gated_at.pop(bid, None)
            removed += 1
        if bid in _overweight_bots:
            _overweight_bots.discard(bid)
            removed += 1

    # Also drop this account's cached rebalancer-group snapshots (keys are
    # (account_id, base_currency)) so a later re-enable re-reads fresh settings
    # instead of serving up-to-60s-stale group config.
    for key in [k for k in _group_cache if k[0] == account_id]:
        _group_cache.pop(key, None)

    return removed


async def get_bot_rebalancer_group(
    db: AsyncSession,
    account_id: int,
    base_currency: str,
) -> Optional[BotRebalancerGroupSnapshot]:
    """Load a BotRebalancerGroup as an immutable snapshot, with a short TTL
    cache to avoid per-bot DB hits every cycle.

    The cached value is a :class:`BotRebalancerGroupSnapshot` (plain scalar
    fields), never the ORM row: callers routinely read it after the session
    that loaded it has closed, where a live row would raise
    DetachedInstanceError.
    """
    cache_key = (account_id, base_currency)
    cached = _group_cache.get(cache_key)
    if cached is not None:
        group, ts = cached
        if time.monotonic() - ts < _GROUP_CACHE_TTL:
            return group

    from app.models.trading import BotRebalancerGroup
    result = await db.execute(
        select(BotRebalancerGroup).where(
            BotRebalancerGroup.account_id == account_id,
            BotRebalancerGroup.base_currency == base_currency,
        )
    )
    snapshot = _snapshot_group(result.scalar_one_or_none())
    _group_cache[cache_key] = (snapshot, time.monotonic())
    return snapshot


def bot_overweight_allowance_pct(bot, net_borrowed_slots: int = 0) -> float:
    """The bot-overweight gate's allowance, on ONE basis for both gate sites.

    Base is the configured %: the live ``budget_percentage`` (post Step 0
    this field is user-configured only — nothing writes it), falling back
    to the rebalancer target for legacy bots whose live budget was never
    written. The scanner path already used this basis; the bull-flag path
    compared against the target alone — both now share this helper.

    Deal exchange (B2): the allowance moves by the derived % of the bot's
    net borrowed slots — net slots x the bot's configured per-deal slice
    (configured % / configured max). A borrower may deploy up to the
    raised allowance; when slots are given back the net returns to 0 and
    the allowance falls back to the configured % exactly. This raises the
    LIMIT only — the measurement (bot_overweight_actual_pct) is untouched.
    """
    base = (
        float(bot.budget_percentage)
        if (getattr(bot, "budget_percentage", 0) or 0) > 0
        else float(getattr(bot, "bot_rebalancer_target_pct", 0) or 0)
    )
    if not net_borrowed_slots or base <= 0:
        return base
    from app.trading_engine.soft_ceiling_config import get_configured_max_concurrent_deals

    configured_max = get_configured_max_concurrent_deals(
        getattr(bot, "strategy_config", None) or {}
    )
    if configured_max < 1:
        return base
    return base + net_borrowed_slots * (base / configured_max)


async def borrowed_slot_exempt_actual_pct(
    exchange, bot, open_positions, configured_max: int, net_borrowed_slots: int,
) -> Optional[float]:
    """Actual deployed % EXCLUDING positions opened under borrowed slots.

    B2 exemption: a position opened under a currently-borrowed slot must
    never make its bot read overweight. Admission only lets the open
    count exceed the configured max while slots are borrowed, so the
    excess positions — the newest ones beyond the configured max — are
    the borrowed-slot positions; the gate measures the bot on the
    oldest ``configured_max`` positions only. Returns None when no
    exemption applies (no borrowed slots, or count within configured
    max) so callers keep their unadjusted measurement.
    """
    if net_borrowed_slots <= 0 or configured_max < 1:
        return None
    if len(open_positions) <= configured_max:
        return None
    from app.trading_engine.position_quote import compute_budget_utilization

    from datetime import datetime

    def _opened_key(p):
        stamp = getattr(p, "opened_at", None) or getattr(p, "created_at", None)
        return (stamp or datetime.min, getattr(p, "id", 0) or 0)

    ordered = sorted(open_positions, key=_opened_key)
    kept = ordered[:configured_max]
    utilization = await compute_budget_utilization(exchange, bot, kept)
    return bot_overweight_actual_pct(bot, utilization)


def bot_overweight_actual_pct(bot, utilization: Optional[float]) -> Optional[float]:
    """Convert sleeve utilization (%) into the account-share percentage the
    bot-rebalancer target is expressed in. None in → None out (unknown =
    soft fail-open, never gate). Single formula for BOTH entry paths — a bot
    must get the same gate decision from the standard scanner and bull-flag.
    """
    if utilization is None:
        return None
    return (
        float(utilization) * (bot.budget_percentage / 100.0)
        if bot.budget_percentage and bot.budget_percentage > 0 else 0.0
    )
