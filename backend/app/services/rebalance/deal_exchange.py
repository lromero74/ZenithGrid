"""Deal-exchange rebalancing: pure exchange engine + the one derivation.

Design of record: docs/planning/deal-exchange-rebalancing/ — DECISIONS.md
rulings win over SYNTHESIS.md; the ledger model is SYNTHESIS §8 and the
exchange math is member-b.md as amended by ruling Q1 (best-fit lender
selection) and Q4 (demand assumed at cap-reach: no demand evidence).

This module is PURE: no DB, no I/O. It plans borrows and give-backs
against the append-only ledger (migration 121) and derives per-bot state
from ledger rows. Nothing here writes configuration: configured percent
and configured max deals are read-only inputs (Invariant 1), and sizing
never sees the exchange (Invariant 2).

All points arithmetic is exact rational (Fraction — member-b §6: "kept
in exact rational arithmetic internally"). Values persist exactly as
rationals in the *_frac columns (migration 122, committee Q6: the
numeric(12,6) columns alone rounded 1/3 to 0.333333, which broke
conservation on replay and denied dust-funded loans). The numeric
columns remain as rounded display copies; derivation reads the *_frac
columns and falls back to the numeric value only for pre-122 rows.

Ledger semantics the derivation relies on:

- One borrow = ONE slot for the borrower, credited exactly the
  borrower's slice in points (borrower_points). Each lender leg
  surrenders `slots` deals worth `points = slots * lender_slice`
  (gross slot points), spends dust first (dust_spent), and any
  over-cover on the covering leg is that lender's dust_created.
  Cover equation per event:
      sum(dust_spent + points) - sum(dust_created) == borrower_points
- A give-back is a reversal entry (kind="giveback_reversal") whose legs
  record what was actually restored: slots_restored, points_restored
  (reduced by any dust shortfall — see plan_giveback), and the reversal
  leg's net dust movement encoded in dust_created/dust_spent.
  derive_state replays borrows positively and reversals negatively, so
  a reversed borrow cancels exactly except for recorded shortfalls.
  (Deriving from unreversed rows alone cannot express the shortfall:
  dust spent from an event that later reverses would go negative and
  the reduced points restoration would be lost — synthesis §4's
  balance-arithmetic rule is what the reversal legs carry.)
"""

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Dict, Iterable, List, Mapping, Optional, Tuple, Union

Number = Union[int, float, str, Decimal, Fraction]

KIND_BORROW = "borrow"
KIND_GIVEBACK_REVERSAL = "giveback_reversal"


def _frac(value: Number) -> Fraction:
    """Coerce an int/float/str/Decimal/Fraction to an exact Fraction."""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, Decimal):
        return Fraction(value)
    if isinstance(value, float):
        return Fraction(str(value))
    return Fraction(value)


@dataclass(frozen=True)
class Participant:
    """One bot's exchange inputs. Config fields are user-owned, read-only."""

    bot_id: int
    target_pct: Fraction  # configured percent p_i
    max_deals: int  # configured max deals m_i
    open_deals: int  # live open deals o_i
    net_borrowed_slots: int = 0  # from derive_state; 0 in fresh state

    def __post_init__(self):
        object.__setattr__(self, "target_pct", _frac(self.target_pct))

    @property
    def effective_allowance(self) -> int:
        return self.max_deals + self.net_borrowed_slots


def slice_points(participant: Participant) -> Optional[Fraction]:
    """Configured per-deal slice s_i = p_i / m_i; None if the bot sits out."""
    if participant.max_deals < 1 or participant.target_pct <= 0:
        return None
    return participant.target_pct / participant.max_deals


@dataclass(frozen=True)
class BorrowLeg:
    """One lender's contribution to a borrow plan."""

    lender_bot_id: int
    slots: int
    points: Fraction  # gross slot points surrendered: slots * lender slice
    dust_spent: Fraction
    dust_created: Fraction

    def __post_init__(self):
        for name in ("points", "dust_spent", "dust_created"):
            object.__setattr__(self, name, _frac(getattr(self, name)))

    @property
    def contribution(self) -> Fraction:
        return self.dust_spent + self.points


