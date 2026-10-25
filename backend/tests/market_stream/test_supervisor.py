import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import ANY, AsyncMock, MagicMock, call, patch

import pytest

from app.market_stream.acceptance import ACCEPTANCE_REDIS_KEY, ACCEPTANCE_SCHEMA_VERSION, StreamAcceptanceTracker
from app.market_stream.close_capture import ShadowCloseCaptureWriter, queue_shadow_closes
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.connection import build_product_subscription_plan
from app.market_stream.gap_repair import BoundedCandleBackfill, RequirementBackfillResult
from app.market_stream.invalidation import STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL
from app.market_stream.exchange_trade_replay import ExchangeTradeReplayUnavailable
from app.market_stream.evidence_cohort import EVIDENCE_GENERATION
from app.market_stream.models import ClosedCandle, ProductStatusEvent, TradeEvent
from app.market_stream.parity import CandleParityService
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.coinbase_protocol import parse_coinbase_message
from app.market_stream.recovery_exercise import STREAM_RECOVERY_EXERCISE_CHANNEL
from app.market_stream.rest_budget import StreamRestRequestBudget
from app.market_stream.repair_coordination import publish_parity_forever, select_due_repairs, update_repair_backoff
from app.market_stream.close_finalizer import (
    CANONICAL_CLOSE_LOOKBACK,
    CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
)
from app.market_stream.supervisor import CoinbaseStreamSupervisor
from app.market_stream.supervisor_runtime import COINBASE_MARKET_DATA_URL
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex


FIXTURE_DIR = Path(__file__).parent / "fixtures"


def test_supervisor_uses_advanced_trade_market_data_endpoint():
    assert COINBASE_MARKET_DATA_URL == "wss://advanced-trade-ws.coinbase.com"


def test_current_minute_snapshot_trades_remain_marked_as_snapshots():
    message = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "timestamp": "2026-08-09T11:23:10Z",
        "sequence_num": 1,
        "events": [{"type": "snapshot", "trades": [
            {
                "trade_id": "current", "product_id": "BTC-USD", "price": "100", "size": "1",
                "side": "BUY", "time": "2026-08-09T11:23:05Z",
            },
            {
                "trade_id": "prior", "product_id": "BTC-USD", "price": "99", "size": "1",
                "side": "BUY", "time": "2026-08-09T11:22:59Z",
            },
        ]}],
    }))

    assert [(trade.trade_id, trade.snapshot) for trade in message.trades] == [
        ("current", True),
        ("prior", True),
    ]


@pytest.mark.asyncio
async def test_current_minute_snapshot_seed_does_not_build_a_partial_closed_candle():
    message = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "timestamp": "2026-08-09T11:23:10Z",
        "sequence_num": 1,
        "events": [{"type": "snapshot", "trades": [{
            "trade_id": "seed", "product_id": "BTC-USD", "price": "100", "size": "1",
            "side": "BUY", "time": "2026-08-09T11:23:05Z",
        }]}],
    }))
    observed_at = datetime(2026, 8, 9, 11, 23, 10, tzinfo=timezone.utc)
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})

    await pipeline.process_trades(
        message.trades,
        received_at=observed_at,
        product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (),
        received_at=observed_at + timedelta(seconds=53),
        product_ids=("BTC-USD",),
    )

    assert closed == ()


def test_supervisor_waits_for_canonical_rest_publication_grace():
    parity = CandleParityService()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        parity_service=parity,
    )

    assert supervisor.canonical_close_finalizer is not None
    assert supervisor.canonical_close_finalizer.settle_delay_seconds == CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS


def test_supervisor_uses_configured_canonical_close_capacity_not_parity_sample_capacity():
    parity = CandleParityService(max_requests_per_minute=20)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, canonical_close_requests_per_minute=48),
        redis=AsyncMock(),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        parity_service=parity,
    )

    assert supervisor.canonical_close_finalizer is not None
    assert supervisor.canonical_close_finalizer.max_requests_per_minute == 48


def _closed_candle(start=60, product_id="BTC-USD"):
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("100"),
        high=Decimal("100"),
        low=Decimal("100"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    )


class BlockingSocket:
    def __init__(self, messages):
        self.messages = iter(messages)
        self.sent = []
        self.closed = False

    async def send(self, payload):
        self.sent.append(payload)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self.messages)
        except StopIteration:
            await asyncio.Event().wait()


class ClosingSocket(BlockingSocket):
    async def __anext__(self):
        raise StopAsyncIteration


class FiniteMessageSocket(BlockingSocket):
    async def __anext__(self):
        try:
            return next(self.messages)
        except StopIteration:
            raise StopAsyncIteration


class SocketContext:
    def __init__(self, socket):
        self.socket = socket

    async def __aenter__(self):
        return self.socket

    async def __aexit__(self, *_args):
        self.socket.closed = True


class FailingSocketContext:
    async def __aenter__(self):
        raise ConnectionError("connection failed")

    async def __aexit__(self, *_args):
        return None


class FinitePubSub:
    def __init__(self, messages):
        self.messages = messages
        self.subscribe = AsyncMock()
        self.aclose = AsyncMock()
        self.get_message = AsyncMock(side_effect=[*messages, asyncio.CancelledError])

    async def listen(self):
        for message in self.messages:
            yield message


def _subscription_index(*product_ids):
    subscription = BotStreamSubscription(
        bot_id=1,
        category_user_id=100,
        account_id=10,
        strategy_type="indicator_based",
        requirements=tuple((product_id, "ONE_MINUTE", 100) for product_id in product_ids),
        open_position_product_ids=(),
    )
    return StreamSubscriptionIndex((subscription,))


def test_supervisor_limits_phase_three_telemetry_to_exact_acceptance_routes():
    selected = BotStreamSubscription(
        bot_id=1,
        category_user_id=100,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 100),),
        open_position_product_ids=(),
    )
    other = BotStreamSubscription(
        bot_id=2,
        category_user_id=101,
        account_id=11,
        strategy_type="indicator_based",
        requirements=(("ETH-USD", "ONE_MINUTE", 100),),
        open_position_product_ids=(),
    )
    index = StreamSubscriptionIndex((selected, other))
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, acceptance_routes=((10, 1, 100),)),
        redis=AsyncMock(),
    )

    assert supervisor._acceptance_requirements_for(index, index.requirements) == {
        ("BTC-USD", "ONE_MINUTE"): CANONICAL_CLOSE_LOOKBACK,
    }


def test_supervisor_phase_three_cohort_excludes_higher_timeframe_history_requirements():
    subscription = BotStreamSubscription(
        bot_id=1,
        category_user_id=100,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(
            ("GEOD-USD", "ONE_MINUTE", 200),
            ("GEOD-USD", "ONE_DAY", 100),
        ),
        open_position_product_ids=(),
    )
    index = StreamSubscriptionIndex((subscription,))
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, acceptance_routes=((10, 1, 100),)),
        redis=AsyncMock(),
    )

    stream_requirements = index.requirements

    assert stream_requirements == {
        ("GEOD-USD", "ONE_MINUTE"): 200,
        ("GEOD-USD", "ONE_DAY"): 100,
    }
    assert supervisor._acceptance_requirements_for(index, stream_requirements) == {
        ("GEOD-USD", "ONE_MINUTE"): CANONICAL_CLOSE_LOOKBACK,
    }


def test_supervisor_phase_three_cohort_is_one_minute_without_route_filtering():
    subscription = BotStreamSubscription(
        bot_id=1,
        category_user_id=100,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(
            ("GEOD-USD", "ONE_MINUTE", 200),
            ("GEOD-USD", "ONE_DAY", 100),
        ),
        open_position_product_ids=(),
    )
    index = StreamSubscriptionIndex((subscription,))
    supervisor = CoinbaseStreamSupervisor(StreamMarketDataConfig(enabled=True), redis=AsyncMock())

    assert supervisor._acceptance_requirements_for(index, index.requirements) == {
        ("GEOD-USD", "ONE_MINUTE"): CANONICAL_CLOSE_LOOKBACK,
    }


@pytest.mark.asyncio
async def test_health_loop_uses_canonical_acceptance_requirements_for_readiness():
    requirements = {("BTC-USD", "ONE_MINUTE"): CANONICAL_CLOSE_LOOKBACK}
    pipeline = MagicMock()
    pipeline.get_acceptance_state_for = AsyncMock(return_value=(set(), set(), ({}, False)))
    acceptance = MagicMock()
    acceptance.window_started_at = datetime(2026, 8, 12, 4, tzinfo=timezone.utc)
    acceptance.evidence_started_at = acceptance.window_started_at
    acceptance.publish = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 200}
    supervisor._acceptance_requirements = requirements

    with pytest.raises(asyncio.CancelledError):
        await supervisor._publish_health()

    pipeline.get_acceptance_state_for.assert_awaited_once_with(requirements)


@pytest.mark.parametrize("maximum,expected_repair,expected_canonical,expected_parity", [
    (240, 59, 177, 1), (180, 1, 175, 1), (5, 1, 1, 0),
])
def test_history_warmup_uses_spare_capacity_after_reserving_each_canonical_transport(
    maximum, expected_repair, expected_canonical, expected_parity,
):
    budget = StreamRestRequestBudget(max_requests_per_minute=maximum)
    pipeline = MagicMock()
    requirement = ("COIN0-USD", "ONE_DAY")
    pipeline.get_warming_requirements.return_value = {requirement: 100}
    pipeline.get_repair_requirements.return_value = {requirement: 100}
    pipeline.get_gap_requirements.return_value = {}
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=pipeline, rest_budget=budget,
    )
    supervisor._requirements = {
        (f"COIN{i}-{quote}", "ONE_DAY"): 100 for i in range(177) for quote in ("USD", "USDC")
    }
    supervisor._pinned_product_transports = {f"COIN{i}-USDC": f"COIN{i}-USD" for i in range(177)}

    supervisor._rebalance_rest_budget()

    assert budget.owner_limits == {
        "repair": expected_repair, "canonical": expected_canonical, "parity": expected_parity, "replay": 3,
    }
    assert sum(budget.owner_limits.values()) == maximum
    supervisor._repair_not_before[requirement] = datetime.now(timezone.utc).timestamp() + 60
    supervisor._rebalance_rest_budget()
    assert budget.owner_limits["repair"] == 0
    assert budget.owner_limits["canonical"] == maximum - 4


def test_standard_profile_spends_only_capacity_beyond_one_confirmation_per_market_on_warmup():
    maximum = 240
    budget = StreamRestRequestBudget(max_requests_per_minute=maximum)
    pipeline = MagicMock()
    pending = {(f"COIN{i}-USD", "ONE_MINUTE"): 200 for i in range(400)}
    pipeline.get_warming_requirements.return_value = dict(pending)
    pipeline.get_repair_requirements.return_value = dict(pending)
    pipeline.get_gap_requirements.return_value = {}
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, rest_profile="standard"),
        redis=AsyncMock(), candle_pipeline=pipeline, rest_budget=budget,
    )
    supervisor._requirements = dict(pending)
    supervisor._pinned_product_transports = {}

    supervisor._rebalance_rest_budget()

    # 400 markets need a confirmation request each per minute, more than the
    # cap: history repair keeps only its floor instead of starving them.
    assert budget.owner_limits == {"repair": 1, "canonical": 235, "parity": 1, "replay": 3}
    assert sum(budget.owner_limits.values()) == maximum


def test_standard_profile_returns_capacity_to_canonical_as_warmup_tail_drains():
    maximum = 240
    budget = StreamRestRequestBudget(max_requests_per_minute=maximum)
    pipeline = MagicMock()
    pending = {(f"COIN{i}-USD", "ONE_MINUTE"): 200 for i in range(3)}
    pipeline.get_warming_requirements.return_value = dict(pending)
    pipeline.get_repair_requirements.return_value = dict(pending)
    pipeline.get_gap_requirements.return_value = {}
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, rest_profile="standard"),
        redis=AsyncMock(), candle_pipeline=pipeline, rest_budget=budget,
    )
    supervisor._requirements = dict(pending)
    supervisor._pinned_product_transports = {}

    supervisor._rebalance_rest_budget()

    assert budget.owner_limits == {"repair": 3, "canonical": 233, "parity": 1, "replay": 3}
    assert sum(budget.owner_limits.values()) == maximum


def test_conservative_profile_keeps_single_repair_request_for_large_warmup_universe():
    maximum = 48
    budget = StreamRestRequestBudget(max_requests_per_minute=maximum)
    pipeline = MagicMock()
    pending = {(f"COIN{i}-USD", "ONE_MINUTE"): 200 for i in range(400)}
    pipeline.get_warming_requirements.return_value = dict(pending)
    pipeline.get_repair_requirements.return_value = dict(pending)
    pipeline.get_gap_requirements.return_value = {}
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(), candle_pipeline=pipeline, rest_budget=budget,
    )
    supervisor._requirements = dict(pending)
    supervisor._pinned_product_transports = {}

    supervisor._rebalance_rest_budget()

    assert budget.owner_limits == {"repair": 1, "canonical": 43, "parity": 1, "replay": 3}


def test_rest_budget_rebalances_for_warming_repairs_and_ready_parity():
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 20
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=MagicMock(),
        rest_budget=budget,
    )

    supervisor.candle_pipeline.get_warming_requirements.return_value = {("BTC-USD", "ONE_HOUR"): 100}
    supervisor.candle_pipeline.get_repair_requirements.return_value = {("BTC-USD", "ONE_HOUR"): 100}
    supervisor._rebalance_rest_budget()
    budget.set_owner_limits.assert_called_with(repair=1, canonical=15, parity=1, replay=3)

    supervisor.candle_pipeline.get_warming_requirements.return_value = {}
    supervisor.candle_pipeline.get_gap_requirements.return_value = {}
    supervisor.candle_pipeline.get_repair_requirements.return_value = {("BTC-USD", "ONE_HOUR"): 100}
    supervisor._rebalance_rest_budget()
    budget.set_owner_limits.assert_called_with(repair=1, canonical=15, parity=1, replay=3)

    now = datetime(2026, 9, 12, 6, 41, tzinfo=timezone.utc)
    supervisor._repair_not_before[("BTC-USD", "ONE_HOUR")] = now.timestamp() + 30
    supervisor._rebalance_rest_budget(at=now)
    budget.set_owner_limits.assert_called_with(repair=0, canonical=16, parity=1, replay=3)
    supervisor._rebalance_rest_budget(at=now + timedelta(seconds=31))
    budget.set_owner_limits.assert_called_with(repair=1, canonical=15, parity=1, replay=3)

    supervisor.candle_pipeline.get_repair_requirements.return_value = {}
    supervisor._rebalance_rest_budget()
    budget.set_owner_limits.assert_called_with(repair=0, canonical=16, parity=1, replay=3)


def test_rest_budget_keeps_canonical_capacity_for_restart_only_repair():
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 20
    restart_gap = ("BTC-USD", "ONE_MINUTE")
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=MagicMock(),
        rest_budget=budget,
    )
    supervisor.candle_pipeline.get_warming_requirements.return_value = {}
    supervisor.candle_pipeline.get_repair_requirements.return_value = {restart_gap: 2}
    supervisor.candle_pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {restart_gap: 2} if restart_only else {restart_gap: 2}
    )

    supervisor._rebalance_rest_budget()

    budget.set_owner_limits.assert_called_once_with(repair=1, canonical=15, parity=1, replay=3)


def test_rest_budget_preserves_canonical_floor_during_active_restart_recovery():
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 20
    restart_gap = ("BTC-USD", "ONE_MINUTE")
    acceptance = MagicMock()
    acceptance.restart_recovery_pending = True
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=MagicMock(),
        acceptance_tracker=acceptance,
        rest_budget=budget,
    )
    supervisor.candle_pipeline.get_warming_requirements.return_value = {}
    supervisor.candle_pipeline.get_repair_requirements.return_value = {restart_gap: 2}
    supervisor.candle_pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {restart_gap: 2} if restart_only else {restart_gap: 2}
    )

    supervisor._rebalance_rest_budget()

    budget.set_owner_limits.assert_called_once_with(repair=9, canonical=8, parity=0, replay=3)


def test_rest_budget_preserves_production_canonical_capacity_during_active_restart_recovery():
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 300
    budget.snapshot.return_value = {"effective_max_requests_per_minute": 300}
    restart_gap = ("BTC-USD", "ONE_MINUTE")
    acceptance = MagicMock()
    acceptance.restart_recovery_pending = True
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=MagicMock(),
        acceptance_tracker=acceptance,
        rest_budget=budget,
    )
    supervisor.candle_pipeline.get_warming_requirements.return_value = {}
    supervisor.candle_pipeline.get_repair_requirements.return_value = {restart_gap: 200}
    supervisor.candle_pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {restart_gap: 200} if restart_only else {restart_gap: 200}
    )

    supervisor._rebalance_rest_budget()

    budget.set_owner_limits.assert_called_once_with(repair=177, canonical=120, parity=0, replay=3)


def test_rest_budget_does_not_prioritize_warming_history_as_restart_recovery():
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 20
    history = ("DELISTED-USD", "ONE_DAY")
    acceptance = MagicMock()
    acceptance.restart_recovery_pending = True
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=MagicMock(),
        acceptance_tracker=acceptance,
        rest_budget=budget,
    )
    supervisor.candle_pipeline.get_warming_requirements.return_value = {history: 100}
    supervisor.candle_pipeline.get_repair_requirements.return_value = {history: 100}
    supervisor.candle_pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: {}

    supervisor._rebalance_rest_budget()

    budget.set_owner_limits.assert_called_once_with(repair=1, canonical=15, parity=1, replay=3)


def test_supervisor_configures_repair_and_parity_with_pinned_product_transports():
    repair = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=1)
    parity_backfill = BoundedCandleBackfill(
        fetch_candles=AsyncMock(),
        max_requests_per_run=1,
        request_owner="parity",
    )
    parity = CandleParityService(reference_backfill=parity_backfill)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        backfill=repair,
        parity_service=parity,
        requirement_loader=AsyncMock(),
    )
    supervisor._product_plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])

    supervisor._configure_product_transports()

    assert repair._product_transports == {
        "BTC-USD": "BTC-USD",
        "BTC-USDC": "BTC-USD",
    }
    assert parity_backfill._product_transports == repair._product_transports


def test_ensure_product_plan_recovers_known_alias_from_generation_pinned_transport():
    repair = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=1)
    parity_backfill = BoundedCandleBackfill(
        fetch_candles=AsyncMock(),
        max_requests_per_run=1,
        request_owner="parity",
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        backfill=repair,
        parity_service=CandleParityService(reference_backfill=parity_backfill),
        requirement_loader=AsyncMock(),
    )
    supervisor._product_plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
    ])
    supervisor._pinned_product_transports = {
        "BTC-USD": "BTC-USD",
        "BTC-USDC": "BTC-USD",
    }

    supervisor._ensure_product_plan(("BTC-USDC",))

    assert supervisor._product_plan.transport_products(("BTC-USDC",)) == ("BTC-USD",)
    assert repair._product_transports["BTC-USDC"] == "BTC-USD"
    assert parity_backfill._product_transports["BTC-USDC"] == "BTC-USD"


def test_rest_budget_reserves_bounded_live_gap_repair_capacity_without_starving_canonical_closes():
    pipeline = MagicMock()
    pipeline.get_warming_requirements.return_value = {}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {} if restart_only else {("BTC-USD", "ONE_MINUTE"): 100}
    )
    pipeline.get_repair_requirements.return_value = {("BTC-USD", "ONE_MINUTE"): 100}
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 15
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        rest_budget=budget,
    )

    supervisor._rebalance_rest_budget()

    budget.set_owner_limits.assert_called_once_with(repair=11, canonical=1, parity=0, replay=3)


def test_rest_budget_reserves_bounded_repair_capacity_for_an_active_reconnect_exercise():
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 48
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_warming_requirements.return_value = {}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: set() if restart_only else {key}
    pipeline.get_repair_requirements.return_value = {key: 2}
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        rest_budget=budget,
    )
    supervisor._active_recovery_exercise = {"shard_id": 0}

    supervisor._rebalance_rest_budget()

    budget.set_owner_limits.assert_called_once_with(repair=12, canonical=33, parity=0, replay=3)


def test_rest_budget_keeps_restart_repairs_in_the_background_after_backoff():
    now = datetime(2026, 7, 17, 12, 0, tzinfo=timezone.utc)
    requirement = ("BTC-USD", "ONE_HOUR")
    pipeline = MagicMock()
    pipeline.get_warming_requirements.return_value = {}
    pipeline.get_gap_requirements.return_value = {requirement: 100}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {requirement: 100} if restart_only else {requirement: 100}
    )
    pipeline.get_repair_requirements.return_value = {requirement: 100}
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 15
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        rest_budget=budget,
    )
    supervisor._repair_not_before[requirement] = now.timestamp() + 30

    supervisor._rebalance_rest_budget(at=now)
    budget.set_owner_limits.assert_called_once_with(repair=0, canonical=11, parity=1, replay=3)

    supervisor._rebalance_rest_budget(at=now + timedelta(seconds=31))
    budget.set_owner_limits.assert_called_with(repair=1, canonical=10, parity=1, replay=3)


def test_rest_budget_live_gap_bypasses_inherited_history_backoff_without_starving_canonical_closes():
    now = datetime(2026, 7, 17, 12, 0, tzinfo=timezone.utc)
    live = ("LIVE-USD", "ONE_MINUTE")
    restart = ("RESTART-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_warming_requirements.return_value = {}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {restart: 1} if restart_only else {live: 1, restart: 1}
    )
    pipeline.get_repair_requirements.return_value = {live: 1, restart: 1}
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 15
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        rest_budget=budget,
    )
    supervisor._repair_not_before = {
        live: now.timestamp() + 600,
        restart: now.timestamp() + 600,
    }

    supervisor._rebalance_rest_budget(at=now)

    budget.set_owner_limits.assert_called_once_with(repair=11, canonical=1, parity=0, replay=3)


@pytest.mark.asyncio
async def test_canonical_finalizer_uses_its_dedicated_budget_not_the_parity_lane():
    published_at = datetime(2026, 8, 12, 13, 20, tzinfo=timezone.utc)
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.snapshot.return_value = {"owner_limits": {"canonical": 44, "parity": 1}}
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        rest_budget=budget,
    )
    finalizer = MagicMock()
    finalizer.finalize_ready_candles = AsyncMock(return_value=MagicMock(finalized=(), skipped=()))
    finalizer.finalization_telemetry.return_value = {
        "pending": 0,
        "ready": 0,
        "attempted": 0,
        "finalized": 0,
        "deferred": 0,
        "capacity_deferred": 0,
        "rest_errors": 0,
        "exact_candle_missing": 0,
        "requests": 0,
    }
    supervisor.canonical_close_finalizer = finalizer

    await supervisor.finalize_canonical_closes(now=published_at)

    finalizer.finalize_ready_candles.assert_awaited_once_with(now=published_at, request_limit=44)
    finalizer.finalization_telemetry.assert_called_once_with(now=published_at)


@pytest.mark.asyncio
async def test_parity_runs_ready_series_while_other_history_is_warming():
    pipeline = MagicMock()
    pipeline.get_warming_requirements.return_value = {("BTC-USD", "ONE_HOUR"): 100}
    pipeline.get_gap_requirements.return_value = {}
    pipeline.get_repair_requirements.return_value = {("BTC-USD", "ONE_HOUR"): 100}
    pipeline.apply_parity_quarantine = AsyncMock()
    parity = MagicMock()
    parity.run_ready = AsyncMock()
    parity.drain_quarantine_transitions.return_value = ()
    parity.capacity_exhausted = False
    budget = MagicMock(spec=StreamRestRequestBudget)
    budget.max_requests_per_minute = 20
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        parity_service=parity,
        rest_budget=budget,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_parity()

    parity.run_ready.assert_awaited_once()
    budget.set_owner_limits.assert_called_once_with(repair=1, canonical=15, parity=1, replay=3)


@pytest.mark.asyncio
async def test_disabled_supervisor_never_loads_products_or_connects():
    product_loader = AsyncMock()
    connect = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(),
        redis=AsyncMock(),
        product_loader=product_loader,
        connect=connect,
    )

    assert await supervisor.start() is False

    product_loader.assert_not_awaited()
    connect.assert_not_called()


@pytest.mark.asyncio
async def test_shared_rest_coordinator_gates_product_catalog_lookup():
    product_loader = AsyncMock(return_value=[])
    coordinator = MagicMock(reserve_request=AsyncMock())
    budget = StreamRestRequestBudget(shared_coordinator=coordinator)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, shared_rest_budget_enabled=True),
        redis=AsyncMock(),
        product_loader=product_loader,
        rest_budget=budget,
    )

    with pytest.raises(RuntimeError, match="no eligible public products"):
        await supervisor.start()

    coordinator.reserve_request.assert_awaited_once_with()
    product_loader.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_supervisor_rejects_non_shadow_mode_even_with_canary():
    product_loader = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, shadow_mode=False, canary_bot_ids=(41,)),
        redis=AsyncMock(),
        product_loader=product_loader,
        connect=AsyncMock(),
    )

    with pytest.raises(RuntimeError, match="shadow or exact-canary"):
        await supervisor.start()

    product_loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_execution_supervisor_activates_controller_before_coordinator_and_stops_both():
    socket = BlockingSocket([])
    redis = AsyncMock()
    redis.get.return_value = None
    coordinator = MagicMock(
        start=AsyncMock(return_value=True),
        stop=AsyncMock(return_value=()),
        capture_closes=AsyncMock(),
    )
    factory = MagicMock(return_value=coordinator)
    controller = MagicMock(
        activate_index=AsyncMock(return_value=0),
        start=AsyncMock(return_value=False),
        stop=AsyncMock(),
        abort_startup=AsyncMock(),
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            shadow_mode=False,
            execution_enabled=True,
            canary_routes=((10, 41, 7),),
            subscribe_delay_seconds=0.125,
        ),
        redis=redis,
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        execution_evaluation_factory=factory,
        route_ownership_controller=controller,
    )

    assert await supervisor.start() is True
    controller.activate_index.assert_awaited_once_with(supervisor.subscription_index)
    controller.start.assert_awaited_once_with()
    factory.assert_called_once_with(supervisor.subscription_index, supervisor.candle_pipeline)
    coordinator.start.assert_awaited_once_with()

    await supervisor.stop()
    coordinator.stop.assert_awaited_once_with()
    controller.stop.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_execution_supervisor_refuses_product_universe_above_canonical_capacity():
    products = tuple(f"COIN{index}-USD" for index in range(46))
    subscription = BotStreamSubscription(
        bot_id=41,
        category_user_id=7,
        account_id=10,
        strategy_type="conditional_dca",
        new_entry_supported=True,
        requirements=tuple((product_id, "ONE_MINUTE", 2) for product_id in products),
        open_position_product_ids=(),
    )
    loader = MagicMock()
    loader.load_subscription_index = AsyncMock(return_value=StreamSubscriptionIndex((subscription,)))
    controller = MagicMock(
        activate_index=AsyncMock(),
        start=AsyncMock(),
    )
    connect = AsyncMock()
    redis = AsyncMock()
    redis.get.return_value = None
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            shadow_mode=False,
            execution_enabled=True,
            canary_routes=((10, 41, 7),),
            canonical_close_requests_per_minute=48,
        ),
        redis=redis,
        product_loader=AsyncMock(return_value=[
            {"product_id": product_id, "status": "online", "trading_disabled": False}
            for product_id in products
        ]),
        connect=connect,
        requirement_loader=loader,
        backfill=AsyncMock(),
        execution_evaluation_factory=MagicMock(),
        route_ownership_controller=controller,
    )

    with pytest.raises(RuntimeError, match="canonical close capacity"):
        await supervisor.start()

    controller.activate_index.assert_not_awaited()
    controller.start.assert_not_awaited()
    connect.assert_not_called()


