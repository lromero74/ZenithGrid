import asyncio
import threading
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.decision_comparison import decision_state_fingerprint
from app.market_stream.models import (
    AsOfCandleSeries,
    AsOfCandleSnapshot,
    ClosedCandle,
    ProductStreamState,
)
from app.market_stream.shadow_evaluator import ShadowStrategyEvaluator
from app.market_stream.shadow_state import MAX_SHADOW_RESULT_REASON_LENGTH
from app.market_stream.subscriptions import BotStreamSubscription
from app.models import Account, AccountMembership, BlacklistedCoin, Bot, Position, User
from app.monitor.pair_processor import _submit_rest_decision_observation
from app.monitor.pair_filters import get_cached_available_trading_products
from app.services.monitors.delisted_pair_monitor import trading_pair_monitor
from app.services.candle_requirements import build_bot_candle_requirements
from app.services.coin_category_filter import filter_pairs_by_allowed_categories
from app.services.strategy_config import build_effective_strategy_config
from app.strategies import StrategyRegistry
from app.utils.timeutil import utcnow


def _snapshot(*, ready=True):
    candles = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=start,
            open=Decimal(str(100 + index)),
            high=Decimal(str(101 + index)),
            low=Decimal(str(99 + index)),
            close=Decimal(str(100.5 + index)),
            volume=Decimal("10"),
            trade_count=2,
        )
        for index, start in enumerate((60, 120, 180))
    )
    return AsOfCandleSnapshot(
        product_id="BTC-USD",
        as_of_end=240,
        series=(AsOfCandleSeries(
            timeframe="ONE_MINUTE",
            required_lookback=3,
            health=ProductStreamState.HEALTHY if ready else ProductStreamState.GAP,
            candles=candles if ready else (),
        ),),
        blocked_reasons=() if ready else ("ONE_MINUTE:gap",),
    )


def _work(bot, account, *, category_user_id=None, snapshot=None):
    subscription = BotStreamSubscription(
        bot_id=bot.id,
        category_user_id=category_user_id or bot.user_id,
        account_id=account.id,
        strategy_type=bot.strategy_type,
        requirements=(("BTC-USD", "ONE_MINUTE", 3),),
        open_position_product_ids=(),
    )
    return ShadowEvaluationWork(
        subscription=subscription,
        trigger_timeframe="ONE_MINUTE",
        trigger_start=180,
        snapshot=snapshot or _snapshot(),
    )


async def _entities(db_session, *, active=True):
    owner = User(
        email=f"shadow-owner-{id(db_session)}-{active}@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db_session.add(owner)
    await db_session.flush()
    account = Account(
        user_id=owner.id,
        name="Shadow Account",
        type="cex",
        exchange="coinbase",
        is_active=True,
    )
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=owner.id,
        account_id=account.id,
        name="Shadow Bot",
        strategy_type="indicator_based",
        strategy_config={"base_order_conditions": [{"type": "rsi", "operator": "<", "value": 30}]},
        product_ids=["BTC-USD"],
        is_active=active,
    )
    db_session.add(bot)
    await db_session.commit()
    return owner, account, bot


def _handler(db_session, strategy, **overrides):
    @asynccontextmanager
    async def session_factory():
        yield db_session

    defaults = {
        "session_factory": session_factory,
        "available_products_loader": AsyncMock(return_value={"BTC-USD"}),
        "category_filter": AsyncMock(side_effect=lambda _db, pairs, _allowed, user_id: pairs),
        "requirement_builder": MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 3}),
        "stable_pair_predicate": lambda _pair: False,
        "strategy_loader": MagicMock(return_value=strategy),
        "rebalancer_gate_predicate": lambda _bot_id: False,
        "rebalancer_overweight_predicate": lambda _bot_id: False,
    }
    defaults.update(overrides)
    return ShadowStrategyEvaluator(**defaults)


