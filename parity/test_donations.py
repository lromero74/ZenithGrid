"""Parity: app/routers/donations_router.py (GET-only subset: the admin
donation list and the quarterly goal. The report/confirm/reject/create/update
endpoints in that router are not ported)."""

import pytest

import seed

LIST = "GET /api/donations"
GOAL = "GET /api/donations/goal"


def list_donations(pair, user_id, params=None):
    return pair.call("GET", "/api/donations", token=seed.token(user_id), params=params)


def goal(pair, user_id):
    return pair.call("GET", "/api/donations/goal", token=seed.token(user_id))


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