@pytest.mark.asyncio
async def test_execution_supervisor_counts_transport_products_for_canonical_capacity():
    usd = tuple(f"COIN{index}-USD" for index in range(23))
    usdc = tuple(f"COIN{index}-USDC" for index in range(23))
    products = usd + usdc
    subscription = BotStreamSubscription(
        bot_id=41,
        category_user_id=7,
        account_id=10,
        strategy_type="conditional_dca",
        requirements=tuple((product_id, "ONE_MINUTE", 2) for product_id in products),
        open_position_product_ids=(),
    )
    loader = MagicMock()
    loader.load_subscription_index = AsyncMock(return_value=StreamSubscriptionIndex((subscription,)))
    coordinator = MagicMock(
        start=AsyncMock(return_value=True),
        stop=AsyncMock(return_value=()),
        capture_closes=AsyncMock(),
    )
    controller = MagicMock(
        activate_index=AsyncMock(return_value=0),
        start=AsyncMock(return_value=False),
        stop=AsyncMock(),
        abort_startup=AsyncMock(),
    )
    redis = AsyncMock()
    redis.get.return_value = None
    records = [
        {"product_id": product_id, "status": "online", "trading_disabled": False}
        for product_id in usd
    ]
    records.extend(
        {
            "product_id": product_id,
            "status": "online",
            "trading_disabled": False,
            "alias": product_id.replace("-USDC", "-USD"),
        }
        for product_id in usdc
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            shadow_mode=False,
            execution_enabled=True,
            canary_routes=((10, 41, 7),),
            canonical_close_requests_per_minute=48,
            subscribe_delay_seconds=0.125,
        ),
        redis=redis,
        product_loader=AsyncMock(return_value=records),
        connect=lambda _endpoint: SocketContext(BlockingSocket([])),
        requirement_loader=loader,
        backfill=AsyncMock(),
        execution_evaluation_factory=MagicMock(return_value=coordinator),
        route_ownership_controller=controller,
    )

    assert await supervisor.start() is True
    await supervisor.stop()


@pytest.mark.asyncio
async def test_execution_supervisor_hands_routes_back_when_coordinator_start_fails():
    redis = AsyncMock()
    redis.get.return_value = None
    coordinator = MagicMock(
        start=AsyncMock(side_effect=RuntimeError("workers failed")),
        stop=AsyncMock(return_value=()),
    )
    controller = MagicMock(
        activate_index=AsyncMock(return_value=1),
        start=AsyncMock(return_value=True),
        abort_startup=AsyncMock(),
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True, shadow_mode=False, execution_enabled=True,
            canary_routes=((10, 41, 7),), subscribe_delay_seconds=0.125,
        ),
        redis=redis,
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=AsyncMock(),
        execution_evaluation_factory=MagicMock(return_value=coordinator),
        route_ownership_controller=controller,
    )

    with pytest.raises(RuntimeError, match="workers failed"):
        await supervisor.start()

    coordinator.stop.assert_awaited_once_with()
    controller.abort_startup.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_execution_supervisor_revokes_live_leases_when_runtime_task_fails():
    redis = AsyncMock()
    redis.get.return_value = None
    coordinator = MagicMock(
        start=AsyncMock(return_value=True),
        stop=AsyncMock(return_value=()),
    )
    controller = MagicMock(
        activate_index=AsyncMock(return_value=1),
        start=AsyncMock(return_value=True),
        stop=AsyncMock(),
        abort_startup=AsyncMock(),
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True, shadow_mode=False, execution_enabled=True,
            canary_routes=((10, 41, 7),), subscribe_delay_seconds=0.125,
        ),
        redis=redis,
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        execution_evaluation_factory=MagicMock(return_value=coordinator),
        route_ownership_controller=controller,
    )
    supervisor._run = AsyncMock(side_effect=RuntimeError("fatal ingestion failure"))

    assert await supervisor.start() is True
    with pytest.raises(RuntimeError, match="fatal ingestion failure"):
        await supervisor._task

    coordinator.stop.assert_awaited_once_with()
    controller.stop.assert_awaited_once_with()
    assert supervisor.shadow_evaluation_coordinator is None


@pytest.mark.asyncio
async def test_start_and_stop_load_once_and_close_socket_cleanly():
    trade = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    malformed = (FIXTURE_DIR / "malformed_numeric.json").read_text()
    socket = BlockingSocket([trade, malformed])
    product_loader = AsyncMock(return_value=[
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
    ])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, market_trade_sources=1, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=product_loader,
        connect=lambda _endpoint: SocketContext(socket),
    )

    assert await supervisor.start() is True
    for _ in range(100):
        if supervisor.health.snapshot()["parse_failures"] == 1:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    product_loader.assert_awaited_once_with()
    assert socket.closed is True
    assert len(socket.sent) == 4
    assert supervisor.health.snapshot()["messages_received"] == 1
    assert supervisor.health.snapshot()["parse_failures"] == 1
    assert supervisor.health.snapshot()["bytes_received"] == len(trade.encode()) + len(malformed.encode())


@pytest.mark.asyncio
async def test_supervisor_restores_and_forwards_messages_to_single_candle_pipeline():
    trade = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    socket = BlockingSocket([trade])
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
    )

    await supervisor.start()
    for _ in range(100):
        if any(call.args[0] for call in pipeline.process_trades.await_args_list):
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    pipeline.restore.assert_awaited_once()
    pipeline.stop_checkpoint_writer.assert_awaited_once()
    assert pipeline.restore.await_args.args == (("BTC-USD",),)
    assert call(
        ("BTC-USD",), observed_at=ANY, planned_restart=True,
    ) in pipeline.begin_observation.await_args_list
    pipeline.quarantine_buckets.assert_not_awaited()
    trade_call = next(call for call in pipeline.process_trades.await_args_list if call.args[0])
    trades = trade_call.args[0]
    assert trades[0].product_id == "BTC-USD"
    assert trade_call.kwargs["source_published_at"].isoformat() == (
        "2026-07-12T12:00:00.250000+00:00"
    )
    assert trade_call.kwargs["source_key"] in {(0, 0), (0, 1)}
    assert trade_call.kwargs["product_ids"] == ("BTC-USD",)
    assert trade_call.kwargs["sweep_rollups"] is False


@pytest.mark.asyncio
async def test_supervisor_sweeps_quiet_rollups_on_heartbeat_only():
    heartbeat = (FIXTURE_DIR / "heartbeat.json").read_text()
    socket = BlockingSocket([heartbeat])
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
    )

    await supervisor.start()
    for _ in range(100):
        if pipeline.process_trades.await_count:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    assert pipeline.process_trades.await_args.kwargs["sweep_rollups"] is True


@pytest.mark.asyncio
async def test_supervisor_quarantines_product_when_heartbeat_reports_unseen_trade():
    match = json.dumps({
        "type": "match",
        "trade_id": 42,
        "product_id": "BTC-USD",
        "price": "100.25",
        "size": "0.5",
        "side": "buy",
        "time": "2026-08-09T11:23:01.123456Z",
        "sequence": 98,
    })
    heartbeat = json.dumps({
        "type": "heartbeat",
        "product_id": "BTC-USD",
        "last_trade_id": 43,
        "sequence": 99,
        "time": "2026-08-09T11:23:02.123456Z",
    })
    socket = BlockingSocket([match, heartbeat])
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
    )

    await supervisor.start()
    detected_before_shutdown = False
    for _ in range(100):
        detected_before_shutdown = any(
            call.args == (("BTC-USD",),) and call.kwargs["observed_at"] is not None
            for call in pipeline.quarantine_products.await_args_list
        )
        if detected_before_shutdown:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    assert detected_before_shutdown is True


def test_supervisor_holds_watermark_for_raw_exchange_trade_id_gap_until_replay_proves_coverage():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
    )
    first_match = parse_coinbase_message(json.dumps({
        "type": "match", "trade_id": 1, "product_id": "BTC-USD", "price": "100",
        "size": "1", "side": "buy", "time": "2026-08-09T11:23:01Z", "sequence": 1,
    }))
    later_match = parse_coinbase_message(json.dumps({
        "type": "match", "trade_id": 99, "product_id": "BTC-USD", "price": "101",
        "size": "1", "side": "buy", "time": "2026-08-09T11:23:02Z", "sequence": 99,
    }))

    assert supervisor.update_source_trade_observations(first_match, (0, 0)) == ()
    assert supervisor.update_source_trade_observations(later_match, (0, 0)) == ("BTC-USD",)
    assert supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] == 1
    assert supervisor._source_trade_gap_targets[(0, 0)]["BTC-USD"] == 99


@pytest.mark.asyncio
async def test_fresh_evidence_baseline_collects_until_every_initial_socket_is_active():
    acceptance = MagicMock()
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.get_restart_quarantine_state_for.return_value = ({}, True)
    pipeline.get_initial_evidence_gap_baseline_for.return_value = {("GNO-USD", "ONE_MINUTE")}
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, market_trade_sources=2),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
    )
    supervisor._acceptance_requirements = {("BTC-USD", "ONE_MINUTE"): 1}
    supervisor._shard_products[0].add("BTC-USD")

    await supervisor.capture_initial_evidence_restart_backlog()

    pipeline.get_restart_quarantine_state_for.assert_awaited_once_with(
        {("BTC-USD", "ONE_MINUTE"): 1},
    )
    acceptance.set_initial_restart_backlog.assert_called_once_with(({}, True))
    acceptance.set_initial_evidence_gap_baseline.assert_called_once_with({("GNO-USD", "ONE_MINUTE")})
    acceptance.seal_initial_restart_backlog.assert_not_called()

    supervisor._active_websockets[(0, 0)] = MagicMock()
    await supervisor.capture_initial_evidence_restart_backlog()

    assert pipeline.get_restart_quarantine_state_for.await_count == 2
    acceptance.seal_initial_restart_backlog.assert_not_called()

    supervisor._active_websockets[(0, 1)] = MagicMock()
    await supervisor.capture_initial_evidence_restart_backlog()

    assert pipeline.get_restart_quarantine_state_for.await_count == 3
    acceptance.seal_initial_restart_backlog.assert_not_called()
    assert supervisor._initial_evidence_restart_backlog_sealed is False

    await supervisor.capture_initial_evidence_restart_backlog(({}, False))

    acceptance.seal_initial_restart_backlog.assert_called_once_with()
    assert supervisor._initial_evidence_restart_backlog_sealed is True


def test_supervisor_ignores_advanced_trade_ids_for_exchange_replay():
    supervisor = CoinbaseStreamSupervisor(StreamMarketDataConfig(enabled=True), redis=AsyncMock())
    first_update = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "timestamp": "2026-08-09T11:23:01Z",
        "sequence_num": 1,
        "events": [{"type": "update", "trades": [{
            "trade_id": "1", "product_id": "BTC-USD", "price": "100", "size": "1",
            "side": "BUY", "time": "2026-08-09T11:23:01Z",
        }]}],
    }))
    later_update = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "timestamp": "2026-08-09T11:23:02Z",
        "sequence_num": 2,
        "events": [{"type": "update", "trades": [{
            "trade_id": "99", "product_id": "BTC-USD", "price": "100", "size": "1",
            "side": "BUY", "time": "2026-08-09T11:23:02Z",
        }]}],
    }))

    assert supervisor.update_source_trade_observations(first_update, (0, 0)) == ()
    assert supervisor.update_source_trade_observations(later_update, (0, 0)) == ()
    assert supervisor._source_last_trade_ids[(0, 0)] == {}
    assert supervisor._source_trade_gap_targets[(0, 0)] == {}


def test_supervisor_ignores_snapshot_trade_id_until_heartbeat_proves_a_live_watermark():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
    )
    last_match = parse_coinbase_message(json.dumps({
        "type": "last_match", "trade_id": 42, "product_id": "BTC-USD", "price": "100",
        "size": "1", "side": "buy", "time": "2026-08-09T11:23:01Z", "sequence": 1,
    }))
    heartbeat = parse_coinbase_message(json.dumps({
        "type": "heartbeat", "product_id": "BTC-USD", "last_trade_id": 42,
        "time": "2026-08-09T11:23:02Z", "sequence": 2,
    }))

    assert supervisor.update_source_trade_observations(last_match, (0, 0)) == ()
    assert "BTC-USD" not in supervisor._source_last_trade_ids[(0, 0)]
    assert supervisor.update_source_trade_observations(heartbeat, (0, 0)) == ()
    assert supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] == 42


@pytest.mark.asyncio
async def test_supervisor_close_sweep_publishes_due_candle_without_websocket_message():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.process_trades.return_value = (_closed_candle(),)
    pipeline.drain_parity_invalidations.return_value = ()
    parity = MagicMock()
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        parity_service=parity,
        acceptance_tracker=acceptance,
    )
    supervisor._desired_eligible_products = ("BTC-USD",)

    await supervisor.run_close_sweep()

    pipeline.process_trades.assert_awaited_once_with(
        (),
        received_at=ANY,
        product_ids=("BTC-USD",),
        sweep_rollups=True,
    )
    parity.enqueue_candles.assert_called_once_with((_closed_candle(),))
    acceptance.record_candles.assert_called_once()
    assert acceptance.record_candles.call_args.args == ((_closed_candle(),),)
    assert acceptance.record_candles.call_args.kwargs["published_at"] is not None


@pytest.mark.asyncio
async def test_supervisor_records_stream_close_latency_before_canonical_finalization():
    published_at = datetime(2026, 8, 9, 13, 20, tzinfo=timezone.utc)
    raw = _closed_candle()
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.drain_parity_invalidations.return_value = ()
    parity = MagicMock()
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=MagicMock(),
        backfill=AsyncMock(),
        parity_service=parity,
        acceptance_tracker=acceptance,
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 2}

    await supervisor.handle_published_candles((raw,), published_at=published_at)

    assert supervisor.canonical_close_finalizer.pending_series == {("BTC-USD", "ONE_MINUTE")}
    parity.enqueue_candles.assert_not_called()
    parity.record_canonical_pairs.assert_not_called()
    acceptance.record_candles.assert_called_once_with((raw,), published_at=published_at)


@pytest.mark.asyncio
async def test_execution_captures_raw_closes_without_waiting_for_canonical_rest():
    published_at = datetime(2026, 8, 9, 13, 20, tzinfo=timezone.utc)
    raw = _closed_candle()
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.drain_parity_invalidations.return_value = ()
    writer = MagicMock()
    writer.queue_closes.return_value = 1
    parity = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            shadow_mode=False,
            execution_enabled=True,
            canary_routes=((10, 41, 7),),
        ),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=MagicMock(),
        backfill=AsyncMock(),
        parity_service=parity,
        execution_evaluation_factory=MagicMock(),
        route_ownership_controller=MagicMock(),
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 2}
    supervisor.shadow_close_capture_writer = writer

    await supervisor.handle_published_candles((raw,), published_at=published_at)

    writer.queue_closes.assert_called_once()
    assert writer.queue_closes.call_args.args[0] == (raw,)
    assert supervisor.canonical_close_finalizer.pending_series == {("BTC-USD", "ONE_MINUTE")}
    parity.enqueue_candles.assert_not_called()


@pytest.mark.asyncio
async def test_supervisor_dispatches_only_canonical_close_after_recording_raw_latency_once():
    published_at = datetime(2026, 8, 9, 13, 20, tzinfo=timezone.utc)
    raw = _closed_candle()
    canonical = raw.__class__(
        product_id=raw.product_id,
        timeframe=raw.timeframe,
        start=raw.start,
        open=raw.open,
        high=Decimal("101"),
        low=raw.low,
        close=Decimal("101"),
        volume=raw.volume,
        trade_count=raw.trade_count,
    )
    reference_backfill = MagicMock()
    reference_backfill.backfill_requirements = AsyncMock(return_value=RequirementBackfillResult(
        completed={("BTC-USD", "ONE_MINUTE"): (canonical,)},
        deferred=(),
        errors={},
        request_count=1,
    ))
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.drain_parity_invalidations.return_value = ()
    pipeline.apply_canonical_backfill.return_value = (canonical,)
    parity = MagicMock()
    parity.canonical_reference_backfill = reference_backfill
    parity.max_requests_per_minute = 1
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=MagicMock(),
        backfill=AsyncMock(),
        parity_service=parity,
        acceptance_tracker=acceptance,
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 2}
    supervisor.canonical_close_finalizer.settle_delay_seconds = 0

    await supervisor.handle_published_candles((raw,), published_at=published_at)
    await supervisor.finalize_canonical_closes(now=published_at)

    parity.enqueue_candles.assert_not_called()
    parity.record_canonical_pairs.assert_called_once_with(((raw, canonical),), compared_at=published_at)
    pipeline.apply_canonical_backfill.assert_awaited_once_with(
        {("BTC-USD", "ONE_MINUTE"): (canonical,)},
        recorded_at=published_at,
    )
    acceptance.record_candles.assert_called_once_with((raw,), published_at=published_at)


@pytest.mark.asyncio
async def test_supervisor_does_not_accrue_canonical_evidence_before_history_is_ready():
    published_at = datetime(2026, 8, 9, 13, 20, tzinfo=timezone.utc)
    raw = _closed_candle()
    canonical = raw.__class__(**{**raw.__dict__, "volume": Decimal("2")})
    reference_backfill = MagicMock()
    reference_backfill.backfill_requirements = AsyncMock(return_value=RequirementBackfillResult(
        completed={("BTC-USD", "ONE_MINUTE"): (canonical,)},
        deferred=(),
        errors={},
        request_count=1,
    ))
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.drain_parity_invalidations.return_value = ()
    pipeline.apply_canonical_backfill.return_value = (canonical,)
    parity = MagicMock()
    parity.canonical_reference_backfill = reference_backfill
    parity.max_requests_per_minute = 1
    acceptance = MagicMock()
    acceptance.evidence_started_at = None
    acceptance.has_pending_restart_boundary = False
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=MagicMock(),
        backfill=AsyncMock(),
        parity_service=parity,
        acceptance_tracker=acceptance,
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 2}
    supervisor.canonical_close_finalizer.settle_delay_seconds = 0

    await supervisor.handle_published_candles((raw,), published_at=published_at)
    await supervisor.finalize_canonical_closes(now=published_at)

    acceptance.record_candles.assert_called_once_with((raw,), published_at=published_at)
    acceptance.record_canonical_closes.assert_not_called()


@pytest.mark.asyncio
async def test_supervisor_records_provisional_preview_once_then_dispatches_settled_canonical_close():
    published_at = datetime(2026, 8, 9, 13, 20, tzinfo=timezone.utc)
    preview = _closed_candle()
    settled = preview.__class__(**{
        **preview.__dict__,
        "high": Decimal("101"),
        "close": Decimal("101"),
        "trade_count": 2,
    })
    canonical = settled.__class__(**{**settled.__dict__, "volume": Decimal("2")})
    reference_backfill = MagicMock()
    reference_backfill.backfill_requirements = AsyncMock(return_value=RequirementBackfillResult(
        completed={("BTC-USD", "ONE_MINUTE"): (canonical,)},
        deferred=(),
        errors={},
        request_count=1,
    ))
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.drain_parity_invalidations.return_value = ()
    parity = MagicMock()
    parity.canonical_reference_backfill = reference_backfill
    parity.max_requests_per_minute = 1
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=MagicMock(),
        backfill=AsyncMock(),
        parity_service=parity,
        acceptance_tracker=acceptance,
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 2}
    supervisor.canonical_close_finalizer.settle_delay_seconds = 0

    await supervisor.handle_published_candles((), published_at=published_at, provisional=(preview,))
    await supervisor.handle_published_candles((settled,), published_at=published_at)
    await supervisor.finalize_canonical_closes(now=published_at)

    acceptance.record_candles.assert_called_once_with((preview,), published_at=published_at)
    parity.enqueue_candles.assert_not_called()
    parity.record_canonical_pairs.assert_called_once_with(((settled, canonical),), compared_at=published_at)


@pytest.mark.asyncio
async def test_supervisor_does_not_double_count_preview_when_canonicalization_is_unavailable():
    published_at = datetime(2026, 8, 9, 13, 20, tzinfo=timezone.utc)
    preview = _closed_candle()
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        backfill=None,
        parity_service=None,
        acceptance_tracker=acceptance,
    )

    await supervisor.handle_published_candles((), published_at=published_at, provisional=(preview,))
    await supervisor.handle_published_candles((preview,), published_at=published_at)

    acceptance.record_candles.assert_called_once_with((preview,), published_at=published_at)


@pytest.mark.asyncio
async def test_repaired_parity_sample_resets_the_shared_evidence_generation():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.drain_parity_invalidations.return_value = (("BTC-USD", "ONE_MINUTE", 60),)
    parity = MagicMock()
    parity.invalidate_candles.return_value = 1
    acceptance = MagicMock()
    published_at = datetime(2026, 8, 9, 9, 0, tzinfo=timezone.utc)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        parity_service=parity,
        acceptance_tracker=acceptance,
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}

    await supervisor.handle_published_candles((), published_at=published_at)

    parity.invalidate_candles.assert_called_once_with((("BTC-USD", "ONE_MINUTE", 60),))
    acceptance.configure_series.assert_called_once_with(
        supervisor._requirements,
        started_at=published_at,
        reset_reason="late_repair",
    )
    parity.reset_evidence.assert_called_once_with(published_at)


@pytest.mark.asyncio
async def test_startup_parity_repair_does_not_reset_unarmed_acceptance_evidence():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.drain_parity_invalidations.return_value = (("BTC-USD", "ONE_MINUTE", 60),)
    parity = MagicMock()
    parity.invalidate_candles.return_value = 1
    acceptance = MagicMock()
    acceptance.evidence_started_at = None
    published_at = datetime(2026, 8, 9, 9, 0, tzinfo=timezone.utc)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        parity_service=parity,
        acceptance_tracker=acceptance,
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}

    await supervisor.handle_published_candles((), published_at=published_at)

    acceptance.configure_series.assert_not_called()
    parity.reset_evidence.assert_called_once_with(published_at)


@pytest.mark.asyncio
async def test_supervisor_routes_forward_sequence_gap_into_candle_repair_health():
    snapshot = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    update = json.loads((FIXTURE_DIR / "market_trades_update_multiple.json").read_text())
    update["sequence_num"] = 103
    socket = BlockingSocket([snapshot, json.dumps(update)])
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.process_trades.return_value = ()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, market_trade_sources=1, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
    )

    await supervisor.start()
    for _ in range(100):
        if pipeline.quarantine_products.await_count:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    pipeline.quarantine_products.assert_awaited_once_with(("BTC-USD",), observed_at=ANY)
    assert supervisor.health.snapshot()["sequence_gaps"] == 1


@pytest.mark.asyncio
async def test_supervisor_enqueues_every_published_candle_for_shared_parity_service():
    trade = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    socket = BlockingSocket([trade])
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.get_repair_requirements = MagicMock(return_value={})
    pipeline.get_gap_requirements = MagicMock(return_value={})
    pipeline.get_warming_requirements = MagicMock(return_value={})
    published = (MagicMock(), MagicMock())

    processed_trades = False
    invalidations_delivered = False

    async def process_trades(trades, **_kwargs):
        nonlocal processed_trades
        processed_trades = bool(trades)
        return published if trades else ()

    pipeline.process_trades.side_effect = process_trades
    invalidations = (("BTC-USD", "ONE_MINUTE", 60),)

    async def drain_parity_invalidations():
        nonlocal invalidations_delivered
        if processed_trades and not invalidations_delivered:
            invalidations_delivered = True
            return invalidations
        return ()

    pipeline.drain_parity_invalidations.side_effect = drain_parity_invalidations
    parity = MagicMock()
    parity.run_ready = AsyncMock(return_value=())
    parity.publish = AsyncMock()
    parity.restore_snapshot = AsyncMock(return_value=0)
    parity.drain_quarantine_transitions.return_value = ()
    acceptance = MagicMock()
    acceptance.restore_snapshot = AsyncMock(return_value=False)
    acceptance.publish = AsyncMock()
    evidence_started_at = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
    acceptance.window_started_at = evidence_started_at
    acceptance.evidence_started_at = evidence_started_at
    redis = AsyncMock()
    redis.get.return_value = EVIDENCE_GENERATION
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=redis,
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
        parity_service=parity,
        acceptance_tracker=acceptance,
    )

    await supervisor.start()
    for _ in range(100):
        if acceptance.record_trades.call_count and parity.invalidate_candles.call_count:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    parity.enqueue_candles.assert_called_once_with(published)
    parity.invalidate_candles.assert_called_once_with(invalidations)
    assert parity.mock_calls.index(call.invalidate_candles(invalidations)) < parity.mock_calls.index(
        call.enqueue_candles(published)
    )
    acceptance.record_trades.assert_called_once()
    acceptance.record_candles.assert_called_once()
    assert acceptance.record_candles.call_args.args == (published,)
    assert "published_at" in acceptance.record_candles.call_args.kwargs
    assert parity.retain_series.call_args.kwargs["evidence_started_at"] == evidence_started_at


@pytest.mark.asyncio
async def test_supervisor_durably_captures_published_closes_for_shadow_evaluation():
    trade = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    socket = BlockingSocket([trade])
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.get_repair_requirements = MagicMock(return_value={})
    pipeline.get_gap_requirements = MagicMock(return_value={})
    pipeline.get_warming_requirements = MagicMock(return_value={})
    published = (_closed_candle(),)

    async def process_trades(trades, **_kwargs):
        return published if trades else ()

    pipeline.process_trades.side_effect = process_trades
    coordinator = MagicMock()
    coordinator.replace_subscription_index = AsyncMock()
    coordinator.start = AsyncMock(return_value=True)
    coordinator.stop = AsyncMock(return_value=())
    coordinator.capture_closes = AsyncMock()
    coordinator.subscription_index = _subscription_index("BTC-USD")
    coordinator.max_pending = 5_000
    factory = MagicMock(return_value=coordinator)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            shadow_evaluation_enabled=True,
            subscribe_delay_seconds=0.125,
        ),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
        shadow_evaluation_factory=factory,
    )

    await supervisor.start()
    for _ in range(100):
        if coordinator.capture_closes.await_count:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    factory.assert_called_once_with(supervisor.subscription_index, pipeline)
    coordinator.start.assert_awaited_once_with()
    coordinator.capture_closes.assert_awaited_once_with(
        published,
        subscription_index=coordinator.subscription_index,
    )
    coordinator.stop.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_shadow_capture_failure_is_retained_for_retry_without_reconnecting_ingestion():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
    )
    coordinator = MagicMock()
    coordinator.capture_closes = AsyncMock(side_effect=[TimeoutError("journal unavailable"), None])
    coordinator.subscription_index = _subscription_index("BTC-USD")
    coordinator.max_pending = 5_000
    supervisor.shadow_evaluation_coordinator = coordinator
    supervisor.shadow_close_capture_writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    await supervisor.shadow_close_capture_writer.start()
    published = (_closed_candle(),)

    queue_shadow_closes(supervisor.shadow_close_capture_writer, published)
    await supervisor.shadow_close_capture_writer.flush()
    await supervisor.shadow_close_capture_writer.stop()

    assert coordinator.capture_closes.await_args_list == [
        call(published, subscription_index=coordinator.subscription_index),
        call(published, subscription_index=coordinator.subscription_index),
    ]
    assert supervisor.shadow_close_capture_writer.capture_retries == 1
    assert supervisor.shadow_close_capture_writer.capture_failures == 0


