import asyncio
import json
from pathlib import Path
from unittest.mock import ANY, AsyncMock, MagicMock, call

import pytest

from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.gap_repair import RequirementBackfillResult
from app.market_stream.supervisor import CoinbaseStreamSupervisor
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex


FIXTURE_DIR = Path(__file__).parent / "fixtures"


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
async def test_supervisor_rejects_non_shadow_mode_even_with_canary():
    product_loader = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, shadow_mode=False, canary_bot_ids=(41,)),
        redis=AsyncMock(),
        product_loader=product_loader,
        connect=AsyncMock(),
    )

    with pytest.raises(RuntimeError, match="shadow mode"):
        await supervisor.start()

    product_loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_and_stop_load_once_and_close_socket_cleanly():
    trade = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    malformed = (FIXTURE_DIR / "malformed_numeric.json").read_text()
    socket = BlockingSocket([trade, malformed])
    product_loader = AsyncMock(return_value=[
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
    ])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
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
    pipeline = AsyncMock()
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

    pipeline.restore.assert_awaited_once()
    assert pipeline.restore.await_args.args == (("BTC-USD",),)
    pipeline.begin_observation.assert_awaited_once()
    trades = pipeline.process_trades.await_args.args[0]
    assert trades[0].product_id == "BTC-USD"
    assert pipeline.process_trades.await_args.kwargs["product_ids"] == ("BTC-USD",)
    assert pipeline.process_trades.await_args.kwargs["sweep_rollups"] is False


@pytest.mark.asyncio
async def test_supervisor_sweeps_quiet_rollups_on_heartbeat_only():
    heartbeat = (FIXTURE_DIR / "heartbeat.json").read_text()
    socket = BlockingSocket([heartbeat])
    pipeline = AsyncMock()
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
async def test_supervisor_routes_forward_sequence_gap_into_candle_repair_health():
    snapshot = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    update = json.loads((FIXTURE_DIR / "market_trades_update_multiple.json").read_text())
    update["sequence_num"] = 103
    socket = BlockingSocket([snapshot, json.dumps(update)])
    pipeline = AsyncMock()
    pipeline.process_trades.return_value = ()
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
        if pipeline.mark_products_gap.await_count:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    pipeline.mark_products_gap.assert_awaited_once_with(("BTC-USD",))
    assert supervisor.health.snapshot()["sequence_gaps"] == 1


@pytest.mark.asyncio
async def test_supervisor_enqueues_every_published_candle_for_shared_parity_service():
    trade = (FIXTURE_DIR / "market_trades_snapshot.json").read_text()
    socket = BlockingSocket([trade])
    pipeline = AsyncMock()
    pipeline.get_repair_requirements = MagicMock(return_value={})
    pipeline.get_gap_requirements = MagicMock(return_value={})
    pipeline.get_warming_requirements = MagicMock(return_value={})
    published = (MagicMock(), MagicMock())
    pipeline.process_trades.return_value = published
    parity = MagicMock()
    parity.run_ready = AsyncMock(return_value=())
    parity.publish = AsyncMock()
    parity.restore_snapshot = AsyncMock(return_value=0)
    parity.drain_quarantine_transitions.return_value = ()
    acceptance = MagicMock()
    acceptance.restore_snapshot = AsyncMock(return_value=False)
    acceptance.publish = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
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
        if parity.enqueue_candles.call_count:
            break
        await asyncio.sleep(0.01)
    await supervisor.stop()

    parity.enqueue_candles.assert_called_once_with(published)
    acceptance.record_trades.assert_called_once()
    acceptance.record_candles.assert_called_once()
    assert acceptance.record_candles.call_args.args == (published,)
    assert "published_at" in acceptance.record_candles.call_args.kwargs


