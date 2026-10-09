"""Dynamic max allocation: group-wide SO-depth stress throttle.

Automates the manual habit of running a high max-total allocation while deals
are young and cutting to a floor when safety-order depth gets scary:

    effective_max = floor + (ceiling - floor) * (1 - stress)

where stress is the mean safety-order depth over the group's open deals that
have a (locked) safety-order plan. Deals without a plan are excluded; no
known deals means stress 0 (unknown data must never tighten).

Hysteresis: tightening applies on the next pass, no delay; loosening needs
RECOVERY_CALM_PASSES consecutive calm passes AND actual idle cash. Calm
streak and the held effective max live in memory per (account, currency) —
a restart resets them, which fails safe (tighten re-applies immediately
while loosening must be re-proven). Sub-0.5pp moves snap to the held value.

The engine here is pure except for the process-local hysteresis state (same
pattern as the adaptive pass throttle). The caller scales slider targets
proportionally to fit the effective max before the lender/borrower move;
targets themselves are never rewritten. Suggest-only mode computes,
surfaces, and logs the effective max but enforces scale 1.0.
"""

import logging
import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

logger = logging.getLogger(__name__)

# Loosening needs this many consecutive passes with stress at or below
# RECOVERY_STRESS_MAX, plus actual idle cash in the group currency.
RECOVERY_CALM_PASSES = 3
RECOVERY_STRESS_MAX = 0.2

# Idle cash (aggregate minus sum of reserved, in group-currency units) must
# exceed this for the effective max to loosen — the "bump back up when I see
# idle cash" gate. One currency unit: any real profit-take exceeds it, while
# dust/rounding never does.
IDLE_CASH_EPSILON = 1.0

# Effective-max moves smaller than this (percentage points) snap to the held
# value so threshold hover does not churn budgets.
DYNAMIC_MAX_SNAP_PCT = 0.5

HOLDING = "holding"
TIGHTENING = "tightening"
LOOSENING = "loosening"


@dataclass(frozen=True)
class DynamicMaxStatus:
    """One group's dynamic-max reading for a pass (or the last pass)."""

    effective_max_pct: float
    stress: float
    calm_streak: int
    state: str


# Per-(account_id, base_currency) hysteresis: {"effective": float, "streak": int}.
_dynamic_max_state: dict[tuple, dict] = {}


def reset_dynamic_max_state() -> None:
    """Forget hysteresis state (tests; a restart does the same)."""
    _dynamic_max_state.clear()


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def planned_levels_from_plan(plan: Any) -> Optional[int]:
    """Return the planned SO level count, or None when unknown.

    Only locked plans count: a seeded-but-unlocked plan has no physical
    targets yet, and a zero/unknown count means unknown data (fail closed).
    """
    if not isinstance(plan, Mapping):
        return None
    if not plan.get("locked"):
        return None
    raw = plan.get("max_safety_orders")
    if isinstance(raw, bool) or not _is_finite_number(raw) or int(raw) <= 0:
        targets = plan.get("targets")
        if isinstance(targets, (list, tuple)) and len(targets) > 0:
            return len(targets)
        return None
    return int(raw)


def deal_so_depth(deployed_safety_orders: Any, planned_levels: Any) -> Optional[float]:
    """Depth of one deal 0..1, or None when the plan is unknown."""
    if not _is_finite_number(deployed_safety_orders) or deployed_safety_orders < 0:
        return None
    if isinstance(planned_levels, bool) or not _is_finite_number(planned_levels) or planned_levels <= 0:
        return None
    return max(0.0, min(1.0, float(deployed_safety_orders) / float(planned_levels)))


def position_so_depth(position: Any) -> Optional[float]:
    """Depth of one open deal via the canonical SO helpers; None if unknown."""
    try:
        from app.strategies.safety_order_calculator import count_deployed_safety_orders, entry_trades_for_position
    except Exception:
        return None
    try:
        plan = getattr(position, "safety_order_plan", None)
        planned = planned_levels_from_plan(plan)
        if planned is None:
            return None
        deployed = count_deployed_safety_orders(entry_trades_for_position(position))
        return deal_so_depth(deployed, planned)
    except Exception:
        return None


