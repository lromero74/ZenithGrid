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

import pytest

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
    hdr = {"cf-connecting-ip": "203.0.113.77"}
    for i in range(120):
        r = pair.call("GET", "/api/version", headers=hdr)
        assert r.py.status == r.rs.status == 200, i
    blocked = pair.call("GET", "/api/version", headers=hdr).assert_same()  # the 121st
    assert blocked.rs.status == 429
    assert blocked.rs.headers.get("retry-after") == blocked.py.headers.get("retry-after") == "60"
    pair.call("GET", "/api/version", headers={"cf-connecting-ip": "203.0.113.78"}, ignore=()).assert_same()
    # XFF: rightmost non-loopback hop is the bucket key, so a new hop is independent.
    pair.call("GET", "/api/version", headers={"x-forwarded-for": "6.6.6.6, 203.0.113.77"}).assert_same()
