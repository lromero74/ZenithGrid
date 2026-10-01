"""Parity: order-history routes (routers/order_history.py)."""

import pytest

import seed

LIST = "GET /api/order-history/"
FAILED = "GET /api/order-history/failed"
PAGINATED = "GET /api/order-history/failed/paginated"
STATS = "GET /api/order-history/stats"


def call(pair, path, user_id, params=None):
    return pair.call("GET", path, token=seed.token(user_id), params=params)


@pytest.mark.covers(LIST)
@pytest.mark.parametrize("user_id,params", [
    (seed.USER_ID, None),
    (seed.USER_ID, {"status": "success"}),
    (seed.USER_ID, {"status": "failed"}),
    (seed.USER_ID, {"status": "canceled"}),
    (seed.USER_ID, {"status": "bogus"}),
    (seed.USER_ID, {"bot_id": seed.USER_BOT}),
    (seed.USER_ID, {"bot_id": seed.ADMIN_BOT}),      # someone else's bot -> []
    (seed.USER_ID, {"bot_id": 999}),
    (seed.USER_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.USER_ID, {"account_id": seed.ADMIN_ACCOUNT}),  # not accessible -> []
    (seed.USER_ID, {"account_id": 999}),
    (seed.OTHER_ID, None),                          # shadow on account 1
    (seed.OTHER_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.ADMIN_ID, None),
    (seed.USER_ID, {"limit": 2}),
    (seed.USER_ID, {"limit": 1, "offset": 1}),
    (seed.USER_ID, {"limit": 0}),
    (seed.USER_ID, {"limit": 1001}),
    (seed.USER_ID, {"limit": "x"}),
    (seed.USER_ID, {"offset": -1}),
    (seed.USER_ID, {"bot_id": "x"}),
    (seed.USER_ID, {"account_id": "x"}),
])
def test_order_history_list(pair, user_id, params):
    call(pair, "/api/order-history/", user_id, params).assert_same()


@pytest.mark.covers(LIST)
def test_order_history_list_requires_auth(pair):
    pair.call("GET", "/api/order-history/").assert_same()


@pytest.mark.covers(FAILED)
@pytest.mark.parametrize("user_id,params", [
    (seed.USER_ID, None),
    (seed.USER_ID, {"bot_id": seed.USER_BOT}),
    (seed.USER_ID, {"bot_id": seed.ADMIN_BOT}),
    (seed.USER_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.OTHER_ID, None),
    (seed.ADMIN_ID, None),                          # no failed orders -> []
    (seed.USER_ID, {"limit": 1}),
    (seed.USER_ID, {"limit": 0}),
    (seed.USER_ID, {"limit": 501}),
    (seed.USER_ID, {"limit": "x"}),
])
def test_failed_orders(pair, user_id, params):
    call(pair, "/api/order-history/failed", user_id, params).assert_same()


@pytest.mark.covers(FAILED)
def test_failed_orders_requires_auth(pair):
    pair.call("GET", "/api/order-history/failed").assert_same()


@pytest.mark.covers(PAGINATED)
@pytest.mark.parametrize("user_id,params", [
    (seed.USER_ID, None),
    (seed.USER_ID, {"page": 2, "page_size": 1}),
    (seed.USER_ID, {"page": 9, "page_size": 1}),    # past the end -> []
    (seed.USER_ID, {"bot_id": 999}),                # total 0 -> total_pages 1
    (seed.USER_ID, {"account_id": seed.ADMIN_ACCOUNT}),
    (seed.ADMIN_ID, None),                          # total 0, int metadata
    (seed.OTHER_ID, None),
    (seed.USER_ID, {"page": 0}),
    (seed.USER_ID, {"page": "x"}),
    (seed.USER_ID, {"page_size": 0}),
    (seed.USER_ID, {"page_size": 101}),
])
def test_failed_orders_paginated(pair, user_id, params):
    call(pair, "/api/order-history/failed/paginated", user_id, params).assert_same()


@pytest.mark.covers(PAGINATED)
def test_failed_orders_paginated_requires_auth(pair):
    pair.call("GET", "/api/order-history/failed/paginated").assert_same()


@pytest.mark.covers(STATS)
@pytest.mark.parametrize("user_id,params", [
    (seed.USER_ID, None),
    (seed.USER_ID, {"bot_id": seed.USER_BOT}),
    (seed.USER_ID, {"bot_id": 999}),                # total 0 -> int zeros
    (seed.USER_ID, {"account_id": seed.ADMIN_ACCOUNT}),
    (seed.ADMIN_ID, None),                          # 1/1 -> 100.0 / 0.0
    (seed.OTHER_ID, None),
    (seed.USER_ID, {"bot_id": "x"}),
])
def test_order_stats(pair, user_id, params):
    call(pair, "/api/order-history/stats", user_id, params).assert_same()


@pytest.mark.covers(STATS)
def test_order_stats_requires_auth(pair):
    pair.call("GET", "/api/order-history/stats").assert_same()