@pytest.mark.asyncio
async def test_authoritative_shadow_evaluator_calls_strategy_with_snapshot_only_and_writes_nothing(db_session):
    _owner, account, bot = await _entities(db_session)
    strategy = MagicMock()
    strategy.analyze_signal = AsyncMock(return_value={
        "base_order_signal": True,
        "safety_order_signal": False,
        "take_profit_signal": False,
        "indicators": {"ONE_MINUTE_RSI": 20},
    })
    handler = _handler(db_session, strategy)

    result = await handler(_work(bot, account))

    assert result.status == "evaluated"
    assert result.action == "hold"
    assert result.reason == "raw strategy signals: base_order"
    assert result.strategy_signals == ("base_order",)
    assert result.indicators == {"ONE_MINUTE_RSI": 20}
    assert set(result.comparison_fingerprints or {}) == {
        "input", "config", "prior", "position", "decision",
    }
    assert all(len(value) == 64 for value in result.comparison_fingerprints.values())
    candles, current_price, candles_by_timeframe = strategy.analyze_signal.await_args.args[:3]
    assert [candle["start"] for candle in candles] == [60, 120, 180]
    assert current_price == 102.5
    assert candles_by_timeframe == {"ONE_MINUTE": candles}
    assert strategy.analyze_signal.await_args.kwargs["position"] is None
    assert not db_session.new
    assert not db_session.dirty
    assert not db_session.deleted


@pytest.mark.asyncio
async def test_stream_safe_strategy_analysis_runs_off_the_database_event_loop_thread(db_session):
    _owner, account, bot = await _entities(db_session)
    database_thread_id = threading.get_ident()

    class ThreadRecordingStrategy:
        analysis_thread_id = None

        async def analyze_signal(self, *_args, **_kwargs):
            self.analysis_thread_id = threading.get_ident()
            return {"base_order_signal": False}

    strategy = ThreadRecordingStrategy()
    handler = _handler(db_session, strategy)

    result = await handler(_work(bot, account))

    assert result.status == "evaluated"
    assert strategy.analysis_thread_id is not None
    assert strategy.analysis_thread_id != database_thread_id


@pytest.mark.asyncio
async def test_legacy_conditional_dca_uses_registered_indicator_strategy(db_session):
    _owner, account, bot = await _entities(db_session)
    bot.strategy_type = "conditional_dca"
    await db_session.commit()
    strategy = MagicMock(analyze_signal=AsyncMock(return_value={"base_order_signal": False}))
    strategy_loader = MagicMock(return_value=strategy)
    handler = _handler(db_session, strategy, strategy_loader=strategy_loader)

    result = await handler(_work(bot, account))

    assert result.status == "evaluated"
    strategy_loader.assert_called_once()
    assert strategy_loader.call_args.args[0] == "indicator_based"


@pytest.mark.asyncio
async def test_rest_and_stream_observations_pair_on_same_phase_inputs(db_session):
    _owner, account, bot = await _entities(db_session)
    bot.strategy_config = {
        "base_order_conditions": [
            {"type": "rsi", "timeframe": "ONE_MINUTE", "operator": "less_than", "value": 30},
        ],
    }
    await db_session.commit()
    candles = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=start,
            open=Decimal(str(100 + index)),
            high=Decimal(str(101 + index)),
            low=Decimal(str(99 + index)),
            close=Decimal(str(100.5 + index)),
            volume=Decimal("10"),
            trade_count=2,
        )
        for index, start in enumerate(range(60, 12060, 60))
    )
    snapshot = AsOfCandleSnapshot(
        product_id="BTC-USD",
        as_of_end=12060,
        series=(AsOfCandleSeries("ONE_MINUTE", 200, ProductStreamState.HEALTHY, candles),),
        blocked_reasons=(),
    )
    subscription = BotStreamSubscription(
        bot_id=bot.id,
        category_user_id=bot.user_id,
        account_id=account.id,
        strategy_type=bot.strategy_type,
        requirements=(("BTC-USD", "ONE_MINUTE", 200),),
        open_position_product_ids=(),
    )
    work = ShadowEvaluationWork(subscription, "ONE_MINUTE", 12000, snapshot)
    signal = {
        "signal_type": "indicator_based_check",
        "base_order_signal": True,
        "safety_order_signal": False,
        "take_profit_signal": False,
        "indicators": {"ONE_MINUTE_RSI": 20.0},
    }
    strategy = MagicMock(analyze_signal=AsyncMock(return_value=signal))

    stream_result = await _handler(
        db_session,
        strategy,
        requirement_builder=build_bot_candle_requirements,
    )(work)
    await db_session.refresh(bot)
    rest_config = build_effective_strategy_config(bot, None)
    recorder = MagicMock()
    monitor = SimpleNamespace(
        _rest_decision_recorder=recorder,
        _decision_comparison_not_comparable=0,
    )
    _submit_rest_decision_observation(
        monitor,
        bot,
        "BTC-USD",
        signal,
        float(candles[-1].close),
        {"ONE_MINUTE": [ShadowStrategyEvaluator._candle_mapping(candle) for candle in candles]},
        [],
        rest_config,
        None,
        None,
        pre_analyzed_signal=None,
    )

    rest_observation = recorder.submit.call_args.args[0]
    assert rest_observation.route == stream_result.route
    assert rest_observation.candle_start == stream_result.candle_start
    assert {
        "input": rest_observation.input_fingerprint,
        "config": rest_observation.config_fingerprint,
        "prior": rest_observation.prior_fingerprint,
        "position": rest_observation.position_fingerprint,
        "decision": rest_observation.decision_fingerprint,
    } == stream_result.comparison_fingerprints


