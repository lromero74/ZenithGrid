from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.exchange_clients.paper_trading_client import PaperTradingClient
from app.market_stream.entry_authorizer import (
    EntryAuthorizationOutcome,
    FinalEntryAuthorizer,
)
from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.models import (
    AsOfCandleSeries,
    AsOfCandleSnapshot,
    ClosedCandle,
    ProductStreamState,
)
from app.market_stream.route_ownership import RouteOwnershipScope, RouteOwnershipStore, StreamOwnershipLease
from app.market_stream.route_ownership_controller import (
    StreamRouteFence,
    StreamRouteOwnershipController,
)
from app.market_stream.shadow_evaluator import (
    ShadowStrategyEvaluator,
    StreamEvaluationContext,
    StreamSnapshotAnalysis,
)
from app.market_stream.stream_position_phase_handler import StreamPositionPhaseHandler
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex
from app.models import Account, Bot, Position, Trade, User
from app.utils.timeutil import utcnow


def _work(*, bot_id=41, account_id=10, category_user_id=7, strategy_type="indicator_based", phase=None):
    candles = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=start,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100.5"),
            volume=Decimal("10"),
            trade_count=2,
        )
        for start in (60, 120, 180)
    )
    snapshot = AsOfCandleSnapshot(
        product_id="BTC-USD",
        as_of_end=240,
        series=(AsOfCandleSeries(
            "ONE_MINUTE", 3, ProductStreamState.HEALTHY, candles,
        ),),
        blocked_reasons=(),
    )
    subscription = BotStreamSubscription(
        bot_id=bot_id,
        category_user_id=category_user_id,
        account_id=account_id,
        strategy_type=strategy_type,
        requirements=(("BTC-USD", "ONE_MINUTE", 3),),
        open_position_product_ids=("BTC-USD",),
        new_entry_supported=True,
        position_phases_supported=(phase,) if phase else (),
    )
    return ShadowEvaluationWork(subscription, "ONE_MINUTE", 180, snapshot)


def _fence(phase="take_profit"):
    return StreamRouteFence(
        scope=RouteOwnershipScope(10, 41, 7, "BTC-USD", "ONE_MINUTE", phase),
        epoch=2,
        subscription_fingerprint="a" * 64,
        leader_generation="leader-1",
        transition_token="transition-1",
        lease_token="lease-1",
    )


def _analysis(*, safety_order=False, take_profit=False):
    candles = [{"start": 60}, {"start": 120}, {"start": 180, "close": 100.5}]
    signal = {
        "base_order_signal": False,
        "safety_order_signal": safety_order,
        "take_profit_signal": take_profit,
        "indicators": {"ONE_MINUTE_RSI": 20},
    }
    return StreamSnapshotAnalysis(
        strategy=MagicMock(),
        config={},
        candles=candles,
        candles_by_timeframe={"ONE_MINUTE": candles},
        current_price=100.5,
        signal=signal,
        comparison_fingerprints=None,
    )


