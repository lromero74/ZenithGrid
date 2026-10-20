import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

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
from app.trading_engine.cancel_safe import OrderFinalizeFailedDuringCancellation
from app.trading_engine.signal_processor.buy_decision import _execute_buy_trade
from app.trading_engine.trade_context import TradeContext


@pytest.fixture(autouse=True)
def _stub_restricted_pair_guard():
    """These tests pin entry-authorization ordering, not the pair guard.

    Stub the venue lookup + catalog check so they never touch the database
    (the AsyncMock db would leak unawaited coroutines from the real result
    chain) or the live product catalog. Guard behavior is pinned by the
    restricted-pair suites with real sessions.
    """
    with (
        patch(
            "app.trading_engine.signal_processor.buy_decision.venue_for_bot",
            new_callable=AsyncMock,
            return_value="coinbase",
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision.check_pair_tradable",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        yield


@pytest.fixture(autouse=True)
async def _clear_minimums_cache():
    """get_product_minimums memoizes per product for an hour: clear BTC-USD
    so each test sees its own exchange fake, not a cached dict."""
    await api_cache.delete("product_minimums_BTC-USD")
    yield
    await api_cache.delete("product_minimums_BTC-USD")


def _session(authorizer=None):
    decision = ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order")
    request = EntryAuthorizationRequest(
        decision=decision,
        engine=OwnershipEngine.REST,
        decision_token=decision.stable_order_identity,
        attempt_token="attempt-1",
    )
    authorizer = authorizer or AsyncMock()
    authorizer.authorize.return_value = EntryAuthorizationOutcome.ACQUIRED
    authorizer.renew.return_value = EntryAttemptRenewOutcome.RENEWED
    authorizer.complete.return_value = EntryAttemptCompleteOutcome.COMPLETED
    authorizer.release.return_value = EntryAttemptReleaseOutcome.RELEASED
    return EntryAuthorizationSession(authorizer, request, renewal_interval_seconds=0.01)


def _context(session):
    db = AsyncMock()
    exchange = AsyncMock()
    # get_product must return a real dict: production get_product_minimums
    # calls product.get(...) synchronously. A bare AsyncMock returns an
    # AsyncMock product whose .get() creates un-awaited coroutines that leak
    # into later tests under -W error (see T-test-isolation-unraisable).
    exchange.get_product.return_value = {
        "quote_min_size": "1.00",
        "base_min_size": "0.00000001",
        "quote_currency_id": "USD",
        "base_currency_id": "BTC",
        "quote_increment": "0.01",
        "base_increment": "0.00000001",
    }
    exchange.get_btc_usd_price.return_value = 50_000.0
    bot = MagicMock(
        id=41,
        user_id=7,
        account_id=10,
        market_type="spot",
        strategy_config={"base_execution_type": "market", "slippage_guard": False},
    )
    return TradeContext(
        db=db,
        exchange=exchange,
        trading_client=AsyncMock(),
        bot=bot,
        product_id="BTC-USD",
        current_price=60_000.0,
        strategy=AsyncMock(),
        entry_authorization=session,
    )


@pytest.mark.asyncio
async def test_new_entry_authorizes_after_preflights_before_position_and_completes_after_booking():
    calls = []
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)
    position = MagicMock(id=99)
    trade = MagicMock(id=5, order_id="order-5")

    async def _step(name, result):
        calls.append(name)
        return result

    async def _authorize(_request):
        return await _step("authorize", EntryAuthorizationOutcome.ACQUIRED)

    async def _renew(_request):
        return await _step("renew", EntryAttemptRenewOutcome.RENEWED)

    async def _complete(_request):
        return await _step("complete", EntryAttemptCompleteOutcome.COMPLETED)

    async def _minimum(*_args):
        return await _step("minimum", None)

    async def _balance(*_args):
        return await _step("balance", None)

    async def _position(*_args):
        return await _step("position", position)

    async def _dispatch(*_args, **_kwargs):
        await session.begin_submission()
        result = await _step("dispatch", (trade, position, None))
        await session.finish_booked()
        return result

    authorizer.authorize.side_effect = _authorize
    authorizer.renew.side_effect = _renew
    authorizer.complete.side_effect = _complete
    with (
        patch(
            "app.trading_engine.signal_processor.buy_decision._prevalidate_buy_order",
            side_effect=_minimum,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._verify_buy_balance_toctou",
            side_effect=_balance,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            side_effect=_position,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            side_effect=_dispatch,
        ) as dispatch,
        patch(
            "app.trading_engine.signal_processor.buy_decision._record_signal",
            new_callable=AsyncMock,
        ),
    ):
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "buy"
    assert calls == [
        "minimum", "balance", "authorize", "position", "renew", "dispatch", "complete",
    ]
    assert dispatch.await_args.kwargs["entry_authorization"] is session


@pytest.mark.parametrize(
    "outcome",
    [
        EntryAuthorizationOutcome.BUSY,
        EntryAuthorizationOutcome.NOT_OWNER,
        EntryAuthorizationOutcome.COMPLETED,
    ],
)
@pytest.mark.asyncio
async def test_denied_entry_authorization_never_creates_position_or_submits(outcome):
    authorizer = AsyncMock()
    session = _session(authorizer)
    authorizer.authorize.return_value = outcome
    ctx = _context(session)

    with (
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
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
        ) as create_position,
        patch(
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            new_callable=AsyncMock,
        ) as dispatch,
    ):
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "hold"
    assert result.get("retryable", False) is (outcome is EntryAuthorizationOutcome.BUSY)
    create_position.assert_not_awaited()
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_limit_entry_completes_authorization_after_pending_order_is_booked():
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)
    position = MagicMock(id=99)

    async def _dispatch(*_args, **_kwargs):
        await session.begin_submission()
        await session.finish_booked()
        return None, position, None

    with (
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
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
            return_value=position,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            side_effect=_dispatch,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._record_signal",
            new_callable=AsyncMock,
        ),
    ):
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "buy"
    assert result["trade"] is None
    authorizer.complete.assert_awaited_once_with(session.request)


