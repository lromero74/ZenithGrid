"""Parity: social batch (friends writes, telegram, users, settings).

Covers the 19 ported routes; deliberately NOT covered (stay Python-side):
- GET /api/friends/online (needs live ws presence + game-room process state
  that does not exist in Rust; a port would return [] in production)
- POST /api/settings + POST /api/test-connection (need a live signed
  exchange client via Depends(get_coinbase); 503 without one)

Offline notes (parity blocks network, seed accounts carry no API keys):
- Friend-request rate limiting is process-local on both sides; every scenario
  runs py-then-rs in lockstep so both buckets stay in sync. Per-user POST
  /api/friends/request calls stay under the 20/hour window except the
  dedicated 429 scenario (admin).
- Telegram /test and webhook command replies attempt a real Telegram send;
  both sides fail offline and return the same body.
- Webhook command TEXTS go out via Telegram (unobservable here); parity
  pins status/body plus the resulting DB state for /start and /stop.
"""

import pytest

import seed

REQ = "POST /api/friends/request"
CSENT = "DELETE /api/friends/requests/sent/{request_id}"
ACC = "POST /api/friends/requests/{request_id}/accept"
REJ = "DELETE /api/friends/requests/{request_id}"
RM = "DELETE /api/friends/{friend_id}"
BLK = "POST /api/friends/block"
UBLK = "DELETE /api/friends/block/{user_id}"
SCH = "GET /api/users/search"
DPUT = "PUT /api/users/display-name"
CHK = "GET /api/users/display-name/check"
APUT = "PUT /api/users/admin-display-name"
TGET = "GET /api/telegram/settings"
TPUT = "PUT /api/telegram/settings"
TDEL = "DELETE /api/telegram/settings"
TTEST = "POST /api/telegram/test"
WH = "POST /api/telegram/webhook/{secret}"
SKEY = "GET /api/settings/{key}"
SKEYPUT = "PUT /api/settings/{key}"

FRIEND_TABLES = ["social.friendships", "social.friend_requests", "social.blocked_users"]
CREATED_MASK = ["created_at"]
USER_MASK = ["auth.users.updated_at"]
SETTING_MASK = ["system.settings.updated_at"]
TG_MASK = ["system.telegram_settings.created_at", "system.telegram_settings.updated_at"]
BOT_MASK = ["trading.bots.updated_at", "trading.bots.last_started_at"]

USER_TOK = seed.token(seed.USER_ID)
ADMIN_TOK = seed.token(seed.ADMIN_ID)
OTHER_TOK = seed.token(seed.OTHER_ID)


# ---------------------------------------------------------------------------
# POST /api/friends/request
# ---------------------------------------------------------------------------

@pytest.mark.covers(REQ)
def test_request_happy(pair):
    pair.call("POST", "/api/friends/request", token=ADMIN_TOK,
              json_body={"display_name": "expired"},
              tables=["social.friend_requests"],
              ignore_columns=CREATED_MASK).assert_same()


@pytest.mark.covers(REQ)
@pytest.mark.parametrize("name", ["other", "expired"])
def test_request_already_friends(pair, name):
    pair.call("POST", "/api/friends/request", token=USER_TOK,
              json_body={"display_name": name}).assert_same()


@pytest.mark.covers(REQ)
@pytest.mark.parametrize("name", ["admin", "ADMIN"])
def test_request_pending_incoming(pair, name):
    pair.call("POST", "/api/friends/request", token=USER_TOK,
              json_body={"display_name": name}).assert_same()


@pytest.mark.covers(REQ)
def test_request_pending_outgoing(pair):
    pair.call("POST", "/api/friends/request", token=USER_TOK,
              json_body={"display_name": "bulk"}).assert_same()


@pytest.mark.covers(REQ)
def test_request_self(pair):
    pair.call("POST", "/api/friends/request", token=USER_TOK,
              json_body={"display_name": "user"}).assert_same()


@pytest.mark.covers(REQ)
def test_request_not_found(pair):
    pair.call("POST", "/api/friends/request", token=USER_TOK,
              json_body={"display_name": "nosuchuser"}).assert_same()


@pytest.mark.covers(REQ)
def test_request_blocked(pair):
    pair.call("POST", "/api/friends/request", token=USER_TOK,
              json_body={"display_name": "blockedtarget"}).assert_same()


@pytest.mark.covers(REQ)
def test_request_wildcard_matches_many_500(pair):
    # "%" is a LIKE wildcard: matches every display name, so Python's
    # scalar_one_or_none raises and the unhandled handler 500s.
    pair.call("POST", "/api/friends/request", token=USER_TOK,
              json_body={"display_name": "%"}).assert_same()