def _handler(*, phase="take_profit", fence=None, context=None, analysis=None, engine_result=None):
    @asynccontextmanager
    async def session_factory():
        db = AsyncMock()
        db.commit = AsyncMock()
        db.rollback = AsyncMock()
        yield db

    bot = SimpleNamespace(
        id=41,
        account_id=10,
        user_id=7,
        strategy_config={
            "stream_safety_orders_enabled": phase == "safety_order",
            "stream_take_profit_enabled": phase == "take_profit",
        },
        strategy_type="indicator_based",
    )
    position = SimpleNamespace(id=1, direction="long", trades=[], status="open")
    evaluator = MagicMock()
    evaluator.session_factory = session_factory
    evaluator.prepare_current = AsyncMock(
        return_value=context or StreamEvaluationContext(bot, position, None, (position,), 1),
    )
    evaluator.analyze_snapshot = AsyncMock(return_value=analysis or _analysis())
    evaluator.suppressed = MagicMock(side_effect=ShadowStrategyEvaluator.suppressed)
    evaluator.result_from_analysis = MagicMock(side_effect=ShadowStrategyEvaluator.result_from_analysis)
    controller = MagicMock()
    controller.fence_for.return_value = fence
    authorizer = FinalEntryAuthorizer(AsyncMock())
    exchange = SimpleNamespace(supports_stable_order_identity=True)
    exchange_loader = AsyncMock(return_value=exchange)
    engine = MagicMock()
    engine.process_signal = AsyncMock(return_value=engine_result or {"action": "sell", "reason": "tp executed"})
    engine_factory = MagicMock(return_value=engine)
    handler = StreamPositionPhaseHandler(
        phase=phase,
        evaluator=evaluator,
        ownership_controller=controller,
        authorizer=authorizer,
        exchange_loader=exchange_loader,
        engine_factory=engine_factory,
    )
    return handler, evaluator, exchange_loader, engine_factory, engine


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["safety_order", "take_profit"])
async def test_handler_without_live_fence_never_loads_exchange_or_engine(phase):
    handler, evaluator, exchange_loader, engine_factory, _engine = _handler(phase=phase)

    result = await handler(_work(phase=phase))

    assert result.status == "suppressed"
    assert "live ownership fence" in result.reason
    evaluator.prepare_current.assert_not_awaited()
    exchange_loader.assert_not_awaited()
    engine_factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["safety_order", "take_profit"])
async def test_handler_suppresses_when_position_toggle_is_disabled(phase):
    bot = SimpleNamespace(
        id=41, account_id=10, user_id=7,
        strategy_config={"stream_safety_orders_enabled": False, "stream_take_profit_enabled": False},
        strategy_type="indicator_based",
    )
    position = SimpleNamespace(id=1, direction="long", trades=[], status="open")
    context = StreamEvaluationContext(bot, position, None, (position,), 1)
    handler, evaluator, exchange_loader, engine_factory, _engine = _handler(
        phase=phase, fence=_fence(phase), context=context,
    )

    result = await handler(_work(phase=phase))

    assert result.status == "suppressed"
    assert "stream phase" in result.reason and "not enabled" in result.reason
    evaluator.analyze_snapshot.assert_not_awaited()
    exchange_loader.assert_not_awaited()
    engine_factory.assert_not_called()


@pytest.mark.asyncio
async def test_take_profit_handler_commits_when_signal_fires():
    handler, evaluator, exchange_loader, engine_factory, engine = _handler(
        phase="take_profit", fence=_fence("take_profit"), analysis=_analysis(take_profit=True),
    )

    with patch.object(FinalEntryAuthorizer, "authorize", return_value=EntryAuthorizationOutcome.ACQUIRED):
        result = await handler(_work(phase="take_profit"))

    assert result.action == "sell"
    exchange_loader.assert_awaited_once()
    engine_factory.assert_called_once()
    kwargs = engine.process_signal.await_args.kwargs
    assert kwargs["position_override"] is not None
    assert kwargs["pre_analyzed_signal"]["take_profit_signal"] is True
    assert kwargs["entry_authorization"].request.decision.phase == "take_profit"


@pytest.mark.asyncio
async def test_safety_order_handler_commits_when_signal_fires():
    handler, evaluator, exchange_loader, engine_factory, engine = _handler(
        phase="safety_order", fence=_fence("safety_order"), analysis=_analysis(safety_order=True),
        engine_result={"action": "buy", "reason": "dca executed"},
    )

    with patch.object(FinalEntryAuthorizer, "authorize", return_value=EntryAuthorizationOutcome.ACQUIRED):
        result = await handler(_work(phase="safety_order"))

    assert result.action == "buy"
    kwargs = engine.process_signal.await_args.kwargs
    assert kwargs["pre_analyzed_signal"]["safety_order_signal"] is True
    assert kwargs["entry_authorization"].request.decision.phase == "safety_order"