@pytest.mark.asyncio
async def test_position_creation_failure_releases_authorization_before_exchange_submission():
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)

    with (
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
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
            side_effect=RuntimeError("database unavailable"),
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            new_callable=AsyncMock,
        ) as dispatch,
    ):
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "none"
    assert result["retryable"] is True
    authorizer.release.assert_awaited_once_with(session.request)
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_ambiguous_dispatch_failure_keeps_authorization_for_stable_retry():
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)
    position = MagicMock(id=99)

    async def _dispatch(*_args, **_kwargs):
        await session.begin_submission()
        raise TimeoutError("response lost")

    with (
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
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
            return_value=position,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            side_effect=_dispatch,
        ),
    ):
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "none"
    assert result["retryable"] is True
    authorizer.release.assert_not_awaited()
    authorizer.complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_completion_failure_after_durable_booking_does_not_fail_position():
    authorizer = AsyncMock()
    session = _session(authorizer)
    authorizer.complete.side_effect = RuntimeError("redis unavailable")
    ctx = _context(session)
    position = MagicMock(id=99, status="open")
    trade = MagicMock(id=5, order_id="order-5")

    async def _dispatch(*_args, **_kwargs):
        await session.begin_submission()
        await session.finish_booked()
        return trade, position, None

    with (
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
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
            return_value=position,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            side_effect=_dispatch,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._record_signal",
            new_callable=AsyncMock,
        ),
    ):
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "buy"
    assert position.status == "open"
    authorizer.release.assert_not_awaited()


