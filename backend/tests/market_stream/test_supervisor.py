import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.market_stream.config import StreamMarketDataConfig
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
