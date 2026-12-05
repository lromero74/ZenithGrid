"""Parity: GET /api/products (Rust signed-client port, batch-a1).

Reads the shared product catalog; sandbox has no network so the live
fetch fails deterministically on BOTH sides (500). What's pinned here:
auth, validation, rule-12 scoping (stranger + unknown -> 404 both sides).
The live shape (filter/sort/display-name) is pinned by the recorded-data
unit tests in backend-rs (shape_products) and the route integration tests
in backend-rs/tests/products_http.rs; live paper diffs are a separate gate.
"""

import pytest

import seed

PRODUCTS = "GET /api/products"


def call(pair, path, user_id=None, params=None):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("GET", path, token=token, params=params)


@pytest.mark.covers(PRODUCTS)
def test_products_requires_auth(pair):
    call(pair, "/api/products").assert_same()


@pytest.mark.covers(PRODUCTS)
def test_products_unknown_account(pair):
    call(pair, "/api/products", seed.USER_ID, {"account_id": 9999}).assert_same()


@pytest.mark.covers(PRODUCTS)
def test_products_inaccessible_to_stranger(pair):
    # Account 2 belongs to ADMIN; USER must get 404 on both sides.
    call(pair, "/api/products", seed.USER_ID, {"account_id": 2}).assert_same()


@pytest.mark.covers(PRODUCTS)
def test_products_bad_account_id(pair):
    call(pair, "/api/products", seed.USER_ID, {"account_id": "abc"}).assert_same()


@pytest.mark.covers(PRODUCTS)
def test_products_upstream_failure_is_500(pair):
    # No network in the sandbox: the catalog fetch fails on both sides.
    call(pair, "/api/products", seed.USER_ID).assert_same()


@pytest.mark.covers(PRODUCTS)
def test_products_account_leg_upstream_failure_is_500(pair):
    # Account 1 belongs to USER (passes the scope check), then the per-
    # account/system fetch fails on both sides.
    call(pair, "/api/products", seed.USER_ID, {"account_id": 1}).assert_same()


COINS = "GET /api/coins"


@pytest.mark.covers(COINS)
def test_coins_needs_no_auth(pair):
    # The route takes no credentials on either side; offline the shared
    # catalog fetch fails identically.
    call(pair, "/api/coins").assert_same()


@pytest.mark.covers(COINS)
def test_coins_upstream_failure_is_500(pair):
    call(pair, "/api/coins").assert_same()