@pytest.mark.asyncio
async def test_acceptance_loop_observes_repairs_and_publishes_durable_snapshot():
    acceptance = MagicMock()
    acceptance.publish = AsyncMock()
    pipeline = MagicMock()
    degraded = {("BTC-USD", "ONE_MINUTE"): 20}
    pipeline.get_repair_requirements.return_value = degraded
    pipeline.get_acceptance_state = AsyncMock(return_value=(
        set(degraded), set(), ({
            ("BTC-USD", "ONE_MINUTE"): frozenset({1_783_857_600}),
        }, True),
    ))
    sleep = AsyncMock(side_effect=[None, None, None, None, asyncio.CancelledError])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
        sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._publish_health()

    assert acceptance.observe.call_count == 5
    assert acceptance.observe.call_args.kwargs["degraded_series"] == set(degraded)
    assert acceptance.observe.call_args.kwargs["warming_series"] == set()
    assert acceptance.observe.call_args.kwargs["restart_recovery"] == ({
        ("BTC-USD", "ONE_MINUTE"): frozenset({1_783_857_600}),
    }, True)
    pipeline.get_gap_requirements.assert_not_called()
    pipeline.get_warming_requirements.assert_not_called()
    assert acceptance.publish.await_count == 2
    assert acceptance.publish.await_args.kwargs["ttl_seconds"] == 1_296_000


@pytest.mark.asyncio
async def test_health_loop_publishes_shadow_evaluation_capacity_and_contains_sampling_failure():
    redis = AsyncMock()
    coordinator = MagicMock()
    coordinator.telemetry = AsyncMock(side_effect=[{
        "enabled": True,
        "routes": 10,
        "route_capacity": 5_000,
        "pending": 2,
        "pending_capacity": 5_000,
        "durable_pending": 2,
        "durable_accounts": 2,
        "durable_memory_bytes": 1_024,
        "failures": 0,
    }, RuntimeError("redis memory unavailable")])
    sleep = AsyncMock(side_effect=[None, asyncio.CancelledError])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, shadow_evaluation_enabled=True),
        redis=redis,
        shadow_evaluation_factory=MagicMock(),
        sleep=sleep,
    )
    supervisor.shadow_evaluation_coordinator = coordinator
    supervisor.shadow_close_capture_writer = MagicMock()
    supervisor.shadow_close_capture_writer.telemetry.return_value = {
        "capture_pending": 3,
        "capture_pending_capacity": 5_000,
        "capture_peak_pending": 7,
        "capture_retries": 4,
        "capture_failures": 2,
    }

    with pytest.raises(asyncio.CancelledError):
        await supervisor._publish_health()

    assert coordinator.telemetry.await_count == 2
    assert supervisor.shadow_evaluation_telemetry_failures == 1
    payloads = [json.loads(call.args[1]) for call in redis.set.await_args_list]
    assert payloads[0]["shadow_evaluation"]["durable_memory_bytes"] == 1_024
    assert payloads[0]["shadow_evaluation"]["capture_pending"] == 3
    assert payloads[0]["shadow_evaluation"]["capture_retries"] == 4
    assert payloads[0]["shadow_evaluation"]["capture_failures"] == 2
    assert payloads[0]["shadow_evaluation"]["failures"] == 2
    assert payloads[0]["repair"]["active_live_gap_count"] == 0
    assert payloads[0]["repair"]["live_gap_attempts"] == 0
    assert "shadow_evaluation_telemetry_unavailable" in payloads[1]["alerts"]


@pytest.mark.asyncio
async def test_health_loop_publishes_causal_late_after_close_telemetry():
    redis = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    builder = supervisor.candle_pipeline.builder
    builder.late_after_close_count = 6
    builder.late_published_source_timely_count = 4
    builder.late_published_source_late_count = 1
    builder.late_deadline_count = 1
    supervisor.candle_pipeline.checkpoint_retries = 2

    with pytest.raises(asyncio.CancelledError):
        await supervisor._publish_health()

    payload = json.loads(redis.set.await_args.args[1])
    assert payload["candle_builder"]["late_after_close"] == 6
    assert payload["candle_builder"]["late_published_source_timely"] == 4
    assert payload["candle_builder"]["late_published_source_late"] == 1
    assert payload["candle_builder"]["late_deadline"] == 1
    assert payload["candle_builder"]["checkpoint_pending"] == 0
    assert payload["candle_builder"]["checkpoint_retries"] == 2
    assert payload["candle_builder"]["checkpoint_failures"] == 0


@pytest.mark.asyncio
async def test_health_loop_times_out_shadow_telemetry_without_suppressing_base_health():
    async def timeout(awaitable, *, timeout):
        assert timeout == 2.0
        awaitable.close()
        raise asyncio.TimeoutError

    redis = AsyncMock()
    coordinator = MagicMock()
    coordinator.telemetry = MagicMock(return_value=AsyncMock()())
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, shadow_evaluation_enabled=True),
        redis=redis,
        shadow_evaluation_factory=MagicMock(),
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
        wait_for=timeout,
    )
    supervisor.shadow_evaluation_coordinator = coordinator

    with pytest.raises(asyncio.CancelledError):
        await supervisor._publish_health()

    payload = json.loads(redis.set.await_args.args[1])
    assert supervisor.shadow_evaluation_telemetry_failures == 1
    assert "shadow_evaluation_telemetry_unavailable" in payload["alerts"]


@pytest.mark.asyncio
async def test_health_loop_publishes_aggregate_execution_ownership_without_route_ids():
    redis = AsyncMock()
    controller = MagicMock()
    controller.execution_telemetry.return_value = {
        "enabled": True,
        "target_routes": 4,
        "active_routes": 3,
        "renewal_running": True,
        "activation_failures": 0,
        "renewal_failures": 1,
        "renewal_losses": 0,
        "handback_failures": 0,
        "renewal_sweep_seconds": 0.0,
        "renewal_sweep_max_seconds": 0.0,
    }
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True, shadow_mode=False, execution_enabled=True,
            canary_routes=((10, 41, 7),),
        ),
        redis=redis,
        execution_evaluation_factory=MagicMock(),
        route_ownership_controller=controller,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._publish_health()

    payload = json.loads(redis.set.await_args.args[1])
    assert payload["execution"] == {
        **controller.execution_telemetry.return_value,
        "available": True,
        "telemetry_failures": 0,
    }
    assert "stream_execution_routes_incomplete" in payload["alerts"]
    assert "stream_execution_ownership_failures" in payload["alerts"]
    serialized = json.dumps(payload["execution"])
    assert "account" not in serialized
    assert "bot" not in serialized
    assert "product" not in serialized
    assert "user" not in serialized


@pytest.mark.asyncio
async def test_health_loop_contains_execution_telemetry_failure_and_still_publishes():
    redis = AsyncMock()
    controller = MagicMock()
    controller.execution_telemetry.side_effect = RuntimeError("ownership telemetry failed")
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True, shadow_mode=False, execution_enabled=True,
            canary_routes=((10, 41, 7),),
        ),
        redis=redis,
        execution_evaluation_factory=MagicMock(),
        route_ownership_controller=controller,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._publish_health()

    payload = json.loads(redis.set.await_args.args[1])
    assert payload["execution"]["available"] is False
    assert "stream_execution_telemetry_unavailable" in payload["alerts"]


@pytest.mark.asyncio
async def test_acceptance_window_reset_resets_parity_evidence_generation():
    # A genuine window reset (e.g. a continuity gap) changes window_started_at
    # across the observe() call; that's the signal _publish_health uses to
    # decide the parity evidence generation must also reset.
    acceptance = MagicMock()
    acceptance.window_started_at = datetime(2026, 7, 17, 12, 0, tzinfo=timezone.utc)

    def _observe_and_reset_generation(**_kwargs):
        acceptance.window_started_at = datetime(2026, 7, 17, 13, 0, tzinfo=timezone.utc)
        return False

    acceptance.observe.side_effect = _observe_and_reset_generation
    acceptance.publish = AsyncMock()
    parity = MagicMock()
    pipeline = MagicMock()
    pipeline.get_acceptance_state = AsyncMock(return_value=(
        set(), {("BTC-USD", "ONE_MINUTE")}, ({}, False),
    ))
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
        parity_service=parity,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}

    with pytest.raises(asyncio.CancelledError):
        await supervisor._publish_health()

    parity.reset_evidence.assert_called_once()


@pytest.mark.asyncio
async def test_initial_acceptance_readiness_discards_warmup_parity_evidence_once():
    generation = datetime(2026, 7, 17, 12, 0, tzinfo=timezone.utc)
    ready_at = generation + timedelta(minutes=1)
    acceptance = MagicMock()
    acceptance.window_started_at = generation
    acceptance.evidence_started_at = None
    acceptance.publish = AsyncMock()

    def _observe_and_start_evidence(**_kwargs):
        acceptance.evidence_started_at = ready_at
        return True

    acceptance.observe.side_effect = _observe_and_start_evidence
    parity = MagicMock()
    pipeline = MagicMock()
    pipeline.get_acceptance_state = AsyncMock(return_value=(set(), set(), ({}, False)))
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
        parity_service=parity,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}

    with patch("app.market_stream.supervisor.datetime") as supervisor_datetime:
        supervisor_datetime.now.return_value = ready_at
        with pytest.raises(asyncio.CancelledError):
            await supervisor._publish_health()

    parity.reset_evidence.assert_called_once_with(ready_at)


@pytest.mark.asyncio
async def test_decision_evidence_waits_for_initial_acceptance_readiness():
    generation = datetime(2026, 7, 17, 12, 0, tzinfo=timezone.utc)
    ready_at = generation + timedelta(minutes=1)
    acceptance = MagicMock()
    acceptance.window_started_at = generation
    acceptance.evidence_started_at = None
    acceptance.publish = AsyncMock()
    pipeline = MagicMock()
    pipeline.get_acceptance_state = AsyncMock(side_effect=(
        (set(), {("BTC-USD", "ONE_MINUTE")}, ({}, False)),
        (set(), set(), ({}, False)),
    ))
    coordinator = MagicMock()
    coordinator.telemetry = AsyncMock(return_value={})
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
        sleep=AsyncMock(side_effect=(None, asyncio.CancelledError)),
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}
    supervisor.shadow_evaluation_coordinator = coordinator
    supervisor.health.record_shadow_evaluation = MagicMock()

    def _observe(*, warming_series, **_kwargs):
        if not warming_series:
            acceptance.evidence_started_at = ready_at
        return True

    acceptance.observe.side_effect = _observe

    with patch("app.market_stream.supervisor.datetime") as supervisor_datetime:
        supervisor_datetime.now.side_effect = (generation, ready_at)
        with pytest.raises(asyncio.CancelledError):
            await supervisor._publish_health()

    assert coordinator.telemetry.await_args_list[0].args == (None,)
    assert coordinator.telemetry.await_args_list[1].args == (ready_at,)


@pytest.mark.asyncio
async def test_parity_loop_contains_failures_and_publishes_bounded_metrics():
    parity = AsyncMock()
    parity.run_ready.side_effect = RuntimeError("temporary parity failure")
    parity.drain_quarantine_transitions = MagicMock(return_value=())
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    pipeline = MagicMock()
    pipeline.apply_parity_quarantine = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        parity_service=parity,
        sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_parity()

    parity.run_ready.assert_awaited_once()
    parity.publish.assert_not_awaited()
    sleep.assert_awaited_once_with(5)


@pytest.mark.asyncio
async def test_parity_publication_refreshes_independently_of_blocked_comparisons():
    parity = AsyncMock()
    sleep = AsyncMock(side_effect=[None, asyncio.CancelledError])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=MagicMock(),
        parity_service=parity,
        sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await publish_parity_forever(parity, supervisor.redis, sleep=sleep, logger=MagicMock())

    assert parity.publish.await_count == 2
    assert parity.publish.await_args.args == (supervisor.redis,)
    assert parity.publish.await_args.kwargs == {"ttl_seconds": 180}
    assert sleep.await_args_list == [call(60), call(60)]


@pytest.mark.asyncio
async def test_parity_loop_applies_quarantine_transitions_to_pipeline_health():
    transition = (("BTC-USD", "ONE_MINUTE", True),)
    parity = AsyncMock()
    parity.run_ready.return_value = ()
    parity.drain_quarantine_transitions = MagicMock(return_value=transition)
    pipeline = MagicMock()
    pipeline.apply_parity_quarantine = AsyncMock()
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        parity_service=parity,
        sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_parity()

    pipeline.apply_parity_quarantine.assert_awaited_once_with(transition)


@pytest.mark.asyncio
async def test_supervisor_uses_one_requirement_loader_and_repair_coordinator():
    socket = BlockingSocket([])
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    requirements = {("BTC-USD", "ONE_MINUTE"): 2}
    pipeline.configure_requirements = MagicMock(return_value=requirements)
    pipeline.get_repair_requirements = MagicMock(return_value={})
    pipeline.get_gap_requirements = MagicMock(return_value=requirements)
    pipeline.get_warming_requirements = MagicMock(return_value={})
    pipeline.get_repair_fences = MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): None})
    pipeline.get_repair_gap_windows = MagicMock(return_value={})
    pipeline.apply_backfill = AsyncMock()
    requirement_loader = AsyncMock()
    subscription_index = MagicMock()
    subscription_index.requirements = requirements
    subscription_index.route_count = 1
    requirement_loader.load_subscription_index.return_value = subscription_index
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={}, deferred=(("BTC-USD", "ONE_MINUTE"),), errors={}, request_count=0,
    )
    acceptance = MagicMock()
    acceptance.restore_snapshot = AsyncMock(return_value=True)
    acceptance.publish = AsyncMock()
    redis = AsyncMock()
    redis.get.return_value = EVIDENCE_GENERATION
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=redis,
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
            {"product_id": "ETH-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=backfill,
        acceptance_tracker=acceptance,
    )

    await supervisor.start()
    for _ in range(100):
        if socket.sent:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    requirement_loader.load_subscription_index.assert_awaited_once_with(("BTC-USD", "ETH-USD"))
    assert supervisor.subscription_index is subscription_index
    pipeline.configure_requirements.assert_called_once_with(requirements)
    backfill.backfill_requirements.assert_awaited_once()
    assert backfill.backfill_requirements.await_args.args == (requirements,)
    assert backfill.backfill_requirements.await_args.kwargs["gap_windows"] == {}
    pipeline.apply_backfill.assert_awaited_once()
    acceptance.restore_snapshot.assert_awaited_once()
    assert acceptance.restore_snapshot.await_args.args == (supervisor.redis, requirements)
    assert all("ETH-USD" not in message for message in socket.sent)


@pytest.mark.asyncio
async def test_start_does_not_block_on_history_only_warmup():
    socket = BlockingSocket([])
    requirements = {("BTC-USD", "ONE_HOUR"): 100}
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.configure_requirements = MagicMock(return_value=requirements)
    pipeline.get_repair_requirements = MagicMock(return_value=requirements)
    pipeline.get_gap_requirements = MagicMock(return_value={})
    pipeline.get_warming_requirements = MagicMock(return_value=requirements)
    requirement_loader = AsyncMock()
    subscription_index = MagicMock()
    subscription_index.requirements = requirements
    subscription_index.route_count = 1
    requirement_loader.load_subscription_index.return_value = subscription_index
    backfill = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=backfill,
    )

    assert await supervisor.start() is True
    await supervisor.stop()

    backfill.backfill_requirements.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconciliation_adds_and_removes_products_without_coinbase_reload():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [expanded, initial]
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.side_effect = [expanded.requirements, initial.requirements]
    acceptance = MagicMock()
    websocket = AsyncMock()
    product_loader = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=product_loader,
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        acceptance_tracker=acceptance,
    )
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._socket_products[(0, 0)].add("BTC-USD")
    supervisor._active_websockets[(0, 0)] = websocket
    supervisor.health.register_products(("BTC-USD",))
    supervisor.health.record_connected(0, 1)
    supervisor.health.record_subscription_requested(0, ("BTC-USD",))

    async def assert_health_staged_before_send(_payload):
        message = json.loads(_payload)
        snapshot = supervisor.health.snapshot()
        expected = 2 if message["type"] == "subscribe" else 1
        assert snapshot["subscription"]["requested_products"] == expected

    websocket.send.side_effect = assert_health_staged_before_send

    assert await supervisor.reconcile_subscriptions() is True
    assert await supervisor.reconcile_subscriptions() is True

    sent = [json.loads(call.args[0]) for call in websocket.send.await_args_list]
    assert [message["channel"] for message in sent] == [
        "market_trades", "ticker", "status", "market_trades", "ticker", "status",
    ]
    assert [message["type"] for message in sent] == [
        "subscribe", "subscribe", "subscribe", "unsubscribe", "unsubscribe", "unsubscribe",
    ]
    assert all(message.get("product_ids") == ["ETH-USD"] for message in sent)
    assert supervisor._shard_products[0] == {"BTC-USD"}
    assert supervisor._socket_products[(0, 0)] == {"BTC-USD"}
    assert supervisor.health.registered_products == {"BTC-USD"}
    assert supervisor.subscription_index == initial
    assert supervisor._requirements == initial.requirements
    pipeline.replace_requirements.assert_has_awaits([
        call(expanded.requirements),
        call(initial.requirements),
    ])
    pipeline.begin_observation.assert_awaited_once_with(("ETH-USD",), observed_at=ANY)
    # Requirement changes retain accumulated evidence for surviving series
    # rather than resetting the whole window.
    acceptance.configure_series.assert_not_called()
    assert acceptance.retain_series.call_count == 2
    product_loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_subscription_deltas_reach_both_sources_with_secondary_market_trades_only():
    primary = AsyncMock()
    secondary = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
    )
    supervisor._requirements = {
        ("BTC-USD", "ONE_MINUTE"): 100,
        ("ETH-USD", "ONE_MINUTE"): 100,
    }
    supervisor._shard_products[0].add("BTC-USD")
    supervisor.health.register_products(("BTC-USD", "ETH-USD"))
    for source_id, websocket in enumerate((primary, secondary)):
        source_key = (0, source_id)
        supervisor._socket_products[source_key].add("BTC-USD")
        supervisor._active_websockets[source_key] = websocket
        supervisor.health.record_connected(0, 1, source_id=source_id)
        supervisor.health.record_subscription_requested(0, ("BTC-USD",), source_id=source_id)

    await supervisor._subscribe_missing_products()

    primary_messages = [json.loads(call.args[0]) for call in primary.send.await_args_list]
    secondary_messages = [json.loads(call.args[0]) for call in secondary.send.await_args_list]
    assert [message["channel"] for message in primary_messages] == ["market_trades", "ticker", "status"]
    assert [message["channel"] for message in secondary_messages] == ["market_trades"]
    assert all(message["product_ids"] == ["ETH-USD"] for message in primary_messages + secondary_messages)

    primary.reset_mock()
    secondary.reset_mock()
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}
    await supervisor._subscribe_missing_products()

    primary_messages = [json.loads(call.args[0]) for call in primary.send.await_args_list]
    secondary_messages = [json.loads(call.args[0]) for call in secondary.send.await_args_list]
    assert [message["type"] for message in primary_messages + secondary_messages] == [
        "unsubscribe", "unsubscribe", "unsubscribe", "unsubscribe",
    ]
    assert [message["channel"] for message in primary_messages] == ["market_trades", "ticker", "status"]
    assert [message["channel"] for message in secondary_messages] == ["market_trades"]


@pytest.mark.asyncio
async def test_subscription_deltas_attach_a_fresh_jwt_to_every_source_message():
    primary = AsyncMock()
    secondary = AsyncMock()
    jwt_provider = AsyncMock(side_effect=("first-jwt", "second-jwt", "third-jwt", "fourth-jwt"))
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        websocket_jwt_provider=jwt_provider,
    )
    supervisor._requirements = {
        ("BTC-USD", "ONE_MINUTE"): 100,
        ("ETH-USD", "ONE_MINUTE"): 100,
    }
    supervisor._shard_products[0].add("BTC-USD")
    supervisor.health.register_products(("BTC-USD", "ETH-USD"))
    for source_id, websocket in enumerate((primary, secondary)):
        source_key = (0, source_id)
        supervisor._socket_products[source_key].add("BTC-USD")
        supervisor._active_websockets[source_key] = websocket
        supervisor.health.record_connected(0, 1, source_id=source_id)
        supervisor.health.record_subscription_requested(0, ("BTC-USD",), source_id=source_id)

    await supervisor._subscribe_missing_products()

    primary_messages = [json.loads(call.args[0]) for call in primary.send.await_args_list]
    secondary_messages = [json.loads(call.args[0]) for call in secondary.send.await_args_list]
    assert {message["jwt"] for message in primary_messages} == {"first-jwt"}
    assert {message["jwt"] for message in secondary_messages} == {"second-jwt"}
    assert jwt_provider.await_count == 2
    assert all(message["product_ids"] == ["ETH-USD"] for message in primary_messages + secondary_messages)

    primary.reset_mock()
    secondary.reset_mock()
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}
    await supervisor._subscribe_missing_products()

    primary_messages = [json.loads(call.args[0]) for call in primary.send.await_args_list]
    secondary_messages = [json.loads(call.args[0]) for call in secondary.send.await_args_list]
    assert [message["type"] for message in primary_messages + secondary_messages] == [
        "unsubscribe", "unsubscribe", "unsubscribe", "unsubscribe",
    ]
    assert [message["channel"] for message in primary_messages] == ["market_trades", "ticker", "status"]
    assert [message["channel"] for message in secondary_messages] == ["market_trades"]
    assert {message["jwt"] for message in primary_messages} == {"third-jwt"}
    assert {message["jwt"] for message in secondary_messages} == {"fourth-jwt"}
    assert jwt_provider.await_count == 4


@pytest.mark.asyncio
async def test_failed_secondary_subscription_delta_retries_without_resending_primary():
    primary = AsyncMock()
    secondary = AsyncMock()
    secondary.send.side_effect = ConnectionError("secondary disconnected")
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
    )
    supervisor._requirements = {
        ("BTC-USD", "ONE_MINUTE"): 100,
        ("ETH-USD", "ONE_MINUTE"): 100,
    }
    supervisor._shard_products[0].add("BTC-USD")
    supervisor.health.register_products(("BTC-USD", "ETH-USD"))
    for source_id, websocket in enumerate((primary, secondary)):
        source_key = (0, source_id)
        supervisor._socket_products[source_key].add("BTC-USD")
        supervisor._active_websockets[source_key] = websocket
        supervisor.health.record_connected(0, 1, source_id=source_id)
        supervisor.health.record_subscription_requested(0, ("BTC-USD",), source_id=source_id)

    with pytest.raises(ConnectionError, match="secondary"):
        await supervisor._subscribe_missing_products()

    assert supervisor._socket_products[(0, 0)] == {"BTC-USD", "ETH-USD"}
    assert supervisor._socket_products[(0, 1)] == {"BTC-USD"}
    primary.reset_mock()
    secondary.reset_mock()
    secondary.send.side_effect = None

    await supervisor._subscribe_missing_products()

    primary.send.assert_not_awaited()
    secondary.send.assert_awaited_once()
    assert supervisor._socket_products[(0, 1)] == {"BTC-USD", "ETH-USD"}


@pytest.mark.asyncio
async def test_reconciliation_updates_identity_without_resetting_unchanged_public_series():
    initial = StreamSubscriptionIndex((BotStreamSubscription(
        bot_id=1,
        category_user_id=100,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "THREE_MINUTE", 100),),
        open_position_product_ids=(),
    ),))
    moved = StreamSubscriptionIndex((BotStreamSubscription(
        bot_id=1,
        category_user_id=101,
        account_id=11,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "THREE_MINUTE", 100),),
        open_position_product_ids=(),
    ),))
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = moved
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        acceptance_tracker=acceptance,
    )
    supervisor._eligible_products = ("BTC-USD",)
    supervisor.subscription_index = initial
    supervisor._requirements = {
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USD", "THREE_MINUTE"): 100,
    }
    supervisor._shard_products[0].add("BTC-USD")
    coordinator = MagicMock()
    coordinator.replace_subscription_index = AsyncMock()
    supervisor.shadow_evaluation_coordinator = coordinator

    assert await supervisor.reconcile_subscriptions() is True

    assert supervisor.subscription_index == moved
    coordinator.replace_subscription_index.assert_awaited_once_with(moved)
    assert supervisor._requirements == {
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USD", "THREE_MINUTE"): 100,
    }
    pipeline.replace_requirements.assert_not_awaited()
    pipeline.begin_observation.assert_not_awaited()
    acceptance.configure_series.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("ownership_busy", [False, True])
async def test_execution_reconciliation_keeps_live_canary_scope_and_drops_other_bots(ownership_busy):
    canary = BotStreamSubscription(
        bot_id=57,
        category_user_id=7,
        account_id=9,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 100),),
        open_position_product_ids=(),
        evaluation_enabled=True,
        new_entry_supported=True,
    )
    other = BotStreamSubscription(
        bot_id=37,
        category_user_id=9,
        account_id=11,
        strategy_type="indicator_based",
        requirements=(("ADA-BTC", "ONE_MINUTE", 100),),
        open_position_product_ids=(),
        evaluation_enabled=True,
        new_entry_supported=True,
    )
    loaded = StreamSubscriptionIndex((canary, other))
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = loaded
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = StreamSubscriptionIndex((canary,)).requirements
    coordinator = MagicMock()
    coordinator.replace_subscription_index = AsyncMock()
    controller = MagicMock()
    controller.replace_subscription_index = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            shadow_mode=False,
            execution_enabled=True,
            canary_routes=((9, 57, 7),),
        ),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        execution_evaluation_factory=MagicMock(),
        route_ownership_controller=controller,
    )
    supervisor._eligible_products = ("BTC-USD", "ADA-BTC")
    supervisor.subscription_index = StreamSubscriptionIndex((canary,))
    supervisor._requirements = StreamSubscriptionIndex((canary,)).requirements
    supervisor._shard_products[0].update({"BTC-USD"})
    supervisor.shadow_evaluation_coordinator = coordinator

    if ownership_busy:
        controller.replace_subscription_index.side_effect = RuntimeError("lease still live")
        with pytest.raises(RuntimeError, match="lease still live"):
            await supervisor.reconcile_subscriptions()
        assert supervisor.subscription_index.subscriptions == (canary,)
        controller.replace_subscription_index.side_effect = None

    assert await supervisor.reconcile_subscriptions() is False

    assert supervisor.subscription_index.subscriptions == (canary,)
    assert supervisor._requirements == StreamSubscriptionIndex((canary,)).requirements
    coordinator.replace_subscription_index.assert_not_awaited()
    assert controller.replace_subscription_index.await_count == (2 if ownership_busy else 1)
    for replacement_call in controller.replace_subscription_index.await_args_list:
        assert replacement_call.args[0].subscriptions == (canary,)
    pipeline.replace_requirements.assert_not_awaited()