@pytest.mark.asyncio
async def test_raw_phase_flags_are_never_labeled_as_executable_actions(db_session):
    _owner, account, bot = await _entities(db_session)
    strategy = MagicMock(analyze_signal=AsyncMock(return_value={
        "base_order_signal": True,
        "safety_order_signal": True,
        "take_profit_signal": True,
        "indicators": {"ONE_MINUTE_RSI": 20},
    }))
    handler = _handler(db_session, strategy)

    result = await handler(_work(bot, account))

    assert result.action == "hold"
    assert result.strategy_signals == ("base_order", "safety_order", "take_profit")
    assert result.reason == "raw strategy signals: base_order,safety_order,take_profit"


@pytest.mark.asyncio
async def test_new_entry_suppresses_at_exact_account_capacity_without_calling_strategy(db_session):
    owner, account, bot = await _entities(db_session)
    bot.strategy_config = {**bot.strategy_config, "max_concurrent_deals": 1}
    db_session.add(Position(
        bot_id=bot.id, account_id=account.id, user_id=owner.id,
        product_id="ETH-USD", status="open",
    ))
    await db_session.commit()
    strategy = MagicMock(analyze_signal=AsyncMock())

    result = await _handler(db_session, strategy)(_work(bot, account))

    assert result.status == "suppressed"
    assert result.reason == "bot has no capacity for a new position"
    strategy.analyze_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_shadow_new_entry_suppresses_exact_account_deal_cooldown(db_session):
    owner, account, bot = await _entities(db_session)
    bot.strategy_config = {**bot.strategy_config, "deal_cooldown_seconds": 60}
    db_session.add(Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=owner.id,
        product_id="BTC-USD",
        status="closed",
        closed_at=utcnow() - timedelta(seconds=10),
    ))
    await db_session.commit()
    strategy = MagicMock(analyze_signal=AsyncMock())

    result = await _handler(db_session, strategy)(_work(bot, account))

    assert result.status == "suppressed"
    assert result.reason == "deal cooldown active for new entry"
    strategy.analyze_signal.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("gate_name", ["rebalancer_gate_predicate", "rebalancer_overweight_predicate"])
async def test_new_entry_suppresses_current_rebalancer_gates(db_session, gate_name):
    _owner, account, bot = await _entities(db_session)
    strategy = MagicMock(analyze_signal=AsyncMock())
    handler = _handler(db_session, strategy, **{gate_name: lambda _bot_id: True})

    result = await handler(_work(bot, account))

    assert result.status == "suppressed"
    assert result.reason == "new entries blocked by current rebalancer gate"
    strategy.analyze_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_authoritative_shadow_evaluator_prefers_durable_shadow_prior_state(db_session):
    owner, account, bot = await _entities(db_session, active=False)
    db_session.add(Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=owner.id,
        product_id="BTC-USD",
        status="open",
        previous_indicators={"ONE_MINUTE_RSI": 10},
    ))
    await db_session.commit()
    strategy = MagicMock()
    strategy.analyze_signal = AsyncMock(return_value={
        "base_order_signal": False,
        "safety_order_signal": False,
        "take_profit_signal": False,
        "indicators": {"ONE_MINUTE_RSI": 31},
    })
    handler = _handler(db_session, strategy)
    work = _work(bot, account)
    work = ShadowEvaluationWork(
        work.subscription,
        work.trigger_timeframe,
        work.trigger_start,
        work.snapshot,
        previous_indicators={"ONE_MINUTE_RSI": 29},
    )

    result = await handler(work)

    projection = strategy.analyze_signal.await_args.kwargs["position"]
    assert projection.previous_indicators == {"ONE_MINUTE_RSI": 29}
    assert strategy.analyze_signal.await_args.kwargs["previous_indicators_cache"] == {
        "ONE_MINUTE_RSI": 29,
    }
    assert result.indicators == {"ONE_MINUTE_RSI": 31}