@pytest.mark.asyncio
async def test_handler_rolls_back_when_no_phase_signal():
    handler, evaluator, exchange_loader, engine_factory, engine = _handler(
        phase="take_profit", fence=_fence("take_profit"), analysis=_analysis(take_profit=False),
    )

    result = await handler(_work(phase="take_profit"))

    assert result.status == "evaluated"
    assert result.action == "hold"
    engine.process_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_handler_suppresses_when_no_open_position():
    bot = SimpleNamespace(
        id=41, account_id=10, user_id=7,
        strategy_config={"stream_take_profit_enabled": True},
        strategy_type="indicator_based",
    )
    context = StreamEvaluationContext(bot, None, None, (), 0)
    handler, evaluator, exchange_loader, engine_factory, _engine = _handler(
        phase="take_profit", fence=_fence("take_profit"), context=context,
    )

    result = await handler(_work(phase="take_profit"))

    assert result.status == "suppressed"
    assert "no open position" in result.reason
    evaluator.analyze_snapshot.assert_not_awaited()
    exchange_loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_handler_suppresses_when_multiple_positions_for_product():
    pos1 = SimpleNamespace(id=1, direction="long", trades=[], status="open")
    pos2 = SimpleNamespace(id=2, direction="long", trades=[], status="open")
    bot = SimpleNamespace(
        id=41, account_id=10, user_id=7,
        strategy_config={"stream_take_profit_enabled": True},
        strategy_type="indicator_based",
    )
    context = StreamEvaluationContext(bot, pos1, None, (pos1, pos2), 2)
    handler, evaluator, exchange_loader, engine_factory, _engine = _handler(
        phase="take_profit", fence=_fence("take_profit"), context=context,
    )

    result = await handler(_work(phase="take_profit"))

    assert result.status == "suppressed"
    assert "multiple open positions" in result.reason
    evaluator.analyze_snapshot.assert_not_awaited()
    exchange_loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_handler_suppresses_when_claim_is_busy():
    handler, evaluator, exchange_loader, engine_factory, engine = _handler(
        phase="take_profit", fence=_fence("take_profit"), analysis=_analysis(take_profit=True),
    )
    with patch.object(FinalEntryAuthorizer, "authorize", return_value=EntryAuthorizationOutcome.BUSY):
        result = await handler(_work(phase="take_profit"))

    assert result.status == "suppressed"
    assert "busy" in result.reason
    engine.process_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_handler_commits_db_on_trade_and_rolls_back_on_hold():
    captured_db = None

    @asynccontextmanager
    async def session_factory():
        nonlocal captured_db
        db = AsyncMock()
        db.commit = AsyncMock()
        db.rollback = AsyncMock()
        captured_db = db
        yield db

    bot = SimpleNamespace(
        id=41, account_id=10, user_id=7,
        strategy_config={"stream_take_profit_enabled": True},
        strategy_type="indicator_based",
    )
    position = SimpleNamespace(id=1, direction="long", trades=[], status="open")
    context = StreamEvaluationContext(bot, position, None, (position,), 1)
    handler, evaluator, exchange_loader, engine_factory, engine = _handler(
        phase="take_profit", fence=_fence("take_profit"), context=context,
        analysis=_analysis(take_profit=True),
    )
    evaluator.session_factory = session_factory

    with patch.object(FinalEntryAuthorizer, "authorize", return_value=EntryAuthorizationOutcome.ACQUIRED):
        await handler(_work(phase="take_profit"))
    assert captured_db.commit.await_count == 1
    assert captured_db.rollback.await_count == 0

    engine.process_signal.return_value = {"action": "none", "reason": "no signal criteria met"}
    with patch.object(FinalEntryAuthorizer, "authorize", return_value=EntryAuthorizationOutcome.ACQUIRED):
        await handler(_work(phase="take_profit"))
    assert captured_db.rollback.await_count == 1
    assert captured_db.commit.await_count == 0