@pytest.mark.asyncio
async def test_execution_reconciliation_shrinks_expanded_index_back_to_live_canary():
    canary = BotStreamSubscription(
        bot_id=57,
        category_user_id=7,
        account_id=9,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 100),),
        open_position_product_ids=(),
        evaluation_enabled=True,
        new_entry_supported=True,
    )
    other = BotStreamSubscription(
        bot_id=37,
        category_user_id=9,
        account_id=11,
        strategy_type="indicator_based",
        requirements=(("ADA-BTC", "ONE_MINUTE", 100),),
        open_position_product_ids=(),
        evaluation_enabled=True,
        new_entry_supported=True,
    )
    loaded = StreamSubscriptionIndex((canary, other))
    scoped = StreamSubscriptionIndex((canary,))
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = loaded
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = scoped.requirements
    coordinator = MagicMock()
    coordinator.replace_subscription_index = AsyncMock()
    controller = MagicMock()
    controller.replace_subscription_index = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            shadow_mode=False,
            execution_enabled=True,
            canary_routes=((9, 57, 7),),
        ),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        execution_evaluation_factory=MagicMock(),
        route_ownership_controller=controller,
    )
    supervisor._eligible_products = ("BTC-USD", "ADA-BTC")
    supervisor.subscription_index = loaded
    supervisor._requirements = loaded.requirements
    supervisor._shard_products[0].update({"BTC-USD", "ADA-BTC"})
    supervisor.shadow_evaluation_coordinator = coordinator

    assert await supervisor.reconcile_subscriptions() is True

    assert supervisor.subscription_index.subscriptions == (canary,)
    pipeline.replace_requirements.assert_awaited_once_with(scoped.requirements)
    coordinator.replace_subscription_index.assert_awaited_once_with(supervisor.subscription_index)
    controller.replace_subscription_index.assert_awaited_once_with(supervisor.subscription_index)


@pytest.mark.asyncio
@pytest.mark.parametrize("updated_lookback", [50, 200])
async def test_reconciliation_updates_lookback_without_resetting_same_series_evidence(updated_lookback):
    initial = StreamSubscriptionIndex((BotStreamSubscription(
        bot_id=1,
        category_user_id=100,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 100),),
        open_position_product_ids=(),
    ),))
    updated = StreamSubscriptionIndex((BotStreamSubscription(
        bot_id=1,
        category_user_id=100,
        account_id=10,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", updated_lookback),),
        open_position_product_ids=(),
    ),))
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = updated
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = updated.requirements
    parity = MagicMock()
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        parity_service=parity,
        acceptance_tracker=acceptance,
    )
    supervisor._eligible_products = ("BTC-USD",)
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")

    assert await supervisor.reconcile_subscriptions() is True

    pipeline.replace_requirements.assert_awaited_once_with(updated.requirements)
    parity.retain_series.assert_called_once_with({
        ("BTC-USD", "ONE_MINUTE"): CANONICAL_CLOSE_LOOKBACK,
    })
    acceptance.configure_series.assert_not_called()
    assert supervisor._requirements == updated.requirements
    assert supervisor.subscription_index == updated


@pytest.mark.asyncio
@pytest.mark.parametrize("updated_lookback", [2, 3])
async def test_lookback_reconciliation_keeps_phase_three_evidence_at_canonical_depth(updated_lookback):
    initial = _subscription_index("BTC-USD")
    initial_subscription = initial.subscriptions[0]
    initial = StreamSubscriptionIndex((BotStreamSubscription(
        bot_id=initial_subscription.bot_id,
        category_user_id=initial_subscription.category_user_id,
        account_id=initial_subscription.account_id,
        strategy_type=initial_subscription.strategy_type,
        requirements=(("BTC-USD", "ONE_MINUTE", 1),),
        open_position_product_ids=(),
    ),))
    updated = StreamSubscriptionIndex((BotStreamSubscription(
        bot_id=initial_subscription.bot_id,
        category_user_id=initial_subscription.category_user_id,
        account_id=initial_subscription.account_id,
        strategy_type=initial_subscription.strategy_type,
        requirements=(("BTC-USD", "ONE_MINUTE", updated_lookback),),
        open_position_product_ids=(),
    ),))
    checked_at = datetime.now(timezone.utc)
    evidence_started_at = checked_at - timedelta(minutes=1)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(initial.requirements)
    for start in (60, 120):
        pipeline.store.append(ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=start,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
            volume=Decimal("1"),
            trade_count=1,
        ), recorded_at=checked_at)
    acceptance = StreamAcceptanceTracker(continuity_gap_seconds=120)
    acceptance.configure_series(initial.requirements, started_at=evidence_started_at)
    acceptance.observe(degraded_series=set(), warming_series=set(), now=evidence_started_at)
    parity = CandleParityService(reference_loader=AsyncMock())
    parity.retain_series(initial.requirements, evidence_started_at=evidence_started_at)
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = updated
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        parity_service=parity,
        acceptance_tracker=acceptance,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    supervisor._eligible_products = ("BTC-USD",)
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._pending_reconnect_recoveries.add(0)
    supervisor._live_shard_generations[0] = evidence_started_at

    assert await supervisor.reconcile_subscriptions() is True
    assert acceptance.window_started_at == evidence_started_at
    assert parity.snapshot(now=checked_at)["evidence_started_at"] == evidence_started_at.isoformat()

    with patch("app.market_stream.supervisor.datetime") as supervisor_datetime:
        supervisor_datetime.now.return_value = checked_at
        with pytest.raises(asyncio.CancelledError):
            await supervisor._publish_health()

    snapshot = acceptance.snapshot(now=checked_at)
    # Strategy-history lookback changes do not reset or pause the canonical
    # two-candle Phase 3 cohort. Full strategy history is guarded separately
    # before shadow evaluation or trading consumes the route.
    assert acceptance.window_started_at == evidence_started_at
    assert parity.snapshot(now=checked_at)["evidence_started_at"] == evidence_started_at.isoformat()
    assert snapshot["gates"]["history_ready_100"] is True
    assert snapshot["evidence_accruing"] is True
    assert supervisor._pending_reconnect_recoveries == {0}
    assert supervisor._live_shard_generations == {0: evidence_started_at}


@pytest.mark.asyncio
async def test_health_loop_preserves_restart_recovery_challenge_through_warming():
    requirements = {
        ("BTC-USD", "ONE_MINUTE"): 1,
        ("BTC-USD", "ONE_HOUR"): 2,
    }
    started_at = datetime(2026, 7, 17, 12, 0, tzinfo=timezone.utc)
    original = StreamAcceptanceTracker(continuity_gap_seconds=120)
    original.configure_series(requirements, started_at=started_at)
    original.observe(degraded_series=set(), warming_series=set(), now=started_at + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=started_at + timedelta(seconds=10)))
    acceptance = StreamAcceptanceTracker(continuity_gap_seconds=120)
    await acceptance.restore_snapshot(redis, requirements, now=started_at + timedelta(seconds=15))
    parity = CandleParityService(reference_loader=AsyncMock())
    parity.retain_series(requirements, evidence_started_at=acceptance.window_started_at)
    pipeline = MagicMock()
    pipeline.get_acceptance_state = AsyncMock(return_value=(
        set(), {("BTC-USD", "ONE_HOUR")}, ({}, False),
    ))
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
        parity_service=parity,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    restored_generation = acceptance.window_started_at
    for checked_at in (started_at + timedelta(seconds=16), started_at + timedelta(seconds=21)):
        with patch("app.market_stream.supervisor.datetime") as supervisor_datetime:
            supervisor_datetime.now.return_value = checked_at
            with pytest.raises(asyncio.CancelledError):
                await supervisor._publish_health()

    # A real warming transition no longer resets the shared window/parity
    # generation: it only pauses evidence accrual while the restart challenge
    # remains blocked.
    warming = acceptance.snapshot(now=started_at + timedelta(seconds=21))
    assert warming["window_started_at"] == restored_generation.isoformat()
    assert warming["restart_recovery_pending"] is True
    assert warming["evidence_accruing"] is False
    assert parity.snapshot(now=started_at + timedelta(seconds=21))["evidence_started_at"] == (
        restored_generation.isoformat()
    )

    pipeline.get_acceptance_state.return_value = (set(), set(), ({}, False))
    ready_at = started_at + timedelta(seconds=25)
    with patch("app.market_stream.supervisor.datetime") as supervisor_datetime:
        supervisor_datetime.now.return_value = ready_at
        with pytest.raises(asyncio.CancelledError):
            await supervisor._publish_health()

    ready = acceptance.snapshot(now=ready_at)
    assert ready["window_started_at"] == restored_generation.isoformat()
    assert ready["restart_recovery_pending"] is True
    assert ready["restart_capture_next_bucket"] is True
    assert ready["evidence_accruing"] is False
    assert parity.snapshot(now=ready_at)["evidence_started_at"] == restored_generation.isoformat()


@pytest.mark.asyncio
async def test_health_loop_publishes_late_discovered_restart_recovery_gap():
    late_key = ("BTC-USD", "ONE_MINUTE")
    warming_key = ("BTC-USD", "ONE_HOUR")
    requirements = {late_key: 1, warming_key: 2}
    started_at = datetime(2026, 7, 17, 12, 0, tzinfo=timezone.utc)
    original = StreamAcceptanceTracker(continuity_gap_seconds=120)
    original.configure_series(requirements, started_at=started_at)
    original.observe(degraded_series=set(), now=started_at + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=started_at + timedelta(seconds=10)))
    acceptance = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=120)
    await acceptance.restore_snapshot(redis, requirements, now=started_at + timedelta(seconds=15))
    pipeline = MagicMock()
    pipeline.get_acceptance_state = AsyncMock(side_effect=[
        (set(), {warming_key}, ({}, False)),
        ({
            late_key
        }, {warming_key}, ({
            late_key: frozenset({int(started_at.timestamp())}),
        }, False)),
    ])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with patch("app.market_stream.supervisor.datetime") as supervisor_datetime:
        supervisor_datetime.now.return_value = started_at + timedelta(seconds=16)
        with pytest.raises(asyncio.CancelledError):
            await supervisor._publish_health()
    supervisor._acceptance_ticks = 4
    with patch("app.market_stream.supervisor.datetime") as supervisor_datetime:
        supervisor_datetime.now.return_value = started_at + timedelta(seconds=17)
        with pytest.raises(asyncio.CancelledError):
            await supervisor._publish_health()

    snapshot = acceptance.snapshot(now=started_at + timedelta(seconds=318))
    published = json.loads(next(
        call.args[1]
        for call in reversed(redis.set.await_args_list)
        if call.args[0] == ACCEPTANCE_REDIS_KEY
    ))
    assert snapshot["restart_gap_capture_pending"] is False
    assert snapshot["restart_recovery_gaps"] == ["BTC-USD|ONE_MINUTE"]
    assert snapshot["repair_sla_breach_count"] == 0
    assert published["restart_recovery_gaps"] == ["BTC-USD|ONE_MINUTE"]


@pytest.mark.asyncio
async def test_reconciliation_retries_activation_before_committing_subscription_index():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = expanded
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = expanded.requirements
    acceptance = MagicMock()
    acceptance.retain_series.side_effect = [RuntimeError("telemetry unavailable"), None]
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        acceptance_tracker=acceptance,
    )
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")

    with pytest.raises(RuntimeError, match="telemetry"):
        await supervisor.reconcile_subscriptions()
    assert supervisor.subscription_index == initial
    assert supervisor._requirements == initial.requirements

    assert await supervisor.reconcile_subscriptions() is True
    assert supervisor.subscription_index == expanded
    assert supervisor._requirements == expanded.requirements
    assert pipeline.replace_requirements.await_count == 2
    assert pipeline.begin_observation.await_count == 2
    acceptance.configure_series.assert_not_called()
    assert acceptance.retain_series.call_count == 2
    assert all(
        item.kwargs["observed_at"] is not None
        for item in acceptance.retain_series.call_args_list
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["parity", "observation"])
async def test_reconciliation_retries_each_awaited_safety_stage(failure_stage):
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = expanded
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = expanded.requirements
    parity = MagicMock()
    if failure_stage == "parity":
        pipeline.apply_parity_quarantine.side_effect = [RuntimeError("parity unavailable"), None]
    else:
        pipeline.begin_observation.side_effect = [RuntimeError("observation unavailable"), None]
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        parity_service=parity,
    )
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")

    with pytest.raises(RuntimeError, match=failure_stage):
        await supervisor.reconcile_subscriptions()
    assert supervisor.subscription_index == initial
    assert supervisor._requirements == initial.requirements

    assert await supervisor.reconcile_subscriptions() is True
    assert supervisor.subscription_index == expanded
    assert supervisor._requirements == expanded.requirements
    assert pipeline.replace_requirements.await_count == 2
    assert parity.retain_series.call_count == 2


@pytest.mark.asyncio
async def test_reconciliation_accepts_empty_index_and_unsubscribes_without_disconnect():
    initial = _subscription_index("BTC-USD")
    empty = StreamSubscriptionIndex(())
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = empty
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = {}
    acceptance = MagicMock()
    websocket = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        acceptance_tracker=acceptance,
    )
    supervisor._eligible_products = ("BTC-USD",)
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._socket_products[(0, 0)].add("BTC-USD")
    supervisor._active_websockets[(0, 0)] = websocket

    changed = await supervisor.reconcile_subscriptions()

    assert changed is True
    assert supervisor.subscription_index == empty
    assert supervisor._requirements == {}
    acceptance.clear_series.assert_called_once_with()
    messages = [json.loads(call.args[0]) for call in websocket.send.await_args_list]
    assert [message["type"] for message in messages] == ["unsubscribe", "unsubscribe", "unsubscribe"]
    assert [message["channel"] for message in messages] == ["market_trades", "ticker", "status"]
    assert supervisor._active_websockets[(0, 0)] is websocket
    assert supervisor._shard_products[0] == set()
    assert supervisor._socket_products[(0, 0)] == set()


@pytest.mark.asyncio
async def test_unchanged_reconciliation_does_not_reset_pipeline_or_acceptance():
    index = _subscription_index("BTC-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = index
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    acceptance = MagicMock()
    websocket = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        acceptance_tracker=acceptance,
    )
    supervisor._eligible_products = ("BTC-USD",)
    supervisor.subscription_index = index
    supervisor._requirements = index.requirements
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._socket_products[(0, 0)].add("BTC-USD")
    supervisor._active_websockets[(0, 0)] = websocket

    assert await supervisor.reconcile_subscriptions() is False

    pipeline.replace_requirements.assert_not_awaited()
    acceptance.configure_series.assert_not_called()
    acceptance.clear_series.assert_not_called()
    websocket.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconciliation_retries_partial_delta_send_without_reloading_coinbase_products():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = expanded
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = expanded.requirements
    websocket = AsyncMock()
    websocket.send.side_effect = [ConnectionError("lost socket")]
    product_loader = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=product_loader,
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._socket_products[(0, 0)].add("BTC-USD")
    supervisor._active_websockets[(0, 0)] = websocket
    supervisor.health.register_products(("BTC-USD",))
    supervisor.health.record_connected(0, 1)
    supervisor.health.record_subscription_requested(0, ("BTC-USD",))

    with pytest.raises(ConnectionError, match="lost socket"):
        await supervisor.reconcile_subscriptions()
    websocket.send.side_effect = None
    assert await supervisor.reconcile_subscriptions() is False

    assert websocket.send.await_count == 4
    assert supervisor._socket_products[(0, 0)] == {"BTC-USD", "ETH-USD"}
    pipeline.replace_requirements.assert_awaited_once_with(expanded.requirements)
    product_loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_periodic_reconciliation_contains_failure_until_next_interval():
    wait_for = AsyncMock(side_effect=[asyncio.TimeoutError, asyncio.CancelledError])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscription_reconcile_seconds=45),
        redis=AsyncMock(),
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        wait_for=wait_for,
    )
    supervisor.reconcile_subscriptions = AsyncMock(side_effect=RuntimeError("database unavailable"))

    with pytest.raises(asyncio.CancelledError):
        await supervisor._reconcile_subscriptions()

    supervisor.reconcile_subscriptions.assert_awaited_once_with()
    assert [item.kwargs["timeout"] for item in wait_for.await_args_list] == [45, 45]


@pytest.mark.asyncio
async def test_redis_invalidation_listener_coalesces_tenant_free_wakeups():
    sleep = AsyncMock(return_value=None)
    pubsub = FinitePubSub([
        {"type": "subscribe", "data": 1},
        None,
        {"type": "message", "channel": STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "data": "1"},
        {"type": "message", "channel": STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL, "data": "1"},
    ])
    redis = MagicMock()
    redis.pubsub.return_value = pubsub
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._listen_for_subscription_invalidations()

    pubsub.subscribe.assert_awaited_once_with(
        STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL,
        STREAM_RECOVERY_EXERCISE_CHANNEL,
    )
    assert all(item.kwargs == {"timeout": 1.0} for item in pubsub.get_message.await_args_list)
    sleep.assert_awaited_once_with(0.1)
    pubsub.aclose.assert_awaited_once_with()
    assert supervisor._subscription_invalidated.is_set()


@pytest.mark.asyncio
async def test_redis_listener_routes_recovery_exercise_without_subscription_invalidation():
    token = "a" * 32
    payload = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": token,
        "shard_id": 0,
        "requested_at": "2026-07-17T12:01:05+00:00",
    })
    pubsub = FinitePubSub([
        {"type": "message", "channel": STREAM_RECOVERY_EXERCISE_CHANNEL.encode(), "data": payload.encode()},
    ])
    redis = MagicMock()
    redis.pubsub.return_value = pubsub
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
    )
    supervisor._handle_recovery_exercise_message = AsyncMock()

    with pytest.raises(asyncio.CancelledError):
        await supervisor._listen_for_subscription_invalidations()

    supervisor._handle_recovery_exercise_message.assert_awaited_once_with(payload.encode())
    assert supervisor._subscription_invalidated.is_set() is False
    pubsub.aclose.assert_awaited_once_with()


def _ready_recovery_exercise_supervisor(*, redis=None, now=None):
    checked_at = now or datetime(2026, 7, 17, 12, 1, 5, tzinfo=timezone.utc)
    pipeline = MagicMock()
    pipeline.get_warming_requirements.return_value = {}
    pipeline.get_gap_requirements.return_value = {}
    acceptance = MagicMock()
    acceptance.window_started_at = checked_at
    acceptance.snapshot.return_value = {
        "version": ACCEPTANCE_SCHEMA_VERSION,
        "checked_at": checked_at.isoformat(),
        "restart_recovery_pending": False,
        "repair_sla_breach_count": 0,
        "degraded_series_count": 0,
        "warming_series_count": 0,
        "repaired_gap_count": 2,
        "reconnect_recovery_count": 3,
        "gates": {"history_ready_100": True},
    }
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, shadow_mode=True, execution_enabled=False),
        redis=redis or AsyncMock(),
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
        recovery_exercise_authorizer=lambda _command: True,
    )
    supervisor._requirements = {
        ("BTC-USD", "ONE_MINUTE"): 100,
        ("BTC-USD", "ONE_HOUR"): 100,
    }
    supervisor._shard_products[0].add("BTC-USD")
    websocket = MagicMock()
    websocket.close = AsyncMock()
    secondary_websocket = MagicMock()
    secondary_websocket.close = AsyncMock()
    supervisor._active_websockets[(0, 0)] = websocket
    supervisor._active_websockets[(0, 1)] = secondary_websocket
    supervisor._live_shard_generations[0] = checked_at
    supervisor.health.snapshot = MagicMock(return_value={
        "subscription": {"coverage_pct": 100.0, "redundant_coverage_pct": 100.0},
        "candle_builder": {"closed_dedup_capacity_evictions": 0},
        "shadow_evaluation": {"capture_pending": 0},
        "shards": {0: {"connected": True}},
    })
    return supervisor, websocket, checked_at


@pytest.mark.asyncio
async def test_recovery_exercise_rejects_shard_without_live_evidence_generation():
    supervisor, websocket, checked_at = _ready_recovery_exercise_supervisor()
    supervisor._live_shard_generations.clear()
    command = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": "c" * 32,
        "shard_id": 0,
        "requested_at": checked_at.isoformat(),
    })

    assert await supervisor._handle_recovery_exercise_message(command, received_at=checked_at) is False

    websocket.close.assert_not_awaited()
    result = json.loads(supervisor.redis.set.await_args.args[1])
    assert result["status"] == "rejected"
    assert result["reason"] == "shard_not_live_in_evidence_generation"


@pytest.mark.asyncio
async def test_recovery_exercise_closes_one_ready_shadow_shard_and_publishes_acceptance():
    redis = AsyncMock()
    supervisor, websocket, checked_at = _ready_recovery_exercise_supervisor(redis=redis)
    token = "a" * 32
    command = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": token,
        "shard_id": 0,
        "requested_at": checked_at.isoformat(),
    })

    accepted = await supervisor._handle_recovery_exercise_message(command, received_at=checked_at)

    assert accepted is True
    websocket.close.assert_awaited_once_with(code=1012, reason="bounded operator recovery exercise")
    assert all(socket.close.await_count == 1 for socket in supervisor._active_websockets.values())
    assert redis.set.await_count == 2
    cooldown_call, result_call = redis.set.await_args_list
    assert cooldown_call.kwargs == {"ex": 600, "nx": True}
    result_key, raw_result = result_call.args
    assert result_key.endswith(token)
    result = json.loads(raw_result)
    assert result == {
        "version": 1,
        "status": "accepted",
        "token": token,
        "shard_id": 0,
        "accepted_at": checked_at.isoformat(),
        "baseline_reconnects": 0,
        "baseline_shard_reconnects": 0,
        "baseline_repaired_gap_count": 2,
        "baseline_reconnect_recovery_count": 3,
    }
    assert result_call.kwargs == {"ex": 600}


@pytest.mark.asyncio
async def test_recovery_exercise_completion_can_overtake_socket_close_acknowledgement():
    redis = AsyncMock()
    supervisor, _websocket, checked_at = _ready_recovery_exercise_supervisor(redis=redis)
    token = "9" * 32
    command = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": token,
        "shard_id": 0,
        "requested_at": checked_at.isoformat(),
    })

    async def reconnect_during_close(close_awaitable, *, timeout):
        assert timeout == 5
        await close_awaitable
        supervisor._pending_reconnect_recoveries.add(0)
        await supervisor._record_recovered_reconnects(set(), set(), checked_at=checked_at)

    supervisor.wait_for = reconnect_during_close

    assert await supervisor._handle_recovery_exercise_message(command, received_at=checked_at) is True

    result = json.loads(redis.set.await_args.args[1])
    assert result["status"] == "completed"
    assert result["token"] == token
    assert supervisor._active_recovery_exercise is None


@pytest.mark.asyncio
async def test_recovery_exercise_rejects_second_command_during_cooldown():
    redis = AsyncMock()
    redis.set.side_effect = [True, None, False, None]
    supervisor, websocket, checked_at = _ready_recovery_exercise_supervisor(redis=redis)

    def command(token):
        return json.dumps({
            "version": 1,
            "action": "reconnect_shard",
            "token": token,
            "shard_id": 0,
            "requested_at": checked_at.isoformat(),
        })

    assert await supervisor._handle_recovery_exercise_message(
        command("d" * 32), received_at=checked_at,
    ) is True
    replacement, _replacement_websocket, _ = _ready_recovery_exercise_supervisor(redis=redis)
    assert await replacement._handle_recovery_exercise_message(
        command("e" * 32), received_at=checked_at,
    ) is False

    result = json.loads(redis.set.await_args.args[1])
    assert result["reason"] == "cooldown_active"
    websocket.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_recovery_exercise_rejects_live_capture_backlog_newer_than_health_snapshot():
    redis = AsyncMock()
    supervisor, websocket, checked_at = _ready_recovery_exercise_supervisor(redis=redis)
    supervisor.shadow_close_capture_writer = MagicMock()
    supervisor.shadow_close_capture_writer.pending_count = 1
    command = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": "8" * 32,
        "shard_id": 0,
        "requested_at": checked_at.isoformat(),
    })

    accepted = await supervisor._handle_recovery_exercise_message(command, received_at=checked_at)

    assert accepted is False
    websocket.close.assert_not_awaited()
    result = json.loads(redis.set.await_args.args[1])
    assert result["reason"] == "shadow_capture_pending"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda supervisor: supervisor.acceptance_tracker.snapshot.return_value.update(
            {"degraded_series_count": 1}
        ), "existing_gap"),
        (lambda supervisor: supervisor.candle_pipeline.get_gap_requirements.return_value.update(
            {("BTC-USD", "ONE_MINUTE"): 100}
        ), "existing_gap"),
        (lambda supervisor: supervisor.health.snapshot.return_value["subscription"].update(
            {"coverage_pct": 99.0}
        ), "subscription_coverage_incomplete"),
        (lambda supervisor: supervisor.acceptance_tracker.snapshot.return_value.update(
            {"restart_recovery_pending": True}
        ), "restart_recovery_pending"),
        (lambda supervisor: setattr(supervisor.config, "shadow_mode", False), "shadow_only"),
        (lambda supervisor: setattr(supervisor, "recovery_exercise_authorizer", lambda _command: False),
         "operator_authority_missing"),
    ],
)
async def test_recovery_exercise_rejects_unsafe_runtime_state(mutate, reason):
    redis = AsyncMock()
    supervisor, websocket, checked_at = _ready_recovery_exercise_supervisor(redis=redis)
    mutate(supervisor)
    token = "b" * 32
    command = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": token,
        "shard_id": 0,
        "requested_at": checked_at.isoformat(),
    })

    accepted = await supervisor._handle_recovery_exercise_message(command, received_at=checked_at)

    assert accepted is False
    websocket.close.assert_not_awaited()
    result = json.loads(redis.set.await_args.args[1])
    assert result["status"] == "rejected"
    assert result["reason"] == reason


@pytest.mark.asyncio
async def test_recovery_exercise_allows_warming_strategy_history():
    redis = AsyncMock()
    supervisor, websocket, checked_at = _ready_recovery_exercise_supervisor(redis=redis)
    supervisor.candle_pipeline.get_warming_requirements.return_value = {("BTC-USD", "ONE_HOUR"): 100}
    command = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": "9" * 32,
        "shard_id": 0,
        "requested_at": checked_at.isoformat(),
    })

    accepted = await supervisor._handle_recovery_exercise_message(command, received_at=checked_at)

    assert accepted is True
    websocket.close.assert_awaited_once()
    result = json.loads(redis.set.await_args.args[1])
    assert result["status"] == "accepted"


