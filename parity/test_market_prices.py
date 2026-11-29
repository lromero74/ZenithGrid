"""Parity: public market price reads served by Rust.

GET /api/ticker/{product_id}, GET /api/prices/batch,
GET /api/market/btc-usd-price and GET /api/market/eth-usd-price.

Ported onto the Rust public/HMAC price sources (backend-rs/src/routes/
market_data.rs). The sandbox holds no system exchange credentials and blocks
outbound network, so the reachable paths are input validation (400/422) and
the deterministic upstream-failure shapes: a failed single quote is the 500
"An internal error occurred", while a batch with no resolvable price is a 200
with an empty ``prices`` map (the per-product fallback swallows failures).
Success shaping (mid-price vs last-trade, stable pairs, negative caching,
bulk-then-fallback merge order, the 20-product fallback cap) is pinned by
recorded-transport unit tests in backend-rs/src/routes/market_data.rs and
backend-rs/src/account_client.rs.
"""

import time

import pytest

LIMITER_WINDOW_SECONDS = 60.0


def limiter_outcome(
    elapsed: float, python_status: int, rust_status: int, window: float = LIMITER_WINDOW_SECONDS
) -> str:
    """Classify the 121st public-limiter request of one attempt.

    "ok": both backends blocked it. "rolled": it was allowed but the setup took a
    full window, so early timestamps may have expired (retry on a fresh IP).
    "fail": allowed inside one window, which is a real limiter divergence or a bug.
    """
    if python_status == rust_status == 429:
        return "ok"
    if elapsed >= window:
        return "rolled"
    return "fail"


def test_limiter_outcome_ok_when_both_backends_block():
    assert limiter_outcome(0.5, 429, 429) == "ok"
    assert limiter_outcome(75.0, 429, 429) == "ok"


def test_limiter_outcome_rolled_when_the_window_could_have_expired():
    # Setup took a full window or more, so early timestamps could expire before request 121.
    assert limiter_outcome(75.0, 200, 200) == "rolled"
    assert limiter_outcome(60.0, 429, 200) == "rolled"


def test_limiter_outcome_fails_on_a_real_200_inside_one_window():
    assert limiter_outcome(5.0, 200, 200) == "fail"
    assert limiter_outcome(59.9, 200, 200) == "fail"
    assert limiter_outcome(5.0, 429, 200) == "fail"


TICKER = "GET /api/ticker/{product_id}"
BATCH = "GET /api/prices/batch"
BTC = "GET /api/market/btc-usd-price"
ETH = "GET /api/market/eth-usd-price"

NOW = ("time",)


# --- ticker ---------------------------------------------------------------

@pytest.mark.covers(TICKER)
@pytest.mark.parametrize("pid", ["btc-usd", "BTC", "BTC-", "-USD", "BTC_USD", "BTC-USD-"])
def test_ticker_invalid_product_is_400(pair, pid):
    pair.call("GET", f"/api/ticker/{pid}").assert_same()


@pytest.mark.covers(TICKER)
def test_ticker_upstream_failure_is_500(pair):
    pair.call("GET", "/api/ticker/BTC-USD", ignore=NOW).assert_same()


@pytest.mark.covers(TICKER)
def test_ticker_stable_pair_needs_no_upstream(pair):
    pair.call("GET", "/api/ticker/USDC-USD", ignore=NOW).assert_same()


# --- prices/batch -----------------------------------------------------------

@pytest.mark.covers(BATCH)
def test_batch_missing_products_is_422(pair):
    pair.call("GET", "/api/prices/batch").assert_same()


@pytest.mark.covers(BATCH)
@pytest.mark.parametrize("raw", ["", " , ,", ",,"])
def test_batch_no_products_is_400(pair, raw):
    pair.call("GET", "/api/prices/batch", params={"products": raw}).assert_same()


@pytest.mark.covers(BATCH)
def test_batch_too_many_products_is_400(pair):
    raw = ",".join(f"A{i}-USD" for i in range(201))
    pair.call("GET", "/api/prices/batch", params={"products": raw}).assert_same()


@pytest.mark.covers(BATCH)
def test_batch_dedup_keeps_cap_at_200(pair):
    # 200 distinct + duplicates stays under the cap: only the failure shape remains.
    raw = ",".join(f"A{i}-USD" for i in range(200)) + ",A0-USD"
    pair.call("GET", "/api/prices/batch", params={"products": raw}, ignore=NOW).assert_same()


