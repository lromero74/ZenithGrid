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

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

# Pin the whole harness to UTC before anything else runs: pyotp's naive
# datetime.now() timecode follows the local zone and is off by exactly
# 3600 s in a DST-ambiguous local hour, while both backends verify TOTP
# against the true epoch. Set at import so the spawned Rust/Python servers
# inherit it too.
os.environ["TZ"] = "UTC"
if hasattr(time, "tzset"):
    time.tzset()

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pgcluster  # noqa: E402
import safety  # noqa: E402

# Never let a live credential reach either backend (see safety.py).
safety.scrub_environment()


def _pin_frontend_dist() -> None:
    """main.py only registers the SPA catch-all (GET /{full_path:path}) and /assets
    when a built frontend exists, so parity results used to depend on whether that
    checkout happened to hold frontend/dist (fresh worktrees do not). Pin a stub
    build so the Python route table is the same everywhere. Must run before
    app.main is imported."""
    import tempfile

    import app.utils.resource_paths as resource_paths

    stub = Path(tempfile.mkdtemp(prefix="parity-dist-"))
    (stub / "assets").mkdir()
    (stub / "index.html").write_text("<!doctype html><title>parity</title>", encoding="utf-8")
    resource_paths.get_frontend_dist_path = lambda: stub


_pin_frontend_dist()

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


# Safety rule: the Rust subprocess must not reach the internet either. reqwest
# (feature system-proxy) honours these, so every outbound call fails fast;
# loopback (harness -> Rust, Rust -> parity Postgres) bypasses the proxy.
_BLACKHOLE = "http://127.0.0.1:9"
BLACKHOLE_PROXY_ENV = {
    **{k: _BLACKHOLE for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")},
    "NO_PROXY": "127.0.0.1,localhost",
    "no_proxy": "127.0.0.1,localhost",
}


@pytest.fixture(scope="session")
def rust_binary():
    subprocess.run(["cargo", "build", "--quiet"], cwd=ROOT / "backend-rs", check=True)
    # Honour CARGO_TARGET_DIR (parallel agents/worktrees build into their own dirs).
    target = Path(os.environ.get("CARGO_TARGET_DIR") or ROOT / "backend-rs" / "target")
    if not target.is_absolute():
        target = ROOT / "backend-rs" / target
    return target / "debug" / "zenith-server"


class SesCapture:
    """Loopback stand-in for SES: records every SendEmail form the Rust server
    posts (the Rust process has no other route out). ``status`` can be flipped
    to exercise the send-failure paths."""

    def __init__(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from urllib.parse import parse_qsl

        self.sent: list[dict] = []
        self.status = 200
        cap = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                cap.sent.append({"form": dict(parse_qsl(body)), "auth": self.headers.get("Authorization", "")})
                self.send_response(cap.status)
                self.end_headers()
                self.wfile.write(b"<SendEmailResponse/>")

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reset(self):
        self.sent.clear()
        self.status = 200

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="session")
def ses_capture():
    cap = SesCapture()
    yield cap
    cap.close()


FRONTEND_URL = "https://parity.test"
SES_SENDER = "noreply@parity.test"


@pytest.fixture(scope="session")
def rust_server(database, rust_binary, ses_capture):
    port = _free_port()
    env = {
        **os.environ,
        **PARITY_ENV,
        "DATABASE_URL": pgcluster.url(RUN_DB),
        "ZENITH_RS_PORT": str(port),
        "ZENITH_ENV_FILE": "/nonexistent/.env",
        "ZENITH_REPO_ROOT": str(ROOT),
        "RUST_LOG": "warn",
        # Rust-only SES wiring: fake keys + loopback capture endpoint, so the
        # email sends are observable without any real network or credential.
        "EMAIL_PROVIDER": "ses",
        "SES_ENABLED": "true",
        "SES_SENDER_EMAIL": SES_SENDER,
        "AWS_ACCESS_KEY_ID": "AKIDPARITYFAKE",
        "AWS_SECRET_ACCESS_KEY": "parity-fake-secret",
        "SES_ENDPOINT_URL": ses_capture.url,
        "FRONTEND_URL": FRONTEND_URL,
        **BLACKHOLE_PROXY_ENV,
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


def bytes_mismatch_summary(left: bytes, right: bytes) -> list[str]:
    """Short report for two unequal byte strings. pytest's default assertion diff runs difflib over
    the whole blob, which is quadratic and ran for over an hour on a mismatched golden fixture in CI."""
    first = next((i for i, (a, b) in enumerate(zip(left, right)) if a != b), min(len(left), len(right)))
    return [
        f"bytes differ: {len(left)} vs {len(right)} bytes, first difference at offset {first}",
        f"  left : ...{left[max(0, first - 40):first + 40]!r}",
        f"  right: ...{right[max(0, first - 40):first + 40]!r}",
    ]


def pytest_assertrepr_compare(op, left, right):
    if op == "==" and isinstance(left, bytes) and isinstance(right, bytes):
        return bytes_mismatch_summary(left, right)
    return None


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


_COVERS_DUMP_ENV = "PARITY_COVERS_DUMP"


class _CoveredOnly(list):
    """Stand-in for the item list: carries precomputed covers() routes."""

    def __init__(self, routes: set[str]):
        super().__init__()
        self.routes = routes


def covered_routes(session_items) -> set[str]:
    if isinstance(session_items, _CoveredOnly):
        return set(session_items.routes)
    covered: set[str] = set()
    for item in session_items:
        for mark in item.iter_markers("covers"):
            covered.update(mark.args)
    return covered


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(session, config, items):
    # Remember the FULL collection before -k deselects anything: route coverage
    # comes from every scenario's covers() markers, so a subset run must not
    # compute (or --write-ledger) a ledger from only the selected tests.
    config._parity_all_items = list(items)
    # Child of _full_suite_covered_routes(): report coverage instead of testing.
    dump = os.environ.get(_COVERS_DUMP_ENV)
    if dump:
        Path(dump).write_text(json.dumps(sorted(covered_routes(items))))


def _full_suite_covered_routes(tmp_dir: Path) -> set[str]:
    """covers() routes of the WHOLE parity suite, via a collect-only child.

    Needed when the run was narrowed by file (`pytest parity/test_ledger.py`):
    only that file is collected, so coverage computed from the live items
    would be empty and every ledger test would misreport (the old
    "pre-existing" red trio)."""
    out = tmp_dir / "covers.json"
    env = {**os.environ, _COVERS_DUMP_ENV: str(out)}
    subprocess.run(
        [sys.executable, "-m", "pytest", str(Path(__file__).parent), "--collect-only", "-q"],
        check=True, env=env, capture_output=True, cwd=str(Path(__file__).parent),
    )
    return set(json.loads(out.read_text()))


@pytest.fixture(scope="session")
def all_items(request, tmp_path_factory):
    """Full-suite collection, or (when narrowed by file) a stand-in carrying
    the full suite's covers() routes. Consumers only call covered_routes()."""
    items = getattr(request.config, "_parity_all_items", request.session.items)
    if os.environ.get(_COVERS_DUMP_ENV):
        return items
    args = [a for a in request.config.args if a not in ("", ".")]
    root = Path(__file__).parent.resolve()
    if any(Path(a.split("::")[0]).resolve() != root for a in args):
        return _CoveredOnly(_full_suite_covered_routes(tmp_path_factory.mktemp("covers")))
    return items