@pytest.mark.asyncio
async def test_empty_durable_prior_fingerprint_matches_strategy_effective_state(db_session):
    owner, account, bot = await _entities(db_session, active=False)
    db_session.add(Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=owner.id,
        product_id="BTC-USD",
        status="open",
        previous_indicators={"ONE_MINUTE_RSI": 10},
    ))
    await db_session.commit()
    strategy = MagicMock(analyze_signal=AsyncMock(return_value={
        "base_order_signal": False,
        "indicators": {"ONE_MINUTE_RSI": 31},
    }))
    work = _work(bot, account)
    work = ShadowEvaluationWork(
        work.subscription,
        work.trigger_timeframe,
        work.trigger_start,
        work.snapshot,
        previous_indicators={},
    )

    result = await _handler(db_session, strategy)(work)

    projection = strategy.analyze_signal.await_args.kwargs["position"]
    assert projection.previous_indicators == {}
    assert strategy.analyze_signal.await_args.kwargs["previous_indicators_cache"] == {}
    assert result.comparison_fingerprints["prior"] == decision_state_fingerprint("prior", None)


@pytest.mark.asyncio
async def test_real_indicator_strategy_mutates_only_detached_position_and_never_writes(db_session):
    owner, account, bot = await _entities(db_session, active=False)
    position = Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=owner.id,
        product_id="BTC-USD",
        status="open",
        previous_indicators={"ONE_MINUTE_RSI": 25},
        strategy_config_snapshot={
            "base_order_conditions": [
                {"type": "rsi", "timeframe": "ONE_MINUTE", "operator": "less_than", "value": 30},
            ],
        },
    )
    db_session.add(position)
    await db_session.commit()
    candles = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=60 * index,
            open=Decimal(str(100 + index)),
            high=Decimal(str(101 + index)),
            low=Decimal(str(99 + index)),
            close=Decimal(str(100.5 + index)),
            volume=Decimal("10"),
            trade_count=2,
        )
        for index in range(1, 41)
    )
    snapshot = AsOfCandleSnapshot(
        product_id="BTC-USD",
        as_of_end=60 * 41,
        series=(AsOfCandleSeries(
            timeframe="ONE_MINUTE",
            required_lookback=40,
            health=ProductStreamState.HEALTHY,
            candles=candles,
        ),),
        blocked_reasons=(),
    )
    subscription = BotStreamSubscription(
        bot_id=bot.id,
        category_user_id=bot.user_id,
        account_id=account.id,
        strategy_type=bot.strategy_type,
        requirements=(("BTC-USD", "ONE_MINUTE", 40),),
        open_position_product_ids=("BTC-USD",),
    )
    work = ShadowEvaluationWork(
        subscription=subscription,
        trigger_timeframe="ONE_MINUTE",
        trigger_start=60 * 40,
        snapshot=snapshot,
        previous_indicators={"ONE_MINUTE_RSI": 25},
    )
    original_commit = db_session.commit
    original_flush = db_session.flush
    original_add = db_session.add
    db_session.commit = AsyncMock(side_effect=AssertionError("shadow evaluator attempted commit"))
    db_session.flush = AsyncMock(side_effect=AssertionError("shadow evaluator attempted flush"))
    db_session.add = MagicMock(side_effect=AssertionError("shadow evaluator attempted add"))
    handler = _handler(
        db_session,
        strategy=None,
        requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 40}),
        strategy_loader=StrategyRegistry.get_strategy,
    )

    result = await handler(work)

    db_session.commit = original_commit
    db_session.flush = original_flush
    db_session.add = original_add
    await db_session.refresh(position)
    assert result.status == "evaluated"
    assert result.indicators and result.indicators["ONE_MINUTE_rsi_14"] == 100.0
    assert position.previous_indicators == {"ONE_MINUTE_RSI": 25}