@pytest.mark.covers(REQ)
def test_request_requires_permission(pair):
    pair.call("POST", "/api/friends/request", token=OTHER_TOK,
              json_body={"display_name": "admin"}).assert_same()


@pytest.mark.covers(REQ)
def test_request_requires_auth(pair):
    pair.call("POST", "/api/friends/request",
              json_body={"display_name": "admin"}).assert_same()


@pytest.mark.covers(REQ)
@pytest.mark.parametrize("body", [
    {},
    {"display_name": ""},
    {"display_name": "x" * 51},
    {"display_name": 5},
    {"display_name": None},
    None,
    [1],
])
def test_request_body_validation(pair, body):
    pair.call("POST", "/api/friends/request", token=USER_TOK,
              json_body=body).assert_same()


@pytest.mark.covers(REQ)
def test_request_rate_limited(pair):
    # 20/hour per user: the happy-path scenario above consumed 1 of admin's,
    # so 19 more filler calls fit, and the 21st overall is refused with 429.
    for _ in range(19):
        pair.call("POST", "/api/friends/request", token=ADMIN_TOK,
                  json_body={"display_name": "nosuchuser"}).assert_same()
    pair.call("POST", "/api/friends/request", token=ADMIN_TOK,
              json_body={"display_name": "nosuchuser"}).assert_same()


# ---------------------------------------------------------------------------
# DELETE /api/friends/requests/sent/{request_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(CSENT)
def test_cancel_sent_happy(pair):
    pair.call("DELETE", "/api/friends/requests/sent/2", token=USER_TOK,
              tables=["social.friend_requests"]).assert_same()


@pytest.mark.covers(CSENT)
@pytest.mark.parametrize("rid", ["1", "999"])
def test_cancel_sent_not_found(pair, rid):
    # Request 1 is incoming to user 2 (not sent by them); 999 is missing.
    pair.call("DELETE", f"/api/friends/requests/sent/{rid}", token=USER_TOK,
              tables=["social.friend_requests"]).assert_same()


@pytest.mark.covers(CSENT)
def test_cancel_sent_other_users_request(pair):
    # Admin cannot cancel user 2's outgoing request (sender scoping).
    pair.call("DELETE", "/api/friends/requests/sent/2", token=ADMIN_TOK,
              tables=["social.friend_requests"]).assert_same()


@pytest.mark.covers(CSENT)
@pytest.mark.parametrize("rid", ["abc", "5.0", "99999999999999999999", "-99999999999999999999"])
def test_cancel_sent_bad_path(pair, rid):
    # Out-of-int32 ids overflow in asyncpg: a 500 on both sides, like Python.
    pair.call("DELETE", f"/api/friends/requests/sent/{rid}", token=USER_TOK).assert_same()


@pytest.mark.covers(CSENT)
def test_cancel_sent_requires_permission(pair):
    pair.call("DELETE", "/api/friends/requests/sent/2", token=OTHER_TOK).assert_same()


@pytest.mark.covers(CSENT)
def test_cancel_sent_requires_auth(pair):
    pair.call("DELETE", "/api/friends/requests/sent/2").assert_same()


# ---------------------------------------------------------------------------
# POST /api/friends/requests/{request_id}/accept
# ---------------------------------------------------------------------------

@pytest.mark.covers(ACC)
def test_accept_happy(pair):
    r = pair.call("POST", "/api/friends/requests/1/accept", token=USER_TOK,
                  tables=["social.friendships", "social.friend_requests"],
                  ignore_columns=CREATED_MASK).assert_same()
    assert r.py.json == {"friend_id": seed.ADMIN_ID, "status": "accepted"}


@pytest.mark.covers(ACC)
@pytest.mark.parametrize("rid", ["2", "999"])
def test_accept_not_found(pair, rid):
    # Request 2 was sent BY user 2 (accept scopes to incoming); 999 missing.
    pair.call("POST", f"/api/friends/requests/{rid}/accept", token=USER_TOK,
              tables=["social.friendships", "social.friend_requests"]).assert_same()


@pytest.mark.covers(ACC)
def test_accept_other_users_request(pair):
    # Admin cannot accept the request addressed to user 2 (recipient scoping).
    pair.call("POST", "/api/friends/requests/1/accept", token=ADMIN_TOK,
              tables=["social.friendships", "social.friend_requests"]).assert_same()


@pytest.mark.covers(ACC)
def test_accept_bad_path(pair):
    pair.call("POST", "/api/friends/requests/abc/accept", token=USER_TOK).assert_same()


