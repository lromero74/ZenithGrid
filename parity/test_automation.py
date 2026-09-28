"""Parity: app/routers/automation_router.py CRUD.

POST /rules/{rule_id}/test is NOT ported (it evaluates the rule against a
live exchange client) and stays python-only.
"""

import pytest

import seed

LIST = "GET /api/automation/rules"
CREATE = "POST /api/automation/rules"
UPDATE = "PUT /api/automation/rules/{rule_id}"
DELETE = "DELETE /api/automation/rules/{rule_id}"

TABLES = ("trading.automation_rules",)
IGNORE_TS = ("trading.automation_rules.created_at", "trading.automation_rules.updated_at")


def get(pair, user_id, params=None, **kw):
    return pair.call("GET", "/api/automation/rules", token=seed.token(user_id), params=params, **kw)


def post(pair, user_id, body, **kw):
    return pair.call("POST", "/api/automation/rules", token=seed.token(user_id), json_body=body, **kw)


def put(pair, user_id, rule_id, body, **kw):
    return pair.call(
        "PUT", f"/api/automation/rules/{rule_id}", token=seed.token(user_id), json_body=body, **kw
    )


def delete(pair, user_id, rule_id, **kw):
    return pair.call(
        "DELETE", f"/api/automation/rules/{rule_id}", token=seed.token(user_id), **kw
    )


GOOD = {
    "name": "Nightly check",
    "account_id": seed.USER_ACCOUNT,
    "trigger_type": "period_check",
    "trigger_config": {"interval": "daily"},
    "action_type": "send_notification",
}


@pytest.mark.covers(LIST)
def test_list_newest_first(pair):
    get(pair, seed.USER_ID).assert_same()


@pytest.mark.covers(LIST)
def test_list_admin_sees_only_own(pair):
    get(pair, seed.ADMIN_ID).assert_same()


@pytest.mark.covers(LIST)
def test_list_filter_account(pair):
    get(pair, seed.USER_ID, params={"account_id": seed.USER_ACCOUNT}).assert_same()


@pytest.mark.covers(LIST)
def test_list_filter_unmanaged_account_is_403(pair):
    # User 2 neither owns account 2 nor manages it.
    get(pair, seed.USER_ID, params={"account_id": seed.ADMIN_ACCOUNT}).assert_same()


@pytest.mark.covers(LIST)
def test_list_filter_missing_account_is_403(pair):
    get(pair, seed.USER_ID, params={"account_id": 999}).assert_same()


@pytest.mark.covers(LIST)
def test_list_filter_invalid_account_is_422(pair):
    get(pair, seed.USER_ID, params={"account_id": "x"}).assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/automation/rules").assert_same()


@pytest.mark.covers(CREATE)
def test_create_happy_path(pair):
    post(pair, seed.USER_ID, dict(GOOD), tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(CREATE)
def test_create_with_action_config(pair):
    body = dict(GOOD, action_config={"channel": "email"})
    post(pair, seed.USER_ID, body, tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(CREATE)
def test_create_invalid_trigger_is_400(pair):
    post(pair, seed.USER_ID, dict(GOOD, trigger_type="moon_phase")).assert_same()


@pytest.mark.covers(CREATE)
def test_create_invalid_action_is_400(pair):
    post(pair, seed.USER_ID, dict(GOOD, action_type="launch_rocket")).assert_same()


@pytest.mark.covers(CREATE)
def test_create_unmanaged_account_is_403(pair):
    post(pair, seed.USER_ID, dict(GOOD, account_id=seed.ADMIN_ACCOUNT)).assert_same()


@pytest.mark.covers(CREATE)
def test_create_requires_bots_write(pair):
    # User 4 (viewer) lacks bots:write.
    post(pair, seed.OTHER_ID, dict(GOOD)).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("body", [
    {},
    dict(GOOD, trigger_config=["not", "a", "dict"]),
    dict(GOOD, account_id="x"),
    dict(GOOD, name=5),
])
def test_create_validation(pair, body):
    post(pair, seed.USER_ID, body).assert_same()


@pytest.mark.covers(CREATE)
def test_create_requires_auth(pair):
    pair.call("POST", "/api/automation/rules", json_body=dict(GOOD)).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_happy_path(pair):
    put(pair, seed.USER_ID, 1, {"name": "Renamed", "enabled": False},
        tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_trigger_and_action(pair):
    put(pair, seed.USER_ID, 1,
        {"trigger_type": "holding_threshold", "trigger_config": {"hours": 48},
         "action_type": "stop_trading"},
        tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_invalid_trigger_is_400(pair):
    put(pair, seed.USER_ID, 1, {"trigger_type": "moon_phase"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_invalid_action_is_400(pair):
    put(pair, seed.USER_ID, 1, {"action_type": "launch_rocket"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_other_users_rule_is_404(pair):
    put(pair, seed.USER_ID, 3, {"name": "hijack"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_missing_rule_is_404(pair):
    put(pair, seed.USER_ID, 999, {"name": "ghost"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_bad_path(pair):
    put(pair, seed.USER_ID, "abc", {"name": "x"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_requires_bots_write(pair):
    put(pair, seed.OTHER_ID, 1, {"name": "x"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_requires_auth(pair):
    pair.call("PUT", "/api/automation/rules/1", json_body={"name": "x"}).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_happy_path(pair):
    delete(pair, seed.USER_ID, 2, tables=TABLES, ignore_columns=IGNORE_TS).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_other_users_rule_is_404(pair):
    delete(pair, seed.USER_ID, 3).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_missing_rule_is_404(pair):
    delete(pair, seed.USER_ID, 999).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_bad_path(pair):
    delete(pair, seed.USER_ID, "abc").assert_same()


@pytest.mark.covers(DELETE)
def test_delete_requires_bots_write(pair):
    delete(pair, seed.OTHER_ID, 1).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_requires_auth(pair):
    pair.call("DELETE", "/api/automation/rules/1").assert_same()
