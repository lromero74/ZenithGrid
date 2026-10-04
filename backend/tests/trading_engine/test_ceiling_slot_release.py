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


# --- The regression that matters: the REAL _decide_buy collapse-block path ---
#
# The unit tests above only exercise _release_ceiling_reservation directly, so
# they passed even with the release REMOVED from _decide_buy (verified by
# mutation). These tests drive _decide_buy itself, so deleting the release line
# makes them fail.


@pytest.mark.asyncio
async def test_decide_buy_releases_slot_on_collapse_block():
    """A collapse-blocked new-position cycle must hand its ceiling slot back."""
    from app.trading_engine.signal_processor import buy_decision as bd
    from app.trading_engine.trade_context import TradeContext
    from unittest.mock import AsyncMock, MagicMock, patch

    bot = MagicMock(is_active=True, soft_ceiling_effective_max=None)
    strategy = MagicMock()
    strategy.should_buy = AsyncMock(return_value=(True, 5.0, "would buy"))
    ctx = TradeContext(
        db=MagicMock(), exchange=MagicMock(), trading_client=MagicMock(), bot=bot,
        product_id="ROBO-USD", current_price=1.0, strategy=strategy,
    )
    block = MagicMock()
    block.describe.return_value = "collapse risk 5"

    _reserve(11)
    assert res._bot_ceiling_reservations[11] == 1
    # buy_decision imports the gate BY NAME, so patch it on bd, not on cg.
    with patch.object(bd, "_run_new_position_preflight", AsyncMock(return_value=(False, "", 0))), \
         patch.object(bd, "_evaluate_blacklist_category", AsyncMock(return_value=(True, "APPROVED", ""))), \
         patch.object(bd, "_safe_new_deal_block", AsyncMock(return_value=block)):
        ok, amount, reason = await bd._decide_buy(ctx, {"price": 1.0}, None, 100.0, None)

    assert ok is False and amount == 0
    assert "collapse risk 5" in reason
    # The slot MUST be back: this is the assertion the unit tests above miss.
    assert res._bot_ceiling_reservations.get(11, 0) == 0, (
        "collapse-blocked cycle leaked a ceiling slot"
    )