@pytest.mark.covers(ACC)
def test_accept_requires_permission(pair):
    pair.call("POST", "/api/friends/requests/1/accept", token=OTHER_TOK).assert_same()


@pytest.mark.covers(ACC)
def test_accept_requires_auth(pair):
    pair.call("POST", "/api/friends/requests/1/accept").assert_same()


# ---------------------------------------------------------------------------
# DELETE /api/friends/requests/{request_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(REJ)
def test_reject_happy(pair):
    pair.call("DELETE", "/api/friends/requests/1", token=USER_TOK,
              tables=["social.friend_requests"]).assert_same()


@pytest.mark.covers(REJ)
@pytest.mark.parametrize("rid", ["2", "999"])
def test_reject_not_found(pair, rid):
    pair.call("DELETE", f"/api/friends/requests/{rid}", token=USER_TOK,
              tables=["social.friend_requests"]).assert_same()


@pytest.mark.covers(REJ)
def test_reject_other_users_request(pair):
    pair.call("DELETE", "/api/friends/requests/1", token=ADMIN_TOK,
              tables=["social.friend_requests"]).assert_same()


@pytest.mark.covers(REJ)
def test_reject_bad_path(pair):
    pair.call("DELETE", "/api/friends/requests/abc", token=USER_TOK).assert_same()


@pytest.mark.covers(REJ)
def test_reject_requires_permission(pair):
    pair.call("DELETE", "/api/friends/requests/1", token=OTHER_TOK).assert_same()


@pytest.mark.covers(REJ)
def test_reject_requires_auth(pair):
    pair.call("DELETE", "/api/friends/requests/1").assert_same()


# ---------------------------------------------------------------------------
# DELETE /api/friends/{friend_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(RM)
def test_remove_friend_happy(pair):
    # Deletes both direction rows (1, 2); rows 3, 4 (user 6) must survive.
    pair.call("DELETE", f"/api/friends/{seed.OTHER_ID}", token=USER_TOK,
              tables=["social.friendships"]).assert_same()


@pytest.mark.covers(RM)
def test_remove_nonfriend_idempotent(pair):
    pair.call("DELETE", "/api/friends/999", token=USER_TOK,
              tables=["social.friendships"]).assert_same()


@pytest.mark.covers(RM)
def test_remove_bad_path(pair):
    pair.call("DELETE", "/api/friends/abc", token=USER_TOK).assert_same()


@pytest.mark.covers(RM)
def test_remove_requires_permission(pair):
    pair.call("DELETE", f"/api/friends/{seed.OTHER_ID}", token=OTHER_TOK).assert_same()


@pytest.mark.covers(RM)
def test_remove_requires_auth(pair):
    pair.call("DELETE", f"/api/friends/{seed.OTHER_ID}").assert_same()


# ---------------------------------------------------------------------------
# POST /api/friends/block
# ---------------------------------------------------------------------------

@pytest.mark.covers(BLK)
def test_block_happy(pair):
    # Blocking a friend also removes both friendship rows and any requests.
    pair.call("POST", "/api/friends/block", token=USER_TOK,
              json_body={"user_id": seed.OTHER_ID},
              tables=FRIEND_TABLES,
              ignore_columns=CREATED_MASK).assert_same()


@pytest.mark.covers(BLK)
def test_block_lax_bool_coercion(pair):
    # Pydantic lax int coerces true -> 1 (admin exists): proves the coercion.
    pair.call("POST", "/api/friends/block", token=USER_TOK,
              json_body={"user_id": True},
              tables=FRIEND_TABLES,
              ignore_columns=CREATED_MASK).assert_same()


@pytest.mark.covers(BLK)
@pytest.mark.parametrize("uid", [seed.USER_ID, 999, seed.BLOCKED_TARGET_ID])
def test_block_rejections(pair, uid):
    # Self -> 400; missing user -> 404; already blocked -> 409.
    pair.call("POST", "/api/friends/block", token=USER_TOK,
              json_body={"user_id": uid},
              tables=FRIEND_TABLES).assert_same()


@pytest.mark.covers(BLK)
@pytest.mark.parametrize("body", [
    {},
    {"user_id": "x"},
    {"user_id": 1.5},
    {"user_id": 99999999999999999999},
    None,
])
def test_block_body_validation(pair, body):
    pair.call("POST", "/api/friends/block", token=USER_TOK,
              json_body=body).assert_same()


