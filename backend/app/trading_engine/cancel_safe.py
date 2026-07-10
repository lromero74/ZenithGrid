"""Cancellation-safe order finalize + pair time-budget helpers.

The trading monitor guards hung work with ``asyncio.wait_for`` watchdogs
(pair task 120s, budgeted bot task). ``wait_for`` cancels the guarded task at
an arbitrary await point — and the longest await stretch in a pair task sits
BETWEEN a live exchange order being placed and its trade record being
committed (fill reconciliation retries). A cancellation landing there would
orphan a live order with no DB record.

Two complementary mechanisms:

1. ``run_order_finalize(coro)`` — run the submit→reconcile→record→commit span
   to completion even if the enclosing task is cancelled, then re-raise the
   cancellation. This works because ``wait_for`` cancels the task and then
   AWAITS it: an except-CancelledError handler may keep awaiting, and the DB
   session opened by the enclosing ``async with`` is still alive while the
   handler runs. Only a second cancellation (process shutdown) can interrupt
   the finalize; the shutdown manager's in-flight tracking covers that window.

2. ``pair_deadline_ctx`` + ``buy_budget_exhausted()`` — the pair watchdog's
   deadline is published task-locally (same pattern as ``_ctx_exchange``);
   BUY paths check it before deploying capital and defer the entry when too
   little budget remains to finalize safely. Sells (risk-management exits)
   never defer.

A cancellation landing INSIDE the exchange HTTP call itself (order may or may
not exist, unknowable here) remains MissingOrderDetector's job.
"""

import asyncio
import contextvars
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# Worst-case seconds for reconcile retries + trade record + commit. A buy is
# deferred when less than this remains in the pair budget. 0 disables deferral.
ORDER_FINALIZE_RESERVE_SECONDS = 45

# Absolute loop-time deadline of the current pair task (None = no watchdog).
pair_deadline_ctx: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar(
    "pair_deadline", default=None,
)


def remaining_pair_budget() -> Optional[float]:
    """Seconds left before the pair watchdog fires; None when no deadline is set."""
    deadline = pair_deadline_ctx.get()
    if deadline is None:
        return None
    return deadline - asyncio.get_running_loop().time()


def buy_budget_exhausted() -> bool:
    """True when too little pair budget remains to safely finalize a new buy."""
    remaining = remaining_pair_budget()
    return remaining is not None and remaining < ORDER_FINALIZE_RESERVE_SECONDS


async def run_order_finalize(coro, *, label: str):
    """Run an order-finalize coroutine to completion despite cancellation.

    Returns the coroutine's result; propagates its exceptions unchanged. If
    the caller is cancelled mid-finalize, the finalize still runs to
    completion (its failure, if any, is logged — the order booking was
    best-effort at that point) and the CancelledError is then re-raised.
    """
    task = asyncio.ensure_future(coro)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if not task.cancelled() and not task.done():
            logger.warning(
                "Cancelled during order finalize (%s) — completing booking before propagating",
                label,
            )
            try:
                await task
            except Exception:
                logger.error(
                    "Order finalize (%s) failed after cancellation", label, exc_info=True,
                )
        elif task.done() and not task.cancelled() and task.exception() is not None:
            logger.error(
                "Order finalize (%s) failed before cancellation: %s",
                label, task.exception(),
            )
        raise
