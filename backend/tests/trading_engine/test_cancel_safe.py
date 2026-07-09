"""Tests for app.trading_engine.cancel_safe.

Covers:
- Happy path — run_order_finalize returns the coroutine result untouched
- Cancellation — a cancel landing mid-finalize lets the finalize COMPLETE,
  then still propagates CancelledError to the caller (the orphan-order fix)
- Failure — a real exception from the finalize propagates un-swallowed
- Deadline helpers — no context / fresh deadline / expired deadline
"""

import asyncio

import pytest

from app.trading_engine.cancel_safe import (
    ORDER_FINALIZE_RESERVE_SECONDS,
    buy_budget_exhausted,
    pair_deadline_ctx,
    remaining_pair_budget,
    run_order_finalize,
)


class TestRunOrderFinalize:
    @pytest.mark.asyncio
    async def test_returns_result_when_not_cancelled(self):
        async def _finalize():
            return "booked"

        assert await run_order_finalize(_finalize(), label="test") == "booked"

    @pytest.mark.asyncio
    async def test_cancel_mid_finalize_completes_booking_then_propagates(self):
        """The money test: cancellation after the 'order' exists must not
        prevent the booking side effect, and the caller still sees the
        cancellation afterwards."""
        booked = asyncio.Event()
        entered = asyncio.Event()

        async def _finalize():
            entered.set()
            await asyncio.sleep(0.05)  # simulate fill reconciliation
            booked.set()               # simulate trade record + commit
            return "booked"

        async def _caller():
            return await run_order_finalize(_finalize(), label="test")

        task = asyncio.create_task(_caller())
        await entered.wait()
        task.cancel()  # watchdog fires mid-reconcile

        with pytest.raises(asyncio.CancelledError):
            await task

        assert booked.is_set(), "finalize must complete despite cancellation"

    @pytest.mark.asyncio
    async def test_finalize_exception_propagates(self):
        async def _finalize():
            raise ValueError("exchange rejected")

        with pytest.raises(ValueError, match="exchange rejected"):
            await run_order_finalize(_finalize(), label="test")

    @pytest.mark.asyncio
    async def test_cancel_with_failing_finalize_still_raises_cancelled(self):
        """If the finalize itself fails after we were cancelled, the caller
        must still see CancelledError (the failure is logged, not raised)."""
        entered = asyncio.Event()

        async def _finalize():
            entered.set()
            await asyncio.sleep(0.05)
            raise RuntimeError("commit failed")

        async def _caller():
            return await run_order_finalize(_finalize(), label="test")

        task = asyncio.create_task(_caller())
        await entered.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task


class TestPairDeadline:
    def test_no_context_means_no_budget_pressure(self):
        token = pair_deadline_ctx.set(None)
        try:
            assert remaining_pair_budget() is None
            assert buy_budget_exhausted() is False
        finally:
            pair_deadline_ctx.reset(token)

    @pytest.mark.asyncio
    async def test_fresh_deadline_not_exhausted(self):
        loop = asyncio.get_running_loop()
        token = pair_deadline_ctx.set(loop.time() + ORDER_FINALIZE_RESERVE_SECONDS + 60)
        try:
            remaining = remaining_pair_budget()
            assert remaining is not None and remaining > ORDER_FINALIZE_RESERVE_SECONDS
            assert buy_budget_exhausted() is False
        finally:
            pair_deadline_ctx.reset(token)

    @pytest.mark.asyncio
    async def test_expired_deadline_is_exhausted(self):
        loop = asyncio.get_running_loop()
        token = pair_deadline_ctx.set(loop.time() + 1.0)  # < reserve
        try:
            assert buy_budget_exhausted() is True
        finally:
            pair_deadline_ctx.reset(token)