@pytest.mark.asyncio
async def test_recovery_exercise_rejects_higher_timeframe_boundary_and_stale_command():
    boundary = datetime(2026, 7, 17, 12, 59, 5, tzinfo=timezone.utc)
    redis = AsyncMock()
    supervisor, websocket, _checked_at = _ready_recovery_exercise_supervisor(redis=redis, now=boundary)
    token = "c" * 32
    command = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": token,
        "shard_id": 0,
        "requested_at": boundary.isoformat(),
    })

    assert await supervisor._handle_recovery_exercise_message(command, received_at=boundary) is False
    first = json.loads(redis.set.await_args.args[1])
    assert first["reason"] == "unsafe_timeframe_boundary"

    redis.reset_mock()
    stale = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": token,
        "shard_id": 0,
        "requested_at": (boundary - timedelta(seconds=11)).isoformat(),
    })
    assert await supervisor._handle_recovery_exercise_message(stale, received_at=boundary) is False
    second = json.loads(redis.set.await_args.args[1])
    assert second["reason"] == "stale_command"
    websocket.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_execution_component_shutdown_stops_coordinator_after_capture_writer_failure():
    supervisor = CoinbaseStreamSupervisor(StreamMarketDataConfig(enabled=True), redis=AsyncMock())
    supervisor._evaluation_components_active = True
    supervisor.shadow_close_capture_writer = MagicMock()
    supervisor.shadow_close_capture_writer.stop = AsyncMock(side_effect=RuntimeError("capture shutdown failed"))
    supervisor.shadow_evaluation_coordinator = MagicMock()
    coordinator = supervisor.shadow_evaluation_coordinator
    coordinator.stop = AsyncMock()
    supervisor.route_ownership_controller = MagicMock()
    supervisor.route_ownership_controller.stop = AsyncMock()

    with pytest.raises(RuntimeError, match="capture shutdown failed"):
        await supervisor._stop_execution_components()

    coordinator.stop.assert_awaited_once_with()
    supervisor.route_ownership_controller.stop.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_redis_invalidation_failure_retries_without_terminating_supervisor():
    sleep = AsyncMock(return_value=None)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        sleep=sleep,
    )
    supervisor._listen_for_subscription_invalidations = AsyncMock(
        side_effect=[ConnectionError("Redis unavailable"), asyncio.CancelledError],
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_subscription_invalidation_listener()

    assert supervisor._listen_for_subscription_invalidations.await_count == 2
    sleep.assert_awaited_once_with(1)


@pytest.mark.asyncio
async def test_redis_subscribe_failure_closes_pubsub_before_retry():
    pubsub = FinitePubSub([])
    pubsub.subscribe.side_effect = ConnectionError("Redis unavailable")
    redis = MagicMock()
    redis.pubsub.return_value = pubsub
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
    )

    with pytest.raises(ConnectionError, match="Redis unavailable"):
        await supervisor._listen_for_subscription_invalidations()

    pubsub.aclose.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_invalidation_during_reconciliation_runs_one_immediate_followup_pass():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
    )
    calls = 0

    async def invalidate_then_cancel():
        nonlocal calls
        calls += 1
        if calls == 1:
            supervisor.request_subscription_reconciliation()
            return True
        raise asyncio.CancelledError

    supervisor.reconcile_subscriptions = AsyncMock(side_effect=invalidate_then_cancel)
    supervisor.request_subscription_reconciliation()

    with pytest.raises(asyncio.CancelledError):
        await supervisor._reconcile_subscriptions()

    assert supervisor.reconcile_subscriptions.await_count == 2


@pytest.mark.asyncio
async def test_product_refresh_uses_shared_loader_once_and_reconciles_new_listing():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = expanded
    product_loader = AsyncMock(return_value=[
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {"product_id": "ETH-USD", "status": "online", "trading_disabled": False},
    ])
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = expanded.requirements
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=product_loader,
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD",)
    supervisor._eligible_products = ("BTC-USD",)
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")

    assert await supervisor.refresh_product_universe() is True

    product_loader.assert_awaited_once_with()
    requirement_loader.load_subscription_index.assert_awaited_once_with(("BTC-USD", "ETH-USD"))
    assert supervisor._product_universe == ("BTC-USD", "ETH-USD")
    assert supervisor._eligible_products == ("BTC-USD", "ETH-USD")


@pytest.mark.asyncio
async def test_failed_product_refresh_preserves_last_known_universe():
    product_loader = AsyncMock(side_effect=ConnectionError("Coinbase unavailable"))
    requirement_loader = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        product_loader=product_loader,
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD",)
    supervisor._eligible_products = ("BTC-USD",)

    with pytest.raises(ConnectionError, match="Coinbase"):
        await supervisor.refresh_product_universe()

    assert supervisor._product_universe == ("BTC-USD",)
    assert supervisor._eligible_products == ("BTC-USD",)
    requirement_loader.load_subscription_index.assert_not_awaited()


@pytest.mark.asyncio
async def test_product_refresh_reconciliation_failure_arms_deterministic_retry():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "BTC-USDC")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [
        ConnectionError("requirement read failed"),
        expanded,
    ]
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = expanded.requirements
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
            {
                "product_id": "BTC-USDC",
                "status": "online",
                "trading_disabled": False,
                "alias": "BTC-USD",
            },
        ]),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
    ])
    supervisor._product_universe = ("BTC-USD",)
    supervisor._eligible_products = ("BTC-USD",)
    supervisor._desired_eligible_products = ("BTC-USD",)
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")

    with pytest.raises(ConnectionError, match="requirement read"):
        await supervisor.refresh_product_universe()

    assert supervisor._subscription_invalidated.is_set()
    assert supervisor._product_plan.transport_products(("BTC-USD", "BTC-USDC")) == ("BTC-USD",)

    assert await supervisor.reconcile_subscriptions() is True
    assert supervisor._shard_products[0] == {"BTC-USD", "BTC-USDC"}
    assert supervisor._product_plan.transport_products(supervisor._shard_products[0]) == ("BTC-USD",)


@pytest.mark.asyncio
async def test_failed_product_removal_retains_alias_rest_transport_until_requirements_reconcile():
    initial = _subscription_index("BTC-USDC")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [
        ConnectionError("requirement read failed"),
        ConnectionError("requirement read failed again"),
    ]
    repair = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=1)
    parity_backfill = BoundedCandleBackfill(
        fetch_candles=AsyncMock(),
        max_requests_per_run=1,
        request_owner="parity",
    )
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=repair,
        parity_service=CandleParityService(reference_backfill=parity_backfill),
    )
    supervisor._product_plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])
    supervisor._pinned_product_transports = dict(supervisor._product_plan.logical_to_transport)
    supervisor._product_universe = supervisor._product_plan.logical_products
    supervisor._eligible_products = supervisor._product_plan.logical_products
    supervisor._desired_eligible_products = supervisor._product_plan.logical_products
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USDC")
    supervisor._configure_product_transports()

    for _ in range(2):
        with pytest.raises(ConnectionError, match="requirement read"):
            await supervisor.refresh_product_universe()
        assert repair._product_transports["BTC-USDC"] == "BTC-USD"
        assert parity_backfill._product_transports["BTC-USDC"] == "BTC-USD"

    requirement_loader.load_subscription_index.side_effect = None
    requirement_loader.load_subscription_index.return_value = StreamSubscriptionIndex(())
    pipeline.replace_requirements.return_value = {}
    assert await supervisor.reconcile_subscriptions() is True
    assert "BTC-USDC" not in repair._product_transports
    assert "BTC-USDC" not in parity_backfill._product_transports


@pytest.mark.asyncio
async def test_successful_refresh_prunes_alias_after_older_reconciliation_finishes():
    initial = _subscription_index("BTC-USDC")
    loader_started = asyncio.Event()
    release_loader = asyncio.Event()
    loader_calls = 0

    async def load_index(_products):
        nonlocal loader_calls
        loader_calls += 1
        if loader_calls == 1:
            loader_started.set()
            await release_loader.wait()
            return initial
        return StreamSubscriptionIndex(())

    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = load_index
    repair = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=1)
    parity_backfill = BoundedCandleBackfill(
        fetch_candles=AsyncMock(),
        max_requests_per_run=1,
        request_owner="parity",
    )
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = {}
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=repair,
        parity_service=CandleParityService(reference_backfill=parity_backfill),
    )
    supervisor._product_plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])
    supervisor._pinned_product_transports = dict(supervisor._product_plan.logical_to_transport)
    supervisor._product_universe = supervisor._product_plan.logical_products
    supervisor._eligible_products = supervisor._product_plan.logical_products
    supervisor._desired_eligible_products = supervisor._product_plan.logical_products
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USDC")
    supervisor._configure_product_transports()

    older = asyncio.create_task(
        supervisor.reconcile_subscriptions(eligible_products=supervisor._desired_eligible_products),
    )
    await loader_started.wait()
    refresh = asyncio.create_task(supervisor.refresh_product_universe())
    await asyncio.sleep(0)

    async def reconcile_queued_shard_plan():
        async with supervisor._reconcile_lock:
            supervisor._ensure_product_plan(supervisor._shard_products[0])

    queued_shard = asyncio.create_task(reconcile_queued_shard_plan())
    release_loader.set()

    assert await older is False
    assert await refresh is True
    await queued_shard
    assert "BTC-USDC" not in supervisor._product_plan.logical_products
    assert "BTC-USDC" not in repair._product_transports
    assert "BTC-USDC" not in parity_backfill._product_transports


@pytest.mark.asyncio
async def test_product_refresh_pins_existing_alias_transport_until_restart():
    index = _subscription_index("BTC-USDC")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = index
    websocket = AsyncMock()
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    repair = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=1)
    parity_backfill = BoundedCandleBackfill(
        fetch_candles=AsyncMock(),
        max_requests_per_run=1,
        request_owner="parity",
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
            {"product_id": "BTC-USDT", "status": "online", "trading_disabled": False},
            {
                "product_id": "BTC-USDC",
                "status": "online",
                "trading_disabled": False,
                "alias": "BTC-USDT",
            },
        ]),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=repair,
        parity_service=CandleParityService(reference_backfill=parity_backfill),
    )
    supervisor._product_plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {"product_id": "BTC-USDT", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])
    supervisor._pinned_product_transports = dict(supervisor._product_plan.logical_to_transport)
    supervisor._product_universe = supervisor._product_plan.logical_products
    supervisor._eligible_products = supervisor._product_plan.logical_products
    supervisor._desired_eligible_products = supervisor._product_plan.logical_products
    supervisor.subscription_index = index
    supervisor._requirements = index.requirements
    supervisor._shard_products[0].add("BTC-USDC")
    supervisor._socket_products[(0, 0)].add("BTC-USD")
    supervisor._source_logical_products[(0, 0)].add("BTC-USDC")
    supervisor._active_websockets[(0, 0)] = websocket
    supervisor.health.register_products(("BTC-USDC",))
    supervisor.health.record_connected(0, 1)
    supervisor.health.record_subscription_requested(0, ("BTC-USDC",))
    supervisor.health.record_subscription_confirmed(0, ("BTC-USDC",))

    assert await supervisor.refresh_product_universe() is False

    assert supervisor._product_plan.transport_products(("BTC-USDC",)) == ("BTC-USD",)
    assert repair._product_transports["BTC-USDC"] == "BTC-USD"
    assert parity_backfill._product_transports["BTC-USDC"] == "BTC-USD"
    assert supervisor._socket_products[(0, 0)] == {"BTC-USD"}
    assert supervisor.health.snapshot()["subscription"]["coverage_pct"] == 100.0
    websocket.send.assert_not_awaited()

    supervisor.product_loader.return_value = [
        {"product_id": "BTC-USD", "status": "offline", "trading_disabled": False},
        {"product_id": "BTC-USDT", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USDT",
        },
    ]
    requirement_loader.load_subscription_index.return_value = StreamSubscriptionIndex(())
    pipeline.replace_requirements.return_value = {}

    assert await supervisor.refresh_product_universe() is True

    assert "BTC-USDC" not in supervisor._product_plan.logical_products
    assert "BTC-USDC" not in repair._product_transports
    assert "BTC-USDC" not in parity_backfill._product_transports
    assert supervisor._socket_products[(0, 0)] == set()
    assert supervisor.health.requested_products(0) == ()
    assert supervisor.health.confirmed_products(0) == ()


@pytest.mark.asyncio
async def test_product_refresh_failure_is_contained_until_hourly_fallback_tick():
    sleep = AsyncMock(side_effect=[None, asyncio.CancelledError])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, product_reconcile_seconds=1800),
        redis=AsyncMock(),
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        sleep=sleep,
    )
    supervisor.refresh_product_universe = AsyncMock(side_effect=RuntimeError("cached source unavailable"))

    with pytest.raises(asyncio.CancelledError):
        await supervisor._reconcile_product_universe()

    supervisor.refresh_product_universe.assert_awaited_once_with()
    assert sleep.await_args_list == [call(1800), call(1800)]


@pytest.mark.asyncio
async def test_status_events_remove_restore_known_product_without_rest_and_ignore_stale_event():
    initial = _subscription_index("BTC-USD", "ETH-USD")
    reduced = _subscription_index("BTC-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [reduced, initial]
    product_loader = AsyncMock()
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.side_effect = [reduced.requirements, initial.requirements]
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=product_loader,
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD", "ETH-USD")
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].update(("BTC-USD", "ETH-USD"))
    event_time = datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc)

    assert await supervisor.reconcile_product_statuses((ProductStatusEvent(
        product_id="ETH-USD", status="offline", trading_disabled=True, event_time=event_time,
    ),)) is True
    assert supervisor._eligible_products == ("BTC-USD",)
    assert await supervisor.reconcile_product_statuses((ProductStatusEvent(
        product_id="ETH-USD", status="online", trading_disabled=False,
        event_time=event_time - timedelta(seconds=1),
    ),)) is False
    assert supervisor._eligible_products == ("BTC-USD",)
    assert await supervisor.reconcile_product_statuses((ProductStatusEvent(
        product_id="ETH-USD", status="online", trading_disabled=False,
        event_time=event_time + timedelta(seconds=1),
    ),)) is True
    assert supervisor._eligible_products == ("BTC-USD", "ETH-USD")
    product_loader.assert_not_awaited()
    assert requirement_loader.load_subscription_index.await_count == 2


@pytest.mark.asyncio
async def test_restart_restores_disabled_product_before_loading_bot_requirements():
    event_time = datetime.now(timezone.utc) - timedelta(minutes=5)
    status_payload = json.dumps({
        "version": 1,
        "statuses": {
            "ETH-USD": {
                "disabled": True,
                "event_time": event_time.isoformat(),
            },
        },
    })
    redis = AsyncMock()
    redis.get.side_effect = lambda key: (
        status_payload if key == "zenith:market-stream:product-status" else None
    )
    reduced = _subscription_index("BTC-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = reduced
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.configure_requirements = MagicMock(return_value=reduced.requirements)
    pipeline.get_repair_fences = MagicMock(return_value={})
    pipeline.get_repair_gap_windows = MagicMock(return_value={})
    pipeline.get_repair_requirements = MagicMock(return_value={})
    pipeline.get_gap_requirements = MagicMock(return_value={})
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={}, deferred=tuple(reduced.requirements), errors={}, request_count=0,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=redis,
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
            {"product_id": "ETH-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(BlockingSocket([])),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=backfill,
    )

    assert await supervisor.start() is True
    await supervisor.stop()

    requirement_loader.load_subscription_index.assert_awaited_once_with(("BTC-USD",))
    assert supervisor._product_universe == ("BTC-USD", "ETH-USD")
    assert supervisor._desired_eligible_products == ("BTC-USD",)
    assert supervisor._disabled_products == {"ETH-USD"}


@pytest.mark.asyncio
async def test_newer_online_status_checkpoint_prevents_permanent_product_suppression():
    redis = AsyncMock()
    offline_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    redis.get.return_value = json.dumps({
        "version": 1,
        "statuses": {
            "ETH-USD": {
                "disabled": True,
                "event_time": offline_at.isoformat(),
            },
        },
    })
    initial = _subscription_index("BTC-USD", "ETH-USD")
    reduced = _subscription_index("BTC-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = initial
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = initial.requirements
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=redis,
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD", "ETH-USD")
    supervisor._eligible_products = ("BTC-USD",)
    supervisor._desired_eligible_products = ("BTC-USD",)
    supervisor.subscription_index = reduced
    supervisor._requirements = reduced.requirements
    supervisor._shard_products[0].add("BTC-USD")

    assert await supervisor._restore_product_status_checkpoint() == 1
    assert supervisor._disabled_products == {"ETH-USD"}
    assert await supervisor.reconcile_product_statuses((ProductStatusEvent(
        product_id="ETH-USD", status="offline", trading_disabled=True,
        event_time=offline_at,
    ),)) is False
    assert await supervisor.reconcile_product_statuses((ProductStatusEvent(
        product_id="ETH-USD", status="online", trading_disabled=False,
        event_time=offline_at + timedelta(seconds=1),
    ),)) is True

    status_writes = [
        call for call in redis.set.await_args_list if call.args[0] == "zenith:market-stream:product-status"
    ]
    assert len(status_writes) == 1
    key, payload = status_writes[0].args
    assert key == "zenith:market-stream:product-status"
    assert status_writes[0].kwargs == {"ex": 7200}
    stored = json.loads(payload)
    assert stored == {
        "version": 1,
        "statuses": {
            "ETH-USD": {
                "disabled": False,
                "event_time": (offline_at + timedelta(seconds=1)).isoformat(),
            },
        },
    }


@pytest.mark.parametrize(
    "raw",
    [
        object(),
        json.dumps({"version": True, "statuses": {}}),
    ],
)
@pytest.mark.asyncio
async def test_invalid_status_checkpoint_is_ignored_in_shadow_mode(raw):
    redis = AsyncMock()
    redis.get.return_value = raw
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, execution_enabled=False),
        redis=redis,
    )
    supervisor._product_universe = ("BTC-USD",)

    assert await supervisor._restore_product_status_checkpoint() == 0
    assert supervisor._disabled_products == set()


@pytest.mark.parametrize(
    "raw",
    [
        object(),
        json.dumps({"version": True, "statuses": {}}),
    ],
)
@pytest.mark.asyncio
async def test_invalid_status_checkpoint_fails_closed_in_execution_mode(raw):
    redis = AsyncMock()
    redis.get.return_value = raw
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            shadow_mode=False,
            execution_enabled=True,
            canary_routes=((10, 41, 7),),
        ),
        redis=redis,
        execution_evaluation_factory=MagicMock(),
        route_ownership_controller=MagicMock(),
    )
    supervisor._product_universe = ("BTC-USD",)

    with pytest.raises(RuntimeError, match="product-status checkpoint is invalid"):
        await supervisor._restore_product_status_checkpoint()


@pytest.mark.asyncio
async def test_unchanged_live_status_refreshes_checkpoint_ttl_without_requirement_reconciliation():
    redis = AsyncMock()
    requirement_loader = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=redis,
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD",)
    supervisor._eligible_products = ("BTC-USD",)
    supervisor._desired_eligible_products = ("BTC-USD",)
    event_time = datetime.now(timezone.utc)

    assert await supervisor.reconcile_product_statuses((ProductStatusEvent(
        product_id="BTC-USD", status="online", trading_disabled=False, event_time=event_time,
    ),)) is False

    requirement_loader.load_subscription_index.assert_not_awaited()
    redis.set.assert_awaited_once()
    stored = json.loads(redis.set.await_args.args[1])
    assert stored["statuses"]["BTC-USD"] == {
        "disabled": False,
        "event_time": event_time.isoformat(),
    }


@pytest.mark.asyncio
async def test_status_checkpoint_prunes_removed_and_expired_products():
    current_time = datetime.now(timezone.utc)
    redis = AsyncMock()
    redis.get.return_value = json.dumps({
        "version": 1,
        "statuses": {
            "BTC-USD": {
                "disabled": True,
                "event_time": current_time.isoformat(),
            },
            "ETH-USD": {
                "disabled": True,
                "event_time": (current_time - timedelta(hours=3)).isoformat(),
            },
            "REMOVED-USD": {
                "disabled": True,
                "event_time": current_time.isoformat(),
            },
        },
    })
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
    )
    supervisor._product_universe = ("BTC-USD", "ETH-USD")

    assert await supervisor._restore_product_status_checkpoint() == 1

    assert supervisor._disabled_products == {"BTC-USD"}
    assert supervisor._status_event_times == {"BTC-USD": current_time}


@pytest.mark.asyncio
async def test_offline_status_arriving_during_product_refresh_wins_after_refresh_completes():
    initial = _subscription_index("BTC-USD", "ETH-USD")
    reduced = _subscription_index("BTC-USD")
    loader_started = asyncio.Event()
    release_loader = asyncio.Event()

    async def delayed_products():
        loader_started.set()
        await release_loader.wait()
        return [
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
            {"product_id": "ETH-USD", "status": "online", "trading_disabled": False},
        ]

    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [initial, reduced]
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = reduced.requirements
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=delayed_products,
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD", "ETH-USD")
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].update(("BTC-USD", "ETH-USD"))

    refresh = asyncio.create_task(supervisor.refresh_product_universe())
    await loader_started.wait()
    status = asyncio.create_task(supervisor.reconcile_product_statuses((ProductStatusEvent(
        product_id="ETH-USD", status="offline", trading_disabled=True,
        event_time=datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc),
    ),)))
    await asyncio.sleep(0)
    release_loader.set()
    await refresh
    await status

    assert supervisor._eligible_products == ("BTC-USD",)
    assert supervisor._disabled_products == {"ETH-USD"}


@pytest.mark.asyncio
async def test_product_refresh_preserves_newer_offline_status():
    initial = _subscription_index("BTC-USD", "ETH-USD")
    reduced = _subscription_index("BTC-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [reduced, reduced]
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = reduced.requirements
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
            {"product_id": "ETH-USD", "status": "online", "trading_disabled": False},
        ]),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD", "ETH-USD")
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].update(("BTC-USD", "ETH-USD"))

    await supervisor.reconcile_product_statuses((ProductStatusEvent(
        product_id="ETH-USD", status="offline", trading_disabled=True,
        event_time=datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc),
    ),))
    await supervisor.refresh_product_universe()

    assert supervisor._eligible_products == ("BTC-USD",)
    assert supervisor._disabled_products == {"ETH-USD"}


@pytest.mark.asyncio
async def test_failed_status_reconciliation_remains_fail_closed_for_periodic_retry():
    initial = _subscription_index("BTC-USD", "ETH-USD")
    reduced = _subscription_index("BTC-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [ConnectionError("database unavailable"), reduced]
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = reduced.requirements
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD", "ETH-USD")
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor._desired_eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].update(("BTC-USD", "ETH-USD"))

    with pytest.raises(ConnectionError, match="database unavailable"):
        await supervisor.reconcile_product_statuses((ProductStatusEvent(
            product_id="ETH-USD", status="offline", trading_disabled=True,
            event_time=datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc),
        ),))

    assert supervisor._desired_eligible_products == ("BTC-USD",)
    assert supervisor._disabled_products == {"ETH-USD"}
    assert await supervisor.reconcile_subscriptions() is True
    requirement_loader.load_subscription_index.assert_awaited_with(("BTC-USD",))


@pytest.mark.asyncio
async def test_status_message_does_not_run_reconciliation_in_shard_receive_loop():
    status = (FIXTURE_DIR / "status_update.json").read_text()
    trade = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    socket = BlockingSocket([status, trade])
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
    )
    supervisor._desired_eligible_products = ("BTC-USD", "XYZ-USD")
    supervisor.reconcile_product_statuses = AsyncMock(side_effect=ConnectionError("database unavailable"))

    task = asyncio.create_task(supervisor._run_shard(0, ("BTC-USD", "XYZ-USD")))
    for _ in range(100):
        if pipeline.process_trades.await_count >= 2:
            break
        await asyncio.sleep(0.01)

    assert task.done() is False
    supervisor.reconcile_product_statuses.assert_not_awaited()
    assert pipeline.process_trades.await_count == 2
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_status_worker_retries_failure_without_terminating():
    sleep = AsyncMock(return_value=None)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        sleep=sleep,
    )
    supervisor._desired_eligible_products = ("BTC-USD",)
    supervisor.reconcile_subscriptions = AsyncMock(
        side_effect=[ConnectionError("database unavailable"), asyncio.CancelledError],
    )
    supervisor._product_status_invalidated.set()

    with pytest.raises(asyncio.CancelledError):
        await supervisor._reconcile_pending_product_statuses()

    assert supervisor.reconcile_subscriptions.await_count == 2
    supervisor.reconcile_subscriptions.assert_awaited_with(eligible_products=("BTC-USD",))
    sleep.assert_awaited_once_with(1)


@pytest.mark.asyncio
async def test_status_worker_persists_newer_event_that_overtakes_inflight_write():
    first_write_started = asyncio.Event()
    release_first_write = asyncio.Event()
    persisted_payloads = []

    async def delayed_set(_key, payload, **_kwargs):
        persisted_payloads.append(json.loads(payload))
        if len(persisted_payloads) == 1:
            first_write_started.set()
            await release_first_write.wait()

    redis = AsyncMock()
    redis.set.side_effect = delayed_set
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD",)
    supervisor._desired_eligible_products = ("BTC-USD",)
    supervisor.reconcile_subscriptions = AsyncMock(return_value=False)
    first_time = datetime.now(timezone.utc) - timedelta(seconds=1)
    second_time = first_time + timedelta(seconds=1)

    supervisor.queue_product_statuses((ProductStatusEvent(
        product_id="BTC-USD", status="online", trading_disabled=False, event_time=first_time,
    ),))
    task = asyncio.create_task(supervisor._reconcile_pending_product_statuses())
    await first_write_started.wait()
    supervisor.queue_product_statuses((ProductStatusEvent(
        product_id="BTC-USD", status="offline", trading_disabled=True, event_time=second_time,
    ),))
    release_first_write.set()
    for _ in range(100):
        if redis.set.await_count == 2:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert redis.set.await_count == 2
    assert persisted_payloads[-1]["statuses"]["BTC-USD"] == {
        "disabled": True,
        "event_time": second_time.isoformat(),
    }
    assert supervisor._product_status_checkpoint_dirty is False


@pytest.mark.asyncio
async def test_status_worker_retries_failed_checkpoint_persistence():
    sleep = AsyncMock(return_value=None)
    redis = AsyncMock()
    redis.set.side_effect = [ConnectionError("redis unavailable"), None]
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        sleep=sleep,
    )
    supervisor._product_universe = ("BTC-USD",)
    supervisor._desired_eligible_products = ("BTC-USD",)
    supervisor.reconcile_subscriptions = AsyncMock(return_value=False)
    event_time = datetime.now(timezone.utc)
    supervisor.queue_product_statuses((ProductStatusEvent(
        product_id="BTC-USD", status="online", trading_disabled=False, event_time=event_time,
    ),))

    task = asyncio.create_task(supervisor._reconcile_pending_product_statuses())
    for _ in range(100):
        if redis.set.await_count == 2:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert redis.set.await_count == 2
    sleep.assert_awaited_once_with(1)
    assert supervisor._product_status_checkpoint_dirty is False