@pytest.mark.covers(BLK)
def test_block_requires_permission(pair):
    pair.call("POST", "/api/friends/block", token=OTHER_TOK,
              json_body={"user_id": seed.ADMIN_ID}).assert_same()


@pytest.mark.covers(BLK)
def test_block_requires_auth(pair):
    pair.call("POST", "/api/friends/block",
              json_body={"user_id": seed.ADMIN_ID}).assert_same()


# ---------------------------------------------------------------------------
# DELETE /api/friends/block/{user_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(UBLK)
def test_unblock_happy(pair):
    pair.call("DELETE", f"/api/friends/block/{seed.BLOCKED_TARGET_ID}", token=USER_TOK,
              tables=["social.blocked_users"]).assert_same()


@pytest.mark.covers(UBLK)
def test_unblock_not_blocked(pair):
    pair.call("DELETE", f"/api/friends/block/{seed.OTHER_ID}", token=USER_TOK,
              tables=["social.blocked_users"]).assert_same()


@pytest.mark.covers(UBLK)
def test_unblock_other_users_block(pair):
    # Admin cannot remove user 2's block (blocker scoping).
    pair.call("DELETE", f"/api/friends/block/{seed.BLOCKED_TARGET_ID}", token=ADMIN_TOK,
              tables=["social.blocked_users"]).assert_same()


@pytest.mark.covers(UBLK)
def test_unblock_bad_path(pair):
    pair.call("DELETE", "/api/friends/block/abc", token=USER_TOK).assert_same()


@pytest.mark.covers(UBLK)
def test_unblock_requires_permission(pair):
    pair.call("DELETE", f"/api/friends/block/{seed.BLOCKED_TARGET_ID}",
              token=OTHER_TOK).assert_same()


@pytest.mark.covers(UBLK)
def test_unblock_requires_auth(pair):
    pair.call("DELETE", f"/api/friends/block/{seed.BLOCKED_TARGET_ID}").assert_same()


# ---------------------------------------------------------------------------
# GET /api/users/search
# ---------------------------------------------------------------------------

@pytest.mark.covers(SCH)
@pytest.mark.parametrize("q,expected", [
    ("adm", [{"id": seed.ADMIN_ID, "display_name": "admin"}]),
    ("ADM", [{"id": seed.ADMIN_ID, "display_name": "admin"}]),
    ("user", []),  # self excluded
    ("blockedtarget", []),  # blocked (either direction) excluded
    ("other", []),  # user 4 lacks the social:chat permission
    ("bulk", []),  # user 5 has no permissions at all
    ("inact", []),  # inactive users excluded
    ("o", []),  # single char is valid (min_length=1)
    ("%", []),  # LIKE wildcards are escaped: proves no pattern injection
    ("_", []),
    ("\\", []),
])
def test_search(pair, q, expected):
    r = pair.call("GET", "/api/users/search", token=USER_TOK,
                  params={"q": q}).assert_same()
    assert r.py.json == expected


@pytest.mark.covers(SCH)
@pytest.mark.parametrize("params", [
    {"q": ""},
    {"q": "x" * 51},
    {},
])
def test_search_query_validation(pair, params):
    pair.call("GET", "/api/users/search", token=USER_TOK,
              params=params).assert_same()


@pytest.mark.covers(SCH)
def test_search_requires_permission(pair):
    pair.call("GET", "/api/users/search", token=OTHER_TOK,
              params={"q": "adm"}).assert_same()


@pytest.mark.covers(SCH)
def test_search_requires_auth(pair):
    pair.call("GET", "/api/users/search", params={"q": "adm"}).assert_same()


# ---------------------------------------------------------------------------
# PUT /api/users/display-name
# ---------------------------------------------------------------------------

@pytest.mark.covers(DPUT)
def test_set_display_name_happy(pair):
    pair.call("PUT", "/api/users/display-name", token=USER_TOK,
              json_body={"display_name": "newname"},
              tables=["auth.users"],
              ignore_columns=USER_MASK).assert_same()


@pytest.mark.covers(DPUT)
def test_set_display_name_own_name(pair):
    # Re-setting your own name is not "taken" (self excluded from lookup).
    pair.call("PUT", "/api/users/display-name", token=USER_TOK,
              json_body={"display_name": "user"},
              tables=["auth.users"],
              ignore_columns=USER_MASK).assert_same()


@pytest.mark.covers(DPUT)
def test_set_display_name_no_permission_gate(pair):
    # Only authentication is required (get_current_user, no RBAC permission).
    pair.call("PUT", "/api/users/display-name", token=OTHER_TOK,
              json_body={"display_name": "fourth"},
              tables=["auth.users"],
              ignore_columns=USER_MASK).assert_same()


