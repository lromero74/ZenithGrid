"""Parity: app/routers/friends_router.py (read-only GET routes only)."""

import pytest

import seed


@pytest.mark.covers("GET /api/friends")
def test_list_friends(pair):
    pair.call("GET", "/api/friends", token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers("GET /api/friends")
def test_list_friends_empty(pair):
    pair.call("GET", "/api/friends", token=seed.token(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers("GET /api/friends")
def test_list_friends_requires_auth(pair):
    pair.call("GET", "/api/friends").assert_same()


@pytest.mark.covers("GET /api/friends/blocked")
def test_list_blocked(pair):
    pair.call("GET", "/api/friends/blocked", token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers("GET /api/friends/blocked")
def test_list_blocked_empty(pair):
    pair.call("GET", "/api/friends/blocked", token=seed.token(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers("GET /api/friends/blocked")
def test_list_blocked_requires_auth(pair):
    pair.call("GET", "/api/friends/blocked").assert_same()


@pytest.mark.covers("GET /api/friends/requests")
def test_list_incoming_requests(pair):
    pair.call("GET", "/api/friends/requests", token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers("GET /api/friends/requests")
def test_list_incoming_requests_empty(pair):
    pair.call("GET", "/api/friends/requests", token=seed.token(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers("GET /api/friends/requests")
def test_list_incoming_requests_requires_auth(pair):
    pair.call("GET", "/api/friends/requests").assert_same()


@pytest.mark.covers("GET /api/friends/requests/sent")
def test_list_sent_requests(pair):
    pair.call("GET", "/api/friends/requests/sent", token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers("GET /api/friends/requests/sent")
def test_list_sent_requests_empty(pair):
    pair.call("GET", "/api/friends/requests/sent", token=seed.token(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers("GET /api/friends/requests/sent")
def test_list_sent_requests_requires_auth(pair):
    pair.call("GET", "/api/friends/requests/sent").assert_same()


@pytest.mark.covers("GET /api/friends", "GET /api/friends/blocked", "GET /api/friends/requests",
                     "GET /api/friends/requests/sent")
def test_requires_social_chat_permission(pair):
    """OTHER_ID lacks the social:chat RBAC permission on all four routes."""
    token = seed.token(seed.OTHER_ID)
    pair.call("GET", "/api/friends", token=token).assert_same()
    pair.call("GET", "/api/friends/blocked", token=token).assert_same()
    pair.call("GET", "/api/friends/requests", token=token).assert_same()
    pair.call("GET", "/api/friends/requests/sent", token=token).assert_same()
