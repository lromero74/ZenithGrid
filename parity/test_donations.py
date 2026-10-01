"""Parity: app/routers/donations_router.py (full port: admin donation list,
quarterly goal read/update, self-report create, admin create/confirm/reject).
"""

import pytest

import seed

LIST = "GET /api/donations"
GOAL = "GET /api/donations/goal"
REPORT = "POST /api/donations/report"
CREATE = "POST /api/donations"
CONFIRM = "PUT /api/donations/{donation_id}/confirm"
REJECT = "PUT /api/donations/{donation_id}/reject"
GOAL_PUT = "PUT /api/donations/goal"

DONATIONS = ["reporting.donations"]
# Auto-stamped columns (Python client-side utcnow vs Postgres CURRENT_TIMESTAMP).
DON_TS = ("created_at", "updated_at", "donation_date")
DON_TS_AUTO = ("created_at", "updated_at")
SET_TS = ("updated_at",)


def list_donations(pair, user_id, params=None):
    return pair.call("GET", "/api/donations", token=seed.token(user_id), params=params)


def goal(pair, user_id):
    return pair.call("GET", "/api/donations/goal", token=seed.token(user_id))


def report(pair, user_id, body):
    return pair.call("POST", "/api/donations/report", token=seed.token(user_id), json_body=body)


def create(pair, user_id, body):
    return pair.call("POST", "/api/donations", token=seed.token(user_id), json_body=body)


def confirm(pair, user_id, donation_id):
    return pair.call("PUT", f"/api/donations/{donation_id}/confirm", token=seed.token(user_id))


def reject(pair, user_id, donation_id):
    return pair.call("PUT", f"/api/donations/{donation_id}/reject", token=seed.token(user_id))


def put_goal(pair, user_id, body):
    return pair.call("PUT", "/api/donations/goal", token=seed.token(user_id), json_body=body)


@pytest.mark.covers(LIST)
def test_list_happy_path_no_filters(pair):
    # user 2 (trader role) was granted admin:users in seed.
    list_donations(pair, seed.USER_ID).assert_same()


@pytest.mark.covers(LIST)
def test_list_happy_path_superuser(pair):
    list_donations(pair, seed.ADMIN_ID).assert_same()


@pytest.mark.covers(LIST)
@pytest.mark.parametrize("params", [
    {"status": "confirmed"},
    {"status": "pending"},
    {"status": "rejected"},
    {"status": "no-such-status"},
    {"month": "2026-08"},
    {"month": "2026-07"},
    {"month": "2026-09"},
    {"status": "confirmed", "month": "2026-08"},
    {"month": "notamonth"},  # invalid: caught, filter silently skipped
    {"month": "2026"},       # invalid: no "-" to split on
])
def test_list_filters(pair, params):
    list_donations(pair, seed.USER_ID, params).assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_admin_permission(pair):
    # user 4 (viewer role) lacks admin:users.
    list_donations(pair, seed.OTHER_ID).assert_same()


