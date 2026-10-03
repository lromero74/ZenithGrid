"""Parity: Valkey-backed stream health reads + product precision (batch B).

Covers backend-rs/src/routes/ops_meta.rs. Held python-side (ledger PYTHON_ONLY):
shutdown trio, pair-monitor status/sync, monitor start/stop (in-process
singletons of the web process) and coin-icons (CoinCap network + disk cache).

The session harness points REDIS_URL at an unreachable port, so the stream
health scenarios use a module-level pair whose backends both read one
throwaway redis-server (same approach as test_bots_detail.telemetry_pair).
"""

import json
import os
import subprocess
import time

import pytest

import seed
from test_bots_detail import _free_port, telemetry_redis  # noqa: F401  (fixture)

HEALTH = "GET /api/market-stream/health"
WARMUP = "GET /api/market-stream/warmup"
PRECISION = "GET /api/product-precision/{product_id}"
KEY = "zenith:market-stream:health"

ADMIN = seed.token(seed.ADMIN_ID)
USER = seed.token(seed.USER_ID)


@pytest.fixture(scope="module")
def redis_pair(telemetry_redis, database, py_app, rust_binary):  # noqa: F811
    import httpx
    import redis as redis_lib
    import redis.asyncio as aioredis

    import conftest as conftest_mod
    import pgcluster
    from conftest import RUN_DB, SEED_DB
    from harness import Pair

    import app.routers.system_router as sr

    holder = {}
    orig = sr.get_redis

    async def fake_get_redis():
        if "client" not in holder:
            holder["client"] = aioredis.from_url(telemetry_redis, decode_responses=True)
        return holder["client"]

    sr.get_redis = fake_get_redis
    port = _free_port()
    env = {**os.environ, **conftest_mod.PARITY_ENV,
           "DATABASE_URL": pgcluster.url(RUN_DB),
           "REDIS_URL": telemetry_redis,
           "ZENITH_RS_PORT": str(port),
           "ZENITH_ENV_FILE": "/nonexistent/.env",
           "ZENITH_REPO_ROOT": str(conftest_mod.ROOT),
           "RUST_LOG": "warn"}
    proc = subprocess.Popen([str(rust_binary)], env=env)
    base = f"http://127.0.0.1:{port}"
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
    p = Pair(py_app, base, run_db=RUN_DB, seed_db=SEED_DB)
    p.orig_get_redis = orig
    p.redis = redis_lib.Redis.from_url(telemetry_redis, decode_responses=True)
    yield p
    sr.get_redis = orig
    if "client" in holder:
        p.loop.run_until_complete(holder["client"].aclose())
    p.redis.close()
    p.rust.close()
    p.loop.run_until_complete(p.loop.shutdown_asyncgens())
    p.loop.close()
    proc.terminate()
    proc.wait(timeout=10)


def _publish(pair, value):
    if value is None:
        pair.redis.delete(KEY)
    else:
        pair.redis.set(KEY, value if isinstance(value, str) else json.dumps(value))


SNAPSHOT = {"status": "ok", "messages": 12, "lag_seconds": 0.5, "ratio": 1.0,
            "nested": {"a": [1, 2, {"b": None}], "t": True},
            "warmup": {"percent": 42.5, "complete": False, "eta_seconds": 90,
                       "gaps": 3}}


@pytest.mark.covers(HEALTH, WARMUP)
@pytest.mark.parametrize("path", ["/api/market-stream/health", "/api/market-stream/warmup"])
def test_stream_auth(redis_pair, path):
    _publish(redis_pair, SNAPSHOT)
    redis_pair.call("GET", path).assert_same()
    r = redis_pair.call("GET", path, token=USER).assert_same()
    assert r.py.status == 403


@pytest.mark.covers(HEALTH)
def test_health_present(redis_pair):
    _publish(redis_pair, SNAPSHOT)
    r = redis_pair.call("GET", "/api/market-stream/health", token=ADMIN).assert_same()
    assert r.py.status == 200 and r.py.json["messages"] == 12  # not a 503-vs-503 pass


@pytest.mark.covers(WARMUP)
def test_warmup_present(redis_pair):
    _publish(redis_pair, SNAPSHOT)
    r = redis_pair.call("GET", "/api/market-stream/warmup", token=ADMIN).assert_same()
    assert r.py.status == 200 and r.py.json["percent"] == 42.5


@pytest.mark.covers(HEALTH, WARMUP)
@pytest.mark.parametrize("path", ["/api/market-stream/health", "/api/market-stream/warmup"])
@pytest.mark.parametrize("payload", [None, "not json {", "[1, 2]", '"str"', "null"])
def test_stream_unavailable(redis_pair, path, payload):
    _publish(redis_pair, payload)
    r = redis_pair.call("GET", path, token=ADMIN).assert_same()
    assert r.py.status == 503


@pytest.mark.covers(WARMUP)
@pytest.mark.parametrize("payload", [{"status": "ok"}, {"warmup": None},
                                     {"warmup": [1]}, {"warmup": "x"}, {"warmup": {}}])
def test_warmup_missing_or_malformed(redis_pair, payload):
    _publish(redis_pair, payload)
    redis_pair.call("GET", "/api/market-stream/warmup", token=ADMIN).assert_same()


@pytest.mark.covers(HEALTH, WARMUP)
@pytest.mark.parametrize("path", ["/api/market-stream/health", "/api/market-stream/warmup"])
def test_stream_redis_unreachable(pair, redis_pair, monkeypatch, path):
    # Hermetic session pair: REDIS_URL points at a dead port -> 503 both sides.
    import app.routers.system_router as sr

    monkeypatch.setattr(sr, "get_redis", redis_pair.orig_get_redis)
    r = pair.call("GET", path, token=ADMIN).assert_same()
    assert r.py.status == 503


@pytest.mark.covers(PRECISION)
@pytest.mark.parametrize("product", ["BTC-USD", "ETH-BTC", "FOO-USD", "FOO-BTC",
                                     "FOO-USDC", "NODASH", "A-B-C", "FOO-", "-USD",
                                     "foo-usd", "BTC%2DUSD", "%C3%A9-USD"])
def test_product_precision(pair, product):
    r = pair.call("GET", f"/api/product-precision/{product}").assert_same()
    assert r.py.status == 200


@pytest.mark.covers(PRECISION)
def test_product_precision_known_and_default_differ(pair):
    known = pair.call("GET", "/api/product-precision/BTC-USD").assert_same()
    unknown = pair.call("GET", "/api/product-precision/ZZZZ-USD").assert_same()
    assert known.py.json["product_id"] == "BTC-USD"
    assert unknown.py.json["quote_decimals"] == 2
    btc = pair.call("GET", "/api/product-precision/ZZZZ-BTC").assert_same()
    assert btc.py.json["quote_decimals"] == 8