@pytest.mark.asyncio
async def test_real_db_paper_safety_phase_preempts_take_profit_phase_when_both_signal(
    db_session,
    real_market_stream_redis,
):
    owner = User(email="stream-paper-both-2026@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add(owner)
    await db_session.flush()

    account = Account(
        user_id=owner.id,
        name="Stream paper safety/tp",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=True,
        paper_balances='{"USD":1000.0,"BTC":0.0}',
    )
    db_session.add(account)
    await db_session.flush()

    bot = Bot(
        user_id=owner.id,
        account_id=account.id,
        name="Safety/TP paper bot",
        strategy_type="indicator_based",
        strategy_config={
            "stream_safety_orders_enabled": True,
            "stream_take_profit_enabled": True,
            "base_order_conditions": [{"type": "rsi", "value": 30}],
            "base_execution_type": "market",
        },
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()

    position = Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=owner.id,
        product_id="BTC-USD",
        status="open",
        direction="long",
    )
    trade = Trade(
        position=position,
        side="buy",
        quote_amount=100.0,
        base_amount=1.0,
        price=100.0,
        trade_type="initial",
    )
    db_session.add_all((position, trade))
    await db_session.commit()

    work = _work(bot_id=bot.id, account_id=account.id, category_user_id=owner.id, phase="safety_order")
    index = StreamSubscriptionIndex((work.subscription,))
    controller = StreamRouteOwnershipController(
        store=RouteOwnershipStore(real_market_stream_redis),
        lease=StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30),
        leader_generation="paper-leader",
        allowed_routes=((account.id, bot.id, owner.id),),
        token_factory=lambda: "phase-route-token",
    )
    await controller.activate_index(index)

    @asynccontextmanager
    async def session_factory():
        yield db_session

    strategy = MagicMock(
        analyze_signal=AsyncMock(return_value=_analysis(safety_order=True, take_profit=True).signal),
    )
    evaluator = ShadowStrategyEvaluator(
        session_factory=session_factory,
        available_products_loader=AsyncMock(return_value={"BTC-USD"}),
        category_filter=AsyncMock(side_effect=lambda _db, pairs, _allowed, _user_id: pairs),
        requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        phase_requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        stable_pair_predicate=lambda _pair: False,
        strategy_loader=MagicMock(return_value=strategy),
        rebalancer_gate_predicate=lambda _bot_id: False,
        rebalancer_overweight_predicate=lambda _bot_id: False,
    )

    real_client = MagicMock()
    real_client.get_current_price = AsyncMock(return_value=100.5)
    exchange = PaperTradingClient(account, real_client=real_client)
    exchange_loader = AsyncMock(return_value=exchange)

    safety_engine = MagicMock(
        process_signal=AsyncMock(return_value={"action": "buy", "reason": "safety fired"}),
    )
    take_profit_engine = MagicMock(
        process_signal=AsyncMock(return_value={"action": "sell", "reason": "tp should not fire"}),
    )
    safety_handler = StreamPositionPhaseHandler(
        phase="safety_order",
        evaluator=evaluator,
        ownership_controller=controller,
        authorizer=FinalEntryAuthorizer(real_market_stream_redis),
        exchange_loader=exchange_loader,
        engine_factory=MagicMock(return_value=safety_engine),
    )
    take_profit_handler = StreamPositionPhaseHandler(
        phase="take_profit",
        evaluator=evaluator,
        ownership_controller=controller,
        authorizer=FinalEntryAuthorizer(real_market_stream_redis),
        exchange_loader=exchange_loader,
        engine_factory=MagicMock(return_value=take_profit_engine),
    )

    async def execution_handler():
        result = await safety_handler(work)
        if result.action == "buy":
            return result
        phase_result = await take_profit_handler(work)
        return phase_result

    with patch.object(FinalEntryAuthorizer, "authorize", return_value=EntryAuthorizationOutcome.ACQUIRED):
        result = await execution_handler()

    assert result.action == "buy"
    exchange_loader.assert_awaited_once()
    safety_engine.process_signal.assert_awaited_once()
    take_profit_engine.process_signal.assert_not_awaited()
    await controller.stop()