@pytest.mark.asyncio
async def test_acceptance_loop_observes_repairs_and_publishes_durable_snapshot():
    acceptance = MagicMock()
    acceptance.publish = AsyncMock()
    pipeline = MagicMock()
    degraded = {("BTC-USD", "ONE_MINUTE"): 20}
    pipeline.get_repair_requirements.return_value = degraded
    pipeline.get_gap_requirements.return_value = degraded
    pipeline.get_warming_requirements.return_value = {}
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
    assert acceptance.publish.await_count == 2
    assert acceptance.publish.await_args.kwargs["ttl_seconds"] == 1_296_000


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
        await supervisor._publish_parity()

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
    pipeline = AsyncMock()
    requirements = {("BTC-USD", "ONE_MINUTE"): 2}
    pipeline.configure_requirements = MagicMock(return_value=requirements)
    pipeline.get_repair_requirements = MagicMock(return_value={})
    pipeline.get_gap_requirements = MagicMock(return_value={})
    pipeline.get_warming_requirements = MagicMock(return_value={})
    pipeline.get_repair_fences = MagicMock(return_value={("BTC-USD", "ONE_MINUTE"): None})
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
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125),
        redis=AsyncMock(),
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
    pipeline.apply_backfill.assert_awaited_once()
    acceptance.restore_snapshot.assert_awaited_once()
    assert acceptance.restore_snapshot.await_args.args == (supervisor.redis, requirements)
    assert all("ETH-USD" not in message for message in socket.sent)


@pytest.mark.asyncio
async def test_reconciliation_adds_only_missing_products_without_coinbase_reload_or_unsubscribe_churn():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [expanded, initial]
    pipeline = AsyncMock()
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
    supervisor._socket_products[0].add("BTC-USD")
    supervisor._active_websockets[0] = websocket
    supervisor.health.register_products(("BTC-USD",))
    supervisor.health.record_connected(0, 1)
    supervisor.health.record_subscription_requested(0, ("BTC-USD",))

    async def assert_health_staged_before_send(_payload):
        snapshot = supervisor.health.snapshot()
        assert snapshot["subscription"]["requested_products"] == 2

    websocket.send.side_effect = assert_health_staged_before_send

    assert await supervisor.reconcile_subscriptions() is True
    assert await supervisor.reconcile_subscriptions() is True

    sent = [json.loads(call.args[0]) for call in websocket.send.await_args_list]
    assert [message["channel"] for message in sent] == ["market_trades", "ticker", "status"]
    assert all(message["type"] == "subscribe" for message in sent)
    assert all(message.get("product_ids") == ["ETH-USD"] for message in sent)
    assert supervisor.subscription_index == initial
    assert supervisor._requirements == initial.requirements
    pipeline.replace_requirements.assert_has_awaits([
        call(expanded.requirements),
        call(initial.requirements),
    ])
    pipeline.begin_observation.assert_awaited_once_with(("ETH-USD",), observed_at=ANY)
    assert acceptance.configure_series.call_count == 2
    product_loader.assert_not_awaited()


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
    pipeline = AsyncMock()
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

    assert await supervisor.reconcile_subscriptions() is True

    assert supervisor.subscription_index == moved
    assert supervisor._requirements == {
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USD", "THREE_MINUTE"): 100,
    }
    pipeline.replace_requirements.assert_not_awaited()
    pipeline.begin_observation.assert_not_awaited()
    acceptance.configure_series.assert_not_called()


@pytest.mark.asyncio
async def test_reconciliation_retries_activation_before_committing_subscription_index():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = expanded
    pipeline = AsyncMock()
    pipeline.replace_requirements.return_value = expanded.requirements
    acceptance = MagicMock()
    acceptance.configure_series.side_effect = [RuntimeError("telemetry unavailable"), None]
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
    assert acceptance.configure_series.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["parity", "observation"])
