"""Application lifecycle seam for the leader-owned Coinbase shadow stream."""

import socket
from typing import Any

from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.requirements import StreamRequirementLoader
from app.market_stream.supervisor import CoinbaseStreamSupervisor


async def start_market_stream(app: Any, settings: Any, redis: Any) -> bool:
    app.state.market_stream_supervisor = None
    if not settings.stream_market_data_enabled:
        return False
    if "fedora.local" in socket.getfqdn().lower():
        raise RuntimeError("Coinbase market stream cannot start on the fedora.local warm standby")
    config = StreamMarketDataConfig.from_settings(settings)
    supervisor = CoinbaseStreamSupervisor(
        config,
        redis=redis,
        requirement_loader=StreamRequirementLoader(),
        backfill=BoundedCandleBackfill(),
    )
    try:
        started = await supervisor.start()
    except BaseException:
        await supervisor.stop()
        raise
    app.state.market_stream_supervisor = supervisor
    return started


async def stop_market_stream(app: Any) -> None:
    supervisor = getattr(app.state, "market_stream_supervisor", None)
    if supervisor is None:
        return
    try:
        await supervisor.stop()
    finally:
        app.state.market_stream_supervisor = None