@pytest.mark.asyncio
async def test_real_db_paper_take_profit_phase_executes_when_safety_is_inactive(
    db_session,
    real_market_stream_redis,
):
    owner = User(email="stream-paper-tp-2026@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add(owner)
    await db_session.flush()

    account = Account(
        user_id=owner.id,
        name="Stream paper tp only",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=True,
        paper_balances='{"USD":1000.0,"BTC":0.0}',
    )
    db_session.add(account)
    await db_session.flush()

    bot = Bot(
        user_id=owner.id,
        account_id=account.id,
        name="TP-only paper bot",
        strategy_type="indicator_based",
        strategy_config={
            "stream_safety_orders_enabled": True,
            "stream_take_profit_enabled": True,
            "base_order_conditions": [{"type": "rsi", "value": 30}],
            "base_execution_type": "market",
        },
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()

    position = Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=owner.id,
        product_id="BTC-USD",
        status="open",
        direction="long",
    )
    trade = Trade(
        position=position,
        side="buy",
        quote_amount=100.0,
        base_amount=1.0,
        price=100.0,
        trade_type="initial",
    )
    db_session.add_all((position, trade))
    await db_session.commit()

    work = _work(bot_id=bot.id, account_id=account.id, category_user_id=owner.id, phase="take_profit")
    index = StreamSubscriptionIndex((work.subscription,))
    controller = StreamRouteOwnershipController(
        store=RouteOwnershipStore(real_market_stream_redis),
        lease=StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30),
        leader_generation="paper-leader",
        allowed_routes=((account.id, bot.id, owner.id),),
        token_factory=lambda: "phase-route-token",
    )
    await controller.activate_index(index)

    @asynccontextmanager
    async def session_factory():
        yield db_session

    strategy = MagicMock(
        analyze_signal=AsyncMock(return_value=_analysis(safety_order=False, take_profit=True).signal),
    )
    evaluator = ShadowStrategyEvaluator(
        session_factory=session_factory,
        available_products_loader=AsyncMock(return_value={"BTC-USD"}),
        category_filter=AsyncMock(side_effect=lambda _db, pairs, _allowed, _user_id: pairs),
        requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        phase_requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        stable_pair_predicate=lambda _pair: False,
        strategy_loader=MagicMock(return_value=strategy),
        rebalancer_gate_predicate=lambda _bot_id: False,
        rebalancer_overweight_predicate=lambda _bot_id: False,
    )

    real_client = MagicMock()
    real_client.get_current_price = AsyncMock(return_value=100.5)
    exchange = PaperTradingClient(account, real_client=real_client)
    exchange_loader = AsyncMock(return_value=exchange)

    safety_engine = MagicMock(
        process_signal=AsyncMock(return_value={"action": "none", "reason": "safety inactive"}),
    )
    take_profit_engine = MagicMock(
        process_signal=AsyncMock(return_value={"action": "sell", "reason": "tp fired"}),
    )
    safety_handler = StreamPositionPhaseHandler(
        phase="safety_order",
        evaluator=evaluator,
        ownership_controller=controller,
        authorizer=FinalEntryAuthorizer(real_market_stream_redis),
        exchange_loader=exchange_loader,
        engine_factory=MagicMock(return_value=safety_engine),
    )
    take_profit_handler = StreamPositionPhaseHandler(
        phase="take_profit",
        evaluator=evaluator,
        ownership_controller=controller,
        authorizer=FinalEntryAuthorizer(real_market_stream_redis),
        exchange_loader=exchange_loader,
        engine_factory=MagicMock(return_value=take_profit_engine),
    )

    async def execution_handler():
        result = await safety_handler(work)
        if result.action in {"buy", "sell"}:
            return result
        phase_result = await take_profit_handler(work)
        return phase_result

    with patch.object(FinalEntryAuthorizer, "authorize", return_value=EntryAuthorizationOutcome.ACQUIRED):
        result = await execution_handler()

    assert result.action == "sell"
    exchange_loader.assert_awaited_once()
    safety_engine.process_signal.assert_not_awaited()
    take_profit_engine.process_signal.assert_awaited_once()
    await controller.stop()
