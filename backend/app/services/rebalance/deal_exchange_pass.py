"""Deal-exchange pass: executes borrows / give-backs on the group tick.

Step 1b of the deal-exchange build (design of record:
docs/planning/deal-exchange-rebalancing/ — DECISIONS.md rulings win over
SYNTHESIS.md). For ONE group with ``deal_exchange_enabled`` true this pass
appends borrow and give-back-reversal events to the append-only ledger
(migration 121) using the pure engine in ``deal_exchange.py``:

- Participants are the group's rebalancer-enabled bots with a slider
  target > 0 and a configured max deals >= 1. Grid and bull-flag bots
  are not rebalancer participants (synthesis §9) and stay out.
- Open-deal counts come from the SAME account-scoped counting the
  adaptive pass uses (``get_active_positions`` per bot).
- Eligibility aggregate (fail closed): each participant's reserved
  balance is computed via ``Bot.get_reserved_balance`` against the
  exchange's account-scoped market aggregate (the path synthesis §6
  names). If the aggregate is unknown, ANY participant's reserved value
  is None, or the group's reserved total is <= 0, the pass writes
  NOTHING, logs the skip, and returns a skipped status. The exchange
  never prices eligibility off a fallback figure.
- Give-backs run FIRST (they only relax constraints), at most one per
  borrower per cycle; then borrows repeat until no plan returns,
  bounded by the group's total configured slots.
- Demand is ASSUMED at cap-reach (ruling Q4): no blocked-pair or
  evaluated-pair evidence is consulted. Lender selection is best-fit
  (ruling Q1) inside ``plan_borrow``. Open loans keep their RECORDED
  points when a user edits target/max (planes in flight): plans are
  built from current config, recorded events never change, and no
  config-edit settlement events are written in this slice.
- A group with ``enabled`` false runs NEITHER pass: its open loans
  simply freeze (no borrows, no give-backs) while disabled.

Every event row carries a payload snapshot of the cycle inputs (open
counts, per-bot reserved, reserved aggregate, ledger length as the
derived-state version, and the derived state it was planned against).
The event-level ``dust_after`` column is deliberately left NULL:
per-lender dust lives in the legs plus the derivation — no single
event-level dust figure is meaningful, and none is invented here.

cycle_key: ``<cycle_id>:<seq>:<kind>:<borrower_bot_id>`` where cycle_id
identifies the tick cycle (the driver passes its throttle-window
bucket). Keys are deterministic per cycle, so re-running the same
cycle conflicts on the first append — the unique constraint on
(account_id, group_id, cycle_key) backs this — and the pass reports
``already_done`` instead of duplicating or crashing the tick.
"""

import logging
from decimal import Decimal
from fractions import Fraction
from typing import Any, Dict, List

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.trading_activity import DealExchangeEvent, DealExchangeLeg
from app.services.rebalance.deal_exchange import (
    KIND_BORROW,
    KIND_GIVEBACK_REVERSAL,
    Participant,
    derive_state,
    plan_borrow,
    plan_giveback,
)
from app.services.rebalance.deal_exchange_db import _to_ledger_event, load_exchange_events

logger = logging.getLogger(__name__)

# Bot strategy types that never participate in the exchange (synthesis §9).
_NON_PARTICIPANT_STRATEGIES = ("grid", "bull_flag")

_CENT = Decimal("0.000001")

# The one IntegrityError that means "this cycle is already recorded":
# the unique constraint on (account_id, group_id, cycle_key) from
# migration 121. Every other integrity failure (FK, NOT NULL, another
# unique constraint) is a real failure and must surface, never be
# reported as a recorded cycle.
_CYCLE_KEY_CONSTRAINT = "uq_deal_exchange_events_cycle_key"


def _is_cycle_key_conflict(exc: IntegrityError) -> bool:
    """True only when `exc` is the cycle-key unique-constraint conflict.

    PostgreSQL identifies the constraint by name: psycopg-style drivers
    expose it as ``orig.diag.constraint_name``, asyncpg as a direct
    ``orig.constraint_name`` attribute, and both put the name in the
    message text. SQLite names no constraint — its unique-violation
    message lists the failed columns instead, so the SQLite form is
    matched on "UNIQUE constraint failed" naming the cycle_key column
    (an FK failure there reads "FOREIGN KEY constraint failed").
    """
    orig = getattr(exc, "orig", None)
    if orig is not None:
        diag = getattr(orig, "diag", None)
        name = getattr(diag, "constraint_name", None) or getattr(
            orig, "constraint_name", None)
        if name is not None:
            return name == _CYCLE_KEY_CONSTRAINT
    text = str(orig if orig is not None else exc)
    if _CYCLE_KEY_CONSTRAINT in text:
        return True
    return "UNIQUE constraint failed" in text and "cycle_key" in text


