from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.exchange_clients.paper_trading_client import PaperTradingClient
from app.market_stream.entry_authorizer import FinalEntryAuthorizer
from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.models import (
    AsOfCandleSeries,
    AsOfCandleSnapshot,
    ClosedCandle,
    ProductStreamState,
)
from app.market_stream.route_ownership import RouteOwnershipScope, RouteOwnershipStore, StreamOwnershipLease
from app.market_stream.route_ownership_controller import StreamRouteFence, StreamRouteOwnershipController
from app.market_stream.shadow_evaluator import (
    ShadowStrategyEvaluator,
    StreamEvaluationContext,
    StreamSnapshotAnalysis,
)
from app.market_stream.stream_base_order_handler import StreamBaseOrderHandler
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex
from app.models import Account, Bot, Position, User
from app.utils.timeutil import utcnow
pytestmark = pytest.mark.usefixtures("offline_public_api")


def _work(*, bot_id=41, account_id=10, category_user_id=7, strategy_type="indicator_based"):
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
        open_position_product_ids=(),
        new_entry_supported=True,
    )
    return ShadowEvaluationWork(subscription, "ONE_MINUTE", 180, snapshot)


def _fence():
    return StreamRouteFence(
        scope=RouteOwnershipScope(10, 41, 7, "BTC-USD", "ONE_MINUTE", "base_order"),
        epoch=2,
        subscription_fingerprint="a" * 64,
        leader_generation="leader-1",
        transition_token="transition-1",
        lease_token="lease-1",
    )