@pytest.mark.asyncio
async def test_offline_product_keeps_bounded_socket_watch_until_online_recovery():
    initial = _subscription_index("BTC-USD", "ETH-USD")
    reduced = _subscription_index("BTC-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [reduced, initial]
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.side_effect = [reduced.requirements, initial.requirements]
    websocket = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD", "ETH-USD")
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor._desired_eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].update(("BTC-USD", "ETH-USD"))
    supervisor._socket_products[(0, 0)].update(("BTC-USD", "ETH-USD"))
    supervisor._active_websockets[(0, 0)] = websocket
    event_time = datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc)

    supervisor.queue_product_statuses((ProductStatusEvent(
        product_id="ETH-USD", status="offline", trading_disabled=True, event_time=event_time,
    ),))
    await supervisor.reconcile_subscriptions(eligible_products=supervisor._desired_eligible_products)

    assert supervisor._desired_eligible_products == ("BTC-USD",)
    assert supervisor._shard_products[0] == {"BTC-USD", "ETH-USD"}
    assert supervisor._socket_products[(0, 0)] == {"BTC-USD", "ETH-USD"}
    websocket.send.assert_not_awaited()

    supervisor.queue_product_statuses((ProductStatusEvent(
        product_id="ETH-USD", status="online", trading_disabled=False,
        event_time=event_time + timedelta(seconds=1),
    ),))
    await supervisor.reconcile_subscriptions(eligible_products=supervisor._desired_eligible_products)

    assert supervisor._desired_eligible_products == ("BTC-USD", "ETH-USD")
    assert supervisor.subscription_index == initial
    websocket.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_product_universe_removal_prunes_offline_socket_watch():
    initial = _subscription_index("BTC-USD", "ETH-USD")
    reduced = _subscription_index("BTC-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = reduced
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.replace_requirements.return_value = reduced.requirements
    websocket = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._product_universe = ("BTC-USD", "ETH-USD")
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor._desired_eligible_products = ("BTC-USD",)
    supervisor._disabled_products = {"ETH-USD"}
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].update(("BTC-USD", "ETH-USD"))
    supervisor._socket_products[(0, 0)].update(("BTC-USD", "ETH-USD"))
    supervisor._active_websockets[(0, 0)] = websocket

    await supervisor.refresh_product_universe()

    messages = [json.loads(call.args[0]) for call in websocket.send.await_args_list]
    assert [message["type"] for message in messages] == ["unsubscribe", "unsubscribe", "unsubscribe"]
    assert [message["channel"] for message in messages] == ["market_trades", "ticker", "status"]
    assert all(message["product_ids"] == ["ETH-USD"] for message in messages)
    assert supervisor._shard_products[0] == {"BTC-USD"}
    assert supervisor._socket_products[(0, 0)] == {"BTC-USD"}
    assert supervisor._disabled_products == set()


@pytest.mark.asyncio
async def test_running_reconciliation_activates_empty_shard_without_restarting_existing_socket():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [initial, expanded]
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.configure_requirements = MagicMock(return_value=initial.requirements)
    pipeline.replace_requirements.return_value = expanded.requirements
    pipeline.get_repair_fences = MagicMock(return_value={
        ("BTC-USD", "ONE_MINUTE"): None,
    })
    pipeline.get_repair_gap_windows = MagicMock(return_value={})
    pipeline.get_repair_requirements = MagicMock(return_value={})
    pipeline.get_gap_requirements = MagicMock(return_value={})
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={}, deferred=tuple(initial.requirements), errors={}, request_count=0,
    )
    first_socket = BlockingSocket([])
    second_socket = BlockingSocket([])
    connect = MagicMock(side_effect=[SocketContext(first_socket), SocketContext(second_socket)])
    product_loader = AsyncMock(return_value=[
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {"product_id": "ETH-USD", "status": "online", "trading_disabled": False},
    ])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True, connection_shards=2, market_trade_sources=1, subscribe_delay_seconds=0.125,
        ),
        redis=AsyncMock(),
        product_loader=product_loader,
        connect=connect,
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=backfill,
    )

    await supervisor.start()
    for _ in range(100):
        if first_socket.sent:
            break
        await asyncio.sleep(0.01)
    assert await supervisor.reconcile_subscriptions() is True
    for _ in range(100):
        if second_socket.sent:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    first_sent = [json.loads(payload) for payload in first_socket.sent]
    second_sent = [json.loads(payload) for payload in second_socket.sent]
    assert all(message.get("product_ids") != ["ETH-USD"] for message in first_sent)
    assert second_sent == [{
        "type": "subscribe",
        "channel": "market_trades",
        "product_ids": ["ETH-USD"],
    }]
    assert connect.call_count == 2
    product_loader.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_reconciliation_rejects_route_capacity_before_mutating_pipeline():
    updated = MagicMock()
    updated.route_count = 5_001
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = updated
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._eligible_products = ("BTC-USD",)

    with pytest.raises(RuntimeError, match="bounded capacity"):
        await supervisor.reconcile_subscriptions()

    pipeline.replace_requirements.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconciliation_rejects_reconnect_plan_before_mutating_runtime_state():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = expanded
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            connection_shards=1,
            subscribe_chunk_size=1,
            subscribe_delay_seconds=6,
        ),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
    )
    supervisor._eligible_products = ("BTC-USD", "ETH-USD")
    supervisor.subscription_index = initial
    supervisor._requirements = initial.requirements
    supervisor._shard_products[0].add("BTC-USD")

    with pytest.raises(RuntimeError, match="five-second"):
        await supervisor.reconcile_subscriptions()

    assert supervisor.subscription_index == initial
    assert supervisor._requirements == initial.requirements
    assert supervisor._shard_products[0] == {"BTC-USD"}
    pipeline.replace_requirements.assert_not_awaited()


@pytest.mark.asyncio
async def test_supervisor_fails_closed_and_restarts_acceptance_window_when_telemetry_restore_fails():
    socket = BlockingSocket([])
    requirements = {("BTC-USD", "ONE_MINUTE"): 2}
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.configure_requirements = MagicMock(return_value=requirements)
    pipeline.get_repair_requirements = MagicMock(return_value={})
    pipeline.get_gap_requirements = MagicMock(return_value={})
    pipeline.get_acceptance_state_for = AsyncMock(return_value=(set(), set(), ({}, False)))
    pipeline.get_repair_fences = MagicMock(return_value={})
    pipeline.get_repair_gap_windows = MagicMock(return_value={})
    # latest_one_minute_closes is sync on the real pipeline; keep the mock faithful
    # so the canonical-prior seeding in start() gets an iterable, not a coroutine.
    pipeline.latest_one_minute_closes = MagicMock(return_value=())
    requirement_loader = AsyncMock()
    subscription_index = MagicMock()
    subscription_index.requirements = requirements
    subscription_index.route_count = 1
    requirement_loader.load_subscription_index.return_value = subscription_index
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={}, deferred=tuple(requirements), errors={}, request_count=0,
    )
    parity = MagicMock()
    parity.restore_snapshot = AsyncMock(side_effect=ConnectionError("redis unavailable"))
    parity.drain_quarantine_transitions.return_value = ()
    acceptance = MagicMock()
    acceptance.restore_snapshot = AsyncMock(side_effect=ValueError("malformed snapshot"))
    acceptance.publish = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=backfill,
        parity_service=parity,
        acceptance_tracker=acceptance,
    )

    assert await supervisor.start() is True
    await supervisor.stop()

    pipeline.apply_parity_quarantine.assert_awaited_once_with((("BTC-USD", "ONE_MINUTE", True),))
    acceptance.configure_series.assert_called_once()
    assert acceptance.configure_series.call_args.args == (requirements,)


@pytest.mark.asyncio
async def test_periodic_repair_failure_is_contained_until_next_tick():
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {("BTC-USD", "ONE_MINUTE"): 2}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {} if restart_only else {("BTC-USD", "ONE_MINUTE"): 2}
    )
    pipeline.get_repair_fences.return_value = {("BTC-USD", "ONE_MINUTE"): None}
    pipeline.get_repair_gap_windows.return_value = {("BTC-USD", "ONE_MINUTE"): (60, 120)}
    backfill = AsyncMock()
    backfill.backfill_requirements.side_effect = RuntimeError("temporary REST failure")
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    backfill.backfill_requirements.assert_awaited_once()
    assert backfill.backfill_requirements.await_args.kwargs["gap_windows"] == {
        ("BTC-USD", "ONE_MINUTE"): (60, 120),
    }
    assert backfill.backfill_requirements.await_args.kwargs["priority_keys"] == {
        ("BTC-USD", "ONE_MINUTE"),
    }
    assert backfill.backfill_requirements.await_args.kwargs["secondary_priority_keys"] == set()
    assert sleep.await_args.args[0] == pytest.approx(supervisor.config.repair_interval_seconds, abs=0.1)
    telemetry = supervisor.repair_telemetry()
    assert telemetry["live_gap_attempts"] == 1
    assert telemetry["live_gap_errors"] == 1
    assert telemetry["iteration_failures"] == 1
    assert telemetry["active_live_gaps"]["BTC-USD|ONE_MINUTE"]["last_outcome"] == "iteration_failed"


@pytest.mark.asyncio
async def test_active_restart_recovery_prioritizes_restart_gaps_over_other_live_repairs():
    live = ("LIVE-USD", "ONE_MINUTE")
    restart = ("RESTART-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {live: 2, restart: 2}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {restart: 2} if restart_only else {live: 2, restart: 2}
    )
    pipeline.get_repair_fences.return_value = {live: None, restart: None}
    pipeline.get_repair_gap_windows.return_value = {live: (60, 120), restart: (60, 120)}
    pipeline.get_restart_repair_prior_candles.return_value = {}
    pipeline.apply_backfill = AsyncMock(return_value={})
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={}, deferred=(live,), errors={restart: "transient REST failure"}, request_count=1,
    )
    acceptance = MagicMock()
    acceptance.restart_recovery_pending = True
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        acceptance_tracker=acceptance,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with patch("app.market_stream.repair_coordination.update_repair_backoff") as update_backoff:
        with pytest.raises(asyncio.CancelledError):
            await supervisor._repair_candles()

    assert backfill.backfill_requirements.await_args.kwargs["priority_keys"] == {restart}
    assert backfill.backfill_requirements.await_args.kwargs["secondary_priority_keys"] == {live}
    assert update_backoff.call_args.kwargs["live_gap_keys"] == {live, restart}


@pytest.mark.asyncio
async def test_pre_request_repair_failure_is_not_counted_as_a_live_gap_attempt():
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {key: 2}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: {} if restart_only else {key: 2}
    pipeline.get_repair_fences.side_effect = RuntimeError("fence snapshot unavailable")
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    telemetry = supervisor.repair_telemetry()
    supervisor.backfill.backfill_requirements.assert_not_awaited()
    assert telemetry["iteration_failures"] == 1
    assert telemetry["live_gap_attempts"] == 0
    assert telemetry["live_gap_errors"] == 0
    assert telemetry["active_live_gaps"]["BTC-USD|ONE_MINUTE"]["attempts"] == 0


@pytest.mark.asyncio
async def test_repair_telemetry_failure_cannot_reapply_backoff_or_change_result():
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {key: 1}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: {} if restart_only else {key: 1}
    pipeline.get_repair_fences.return_value = {key: None}
    pipeline.get_repair_gap_windows.return_value = {key: (60, 120)}
    pipeline.apply_backfill = AsyncMock(return_value={})
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={key: ()},
        deferred=(),
        errors={},
        request_count=1,
        coverage_windows={key: (60, 120)},
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with (
        patch("app.market_stream.repair_coordination.update_repair_backoff") as update_backoff,
        patch.object(supervisor.repair_telemetry, "_record_result", side_effect=RuntimeError("telemetry bug")),
        pytest.raises(asyncio.CancelledError),
    ):
        await supervisor._repair_candles()

    backfill.backfill_requirements.assert_awaited_once()
    pipeline.apply_backfill.assert_awaited_once()
    update_backoff.assert_called_once()
    telemetry = supervisor.repair_telemetry()
    assert telemetry["iteration_failures"] == 0
    assert telemetry["telemetry_failures"] == 1


@pytest.mark.asyncio
async def test_failure_path_telemetry_bug_cannot_terminate_repair_cadence():
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {key: 1}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: {} if restart_only else {key: 1}
    pipeline.get_repair_fences.side_effect = RuntimeError("fence snapshot unavailable")
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        sleep=sleep,
    )

    with (
        patch.object(
            supervisor.repair_telemetry,
            "_record_iteration_failure",
            side_effect=RuntimeError("telemetry bug"),
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await supervisor._repair_candles()

    sleep.assert_awaited_once()
    assert supervisor.repair_telemetry()["telemetry_failures"] == 1


@pytest.mark.asyncio
async def test_periodic_repair_prioritizes_live_gaps_before_restart_recovery():
    live = ("LIVE-USD", "ONE_MINUTE")
    restart = ("RESTART-USD", "ONE_MINUTE")
    warming = ("WARM-USD", "ONE_HOUR")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {live: 1, restart: 1, warming: 2}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {restart: 1} if restart_only else {live: 1, restart: 1}
    )
    pipeline.get_repair_fences.return_value = {live: None, restart: None, warming: None}
    pipeline.get_repair_gap_windows.return_value = {live: (60, 120), restart: (60, 120)}
    backfill = AsyncMock()
    backfill.backfill_requirements.side_effect = RuntimeError("stop after selection")
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    assert backfill.backfill_requirements.await_args.kwargs["priority_keys"] == {live}
    assert backfill.backfill_requirements.await_args.kwargs["secondary_priority_keys"] == {restart}


@pytest.mark.asyncio
async def test_new_live_gap_bypasses_inherited_warming_backoff():
    live = ("LIVE-USD", "ONE_MINUTE")
    restart = ("RESTART-USD", "ONE_MINUTE")
    warming = ("WARM-USD", "ONE_HOUR")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {live: 1, restart: 1, warming: 2}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {restart: 1} if restart_only else {live: 1, restart: 1}
    )
    pipeline.get_repair_fences.return_value = {live: None}
    pipeline.get_repair_gap_windows.return_value = {live: (60, 120)}
    pipeline.apply_backfill = AsyncMock(return_value={live: 1})
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        {}, (live,), {}, 0,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    supervisor._repair_not_before = {
        live: 10**12,
        restart: 10**12,
        warming: 10**12,
    }

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    assert backfill.backfill_requirements.await_args.args == ({live: 1},)
    assert backfill.backfill_requirements.await_args.kwargs["priority_keys"] == {live}
    assert backfill.backfill_requirements.await_args.kwargs["secondary_priority_keys"] == set()


@pytest.mark.asyncio
async def test_successful_restart_gap_confirmation_keeps_repair_cadence():
    restart = ("RESTART-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {restart: 1}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: {restart: 1}
    pipeline.get_repair_fences.return_value = {restart: None}
    pipeline.get_repair_gap_windows.return_value = {restart: (60, 120)}
    pipeline.get_restart_repair_prior_candles.return_value = {}
    pipeline.apply_backfill = AsyncMock(return_value={restart: 1})
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={restart: ()},
        deferred=(),
        errors={},
        request_count=1,
        coverage_windows={restart: (60, 120)},
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    supervisor._repair_failures[restart] = 6
    started_at = datetime.now(timezone.utc).timestamp()

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    assert supervisor._repair_failures[restart] == 7
    assert started_at + 59 <= supervisor._repair_not_before[restart] <= started_at + 61
    assert backfill.backfill_requirements.await_args.kwargs["prior_candles"] == {}


@pytest.mark.asyncio
async def test_live_repair_telemetry_distinguishes_completed_degraded_from_repaired_and_deferred():
    degraded = ("DIA-USD", "ONE_MINUTE")
    repaired = ("BTC-USD", "ONE_MINUTE")
    deferred = ("ETH-USD", "ONE_MINUTE")
    errored = ("SOL-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {
        degraded: 1, repaired: 1, deferred: 1, errored: 1,
    }
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {} if restart_only else {degraded: 1, repaired: 1, deferred: 1, errored: 1}
    )
    pipeline.get_repair_fences.return_value = {
        degraded: None, repaired: None, deferred: None, errored: None,
    }
    pipeline.get_repair_gap_windows.return_value = {
        degraded: (60, 120),
        repaired: (120, 180),
        deferred: (180, 240),
        errored: (240, 300),
    }
    pipeline.apply_backfill = AsyncMock(return_value={degraded: 1, deferred: 1, errored: 1})
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={degraded: (), repaired: ()},
        deferred=(deferred,),
        errors={errored: "Coinbase request failed"},
        request_count=3,
        coverage_windows={
            degraded: (60, 120), repaired: (120, 180), errored: (240, 300),
        },
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    telemetry = supervisor.repair_telemetry()
    live_state = telemetry["active_live_gaps"]["DIA-USD|ONE_MINUTE"]
    assert telemetry["live_gap_attempts"] == 3
    assert telemetry["live_gap_completed"] == 2
    assert telemetry["live_gap_repaired"] == 1
    assert telemetry["live_gap_still_degraded"] == 1
    assert telemetry["live_gap_errors"] == 1
    assert telemetry["live_gap_deferred"] == 1
    assert telemetry["active_live_gap_count"] == 3
    assert live_state == {
        "attempts": 1,
        "last_outcome": "completed_degraded",
        "last_attempt_at": live_state["last_attempt_at"],
        "gap_window": [60, 120],
    }
    assert telemetry["active_live_gaps"]["ETH-USD|ONE_MINUTE"]["last_outcome"] == "deferred"
    assert telemetry["active_live_gaps"]["SOL-USD|ONE_MINUTE"]["last_outcome"] == "error"


def test_repair_telemetry_bounds_and_sorts_active_live_gap_samples():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
    )
    supervisor.repair_telemetry.active = {
        (f"PAIR-{index:03d}-USD", "ONE_MINUTE"): {
            "attempts": 1,
            "last_outcome": "error",
            "last_attempt_at": "2026-07-26T03:00:00+00:00",
            "gap_window": [60, 120],
        }
        for index in reversed(range(101))
    }

    telemetry = supervisor.repair_telemetry()

    assert telemetry["active_live_gap_count"] == 101
    assert len(telemetry["active_live_gaps"]) == 100
    assert list(telemetry["active_live_gaps"])[0] == "PAIR-000-USD|ONE_MINUTE"
    assert list(telemetry["active_live_gaps"])[-1] == "PAIR-099-USD|ONE_MINUTE"


@pytest.mark.asyncio
async def test_periodic_repair_uses_owner_quota_as_soft_batch_limit():
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {key: 2}
    pipeline.get_warming_requirements.return_value = {}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: (
        {} if restart_only else {key: 2}
    )
    pipeline.get_repair_fences.return_value = {key: None}
    pipeline.get_repair_gap_windows.return_value = {key: (60, 120)}
    pipeline.apply_backfill = AsyncMock()
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={}, deferred=(key,), errors={}, request_count=0,
    )
    rest_budget = StreamRestRequestBudget(
        max_requests_per_minute=15,
        min_requests_per_minute=5,
        clock=MagicMock(return_value=100.0),
    )
    for _ in range(4):
        rest_budget.record_rate_limit()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        rest_budget=rest_budget,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    assert rest_budget.snapshot()["effective_max_requests_per_minute"] == 5
    assert "request_limit" not in backfill.backfill_requirements.await_args.kwargs
    assert backfill.backfill_requirements.await_args.kwargs["batch_request_limit"] == 1
    assert backfill.backfill_requirements.await_args.kwargs["priority_keys"] == {key}
    assert backfill.backfill_requirements.await_args.kwargs["secondary_priority_keys"] == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(("elapsed", "progress", "expected_sleep"), [
    (15.0, False, 45.0), (75.0, False, 0.0), (0.25, True, 0.75), (15.0, True, 0.0),
])
async def test_periodic_repair_interval_is_measured_from_iteration_start(elapsed, progress, expected_sleep):
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {key: 2}
    pipeline.get_gap_requirements.return_value = {key: 2}
    pipeline.get_repair_fences.return_value = {key: None}
    pipeline.get_repair_gap_windows.return_value = {key: (60, 120)}
    pipeline.apply_backfill = AsyncMock()
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={key: (_closed_candle(),)} if progress else {},
        deferred=(("ETH-USD", "ONE_MINUTE"),), errors={}, request_count=1 if progress else 0,
    )
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, repair_interval_seconds=60),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=sleep,
        monotonic=MagicMock(side_effect=[100.0, 100.0 + elapsed]),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    sleep.assert_awaited_once_with(expected_sleep)


@pytest.mark.asyncio
async def test_degraded_completed_repair_uses_backoff_instead_of_refetching_each_tick():
    requirement = {("THIN-USD", "ONE_MINUTE"): 100}
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = requirement
    pipeline.get_repair_fences.return_value = {("THIN-USD", "ONE_MINUTE"): None}
    pipeline.get_repair_gap_windows.return_value = {}
    pipeline.apply_backfill = AsyncMock(return_value=requirement)
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={("THIN-USD", "ONE_MINUTE"): (MagicMock(),)},
        deferred=(),
        errors={},
        request_count=1,
    )
    sleep_calls = 0

    async def two_ticks_then_cancel(_delay):
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 2:
            raise asyncio.CancelledError

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, repair_interval_seconds=60),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=two_ticks_then_cancel,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    backfill.backfill_requirements.assert_awaited_once()
    assert supervisor._repair_failures[("THIN-USD", "ONE_MINUTE")] == 1


@pytest.mark.asyncio
async def test_backed_off_gap_does_not_block_eligible_warming_repair():
    gap = ("GAP-USD", "ONE_MINUTE")
    warming = ("WARM-USD", "ONE_HOUR")
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {gap: 2, warming: 2}
    pipeline.get_gap_requirements.return_value = {gap: 2}
    pipeline.get_repair_fences.return_value = {warming: None}
    pipeline.get_repair_gap_windows.return_value = {}
    pipeline.apply_backfill = AsyncMock()
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={}, deferred=(warming,), errors={}, request_count=0,
    )
    checked_at = datetime.now(timezone.utc)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    supervisor._repair_not_before[gap] = checked_at.timestamp() + 3600

    with patch("app.market_stream.repair_coordination.datetime") as clock:
        clock.now.return_value = checked_at
        clock.fromtimestamp.side_effect = datetime.fromtimestamp
        with pytest.raises(asyncio.CancelledError):
            await supervisor._repair_candles()

    assert backfill.backfill_requirements.await_args.args == ({warming: 2},)
    assert backfill.backfill_requirements.await_args.kwargs["priority_keys"] == set()


@pytest.mark.asyncio
async def test_periodic_repair_clears_authoritatively_empty_old_reconnect_gap():
    key = ("QUIET-USD", "ONE_MINUTE")
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({key: 1})
    pipeline.store.mark_gap(*key, bucket_start=60)
    fetch = AsyncMock(return_value=[])
    backfill = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    fetch.assert_awaited_once_with("QUIET-USD", 0, 120, "ONE_MINUTE")
    assert pipeline.get_gap_requirements() == {}
    assert pipeline.get_warming_requirements() == {key: 1}
    assert supervisor._repair_failures[key] == 1


@pytest.mark.asyncio
async def test_periodic_repair_clears_distant_gap_anchors_from_one_bounded_page():
    key = ("QUIET-USD", "ONE_MINUTE")
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({key: 1})
    pipeline.store.mark_gap(*key, bucket_start=60)
    pipeline.store.mark_gap(*key, bucket_start=600)
    fetch = AsyncMock(return_value=[])
    backfill = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    fetch.assert_awaited_once_with("QUIET-USD", 0, 660, "ONE_MINUTE")
    assert pipeline.get_gap_requirements() == {}
    assert pipeline.get_warming_requirements() == {key: 1}


@pytest.mark.asyncio
async def test_periodic_repair_retains_unchanged_late_trade_gap_with_backoff():
    key = ("BTC-USD", "ONE_MINUTE")
    candle = ClosedCandle(
        product_id=key[0],
        timeframe=key[1],
        start=60,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
        volume=Decimal("2.5"),
        trade_count=1,
    )
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({key: 1})
    pipeline.store.append(candle)
    pipeline.store.mark_gap(*key, bucket_start=60, require_change=True)
    fetch = AsyncMock(return_value=[{
        "start": "60",
        "open": "100",
        "high": "101",
        "low": "99",
        "close": "100.5",
        "volume": "2.5",
    }])
    backfill = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=backfill,
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    supervisor._repair_failures[key] = 3
    started_at = datetime.now(timezone.utc).timestamp()

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    fetch.assert_awaited_once_with("BTC-USD", 0, 120, "ONE_MINUTE")
    assert pipeline.get_gap_requirements() == {key: 1}
    assert supervisor._repair_failures[key] == 4
    assert started_at + 59 <= supervisor._repair_not_before[key] <= started_at + 61


@pytest.mark.asyncio
async def test_settled_repair_does_not_backoff_gap_created_during_checkpoint_save():
    key = ("BTC-USD", "ONE_MINUTE")
    candle = ClosedCandle(
        product_id=key[0],
        timeframe=key[1],
        start=60,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
        volume=Decimal("2.5"),
        trade_count=1,
    )
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({key: 1})
    pipeline.store.append(candle)
    pipeline.store.mark_gap(*key, bucket_start=60, require_change=True)
    for _ in range(2):
        pipeline.store.replace_history(
            (candle,),
            recorded_at=datetime.fromtimestamp(120, tz=timezone.utc),
            repaired_starts={60},
            repaired_window=(60, 120),
        )

    checkpoint_started = asyncio.Event()
    checkpoint_release = asyncio.Event()

    async def blocking_checkpoints(_candles):
        checkpoint_started.set()
        await checkpoint_release.wait()

    pipeline._save_checkpoints = blocking_checkpoints
    fetch = AsyncMock(return_value=[{
        "start": "60",
        "open": "100",
        "high": "101",
        "low": "99",
        "close": "100.5",
        "volume": "2.5",
    }])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1),
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )
    supervisor._repair_failures[key] = 2

    repair_task = asyncio.create_task(supervisor._repair_candles())
    await checkpoint_started.wait()
    await pipeline.mark_products_gap({key[0]})
    checkpoint_release.set()

    with pytest.raises(asyncio.CancelledError):
        await repair_task

    assert pipeline.get_gap_requirements() == {key: 1}
    assert key not in supervisor._repair_failures
    assert key not in supervisor._repair_not_before


@pytest.mark.asyncio
async def test_periodic_span_repair_does_not_replace_late_trade_baseline_with_synthetic_fill():
    key = ("BTC-USD", "ONE_MINUTE")
    baseline = ClosedCandle(
        product_id=key[0],
        timeframe=key[1],
        start=60,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
        volume=Decimal("2.5"),
        trade_count=1,
    )
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({key: 2})
    pipeline.store.append(baseline)
    pipeline.store.mark_gap(*key, bucket_start=60, require_change=True)
    pipeline.store.mark_gap(*key, bucket_start=120)
    fetch = AsyncMock(return_value=[
        {
            "start": "0",
            "open": "90",
            "high": "90",
            "low": "90",
            "close": "90",
            "volume": "1",
        },
        {
            "start": "120",
            "open": "110",
            "high": "111",
            "low": "109",
            "close": "110.5",
            "volume": "1",
        },
    ])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1),
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    fetch.assert_awaited_once_with("BTC-USD", 0, 180, "ONE_MINUTE")
    assert pipeline.store.get_history(*key)[0] == baseline
    assert pipeline.store.get_gap_bucket_window(*key) == (60, 120)
    assert pipeline.get_gap_requirements() == {key: 2}


def test_settled_unchanged_repair_clears_backoff_for_new_gap_generation():
    key = ("THIN-USD", "ONE_MINUTE")
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, repair_interval_seconds=60),
        redis=AsyncMock(),
        candle_pipeline=MagicMock(),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
    )
    checked_at = MagicMock()
    checked_at.timestamp.return_value = 1_000

    supervisor._repair_failures[key] = 2
    supervisor._repair_not_before[key] = 900
    update_repair_backoff(
        {key}, {}, failures=supervisor._repair_failures, not_before=supervisor._repair_not_before,
        interval_seconds=supervisor.config.repair_interval_seconds, checked_at=checked_at,
    )

    assert key not in supervisor._repair_failures
    assert key not in supervisor._repair_not_before


def test_live_gap_backoff_stays_at_repair_cadence_while_restart_gap_backs_off():
    live = ("LIVE-USD", "ONE_MINUTE")
    restart = ("RESTART-USD", "ONE_MINUTE")
    checked_at = MagicMock()
    checked_at.timestamp.return_value = 1_000
    failures = {live: 3, restart: 3}
    not_before = {}

    update_repair_backoff(
        {live, restart}, {live: 1, restart: 1},
        failures=failures, not_before=not_before,
        interval_seconds=60, checked_at=checked_at,
        live_gap_keys={live},
    )

    assert failures == {live: 4, restart: 4}
    assert not_before[live] == 1_060
    assert not_before[restart] == 1_480


