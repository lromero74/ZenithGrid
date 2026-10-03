"""Regression: a collapse-blocked new-position cycle must give its ceiling slot back.

The preflight in _decide_buy takes a ceiling slot for a position that does not
exist yet. Every outcome that does NOT reach _execute_buy_trade must release it,
or the bot's effective ceiling ratchets down by one per blocked cycle and it
stops opening deals forever.

The collapse-block path is the one that was missed: it returns early between
taking the slot and reaching the buy.
"""
import pytest

from app.trading_engine.signal_processor import buy_ceiling_reservation as res
from app.trading_engine.signal_processor.buy_decision import (
    _release_ceiling_reservation,
)


class _FakeCollapse:
    def describe(self) -> str:
        return "delist risk"


def _reserve(bot_id: int) -> None:
    """Take a slot the way the preflight does, for this task's context."""
    reservation = res._CeilingReservation(bot_id)
    res._ceiling_reservation_ctx.set(reservation)
    res._bot_ceiling_reservations[bot_id] = (
        res._bot_ceiling_reservations.get(bot_id, 0) + 1
    )


@pytest.fixture(autouse=True)
def _clean():
    res._bot_ceiling_reservations.clear()
    res._ceiling_reservation_ctx.set(None)
    yield
    res._bot_ceiling_reservations.clear()
    res._ceiling_reservation_ctx.set(None)


def test_release_gives_the_slot_back():
    _reserve(7)
    assert res._bot_ceiling_reservations[7] == 1
    _release_ceiling_reservation()
    assert res._bot_ceiling_reservations.get(7, 0) == 0


def test_release_is_idempotent():
    _reserve(7)
    _release_ceiling_reservation()
    _release_ceiling_reservation()  # must not go negative
    assert res._bot_ceiling_reservations.get(7, 0) == 0


def test_repeated_blocked_cycles_do_not_ratchet_the_ceiling_down():
    """A bot blocked every cycle must not permanently lose deal capacity."""
    bot_id = 7
    for _ in range(5):
        _reserve(bot_id)          # preflight admits a slot
        _release_ceiling_reservation()   # collapse-blocked cycle gives it back
    assert res._bot_ceiling_reservations.get(bot_id, 0) == 0