@pytest.mark.covers(LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/donations").assert_same()


@pytest.mark.covers(GOAL)
def test_goal_happy_path(pair):
    # user 2 (trader role) has social:chat.
    goal(pair, seed.USER_ID).assert_same()


@pytest.mark.covers(GOAL)
def test_goal_superuser(pair):
    goal(pair, seed.ADMIN_ID).assert_same()


@pytest.mark.covers(GOAL)
def test_goal_requires_social_chat_permission(pair):
    # user 4 (viewer role) lacks social:chat.
    goal(pair, seed.OTHER_ID).assert_same()


@pytest.mark.covers(GOAL)
def test_goal_requires_auth(pair):
    pair.call("GET", "/api/donations/goal").assert_same()


# ---------------------------------------------------------------------------
# POST /api/donations/report (self-report; social:chat + 5/day rate limit)
# ---------------------------------------------------------------------------


@pytest.mark.covers(REPORT)
def test_report_happy_path(pair):
    report(pair, seed.USER_ID, {
        "amount": 20.0, "currency": "USD", "payment_method": "paypal",
        "tx_reference": "rep-tx-1", "donor_name": "Parity Reporter",
    }).assert_same()


@pytest.mark.covers(REPORT)
def test_report_happy_path_db(pair):
    # Minimal body: donor_name falls back to the reporter's display name
    # (proven via the DB snapshot, since the response omits it).
    pair.call("POST", "/api/donations/report", token=seed.token(seed.USER_ID),
              json_body={"amount": 5.0, "payment_method": "venmo"},
              tables=DONATIONS, ignore_columns=DON_TS).assert_same()


@pytest.mark.covers(REPORT)
def test_report_requires_social_chat_permission(pair):
    # user 4 (viewer role) lacks social:chat.
    report(pair, seed.OTHER_ID, {"amount": 5.0, "payment_method": "x"}).assert_same()


@pytest.mark.covers(REPORT)
def test_report_requires_auth(pair):
    pair.call("POST", "/api/donations/report",
              json_body={"amount": 5.0, "payment_method": "x"}).assert_same()


@pytest.mark.covers(REPORT)
def test_report_missing_body(pair):
    pair.call("POST", "/api/donations/report", token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers(REPORT)
@pytest.mark.parametrize("body", [
    {},
    {"payment_method": "x"},  # missing amount
    {"amount": 5},  # missing payment_method
    {"amount": 0, "payment_method": "x"},
    {"amount": -5, "payment_method": "x"},
    {"amount": "abc", "payment_method": "x"},
    {"amount": None, "payment_method": "x"},
    {"amount": 5, "payment_method": "x" * 51},
    {"amount": 5, "payment_method": "x", "currency": "TOOLONGCURRENCY"},
    {"amount": 5, "payment_method": "x", "donor_name": 123},
    {"amount": 5, "payment_method": "x", "tx_reference": 123},
    {"amount": 5, "payment_method": 123},
])
def test_report_validation(pair, body):
    report(pair, seed.USER_ID, body).assert_same()


# ---------------------------------------------------------------------------
# POST /api/donations (admin create, confirmed immediately)
# ---------------------------------------------------------------------------


@pytest.mark.covers(CREATE)
def test_create_happy_path(pair):
    create(pair, seed.ADMIN_ID, {
        "amount": 100.0, "currency": "EUR", "payment_method": "card",
        "tx_reference": "adm-tx-1", "donor_name": "Admin Donor",
        "notes": "parity", "donation_date": "2026-08-10T12:00:00",
    }).assert_same()


@pytest.mark.covers(CREATE)
def test_create_happy_path_db(pair):
    pair.call("POST", "/api/donations", token=seed.token(seed.ADMIN_ID),
              json_body={"amount": 100.0, "currency": "EUR", "payment_method": "card",
                         "tx_reference": "adm-tx-1", "donor_name": "Admin Donor",
                         "notes": "parity", "donation_date": "2026-08-10T12:00:00"},
              tables=DONATIONS, ignore_columns=DON_TS_AUTO).assert_same()


@pytest.mark.covers(CREATE)
def test_create_defaults(pair):
    # currency defaults to USD, donation_date defaults to now.
    pair.call("POST", "/api/donations", token=seed.token(seed.ADMIN_ID),
              json_body={"amount": 15.0, "payment_method": "cash"},
              tables=DONATIONS, ignore_columns=DON_TS).assert_same()


@pytest.mark.covers(CREATE)
def test_create_requires_admin_permission(pair):
    # user 4 (viewer role) lacks admin:users.
    create(pair, seed.OTHER_ID, {"amount": 5.0, "payment_method": "x"}).assert_same()


@pytest.mark.covers(CREATE)
def test_create_requires_auth(pair):
    pair.call("POST", "/api/donations", json_body={"amount": 5.0, "payment_method": "x"}).assert_same()


@pytest.mark.covers(CREATE)
def test_create_missing_body(pair):
    pair.call("POST", "/api/donations", token=seed.token(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("body", [
    {},
    {"payment_method": "x"},
    {"amount": 5},
    {"amount": 0, "payment_method": "x"},
    {"amount": -1, "payment_method": "x"},
    {"amount": "abc", "payment_method": "x"},
    {"amount": 5, "payment_method": "x" * 51},
    {"amount": 5, "payment_method": "x", "currency": "TOOLONGCURRENCY"},
    {"amount": 5, "payment_method": "x", "notes": 123},
    {"amount": 5, "payment_method": "x", "donation_date": "not-a-date"},
    {"amount": 5, "payment_method": "x", "donation_date": 1e20},  # past year 9999
    {"amount": 5, "payment_method": "x", "donation_date": -1e20},  # before year 0
    {"amount": 5, "payment_method": "x", "donation_date": True},  # bools are not datetimes
    {"amount": 5, "payment_method": "x", "donation_date": [1]},
    {"amount": 5, "payment_method": "x", "currency": None},
])
def test_create_validation(pair, body):
    create(pair, seed.ADMIN_ID, body).assert_same()


# ---------------------------------------------------------------------------
# PUT /api/donations/{donation_id}/confirm (admin)
# ---------------------------------------------------------------------------


@pytest.mark.covers(CONFIRM)
def test_confirm_happy_path(pair):
    pair.call("PUT", "/api/donations/502/confirm", token=seed.token(seed.ADMIN_ID),
              tables=DONATIONS, ignore_columns=DON_TS_AUTO).assert_same()


@pytest.mark.covers(CONFIRM)
def test_confirm_not_found(pair):
    confirm(pair, seed.ADMIN_ID, 99999).assert_same()


@pytest.mark.covers(CONFIRM)
@pytest.mark.parametrize("donation_id", [501, 503])
def test_confirm_bad_status(pair, donation_id):
    # 501 is confirmed, 503 is rejected: only pending can be confirmed.
    confirm(pair, seed.ADMIN_ID, donation_id).assert_same()


@pytest.mark.covers(CONFIRM)
def test_confirm_requires_admin_permission(pair):
    confirm(pair, seed.OTHER_ID, 502).assert_same()


@pytest.mark.covers(CONFIRM)
def test_confirm_requires_auth(pair):
    pair.call("PUT", "/api/donations/502/confirm").assert_same()


@pytest.mark.covers(CONFIRM)
def test_confirm_bad_id(pair):
    confirm(pair, seed.ADMIN_ID, "abc").assert_same()


@pytest.mark.covers(CONFIRM)
def test_confirm_huge_id_500s_like_asyncpg(pair):
    # Python binds the unbounded int to the INTEGER column and asyncpg
    # raises int4-overflow (500); Rust 500s at the bind identically.
    res = confirm(pair, seed.ADMIN_ID, "99999999999999999999").assert_same()
    assert res.py.status == 500


# ---------------------------------------------------------------------------
# PUT /api/donations/{donation_id}/reject (admin)
# ---------------------------------------------------------------------------


@pytest.mark.covers(REJECT)
def test_reject_happy_path(pair):
    pair.call("PUT", "/api/donations/502/reject", token=seed.token(seed.ADMIN_ID),
              tables=DONATIONS, ignore_columns=DON_TS_AUTO).assert_same()


@pytest.mark.covers(REJECT)
def test_reject_not_found(pair):
    reject(pair, seed.ADMIN_ID, 99999).assert_same()


@pytest.mark.covers(REJECT)
def test_reject_confirmed_is_bad_request(pair):
    reject(pair, seed.ADMIN_ID, 501).assert_same()


@pytest.mark.covers(REJECT)
def test_reject_rejected_is_idempotent(pair):
    # Only confirmed donations block rejection; re-rejecting 503 succeeds.
    reject(pair, seed.ADMIN_ID, 503).assert_same()


@pytest.mark.covers(REJECT)
def test_reject_requires_admin_permission(pair):
    reject(pair, seed.OTHER_ID, 502).assert_same()


@pytest.mark.covers(REJECT)
def test_reject_requires_auth(pair):
    pair.call("PUT", "/api/donations/502/reject").assert_same()


@pytest.mark.covers(REJECT)
def test_reject_bad_id(pair):
    reject(pair, seed.ADMIN_ID, "abc").assert_same()


@pytest.mark.covers(REJECT)
def test_reject_huge_id_500s_like_asyncpg(pair):
    res = reject(pair, seed.ADMIN_ID, "99999999999999999999").assert_same()
    assert res.py.status == 500


# ---------------------------------------------------------------------------
# PUT /api/donations/goal (admin; GET /goal is only social:chat)
# ---------------------------------------------------------------------------


@pytest.mark.covers(GOAL_PUT)
def test_goal_update_happy_path(pair):
    pair.call("PUT", "/api/donations/goal", token=seed.token(seed.ADMIN_ID),
              json_body={"target": 500.0},
              tables=["system.settings"], ignore_columns=SET_TS).assert_same()


@pytest.mark.covers(GOAL_PUT)
def test_goal_update_int_target(pair):
    put_goal(pair, seed.ADMIN_ID, {"target": 300}).assert_same()


@pytest.mark.covers(GOAL_PUT)
def test_goal_update_requires_admin_not_just_social_chat(pair):
    # user 2 has social:chat (GET /goal is 200) but lacks admin:users.
    put_goal(pair, seed.USER_ID, {"target": 500.0}).assert_same()


@pytest.mark.covers(GOAL_PUT)
def test_goal_update_viewer_forbidden(pair):
    put_goal(pair, seed.OTHER_ID, {"target": 500.0}).assert_same()


@pytest.mark.covers(GOAL_PUT)
def test_goal_update_requires_auth(pair):
    pair.call("PUT", "/api/donations/goal", json_body={"target": 500.0}).assert_same()


@pytest.mark.covers(GOAL_PUT)
def test_goal_update_missing_body(pair):
    pair.call("PUT", "/api/donations/goal", token=seed.token(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(GOAL_PUT)
@pytest.mark.parametrize("body", [
    {},
    {"target": 0},
    {"target": -1},
    {"target": "abc"},
    {"target": None},
])
def test_goal_update_validation(pair, body):
    put_goal(pair, seed.ADMIN_ID, body).assert_same()


# ---------------------------------------------------------------------------
# POST /api/donations/report rate limit (5/day/user; dedicated user bucket).
# Must run last: the in-process buckets persist for the whole session.
# ---------------------------------------------------------------------------


@pytest.mark.covers(REPORT)
def test_report_rate_limit(pair):
    body = {"amount": 1.0, "payment_method": "paypal"}
    for _ in range(5):
        report(pair, seed.ADMIN_ID, body).assert_same()
    res = report(pair, seed.ADMIN_ID, body).assert_same()
    assert res.py.status == 429