@pytest.mark.covers(BATCH)
def test_batch_invalid_product_is_400(pair):
    pair.call("GET", "/api/prices/batch", params={"products": "BTC-USD,eth-usd"}).assert_same()


@pytest.mark.covers(BATCH)
def test_batch_upstream_failure_is_empty_prices(pair):
    pair.call("GET", "/api/prices/batch", params={"products": "BTC-USD, ETH-USD"}, ignore=NOW).assert_same()


@pytest.mark.covers(BATCH)
def test_batch_stable_pair_resolves_without_upstream(pair):
    pair.call("GET", "/api/prices/batch", params={"products": "USDC-USD,BTC-USD"}, ignore=NOW).assert_same()


# --- BTC/ETH USD --------------------------------------------------------------

@pytest.mark.covers(BTC)
def test_btc_usd_upstream_failure_is_500(pair):
    pair.call("GET", "/api/market/btc-usd-price", ignore=NOW).assert_same()


@pytest.mark.covers(ETH)
def test_eth_usd_upstream_failure_is_500(pair):
    pair.call("GET", "/api/market/eth-usd-price", ignore=NOW).assert_same()


# --- public per-IP rate limiter (PublicEndpointRateLimiter) ----------------

@pytest.mark.covers("GET /api/version")
def test_public_limiter_429_after_120_per_ip_and_other_ip_independent(pair):
    # The limiter is a sliding 60 s window per IP. If the 120 setup requests take a
    # full window (slow under the full suite), early timestamps expire before the
    # 121st request. That is detected and retried on a fresh IP; it is not a pass.
    for attempt in range(2):
        ip = f"203.0.113.{77 + 10 * attempt}"
        hdr = {"cf-connecting-ip": ip}
        started = time.monotonic()
        import asyncio
        pairs = exhaust_public_limiter(
            lambda: asyncio.run(pair._py("GET", "/api/version", headers=hdr)).status,
            lambda: pair._rs("GET", "/api/version", headers=hdr).status,
            headers=hdr,
        )
        for i, (py_status, rs_status) in enumerate(pairs):
            assert py_status == rs_status == 200, i
        blocked = pair.call("GET", "/api/version", headers=hdr)  # the 121st
        outcome = limiter_outcome(time.monotonic() - started, blocked.py.status, blocked.rs.status)
        if outcome == "ok":
            blocked.assert_same()
            assert blocked.rs.headers.get("retry-after") == blocked.py.headers.get("retry-after") == "60"
            break
        assert outcome == "rolled", (
            f"121st request: python={blocked.py.status} rust={blocked.rs.status} within one window"
        )
    else:
        pytest.fail("the 60 s window rolled during setup on every attempt")
    pair.call("GET", "/api/version", headers={"cf-connecting-ip": "203.0.113.78"}, ignore=()).assert_same()
    # XFF: rightmost non-loopback hop is the bucket key, so a new hop is independent.
    pair.call("GET", "/api/version", headers={"x-forwarded-for": f"6.6.6.6, {ip}"}).assert_same()


# --- T-flaky-limiter-2: load-proof setup (120 concurrent GETs, then a sequential 121st) ---

def exhaust_public_limiter(py_get, rs_get, headers, n=120, workers=24):
    """Send n identical GETs to both backends concurrently; return [(py_status, rs_status), ...].

    Concurrency keeps the setup inside one 60 s limiter window however slow the machine is.
    py_get/rs_get take no arguments and return an HTTP status (the caller binds the request).
    """
    from concurrent.futures import ThreadPoolExecutor

    def one(_):
        return (py_get(), rs_get())
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, range(n)))


def test_setup_is_concurrent_and_returns_one_pair_per_request():
    import threading
    import time as _time

    seen = {"active": 0, "peak": 0}
    lock = threading.Lock()

    def slow_py():
        with lock:
            seen["active"] += 1
            seen["peak"] = max(seen["peak"], seen["active"])
        _time.sleep(0.02)
        with lock:
            seen["active"] -= 1
        return 200

    def slow_rs():
        return 200
    pairs = exhaust_public_limiter(slow_py, slow_rs, headers={}, n=120, workers=24)
    assert len(pairs) == 120
    assert all(p == (200, 200) for p in pairs)
    assert 1 < seen["peak"] <= 24  # really concurrent, and bounded by the worker cap