@pytest.mark.asyncio
async def test_authoritative_shadow_evaluator_rejects_wrong_account_or_category_user_scope(db_session):
    owner, account, bot = await _entities(db_session)
    other_account = Account(
        user_id=owner.id,
        name="Other Account",
        type="cex",
        exchange="coinbase",
        is_active=True,
    )
    outsider = User(
        email=f"shadow-outsider-{id(db_session)}@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db_session.add_all([other_account, outsider])
    await db_session.commit()
    outsider_id = outsider.id
    strategy = MagicMock(analyze_signal=AsyncMock())
    handler = _handler(db_session, strategy)
    wrong_account_work = _work(bot, other_account)
    wrong_user_work = _work(bot, account, category_user_id=outsider_id)

    wrong_account = await handler(wrong_account_work)
    wrong_user = await handler(wrong_user_work)

    assert wrong_account.status == "suppressed"
    assert wrong_account.reason == "authoritative bot/account scope no longer valid"
    assert wrong_user.status == "suppressed"
    strategy.analyze_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_authoritative_scope_accepts_active_shared_account_manager(db_session):
    account_owner = User(
        email=f"shadow-account-owner-{id(db_session)}@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    bot_owner = User(
        email=f"shadow-bot-owner-{id(db_session)}@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db_session.add_all([account_owner, bot_owner])
    await db_session.flush()
    account = Account(
        user_id=account_owner.id,
        name="Managed Shadow Account",
        type="cex",
        exchange="coinbase",
        is_active=True,
    )
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=bot_owner.id,
        account_id=account.id,
        name="Managed Shadow Bot",
        strategy_type="indicator_based",
        strategy_config={
            "allowed_categories": ["APPROVED"],
            "base_order_conditions": [{"type": "rsi", "operator": "<", "value": 30}],
        },
        product_ids=["BTC-USD"],
        is_active=True,
    )
    db_session.add_all([
        bot,
        AccountMembership(
            account_id=account.id,
            user_id=bot_owner.id,
            role="manager",
            invited_by_user_id=account_owner.id,
        ),
        BlacklistedCoin(user_id=None, symbol="BTC", reason="[BORDERLINE] global"),
        BlacklistedCoin(user_id=account_owner.id, symbol="BTC", reason="[BLACKLISTED] account owner"),
        BlacklistedCoin(user_id=bot_owner.id, symbol="BTC", reason="[APPROVED] bot manager"),
    ])
    await db_session.commit()
    bot_owner_id = bot_owner.id
    strategy = MagicMock(analyze_signal=AsyncMock(return_value={"indicators": {"ONE_MINUTE_RSI": 40}}))
    handler = _handler(db_session, strategy, category_filter=filter_pairs_by_allowed_categories)

    result = await handler(_work(bot, account, category_user_id=bot_owner_id))

    assert result.status == "evaluated"
    strategy.analyze_signal.assert_awaited_once()


@pytest.mark.asyncio
async def test_foreign_account_position_cannot_bypass_category_exclusion(db_session):
    owner, account, bot = await _entities(db_session)
    other_account = Account(
        user_id=owner.id,
        name="Other Position Account",
        type="cex",
        exchange="coinbase",
        is_active=True,
    )
    db_session.add(other_account)
    await db_session.flush()
    db_session.add(Position(
        bot_id=bot.id,
        account_id=other_account.id,
        user_id=owner.id,
        product_id="BTC-USD",
        status="open",
    ))
    await db_session.commit()
    bot.strategy_config = {**bot.strategy_config, "allowed_categories": ["CORE"]}
    await db_session.commit()
    strategy = MagicMock(analyze_signal=AsyncMock())
    category_filter = AsyncMock(return_value=[])
    handler = _handler(db_session, strategy, category_filter=category_filter)

    result = await handler(_work(bot, account))

    assert result.status == "suppressed"
    assert result.reason == "product excluded by current category policy"
    category_filter.assert_awaited_once()
    strategy.analyze_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_stopped_bot_evaluates_only_exact_account_open_position_with_frozen_config(db_session):
    owner, account, bot = await _entities(db_session, active=False)
    position = Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=owner.id,
        product_id="BTC-USD",
        status="open",
        strategy_config_snapshot={"base_order_conditions": [], "take_profit_conditions": []},
        previous_indicators={"ONE_MINUTE_RSI": 35},
    )
    db_session.add(position)
    await db_session.commit()
    owner_id = owner.id
    account_id = account.id
    strategy = MagicMock()
    strategy.analyze_signal = AsyncMock(return_value={
        "base_order_signal": False,
        "safety_order_signal": False,
        "take_profit_signal": True,
    })
    strategy_loader = MagicMock(return_value=strategy)
    handler = _handler(
        db_session,
        strategy,
        available_products_loader=AsyncMock(return_value=set()),
        category_filter=AsyncMock(return_value=[]),
        strategy_loader=strategy_loader,
    )

    result = await handler(_work(bot, account))

    assert result.status == "evaluated"
    assert result.action == "hold"
    assert result.strategy_signals == ("take_profit",)
    loaded_config = strategy_loader.call_args.args[1]
    assert loaded_config["user_id"] == owner_id
    assert loaded_config["base_order_conditions"] == []
    projection = strategy.analyze_signal.await_args.kwargs["position"]
    assert projection is not position
    assert projection.account_id == account_id
    assert projection.previous_indicators == {"ONE_MINUTE_RSI": 35}


