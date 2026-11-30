import asyncio
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from redis.exceptions import ConnectionError


@pytest_asyncio.fixture
async def real_market_stream_redis():
    executable = shutil.which("redis-server")
    if executable is None:
        pytest.skip("redis-server is required for market-stream integration tests")
    socket_path = Path("/tmp") / f"zg-market-stream-{uuid4().hex}.sock"
    process = subprocess.Popen(
        [
            executable,
            "--port", "0",
            "--save", "",
            "--appendonly", "no",
            "--unixsocket", str(socket_path),
            "--unixsocketperm", "700",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    client = Redis(unix_socket_path=str(socket_path), decode_responses=True)
    try:
        for _ in range(100):
            if process.poll() is not None:
                error = process.stdout.read().decode() if process.stdout else ""
                if "Operation not permitted" in error:
                    pytest.skip("sandbox does not permit a local Redis listener")
                raise RuntimeError(f"test Redis server exited during startup: {error}")
            if socket_path.exists():
                try:
                    await client.ping()
                    break
                except ConnectionError:
                    pass
            await asyncio.sleep(0.01)
        else:
            raise RuntimeError("test Redis server did not start")
        yield client
    finally:
        await client.aclose()
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()
        socket_path.unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def _fresh_dead_product_tracker(monkeypatch):
    """Give every market-stream test its own dead-product tracker (order independence).

    The supervisor binds the process-wide dead_product_tracker singleton at import.
    A product confirmed dead by one test would otherwise silently skip repair
    backfills in a later test, so the outcome would depend on execution order.
    """
    from app.market_stream import repair_coordination, supervisor
    from app.market_stream.repair_coordination import DeadProductTracker

    fresh = DeadProductTracker()
    monkeypatch.setattr(repair_coordination, "dead_product_tracker", fresh)
    monkeypatch.setattr(supervisor, "dead_product_tracker", fresh)
