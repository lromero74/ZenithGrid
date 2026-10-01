"""Parity: GET /api/bots/{bot_id}/logs (app/bot_routers/bot_ai_logs_router.py)."""

import pytest

import seed

LOGS = "GET /api/bots/{bot_id}/logs"


def get(pair, user_id, bot_id, params=None):
    return pair.call("GET", f"/api/bots/{bot_id}/logs", token=seed.token(user_id), params=params)


@pytest.mark.covers(LOGS)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.USER_ID, seed.USER_BOT),            # owner
    (seed.OTHER_ID, seed.USER_BOT),           # active shadow member
    (seed.EXPIRED_MEMBER_ID, seed.USER_BOT),  # expired membership -> 404
    (seed.USER_ID, seed.ADMIN_BOT),           # someone else's bot -> 404
    (seed.ADMIN_ID, seed.USER_BOT),           # superuser gets no bypass here -> 404
    (seed.USER_ID, seed.USER_BOT_NO_ACCOUNT),  # owned bot without an account
    (seed.USER_ID, 999),                      # unknown bot
])
def test_access(pair, user_id, bot_id):
    get(pair, user_id, bot_id).assert_same()


@pytest.mark.covers(LOGS)
@pytest.mark.parametrize("params", [
    {"limit": 2},
    {"limit": 2, "offset": 1},
    {"offset": 10},
    {"product_id": "ETH-USD"},
    {"product_id": ""},
    {"position_id": 7},
    {"since": "2026-09-01T11:00:00"},
    {"since": "2026-09-02"},
    {"since": "2026-09-01T11:30:00.123456"},
    {"since": "1756800000"},
    {"product_id": "ETH-USD", "position_id": 7, "limit": 1},
    {"since": "2026-09-01T11:00:00Z"},
    {"since": "2026-09-01T13:00:00+02:00"},
    {"offset": -1},
])
def test_filters(pair, params):
    get(pair, seed.USER_ID, seed.USER_BOT, params).assert_same()


@pytest.mark.covers(LOGS)
@pytest.mark.parametrize("path_bot,params", [
    ("abc", None),
    (seed.USER_BOT, {"limit": 0}),
    (seed.USER_BOT, {"limit": 1001}),
    (seed.USER_BOT, {"limit": "ten"}),
    (seed.USER_BOT, {"offset": "x"}),
    (seed.USER_BOT, {"position_id": "seven"}),
    (seed.USER_BOT, {"since": "yesterday"}),
    (seed.USER_BOT, {"limit": 0, "offset": "x", "since": "nope"}),
    ("abc", {"limit": 0}),
])
def test_validation_errors(pair, path_bot, params):
    pair.call("GET", f"/api/bots/{path_bot}/logs", token=seed.token(seed.USER_ID), params=params).assert_same()


@pytest.mark.covers(LOGS)
def test_requires_auth(pair):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/logs").assert_same()
