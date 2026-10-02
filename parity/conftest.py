"""Differential parity harness: Python (FastAPI) vs Rust (axum) backends.

Every scenario runs the SAME request against both backends, each on a fresh
copy of the same seeded database, and asserts identical status, key headers,
JSON body, and (for writes) identical resulting database state.

- Python runs in-process through httpx's ASGI transport: no lifespan, so no
  background jobs, monitors, or network I/O start.
- Rust runs as a subprocess (the debug build of ``backend-rs``).
- Both read the prod schema (``parity/schema.sql``) cloned from a template
  and seeded by ``parity/seed.py``.

Run: ``backend/venv/bin/python3 -m pytest parity -q`` (see parity/README.md).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pgcluster  # noqa: E402
import safety  # noqa: E402

# Never let a live credential reach either backend (see safety.py).
safety.scrub_environment()

RUN_DB = "zenith_parity_run"
SEED_DB = "zenith_parity_seed"
JWT_SECRET = "parity-jwt-secret-not-for-production-0123456789abcdef"

# Environment shared by both backends. Set BEFORE importing app.* so the
# Python engine/settings bind to the parity database, never a real one.
PARITY_ENV = {
    "DATABASE_URL": pgcluster.url(RUN_DB, "postgresql+asyncpg"),
    "JWT_SECRET_KEY": JWT_SECRET,
    "JWT_ALGORITHM": "HS256",
    "PROCESS_ROLE": "web",
    "ENVIRONMENT": "development",
    "SINGLE_USER_MODE": "false",
    "REDIS_URL": "redis://127.0.0.1:1/0",  # unreachable on purpose: hermetic
    # Rust portfolio cache off: the suite drives trades then reads through one
    # long-lived server process, so any caching would serve stale fixtures.
    "ZENITH_PORTFOLIO_CACHE_OFF": "1",
    "ENCRYPTION_KEY": "emVuaXRoLXBhcml0eS1mZXJuZXQta2V5LTMyYnl0ZXM=",
}
os.environ.update(PARITY_ENV)
safety.assert_safe_environment()
safety.block_outbound_network()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def database():
    """Cluster up, prod-schema template built, seed database populated."""
    pgcluster.ensure_cluster()
    pgcluster.build_template()
    pgcluster.clone(SEED_DB)
    import seed

    seed.populate(pgcluster.url(SEED_DB, "postgresql+asyncpg"))
    pgcluster.clone(RUN_DB, SEED_DB)
    return seed


@pytest.fixture(scope="session")
def rust_binary():
    subprocess.run(["cargo", "build", "--quiet"], cwd=ROOT / "backend-rs", check=True)
    return ROOT / "backend-rs" / "target" / "debug" / "zenith-server"


@pytest.fixture(scope="session")
def rust_server(database, rust_binary):
    port = _free_port()
    env = {
        **os.environ,
        **PARITY_ENV,
        "DATABASE_URL": pgcluster.url(RUN_DB),
        "ZENITH_RS_PORT": str(port),
        "ZENITH_ENV_FILE": "/nonexistent/.env",
        "ZENITH_REPO_ROOT": str(ROOT),
        "RUST_LOG": "warn",
    }
    proc = subprocess.Popen([str(rust_binary)], env=env)
    base = f"http://127.0.0.1:{port}"
    import httpx

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        proc.kill()
        raise RuntimeError("rust server did not become healthy")
    yield base
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(scope="session")
def py_app(database):
    from app.main import app

    return app


@pytest.fixture(scope="session")
def pair(py_app, rust_server):
    from harness import Pair

    p = Pair(py_app, rust_server, run_db=RUN_DB, seed_db=SEED_DB)
    yield p
    p.close()


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "covers(*routes): 'METHOD /path' routes this parity scenario verifies",
    )


def pytest_addoption(parser):
    parser.addoption("--write-ledger", action="store_true", help="regenerate parity/route_ledger.json")


@pytest.fixture(scope="session", autouse=True)
def _close_shared_http_sessions():
    """Close the market-metrics shared aiohttp session at session teardown.

    The py_app runs with no lifespan, so app shutdown (which now closes the
    session in prod) never fires here — without this the session outlives
    the process and warns "Unclosed client session" at teardown.
    """
    yield
    import asyncio

    from app.services.market_metrics_service import close_shared_session

    asyncio.run(close_shared_session())


def covered_routes(session_items) -> set[str]:
    covered: set[str] = set()
    for item in session_items:
        for mark in item.iter_markers("covers"):
            covered.update(mark.args)
    return covered


@pytest.fixture(scope="session")
def all_items(request):
    return request.session.items