@pytest.mark.covers(DPUT)
def test_set_display_name_taken(pair):
    pair.call("PUT", "/api/users/display-name", token=USER_TOK,
              json_body={"display_name": "ADMIN"},
              tables=["auth.users"]).assert_same()


@pytest.mark.covers(DPUT)
@pytest.mark.parametrize("name", ["bad name!", "  ab  "])
def test_set_display_name_format_rejected(pair, name):
    # Pydantic length checks run on the raw value; the regex on the stripped.
    pair.call("PUT", "/api/users/display-name", token=USER_TOK,
              json_body={"display_name": name}).assert_same()


@pytest.mark.covers(DPUT)
@pytest.mark.parametrize("body", [
    {},
    {"display_name": "ab"},
    {"display_name": "x" * 21},
    {"display_name": 5},
    {"display_name": None},
    None,
])
def test_set_display_name_validation(pair, body):
    pair.call("PUT", "/api/users/display-name", token=USER_TOK,
              json_body=body).assert_same()


@pytest.mark.covers(DPUT)
def test_set_display_name_requires_auth(pair):
    pair.call("PUT", "/api/users/display-name",
              json_body={"display_name": "newname"}).assert_same()


# ---------------------------------------------------------------------------
# GET /api/users/display-name/check
# ---------------------------------------------------------------------------

@pytest.mark.covers(CHK)
@pytest.mark.parametrize("name,expected", [
    ("freshname", {"available": True, "name": "freshname"}),
    ("admin", {"available": False, "name": "admin"}),
    ("user", {"available": True, "name": "user"}),  # own name reads available
    ("bad name!", {"available": False, "reason": "Invalid format"}),
])
def test_check_display_name(pair, name, expected):
    r = pair.call("GET", "/api/users/display-name/check", token=USER_TOK,
                  params={"name": name}).assert_same()
    assert r.py.json == expected


@pytest.mark.covers(CHK)
@pytest.mark.parametrize("params", [
    {"name": "ab"},
    {"name": "x" * 21},
    {},
])
def test_check_display_name_validation(pair, params):
    pair.call("GET", "/api/users/display-name/check", token=USER_TOK,
              params=params).assert_same()


@pytest.mark.covers(CHK)
def test_check_display_name_requires_auth(pair):
    pair.call("GET", "/api/users/display-name/check",
              params={"name": "freshname"}).assert_same()


# ---------------------------------------------------------------------------
# PUT /api/users/admin-display-name
# ---------------------------------------------------------------------------

@pytest.mark.covers(APUT)
@pytest.mark.parametrize("token", [ADMIN_TOK, USER_TOK])
def test_set_admin_display_name_happy(pair, token):
    # Admin (superuser) and user 2 (has the admin:users permission).
    pair.call("PUT", "/api/users/admin-display-name", token=token,
              json_body={"admin_display_name": "Boss"},
              tables=["auth.users"],
              ignore_columns=USER_MASK).assert_same()


@pytest.mark.covers(APUT)
def test_set_admin_display_name_requires_permission(pair):
    pair.call("PUT", "/api/users/admin-display-name", token=OTHER_TOK,
              json_body={"admin_display_name": "Boss"}).assert_same()


@pytest.mark.covers(APUT)
def test_set_admin_display_name_requires_auth(pair):
    pair.call("PUT", "/api/users/admin-display-name",
              json_body={"admin_display_name": "Boss"}).assert_same()


@pytest.mark.covers(APUT)
@pytest.mark.parametrize("body", [
    {},
    {"admin_display_name": "x"},
    {"admin_display_name": "x" * 51},
    {"admin_display_name": "  B  "},  # strips to 1 char -> 400
])
def test_set_admin_display_name_validation(pair, body):
    pair.call("PUT", "/api/users/admin-display-name", token=ADMIN_TOK,
              json_body=body).assert_same()


# ---------------------------------------------------------------------------
# Telegram settings CRUD
# ---------------------------------------------------------------------------

TG_TABLES = ["system.telegram_settings"]

# Seeded plaintext credentials (see seed.py). Neither backend may ever return
# these on GET/PUT: the response carries presence flags + a last-4 preview.
TG_SEED_BOT_TOKEN = "usertoken"
TG_SEED_WEBHOOK_SECRET = "parity-secret-user"

TG_MASKED_USER = {"has_bot_token": True, "bot_token_preview": "...oken",
                  "has_webhook_secret": True, "webhook_secret_preview": "...user",
                  "chat_id": "222",
                  "notify_order_filled": True, "notify_position_opened": True,
                  "notify_position_closed": True, "notify_bot_started": True,
                  "notify_bot_stopped": True, "commands_enabled": True}