@dataclass(frozen=True)
class BorrowPlan:
    """A planned single-slot borrow: one event to append to the ledger."""

    borrower_bot_id: int
    borrower_points: Fraction  # exactly the borrower's slice
    legs: Tuple[BorrowLeg, ...]

    def __post_init__(self):
        object.__setattr__(self, "borrower_points", _frac(self.borrower_points))

    @property
    def dust_created_total(self) -> Fraction:
        return sum((leg.dust_created for leg in self.legs), Fraction(0))

    def to_event(self, event_id: int) -> "LedgerEvent":
        return LedgerEvent(
            id=event_id, kind=KIND_BORROW, borrower_bot_id=self.borrower_bot_id,
            borrower_points=self.borrower_points,
            legs=tuple(
                LedgerLeg(
                    lender_bot_id=leg.lender_bot_id, slots=leg.slots,
                    points=leg.points, dust_spent=leg.dust_spent,
                    dust_created=leg.dust_created,
                )
                for leg in self.legs
            ),
        )


@dataclass(frozen=True)
class LedgerLeg:
    """One lender leg of a stored ledger event (borrow or reversal)."""

    lender_bot_id: int
    slots: int
    points: Fraction
    dust_spent: Fraction = Fraction(0)
    dust_created: Fraction = Fraction(0)

    def __post_init__(self):
        for name in ("points", "dust_spent", "dust_created"):
            object.__setattr__(self, name, _frac(getattr(self, name)))


@dataclass(frozen=True)
class LedgerEvent:
    """One stored ledger row plus its legs, as fed to the derivation."""

    id: int
    kind: str
    borrower_bot_id: int
    borrower_points: Fraction
    legs: Tuple[LedgerLeg, ...] = ()
    reverses_event_id: Optional[int] = None

    def __post_init__(self):
        object.__setattr__(self, "borrower_points", _frac(self.borrower_points))


@dataclass(frozen=True)
class GiveBackLeg:
    """One lender leg of a planned give-back (reversal) entry."""

    lender_bot_id: int
    slots_restored: int
    points_restored: Fraction
    dust_after: Fraction  # lender's dust balance after this reversal leg
    dust_spent: Fraction  # reversal-leg encoding: net dust restored to balance
    dust_created: Fraction  # reversal-leg encoding: net dust removed from balance

    def __post_init__(self):
        for name in ("points_restored", "dust_after", "dust_spent", "dust_created"):
            object.__setattr__(self, name, _frac(getattr(self, name)))


@dataclass(frozen=True)
class GiveBackPlan:
    """A planned reversal of exactly one open borrow event (one slot)."""

    borrower_bot_id: int
    reverses_event_id: int
    borrower_points: Fraction
    legs: Tuple[GiveBackLeg, ...]

    def __post_init__(self):
        object.__setattr__(self, "borrower_points", _frac(self.borrower_points))

    def to_event(self, event_id: int) -> LedgerEvent:
        return LedgerEvent(
            id=event_id, kind=KIND_GIVEBACK_REVERSAL,
            borrower_bot_id=self.borrower_bot_id,
            borrower_points=self.borrower_points,
            legs=tuple(
                LedgerLeg(
                    lender_bot_id=leg.lender_bot_id, slots=leg.slots_restored,
                    points=leg.points_restored, dust_spent=leg.dust_spent,
                    dust_created=leg.dust_created,
                )
                for leg in self.legs
            ),
            reverses_event_id=self.reverses_event_id,
        )


