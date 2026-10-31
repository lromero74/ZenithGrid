"""
secondary_loop.py — Dedicated asyncio event loop for Tier 2/3 background tasks.

Tier 2/3 tasks run here so they cannot exhaust the main loop's DB connection
pool or block order fill processing during heavy batch operations.
"""
import asyncio
import logging
import threading
from typing import Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings

logger = logging.getLogger(__name__)

_loop: Optional[asyncio.AbstractEventLoop] = None
_thread: Optional[threading.Thread] = None
_session_maker: Optional[async_sessionmaker] = None
_engine: Optional[AsyncEngine] = None


def get_secondary_session_maker() -> async_sessionmaker:
    """Return the secondary loop's session maker. Must be called after loop is started."""
    if _session_maker is None:
        raise RuntimeError("Secondary loop not started — call start_secondary_loop() first")
    return _session_maker


def get_secondary_loop() -> asyncio.AbstractEventLoop:
    """Return the secondary event loop. Must be called after loop is started."""
    if _loop is None:
        raise RuntimeError("Secondary loop not started")
    return _loop


def schedule(coro) -> asyncio.Future:
    """Schedule a coroutine on the secondary event loop from the main thread."""
    if _loop is None:
        raise RuntimeError("Secondary loop not started")
    return asyncio.run_coroutine_threadsafe(coro, _loop)


def _run_loop(loop: asyncio.AbstractEventLoop):
    """Thread target: run the secondary event loop forever."""
    asyncio.set_event_loop(loop)
    loop.run_forever()


async def _init_secondary_engine():
    """Initialize the DB engine on the secondary loop. Runs inside the secondary loop."""
    global _session_maker, _engine

    kwargs = {
        "echo": False,
        "pool_pre_ping": True,
        "pool_recycle": 3600,
    }
    if settings.is_postgres:
        # Small pool — batch tasks don't need many connections.
        # Full budget: main(8) + read(4) + secondary(3) = 15 max vs 22 usable slots.
        kwargs["pool_size"] = 2
        kwargs["max_overflow"] = 1
        kwargs["pool_timeout"] = 30  # Batch tasks can wait longer
    else:
        kwargs["connect_args"] = {"check_same_thread": False}

    _engine = create_async_engine(settings.database_url, **kwargs)
    _session_maker = async_sessionmaker(
        _engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )


def start_secondary_loop():
    """
    Create and start the secondary event loop in a daemon thread.
    Also creates the secondary DB engine bound to that loop.
    Must be called from the main thread during FastAPI startup.
    """
    global _loop, _thread

    _loop = asyncio.new_event_loop()
    _thread = threading.Thread(target=_run_loop, args=(_loop,), daemon=True, name="secondary-loop")
    _thread.start()

    # Create engine + session maker bound to the secondary loop.
    # Must run inside the secondary loop so asyncpg binds to it.
    future = asyncio.run_coroutine_threadsafe(_init_secondary_engine(), _loop)
    future.result(timeout=30)  # Block until engine is ready
    # Opt the secondary loop into the shared public-market-data pool (closed
    # in stop_secondary_loop via close_public_market_data_clients).
    from app.coinbase_api.public_market_data import register_public_market_data_loop
    register_public_market_data_loop(_loop)
    logger.info("Secondary event loop started (Tier 2/3 tasks)")


def stop_secondary_loop():
    """Stop the secondary event loop and release its resources. Called during FastAPI shutdown.

    Disposes the loop-bound DB engine (on its own loop) before stopping, then
    closes the loop so its self-pipe sockets are released rather than left for
    the GC — otherwise each start/stop cycle leaks an unclosed event loop.
    """
    global _loop, _thread, _session_maker, _engine
    if _loop and _loop.is_running():
        try:
            from app.coinbase_api.public_market_data import close_public_market_data_clients
            asyncio.run_coroutine_threadsafe(close_public_market_data_clients(), _loop).result(timeout=10)
        except Exception as exc:
            logger.warning("Secondary public-market HTTP client close failed: %s", exc)
        if _engine is not None:
            try:
                asyncio.run_coroutine_threadsafe(_engine.dispose(), _loop).result(timeout=10)
            except Exception as exc:
                logger.warning("Secondary engine dispose failed during shutdown: %s", exc)
        _loop.call_soon_threadsafe(_loop.stop)
    if _thread:
        _thread.join(timeout=10)
    if _loop is not None:
        _loop.close()
    _loop = None
    _thread = None
    _session_maker = None
    _engine = None
    logger.info("Secondary event loop stopped")