def _dec(value: Fraction) -> Decimal:
    """Fraction -> Numeric(12,6) Decimal for the DISPLAY copy only.

    The derivation never reads these columns back (migration 122's
    *_frac columns carry the exact value); rounding here is a display
    boundary, exactly where the design allows it (member-b §6).
    """
    return (Decimal(value.numerator) / Decimal(value.denominator)).quantize(_CENT)


def _payload_snapshot(cycle_id, open_by_bot, reserved_by_bot, aggregate, events, derived):
    return {
        "cycle_id": cycle_id,
        "open_deals": {str(bot_id): count for bot_id, count in sorted(open_by_bot.items())},
        "reserved": {str(bot_id): str(value) for bot_id, value in sorted(reserved_by_bot.items())},
        "reserved_aggregate": str(sum(reserved_by_bot.values())),
        "market_aggregate": None if aggregate is None else str(aggregate),
        # The derivation is a pure replay of the ledger, so the ledger
        # length IS the derived-state version this plan was made against.
        "derived_state_version": len(events),
        "derived": {
            str(bot_id): {
                "net_borrowed_slots": state.net_borrowed_slots,
                "effective_pct": str(state.effective_pct),
                "dust_balance": str(state.dust_balance),
            }
            for bot_id, state in sorted(derived.items())
        },
    }


async def _append_event(
    db, *, account_id, group_id, cycle_id, seq, kind, borrower_id, borrower_points,
    legs, reverses_id, open_by_bot, reserved_by_bot, aggregate, events, derived,
):
    """Build, attach legs to, and flush one ledger event row; return it."""
    row = DealExchangeEvent(
        account_id=account_id,
        group_id=group_id,
        cycle_key=f"{cycle_id}:{seq:03d}:{kind}:{borrower_id}",
        kind=kind,
        borrower_bot_id=borrower_id,
        borrower_points=_dec(borrower_points),
        # The exact rational of the same value (migration 122, Q6):
        # the *_frac columns are the derivation's source; the Numeric
        # columns are rounded display copies of these same Fractions.
        borrower_points_frac=str(Fraction(borrower_points)),
        # dust_after stays NULL on purpose: per-lender dust lives in
        # the legs + derivation; there is no per-event dust figure.
        dust_after=None,
        payload=_payload_snapshot(
            cycle_id, open_by_bot, reserved_by_bot, aggregate, events, derived),
        reverses_event_id=reverses_id,
    )
    row.legs = [
        DealExchangeLeg(
            lender_bot_id=lender_id, slots=slots, points=_dec(points),
            dust_spent=_dec(spent), dust_created=_dec(created),
            points_frac=str(Fraction(points)),
            dust_spent_frac=str(Fraction(spent)),
            dust_created_frac=str(Fraction(created)),
        )
        for lender_id, slots, points, spent, created in legs
    ]
    db.add(row)
    await db.flush()
    return row