def _ceil_div(need: Fraction, unit: Fraction) -> int:
    """Smallest integer k with k * unit >= need (need, unit > 0)."""
    q = need / unit
    return -(-q.numerator // q.denominator)


def _solo_leg(
    lender: Participant, spare_slots: int, dust: Fraction, need: Fraction
) -> Optional[BorrowLeg]:
    """Leg covering `need` from this lender alone, or None if it cannot.

    Dust is spent first; remaining need is covered by whole slots,
    rounding up — the over-cover becomes the lender's new dust.
    """
    dust_spent = min(dust, need)
    remaining = need - dust_spent
    slots = _ceil_div(remaining, slice_points(lender)) if remaining > 0 else 0
    if slots > spare_slots:
        return None
    points = slots * slice_points(lender)
    return BorrowLeg(
        lender_bot_id=lender.bot_id, slots=slots, points=points,
        dust_spent=dust_spent, dust_created=dust_spent + points - need,
    )


def _full_leg(lender: Participant, spare_slots: int, dust: Fraction) -> BorrowLeg:
    """Leg contributing everything the lender can (used mid-combination)."""
    points = spare_slots * slice_points(lender)
    return BorrowLeg(
        lender_bot_id=lender.bot_id, slots=spare_slots, points=points,
        dust_spent=dust, dust_created=Fraction(0),
    )


def _spare_slots(participant: Participant) -> int:
    """Lendable slots: configured basis only (a bot never lends borrowed
    slots), and never below its open deals — lending uses the lower of
    configured max and effective allowance, minus open deals."""
    cap = min(participant.max_deals, participant.effective_allowance)
    return max(0, cap - participant.open_deals)


def plan_borrow(
    participants: Iterable[Participant],
    borrower_id: int,
    dust_balances: Mapping[int, Number],
) -> Optional[BorrowPlan]:
    """Plan one single-slot borrow for `borrower_id`, or None.

    Eligibility (ruling Q4 — demand assumed): the borrower must be at
    its effective cap, open_deals >= max_deals + net_borrowed_slots.
    Selection is best-fit (ruling Q1): a single lender whose
    contribution covers the borrower's slice with the least waste;
    if no single lender covers, lenders combine — each leg added
    before cover completes contributes in full (zero waste) and the
    covering leg is again the least-waste fit for the remaining need.
    Returns None when total spare contribution < the borrower's slice.
    """
    by_id = {p.bot_id: p for p in participants}
    borrower = by_id.get(borrower_id)
    if borrower is None:
        return None
    need = slice_points(borrower)
    if need is None:
        return None
    if borrower.open_deals < borrower.effective_allowance:
        return None

    candidates: List[Tuple[Participant, int, Fraction]] = []
    for lender in by_id.values():
        if lender.bot_id == borrower_id or slice_points(lender) is None:
            continue
        spare = _spare_slots(lender)
        dust = _frac(dust_balances.get(lender.bot_id, 0))
        if spare == 0 and dust <= 0:
            continue
        candidates.append((lender, spare, dust))
    if not candidates:
        return None

    def best_fit(need_now: Fraction, pool) -> Optional[BorrowLeg]:
        best: Optional[BorrowLeg] = None
        best_key = None
        for lender, spare, dust in pool:
            leg = _solo_leg(lender, spare, dust, need_now)
            if leg is None:
                continue
            waste = leg.contribution - need_now
            # Least waste; ties: fewer slots, more spare, lower bot id.
            key = (waste, leg.slots, -spare, lender.bot_id)
            if best_key is None or key < best_key:
                best, best_key = leg, key
        return best

    solo = best_fit(need, candidates)
    if solo is not None:
        return BorrowPlan(borrower_bot_id=borrower_id, borrower_points=need, legs=(solo,))

    legs: List[BorrowLeg] = []
    pool = list(candidates)
    remaining = need
    while remaining > 0 and pool:
        leg = best_fit(remaining, pool)
        if leg is not None:
            legs.append(leg)
            remaining = Fraction(0)
            break
        # Nobody covers the rest alone: consume the largest contributor
        # in full (zero waste) and continue with what remains.
        lender, spare, dust = max(
            pool, key=lambda c: (c[2] + c[1] * slice_points(c[0]), -c[0].bot_id)
        )
        full = _full_leg(lender, spare, dust)
        if full.contribution <= 0:
            return None
        legs.append(full)
        remaining -= full.contribution
        pool = [c for c in pool if c[0].bot_id != lender.bot_id]
    if remaining > 0:
        return None
    return BorrowPlan(borrower_bot_id=borrower_id, borrower_points=need, legs=tuple(legs))


def plan_giveback(
    open_borrow_events: Iterable[LedgerEvent],
    borrower_open: int,
    borrower_configured_max: int,
    dust_balances: Mapping[int, Number],
    borrower_net_borrowed_slots: int = 0,
) -> Optional[GiveBackPlan]:
    """Plan the reversal of ONE borrowed slot, or None.

    Trigger: the borrower holds borrowed slots (has open borrow events)
    AND at least TWO borrowed slots are sitting idle (open deals at
    most the effective allowance − 2). One spare slot always stands
    by: a borrower at exactly one spare (open == allowance − 1) keeps
    it, so the allowance hovers at open + 1 instead of flapping
    between hand-back and re-borrow. Beyond the standby, idle slots
    hand back to their lender one per borrower per cycle, settling
    toward used + standby over successive cycles. The NEWEST open
    borrow event reverses first (LIFO); within it, legs restore
    largest-points first.

    Dust unwinds by BALANCE arithmetic from the CURRENT balance
    (synthesis §4 — per-entry dust reversal double-counts):
        dust_after = max(0, current - dust_created + dust_spent)
    Any shortfall (dust already spent elsewhere) reduces the points
    restored to that lender by the shortfall amount. Slots always
    restore in full.
    """
    events = [e for e in open_borrow_events if e.kind == KIND_BORROW]
    if not events:
        return None
    # Standby reserve: with borrowed slots held, one spare stands by,
    # so the hand-back threshold sits one below the effective
    # allowance. Without net-borrowed context (older callers), the
    # threshold stays at the configured max as before.
    threshold = borrower_configured_max + max(0, borrower_net_borrowed_slots)
    if borrower_net_borrowed_slots > 0:
        threshold -= 1
    if borrower_open >= threshold:
        return None
    return _reversal_plan(events, dust_balances)


def _reversal_plan(events, dust_balances) -> GiveBackPlan:
    event = max(events, key=lambda e: e.id)

    legs: List[GiveBackLeg] = []
    for leg in sorted(event.legs, key=lambda leg_: (-leg_.points, leg_.lender_bot_id)):
        balance = _frac(dust_balances.get(leg.lender_bot_id, 0))
        net_dust = leg.dust_created - leg.dust_spent
        dust_after = max(Fraction(0), balance - net_dust)
        shortfall = dust_after - (balance - net_dust)
        # Encode the reversal leg's net dust movement for derive_state:
        # reversing removes the dust the event created and restores the
        # dust it spent, netted against the lender's current balance.
        net_removed = balance - dust_after
        legs.append(GiveBackLeg(
            lender_bot_id=leg.lender_bot_id,
            slots_restored=leg.slots,
            points_restored=leg.points - shortfall,
            dust_after=dust_after,
            dust_spent=max(Fraction(0), -net_removed),
            dust_created=max(Fraction(0), net_removed),
        ))
    return GiveBackPlan(
        borrower_bot_id=event.borrower_bot_id,
        reverses_event_id=event.id,
        borrower_points=event.borrower_points,
        legs=tuple(legs),
    )


@dataclass(frozen=True)
class DerivedState:
    """Per-bot values derived from the ledger — the ONE derivation."""

    bot_id: int
    net_borrowed_slots: int  # slots gained - slots surrendered (open loans)
    points_gained: Fraction
    points_surrendered: Fraction
    dust_balance: Fraction
    effective_pct: Fraction  # target + gained - surrendered


def derive_state(
    events: Iterable[LedgerEvent],
    participants: Iterable[Participant],
) -> Dict[int, DerivedState]:
    """Derive per-bot state by replaying the group's ledger events.

    Borrow events add; give-back reversal entries subtract exactly what
    their legs record as restored. Bots with no ledger rows derive to
    their configured values. Conservation invariant (spec self-check):
        sum(effective_pct) + sum(dust_balance) == sum(target_pct)
    """
    gained: Dict[int, Fraction] = {}
    surrendered: Dict[int, Fraction] = {}
    dust: Dict[int, Fraction] = {}
    net_slots: Dict[int, int] = {}

    def _add(table, key, value):
        table[key] = table.get(key, Fraction(0)) + value

    for event in events:
        if event.kind == KIND_BORROW:
            sign = 1
        elif event.kind == KIND_GIVEBACK_REVERSAL:
            sign = -1
        else:
            # Unknown kinds are ignored, never fatal: the ledger is
            # append-only and future event kinds must not break the
            # derivation running in an older binary (forward-compat).
            continue
        borrower = event.borrower_bot_id
        _add(gained, borrower, sign * event.borrower_points)
        net_slots[borrower] = net_slots.get(borrower, 0) + sign
        for leg in event.legs:
            _add(surrendered, leg.lender_bot_id, sign * leg.points)
            _add(dust, leg.lender_bot_id,
                 sign * (leg.dust_created - leg.dust_spent))
            net_slots[leg.lender_bot_id] = (
                net_slots.get(leg.lender_bot_id, 0) - sign * leg.slots
            )

    result: Dict[int, DerivedState] = {}
    for p in participants:
        g = gained.get(p.bot_id, Fraction(0))
        s = surrendered.get(p.bot_id, Fraction(0))
        result[p.bot_id] = DerivedState(
            bot_id=p.bot_id,
            net_borrowed_slots=net_slots.get(p.bot_id, 0),
            points_gained=g,
            points_surrendered=s,
            dust_balance=dust.get(p.bot_id, Fraction(0)),
            effective_pct=p.target_pct + g - s,
        )
    return result