def test_due_repair_selection_gates_quiet_live_gaps_behind_backoff():
    live = ("LIVE-USD", "ONE_MINUTE")
    quiet = ("QUIET-BTC", "ONE_MINUTE")
    stale = ("STALE-USD", "ONE_MINUTE")
    pending = {live: 5, quiet: 5, stale: 5}

    selected = select_due_repairs(
        pending, live_gap_keys={live, quiet}, quiet_keys={quiet},
        not_before={quiet: 2_000.0, stale: 500.0}, now_timestamp=1_000.0,
    )

    assert selected == {live: 5, stale: 5}


def test_quiet_live_gap_backs_off_while_active_live_gap_stays_at_cadence():
    quiet = ("QUIET-BTC", "ONE_MINUTE")
    live = ("LIVE-USD", "ONE_MINUTE")
    checked_at = MagicMock()
    checked_at.timestamp.return_value = 1_000
    failures = {quiet: 3, live: 3}
    not_before = {}

    update_repair_backoff(
        {quiet, live}, {quiet: 1, live: 1},
        failures=failures, not_before=not_before,
        interval_seconds=60, checked_at=checked_at,
        live_gap_keys={quiet, live}, quiet_keys={quiet},
    )

    assert failures == {quiet: 4, live: 4}
    assert not_before[live] == 1_060
    assert not_before[quiet] == 1_480


@pytest.mark.asyncio
async def test_repair_requirement_failure_is_contained_until_next_tick():
    pipeline = MagicMock()
    pipeline.get_repair_requirements.side_effect = RuntimeError("store unavailable")
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    assert sleep.await_args.args[0] == pytest.approx(supervisor.config.repair_interval_seconds, abs=0.1)


@pytest.mark.asyncio
async def test_start_rejects_empty_eligible_product_universe():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[]),
        connect=AsyncMock(),
    )

    with pytest.raises(RuntimeError, match="eligible"):
        await supervisor.start()


@pytest.mark.asyncio
@pytest.mark.parametrize("execution", [False, True])
async def test_start_waits_for_future_bot_requirements_when_index_is_initially_empty(execution):
    empty = StreamSubscriptionIndex(())
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = empty
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.configure_requirements = MagicMock(return_value={})
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True, connection_shards=2, shadow_mode=not execution, execution_enabled=execution,
        ),
        redis=AsyncMock(get=AsyncMock(return_value=None)),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        acceptance_tracker=acceptance,
        execution_evaluation_factory=MagicMock(return_value=AsyncMock()) if execution else None,
        route_ownership_controller=AsyncMock() if execution else None,
    )

    assert await supervisor.start() is True
    await supervisor.stop()

    pipeline.configure_requirements.assert_called_once_with({})
    pipeline.restore.assert_awaited_once_with((), started_at=ANY)
    supervisor.backfill.backfill_requirements.assert_not_awaited()
    acceptance.clear_series.assert_called_once_with()


@pytest.mark.asyncio
async def test_start_configures_repair_from_the_pinned_alias_plan():
    empty = StreamSubscriptionIndex(())
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = empty
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.configure_requirements = MagicMock(return_value={})
    # latest_one_minute_closes is sync on the real pipeline; keep the mock faithful
    # so the canonical-prior seeding in start() gets an iterable, not a coroutine.
    pipeline.latest_one_minute_closes = MagicMock(return_value=())
    repair = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=1)
    parity_backfill = BoundedCandleBackfill(
        fetch_candles=AsyncMock(),
        max_requests_per_run=1,
        request_owner="parity",
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
            {
                "product_id": "BTC-USDC",
                "status": "online",
                "trading_disabled": False,
                "alias": "BTC-USD",
            },
        ]),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=repair,
        parity_service=CandleParityService(reference_backfill=parity_backfill),
    )

    assert await supervisor.start() is True
    await supervisor.stop()

    assert repair._product_transports == {
        "BTC-USD": "BTC-USD",
        "BTC-USDC": "BTC-USD",
    }
    assert parity_backfill._product_transports == repair._product_transports


@pytest.mark.asyncio
async def test_start_rejects_subscription_plan_over_five_seconds():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            connection_shards=1,
            subscribe_chunk_size=1,
            subscribe_delay_seconds=10,
        ),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
            {"product_id": "ETH-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=AsyncMock(),
    )

    with pytest.raises(RuntimeError, match="five-second"):
        await supervisor.start()


@pytest.mark.asyncio
async def test_alias_pairs_share_one_transport_subscription_and_keep_logical_health():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.process_trades.return_value = ()
    snapshot = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    socket = BlockingSocket([snapshot])

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, market_trade_sources=1, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        connect=lambda _endpoint: SocketContext(socket),
        candle_pipeline=pipeline,
    )
    supervisor._product_plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])
    supervisor._desired_eligible_products = ("BTC-USD", "BTC-USDC")

    task = asyncio.create_task(supervisor._run_shard(0, ("BTC-USD", "BTC-USDC"), source_id=0))
    for _ in range(100):
        if pipeline.process_trades.await_count:
            break
        await asyncio.sleep(0.01)

    sent = [json.loads(payload) for payload in socket.sent]
    product_messages = [message for message in sent if "product_ids" in message]
    assert [message["channel"] for message in product_messages] == ["market_trades", "ticker", "status"]
    assert all(message["product_ids"] == ["BTC-USD"] for message in product_messages)
    assert all("BTC-USDC" not in message.get("product_ids", ()) for message in sent)
    processed = pipeline.process_trades.await_args
    assert [trade.product_id for trade in processed.args[0]] == ["BTC-USD", "BTC-USDC"]
    assert processed.kwargs["product_ids"] == ("BTC-USD", "BTC-USDC")
    assert supervisor.health.snapshot()["subscription"]["coverage_pct"] == 100.0

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_alias_reconciliation_changes_logical_coverage_without_transport_churn():
    websocket = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
    )
    supervisor._product_plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._socket_products[(0, 0)].add("BTC-USD")
    supervisor._source_logical_products[(0, 0)].add("BTC-USD")
    supervisor._source_live_trade_products[(0, 0)].add("BTC-USD")
    supervisor._active_websockets[(0, 0)] = websocket
    supervisor.health.register_products(("BTC-USD",))
    supervisor.health.record_connected(0, 1)
    supervisor.health.record_subscription_requested(0, ("BTC-USD",))
    supervisor.health.record_message(
        parse_coinbase_message((FIXTURE_DIR / "market_trades_snapshot.json").read_text()),
        received_at=datetime.now(timezone.utc),
        shard_id=0,
    )

    supervisor._requirements[("BTC-USDC", "ONE_MINUTE")] = 100
    await supervisor._subscribe_missing_products()

    assert supervisor._socket_products[(0, 0)] == {"BTC-USD"}
    assert supervisor._source_logical_products[(0, 0)] == {"BTC-USD", "BTC-USDC"}
    assert supervisor.health.requested_products(0) == ("BTC-USD", "BTC-USDC")
    assert supervisor.health.snapshot()["subscription"]["coverage_pct"] == 100.0
    websocket.send.assert_not_awaited()

    supervisor._requirements = {("BTC-USDC", "ONE_MINUTE"): 100}
    await supervisor._subscribe_missing_products()

    assert supervisor._socket_products[(0, 0)] == {"BTC-USD"}
    assert supervisor._source_logical_products[(0, 0)] == {"BTC-USDC"}
    assert supervisor._source_live_trade_products[(0, 0)] == set()
    assert supervisor.health.requested_products(0) == ("BTC-USDC",)
    websocket.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_connection_handshakes_are_serialized_before_message_consumption():
    first_send_started = asyncio.Event()
    release_first_send = asyncio.Event()
    connect_calls = []

    class GatedSocket(BlockingSocket):
        async def send(self, payload):
            first_send_started.set()
            await release_first_send.wait()
            await super().send(payload)

    sockets = (
        GatedSocket([(FIXTURE_DIR / "subscriptions.json").read_text()]),
        BlockingSocket([(FIXTURE_DIR / "subscriptions.json").read_text()]),
    )

    def connect(_endpoint):
        socket = sockets[len(connect_calls)]
        connect_calls.append(socket)
        return SocketContext(socket)

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            connection_shards=1,
            market_trade_sources=2,
            subscribe_delay_seconds=0.125,
        ),
        redis=AsyncMock(),
        connect=connect,
        candle_pipeline=AsyncMock(
            configure_product_transports=MagicMock(),
            history_buffer_depth=None,
            history_last_flush_age_seconds=None,
            history_last_cycle_complete_age_seconds=None,
        ),
    )
    first = asyncio.create_task(supervisor._run_shard(0, ("BTC-USD",), source_id=0))
    await first_send_started.wait()
    second = asyncio.create_task(supervisor._run_shard(0, ("BTC-USD",), source_id=1))
    await asyncio.sleep(0)

    assert connect_calls == [sockets[0]]
    assert supervisor.candle_pipeline.set_close_source_active.await_args_list == [
        call((0, 0), active=True),
    ]

    release_first_send.set()
    for _ in range(100):
        if len(connect_calls) == 2:
            break
        await asyncio.sleep(0.01)

    assert connect_calls == list(sockets)
    first.cancel()
    second.cancel()
    for task in (first, second):
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_run_launches_all_primary_sources_before_redundant_sources():
    started = []
    all_started = asyncio.Event()

    async def record_shard_start(shard_id, products=None, *, source_id=0):
        started.append((shard_id, source_id))
        if len(started) == 6:
            all_started.set()
        await asyncio.Event().wait()

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=3, market_trade_sources=2),
        redis=AsyncMock(),
    )
    supervisor._run_shard = record_shard_start
    supervisor._publish_health = AsyncMock(side_effect=asyncio.CancelledError)
    supervisor._reconcile_pending_product_statuses = AsyncMock(side_effect=asyncio.CancelledError)
    task = asyncio.create_task(supervisor._run())
    await all_started.wait()

    assert started == [(0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (2, 1)]

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_shard_reconnects_with_bounded_backoff_after_connection_failure():
    socket = BlockingSocket([(FIXTURE_DIR / "subscriptions.json").read_text()])
    contexts = iter([FailingSocketContext(), SocketContext(socket)])
    delays = []

    async def record_sleep(delay):
        delays.append(delay)

    acceptance = MagicMock()
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125, reconnect_max_seconds=5),
        redis=AsyncMock(),
        product_loader=AsyncMock(),
        connect=lambda _endpoint: next(contexts),
        sleep=record_sleep,
        jitter=lambda _low, _high: 1.0,
        acceptance_tracker=acceptance,
        candle_pipeline=pipeline,
    )
    acceptance.window_started_at = datetime(2026, 7, 13, tzinfo=timezone.utc)
    task = asyncio.create_task(supervisor._run_shard(0, ("BTC-USD",)))
    for _ in range(100):
        if supervisor._active_websockets:
            break
        await asyncio.sleep(0.01)
    assert supervisor._pending_reconnect_recoveries == set()
    acceptance.record_reconnect_recovery.assert_not_called()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert delays[0] == 1.0
    assert max(delays) <= 5
    assert supervisor.health.snapshot()["reconnects"] == 1
    assert socket.closed is True
    pipeline.begin_observation.assert_awaited_once_with(
        ("BTC-USD",), observed_at=ANY, planned_restart=True,
    )


@pytest.mark.asyncio
async def test_reconnect_recovery_requires_prior_live_connection_in_same_generation():
    first = FiniteMessageSocket([(FIXTURE_DIR / "subscriptions.json").read_text()])
    second = BlockingSocket([(FIXTURE_DIR / "subscriptions.json").read_text()])
    contexts = iter([SocketContext(first), SocketContext(second)])
    acceptance = MagicMock()
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    acceptance.window_started_at = datetime(2026, 7, 13, tzinfo=timezone.utc)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        connect=lambda _endpoint: next(contexts),
        sleep=AsyncMock(),
        acceptance_tracker=acceptance,
        candle_pipeline=pipeline,
    )
    task = asyncio.create_task(supervisor._run_shard(0, ("BTC-USD",)))
    for _ in range(100):
        if supervisor._pending_reconnect_recoveries:
            break
        await asyncio.sleep(0.01)

    assert supervisor._pending_reconnect_recoveries == {0}
    assert pipeline.begin_observation.await_count == 2
    assert pipeline.begin_observation.await_args_list[0].kwargs["planned_restart"] is True
    assert pipeline.begin_observation.await_args_list[1].kwargs["planned_restart"] is False
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_short_lived_connections_back_off_exponentially_until_valid_message():
    backoffs = []

    async def record_sleep(delay):
        if delay >= 1:
            backoffs.append(delay)
            if len(backoffs) == 3:
                raise asyncio.CancelledError

    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125, reconnect_max_seconds=5),
        redis=AsyncMock(),
        product_loader=AsyncMock(),
        connect=lambda _endpoint: SocketContext(ClosingSocket([])),
        sleep=record_sleep,
        jitter=lambda _low, _high: 1.0,
        acceptance_tracker=acceptance,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_shard(0, ("BTC-USD",))

    assert backoffs == [1.0, 2.0, 4.0]
    acceptance.record_reconnect_recovery.assert_not_called()


@pytest.mark.asyncio
async def test_reconnect_recovery_waits_for_its_shard_requirements_and_live_coverage():
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=3),
        redis=AsyncMock(),
        acceptance_tracker=acceptance,
    )
    supervisor._requirements = {
        ("BTC-USD", "ONE_MINUTE"): 100,
        ("ETH-USD", "ONE_MINUTE"): 100,
    }
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._shard_products[1].add("ETH-USD")
    supervisor._shard_products[2].add("STALE-USD")
    supervisor._active_websockets[(0, 0)] = MagicMock()
    supervisor._active_websockets[(1, 0)] = MagicMock()
    supervisor._active_websockets[(2, 0)] = MagicMock()
    supervisor._active_websockets[(0, 1)] = MagicMock()
    supervisor._active_websockets[(1, 1)] = MagicMock()
    supervisor._pending_reconnect_recoveries = {0, 1, 2}
    supervisor._active_recovery_exercise = {
        "version": 1,
        "status": "accepted",
        "token": "f" * 32,
        "shard_id": 1,
    }
    supervisor.health.register_products(("BTC-USD", "ETH-USD"))
    subscription_message = parse_coinbase_message((FIXTURE_DIR / "subscriptions.json").read_text())
    for shard_id, product_id in enumerate(("BTC-USD", "ETH-USD")):
        for source_id in (0, 1):
            supervisor.health.record_connected(shard_id, 1, source_id=source_id)
            supervisor.health.record_subscription_requested(shard_id, (product_id,), source_id=source_id)
            supervisor.health.record_message(
                subscription_message,
                received_at=datetime.now(timezone.utc),
                shard_id=shard_id,
                source_id=source_id,
            )

    await supervisor._record_recovered_reconnects({("BTC-USD", "ONE_MINUTE")}, set())

    assert supervisor._pending_reconnect_recoveries == {0, 2}
    acceptance.record_reconnect_recovery.assert_called_once_with({"ETH-USD"}, observed_at=ANY)
    completed = json.loads(supervisor.redis.set.await_args.args[1])
    assert completed["status"] == "completed"
    assert completed["token"] == "f" * 32
    assert completed["shard_id"] == 1
    assert supervisor._active_recovery_exercise is None
    await supervisor._record_recovered_reconnects(set(), set())
    assert acceptance.record_reconnect_recovery.call_count == 2
    assert supervisor._pending_reconnect_recoveries == {2}


@pytest.mark.asyncio
async def test_recovery_exercise_completion_retries_after_redis_failure():
    redis = AsyncMock()
    redis.set.side_effect = [ConnectionError("redis unavailable"), None]
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        acceptance_tracker=MagicMock(),
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._active_websockets[(0, 0)] = MagicMock()
    supervisor._active_websockets[(0, 1)] = MagicMock()
    supervisor._pending_reconnect_recoveries = {0}
    supervisor._active_recovery_exercise = {
        "version": 1,
        "status": "accepted",
        "token": "a" * 32,
        "shard_id": 0,
    }
    supervisor.health.snapshot = MagicMock(return_value={
        "subscription": {"coverage_pct": 100.0, "redundant_coverage_pct": 100.0},
    })

    await supervisor._record_recovered_reconnects(set(), set())
    await supervisor._record_recovered_reconnects(set(), set())

    assert redis.set.await_count == 2
    assert supervisor._active_recovery_exercise is None
    assert supervisor._pending_recovery_exercise_completion is None
    supervisor.acceptance_tracker.record_reconnect_recovery.assert_called_once_with({"BTC-USD"}, observed_at=ANY)


@pytest.mark.asyncio
async def test_unconfirmed_source_disconnect_does_not_create_false_gap():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125, reconnect_max_seconds=5),
        redis=AsyncMock(),
        product_loader=AsyncMock(),
        connect=lambda _endpoint: SocketContext(ClosingSocket([])),
        sleep=AsyncMock(side_effect=asyncio.CancelledError),
        candle_pipeline=pipeline,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_shard(0, ("BTC-USD",))

    pipeline.quarantine_products.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_source_disconnect_does_not_quarantine_when_alternate_is_confirmed():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    acknowledgement_raw = (FIXTURE_DIR / "subscriptions.json").read_text()

    async def cancel_reconnect(delay):
        if delay > 0.2:
            raise asyncio.CancelledError

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125, reconnect_max_seconds=5),
        redis=AsyncMock(),
        product_loader=AsyncMock(),
        connect=lambda _endpoint: SocketContext(FiniteMessageSocket([acknowledgement_raw])),
        sleep=cancel_reconnect,
        candle_pipeline=pipeline,
    )
    supervisor.health.register_products(("BTC-USD",))
    supervisor.health.record_connected(0, 1, source_id=1)
    supervisor.health.record_subscription_requested(0, ("BTC-USD",), source_id=1)
    supervisor.health.record_message(
        parse_coinbase_message(acknowledgement_raw),
        received_at=datetime.now(timezone.utc),
        shard_id=0,
        source_id=1,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_shard(0, ("BTC-USD",), source_id=0)

    pipeline.begin_observation.assert_not_awaited()
    pipeline.quarantine_products.assert_not_awaited()
    assert pipeline.set_close_source_active.await_args_list == [
        call((0, 0), active=True),
        call((0, 0), active=False),
    ]
    assert supervisor.health.snapshot()["subscription"]["coverage_pct"] == 100.0


@pytest.mark.asyncio
async def test_last_confirmed_source_disconnect_quarantines_exactly_once():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )

    async def cancel_reconnect(delay):
        if delay > 0.2:
            raise asyncio.CancelledError

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125, reconnect_max_seconds=5),
        redis=AsyncMock(),
        product_loader=AsyncMock(),
        connect=lambda _endpoint: SocketContext(FiniteMessageSocket([
            (FIXTURE_DIR / "subscriptions.json").read_text(),
        ])),
        sleep=cancel_reconnect,
        candle_pipeline=pipeline,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_shard(0, ("BTC-USD",), source_id=0)

    pipeline.quarantine_products.assert_awaited_once_with(
        ("BTC-USD",), observed_at=ANY, reconnect_recovery=True,
    )


@pytest.mark.asyncio
async def test_source_sequence_gap_uses_confirmed_alternate_without_marking_product_gap():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.process_trades.return_value = ()
    snapshot = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    gap_payload = json.loads((FIXTURE_DIR / "market_trades_update_multiple.json").read_text())
    gap_payload["sequence_num"] = 103

    async def cancel_reconnect(delay):
        if delay > 0.2:
            raise asyncio.CancelledError

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        connect=lambda _endpoint: SocketContext(FiniteMessageSocket([snapshot, json.dumps(gap_payload)])),
        sleep=cancel_reconnect,
        candle_pipeline=pipeline,
    )
    supervisor.health.register_products(("BTC-USD",))
    supervisor.health.record_connected(0, 1, source_id=1)
    supervisor.health.record_subscription_requested(0, ("BTC-USD",), source_id=1)
    supervisor.health.record_message(
        parse_coinbase_message(snapshot), received_at=datetime.now(timezone.utc), shard_id=0, source_id=1,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_shard(0, ("BTC-USD",), source_id=0)

    pipeline.mark_products_gap.assert_not_awaited()
    pipeline.quarantine_products.assert_not_awaited()
    assert supervisor.health.snapshot()["subscription"]["coverage_pct"] == 100.0


@pytest.mark.asyncio
async def test_last_source_sequence_gap_quarantines_partial_bucket_exactly_once():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.process_trades.return_value = ()
    snapshot = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    gap_payload = json.loads((FIXTURE_DIR / "market_trades_update_multiple.json").read_text())
    gap_payload["sequence_num"] = 103

    async def cancel_reconnect(delay):
        if delay > 0.2:
            raise asyncio.CancelledError

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, market_trade_sources=1, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        connect=lambda _endpoint: SocketContext(FiniteMessageSocket([snapshot, json.dumps(gap_payload)])),
        sleep=cancel_reconnect,
        candle_pipeline=pipeline,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_shard(0, ("BTC-USD",), source_id=0)

    pipeline.quarantine_products.assert_awaited_once_with(("BTC-USD",), observed_at=ANY)
    pipeline.quarantine_buckets.assert_not_awaited()
    pipeline.mark_products_gap.assert_not_awaited()


@pytest.mark.asyncio
async def test_uncovered_exchange_snapshot_quarantines_its_own_partial_minute_once():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
    )
    message = parse_coinbase_message(json.dumps({
        "type": "last_match",
        "trade_id": 42,
        "product_id": "BTC-USD",
        "price": "100",
        "size": "1",
        "side": "buy",
        "time": "2026-08-09T14:01:30Z",
        "sequence": 1,
    }))
    observed_at = datetime(2026, 8, 9, 14, 1, 45, tzinfo=timezone.utc)

    await supervisor.quarantine_uncovered_snapshot_buckets(
        message,
        source_key=(0, 0),
        observed_at=observed_at,
    )
    await supervisor.quarantine_uncovered_snapshot_buckets(
        message,
        source_key=(0, 0),
        observed_at=observed_at,
    )

    pipeline.quarantine_buckets.assert_awaited_once_with(
        {("BTC-USD", int(datetime(2026, 8, 9, 14, 1, tzinfo=timezone.utc).timestamp()))},
    )


@pytest.mark.asyncio
async def test_startup_first_live_trade_quarantines_its_partial_minute():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
    )
    supervisor._startup_first_live_products.add("BTC-USD")
    observed_at = datetime(2026, 8, 9, 14, 1, 45, tzinfo=timezone.utc)
    message = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "timestamp": "2026-08-09T14:01:45Z",
        "sequence_num": 1,
        "events": [{
            "type": "update",
            "trades": [{
                "trade_id": "42",
                "product_id": "BTC-USD",
                "price": "100",
                "size": "1",
                "side": "BUY",
                "time": "2026-08-09T14:01:30Z",
            }],
        }],
    }))

    quarantined = await supervisor.quarantine_startup_first_live_buckets(
        message,
        source_key=(0, 0),
        observed_at=observed_at,
    )

    pipeline.quarantine_buckets.assert_awaited_once_with(
        {("BTC-USD", int(observed_at.timestamp() // 60) * 60)},
        restart=True,
    )
    assert supervisor._startup_first_live_products == set()
    assert quarantined == {("BTC-USD", int(observed_at.timestamp() // 60) * 60)}
    assert supervisor._startup_quarantined_acceptance_buckets == quarantined

    later_source = await supervisor.quarantine_startup_first_live_buckets(
        message,
        source_key=(0, 1),
        observed_at=observed_at,
    )

    assert later_source == set()
    assert supervisor._startup_quarantined_acceptance_buckets == quarantined


@pytest.mark.asyncio
async def test_startup_first_live_trade_quarantines_its_event_minute_after_delivery_delay():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        acceptance_tracker=acceptance,
    )
    supervisor._startup_first_live_products.add("BTC-USD")
    observed_at = datetime(2026, 8, 9, 14, 2, 5, tzinfo=timezone.utc)
    event_at = datetime(2026, 8, 9, 14, 1, 45, tzinfo=timezone.utc)
    message = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "timestamp": observed_at.isoformat().replace("+00:00", "Z"),
        "sequence_num": 1,
        "events": [{
            "type": "update",
            "trades": [{
                "trade_id": "42",
                "product_id": "BTC-USD",
                "price": "100",
                "size": "1",
                "side": "BUY",
                "time": event_at.isoformat().replace("+00:00", "Z"),
            }],
        }],
    }))

    quarantined = await supervisor.quarantine_startup_first_live_buckets(
        message,
        source_key=(0, 0),
        observed_at=observed_at,
    )

    pipeline.quarantine_buckets.assert_awaited_once_with(
        {("BTC-USD", int(event_at.timestamp() // 60) * 60)},
        restart=True,
    )
    acceptance.record_initial_restart_buckets.assert_called_once_with((
        ("BTC-USD", "ONE_MINUTE", int(event_at.timestamp() // 60) * 60),
    ))
    assert supervisor._startup_first_live_products == set()
    assert quarantined == {("BTC-USD", int(event_at.timestamp() // 60) * 60)}


@pytest.mark.asyncio
async def test_startup_first_live_trade_keeps_bucket_when_alternate_was_live_before_it():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
    )
    supervisor._startup_first_live_products.add("BTC-USD")
    supervisor._active_websockets[(0, 1)] = MagicMock()
    supervisor._source_logical_products[(0, 1)] = {"BTC-USD"}
    supervisor._source_first_live_trade_buckets[(0, 1)]["BTC-USD"] = int(
        datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc).timestamp()
    )
    observed_at = datetime(2026, 8, 9, 14, 1, 45, tzinfo=timezone.utc)
    message = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "timestamp": "2026-08-09T14:01:45Z",
        "sequence_num": 1,
        "events": [{
            "type": "update",
            "trades": [{
                "trade_id": "42",
                "product_id": "BTC-USD",
                "price": "100",
                "size": "1",
                "side": "BUY",
                "time": "2026-08-09T14:01:30Z",
            }],
        }],
    }))

    quarantined = await supervisor.quarantine_startup_first_live_buckets(
        message,
        source_key=(0, 0),
        observed_at=observed_at,
    )

    pipeline.quarantine_buckets.assert_not_awaited()
    assert quarantined == set()
    assert supervisor._startup_first_live_products == set()

    supervisor._source_first_live_trade_buckets[(0, 0)].clear()

    quarantined_after_reconnect = await supervisor.quarantine_startup_first_live_buckets(
        message,
        source_key=(0, 0),
        observed_at=observed_at,
    )

    pipeline.quarantine_buckets.assert_not_awaited()
    assert quarantined_after_reconnect == set()


@pytest.mark.asyncio
async def test_exchange_snapshot_history_does_not_quarantine_a_stale_bucket():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
    )
    message = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "timestamp": "2026-08-09T14:02:00Z",
        "sequence_num": 0,
        "events": [{
            "type": "snapshot",
            "trades": [{
                "trade_id": "42",
                "product_id": "BTC-USD",
                "price": "100",
                "size": "1",
                "side": "BUY",
                "time": "2026-08-09T14:01:30Z",
            }],
        }],
    }))

    await supervisor.quarantine_uncovered_snapshot_buckets(
        message,
        source_key=(0, 0),
        observed_at=datetime(2026, 8, 9, 14, 2, 5, tzinfo=timezone.utc),
    )

    pipeline.quarantine_buckets.assert_not_awaited()


@pytest.mark.asyncio
async def test_exchange_snapshot_quarantines_when_alternate_only_observed_current_bucket():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
    )
    supervisor._active_websockets[(0, 1)] = MagicMock()
    supervisor._source_logical_products[(0, 1)] = {"BTC-USD"}
    supervisor._source_live_trade_products[(0, 1)].add("BTC-USD")
    message = parse_coinbase_message(json.dumps({
        "type": "last_match",
        "trade_id": 42,
        "product_id": "BTC-USD",
        "price": "100",
        "size": "1",
        "side": "buy",
        "time": "2026-08-09T14:01:30Z",
        "sequence": 1,
    }))

    await supervisor.quarantine_uncovered_snapshot_buckets(
        message,
        source_key=(0, 0),
        observed_at=datetime(2026, 8, 9, 14, 1, 45, tzinfo=timezone.utc),
    )

    pipeline.quarantine_buckets.assert_awaited_once_with(
        {("BTC-USD", int(datetime(2026, 8, 9, 14, 1, tzinfo=timezone.utc).timestamp()))},
    )