async def run_deal_exchange_pass(
    db: Any,
    exchange: Any,
    account_id: int,
    base_currency: str,
    cycle_id: str,
) -> Dict[str, Any]:
    """Run one exchange pass for one (account, currency) group.

    Returns a status dict: {"status": "completed" | "skipped" |
    "already_done", "events": <rows appended>, "reason": <skip reason>}.
    Scoped strictly to ``account_id`` — a second account's bots, groups,
    or ledger rows are never read or written.
    """
    from app.models import Bot, BotRebalancerGroup
    from app.trading_engine.position_manager import get_active_positions
    from app.trading_engine.soft_ceiling_config import get_configured_max_concurrent_deals

    # The group row is read directly (account+currency scoped), not via
    # rebalancer_gates' TTL cache: the exchange flag and the enabled bit
    # decide whether money-moving ledger rows get written, so the pass
    # must never act on a cached, potentially stale group row.
    group_result = await db.execute(
        select(BotRebalancerGroup).where(
            BotRebalancerGroup.account_id == account_id,
            BotRebalancerGroup.base_currency == base_currency,
        )
    )
    group = group_result.scalar_one_or_none()
    if group is None or not getattr(group, "enabled", True):
        # Disabled group: NEITHER pass runs — open loans freeze in place
        # (no borrows, no give-backs) until the group is re-enabled.
        logger.info(
            "Deal-exchange pass skipped account=%s %s: group disabled or missing",
            account_id, base_currency,
        )
        return {"status": "skipped", "reason": "group_disabled_or_missing", "events": 0}
    if not getattr(group, "deal_exchange_enabled", False):
        return {"status": "skipped", "reason": "deal_exchange_disabled", "events": 0}
    group_id = group.id

    bots_q = await db.execute(
        select(Bot).where(
            Bot.account_id == account_id,
            Bot.bot_rebalancer_enabled.is_(True),
            Bot.is_active.is_(True),
            Bot.bot_rebalancer_target_pct > 0,
        )
    )
    bots = [
        bot for bot in bots_q.scalars().all()
        if getattr(bot, "strategy_type", None) not in _NON_PARTICIPANT_STRATEGIES
        and callable(getattr(bot, "get_quote_currency", None))
        and bot.get_quote_currency() == base_currency
        and get_configured_max_concurrent_deals(bot.strategy_config or {}) >= 1
    ]
    if not bots:
        return {"status": "skipped", "reason": "no_participants", "events": 0}

    open_by_bot: Dict[int, int] = {}
    for bot in bots:
        open_by_bot[bot.id] = len(await get_active_positions(db, bot) or [])

    # Eligibility aggregate, fail closed (see module docstring).
    aggregate = None
    if exchange is not None:
        aggregate = await exchange.calculate_market_budget(base_currency)
    reserved_by_bot: Dict[int, Any] = {}
    for bot in bots:
        try:
            reserved_by_bot[bot.id] = bot.get_reserved_balance(
                None if aggregate is None else float(aggregate)
            )
        except Exception:
            reserved_by_bot[bot.id] = None
    if aggregate is None or any(value is None for value in reserved_by_bot.values()):
        logger.warning(
            "Deal-exchange pass skipped account=%s %s: reserved balance unknown",
            account_id, base_currency,
        )
        return {"status": "skipped", "reason": "reserved_unknown", "events": 0}
    if float(aggregate) <= 0 or sum(float(v) for v in reserved_by_bot.values()) <= 0:
        logger.warning(
            "Deal-exchange pass skipped account=%s %s: reserved aggregate not positive",
            account_id, base_currency,
        )
        return {"status": "skipped", "reason": "reserved_aggregate_nonpositive", "events": 0}

    base_participants = [
        Participant(
            bot_id=bot.id,
            target_pct=Fraction(str(float(bot.bot_rebalancer_target_pct))),
            max_deals=get_configured_max_concurrent_deals(bot.strategy_config or {}),
            open_deals=open_by_bot[bot.id],
        )
        for bot in bots
    ]

    events = await load_exchange_events(db, account_id, group_id)

    # Idempotency: any row already carrying this cycle's key prefix means
    # the cycle ran — a re-run is a no-op, never a duplicate.
    existing_keys = await _existing_cycle_keys(db, account_id, group_id, cycle_id)
    if existing_keys:
        return {"status": "already_done", "reason": "cycle_already_recorded", "events": 0}

    appended = 0
    seq = 0

    def rebuild(events_now):
        derived_now = derive_state(events_now, base_participants)
        participants_now = [
            Participant(
                bot_id=p.bot_id, target_pct=p.target_pct, max_deals=p.max_deals,
                open_deals=p.open_deals,
                net_borrowed_slots=derived_now[p.bot_id].net_borrowed_slots,
            )
            for p in base_participants
        ]
        dust_now = {bot_id: state.dust_balance for bot_id, state in derived_now.items()}
        return derived_now, participants_now, dust_now

    try:
        # Give-backs first: they only relax constraints. At most ONE
        # give-back per borrower per cycle (synthesis §4 pacing).
        derived, participants, dust = rebuild(events)
        reversed_ids = {
            event.reverses_event_id for event in events
            if event.kind == KIND_GIVEBACK_REVERSAL and event.reverses_event_id is not None
        }
        open_borrows: Dict[int, list] = {}
        for event in events:
            if event.kind == KIND_BORROW and event.id not in reversed_ids:
                open_borrows.setdefault(event.borrower_bot_id, []).append(event)
        for participant in participants:
            borrower_events = open_borrows.get(participant.bot_id)
            if not borrower_events:
                continue
            plan = plan_giveback(
                borrower_events, participant.open_deals, participant.max_deals, dust)
            if plan is None:
                continue
            seq += 1
            row = await _append_event(
                db, account_id=account_id, group_id=group_id, cycle_id=cycle_id,
                seq=seq, kind=KIND_GIVEBACK_REVERSAL, borrower_id=plan.borrower_bot_id,
                borrower_points=plan.borrower_points,
                legs=[(leg.lender_bot_id, leg.slots_restored, leg.points_restored,
                       leg.dust_spent, leg.dust_created) for leg in plan.legs],
                reverses_id=plan.reverses_event_id, open_by_bot=open_by_bot,
                reserved_by_bot=reserved_by_bot, aggregate=aggregate,
                events=events, derived=derived,
            )
            # Replay from the STORED row, never the plan object: the
            # pass's derivation must equal a derivation over the
            # persisted rows exactly, so the stored values are the
            # source. (The stored values are exact rationals since
            # migration 122 — the *_frac columns — so this replay is
            # also the exact-fraction derivation.)
            events = events + [_to_ledger_event(row)]
            appended += 1
            derived, participants, dust = rebuild(events)

        # Then borrows: repeat until no borrower at its cap can be
        # covered. Hard bound = total configured group slots.
        # Candidate borrowers are gated on the CONFIGURED cap
        # (open >= configured max) in addition to plan_borrow's own
        # effective-cap rule: the effective rule alone would make a
        # lender that just lent down to its open count instantly
        # re-borrow (in the worked example B, having lent 2 of 5 slots
        # with 3 open, reads as "at its effective cap" 3 >= 3 and would
        # borrow straight back from C) — a lender is not a borrower.
        bound = sum(p.max_deals for p in base_participants)
        for _ in range(bound):
            plan = None
            for participant in participants:
                if participant.open_deals < participant.max_deals:
                    continue
                plan = plan_borrow(participants, participant.bot_id, dust)
                if plan is not None:
                    break
            if plan is None:
                break
            seq += 1
            row = await _append_event(
                db, account_id=account_id, group_id=group_id, cycle_id=cycle_id,
                seq=seq, kind=KIND_BORROW, borrower_id=plan.borrower_bot_id,
                borrower_points=plan.borrower_points,
                legs=[(leg.lender_bot_id, leg.slots, leg.points,
                       leg.dust_spent, leg.dust_created) for leg in plan.legs],
                reverses_id=None, open_by_bot=open_by_bot,
                reserved_by_bot=reserved_by_bot, aggregate=aggregate,
                events=events, derived=derived,
            )
            # Replay from the STORED row, as at the give-back site above.
            events = events + [_to_ledger_event(row)]
            appended += 1
            derived, participants, dust = rebuild(events)
    except IntegrityError as exc:
        await db.rollback()
        if not _is_cycle_key_conflict(exc):
            # NOT the cycle-key conflict (e.g. an FK failure from a
            # concurrent bot deletion): nothing was recorded, so this
            # must surface as a failure, never as already_done.
            raise
        # The cycle_key unique constraint fired: this cycle was already
        # recorded (e.g. a concurrent tick). Treat as already-done.
        logger.info(
            "Deal-exchange pass already recorded account=%s %s cycle=%s",
            account_id, base_currency, cycle_id,
        )
        return {"status": "already_done", "reason": "cycle_key_conflict", "events": 0}

    if appended:
        await db.commit()
        logger.info(
            "Deal-exchange pass account=%s %s cycle=%s: %d event(s) appended",
            account_id, base_currency, cycle_id, appended,
        )
    return {"status": "completed", "reason": None, "events": appended}


async def _existing_cycle_keys(db, account_id: int, group_id: int, cycle_id: str) -> List[str]:
    """Ledger cycle_keys already recorded for this cycle (idempotency)."""
    result = await db.execute(
        select(DealExchangeEvent.cycle_key).where(
            DealExchangeEvent.account_id == account_id,
            DealExchangeEvent.group_id == group_id,
            DealExchangeEvent.cycle_key.like(f"{cycle_id}:%"),
        )
    )
    return list(result.scalars().all())
