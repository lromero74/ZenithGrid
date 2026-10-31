"""Characterization tests for the per-bot max-deals ceiling reservation.

The reservation machinery (``_bot_ceiling_reservations``, ``_CeilingReservation``,
``_ceiling_reservation_ctx``, ``_release_ceiling_reservation``) exists so a pair
task that has been ADMITTED by the ceiling check but has not yet created its
position row still occupies a slot. Without it, two concurrent pair tasks could
both read a count that omits the other's uncommitted position and both open a
deal, landing at ``max_deals + 1``.

These tests pin that behaviour directly, without a database: they drive
``_run_new_position_preflight`` (the only producer of reservations) and
inspect the module state it leaves behind. They must keep passing unchanged when
the machinery is moved to its own module — that is what makes this a
characterization suite and not a behaviour spec for a rewrite.

The names are read off ``buy_decision`` because that module is the seam's
stable public surface for them.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.trading_engine.signal_processor import buy_decision
from app.trading_engine.trade_context import TradeContext

BOT_A = 101
BOT_B = 202


@pytest.fixture(autouse=True)
def _clear_ceiling_state():
    """Drop per-bot ceiling state so reservations never leak between tests."""
    for attr in ("_bot_position_locks", "_bot_ceiling_reservations"):
        state = getattr(buy_decision, attr, None)
        if hasattr(state, "clear"):
            state.clear()
    yield
    for attr in ("_bot_position_locks", "_bot_ceiling_reservations"):
        state = getattr(buy_decision, attr, None)
        if hasattr(state, "clear"):
            state.clear()


def _bot(bot_id: int):
    bot = MagicMock()
    bot.id = bot_id
    bot.strategy_config = {"skip_stable_pairs": True}
    # Keep the soft-ceiling branch off so preflight never commits.
    bot.enable_soft_ceiling = False
    return bot


def _ctx(bot, open_count: int, monkeypatch):
    """A TradeContext whose position count is a fixed integer.

    The count is the "committed rows" half of the ceiling test; the reservation
    half is the module state under test.
    """
    monkeypatch.setattr(
        buy_decision, "get_open_positions_count",
        AsyncMock(return_value=open_count),
    )
    strategy = MagicMock()
    strategy.config = {}          # no deal cooldown
    db = MagicMock()
    db.commit = AsyncMock()
    exchange = MagicMock()
    # Ceiling-mechanics double stands in for a paper exchange (safeguard off).
    exchange.is_paper_trading = MagicMock(return_value=True)
    return TradeContext(
        db=db,
        exchange=exchange,
        trading_client=MagicMock(),
        bot=bot,
        product_id="SOL-USD",      # not a stable pair
        current_price=1.0,
        strategy=strategy,
        entry_authorization=None,
    )


async def _preflight(ctx, max_deals):
    return await buy_decision._run_new_position_preflight(
        ctx, None, None, max_deals=max_deals,
    )


async def _pair_task(ctx, max_deals, release: bool):
    """One simulated pair task: preflight, optionally give the slot back.

    Runs in its own asyncio Task so the ContextVar copy matches production,
    where every pair task of a bot gets its own context.
    """

    async def _run():
        outcome = await _preflight(ctx, max_deals)
        if release:
            buy_decision._release_ceiling_reservation()
        return outcome

    return await asyncio.create_task(_run())


# ---------------------------------------------------------------------------
# Characterization
# ---------------------------------------------------------------------------


class TestCeilingReservationCharacterization:
    @pytest.mark.asyncio
    async def test_admits_exactly_the_number_of_slots_the_ceiling_allows(
        self, monkeypatch
    ):
        """With 0 committed rows, exactly max_deals tasks get a slot; the next is refused."""
        ctx = _ctx(_bot(BOT_A), 0, monkeypatch)
        max_deals = 3

        for held in range(max_deals):
            blocked, reason, _count = await _pair_task(ctx, max_deals, release=False)
            assert blocked is False, f"task {held} wrongly refused: {reason}"
            assert buy_decision._bot_ceiling_reservations[BOT_A] == held + 1

        blocked, reason, projected = await _pair_task(ctx, max_deals, release=False)
        assert blocked is True
        assert "reached" in reason
        assert f"{max_deals}/{max_deals}" in reason
        assert projected == max_deals
        # The refused task took no slot.
        assert buy_decision._bot_ceiling_reservations[BOT_A] == max_deals

    @pytest.mark.asyncio
    async def test_committed_rows_and_reservations_share_one_ceiling(
        self, monkeypatch
    ):
        """A held reservation counts against the ceiling alongside committed rows."""
        ctx = _ctx(_bot(BOT_A), 2, monkeypatch)

        blocked, _reason, _count = await _pair_task(ctx, 3, release=False)
        assert blocked is False
        assert buy_decision._bot_ceiling_reservations[BOT_A] == 1

        blocked, reason, projected = await _pair_task(ctx, 3, release=False)
        assert blocked is True
        assert projected == 3
        assert "2/3" not in reason  # refused reason reports the projection, not the raw count
        assert "3/3" in reason

    @pytest.mark.asyncio
    async def test_release_gives_the_slot_back_and_self_prunes_at_zero(
        self, monkeypatch
    ):
        """Releasing restores capacity, and the bot key disappears at zero."""
        ctx = _ctx(_bot(BOT_A), 0, monkeypatch)
        max_deals = 1

        blocked, reason, _count = await _pair_task(ctx, max_deals, release=True)
        assert blocked is False, reason
        assert BOT_A not in buy_decision._bot_ceiling_reservations, (
            "the dict must only hold bots with an admission in flight"
        )

        # Capacity is back: the next task is admitted.
        blocked, reason, _count = await _pair_task(ctx, max_deals, release=False)
        assert blocked is False, reason

    @pytest.mark.asyncio
    async def test_reservations_are_keyed_per_bot(self, monkeypatch):
        """One bot's held slot must not consume another bot's capacity."""
        ctx_a = _ctx(_bot(BOT_A), 0, monkeypatch)
        monkeypatch.setattr(
            buy_decision, "get_open_positions_count",
            AsyncMock(return_value=0),
        )
        ctx_b = _ctx(_bot(BOT_B), 0, monkeypatch)

        # Bot A takes its only slot and holds it.
        blocked, _reason, _count = await _pair_task(ctx_a, 1, release=False)
        assert blocked is False

        # Bot B is unaffected and gets its own slot.
        blocked, reason, _count = await _pair_task(ctx_b, 1, release=False)
        assert blocked is False, reason

        assert buy_decision._bot_ceiling_reservations == {BOT_A: 1, BOT_B: 1}

    @pytest.mark.asyncio
    async def test_release_is_idempotent_and_a_noop_without_a_reservation(
        self, monkeypatch
    ):
        """A double release must not double-decrement; no reservation must be inert."""
        ctx = _ctx(_bot(BOT_A), 0, monkeypatch)

        # No reservation in this context (e.g. the DCA path, or a test driving
        # a pair task directly): releasing must not touch shared state.
        assert buy_decision._ceiling_reservation_ctx.get() is None
        buy_decision._release_ceiling_reservation()
        assert buy_decision._bot_ceiling_reservations == {}

        async def _hold_then_release_twice():
            blocked, reason, _count = await _preflight(ctx, 2)
            assert blocked is False, reason
            buy_decision._release_ceiling_reservation()
            after_first = dict(buy_decision._bot_ceiling_reservations)
            buy_decision._release_ceiling_reservation()
            return after_first, dict(buy_decision._bot_ceiling_reservations)

        after_first, after_second = await asyncio.create_task(
            _hold_then_release_twice()
        )
        assert after_first == {}
        assert after_second == after_first, "a second release must be a no-op"

    @pytest.mark.asyncio
    async def test_each_pair_task_only_sees_its_own_reservation(self, monkeypatch):
        """Two concurrent tasks must not release each other's slot."""
        ctx = _ctx(_bot(BOT_A), 0, monkeypatch)
        a_admitted = asyncio.Event()
        b_admitted = asyncio.Event()
        a_released = asyncio.Event()
        seen = {}

        async def hold_a():
            blocked, reason, _count = await _preflight(ctx, 2)
            seen["A"] = {
                "blocked": blocked,
                "reservation": buy_decision._ceiling_reservation_ctx.get(),
            }
            a_admitted.set()
            await b_admitted.wait()
            # A releases only its own slot, while B is still holding its own.
            buy_decision._release_ceiling_reservation()
            seen["A"]["ctx_after_release"] = buy_decision._ceiling_reservation_ctx.get()
            a_released.set()

        async def hold_b():
            await a_admitted.wait()
            blocked, reason, _count = await _preflight(ctx, 2)
            seen["B"] = {
                "blocked": blocked,
                "reservation": buy_decision._ceiling_reservation_ctx.get(),
            }
            b_admitted.set()
            # Only look once A is done, so the snapshot is deterministic.
            await a_released.wait()
            seen["B"]["count_after"] = dict(buy_decision._bot_ceiling_reservations)
            # B's own handle is untouched by A's release.
            seen["B"]["still_held"] = (
                buy_decision._ceiling_reservation_ctx.get() is not None
            )

        await asyncio.wait_for(
            asyncio.gather(
                asyncio.create_task(hold_a()),
                asyncio.create_task(hold_b()),
            ),
            timeout=10,
        )

        assert seen["A"]["blocked"] is False
        assert seen["B"]["blocked"] is False
        # Distinct reservation objects, one per task.
        assert seen["A"]["reservation"] is not seen["B"]["reservation"]
        assert seen["A"]["reservation"].bot_id == BOT_A
        assert seen["B"]["reservation"].bot_id == BOT_A
        # A dropped its own handle...
        assert seen["A"]["ctx_after_release"] is None
        # ...and left B's slot held: A released one of two, not both.
        assert seen["B"]["still_held"] is True
        assert seen["B"]["count_after"] == {BOT_A: 1}
