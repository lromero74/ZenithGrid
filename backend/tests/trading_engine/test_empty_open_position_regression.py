"""Regression: position #5056 (bot 41, XSGD-USDC) sat ``status=open`` with
$0 spent / 0 coins and zero trades after its MARKET base-order buy failed
with an httpx 400 — even though ``_submit_buy_market_order`` recorded the
error and ``_execute_buy_trade``'s ``except Exception`` handler should have
marked the new position failed via ``_fail_new_position``.

Uses a REAL SQLite session and the REAL position-create → dispatch →
``execute_buy`` path (only the exchange HTTP call and the two read-only
preflight checks are stubbed) so session/transaction behavior matches prod.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy import select

from app.cache import api_cache
from app.market_stream.entry_authorizer import (
    EntryAttemptCompleteOutcome,
    EntryAttemptReleaseOutcome,
    EntryAttemptRenewOutcome,
    EntryAuthorizationOutcome,
    EntryAuthorizationRequest,
    EntryAuthorizationSession,
)
from app.market_stream.execution_fence import ExecutionDecision
from app.market_stream.route_ownership import OwnershipEngine
from app.models import OrderHistory, Position
from app.trading_engine.signal_processor.buy_decision import (
    _execute_buy_trade,
    _fail_new_position,
)
from app.trading_engine.trade_context import TradeContext


def _bot():
    return MagicMock(
        id=41,
        user_id=7,
        account_id=10,
        market_type="spot",
        strategy_config={"base_execution_type": "market"},
    )


def _exchange():
    exchange = AsyncMock()
    exchange.get_btc_usd_price.return_value = 1.0
    exchange.is_paper_trading = MagicMock(return_value=True)
    # get_product must return a real dict: production get_product_minimums
    # calls product.get(...) synchronously. A bare AsyncMock returns an
    # AsyncMock product whose .get() creates un-awaited coroutines that leak
    # into later tests under -W error (see T-test-isolation-unraisable).
    exchange.get_product.return_value = {
        "quote_min_size": "1.00",
        "base_min_size": "0.00000001",
        "quote_currency_id": "USDC",
        "base_currency_id": "XSGD",
        "quote_increment": "0.01",
        "base_increment": "0.00000001",
    }
    return exchange


def _buy_400():
    request = httpx.Request(
        "POST", "https://api.exchange.coinbase.com/api/v3/brokerage/orders"
    )
    response = httpx.Response(
        400, request=request, text='{"message": "Bad request"}'
    )
    return httpx.HTTPStatusError("400 Bad Request", request=request, response=response)


def _trading_client(exc):
    trading_client = AsyncMock()
    trading_client.buy.side_effect = exc
    return trading_client


def _stream_session(authorizer):
    decision = ExecutionDecision(10, 41, 7, "XSGD-USDC", "ONE_MINUTE", 1_784_067_000, "base_order")
    request = EntryAuthorizationRequest(
        decision=decision,
        engine=OwnershipEngine.REST,
        decision_token=decision.stable_order_identity,
        attempt_token="attempt-5056",
    )
    authorizer.authorize.return_value = EntryAuthorizationOutcome.ACQUIRED
    authorizer.renew.return_value = EntryAttemptRenewOutcome.RENEWED
    authorizer.complete.return_value = EntryAttemptCompleteOutcome.COMPLETED
    authorizer.release.return_value = EntryAttemptReleaseOutcome.RELEASED
    return EntryAuthorizationSession(authorizer, request, renewal_interval_seconds=0.01)


def _ctx(db, bot, exchange, trading_client, entry_authorization=None):
    return TradeContext(
        db=db,
        exchange=exchange,
        trading_client=trading_client,
        bot=bot,
        product_id="XSGD-USDC",
        current_price=1.0,
        strategy=AsyncMock(),
        entry_authorization=entry_authorization,
    )


def _preflight_patches():
    return (
        # Clean catalog: these tests exercise the submit-failure path, so the
        # restricted-pair guard must not hold (the live catalog really does
        # list XSGD-USDC as limit-only while this regression is being fixed).
        patch(
            "app.trading_engine.restricted_pairs.list_products",
            new_callable=AsyncMock,
            return_value=[],
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._prevalidate_buy_order",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._verify_buy_balance_toctou",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.trading_engine.buy_executor.validate_order_size",
            new_callable=AsyncMock,
            return_value=(True, ""),
        ),
    )


@pytest.fixture(autouse=True)
async def _clear_minimums_cache():
    """get_product_minimums memoizes per product for an hour: clear XSGD-USDC
    so each test sees its own exchange fake, not a cached dict."""
    await api_cache.delete("product_minimums_XSGD-USDC")
    yield
    await api_cache.delete("product_minimums_XSGD-USDC")


async def _assert_single_failed_empty_position(db_session):
    db_session.expire_all()
    positions = (
        (await db_session.execute(select(Position).where(Position.bot_id == 41)))
        .scalars()
        .all()
    )
    assert len(positions) == 1
    position = positions[0]
    assert position.total_quote_spent == 0
    assert position.total_base_acquired == 0
    assert position.status == "failed"
    assert position.last_error_message
    assert position.closed_at is not None
    return position


@pytest.mark.asyncio
async def test_direct_market_buy_failure_marks_new_position_failed(db_session):
    """Direct (non-cancellation) base-order failure on the plain REST path
    must not orphan an open, empty position: status → failed, error recorded,
    no trades, totals zero.
    """
    ctx = _ctx(db_session, _bot(), _exchange(), _trading_client(_buy_400()))
    pre1, pre2, pre3, pre4 = _preflight_patches()
    with pre1, pre2, pre3, pre4:
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "none"
    await _assert_single_failed_empty_position(db_session)

    history = (
        (await db_session.execute(select(OrderHistory).where(OrderHistory.bot_id == 41)))
        .scalars()
        .all()
    )
    assert len(history) == 1
    assert history[0].status == "failed"


@pytest.mark.asyncio
async def test_direct_market_buy_failure_stream_path_marks_new_position_failed(db_session):
    """Same direct failure through the stream entry-authorization path (bot 41
    / XSGD-USDC, like prod position #5056): the fail-marking must still land.
    """
    authorizer = AsyncMock()
    session = _stream_session(authorizer)
    ctx = _ctx(db_session, _bot(), _exchange(), _trading_client(_buy_400()), session)
    pre1, pre2, pre3, pre4 = _preflight_patches()
    with pre1, pre2, pre3, pre4:
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "none"
    await _assert_single_failed_empty_position(db_session)


@pytest.mark.asyncio
async def test_cleanup_failure_must_not_skip_fail_marking(db_session):
    """Candidate (c): an exception from the handler's own cleanup
    (``stop_renewal``) currently aborts the ``except Exception`` handler
    before ``_fail_new_position`` runs — leaving exactly #5056's footprint
    (error committed by the executor, status stuck open). Cleanup must never
    veto fail-marking.
    """
    authorizer = AsyncMock()
    session = _stream_session(authorizer)
    session.stop_renewal = AsyncMock(side_effect=RuntimeError("renewal state corrupted"))
    ctx = _ctx(db_session, _bot(), _exchange(), _trading_client(_buy_400()), session)
    pre1, pre2, pre3, pre4 = _preflight_patches()
    with pre1, pre2, pre3, pre4:
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "none"
    await _assert_single_failed_empty_position(db_session)


@pytest.mark.asyncio
async def test_fail_commit_failure_retries_instead_of_orphaning():
    """Candidate (a): if the fail-marking commit itself fails (doomed
    transaction / transient connection loss right after the executor's error
    commit), the position must still end up failed — not raise and orphan.
    """
    db = AsyncMock()
    db.commit.side_effect = [RuntimeError("connection lost"), None]
    db.add = MagicMock()  # sync on a real AsyncSession; AsyncMock would fake it async
    position = MagicMock(id=5056, status="open")

    await _fail_new_position(db, position, "Initial buy failed: 400 Bad Request")

    assert position.status == "failed"
    assert position.closed_at is not None
    assert db.commit.await_count == 2


@pytest.mark.asyncio
async def test_cancellation_during_fail_commit_still_lands_marking(db_session):
    """A pair-watchdog cancellation landing while the handler is committing
    the fail-marking must not lose it: the commit is shielded (task still
    dies cancelled), so no open+empty row survives.
    """
    ctx = _ctx(db_session, _bot(), _exchange(), _trading_client(_buy_400()))
    real_commit = db_session.commit
    calls = 0
    entered = asyncio.Event()
    allow = asyncio.Event()
    committed = asyncio.Event()

    async def _slow_second_commit():
        nonlocal calls
        calls += 1
        if calls == 2:
            entered.set()
            await allow.wait()
            try:
                out = await real_commit()
            finally:
                committed.set()
            return out
        return await real_commit()

    db_session.commit = _slow_second_commit
    task = None
    try:
        pre1, pre2, pre3, pre4 = _preflight_patches()
        with pre1, pre2, pre3, pre4:
            task = asyncio.create_task(
                _execute_buy_trade(
                    ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=10)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        allow.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    # The task died cancelled, but the shielded inner commit keeps running in
    # the background: wait for it to finish (no expire_all before then — that
    # would discard its unflushed marking).
    await asyncio.wait_for(committed.wait(), timeout=10)
    await _assert_single_failed_empty_position(db_session)