def compute_group_stress(depths: Sequence[Optional[float]]) -> float:
    """Mean depth over deals that HAVE a plan; no known deals -> 0.0."""
    known = [d for d in depths if d is not None and _is_finite_number(d)]
    if not known:
        return 0.0
    return max(0.0, min(1.0, sum(float(d) for d in known) / len(known)))


def compute_effective_max(ceiling_pct: Any, floor_pct: Any, stress: Any) -> float:
    """Linear interpolation ceiling -> floor; unknown inputs fail closed.

    An invalid ceiling has no safe anchor, so callers must treat a
    non-positive result as "hold/scale 1.0"; valid inputs always land in
    [floor, ceiling].
    """
    if not _is_finite_number(ceiling_pct) or float(ceiling_pct) <= 0:
        return 0.0
    ceiling = float(ceiling_pct)
    if not _is_finite_number(floor_pct) or float(floor_pct) <= 0 or float(floor_pct) > ceiling:
        floor = ceiling
    else:
        floor = float(floor_pct)
    if not _is_finite_number(stress):
        stress = 0.0
    clamped = max(0.0, min(1.0, float(stress)))
    return floor + (ceiling - floor) * (1.0 - clamped)


def scale_targets_to_effective_max(
    targets: Mapping[int, float],
    effective_max_pct: Any,
) -> tuple[dict[int, float], float]:
    """Scale slider targets proportionally to fit the effective max.

    Returns (scaled_targets, scale). Scale is 1.0 whenever there is nothing
    to fit (total already under the cap) or any input is unknown/zero —
    unknown inputs fail closed to today's behavior.
    """
    try:
        total = sum(float(v) for v in targets.values())
    except (TypeError, ValueError):
        return dict(targets), 1.0
    if not _is_finite_number(effective_max_pct) or float(effective_max_pct) <= 0:
        return dict(targets), 1.0
    if not _is_finite_number(total) or total <= 0 or total <= float(effective_max_pct):
        return dict(targets), 1.0
    scale = float(effective_max_pct) / total
    return {bot_id: float(pct) * scale for bot_id, pct in targets.items()}, scale


def resolve_dynamic_max(
    account_id: int,
    base_currency: str,
    *,
    ceiling_pct: Any,
    floor_pct: Any,
    stress: Any,
    idle_cash: Any = None,
    enabled: bool = True,
) -> DynamicMaxStatus:
    """Apply hysteresis for one group pass and return its dynamic-max status.

    Tightening (candidate below held) applies immediately; loosening needs a
    calm streak AND idle cash, otherwise the previous effective max holds.
    Every effective-max change is logged. Never raises — garbage fails
    closed to holding the current value.
    """
    key = (account_id, base_currency)
    entry = _dynamic_max_state.get(key)
    streak = int(entry["streak"]) if entry else 0
    try:
        if not enabled:
            ceiling = float(ceiling_pct) if _is_finite_number(ceiling_pct) else 0.0
            return DynamicMaxStatus(effective_max_pct=ceiling, stress=0.0, calm_streak=0, state=HOLDING)
        if not _is_finite_number(ceiling_pct) or float(ceiling_pct) <= 0:
            held = float(entry["effective"]) if entry else 0.0
            return DynamicMaxStatus(effective_max_pct=held, stress=0.0, calm_streak=streak, state=HOLDING)
        ceiling = float(ceiling_pct)
        candidate = compute_effective_max(ceiling, floor_pct, stress)
        stress_value = compute_group_stress([stress] if _is_finite_number(stress) else [])
        held = float(entry["effective"]) if entry else ceiling
        if _is_finite_number(stress) and float(stress) <= RECOVERY_STRESS_MAX:
            streak += 1
        else:
            streak = 0
        state = HOLDING
        new_effective = held
        if candidate < held - DYNAMIC_MAX_SNAP_PCT:
            new_effective, state = candidate, TIGHTENING
        elif candidate > held + DYNAMIC_MAX_SNAP_PCT:
            calm_enough = streak >= RECOVERY_CALM_PASSES
            funded = _is_finite_number(idle_cash) and float(idle_cash) > IDLE_CASH_EPSILON
            if calm_enough and funded:
                new_effective, state = candidate, LOOSENING
        _dynamic_max_state[key] = {
            "effective": new_effective, "streak": streak, "stress": stress_value, "state": state,
        }
        if abs(new_effective - held) > 1e-9:
            logger.info(
                "Dynamic max account=%s %s: %.2f -> %.2f (stress=%.3f streak=%d)",
                account_id, base_currency, held, new_effective, stress_value, streak,
            )
        return DynamicMaxStatus(
            effective_max_pct=new_effective, stress=stress_value, calm_streak=streak, state=state,
        )
    except Exception as exc:
        logger.warning("Dynamic max skipped for account %s: %s", account_id, exc)
        held = 0.0
        try:
            held = float(entry["effective"]) if entry else 0.0
        except (TypeError, ValueError):
            held = 0.0
        return DynamicMaxStatus(effective_max_pct=held, stress=0.0, calm_streak=streak, state=HOLDING)


