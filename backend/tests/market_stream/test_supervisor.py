import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.gap_repair import RequirementBackfillResult
from app.market_stream.supervisor import CoinbaseStreamSupervisor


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