@pytest.mark.asyncio
async def test_exchange_snapshot_keeps_bucket_when_alternate_was_live_before_it_started():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
    )
    supervisor._active_websockets[(0, 1)] = MagicMock()
    supervisor._source_logical_products[(0, 1)] = {"BTC-USD"}
    supervisor._source_first_live_trade_buckets[(0, 1)]["BTC-USD"] = int(
        datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc).timestamp()
    )
    message = parse_coinbase_message(json.dumps({
        "type": "last_match",
        "trade_id": 42,
        "product_id": "BTC-USD",
        "price": "100",
        "size": "1",
        "side": "buy",
        "time": "2026-08-09T14:01:30Z",
        "sequence": 1,
    }))

    await supervisor.quarantine_uncovered_snapshot_buckets(
        message,
        source_key=(0, 0),
        observed_at=datetime(2026, 8, 9, 14, 1, 45, tzinfo=timezone.utc),
    )

    pipeline.quarantine_buckets.assert_not_awaited()


@pytest.mark.asyncio
async def test_exchange_snapshot_quarantines_when_alternate_has_only_subscription_confirmation():
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
    )
    supervisor._active_websockets[(0, 1)] = MagicMock()
    supervisor._source_logical_products[(0, 1)] = {"BTC-USD"}
    supervisor.health.confirmed_products = MagicMock(return_value=("BTC-USD",))
    message = parse_coinbase_message(json.dumps({
        "type": "last_match",
        "trade_id": 42,
        "product_id": "BTC-USD",
        "price": "100",
        "size": "1",
        "side": "buy",
        "time": "2026-08-09T14:01:30Z",
        "sequence": 1,
    }))

    await supervisor.quarantine_uncovered_snapshot_buckets(
        message,
        source_key=(0, 0),
        observed_at=datetime(2026, 8, 9, 14, 1, 45, tzinfo=timezone.utc),
    )

    pipeline.quarantine_buckets.assert_awaited_once_with(
        {("BTC-USD", int(datetime(2026, 8, 9, 14, 1, tzinfo=timezone.utc).timestamp()))},
    )


@pytest.mark.asyncio
async def test_reconnect_recovery_waits_for_both_physical_sources():
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        acceptance_tracker=acceptance,
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._pending_reconnect_recoveries = {0}
    supervisor._active_websockets[(0, 0)] = MagicMock()
    supervisor.health.snapshot = MagicMock(return_value={
        "subscription": {"coverage_pct": 100.0, "redundant_coverage_pct": 0.0},
    })

    await supervisor._record_recovered_reconnects(set(), set())

    assert supervisor._pending_reconnect_recoveries == {0}
    acceptance.record_reconnect_recovery.assert_not_called()

    supervisor._active_websockets[(0, 1)] = MagicMock()
    supervisor.health.snapshot.return_value["subscription"]["redundant_coverage_pct"] = 100.0
    await supervisor._record_recovered_reconnects(set(), set())

    assert supervisor._pending_reconnect_recoveries == set()
    acceptance.record_reconnect_recovery.assert_called_once_with({"BTC-USD"}, observed_at=ANY)


@pytest.mark.asyncio
async def test_exercised_reconnect_recovers_after_both_sources_disconnect_without_pending_marker():
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=1),
        redis=AsyncMock(),
        acceptance_tracker=acceptance,
    )
    supervisor._requirements = {("BTC-USD", "ONE_MINUTE"): 100}
    supervisor._shard_products[0].add("BTC-USD")
    supervisor._active_recovery_exercise = {"token": "a" * 32, "shard_id": 0}
    supervisor._active_recovery_exercise_disconnected_sources = {(0, 0), (0, 1)}
    supervisor._active_websockets[(0, 0)] = MagicMock()
    supervisor._active_websockets[(0, 1)] = MagicMock()
    supervisor.health.snapshot = MagicMock(return_value={
        "subscription": {"coverage_pct": 100.0, "redundant_coverage_pct": 100.0},
    })

    await supervisor._record_recovered_reconnects(set(), set())

    acceptance.record_reconnect_recovery.assert_called_once_with({"BTC-USD"}, observed_at=ANY)
    result = json.loads(supervisor.redis.set.await_args.args[1])
    assert result == {
        "token": "a" * 32,
        "shard_id": 0,
        "status": "completed",
        "completed_at": ANY,
    }


@pytest.mark.asyncio
async def test_stop_contains_unexpected_supervisor_task_failure():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        product_loader=AsyncMock(),
        connect=AsyncMock(),
    )

    async def fail():
        raise RuntimeError("unexpected failure")

    supervisor._task = asyncio.create_task(fail())
    await asyncio.sleep(0)

    await supervisor.stop()

    assert supervisor._task is None


@pytest.mark.asyncio
async def test_stop_preserves_shared_checkpoint_writer_after_repair_cancellation():
    write_started = asyncio.Event()
    release_write = asyncio.Event()
    persisted = {}

    async def save(candles, *, timeout_seconds, histories):
        if not write_started.is_set():
            write_started.set()
            await asyncio.wait_for(release_write.wait(), timeout=timeout_seconds)
        for candle in candles:
            persisted[(candle.product_id, candle.timeframe)] = candle

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = save
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.2,
    )
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    repair = ClosedCandle(
        product_id=key[0],
        timeframe=key[1],
        start=60,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    )
    live = ClosedCandle(**{
        **repair.__dict__,
        "start": repair.start + 60,
    })
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
    )
    supervisor._task = asyncio.create_task(pipeline.apply_backfill(
        {key: (repair,)},
        recorded_at=datetime.fromtimestamp(repair.start + 60, tz=timezone.utc),
        repair_fences={},
    ))
    await asyncio.wait_for(write_started.wait(), timeout=0.05)
    pipeline.store.append(live)
    pipeline._queue_checkpoints((live,))

    stop_task = asyncio.create_task(supervisor.stop())
    await asyncio.sleep(0)

    assert not stop_task.done()
    assert pipeline._checkpoint_flush_task is not None
    assert not pipeline._checkpoint_flush_task.cancelled()
    release_write.set()
    await asyncio.wait_for(stop_task, timeout=0.1)

    assert persisted[key] == live
    assert pipeline._checkpoint_flush_task is None
    assert pipeline.checkpoint_failures == 0


@pytest.mark.asyncio
async def test_stop_publishes_pending_and_terminal_checkpoint_delivery_state():
    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = ConnectionError("redis unavailable")
    redis = AsyncMock()
    pipeline = StreamCandlePipeline(
        redis=redis,
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.01,
        checkpoint_retry_delay_seconds=0.005,
        checkpoint_shutdown_timeout_seconds=0.03,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        candle_pipeline=pipeline,
    )
    pipeline._queue_checkpoints((ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=60,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    ),))
    await asyncio.sleep(0)

    await supervisor.stop()

    payloads = [json.loads(call.args[1]) for call in redis.set.await_args_list]
    assert any(payload["candle_builder"]["checkpoint_pending"] == 1 for payload in payloads)
    assert payloads[-1]["candle_builder"]["checkpoint_pending"] == 0
    assert payloads[-1]["candle_builder"]["checkpoint_failures"] == 1
    assert "stream_checkpoint_failures" in payloads[-1]["alerts"]


@pytest.mark.asyncio
async def test_stop_bounds_unavailable_checkpoint_health_publication(monkeypatch):
    async def never_returns(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(
        "app.market_stream.supervisor.SHUTDOWN_HEALTH_TIMEOUT_SECONDS",
        0.01,
    )
    redis = AsyncMock()
    redis.set.side_effect = never_returns
    pipeline = StreamCandlePipeline(redis=redis)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=redis,
        candle_pipeline=pipeline,
    )

    await asyncio.wait_for(supervisor.stop(), timeout=0.1)

    assert redis.set.await_count == 2


def test_supervisor_does_not_advance_trade_watermark_past_unreplayed_heartbeat_gap():
    supervisor = CoinbaseStreamSupervisor(StreamMarketDataConfig(enabled=True), redis=AsyncMock())
    match = parse_coinbase_message(json.dumps({
        "type": "match", "trade_id": 100, "product_id": "BTC-USD", "price": "100",
        "size": "1", "side": "buy", "time": "2026-08-09T14:00:00Z", "sequence": 1,
    }))
    heartbeat = parse_coinbase_message(json.dumps({
        "type": "heartbeat", "product_id": "BTC-USD", "last_trade_id": 102,
        "time": "2026-08-09T14:00:01Z", "sequence": 2,
    }))

    supervisor.update_source_trade_observations(match, (0, 0))
    assert supervisor.update_source_trade_observations(heartbeat, (0, 0)) == ("BTC-USD",)
    assert supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] == 100


@pytest.mark.asyncio
async def test_supervisor_replays_heartbeat_gap_before_advancing_source_watermark():
    match = json.dumps({
        "type": "match", "trade_id": 100, "product_id": "BTC-USD", "price": "100",
        "size": "1", "side": "buy", "time": "2026-08-09T14:00:00Z", "sequence": 1,
    })
    heartbeat = json.dumps({
        "type": "heartbeat", "product_id": "BTC-USD", "last_trade_id": 102,
        "time": "2026-08-09T14:00:01Z", "sequence": 2,
    })
    recovered = (
        TradeEvent(
            "BTC-USD", "101", Decimal("101"), Decimal("1"), "BUY",
            datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc), None,
        ),
        TradeEvent(
            "BTC-USD", "102", Decimal("102"), Decimal("1"), "BUY",
            datetime(2026, 8, 9, 14, 0, 1, tzinfo=timezone.utc), None,
        ),
    )
    replay = MagicMock()
    replay.replay_missing_exchange_trades = AsyncMock(return_value=recovered)
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(BlockingSocket([match, heartbeat])),
        candle_pipeline=pipeline,
        trade_replay=replay,
    )

    await supervisor.start()
    for _ in range(100):
        if replay.replay_missing_exchange_trades.await_count == 2:
            break
        await asyncio.sleep(0.01)

    assert replay.replay_missing_exchange_trades.await_count == 2
    assert supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] == 102
    assert supervisor._source_last_trade_ids[(0, 1)]["BTC-USD"] == 102
    recovered_calls = [
        invocation for invocation in pipeline.process_trades.await_args_list
        if invocation.args[0] == recovered
    ]
    assert {invocation.kwargs["source_key"] for invocation in recovered_calls} == {(0, 0), (0, 1)}
    assert pipeline.quarantine_products.await_count == 0
    await supervisor.stop()


@pytest.mark.asyncio
async def test_supervisor_replays_raw_trade_gap_before_processing_later_trade():
    first_match = json.dumps({
        "type": "match", "trade_id": 100, "product_id": "BTC-USD", "price": "100",
        "size": "1", "side": "buy", "time": "2026-08-09T14:00:00Z", "sequence": 1,
    })
    later_match = json.dumps({
        "type": "match", "trade_id": 102, "product_id": "BTC-USD", "price": "102",
        "size": "1", "side": "buy", "time": "2026-08-09T14:00:02Z", "sequence": 2,
    })
    recovered = (
        TradeEvent(
            "BTC-USD", "101", Decimal("101"), Decimal("1"), "BUY",
            datetime(2026, 8, 9, 14, 0, 1, tzinfo=timezone.utc), None,
        ),
        TradeEvent(
            "BTC-USD", "102", Decimal("102"), Decimal("1"), "BUY",
            datetime(2026, 8, 9, 14, 0, 2, tzinfo=timezone.utc), None,
        ),
    )
    replay = MagicMock()
    replay.replay_missing_exchange_trades = AsyncMock(return_value=recovered)
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(BlockingSocket([first_match, later_match])),
        candle_pipeline=pipeline,
        trade_replay=replay,
    )

    await supervisor.start()
    for _ in range(100):
        if replay.replay_missing_exchange_trades.await_count == 2:
            break
        await asyncio.sleep(0.01)

    # Replays now run as background tasks; drain before asserting outcomes.
    await supervisor.drain_trade_replays()

    assert replay.replay_missing_exchange_trades.await_count == 2
    assert all(
        invocation.kwargs["observed_trade_id"] == 100 and invocation.kwargs["heartbeat_trade_id"] == 102
        for invocation in replay.replay_missing_exchange_trades.await_args_list
    )
    assert supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] == 102
    assert supervisor._source_last_trade_ids[(0, 1)]["BTC-USD"] == 102
    recovered_calls = [
        invocation for invocation in pipeline.process_trades.await_args_list
        if invocation.args[0] == recovered
    ]
    assert {invocation.kwargs["source_key"] for invocation in recovered_calls} == {(0, 0), (0, 1)}
    assert pipeline.quarantine_products.await_count == 0
    await supervisor.stop()


@pytest.mark.asyncio
async def test_supervisor_quarantines_and_retains_watermark_when_heartbeat_replay_fails():
    match = json.dumps({
        "type": "match", "trade_id": 100, "product_id": "BTC-USD", "price": "100",
        "size": "1", "side": "buy", "time": "2026-08-09T14:00:00Z", "sequence": 1,
    })
    heartbeat = json.dumps({
        "type": "heartbeat", "product_id": "BTC-USD", "last_trade_id": 102,
        "time": "2026-08-09T14:00:01Z", "sequence": 2,
    })
    replay = MagicMock()
    replay.replay_missing_exchange_trades = AsyncMock(side_effect=ExchangeTradeReplayUnavailable("coverage"))
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=lambda _endpoint: SocketContext(BlockingSocket([match, heartbeat])),
        candle_pipeline=pipeline,
        trade_replay=replay,
    )

    await supervisor.start()
    for _ in range(100):
        if pipeline.quarantine_products.await_count:
            break
        await asyncio.sleep(0.01)
    assert supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] == 100
    await supervisor.stop()

    pipeline.quarantine_products.assert_awaited()


@pytest.mark.asyncio
async def test_supervisor_does_not_start_a_second_replay_for_repeated_heartbeat_gap():
    replay_started = asyncio.Event()
    release_replay = asyncio.Event()

    async def recover_once(**_kwargs):
        replay_started.set()
        await release_replay.wait()
        return ()

    replay = MagicMock()
    replay.replay_missing_exchange_trades = AsyncMock(side_effect=recover_once)
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        trade_replay=replay,
    )
    supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] = 100
    supervisor._source_trade_gap_targets[(0, 0)]["BTC-USD"] = 102
    recovery = asyncio.create_task(supervisor.recover_source_trade_gaps(
        source_key=(0, 0),
        product_ids=("BTC-USD",),
        received_at=datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc),
        source_published_at=datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc),
        subscribed_products=("BTC-USD",),
    ))
    await replay_started.wait()

    await supervisor.recover_source_trade_gaps(
        source_key=(0, 0),
        product_ids=("BTC-USD",),
        received_at=datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc),
        source_published_at=datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc),
        subscribed_products=("BTC-USD",),
    )
    release_replay.set()
    await recovery
    await supervisor.drain_trade_replays()

    replay.replay_missing_exchange_trades.assert_awaited_once()
    assert supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] == 102


@pytest.mark.asyncio
async def test_gap_replay_does_not_block_the_receive_loop():
    """A stalled REST replay must not stall websocket pongs.

    Regression: recover_source_trade_gaps awaited the replay inline, so one
    slow budget wait / page fetch held the receive loop past the 20s ping
    timeout and every shard reconnected in a storm.
    """
    release_replay = asyncio.Event()

    async def gated_replay(**_kwargs):
        await release_replay.wait()
        return ()

    replay = MagicMock()
    replay.replay_missing_exchange_trades = AsyncMock(side_effect=gated_replay)
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        trade_replay=replay,
    )
    supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] = 100
    supervisor._source_trade_gap_targets[(0, 0)]["BTC-USD"] = 102

    # Must return promptly even though the replay itself is still blocked.
    await asyncio.wait_for(supervisor.recover_source_trade_gaps(
        source_key=(0, 0),
        product_ids=("BTC-USD",),
        received_at=datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc),
        source_published_at=datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc),
        subscribed_products=("BTC-USD",),
    ), timeout=2)

    # The replay still completes with identical outcomes once released.
    release_replay.set()
    await supervisor.drain_trade_replays()
    replay.replay_missing_exchange_trades.assert_awaited_once()
    assert supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] == 102


@pytest.mark.asyncio
async def test_supervisor_does_not_retry_failed_raw_gap_replay_until_source_reconnects():
    replay = MagicMock()
    replay.replay_missing_exchange_trades = AsyncMock(side_effect=ExchangeTradeReplayUnavailable("coverage"))
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True),
        redis=AsyncMock(),
        candle_pipeline=pipeline,
        trade_replay=replay,
    )
    supervisor._source_last_trade_ids[(0, 0)]["BTC-USD"] = 100
    supervisor._source_trade_gap_targets[(0, 0)]["BTC-USD"] = 102
    recovery_args = {
        "source_key": (0, 0),
        "product_ids": ("BTC-USD",),
        "received_at": datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc),
        "source_published_at": datetime(2026, 8, 9, 14, 0, tzinfo=timezone.utc),
        "subscribed_products": ("BTC-USD",),
    }

    await supervisor.recover_source_trade_gaps(**recovery_args)
    await supervisor.recover_source_trade_gaps(**recovery_args)
    await supervisor.drain_trade_replays()

    replay.replay_missing_exchange_trades.assert_awaited_once()
    pipeline.quarantine_products.assert_awaited_once()


@pytest.mark.parametrize('preference,legacy,expected', [
    (True, False, True), (False, True, False), (None, True, True), (None, False, False),
])
def test_execution_cohort_tracks_bot_preferences_and_accepts_empty_cohort(preference, legacy, expected):
    subscription = BotStreamSubscription(
        bot_id=41, category_user_id=7, account_id=10, strategy_type='indicator_based',
        requirements=(("BTC-USD", "ONE_MINUTE", 100),), open_position_product_ids=(),
        new_entry_supported=True, streaming_enabled=preference,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True, shadow_mode=False, execution_enabled=True,
            canary_routes=((10, 41, 7),) if legacy else (),
        ), redis=AsyncMock(), product_loader=AsyncMock(),
        execution_evaluation_factory=MagicMock(), route_ownership_controller=MagicMock(),
    )
    scoped = supervisor._scope_loaded_subscription_index(StreamSubscriptionIndex((subscription,)))
    assert scoped.subscriptions == ((subscription,) if expected else ())


@pytest.mark.parametrize('supported,evaluation', [(False, True), (True, False)])
def test_explicit_stream_preference_cannot_enroll_unsupported_or_subscription_only_bot(supported, evaluation):
    subscription = BotStreamSubscription(
        bot_id=41, category_user_id=7, account_id=10, strategy_type='indicator_based',
        requirements=(("BTC-USD", "ONE_MINUTE", 100),), open_position_product_ids=(),
        evaluation_enabled=evaluation, evaluation_requirements=None if evaluation else (),
        new_entry_supported=supported, streaming_enabled=True,
    )
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, shadow_mode=False, execution_enabled=True),
        redis=AsyncMock(), product_loader=AsyncMock(),
        execution_evaluation_factory=MagicMock(), route_ownership_controller=MagicMock(),
    )
    assert supervisor._scope_loaded_subscription_index(StreamSubscriptionIndex((subscription,))).subscriptions == ()


@pytest.mark.asyncio
async def test_hot_opt_in_above_canonical_capacity_preserves_previous_cohort():
    products = tuple(f'COIN{i}-USD' for i in range(46))
    subscription = BotStreamSubscription(
        bot_id=41, category_user_id=7, account_id=10, strategy_type='indicator_based',
        requirements=tuple((product, 'ONE_MINUTE', 100) for product in products),
        open_position_product_ids=(), new_entry_supported=True, streaming_enabled=True,
    )
    loader = AsyncMock()
    loader.load_subscription_index.return_value = StreamSubscriptionIndex((subscription,))
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    controller = MagicMock(replace_subscription_index=AsyncMock())
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, shadow_mode=False, execution_enabled=True),
        redis=AsyncMock(), product_loader=AsyncMock(), requirement_loader=loader, backfill=AsyncMock(),
        candle_pipeline=pipeline, execution_evaluation_factory=MagicMock(), route_ownership_controller=controller,
    )
    with pytest.raises(RuntimeError, match='canonical close capacity'):
        await supervisor._reconcile_subscriptions_locked(products)
    assert supervisor.subscription_index.subscriptions == ()
    pipeline.replace_requirements.assert_not_awaited()
    controller.replace_subscription_index.assert_not_awaited()


@pytest.mark.asyncio
async def test_verified_quiet_canonical_close_is_not_requeued_or_counted_as_raw():
    from app.market_stream.close_finalizer import CanonicalCloseFinalization
    published_at = datetime(2026, 8, 9, 13, 20, tzinfo=timezone.utc)
    reference = _closed_candle()
    pipeline = AsyncMock(
        configure_product_transports=MagicMock(),
        history_buffer_depth=None,
        history_last_flush_age_seconds=None,
        history_last_cycle_complete_age_seconds=None,
    )
    pipeline.drain_parity_invalidations.return_value = ()
    pipeline.apply_canonical_backfill.return_value = (reference,)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=pipeline,
    )
    finalizer = MagicMock()
    finalizer.finalize_ready_candles = AsyncMock(return_value=CanonicalCloseFinalization(
        finalized=(reference,), comparisons=(), deferred=(), skipped=(),
    ))
    finalizer.finalization_telemetry.return_value = dict.fromkeys(
        ('pending', 'ready', 'attempted', 'finalized', 'deferred', 'capacity_deferred',
         'rest_errors', 'exact_candle_missing', 'requests'), 0,
    )
    supervisor.canonical_close_finalizer = finalizer
    supervisor.parity_service = MagicMock()
    supervisor.acceptance_tracker = MagicMock()
    supervisor.shadow_close_capture_writer = MagicMock()
    await supervisor.finalize_canonical_closes(now=published_at)
    finalizer.queue_canonical_closes.assert_not_called()
    supervisor.parity_service.enqueue_candles.assert_not_called()
    supervisor.parity_service.record_canonical_pairs.assert_not_called()
    supervisor.acceptance_tracker.record_candles.assert_not_called()
    supervisor.acceptance_tracker.record_canonical_closes.assert_called_once()
    supervisor.shadow_close_capture_writer.queue_closes.assert_called_once_with((reference,))


@pytest.mark.asyncio
async def test_real_quiet_rest_proof_releases_parity_and_dispatches_complete_three_minute_bucket():
    from app.market_stream.parity import CandleParityService, ParityStatus
    from app.market_stream.pipeline import StreamCandlePipeline

    # All later minute windows are authoritatively empty; no raw stream candle
    # or fabricated raw/reference comparison is available to bootstrap parity.
    async def fetch(_product, start, end, _timeframe):
        if start <= 120 < end:
            return [{'start': '120', 'open': '1', 'high': '1', 'low': '1', 'close': '1', 'volume': '1'}]
        return []

    backfill = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=3, request_owner='canonical')
    parity = CandleParityService(reference_backfill=backfill)
    parity.retain_series({('BTC-USD', 'ONE_MINUTE'): 2})
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline._queue_checkpoints = MagicMock()
    requirements = pipeline.configure_requirements({('BTC-USD', 'THREE_MINUTE'): 1})
    pipeline.store.set_parity_quarantine('BTC-USD', 'ONE_MINUTE', True)
    await pipeline.set_close_source_active((0, 0), active=True)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=pipeline,
        parity_service=parity, requirement_loader=AsyncMock(), backfill=backfill, canonical_backfill=backfill,
    )
    supervisor._requirements = requirements
    # Mirror start(): seed a causally preceding prior so the seedless-quiet skip
    # (v3.42.14) does not suppress the quiet REST proof this test drives directly.
    supervisor.canonical_close_finalizer.seed_canonical_priors((
        ClosedCandle(
            product_id="BTC-USD", timeframe="ONE_MINUTE", start=60,
            open=Decimal("1"), high=Decimal("1"), low=Decimal("1"),
            close=Decimal("1"), volume=Decimal("0"), trade_count=0,
        ),
    ))
    supervisor.shadow_close_capture_writer = MagicMock()
    supervisor.acceptance_tracker = MagicMock()
    for stamp in (360, 420, 480):
        now = datetime.fromtimestamp(stamp, timezone.utc)
        await pipeline.process_trades(
            (), received_at=now, source_published_at=now, source_key=(0, 0),
            product_ids=('BTC-USD',), sweep_rollups=False,
        )
        await supervisor.finalize_canonical_closes(now=now)
        if stamp < 480:
            assert pipeline.store.get_history('BTC-USD', 'THREE_MINUTE') == ()
    assert not parity.is_quarantined('BTC-USD', 'ONE_MINUTE')
    assert sum(parity._raw_observation_totals.values()) == 0
    assert parity._totals[ParityStatus.MATCH] == 4
    assert not parity._last_raw_candle_pairs
    supervisor.acceptance_tracker.record_candles.assert_not_called()
    rollups = [c for call in supervisor.shadow_close_capture_writer.queue_closes.call_args_list
               for c in call.args[0] if c.timeframe == 'THREE_MINUTE']
    assert [c.start for c in rollups] == [180]
    assert rollups[0]._synthetic and rollups[0].volume == 0
    assert (await pipeline.snapshot_as_of('BTC-USD', {'THREE_MINUTE': 1}, as_of_end=360)).ready


def test_health_publishes_quote_warmup_progress_for_required_series():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=pipeline,
    )
    supervisor._requirements = pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 3})
    now = datetime.now(timezone.utc)
    pipeline.store.append(_closed_candle(60), recorded_at=now)
    pipeline.store.append(_closed_candle(120), recorded_at=now)

    supervisor._record_candle_health()

    warmup = supervisor.health.snapshot()["warmup"]
    assert warmup["series_total"] == 1
    assert (warmup["candles_have"], warmup["candles_needed"]) == (2, 3)
    assert warmup["series_warming"] == 1
    assert warmup["complete"] is False


def test_health_warmup_is_complete_once_every_lookback_is_held():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=pipeline,
    )
    supervisor._requirements = pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 2})
    now = datetime.now(timezone.utc)
    pipeline.store.append(_closed_candle(60), recorded_at=now)
    pipeline.store.append(_closed_candle(120), recorded_at=now)

    supervisor._record_candle_health()

    warmup = supervisor.health.snapshot()["warmup"]
    assert (warmup["series_ready"], warmup["progress_pct"], warmup["complete"]) == (1, 100.0, True)
