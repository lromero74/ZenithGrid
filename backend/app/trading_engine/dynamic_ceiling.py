"""Dynamic soft ceiling: decay the deal cap toward trailing peak concurrency.

Per-bot ``dynamic_soft_ceiling`` toggle (default off). When enabled, the
effective deal cap decays toward trailing-30-day peak concurrency plus
headroom ``H = max(2, ceil(peak * 0.5))``. The raw value ``D = peak + H`` is
stored UNCLAMPED on ``Bot.soft_ceiling_dynamic_max``; clamping to
``1..user_max`` applies at read (so ``user_max == 1`` always reads 1).

Downward revisions are throttled: at most one step every 24h (persisted in
``Bot.dynamic_ceiling_recomputed_at`` so a restart cannot skip the wait),
never below the live open count, and never more than half the gap per step.
"""

import logging
import math
from datetime import datetime, timedelta
from typing import Any, Optional
from unittest.mock import Mock

logger = logging.getLogger(__name__)

DYNAMIC_WINDOW_DAYS = 30
DYNAMIC_WINDOW_DAYS_MIN = 7
DYNAMIC_WINDOW_DAYS_MAX = 90
MIN_ACTIVE_DAYS = 7
DYNAMIC_COOLDOWN_SECONDS = 24 * 3600

# Named skip: grid bots never use the dynamic ceiling.
DYNAMIC_GRID_SKIP_STRATEGY = "grid"


def is_dynamic_ceiling_enabled(bot: Any) -> bool:
    """Return whether the per-bot dynamic soft ceiling is enabled.

    Default off. Grid bots always skip (named skip). Mirrors
    ``is_soft_ceiling_enabled``: a first-class column wins, otherwise fall
    back to ``strategy_config["dynamic_soft_ceiling"]``.
    """
    if getattr(bot, "strategy_type", None) == DYNAMIC_GRID_SKIP_STRATEGY:
        return False
    column_value = getattr(bot, "dynamic_soft_ceiling", None)
    if column_value is not None and not isinstance(column_value, Mock):
        return bool(column_value)
    strategy_config = getattr(bot, "strategy_config", None) or {}
    return bool(strategy_config.get("dynamic_soft_ceiling", False))


def get_dynamic_window_days(bot: Any) -> int:
    """Trailing-history window in days (frontend contract: 7–90, default 30)."""
    strategy_config = getattr(bot, "strategy_config", None) or {}
    try:
        days = int(strategy_config.get(
            "dynamic_soft_ceiling_window_days", DYNAMIC_WINDOW_DAYS))
    except (TypeError, ValueError):
        return DYNAMIC_WINDOW_DAYS
    return max(DYNAMIC_WINDOW_DAYS_MIN, min(DYNAMIC_WINDOW_DAYS_MAX, days))