def secret_preview(secret):
    """Mirror of ``_secret_preview`` in telegram_router.py.

    Written out here rather than imported so the parity expectation is an
    independent statement of the contract both backends must satisfy.
    """
    if not secret:
        return "..."
    return f"...{secret[-4:]}" if len(secret) > 4 else "..."


TG_RESPONSE_KEYS = {"has_bot_token", "bot_token_preview", "has_webhook_secret",
                    "webhook_secret_preview", "chat_id", "notify_order_filled",
                    "notify_position_opened", "notify_position_closed",
                    "notify_bot_started", "notify_bot_stopped", "commands_enabled"}


def assert_masked_shape(r, *secrets):
    """The response must carry exactly the masked fields and no plaintext.

    Asserted on BOTH sides (not just that they match each other): the old Rust
    shape looked identical to Python while still leaking two live credentials.
    """
    for side in (r.py, r.rs):
        assert side.json is not None
        assert set(side.json) == TG_RESPONSE_KEYS, f"unexpected fields: {sorted(side.json)}"
        body = side.body.decode()
        for secret in secrets:
            assert secret not in body, f"plaintext secret leaked: {secret!r}"


@pytest.mark.covers(TGET)
def test_telegram_get_existing(pair):
    r = pair.call("GET", "/api/telegram/settings", token=USER_TOK).assert_same()
    assert r.py.json == TG_MASKED_USER
    assert r.rs.json == TG_MASKED_USER
    assert r.py.json["bot_token_preview"] == secret_preview(TG_SEED_BOT_TOKEN)
    assert r.py.json["webhook_secret_preview"] == secret_preview(TG_SEED_WEBHOOK_SECRET)
    assert_masked_shape(r, TG_SEED_BOT_TOKEN, TG_SEED_WEBHOOK_SECRET)


@pytest.mark.covers(TGET)
def test_telegram_get_none(pair):
    r = pair.call("GET", "/api/telegram/settings",
                  token=seed.token(seed.BLOCKED_TARGET_ID)).assert_same()
    assert r.py.json is None


@pytest.mark.covers(TGET)
def test_telegram_get_requires_auth(pair):
    pair.call("GET", "/api/telegram/settings").assert_same()


@pytest.mark.covers(TPUT)
def test_telegram_put_create(pair):
    # User 7 has no row: created with defaults, no webhook secret.
    r = pair.call("PUT", "/api/telegram/settings",
                  token=seed.token(seed.BLOCKED_TARGET_ID),
                  json_body={"bot_token": "newtok", "chat_id": "777"},
                  tables=TG_TABLES,
                  ignore_columns=TG_MASK).assert_same()
    assert r.py.json["has_webhook_secret"] is False
    assert r.py.json["webhook_secret_preview"] == "..."
    assert r.py.json["has_bot_token"] is True
    assert r.py.json["bot_token_preview"] == secret_preview("newtok") == "...wtok"
    assert_masked_shape(r, "newtok")


@pytest.mark.covers(TPUT)
def test_telegram_put_update_keeps_secret(pair):
    # Existing row, commands off: stored secret is untouched, and the PUT
    # response still only previews it.
    r = pair.call("PUT", "/api/telegram/settings", token=USER_TOK,
                  json_body={"bot_token": "", "chat_id": "",
                             "commands_enabled": False},
                  tables=TG_TABLES,
                  ignore_columns=TG_MASK).assert_same()
    assert r.py.json["has_webhook_secret"] is True
    assert r.py.json["webhook_secret_preview"] == secret_preview(TG_SEED_WEBHOOK_SECRET)
    # bot_token was blanked by this update: no stored token, nothing previewed.
    assert r.py.json["has_bot_token"] is False
    assert r.py.json["bot_token_preview"] == secret_preview("")
    assert_masked_shape(r, TG_SEED_WEBHOOK_SECRET)


