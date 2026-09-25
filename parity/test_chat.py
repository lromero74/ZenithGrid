"""Parity: app/routers/chat_router.py."""

import pytest

import seed


@pytest.mark.covers("GET /api/chat/unread")
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.ADMIN_ID])
def test_unread_counts(pair, user_id):
    pair.call("GET", "/api/chat/unread", token=seed.token(user_id)).assert_same()


@pytest.mark.covers("GET /api/chat/unread")
def test_unread_requires_social_chat_permission(pair):
    pair.call("GET", "/api/chat/unread", token=seed.token(seed.OTHER_ID)).assert_same()


@pytest.mark.covers("GET /api/chat/unread")
def test_unread_requires_auth(pair):
    pair.call("GET", "/api/chat/unread").assert_same()