async def test_reconciliation_retries_each_awaited_safety_stage(failure_stage):
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = expanded
    pipeline = AsyncMock()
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
async def test_reconciliation_accepts_empty_index_and_disables_acceptance_without_dropping_socket():
    initial = _subscription_index("BTC-USD")
    empty = StreamSubscriptionIndex(())
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = empty
    pipeline = AsyncMock()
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
    supervisor._socket_products[0].add("BTC-USD")
    supervisor._active_websockets[0] = websocket

    changed = await supervisor.reconcile_subscriptions()

    assert changed is True
    assert supervisor.subscription_index == empty
    assert supervisor._requirements == {}
    acceptance.clear_series.assert_called_once_with()
    websocket.send.assert_not_awaited()
    assert supervisor._shard_products[0] == {"BTC-USD"}


@pytest.mark.asyncio
async def test_unchanged_reconciliation_does_not_reset_pipeline_or_acceptance():
    index = _subscription_index("BTC-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = index
    pipeline = AsyncMock()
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
    supervisor._socket_products[0].add("BTC-USD")
    supervisor._active_websockets[0] = websocket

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
    pipeline = AsyncMock()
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
    supervisor._socket_products[0].add("BTC-USD")
    supervisor._active_websockets[0] = websocket
    supervisor.health.register_products(("BTC-USD",))
    supervisor.health.record_connected(0, 1)
    supervisor.health.record_subscription_requested(0, ("BTC-USD",))

    with pytest.raises(ConnectionError, match="lost socket"):
        await supervisor.reconcile_subscriptions()
    websocket.send.side_effect = None
    assert await supervisor.reconcile_subscriptions() is False

    assert websocket.send.await_count == 4
    assert supervisor._socket_products[0] == {"BTC-USD", "ETH-USD"}
    pipeline.replace_requirements.assert_awaited_once_with(expanded.requirements)
    product_loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_periodic_reconciliation_contains_failure_until_next_interval():
    sleep = AsyncMock(side_effect=[None, asyncio.CancelledError])
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscription_reconcile_seconds=45),
        redis=AsyncMock(),
        candle_pipeline=AsyncMock(),
        requirement_loader=AsyncMock(),
        backfill=AsyncMock(),
        sleep=sleep,
    )
    supervisor.reconcile_subscriptions = AsyncMock(side_effect=RuntimeError("database unavailable"))

    with pytest.raises(asyncio.CancelledError):
        await supervisor._reconcile_subscriptions()

    supervisor.reconcile_subscriptions.assert_awaited_once_with()
    assert sleep.await_args_list == [call(45), call(45)]