@pytest.mark.covers(TPUT)
def test_telegram_put_enable_mints_secret(pair):
    # Enabling commands without a stored secret mints a random one; the DB
    # value is therefore ignored, but the response shape and the
    # has_webhook_secret flag must still agree.
    r = pair.call("PUT", "/api/telegram/settings",
                  token=seed.token(seed.OTHER_ID),
                  json_body={"bot_token": "t", "chat_id": "c",
                             "commands_enabled": True,
                             "notify_order_filled": False},
                  tables=TG_TABLES,
                  ignore_columns=[*TG_MASK, "system.telegram_settings.webhook_secret"],
                  ignore={"webhook_secret_preview"}).assert_same()
    assert r.py.json["has_webhook_secret"] is True
    # A random secret differs per side, so only the "..." shape is comparable.
    for side in (r.py, r.rs):
        assert side.json["webhook_secret_preview"].startswith("...")
        assert side.json["webhook_secret_preview"] != "..."
    # "t" is <= 4 chars: masked away entirely, never echoed.
    assert r.py.json["bot_token_preview"] == "..."
    assert_masked_shape(r)


@pytest.mark.covers(TPUT)
@pytest.mark.parametrize("body", [
    {"bot_token": "t"},
    {"bot_token": "t", "chat_id": "c", "notify_order_filled": "bogus"},
    {"bot_token": "t", "chat_id": "c", "notify_order_filled": None},
    {"chat_id": "c"},
    None,
])
def test_telegram_put_validation(pair, body):
    pair.call("PUT", "/api/telegram/settings", token=USER_TOK,
              json_body=body).assert_same()


@pytest.mark.covers(TPUT)
def test_telegram_put_requires_auth(pair):
    pair.call("PUT", "/api/telegram/settings",
              json_body={"bot_token": "t", "chat_id": "c"}).assert_same()


@pytest.mark.covers(TDEL)
def test_telegram_delete_existing(pair):
    pair.call("DELETE", "/api/telegram/settings", token=USER_TOK,
              tables=TG_TABLES).assert_same()


@pytest.mark.covers(TDEL)
def test_telegram_delete_missing(pair):
    pair.call("DELETE", "/api/telegram/settings",
              token=seed.token(seed.BLOCKED_TARGET_ID)).assert_same()


@pytest.mark.covers(TDEL)
def test_telegram_delete_requires_auth(pair):
    pair.call("DELETE", "/api/telegram/settings").assert_same()


@pytest.mark.covers(TTEST)
def test_telegram_test_send_fails(pair):
    # Offline both backends fail the Telegram send -> same 400.
    pair.call("POST", "/api/telegram/test", token=USER_TOK,
              json_body={"bot_token": "fake", "chat_id": "1"}).assert_same()


@pytest.mark.covers(TTEST)
def test_telegram_test_validation(pair):
    pair.call("POST", "/api/telegram/test", token=USER_TOK,
              json_body={"bot_token": "fake"}).assert_same()


@pytest.mark.covers(TTEST)
def test_telegram_test_requires_auth(pair):
    pair.call("POST", "/api/telegram/test",
              json_body={"bot_token": "fake", "chat_id": "1"}).assert_same()


# ---------------------------------------------------------------------------
# POST /api/telegram/webhook/{secret} (no auth: secret path segment only)
# ---------------------------------------------------------------------------

WH_USER = "/api/telegram/webhook/parity-secret-user"
WH_ADMIN = "/api/telegram/webhook/parity-secret-admin"
WH_BULK = "/api/telegram/webhook/parity-secret-bulk"


@pytest.mark.covers(WH)
@pytest.mark.parametrize("body", [
    {"update_id": 1},
    {"update_id": 1, "message": None},
    {"update_id": 1, "message": {"text": "hi", "chat": {"id": 222}}},
    {"update_id": 1, "message": {"text": "/help", "chat": {"id": 999}}},
    {"update_id": 1, "message": {"text": "/bogus", "chat": {"id": 222}}},
    {"update_id": 1, "message": {"text": "/help", "chat": {"id": 222}}},
])
@pytest.mark.parametrize("path", [WH_USER, WH_ADMIN, WH_BULK,
                                  "/api/telegram/webhook/bogus"])
def test_webhook_ignored_and_help(pair, path, body):
    # Unknown secret, missing/non-command/mismatched message, unknown command,
    # and /help all return the same shapes (command texts go to Telegram).
    pair.call("POST", path, json_body=body).assert_same()


@pytest.mark.covers(WH)
@pytest.mark.parametrize("path,chat", [
    (WH_ADMIN, 111),
    (WH_USER, 222),
    (WH_BULK, 555),
])
@pytest.mark.parametrize("text", ["/status", "/positions", "/pnl"])
def test_webhook_read_commands(pair, path, chat, text):
    pair.call("POST", path,
              json_body={"update_id": 1,
                         "message": {"text": text, "chat": {"id": chat}}}).assert_same()


@pytest.mark.covers(WH)
def test_webhook_start_activates_bot(pair):
    pair.call("POST", WH_USER,
              json_body={"update_id": 1,
                         "message": {"text": "/start User DCA", "chat": {"id": 222}}},
              tables=["trading.bots"],
              ignore_columns=BOT_MASK).assert_same()