def _analysis(*, base_order=True):
    candles = [{"start": 60}, {"start": 120}, {"start": 180, "close": 100.5}]
    signal = {
        "base_order_signal": base_order,
        "safety_order_signal": False,
        "take_profit_signal": False,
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


def _handler(*, fence=None, context=None, analysis=None, engine_result=None):
    @asynccontextmanager
    async def session_factory():
        yield AsyncMock()

    bot = SimpleNamespace(
        id=41,
        account_id=10,
        user_id=7,
        strategy_config={"base_order_conditions": [{"type": "rsi", "value": 30}]},
    )
    evaluator = MagicMock()
    evaluator.session_factory = session_factory
    evaluator.prepare_current = AsyncMock(return_value=context or StreamEvaluationContext(bot, None, None))
    evaluator.analyze_snapshot = AsyncMock(return_value=analysis or _analysis())
    evaluator.suppressed = MagicMock(side_effect=ShadowStrategyEvaluator.suppressed)
    evaluator.result_from_analysis = MagicMock(side_effect=ShadowStrategyEvaluator.result_from_analysis)
    controller = MagicMock()
    controller.fence_for.return_value = fence
    exchange = SimpleNamespace(supports_stable_order_identity=True)
    exchange_loader = AsyncMock(return_value=exchange)
    engine = MagicMock()
    engine.process_signal = AsyncMock(return_value=engine_result or {"action": "buy", "reason": "opened"})
    engine_factory = MagicMock(return_value=engine)
    handler = StreamBaseOrderHandler(
        evaluator=evaluator,
        ownership_controller=controller,
        authorizer=FinalEntryAuthorizer(AsyncMock()),
        exchange_loader=exchange_loader,
        engine_factory=engine_factory,
    )
    return handler, evaluator, exchange_loader, engine_factory, engine


@pytest.mark.asyncio
async def test_handler_without_live_exact_route_fence_never_loads_exchange_or_engine():
    handler, evaluator, exchange_loader, engine_factory, _engine = _handler()

    result = await handler(_work())

    assert result.status == "suppressed"
    assert "live ownership fence" in result.reason
    evaluator.prepare_current.assert_not_awaited()
    exchange_loader.assert_not_awaited()
    engine_factory.assert_not_called()


@pytest.mark.asyncio
async def test_handler_keeps_existing_position_dca_and_exit_on_rest():
    context = StreamEvaluationContext(SimpleNamespace(id=41, account_id=10, user_id=7), object(), None)
    handler, evaluator, exchange_loader, engine_factory, _engine = _handler(fence=_fence(), context=context)

    result = await handler(_work())

    assert result.status == "suppressed"
    assert "no simultaneous base deal is eligible" in result.reason
    evaluator.analyze_snapshot.assert_not_awaited()
    exchange_loader.assert_not_awaited()
    engine_factory.assert_not_called()


@pytest.mark.asyncio
async def test_handler_non_base_signal_commits_evaluation_without_executor():
    handler, _evaluator, exchange_loader, engine_factory, _engine = _handler(
        fence=_fence(), analysis=_analysis(base_order=False),
    )

    result = await handler(_work())

    assert result.status == "evaluated"
    assert result.action == "hold"
    assert result.indicators == {"ONE_MINUTE_RSI": 20}
    exchange_loader.assert_not_awaited()
    engine_factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("base_signal", [False, True])
@pytest.mark.parametrize("diagnostic_failure", [None, RuntimeError, TimeoutError])
async def test_live_base_evaluation_logs_conditions_before_signal_gate(base_signal, diagnostic_failure):
    analysis = _analysis(base_order=base_signal)
    details = [{"type": "rsi", "actual_value": 20, "result": base_signal}]
    analysis.signal["condition_details"] = {"base_order": details, "take_profit": [{"result": True}]}
    handler, _evaluator, _exchange, _factory, engine = _handler(fence=_fence(), analysis=analysis)
    with patch(
        "app.market_stream.stream_base_order_handler.log_indicator_evaluation", create=True,
        new_callable=AsyncMock,
    ) as log:
        if diagnostic_failure:
            log.side_effect = diagnostic_failure("diagnostic database unavailable")
        result = await handler(_work())
    log.assert_awaited_once()
    logged = log.await_args.kwargs
    assert (logged["account_id"], logged["bot_id"], logged["user_id"]) == (10, 41, 7)
    assert logged["phase"] == "base_order"
    assert logged["evaluation_engine"] == "stream"
    assert logged["candle_start"].isoformat() == "1970-01-01T00:03:00"
    assert logged["candle_close"].isoformat() == "1970-01-01T00:04:00"
    assert logged["evaluation_latency_ms"] >= 0
    assert logged["conditions_detail"] == details
    assert logged["conditions_met"] is base_signal
    assert result.status == "evaluated"
    assert engine.process_signal.await_count == int(base_signal)


@pytest.mark.asyncio
@pytest.mark.parametrize("account_id,user_id", [(11, 7), (12, 8)])
async def test_handler_scope_change_cannot_publish_indicator_log(account_id, user_id):
    foreign_bot = SimpleNamespace(id=41, account_id=account_id, user_id=user_id)
    context = StreamEvaluationContext(foreign_bot, None, None)
    handler, evaluator, _exchange, _factory, engine = _handler(fence=_fence(), context=context)
    with patch("app.market_stream.stream_base_order_handler.log_indicator_evaluation", new_callable=AsyncMock) as log:
        result = await handler(_work())
    assert result.status == "suppressed"
    evaluator.analyze_snapshot.assert_not_awaited()
    log.assert_not_awaited()
    engine.process_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_handler_without_base_conditions_delegates_unconditional_entry_to_engine():
    bot = SimpleNamespace(id=41, account_id=10, user_id=7, strategy_config={"base_order_conditions": []})
    context = StreamEvaluationContext(bot, None, None)
    handler, _evaluator, exchange_loader, engine_factory, engine = _handler(
        fence=_fence(), context=context, analysis=_analysis(base_order=False),
    )

    result = await handler(_work())

    assert result.action == "buy"
    exchange_loader.assert_awaited_once()
    engine_factory.assert_called_once()
    assert engine.process_signal.await_args.kwargs["pre_analyzed_signal"]["base_order_signal"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["hold", "none"])
async def test_handler_raises_for_retryable_or_ambiguous_execution(action):
    handler, _evaluator, _exchange_loader, _engine_factory, _engine = _handler(
        fence=_fence(),
        engine_result={"action": action, "reason": "temporary execution failure", "retryable": True},
    )

    with pytest.raises(RuntimeError, match="stream execution remains pending"):
        await handler(_work())


@pytest.mark.asyncio
async def test_handler_replay_reuses_stable_order_identity_after_ambiguous_submit():
    handler, _evaluator, _exchange_loader, _engine_factory, engine = _handler(fence=_fence())
    identities = []

    async def execute(*_args, **kwargs):
        identities.append(kwargs["entry_authorization"].stable_order_identity)
        if len(identities) == 1:
            return {"action": "none", "reason": "response lost", "retryable": True}
        return {"action": "buy", "reason": "reconciled"}

    engine.process_signal.side_effect = execute

    with pytest.raises(RuntimeError, match="stream execution remains pending"):
        await handler(_work())
    result = await handler(_work())

    assert result.action == "buy"
    assert len(identities) == 2
    assert identities[0] == identities[1]


@pytest.mark.asyncio
async def test_handler_opens_eligible_simultaneous_base_deal_without_taking_dca_or_exit():
    bot = SimpleNamespace(
        id=41,
        account_id=10,
        user_id=7,
        strategy_config={"max_simultaneous_same_pair": 2, "max_safety_orders": 0},
    )
    position = SimpleNamespace(direction="long", trades=[])
    context = StreamEvaluationContext(bot, None, None, (position,), 1)
    handler, _evaluator, _exchange_loader, _engine_factory, engine = _handler(
        fence=_fence(), context=context,
    )

    result = await handler(_work())

    assert result.action == "buy"
    assert engine.process_signal.await_args.kwargs["position_override"] is None


@pytest.mark.asyncio
async def test_handler_base_signal_uses_existing_executor_for_new_entry_only():
    handler, _evaluator, exchange_loader, engine_factory, engine = _handler(fence=_fence())

    result = await handler(_work())

    assert result.status == "evaluated"
    assert result.action == "buy"
    exchange_loader.assert_awaited_once()
    engine_factory.assert_called_once()
    kwargs = engine.process_signal.await_args.kwargs
    assert kwargs["position_override"] is None
    assert kwargs["pre_analyzed_signal"]["base_order_signal"] is True
    assert kwargs["entry_authorization"].request.engine.value == "stream"
    assert kwargs["entry_authorization"].request.route_scope == _fence().scope


@pytest.mark.asyncio
async def test_real_db_handler_ignores_same_user_second_account_and_different_user_positions(db_session):
    first_user = User(email="stream-first@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    other_user = User(email="stream-other@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add_all((first_user, other_user))
    await db_session.flush()
    accounts = (
        Account(user_id=first_user.id, name="Exact", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=first_user.id, name="Same user", type="cex", exchange="coinbase", is_active=True),
        Account(user_id=other_user.id, name="Other user", type="cex", exchange="coinbase", is_active=True),
    )
    db_session.add_all(accounts)
    await db_session.flush()
    bots = tuple(
        Bot(
            user_id=account.user_id,
            account_id=account.id,
            name=f"Bot {index}",
            strategy_type="indicator_based",
            strategy_config={"base_order_conditions": [{"type": "rsi", "value": 30}]},
            product_ids=["BTC-USD"],
            is_active=True,
        )
        for index, account in enumerate(accounts)
    )
    db_session.add_all(bots)
    await db_session.flush()
    db_session.add_all((
        Position(
            bot_id=bots[0].id, account_id=accounts[1].id, user_id=first_user.id,
            product_id="BTC-USD", status="open",
        ),
        Position(
            bot_id=bots[0].id, account_id=accounts[2].id, user_id=other_user.id,
            product_id="BTC-USD", status="open",
        ),
    ))
    await db_session.commit()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    strategy = MagicMock(analyze_signal=AsyncMock(return_value=_analysis().signal))
    evaluator = ShadowStrategyEvaluator(
        session_factory=session_factory,
        available_products_loader=AsyncMock(return_value={"BTC-USD"}),
        category_filter=AsyncMock(side_effect=lambda _db, pairs, _allowed, user_id: pairs),
        requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        phase_requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        stable_pair_predicate=lambda _pair: False,
        strategy_loader=MagicMock(return_value=strategy),
        rebalancer_gate_predicate=lambda _bot_id: False,
        rebalancer_overweight_predicate=lambda _bot_id: False,
    )
    scope = RouteOwnershipScope(
        accounts[0].id, bots[0].id, first_user.id, "BTC-USD", "ONE_MINUTE", "base_order",
    )
    fence = StreamRouteFence(
        scope, 2, "a" * 64, "leader-1", "transition-1", "lease-1",
    )
    controller = MagicMock(fence_for=MagicMock(return_value=fence))
    exchange = SimpleNamespace(supports_stable_order_identity=True)
    engine = MagicMock(process_signal=AsyncMock(return_value={"action": "buy", "reason": "opened"}))
    handler = StreamBaseOrderHandler(
        evaluator=evaluator,
        ownership_controller=controller,
        authorizer=FinalEntryAuthorizer(AsyncMock()),
        exchange_loader=AsyncMock(return_value=exchange),
        engine_factory=MagicMock(return_value=engine),
    )
    work = _work(bot_id=bots[0].id, account_id=accounts[0].id, category_user_id=first_user.id)

    result = await handler(work)

    assert result.action == "buy"
    assert engine.process_signal.await_args.kwargs["position_override"] is None
    assert engine.process_signal.await_args.kwargs["entry_authorization"].request.route_scope == scope


@pytest.mark.asyncio
async def test_real_db_handler_rejects_bot_whose_account_belongs_to_another_user(db_session):
    bot_owner = User(email="stream-bot-owner@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    account_owner = User(
        email="stream-account-owner@example.com", hashed_password="x", is_active=True, created_at=utcnow(),
    )
    db_session.add_all((bot_owner, account_owner))
    await db_session.flush()
    account = Account(
        user_id=account_owner.id, name="Foreign credentials", type="cex", exchange="coinbase", is_active=True,
    )
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=bot_owner.id,
        account_id=account.id,
        name="Malformed ownership",
        strategy_type="indicator_based",
        strategy_config={"base_order_conditions": [{"type": "rsi", "value": 30}]},
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.commit()

    @asynccontextmanager
    async def session_factory():
        yield db_session

    evaluator = ShadowStrategyEvaluator(
        session_factory=session_factory,
        available_products_loader=AsyncMock(return_value={"BTC-USD"}),
        category_filter=AsyncMock(side_effect=lambda _db, pairs, _allowed, user_id: pairs),
        requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        phase_requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        stable_pair_predicate=lambda _pair: False,
        strategy_loader=MagicMock(),
        rebalancer_gate_predicate=lambda _bot_id: False,
        rebalancer_overweight_predicate=lambda _bot_id: False,
    )
    work = _work(bot_id=bot.id, account_id=account.id, category_user_id=bot_owner.id)
    scope = RouteOwnershipScope(account.id, bot.id, bot_owner.id, "BTC-USD", "ONE_MINUTE", "base_order")
    controller = MagicMock(fence_for=MagicMock(return_value=StreamRouteFence(
        scope, 2, "a" * 64, "leader-1", "transition-1", "lease-1",
    )))
    exchange_loader = AsyncMock()
    handler = StreamBaseOrderHandler(
        evaluator=evaluator,
        ownership_controller=controller,
        authorizer=FinalEntryAuthorizer(AsyncMock()),
        exchange_loader=exchange_loader,
    )

    result = await handler(work)

    assert result.status == "suppressed"
    assert "scope no longer valid" in result.reason
    exchange_loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_paper_handler_books_one_fenced_base_order_with_real_redis(
    db_session,
    real_market_stream_redis,
):
    owner = User(email="stream-paper@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add(owner)
    await db_session.flush()
    account = Account(
        user_id=owner.id,
        name="Stream paper",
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
        name="Stream paper bot",
        strategy_type="indicator_based",
        strategy_config={
            "base_execution_type": "market",
            "base_order_conditions": [{"type": "rsi", "value": 30}],
        },
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.commit()
    account_id, bot_id, owner_id = account.id, bot.id, owner.id
    work = _work(bot_id=bot_id, account_id=account_id, category_user_id=owner_id)
    index = StreamSubscriptionIndex((work.subscription,))
    controller = StreamRouteOwnershipController(
        store=RouteOwnershipStore(real_market_stream_redis),
        lease=StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30),
        leader_generation="paper-leader",
        allowed_routes=((account_id, bot_id, owner_id),),
        token_factory=lambda: "paper-route-token",
    )
    await controller.activate_index(index)

    @asynccontextmanager
    async def session_factory():
        yield db_session

    signal = _analysis().signal
    strategy = MagicMock(analyze_signal=AsyncMock(return_value=signal))
    evaluator = ShadowStrategyEvaluator(
        session_factory=session_factory,
        available_products_loader=AsyncMock(return_value={"BTC-USD"}),
        category_filter=AsyncMock(side_effect=lambda _db, pairs, _allowed, user_id: pairs),
        requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        phase_requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        stable_pair_predicate=lambda _pair: False,
        strategy_loader=MagicMock(return_value=strategy),
        rebalancer_gate_predicate=lambda _bot_id: False,
        rebalancer_overweight_predicate=lambda _bot_id: False,
    )
    real_client = MagicMock(get_current_price=AsyncMock(return_value=100.5))
    paper = PaperTradingClient(account, real_client=real_client)
    handler = StreamBaseOrderHandler(
        evaluator=evaluator,
        ownership_controller=controller,
        authorizer=FinalEntryAuthorizer(real_market_stream_redis),
        exchange_loader=AsyncMock(return_value=paper),
    )
    shutdown = MagicMock(is_shutting_down=False)
    shutdown.increment_in_flight = AsyncMock()
    shutdown.decrement_in_flight = AsyncMock()

    with (
        patch("app.trading_engine.signal_processor.calculate_soft_ceiling", new_callable=AsyncMock, return_value=1),
        patch(
            "app.trading_engine.signal_processor._calculate_budget",
            new_callable=AsyncMock,
            return_value=(1000, 1000),
        ),
        patch(
            "app.trading_engine.signal_processor._decide_buy",
            new_callable=AsyncMock,
            return_value=(True, 100, "entry matched"),
        ),
        patch("app.trading_engine.buy_executor.shutdown_manager", shutdown),
        patch("app.trading_engine.buy_executor.validate_order_size", new_callable=AsyncMock, return_value=(True, None)),
        patch("app.trading_engine.fill_reconciler.get_base_precision", return_value=8),
        patch("app.trading_engine.buy_executor.broadcast_backend", new_callable=AsyncMock),
        patch("app.trading_engine.buy_executor.log_order_to_history", new_callable=AsyncMock),
    ):
        result = await handler(work)
    retry = await handler(work)

    assert result.action == "buy"
    assert retry.status == "suppressed"
    assert retry.action == "skip"
    positions = tuple((await db_session.execute(select(Position).where(
        Position.account_id == account_id,
        Position.bot_id == bot_id,
        Position.product_id == "BTC-USD",
        Position.status == "open",
    ))).scalars().all())
    assert len(positions) == 1
    assert positions[0].total_quote_spent == pytest.approx(100.0)
    assert paper.balances["USD"] == pytest.approx(900.0)
    await controller.stop()


@pytest.mark.asyncio
async def test_opt_out_after_enqueue_suppresses_before_analysis_or_order():
    handler, evaluator, exchange_loader, engine_factory, engine = _handler(fence=_fence())
    evaluator.prepare_current.return_value.bot.strategy_config['streaming_enabled'] = False
    result = await handler(_work())
    assert result.status == 'suppressed'
    assert 'streaming disabled' in result.reason
    evaluator.analyze_snapshot.assert_not_awaited()
    exchange_loader.assert_not_awaited()
    engine.process_signal.assert_not_awaited()
