"""Per-bot ceiling slot reservations for the buy-side ceiling check.

Internal module — consumers should import through
app.trading_engine.signal_processor.

Split out of ``buy_decision`` as part of the max-deals concurrency fix: the
reservation machinery is a self-contained concern (one dict, one small class,
one ContextVar, one release function) that the buy decision only consumes.
``buy_decision`` imports these names directly, so its call sites are unchanged.
"""

import logging
from contextvars import ContextVar
from typing import Dict, Optional

logger = logging.getLogger(__name__)

# In-flight new-position admissions per bot, keyed on bot.id.
#
# WHY A RESERVATION AND NOT A LONGER-HELD LOCK: the ceiling check happens in
# _run_new_position_preflight but the position row is only created later, in
# _execute_buy_trade, after several external calls (product minimums, order-size
# validation, balance TOCTOU, slippage depth, restricted-pair catalog). Holding
# a lock across those would serialise every pair of the bot behind a handful of
# network round-trips. So instead of blocking, an admitted pair task TAKES a
# slot: the ceiling test is `open_positions_count + in-flight < max_deals`, and
# the slot is held until the position is durably committed (or the attempt is
# abandoned), at which point the real count query accounts for it.
#
# This closes the exact window that made the ceiling advisory: a second pair
# task can no longer read a count that does not yet include the first task's
# uncommitted position.
#
# Entries are removed as soon as they hit zero, so the dict only ever holds
# bots with an admission currently in flight.
_bot_ceiling_reservations: Dict[int, int] = {}


class _CeilingReservation:
    """One admitted-but-not-yet-persisted new-position slot for a bot.

    Held by exactly one pair task, in that task's context, from the moment the
    ceiling check passes until the buy attempt has either committed its position
    or been abandoned.
    """

    def __init__(self, bot_id: int):
        self.bot_id = bot_id
        self.released = False


# Per-task handle to the reservation this pair task holds (if any). A ContextVar
# matches how the rest of the engine carries per-task state (see
# paper_trading_client._bound_balance_session_ctx and bot_runner's pair
# deadline): asyncio copies the context per task, so two concurrent pair tasks
# for the same bot never see each other's reservation.
_ceiling_reservation_ctx: ContextVar[Optional[_CeilingReservation]] = ContextVar(
    "buy_ceiling_reservation", default=None
)


def _release_ceiling_reservation() -> None:
    """Give back this pair task's ceiling slot, if it still holds one.

    Idempotent: safe to call from every exit path (including a second call from
    a cleanup handler after a normal release). A no-op when the task never
    passed the ceiling check, which is the case for DCA buys and for pair tasks
    driven directly in tests.
    """
    reservation = _ceiling_reservation_ctx.get()
    if reservation is None:
        return
    _ceiling_reservation_ctx.set(None)
    if reservation.released:
        return
    reservation.released = True
    remaining = _bot_ceiling_reservations.get(reservation.bot_id, 0) - 1
    if remaining > 0:
        _bot_ceiling_reservations[reservation.bot_id] = remaining
    else:
        _bot_ceiling_reservations.pop(reservation.bot_id, None)
    logger.debug(
        "  Released ceiling reservation for bot %s (%d still in flight)",
        reservation.bot_id, max(remaining, 0),
    )