@pytest.mark.asyncio
async def test_running_reconciliation_activates_empty_shard_without_restarting_existing_socket():
    initial = _subscription_index("BTC-USD")
    expanded = _subscription_index("BTC-USD", "ETH-USD")
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.side_effect = [initial, expanded]
    pipeline = AsyncMock()
    pipeline.configure_requirements = MagicMock(return_value=initial.requirements)
    pipeline.replace_requirements.return_value = expanded.requirements
    pipeline.get_repair_fences = MagicMock(return_value={
        ("BTC-USD", "ONE_MINUTE"): None,
    })
    pipeline.get_repair_requirements = MagicMock(return_value={})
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
        StreamMarketDataConfig(enabled=True, connection_shards=2, subscribe_delay_seconds=0.125),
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
    assert second_sent[0] == {"type": "subscribe", "channel": "heartbeats"}
    assert all(message.get("product_ids") == ["ETH-USD"] for message in second_sent[1:])
    assert connect.call_count == 2
    product_loader.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_reconciliation_rejects_route_capacity_before_mutating_pipeline():
    updated = MagicMock()
    updated.route_count = 5_001
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = updated
    pipeline = AsyncMock()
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
    pipeline = AsyncMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(
            enabled=True,
            connection_shards=1,
            subscribe_chunk_size=1,
            subscribe_delay_seconds=1,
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
    pipeline = AsyncMock()
    pipeline.configure_requirements = MagicMock(return_value=requirements)
    pipeline.get_repair_requirements = MagicMock(return_value={})
    pipeline.get_repair_fences = MagicMock(return_value={})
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
    pipeline.get_repair_fences.return_value = {("BTC-USD", "ONE_MINUTE"): None}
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
    sleep.assert_awaited_once_with(supervisor.config.repair_interval_seconds)


@pytest.mark.asyncio
async def test_degraded_completed_repair_uses_backoff_instead_of_refetching_each_tick():
    requirement = {("THIN-USD", "ONE_MINUTE"): 100}
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = requirement
    pipeline.get_repair_fences.return_value = {("THIN-USD", "ONE_MINUTE"): None}
    pipeline.apply_backfill = AsyncMock()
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


def test_successful_unchanged_repair_backs_off_until_history_advances():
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

    supervisor._update_repair_backoff({key}, {}, checked_at=checked_at, unchanged={key})

    assert supervisor._repair_failures[key] == 1
    assert supervisor._repair_not_before[key] == 1_060

    supervisor._update_repair_backoff({key}, {}, checked_at=checked_at)

    assert key not in supervisor._repair_failures
    assert key not in supervisor._repair_not_before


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

    sleep.assert_awaited_once_with(supervisor.config.repair_interval_seconds)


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
async def test_start_waits_for_future_bot_requirements_when_index_is_initially_empty():
    empty = StreamSubscriptionIndex(())
    requirement_loader = AsyncMock()
    requirement_loader.load_subscription_index.return_value = empty
    pipeline = AsyncMock()
    pipeline.configure_requirements = MagicMock(return_value={})
    acceptance = MagicMock()
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, connection_shards=2),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        candle_pipeline=pipeline,
        requirement_loader=requirement_loader,
        backfill=AsyncMock(),
        acceptance_tracker=acceptance,
    )

    assert await supervisor.start() is True
    await supervisor.stop()

    pipeline.configure_requirements.assert_called_once_with({})
    pipeline.restore.assert_awaited_once_with((), started_at=ANY)
    supervisor.backfill.backfill_requirements.assert_not_awaited()
    acceptance.clear_series.assert_called_once_with()


@pytest.mark.asyncio
async def test_start_rejects_subscription_plan_over_five_seconds():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=10),
        redis=AsyncMock(),
        product_loader=AsyncMock(return_value=[
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
        connect=AsyncMock(),
    )

    with pytest.raises(RuntimeError, match="five-second"):
        await supervisor.start()


@pytest.mark.asyncio
async def test_shard_reconnects_with_bounded_backoff_after_connection_failure():
    socket = BlockingSocket([])
    contexts = iter([FailingSocketContext(), SocketContext(socket)])
    delays = []

    async def record_sleep(delay):
        delays.append(delay)

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125, reconnect_max_seconds=5),
        redis=AsyncMock(),
        product_loader=AsyncMock(),
        connect=lambda _endpoint: next(contexts),
        sleep=record_sleep,
        jitter=lambda _low, _high: 1.0,
    )
    task = asyncio.create_task(supervisor._run_shard(0, ("BTC-USD",)))
    for _ in range(100):
        if socket.sent:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert delays[0] == 1.0
    assert max(delays) <= 5
    assert supervisor.health.snapshot()["reconnects"] == 1
    assert socket.closed is True


@pytest.mark.asyncio
async def test_short_lived_connections_back_off_exponentially_until_valid_message():
    backoffs = []

    async def record_sleep(delay):
        if delay >= 1:
            backoffs.append(delay)
            if len(backoffs) == 3:
                raise asyncio.CancelledError

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True, subscribe_delay_seconds=0.125, reconnect_max_seconds=5),
        redis=AsyncMock(),
        product_loader=AsyncMock(),
        connect=lambda _endpoint: SocketContext(ClosingSocket([])),
        sleep=record_sleep,
        jitter=lambda _low, _high: 1.0,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._run_shard(0, ("BTC-USD",))

    assert backoffs == [1.0, 2.0, 4.0]


@pytest.mark.asyncio
async def test_disconnected_shard_quarantines_its_open_candles_before_reconnect():
    pipeline = AsyncMock()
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

    pipeline.quarantine_products.assert_awaited_once()
    assert pipeline.quarantine_products.await_args.args == (("BTC-USD",),)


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