@pytest.mark.covers(WH)
def test_webhook_stop_deactivates_bot(pair):
    pair.call("POST", WH_BULK,
              json_body={"update_id": 1,
                         "message": {"text": "/stop Runner", "chat": {"id": 555}}},
              tables=["trading.bots"],
              ignore_columns=BOT_MASK).assert_same()


@pytest.mark.covers(WH)
@pytest.mark.parametrize("text,chat", [
    ("/start", 222),
    ("/start NoSuch", 222),
    ("/start Runner", 555),  # already running
    ("/stop", 222),
    ("/stop NoSuch", 222),
    ("/stop User DCA", 222),  # already stopped
    ("/STATUS", 222),  # commands are case-insensitive
])
def test_webhook_start_stop_edges(pair, text, chat):
    pair.call("POST", WH_USER if chat == 222 else WH_BULK,
              json_body={"update_id": 1,
                         "message": {"text": text, "chat": {"id": chat}}},
              tables=["trading.bots"]).assert_same()


@pytest.mark.covers(WH)
@pytest.mark.parametrize("body", [
    {"message": {"text": "/help", "chat": {"id": 222}}},
    {"update_id": "x", "message": {"text": "/help", "chat": {"id": 222}}},
    {"update_id": 1, "message": {"text": 5, "chat": {"id": 222}}},
    {"update_id": 1, "message": {"text": None, "chat": {"id": 222}}},
    {"update_id": 1, "message": {"text": "/help", "chat": None}},
    {"update_id": 1, "message": "x"},
])
def test_webhook_body_validation(pair, body):
    pair.call("POST", WH_USER, json_body=body).assert_same()


# ---------------------------------------------------------------------------
# Settings (key routes only — GET /api/settings stays python-side, see
# ledger PYTHON_ONLY: it reads the in-process settings object POST mutates)
# ---------------------------------------------------------------------------

@pytest.mark.covers(SKEY)
def test_setting_by_key_happy(pair):
    r = pair.call("GET", "/api/settings/donation_goal_quarterly",
                  token=ADMIN_TOK).assert_same()
    assert r.py.json == {"key": "donation_goal_quarterly", "value": "250.5",
                         "value_type": "float",
                         "description": "Quarterly donation goal",
                         "updated_at": "2026-09-01T12:00:00"}


@pytest.mark.covers(SKEY)
def test_setting_by_key_missing(pair):
    pair.call("GET", "/api/settings/nonexistent", token=ADMIN_TOK).assert_same()


@pytest.mark.covers(SKEY)
def test_setting_by_key_requires_permission(pair):
    pair.call("GET", "/api/settings/donation_goal_quarterly",
              token=USER_TOK).assert_same()


@pytest.mark.covers(SKEY)
def test_setting_by_key_requires_auth(pair):
    pair.call("GET", "/api/settings/donation_goal_quarterly").assert_same()


@pytest.mark.covers(SKEYPUT)
@pytest.mark.parametrize("value", ["300", ""])
def test_setting_by_key_put_happy(pair, value):
    r = pair.call("PUT", "/api/settings/donation_goal_quarterly", token=ADMIN_TOK,
                  params={"value": value},
                  tables=["system.settings"],
                  ignore_columns=SETTING_MASK,
                  ignore={"updated_at"}).assert_same()
    assert r.py.json["value"] == value
    assert r.py.json["key"] == "donation_goal_quarterly"


@pytest.mark.covers(SKEYPUT)
def test_setting_by_key_put_missing_key(pair):
    pair.call("PUT", "/api/settings/nonexistent", token=ADMIN_TOK,
              params={"value": "x"},
              tables=["system.settings"]).assert_same()


@pytest.mark.covers(SKEYPUT)
def test_setting_by_key_put_missing_value(pair):
    pair.call("PUT", "/api/settings/donation_goal_quarterly", token=ADMIN_TOK,
              tables=["system.settings"]).assert_same()


@pytest.mark.covers(SKEYPUT)
def test_setting_by_key_put_requires_superuser(pair):
    pair.call("PUT", "/api/settings/donation_goal_quarterly", token=USER_TOK,
              params={"value": "300"},
              tables=["system.settings"]).assert_same()


@pytest.mark.covers(SKEYPUT)
def test_setting_by_key_put_requires_auth(pair):
    pair.call("PUT", "/api/settings/donation_goal_quarterly",
              params={"value": "300"}).assert_same()