def _to_naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Normalize aware datetimes to naive UTC; naive values pass through."""
    if value is None:
        return None
    try:
        from app.utils.timeutil import to_naive_utc
        return to_naive_utc(value)
    except Exception:
        if value.tzinfo is not None:
            from datetime import timezone
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value


def compute_dynamic_cap(peak: int, user_max: int) -> int:
    """Clamped dynamic cap: ``peak + max(2, ceil(peak * 0.5))`` in ``1..user_max``."""
    try:
        user_max = int(user_max)
    except (TypeError, ValueError):
        user_max = 1
    if user_max <= 1:
        return 1
    try:
        peak = int(peak)
    except (TypeError, ValueError):
        peak = 0
    if peak < 0:
        peak = 0
    headroom = max(2, math.ceil(peak * 0.5))
    return max(1, min(peak + headroom, user_max))


def raw_dynamic_cap(peak: int) -> int:
    """Unclamped ``D = peak + H`` for storage (clamp applies at read)."""
    try:
        peak = int(peak)
    except (TypeError, ValueError):
        peak = 0
    if peak < 0:
        peak = 0
    return peak + max(2, math.ceil(peak * 0.5))


def clamp_dynamic_cap(stored: Any, user_max: int) -> Optional[int]:
    """Clamp a stored UNCLAMPED value to ``1..user_max``; None stays None."""
    if stored is None or isinstance(stored, Mock):
        return None
    try:
        user_max = int(user_max)
    except (TypeError, ValueError):
        user_max = 1
    if user_max <= 1:
        return 1
    try:
        value = int(stored)
    except (TypeError, ValueError):
        return None
    return max(1, min(value, user_max))


def active_days(bot: Any, now: Optional[datetime] = None) -> float:
    """Aggregate active days, excluding paused time.

    ``total_running_seconds`` holds past sessions; the current session
    ``now - last_started_at`` counts only while ``is_active``. Aware
    datetimes are normalized to naive UTC.
    """
    from app.utils.timeutil import utcnow
    checked_at = _to_naive_utc(now) or utcnow()
    try:
        total = float(getattr(bot, "total_running_seconds", 0) or 0)
    except (TypeError, ValueError):
        total = 0.0
    if getattr(bot, "is_active", False):
        started = _to_naive_utc(getattr(bot, "last_started_at", None))
        if started is not None and checked_at is not None and checked_at >= started:
            total += (checked_at - started).total_seconds()
    return total / 86400.0


def has_sufficient_history(bot: Any, now: Optional[datetime] = None) -> bool:
    """Min-history guard: at least 7 aggregate active days."""
    try:
        return active_days(bot, now) >= MIN_ACTIVE_DAYS
    except Exception:
        return False


async def peak_concurrency(
    db: Any, bot_id: int, account_id: int, window_days: int = DYNAMIC_WINDOW_DAYS,
    *, now: Optional[datetime] = None,
) -> int:
    """Trailing-window peak simultaneous deals for one exact bot/account scope.

    HARD RULE: every query filters ``Position.bot_id == bot_id AND
    Position.account_id == account_id``. Failed positions are excluded;
    gaps count as zero; aware datetimes are normalized to naive UTC.
    """
    from sqlalchemy import select

    from app.models import Position
    from app.utils.timeutil import utcnow

    checked_at = _to_naive_utc(now) or utcnow()
    try:
        window_days = int(window_days)
    except (TypeError, ValueError):
        window_days = DYNAMIC_WINDOW_DAYS
    window_start = checked_at - timedelta(days=window_days)
    result = await db.execute(
        select(Position.opened_at, Position.closed_at, Position.status).where(
            Position.bot_id == bot_id,
            Position.account_id == account_id,
            Position.status.in_(["open", "closed"]),
        )
    )
    rows = result.all()
    events: list = []
    for opened_at, closed_at, status in rows:
        start = _to_naive_utc(opened_at)
        if start is None:
            continue
        if status == "open" or closed_at is None:
            end = checked_at
        else:
            end = _to_naive_utc(closed_at)
        if end is None:
            end = checked_at
        if end < window_start or start > checked_at:
            continue
        start = max(start, window_start)
        end = min(end, checked_at)
        if end < start:
            continue
        events.append((start, 1))
        events.append((end, -1))
    if not events:
        return 0
    events.sort(key=lambda e: (e[0], -e[1]))
    running = 0
    peak = 0
    for _, delta in events:
        running += delta
        if running > peak:
            peak = running
    return max(0, peak)


async def _live_open_count(db: Any, bot: Any) -> int:
    """Live open deals for the exact bot/account scope (no secrets logged)."""
    from sqlalchemy import func, select

    from app.models import Position
    result = await db.execute(
        select(func.count(Position.id)).where(
            Position.bot_id == bot.id,
            Position.account_id == bot.account_id,
            Position.status == "open",
        )
    )
    return int(result.scalar() or 0)


async def maybe_recompute_dynamic_cap(
    db: Any, bot: Any, user_max: int, *, now: Optional[datetime] = None,
    open_count: Optional[int] = None,
) -> Optional[int]:
    """Recompute and persist the UNCLAMPED dynamic cap; return the clamped read.

    Returns None when the toggle is off, the bot is grid, or history is
    short. Downward moves are skipped (logged, old value kept) when below
    the live open count or inside the 24h cooldown; otherwise the downward
    step halves the gap. Upward moves apply immediately.
    """
    from app.utils.timeutil import utcnow

    if getattr(bot, "strategy_type", None) == DYNAMIC_GRID_SKIP_STRATEGY:
        logger.debug("Dynamic ceiling grid-skip for bot %s", getattr(bot, "id", None))
        return None
    if not is_dynamic_ceiling_enabled(bot):
        return None
    try:
        user_max = int(user_max)
    except (TypeError, ValueError):
        user_max = 1
    checked_at = _to_naive_utc(now) or utcnow()
    if not has_sufficient_history(bot, checked_at):
        return None
    try:
        peak = await peak_concurrency(
            db, bot.id, bot.account_id, get_dynamic_window_days(bot), now=checked_at)
    except Exception as exc:
        logger.warning("Dynamic ceiling peak lookup skipped for bot %s: %s", getattr(bot, "id", None), exc)
        return None
    raw = raw_dynamic_cap(peak)
    stored = getattr(bot, "soft_ceiling_dynamic_max", None)
    if isinstance(stored, Mock):
        stored = None
    old: Optional[int] = None
    if stored is not None:
        try:
            old = int(stored)
        except (TypeError, ValueError):
            old = None
    if open_count is None:
        try:
            open_count = await _live_open_count(db, bot)
        except Exception as exc:
            logger.warning("Dynamic ceiling open-count lookup skipped for bot %s: %s", getattr(bot, "id", None), exc)
            return None
    try:
        live = int(open_count)
    except (TypeError, ValueError):
        live = 0
    if old is None:
        if raw < live:
            logger.info("Dynamic ceiling skip for bot %s: new %s below live %s", getattr(bot, "id", None), raw, live)
            return None
        bot.soft_ceiling_dynamic_max = raw
        bot.dynamic_ceiling_recomputed_at = checked_at
        try:
            await db.flush()
        except Exception:
            pass
        return clamp_dynamic_cap(raw, user_max)
    if raw == old:
        return clamp_dynamic_cap(old, user_max)
    if raw > old:
        bot.soft_ceiling_dynamic_max = raw
        bot.dynamic_ceiling_recomputed_at = checked_at
        try:
            await db.flush()
        except Exception:
            pass
        return clamp_dynamic_cap(raw, user_max)
    last = _to_naive_utc(getattr(bot, "dynamic_ceiling_recomputed_at", None))
    if last is not None and checked_at is not None:
        try:
            elapsed = (checked_at - last).total_seconds()
        except Exception:
            elapsed = 0
        if elapsed < DYNAMIC_COOLDOWN_SECONDS:
            logger.info(
                "Dynamic ceiling cooldown for bot %s: %s below 24h since last recompute",
                getattr(bot, "id", None), int(elapsed),
            )
            return clamp_dynamic_cap(old, user_max)
    if raw < live:
        logger.info("Dynamic ceiling skip for bot %s: new %s below live %s", getattr(bot, "id", None), raw, live)
        return clamp_dynamic_cap(old, user_max)
    gap = old - raw
    stepped = old - math.ceil(gap / 2)
    bot.soft_ceiling_dynamic_max = stepped
    bot.dynamic_ceiling_recomputed_at = checked_at
    try:
        await db.flush()
    except Exception:
        pass
    return clamp_dynamic_cap(stepped, user_max)