@pytest.mark.asyncio
async def test_blocked_snapshot_and_external_or_spread_config_suppress_without_strategy_calls(db_session):
    _owner, account, bot = await _entities(db_session)
    strategy = MagicMock(analyze_signal=AsyncMock())
    handler = _handler(db_session, strategy)
    ready_work = _work(bot, account)

    blocked = await handler(_work(bot, account, snapshot=_snapshot(ready=False)))
    bot.strategy_config = {"base_order_conditions": [{"type": "ai_buy"}]}
    await db_session.commit()
    external = await handler(ready_work)
    bot.strategy_config = {"base_order_conditions": [{"type": "spread_pct", "value": 1}]}
    await db_session.commit()
    spread = await handler(ready_work)

    assert blocked.reason.startswith("snapshot blocked:")
    assert external.reason == "external indicators are not shadow-safe"
    assert spread.reason == "live spread is unavailable in shadow evaluation"
    strategy.analyze_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_blocked_snapshot_bounds_oversized_suppression_reason(db_session):
    _owner, account, bot = await _entities(db_session)
    handler = _handler(db_session, MagicMock(analyze_signal=AsyncMock()))
    snapshot = _snapshot(ready=False)
    oversized = AsOfCandleSnapshot(
        product_id=snapshot.product_id,
        as_of_end=snapshot.as_of_end,
        series=snapshot.series,
        blocked_reasons=("ONE_MINUTE:" + ("x" * 600),),
    )

    result = await handler(_work(bot, account, snapshot=oversized))

    assert result.status == "suppressed"
    assert result.reason.startswith("snapshot blocked: ONE_MINUTE:")
    assert len(result.reason) == MAX_SHADOW_RESULT_REASON_LENGTH


@pytest.mark.asyncio
async def test_requirements_changed_after_enqueue_suppresses_stale_work(db_session):
    _owner, account, bot = await _entities(db_session)
    strategy = MagicMock(analyze_signal=AsyncMock())
    handler = _handler(
        db_session,
        strategy,
        requirement_builder=MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): 200}),
    )

    result = await handler(_work(bot, account))

    assert result.status == "suppressed"
    assert result.reason == "strategy candle requirements changed after enqueue"
    strategy.analyze_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_frozen_position_requirements_missing_from_snapshot_suppress_analysis(db_session):
    owner, account, bot = await _entities(db_session, active=False)
    db_session.add(Position(
        bot_id=bot.id,
        account_id=account.id,
        user_id=owner.id,
        product_id="BTC-USD",
        status="open",
        strategy_config_snapshot={
            "take_profit_conditions": [{"indicator": "macd", "timeframe": "FOUR_HOUR"}],
        },
    ))
    await db_session.commit()
    strategy = MagicMock(analyze_signal=AsyncMock())
    handler = _handler(db_session, strategy, requirement_builder=build_bot_candle_requirements)

    result = await handler(_work(bot, account))

    assert result.status == "suppressed"
    assert result.reason == "frozen position candle requirements are unavailable"
    strategy.analyze_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_listed_product_cache_suppresses_without_coinbase_fallback(db_session, monkeypatch):
    _owner, account, bot = await _entities(db_session)
    network_fallback = AsyncMock(return_value={"BTC-USD"})
    monkeypatch.setattr(trading_pair_monitor, "_available_products", set())
    monkeypatch.setattr(trading_pair_monitor, "get_available_products", network_fallback)
    strategy = MagicMock(analyze_signal=AsyncMock())
    handler = _handler(
        db_session,
        strategy,
        available_products_loader=get_cached_available_trading_products,
    )

    result = await handler(_work(bot, account))

    assert result.status == "suppressed"
    assert result.reason == "listed-product cache is unavailable"
    network_fallback.assert_not_awaited()
    strategy.analyze_signal.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_during_strategy_analysis_rolls_back_without_writes(db_session):
    _owner, account, bot = await _entities(db_session)
    strategy = MagicMock(analyze_signal=AsyncMock(side_effect=asyncio.CancelledError))
    original_rollback = db_session.rollback
    db_session.rollback = AsyncMock(wraps=original_rollback)
    handler = _handler(db_session, strategy)

    with pytest.raises(asyncio.CancelledError):
        await handler(_work(bot, account))

    db_session.rollback.assert_awaited_once()
    assert not db_session.new
    assert not db_session.dirty
    assert not db_session.deleted