@pytest.mark.asyncio
async def test_slippage_block_happens_before_authorization_and_position_creation():
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)
    ctx.bot.strategy_config = {"base_execution_type": "market", "slippage_guard": True}

    with (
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
            "app.trading_engine.signal_processor.buy_decision.check_buy_slippage",
            new_callable=AsyncMock,
            return_value=(False, "spread too wide"),
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
        ) as create_position,
    ):
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "hold"
    authorizer.authorize.assert_not_awaited()
    create_position.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_after_submission_never_releases_or_completes_attempt():
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)
    position = MagicMock(id=99)
    submitted = asyncio.Event()
    finish = asyncio.Event()

    async def _dispatch(*_args, **_kwargs):
        await session.begin_submission()
        submitted.set()
        await finish.wait()

    with (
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
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
            return_value=position,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            side_effect=_dispatch,
        ),
    ):
        task = asyncio.create_task(_execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        ))
        await submitted.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    authorizer.release.assert_not_awaited()
    authorizer.complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_after_submission_with_definite_failure_fails_position():
    """Regression: position #3942 on fedora.local sat open with $0 spent /
    0 coins for 17+ hours because a cancellation landing after submission
    started was ALWAYS treated as "fate unknown, don't touch the position"
    — even when the finalize had, in fact, definitively failed (Coinbase's
    "Orderbook is in limit only mode" rejection). OrderFinalizeFailedDuringCancellation
    (still an asyncio.CancelledError) lets this be distinguished from the
    genuinely-unknown-fate case in the sibling test above, which must keep
    behaving as before (no position mutation)."""
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)
    position = MagicMock(id=3942, status="open")
    submitted = asyncio.Event()
    rejection = ValueError("Orderbook is in limit only mode - please use limit order type")

    async def _dispatch(*_args, **_kwargs):
        await session.begin_submission()
        submitted.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise OrderFinalizeFailedDuringCancellation("market buy XSGD-USDC", rejection) from None

    with (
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
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
            return_value=position,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            side_effect=_dispatch,
        ),
    ):
        task = asyncio.create_task(_execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        ))
        await submitted.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert position.status == "failed"
    assert position.closed_at is not None
    assert "limit only mode" in position.last_error_message.lower()
    ctx.db.commit.assert_awaited()
    # Submission had started — we still don't own releasing/completing the
    # Redis-side attempt state cleanly; it expires via the authorizer's TTL.
    authorizer.release.assert_not_awaited()
    authorizer.complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_before_submission_fails_created_position_before_release():
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)
    position = MagicMock(id=99, status="open")
    dispatch_started = asyncio.Event()

    async def _dispatch(*_args, **_kwargs):
        dispatch_started.set()
        await asyncio.Event().wait()

    with (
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
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
            return_value=position,
        ),
        patch(
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            side_effect=_dispatch,
        ),
    ):
        task = asyncio.create_task(_execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        ))
        await dispatch_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert position.status == "failed"
    assert position.closed_at is not None
    assert "cancelled before submission" in position.last_error_message.lower()
    ctx.db.commit.assert_awaited()
    authorizer.release.assert_awaited_once_with(session.request)


@pytest.mark.asyncio
async def test_existing_position_dca_never_uses_entry_authorization():
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)
    position = MagicMock(id=99)
    trade = MagicMock(id=5, order_id="order-5")

    with (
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
            "app.trading_engine.signal_processor.buy_decision._dispatch_buy_order",
            new_callable=AsyncMock,
            return_value=(trade, position, None),
        ) as dispatch,
        patch(
            "app.trading_engine.signal_processor.buy_decision._record_signal",
            new_callable=AsyncMock,
        ),
    ):
        result = await _execute_buy_trade(
            ctx, position, 25.0, 100.0, {"direction": "long"}, 100.0, "DCA matched",
        )

    assert result["action"] == "buy"
    authorizer.authorize.assert_not_awaited()
    assert dispatch.await_args.kwargs["entry_authorization"] is None


@pytest.mark.parametrize(
    ("account_id", "category_user_id"),
    [(11, 7), (12, 8)],
)
@pytest.mark.asyncio
async def test_entry_authorization_cannot_cross_account_or_category_owner(
    account_id,
    category_user_id,
):
    authorizer = AsyncMock()
    session = _session(authorizer)
    ctx = _context(session)
    ctx.bot.account_id = account_id
    ctx.bot.user_id = category_user_id

    with (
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
            "app.trading_engine.signal_processor.buy_decision._create_position_for_buy",
            new_callable=AsyncMock,
        ) as create_position,
    ):
        result = await _execute_buy_trade(
            ctx, None, 25.0, 100.0, {"direction": "long"}, 100.0, "entry matched",
        )

    assert result["action"] == "hold"
    authorizer.authorize.assert_not_awaited()
    create_position.assert_not_awaited()
