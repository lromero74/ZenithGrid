"""Parity: GET /api/positions/exit-progress/by-account (sale-in-progress reads).

Covers auth, account scoping (404 when the account is not accessible),
validation, and the shaped case: seeded position 108 (partial_sell chunks
plus a live ladder generation) vs omitted positions (101/102/104/106/107
no progress; 109 abandoned all-cancelled ladder, hidden).
"""

import pytest

import seed

EXITP = "GET /api/positions/exit-progress/by-account"


def get(pair, user_id, params):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("GET", "/api/positions/exit-progress/by-account",
                     token=token, params=params)


@pytest.mark.covers(EXITP)
@pytest.mark.parametrize("user_id,params", [
    (seed.USER_ID, {"account_id": seed.USER_ACCOUNT}),   # -> {"108": shaped}
    (seed.USER_ID, {"account_id": seed.ADMIN_ACCOUNT}),   # not accessible -> 404
    (seed.USER_ID, {"account_id": 999}),                  # missing -> 404
    (seed.ADMIN_ID, {"account_id": seed.USER_ACCOUNT}),   # not accessible -> 404
    (seed.ADMIN_ID, {"account_id": seed.ADMIN_ACCOUNT}),  # 105 open, no progress -> {}
    (seed.OTHER_ID, {"account_id": seed.USER_ACCOUNT}),   # shared-account rule
    (seed.USER_ID, None),                                 # required query -> 422
    (seed.USER_ID, {"account_id": "x"}),                  # wrong type -> 422
    (None, {"account_id": seed.USER_ACCOUNT}),            # no auth
])
def test_exit_progress_by_account(pair, user_id, params):
    get(pair, user_id, params).assert_same()