def get_dynamic_max_status(
    account_id: int,
    base_currency: str,
    *,
    ceiling_pct: Any,
    floor_pct: Any = None,
) -> DynamicMaxStatus:
    """Last-known status for visibility (GET); never mutates hysteresis."""
    entry = _dynamic_max_state.get((account_id, base_currency))
    ceiling = float(ceiling_pct) if _is_finite_number(ceiling_pct) else 0.0
    if entry is None:
        return DynamicMaxStatus(effective_max_pct=ceiling, stress=0.0, calm_streak=0, state=HOLDING)
    return DynamicMaxStatus(
        effective_max_pct=float(entry["effective"]),
        stress=float(entry.get("stress", 0.0)),
        calm_streak=int(entry.get("streak", 0)),
        state=str(entry.get("state", HOLDING)),
    )


def stored_dynamic_max_status(group: Any) -> Optional[DynamicMaxStatus]:
    """Last persisted pass status, or None when the pass never ran.

    All five dm_* columns must be non-NULL; any single NULL means "never
    computed" and the caller falls back to cold defaults. Never raises —
    unparsable stored values fail closed to None.
    """
    try:
        effective = getattr(group, "dm_effective_max_pct", None)
        stress = getattr(group, "dm_stress", None)
        streak = getattr(group, "dm_calm_streak", None)
        state = getattr(group, "dm_state", None)
        computed = getattr(group, "dm_computed_at", None)
        if effective is None or stress is None or streak is None or state is None or computed is None:
            return None
        return DynamicMaxStatus(
            effective_max_pct=float(effective),
            stress=float(stress),
            calm_streak=int(streak),
            state=str(state),
        )
    except (TypeError, ValueError):
        return None


def resolve_visible_dynamic_max_status(
    group: Any,
    account_id: int,
    base_currency: str,
    *,
    ceiling_pct: Any,
    floor_pct: Any = None,
) -> DynamicMaxStatus:
    """Status for visibility (GET): stored values when the pass ran, else
    today's cold defaults (exact same shape either way)."""
    stored = stored_dynamic_max_status(group) if group is not None else None
    if stored is not None:
        return stored
    return get_dynamic_max_status(
        account_id, base_currency, ceiling_pct=ceiling_pct, floor_pct=floor_pct,
    )


def stamp_dynamic_max_status(group: Any, status: DynamicMaxStatus, *, now: Any = None) -> None:
    """Record one pass's computed status on the group row.

    The caller commits (the adaptive pass's existing commit — never a
    second commit path). Never raises; stamping must not break the pass.
    """
    from app.utils.timeutil import utcnow

    try:
        group.dm_effective_max_pct = float(status.effective_max_pct)
        group.dm_stress = float(status.stress)
        group.dm_calm_streak = int(status.calm_streak)
        group.dm_state = str(status.state)
        group.dm_computed_at = now if now is not None else utcnow()
    except Exception as exc:
        logger.warning("Dynamic max status stamp skipped: %s", exc)
