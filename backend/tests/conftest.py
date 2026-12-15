"""
Shared test fixtures for ZenithGrid backend tests.

Provides reusable fixtures for:
- Async database sessions (in-memory SQLite)
- FastAPI test client
- Mock exchange clients
- Sample model factories
"""

import os
import sys
import threading as _threading
from pathlib import Path

import pytest
from unittest.mock import AsyncMock, MagicMock
from sqlalchemy.ext.asyncio import (
    create_async_engine,
    AsyncSession,
    async_sessionmaker,
)

# Make the suite runnable from any cwd: `app.*` imports need backend/ on the
# path, and test_gui_setup.py imports repo-root modules (setup, installer).
_BACKEND_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_DIR.parent
for _p in (str(_BACKEND_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ---------------------------------------------------------------------------
# explicit NON-PRODUCTION JWT secret for the test harness
# ---------------------------------------------------------------------------
# app/config.py builds a module-level `settings = Settings()` at import time.
# With no .env present (CI, a fresh checkout, this suite) that falls back to the
# publicly-known DEFAULT_JWT_SECRET and prints
#     jwt_secret_key is using the default — override it in .env before deploying
# on every test run. Supplying an explicit, obviously-fake test secret here —
# BEFORE anything imports app.config — keeps test output warning-free.
#
# This does NOT weaken the safety check, and it must never be done by muting the
# logger: config.require_non_default_secret_in_production is untouched and still
# (a) raises when environment=production is given the default, and (b) warns
# whenever the default value is actually used. backend/tests/test_config.py
# pins both, plus asserts this logger stays unmuted.
#
# setdefault: an explicitly exported JWT_SECRET_KEY (a developer's own env) wins.
TEST_JWT_SECRET = "zenithgrid-test-only-jwt-secret-not-for-production"
os.environ.setdefault("JWT_SECRET_KEY", TEST_JWT_SECRET)

# Note: we intentionally do NOT define a custom `event_loop` fixture.
# pytest-asyncio (>=0.21) manages the event loop itself; overriding it is
# deprecated and leaks an unclosed loop (surfacing as a ResourceWarning under
# -W error). The loop scope is configured via `asyncio_default_fixture_loop_scope`
# in pytest.ini instead. (pytest-asyncio 1.3.0 also leaked one loop from its own
# per-test setup; requirements.txt pins >=1.4.0, which fixes that — the full suite
# is clean under -W error.)

# ---------------------------------------------------------------------------
# aiosqlite teardown-race guard
# ---------------------------------------------------------------------------
# Tests that cancel a task mid-query (the watchdog-timeout and cancel-injection
# "money tests") leave the aiosqlite connection's worker thread finishing its
# queued operation. SQLAlchemy invalidates the checked-out connection during
# cancellation without the async close handshake, so the orphaned thread
# delivers its result AFTER the test's event loop has closed —
# `future.get_loop().call_soon_threadsafe(...)` (aiosqlite/core.py) then raises
# RuntimeError("Event loop is closed") inside the thread, which pytest surfaces
# as an intermittent PytestUnhandledThreadExceptionWarning attributed to
# whatever test happens to be running when the thread dies. Upstream (checked
# through aiosqlite 0.22.1) has no closed-loop guard.
#
# This hook swallows ONLY that exact benign signature — RuntimeError('Event
# loop is closed') raised from aiosqlite's worker delivery — and chains every
# other thread exception to the previous hook unchanged.
_prev_thread_excepthook = _threading.excepthook


def _is_aiosqlite_loop_closed_race(args) -> bool:
    if not isinstance(args.exc_value, RuntimeError):
        return False
    if str(args.exc_value) != "Event loop is closed":
        return False
    tb = args.exc_traceback
    while tb is not None:
        if "aiosqlite" in tb.tb_frame.f_code.co_filename:
            return True
        tb = tb.tb_next
    return False


def _thread_excepthook(args):
    if _is_aiosqlite_loop_closed_race(args):
        return  # benign teardown race — see comment above
    _prev_thread_excepthook(args)


_threading.excepthook = _thread_excepthook


# ---------------------------------------------------------------------------
# Rate-limiter DB isolation
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _network_guard_per_test(request):
    """Fail a test that made a real outbound call, even if the code swallowed the error."""
    config = request.config
    config._zg_net_allowed[0] = request.node.get_closest_marker("allow_network") is not None
    config._zg_net_violations.clear()
    yield
    config._zg_net_allowed[0] = False
    violations = list(config._zg_net_violations)
    config._zg_net_violations.clear()
    if violations:
        pytest.fail(f"test attempted real network: {', '.join(sorted(set(violations)))}", pytrace=False)


@pytest.fixture(autouse=True)
def _isolate_public_product_cache():
    """Clear the shared 1-hour product caches around every test (order independence).

    The listing and valuation caches are process-global; a warm entry left by an
    earlier test changes what a later test sees. Clearing before and after makes
    each test's outcome independent of execution order.
    """
    import asyncio

    from app.cache import api_cache

    asyncio.run(api_cache.delete_prefix("public_all_products"))
    yield
    asyncio.run(api_cache.delete_prefix("public_all_products"))


@pytest.fixture
def public_catalog():
    """Explicit product prices a test declares (product_id -> price). Empty by default."""
    return {}


def _catalog_product(product_id, price):
    """A listed product with the fields a real Coinbase product carries."""
    return {
        "product_id": product_id, "price": str(price), "status": "online",
        "trading_disabled": False, "base_min_size": "0.00000001",
        "base_increment": "0.00000001", "quote_min_size": "1",
        "quote_increment": "0.01",
    }


@pytest.fixture
def offline_public_api(monkeypatch, public_catalog):
    """Deterministic public Coinbase wire at the HTTP client seam (F2).

    The real public client, retries and dead-product classifier all run; only
    the transport is replaced. Listed products answer with the declared price,
    unknown products answer 404 NOT_FOUND (so the classifier negative-caches them
    as dead, exactly as a delisted product), and anything else answers 503. The
    pooled clients and the dead-product state are reset per test, so no outcome
    depends on an earlier test or on DNS.
    """
    import httpx

    from app.coinbase_api import public_market_data as pmd

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v3/brokerage/market/products":
            return httpx.Response(200, json={"products": [
                _catalog_product(pid, price) for pid, price in public_catalog.items()
            ]}, request=request)
        if path.startswith("/api/v3/brokerage/market/products/"):
            pid = path.rsplit("/", 1)[1]
            if pid in public_catalog:
                    return httpx.Response(200, json=_catalog_product(pid, public_catalog[pid]),
                                      request=request)
            # the retired-product wording observed on prod, naming this product
            message = f'ProductID "{pid}" could not be found'
            return httpx.Response(404, json={"error": "NOT_FOUND", "message": message},
                                  request=request)
        return httpx.Response(503, json={"error": "OFFLINE"}, request=request)

    def _client():
        return httpx.AsyncClient(transport=httpx.MockTransport(_handler), timeout=10.0)

    monkeypatch.setattr(pmd, "_new_public_market_data_client", _client)
    monkeypatch.setattr(pmd, "_PUBLIC_HTTP_CLIENTS", {})
    monkeypatch.setattr(pmd, "_DEAD_PRODUCTS", {})


@pytest.fixture
def gc_paused():
    """Pause the cyclic GC for a timing-budget test.

    After thousands of tests the heap is large, so a single collection landing inside a
    timed section costs more than a micro-benchmark's budget. That measures the suite's
    heap, not the code under test; the budgets themselves stay unchanged.
    """
    import gc
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


@pytest.fixture(autouse=True)
def _isolate_rate_limit_db(monkeypatch):
    """Route rate-limit DB writes to per-test memory instead of production.

    PostgresRateLimitBackend opens sessions on the app engine, whose URL comes
    from the ambient .env — in a production checkout that is the PRODUCTION
    database. Auth tests would otherwise write real rate_limit_attempts rows
    (observed: test keys like ghost@example.com landing in prod) and leak
    un-awaited asyncpg teardown coroutines (RuntimeWarning: Connection._cancel
    never awaited). The in-memory fake preserves counting semantics, so tests
    that trip limits still exercise them.
    """
    import time
    from app.auth_routers import rate_limit_backend as rlb

    attempts: dict[tuple[str, str], list[float]] = {}

    async def _record(category: str, key: str) -> None:
        attempts.setdefault((category, key), []).append(time.monotonic())

    async def _count(category: str, key: str, window_seconds: int) -> int:
        cutoff = time.monotonic() - window_seconds
        return sum(1 for ts in attempts.get((category, key), ()) if ts >= cutoff)

    async def _cleanup() -> None:
        cutoff = time.monotonic() - 3600
        for k in list(attempts):
            attempts[k] = [ts for ts in attempts[k] if ts >= cutoff]
            if not attempts[k]:
                del attempts[k]

    monkeypatch.setattr(rlb, "_db_record", _record)
    monkeypatch.setattr(rlb, "_db_count", _count)
    monkeypatch.setattr(rlb, "_db_cleanup", _cleanup)


# ---------------------------------------------------------------------------
# Account-exchange cache isolation
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate_account_exchange_cache():
    """Clear the account-exchange cache around every test.

    get_account_exchange() caches by account_id in-process, but each test
    gets a fresh (rolled-back or in-memory) database where ids are reused —
    a stale entry would scope one test's bot to another test's venue.
    """
    from app.services.coin_category_filter import reset_account_exchange_cache

    reset_account_exchange_cache()
    yield
    reset_account_exchange_cache()


@pytest.fixture(autouse=True)
def _isolate_ceiling_reservations():
    """Clear in-flight ceiling slots around every test.

    _run_new_position_preflight reserves a per-bot slot held until the
    position commits or the attempt is abandoned. Tests that drive the
    preflight directly (without the full decide flow that releases the
    slot) strand the reservation in the process-global dict; the next
    test reusing the bot id then sees a phantom in-flight deal and its
    ceiling check fails. Observed: speculative_preflight before
    test_signal_processor blocked buys with 'Max concurrent deals (1/1)'.
    """
    from app.trading_engine.signal_processor.buy_ceiling_reservation import (
        _bot_ceiling_reservations,
        _ceiling_reservation_ctx,
    )

    _bot_ceiling_reservations.clear()
    token = _ceiling_reservation_ctx.set(None)
    yield
    _bot_ceiling_reservations.clear()
    _ceiling_reservation_ctx.reset(token)


@pytest.fixture(autouse=True)
async def _close_shared_redis_client():
    """Close the shared Redis singleton after every test.

    app.redis_client.get_redis() memoizes one client with a real connection
    pool. Tests exercising unpatched paths (rate limiting, ATR maps, stream
    health) create it against the local Redis and previously nothing closed
    it — sockets died at GC time inside whatever test ran next, failing
    random victims under -W error. Best-effort: a missing/broken client is
    not a test failure.
    """
    yield
    try:
        from app.redis_client import close_redis

        await close_redis()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Database fixtures
# ---------------------------------------------------------------------------


def _is_postgres_url(url: str) -> bool:
    return "postgresql" in url or "postgres" in url


NET_ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", ""})


def _is_ip_literal(host) -> bool:
    import ipaddress

    try:
        ipaddress.ip_address(str(host))
    except ValueError:
        return False
    return True


def _guard_host_allowed(host) -> bool:
    if host is None or isinstance(host, int):
        return True
    return str(host).lower() in NET_ALLOWED_HOSTS


def _install_network_guard(config):
    """Make outbound non-loopback calls fail loudly and get recorded per test (F2)."""
    import socket

    config._zg_net_violations = []
    config._zg_net_allowed = [False]
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect

    def _record(host):
        config._zg_net_violations.append(str(host))
        return RuntimeError(f"test attempted real network: {host}")

    def guarded_getaddrinfo(host, port, *args, **kwargs):
        # An IP literal resolves locally (no DNS); only names can leave the machine.
        if config._zg_net_allowed[0] or _guard_host_allowed(host) or _is_ip_literal(host):
            return real_getaddrinfo(host, port, *args, **kwargs)
        raise _record(host)

    def guarded_connect(self, address):
        if (config._zg_net_allowed[0] or self.family == socket.AF_UNIX
                or not isinstance(address, tuple) or _guard_host_allowed(address[0])):
            return real_connect(self, address)
        raise _record(address[0])

    socket.getaddrinfo = guarded_getaddrinfo
    socket.socket.connect = guarded_connect
    config._zg_net_restore = (real_getaddrinfo, real_connect)


def pytest_configure(config):
    """Print which database backend the production app uses vs. the test fixture."""
    import os
    from app.config import settings

    config.addinivalue_line(
        "markers",
        "allow_network: test may reach a non-loopback host (opt-out of the network guard)",
    )
    _install_network_guard(config)

    test_db_url = os.environ.get("TEST_DATABASE_URL", "")
    if test_db_url and _is_postgres_url(test_db_url):
        print("\n[TEST DB] PostgreSQL via TEST_DATABASE_URL (dedicated test DB)")
    elif settings.is_postgres:
        print("\n[TEST DB] SQLite file-backed per module (app uses PostgreSQL in production)")
    else:
        print("\n[TEST DB] SQLite file-backed per module")


# SQLite has no named schemas: flatten the 6 PostgreSQL domain schemas
# (auth, trading, reporting, social, content, system) to None. Shared by the
# module file DB below and every per-test async engine.
_SQLITE_SCHEMA_MAP = {
    "auth": None,
    "trading": None,
    "reporting": None,
    "social": None,
    "content": None,
    "system": None,
}


@pytest.fixture(scope="module")
def _module_sqlite_db_file(tmp_path_factory):
    """One file-backed SQLite DB per test module; None on PostgreSQL.

    The full schema is created ONCE per module (synchronously — no event loop
    involved, so no cross-loop hazards). Per-test engines connect to this file
    instead of paying create_all/drop_all per test.

    Why a file, and why per module: sharing one in-memory engine across tests
    would reuse pooled connections across different event loops (every test
    gets a fresh loop under asyncio_default_fixture_loop_scope=function), and
    a multi-connection file engine would change write-serialization versus
    today's single-connection in-memory engine. A per-module file with a
    per-test single-connection engine keeps today's semantics while moving
    the DDL cost from per-test to per-module. tmp_path_factory is
    session-scoped, so each xdist worker gets its own files — no cross-worker
    sharing.
    """
    test_db_url = os.environ.get("TEST_DATABASE_URL", "")
    if test_db_url and _is_postgres_url(test_db_url):
        return None
    from sqlalchemy import create_engine

    from app.models import Base

    db_path = tmp_path_factory.mktemp("zg-test-db") / "test.db"
    sync_engine = create_engine(
        f"sqlite:///{db_path}",
        execution_options={"schema_translate_map": _SQLITE_SCHEMA_MAP},
    )
    try:
        Base.metadata.create_all(sync_engine)
    finally:
        sync_engine.dispose()
    return db_path


@pytest.fixture
async def async_engine(_module_sqlite_db_file):
    """Create an async test database engine.

    Tests always run against an isolated database — never production:
    - Default: file-backed SQLite shared per module (see
      _module_sqlite_db_file). Each test gets its own single-connection
      engine (StaticPool — the same serialization as the old per-test
      in-memory engine) and teardown wipes every row, FK-safe, resetting
      AUTOINCREMENT counters, so the next test starts empty with rowids from
      1, exactly like a fresh database.
    - Set TEST_DATABASE_URL to a dedicated (non-production) PostgreSQL URL to
      run tests with full PostgreSQL fidelity. Tables are created and dropped
      per run. Never set this to the production DATABASE_URL.
    """
    import os
    from sqlalchemy import text
    from app.models import Base

    test_db_url = os.environ.get("TEST_DATABASE_URL", "")

    if test_db_url and _is_postgres_url(test_db_url):
        # Dedicated test PostgreSQL DB — safe to create/drop tables
        engine = create_async_engine(test_db_url, echo=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield engine
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()
    else:
        # Default: per-test engine on the shared per-module file DB.
        from sqlalchemy.pool import StaticPool

        engine = create_async_engine(
            f"sqlite+aiosqlite:///{_module_sqlite_db_file}",
            echo=False,
            poolclass=StaticPool,
            execution_options={"schema_translate_map": _SQLITE_SCHEMA_MAP},
        )
        yield engine
        try:
            async with engine.begin() as conn:
                for table in reversed(Base.metadata.sorted_tables):
                    await conn.execute(table.delete())
                try:
                    await conn.execute(text("DELETE FROM sqlite_sequence"))
                except Exception:
                    pass  # no AUTOINCREMENT tables — nothing to reset
        finally:
            await engine.dispose()


@pytest.fixture
async def db_session(async_engine):
    """Provide a transactional async database session for tests.

    Each test gets its own session that rolls back after the test.
    """
    session_factory = async_sessionmaker(
        async_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with session_factory() as session:
        yield session
        await session.rollback()


# ---------------------------------------------------------------------------
# FastAPI test client
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_db_session(db_session):
    """Override the FastAPI dependency for database sessions."""

    async def _override():
        yield db_session

    return _override


# ---------------------------------------------------------------------------
# Mock exchange client
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_exchange_client():
    """Create a mock exchange client for testing without hitting real APIs."""
    client = MagicMock()
    client.get_account_balance = AsyncMock(return_value={
        "BTC": {"available": "0.01", "hold": "0.005"},
        "USD": {"available": "1000.00", "hold": "0.00"},
    })
    client.get_product_ticker = AsyncMock(return_value={
        "price": "50000.00",
        "bid": "49999.00",
        "ask": "50001.00",
    })
    client.place_order = AsyncMock(return_value={
        "order_id": "test-order-123",
        "status": "pending",
    })
    client.cancel_order = AsyncMock(return_value=True)
    return client


# ---------------------------------------------------------------------------
# Sample data factories
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def sample_candles():
    """Generate sample candle data for strategy tests.

    Session scope: returns a pure factory closure with no shared mutable
    state, so reuse across tests cannot leak order dependence.
    """
    def _make_candles(prices, volume=100.0):
        return [
            {
                "open": p * 0.99,
                "high": p * 1.01,
                "low": p * 0.98,
                "close": p,
                "volume": volume,
            }
            for p in prices
        ]
    return _make_candles


# ---------------------------------------------------------------------------
# Sync DB connection (for schema inspection — PostgreSQL only)
# ---------------------------------------------------------------------------


@pytest.fixture
def db_sync_conn():
    """Synchronous DB connection for schema inspection (PostgreSQL only).

    Used by test_domain_schemas.py to verify table placement in named schemas.
    On SQLite the tests using this fixture are skipped via pytestmark.

    Connection-pool note: the app's async engine pool accumulates connections
    across the test run. On a small PostgreSQL with limited max_connections,
    that can exhaust the pool and leave no slot for our sync connection here
    ("remaining connection slots are reserved for non-replication superuser
    connections"). Dispose both app engines first so slots are free, then
    reconnect via db_utils.
    """
    import os
    import asyncio
    import importlib.util

    # Free connection slots held by the app's async engine pool.
    try:
        from app.database import engine as _app_engine, read_engine as _app_read_engine
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_app_engine.dispose())
            loop.run_until_complete(_app_read_engine.dispose())
        finally:
            loop.close()
    except Exception:
        pass  # Best-effort — if dispose fails we fall through to the connect attempt

    # Load db_utils directly by file path to avoid shadowing from tests/migrations/
    _spec = importlib.util.spec_from_file_location(
        "_db_utils",
        os.path.join(os.path.dirname(__file__), "..", "migrations", "db_utils.py"),
    )
    _db_utils = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_db_utils)
    conn = _db_utils.get_migration_connection()
    yield conn
    conn.close()
