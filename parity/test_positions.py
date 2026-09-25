"""Parity: GET /api/positions/ (position_routers/position_query_router.get_positions)."""

import pytest

import seed

LIST = "GET /api/positions/"


def get(pair, user_id, params=None):
    return pair.call("GET", "/api/positions/", token=seed.token(user_id), params=params,
                     unordered=set())


@pytest.mark.covers(LIST)
@pytest.mark.parametrize("user_id,params", [
    (seed.USER_ID, None),
    (seed.USER_ID, {"status": "open"}),
    (seed.USER_ID, {"status": "closed"}),
    (seed.USER_ID, {"status": "weird"}),
    (seed.USER_ID, {"limit": 2}),
    (seed.USER_ID, {"limit": 2, "offset": 2}),
    (seed.USER_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.OTHER_ID, None),                                # owns nothing -> []
    (seed.OTHER_ID, {"account_id": seed.USER_ACCOUNT}),   # pinned shared account: allowed
    (seed.USER_ID, {"account_id": seed.ADMIN_ACCOUNT}),   # not accessible -> 403
    (seed.USER_ID, {"account_id": 999}),
    (seed.ADMIN_ID, {"status": "open"}),
    (seed.USER_ID, {"account_id": "x"}),
    (seed.USER_ID, {"limit": 0}),
    (seed.USER_ID, {"offset": -1}),
])
def test_positions(pair, user_id, params):
    get(pair, user_id, params).assert_same()


@pytest.mark.covers(LIST)
def test_positions_requires_auth(pair):
    pair.call("GET", "/api/positions/").assert_same()
