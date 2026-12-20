"""Deal-exchange ledger reads: the thin DB layer over the pure engine.

Every query is scoped to a single (account_id, group_id) in the query
itself (AGENTS.md hard rule: account_id scoping is mandatory, never
user_id, never unscoped). The full append-only ledger for the group is
loaded because derive_state replays reversal entries against the
borrows they cancel — dust spent from an event that later reverses is
only expressible through the reversal legs' balance arithmetic
(synthesis §4), so filtering to unreversed rows in SQL would corrupt
the derivation. "Open" state is the derivation's output, not a row
filter. Nothing here writes.
"""

from fractions import Fraction
from typing import Dict, Iterable, List

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models.trading_activity import DealExchangeEvent
from app.services.rebalance.deal_exchange import (
    DerivedState,
    LedgerEvent,
    LedgerLeg,
    Participant,
    _frac,
    derive_state,
)


def _exact(frac_text, numeric) -> Fraction:
    """The stored value of one ledger point field, exactly (Q6).

    The *_frac column (migration 122) is the source when present;
    pre-122 rows (frac NULL — including any row a pre-122 binary
    writes in a mixed-version window) fall back to the Numeric value,
    coerced exactly (Fraction(Decimal) is exact for what was stored).
    """
    if frac_text is not None:
        return Fraction(frac_text)
    return _frac(numeric)


def _to_ledger_event(row: DealExchangeEvent) -> LedgerEvent:
    return LedgerEvent(
        id=row.id,
        kind=row.kind,
        borrower_bot_id=row.borrower_bot_id,
        borrower_points=_exact(row.borrower_points_frac, row.borrower_points),
        legs=tuple(
            LedgerLeg(
                lender_bot_id=leg.lender_bot_id,
                slots=leg.slots,
                points=_exact(leg.points_frac, leg.points),
                dust_spent=_exact(leg.dust_spent_frac, leg.dust_spent),
                dust_created=_exact(leg.dust_created_frac, leg.dust_created),
            )
            for leg in row.legs
        ),
        reverses_event_id=row.reverses_event_id,
    )


async def load_exchange_events(db, account_id: int, group_id: int) -> List[LedgerEvent]:
    """Load the group's full ledger (events + legs), oldest first.

    Scoped by account_id AND group_id in the query itself: rows from
    another account never load, even if their group_id collides.
    """
    result = await db.execute(
        select(DealExchangeEvent)
        .options(selectinload(DealExchangeEvent.legs))
        .where(
            DealExchangeEvent.account_id == account_id,
            DealExchangeEvent.group_id == group_id,
        )
        .order_by(DealExchangeEvent.id)
    )
    return [_to_ledger_event(row) for row in result.scalars().all()]


async def load_derived_state(
    db, account_id: int, group_id: int, participants: Iterable[Participant]
) -> Dict[int, DerivedState]:
    """Load the group's ledger and run the ONE derivation over it."""
    events = await load_exchange_events(db, account_id, group_id)
    return derive_state(events, participants)
