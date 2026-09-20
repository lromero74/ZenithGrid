"""Tests for app.trading_engine.cancel_safe.

Covers:
- Happy path — run_order_finalize returns the coroutine result untouched
- Cancellation — a cancel landing mid-finalize lets the finalize COMPLETE,
  then still propagates CancelledError to the caller (the orphan-order fix)
- Failure — a real exception from the finalize propagates un-swallowed
- Cancel + finalize failure — raises OrderFinalizeFailedDuringCancellation
  (still an asyncio.CancelledError) instead of silently discarding the real
  failure. Regression: a position's initial buy failing this way (e.g.
  Coinbase's "Orderbook is in limit only mode" rejection) used to surface
  as a bare CancelledError, and the caller's "was this definitely a
  failure?" check (submission_started) always said "unknown, don't touch
  the position" — leaving a $0/0-coin position open forever with no error
  recorded. Confirmed live on fedora.local: position #3942, stuck 17+ hours.
- Deadline helpers — no context / fresh deadline / expired deadline
"""

import asyncio

import pytest

from app.trading_engine.cancel_safe import (
    ORDER_FINALIZE_RESERVE_SECONDS,
    OrderFinalizeFailedDuringCancellation,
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
    async def test_cancel_with_failing_finalize_raises_distinguishable_cancelled_error(self):
        """If the finalize itself fails after we were cancelled, the caller
        must still see a CancelledError (so every existing `except
        asyncio.CancelledError` handler up the stack keeps working) — but
        it must be the OrderFinalizeFailedDuringCancellation subtype,
        carrying the real failure, so a caller that needs to know "did this
        definitely fail?" doesn't have to guess."""
        entered = asyncio.Event()
        original = RuntimeError("commit failed")

        async def _finalize():
            entered.set()
            await asyncio.sleep(0.05)
            raise original

        async def _caller():
            return await run_order_finalize(_finalize(), label="test")

        task = asyncio.create_task(_caller())
        await entered.wait()
        task.cancel()

        with pytest.raises(OrderFinalizeFailedDuringCancellation) as exc_info:
            await task

        assert isinstance(exc_info.value, asyncio.CancelledError)
        assert exc_info.value.original_exception is original
        assert exc_info.value.label == "test"
        assert exc_info.value.__cause__ is original

    @pytest.mark.asyncio
    async def test_cancel_with_task_already_failed_raises_distinguishable_cancelled_error(self):
        """Edge case: the shielded task already completed with an exception
        by the time shield's CancelledError reaches the awaiter (a narrow
        asyncio scheduling race) — same distinguishable-failure treatment
        applies, exercising the function's other "already done" branch."""
        from unittest.mock import MagicMock, patch

        original = ValueError("already failed")
        fake_task = MagicMock()
        fake_task.cancelled.return_value = False
        fake_task.done.return_value = True
        fake_task.exception.return_value = original

        async def _fake_shield(_task):
            raise asyncio.CancelledError()

        # ensure_future is mocked to ignore this and return fake_task, so a
        # real coroutine here would just trigger a "never awaited" warning.
        unused_coro_placeholder = object()

        with (
            patch("app.trading_engine.cancel_safe.asyncio.ensure_future", return_value=fake_task),
            patch("app.trading_engine.cancel_safe.asyncio.shield", side_effect=_fake_shield),
        ):
            with pytest.raises(OrderFinalizeFailedDuringCancellation) as exc_info:
                await run_order_finalize(unused_coro_placeholder, label="race-test")

        assert exc_info.value.original_exception is original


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
