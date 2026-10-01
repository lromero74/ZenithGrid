"""Parity: app/routers/alert_rules_router.py — full CRUD."""

import pytest

import seed

LIST = "GET /api/alert-rules"
CREATE = "POST /api/alert-rules"
UPDATE = "PATCH /api/alert-rules/{rule_id}"
DELETE = "DELETE /api/alert-rules/{rule_id}"

TABLES = ("system.alert_rules",)
IGNORE_TS = ("system.alert_rules.created_at",)


def get(pair, user_id, **kw):
    return pair.call("GET", "/api/alert-rules", token=seed.token(user_id), **kw)


def post(pair, user_id, body, **kw):
    return pair.call("POST", "/api/alert-rules", token=seed.token(user_id), json_body=body, **kw)


def patch(pair, user_id, rule_id, body, **kw):
    return pair.call(
        "PATCH", f"/api/alert-rules/{rule_id}", token=seed.token(user_id), json_body=body, **kw
    )


def delete(pair, user_id, rule_id, **kw):
    return pair.call("DELETE", f"/api/alert-rules/{rule_id}", token=seed.token(user_id), **kw)


@pytest.mark.covers(LIST)
def test_list_user_rules(pair):
    get(pair, seed.USER_ID).assert_same()


@pytest.mark.covers(LIST)
def test_list_admin_sees_only_own(pair):
    get(pair, seed.ADMIN_ID).assert_same()


@pytest.mark.covers(LIST)
def test_list_empty_for_other_user(pair):
    get(pair, seed.OTHER_ID).assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/alert-rules").assert_same()


@pytest.mark.covers(CREATE)
def test_create_happy_path_pinned_account(pair):
    post(
        pair, seed.USER_ID,
        {"rule_type": "account_drawdown_pct", "threshold": 15.5, "account_id": seed.USER_ACCOUNT,
         "cooldown_minutes": 60, "notify_email": True},
        tables=TABLES, ignore_columns=IGNORE_TS,
    ).assert_same()


@pytest.mark.covers(CREATE)
def test_create_defaults(pair):
    post(
        pair, seed.USER_ID,
        {"rule_type": "bot_inactivity_hours", "threshold": 12},
        tables=TABLES, ignore_columns=IGNORE_TS,
    ).assert_same()


@pytest.mark.covers(CREATE)
def test_create_rejects_inaccessible_account(pair):
    # Account 2 belongs to the admin; user 2 has no access to it.
    post(pair, seed.USER_ID, {"rule_type": "bot_inactivity_hours", "threshold": 1, "account_id": 2}).assert_same()


@pytest.mark.covers(CREATE)
def test_create_rejects_missing_account(pair):
    post(pair, seed.USER_ID, {"rule_type": "bot_inactivity_hours", "threshold": 1, "account_id": 999}).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("body", [
    {},
    {"rule_type": "no-such-rule", "threshold": 1},
    {"rule_type": "bot_inactivity_hours", "threshold": -1},
    {"rule_type": "bot_inactivity_hours", "threshold": 2e9},
    {"rule_type": "bot_inactivity_hours", "threshold": "abc"},
    {"rule_type": "bot_inactivity_hours", "threshold": 5, "cooldown_minutes": 0},
    {"rule_type": "bot_inactivity_hours", "threshold": 5, "cooldown_minutes": 600000},
    {"rule_type": "bot_inactivity_hours", "threshold": 5, "cooldown_minutes": "x"},
    {"rule_type": "bot_inactivity_hours", "threshold": 5, "account_id": "x"},
    {"rule_type": "bot_inactivity_hours", "threshold": 5, "enabled": "maybe"},
    {"rule_type": 5, "threshold": 5},
    [1, 2],
])
def test_create_validation(pair, body):
    post(pair, seed.USER_ID, body).assert_same()


@pytest.mark.covers(CREATE)
def test_create_requires_auth(pair):
    pair.call("POST", "/api/alert-rules",
              json_body={"rule_type": "bot_inactivity_hours", "threshold": 1}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_happy_path(pair):
    patch(pair, seed.USER_ID, 1, {"threshold": 48, "enabled": False},
          tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_empty_body_is_noop(pair):
    patch(pair, seed.USER_ID, 1, {}, tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_other_users_rule_is_404(pair):
    patch(pair, seed.USER_ID, 4, {"threshold": 1}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_missing_rule_is_404(pair):
    patch(pair, seed.USER_ID, 999, {"threshold": 1}).assert_same()


@pytest.mark.covers(UPDATE)
@pytest.mark.parametrize("rule_id", ["abc", "1.5"])
def test_update_bad_path(pair, rule_id):
    patch(pair, seed.USER_ID, rule_id, {"threshold": 1}).assert_same()


@pytest.mark.covers(UPDATE)
@pytest.mark.parametrize("body", [
    {"threshold": -1},
    {"threshold": "abc"},
    {"cooldown_minutes": 0},
    {"cooldown_minutes": 5.5},
    {"notify_email": "maybe"},
])
def test_update_validation(pair, body):
    patch(pair, seed.USER_ID, 1, body).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_requires_auth(pair):
    pair.call("PATCH", "/api/alert-rules/1", json_body={"threshold": 1}).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_happy_path(pair):
    delete(pair, seed.USER_ID, 3, tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_other_users_rule_is_404(pair):
    delete(pair, seed.USER_ID, 4).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_missing_rule_is_404(pair):
    delete(pair, seed.USER_ID, 999).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_bad_path(pair):
    delete(pair, seed.USER_ID, "abc").assert_same()


@pytest.mark.covers(DELETE)
def test_delete_requires_auth(pair):
    pair.call("DELETE", "/api/alert-rules/1").assert_same()
