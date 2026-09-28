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


# ----- Channels -----

@pytest.mark.covers("GET /api/chat/channels")
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.ADMIN_ID])
def test_list_channels(pair, user_id):
    pair.call("GET", "/api/chat/channels", token=seed.token(user_id)).assert_same()


@pytest.mark.covers("GET /api/chat/channels")
def test_list_channels_requires_auth(pair):
    pair.call("GET", "/api/chat/channels").assert_same()


@pytest.mark.covers("GET /api/chat/channels")
def test_list_channels_requires_permission(pair):
    pair.call("GET", "/api/chat/channels", token=seed.token(seed.OTHER_ID)).assert_same()


@pytest.mark.covers("POST /api/chat/channels")
def test_create_group(pair):
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "group", "name": "G1", "member_ids": [seed.OTHER_ID]},
        tables=["social.chat_channels", "social.chat_channel_members"],
        ignore_columns=["created_at", "updated_at", "joined_at"],
    ).assert_same()


@pytest.mark.covers("POST /api/chat/channels")
def test_create_group_skips_self_and_requires_friends(pair):
    # member_ids=[self, friend]: self is skipped, friend added.
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "group", "name": "G2", "member_ids": [seed.USER_ID, seed.OTHER_ID]},
        tables=["social.chat_channels", "social.chat_channel_members"],
        ignore_columns=["created_at", "updated_at", "joined_at"],
    ).assert_same()


@pytest.mark.covers("POST /api/chat/channels")
def test_create_group_errors(pair):
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "group"},
    ).assert_same()  # name required
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "group", "name": "G", "member_ids": [seed.BLOCKED_TARGET_ID]},
    ).assert_same()  # not a friend


@pytest.mark.covers("POST /api/chat/channels")
def test_create_dm_existing_and_new(pair):
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "dm", "friend_id": seed.OTHER_ID},
    ).assert_same()  # returns existing channel 1
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "dm", "friend_id": seed.EXPIRED_MEMBER_ID},
        tables=["social.chat_channels", "social.chat_channel_members"],
        ignore_columns=["created_at", "updated_at", "joined_at"],
    ).assert_same()  # creates


@pytest.mark.covers("POST /api/chat/channels")
def test_create_dm_errors(pair):
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "dm"},
    ).assert_same()  # friend_id required
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "dm", "friend_id": seed.BLOCKED_TARGET_ID},
    ).assert_same()  # not friends


@pytest.mark.covers("POST /api/chat/channels")
def test_create_admin_dm_and_channel(pair):
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "admin_dm", "friend_id": seed.OTHER_ID},
        tables=["social.chat_channels", "social.chat_channel_members"],
        ignore_columns=["created_at", "updated_at", "joined_at"],
    ).assert_same()
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "channel", "name": "Announcements"},
        tables=["social.chat_channels", "social.chat_channel_members"],
        ignore_columns=["created_at", "updated_at", "joined_at"],
    ).assert_same()
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "channel"},
    ).assert_same()  # name required


@pytest.mark.covers("POST /api/chat/channels")
def test_create_channel_validation(pair):
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "bad"},
    ).assert_same()  # pattern
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={},
    ).assert_same()  # missing type
    pair.call("POST", "/api/chat/channels", token=seed.token(seed.USER_ID)).assert_same()  # no body
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "dm", "friend_id": "abc"},
    ).assert_same()  # int parsing
    pair.call(
        "POST", "/api/chat/channels", token=seed.token(seed.USER_ID),
        json_body={"type": "group", "name": "g", "member_ids": [seed.OTHER_ID, "x"]},
    ).assert_same()  # element error carries the index


@pytest.mark.covers("POST /api/chat/channels")
def test_create_channel_requires_auth(pair):
    pair.call("POST", "/api/chat/channels", json_body={"type": "channel", "name": "C"}).assert_same()


@pytest.mark.covers("PATCH /api/chat/channels/{channel_id}")
def test_rename_channel(pair):
    pair.call(
        "PATCH", "/api/chat/channels/5", token=seed.token(seed.USER_ID),
        json_body={"name": "Renamed"},
        tables=["social.chat_channels"],
        ignore_columns=["updated_at"],
    ).assert_same()


@pytest.mark.covers("PATCH /api/chat/channels/{channel_id}")
def test_rename_channel_errors(pair):
    pair.call(
        "PATCH", "/api/chat/channels/5", token=seed.token(seed.OTHER_ID),
        json_body={"name": "Nope"},
    ).assert_same()  # member, not admin/owner
    pair.call(
        "PATCH", "/api/chat/channels/1", token=seed.token(seed.USER_ID),
        json_body={"name": "Nope"},
    ).assert_same()  # DM cannot be renamed
    pair.call(
        "PATCH", "/api/chat/channels/999", token=seed.token(seed.USER_ID),
        json_body={"name": "Nope"},
    ).assert_same()  # not found
    pair.call(
        "PATCH", "/api/chat/channels/5", token=seed.token(seed.USER_ID),
        json_body={"name": ""},
    ).assert_same()  # 422 min length
    pair.call(
        "PATCH", "/api/chat/channels/abc", token=seed.token(seed.USER_ID),
        json_body={"name": "Nope"},
    ).assert_same()  # 422 path int


@pytest.mark.covers("DELETE /api/chat/channels/{channel_id}")
def test_delete_channel(pair):
    pair.call(
        "DELETE", "/api/chat/channels/5", token=seed.token(seed.USER_ID),
        tables=[
            "social.chat_channels", "social.chat_channel_members",
            "social.chat_messages", "social.chat_message_reactions",
        ],
    ).assert_same()


@pytest.mark.covers("DELETE /api/chat/channels/{channel_id}")
def test_delete_channel_errors(pair):
    pair.call("DELETE", "/api/chat/channels/5", token=seed.token(seed.OTHER_ID)).assert_same()
    pair.call("DELETE", "/api/chat/channels/1", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("DELETE", "/api/chat/channels/999", token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers("PATCH /api/chat/channels/{channel_id}/roles")
def test_update_member_role(pair):
    pair.call(
        "PATCH", "/api/chat/channels/5/roles", token=seed.token(seed.USER_ID),
        json_body={"user_id": seed.OTHER_ID, "role": "admin"},
        tables=["social.chat_channel_members"],
    ).assert_same()


@pytest.mark.covers("PATCH /api/chat/channels/{channel_id}/roles")
def test_update_member_role_errors(pair):
    pair.call(
        "PATCH", "/api/chat/channels/5/roles", token=seed.token(seed.OTHER_ID),
        json_body={"user_id": seed.USER_ID, "role": "admin"},
    ).assert_same()  # only the owner
    pair.call(
        "PATCH", "/api/chat/channels/5/roles", token=seed.token(seed.USER_ID),
        json_body={"user_id": seed.USER_ID, "role": "admin"},
    ).assert_same()  # cannot change own role
    pair.call(
        "PATCH", "/api/chat/channels/5/roles", token=seed.token(seed.USER_ID),
        json_body={"user_id": 999, "role": "admin"},
    ).assert_same()  # target not a member
    pair.call(
        "PATCH", "/api/chat/channels/5/roles", token=seed.token(seed.USER_ID),
        json_body={"user_id": seed.OTHER_ID, "role": "boss"},
    ).assert_same()  # 422 pattern
    pair.call(
        "PATCH", "/api/chat/channels/5/roles", token=seed.token(seed.USER_ID),
        json_body={"user_id": "x", "role": 5},
    ).assert_same()  # 422 collected in field order


# ----- Messages -----

@pytest.mark.covers("GET /api/chat/channels/{channel_id}/messages")
def test_get_messages(pair):
    pair.call(
        "GET", "/api/chat/channels/1/messages", token=seed.token(seed.USER_ID),
    ).assert_same()
    pair.call(
        "GET", "/api/chat/channels/1/messages", token=seed.token(seed.USER_ID),
        params={"before": 3, "limit": 1},
    ).assert_same()
    pair.call(
        "GET", "/api/chat/channels/1/messages", token=seed.token(seed.USER_ID),
        params={"before": 1},
    ).assert_same()  # empty page


@pytest.mark.covers("GET /api/chat/channels/{channel_id}/messages")
def test_get_messages_errors(pair):
    pair.call("GET", "/api/chat/channels/3/messages", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("GET", "/api/chat/channels/1/messages", token=seed.token(seed.USER_ID),
              params={"limit": 0}).assert_same()
    pair.call("GET", "/api/chat/channels/1/messages", token=seed.token(seed.USER_ID),
              params={"limit": 101}).assert_same()
    pair.call("GET", "/api/chat/channels/1/messages", token=seed.token(seed.USER_ID),
              params={"before": "abc"}).assert_same()
    pair.call("GET", "/api/chat/channels/1/messages").assert_same()


@pytest.mark.covers("POST /api/chat/channels/{channel_id}/messages")
def test_send_message(pair):
    pair.call(
        "POST", "/api/chat/channels/5/messages", token=seed.token(seed.USER_ID),
        json_body={"content": "hello", "reply_to_id": 8},
        tables=["social.chat_messages", "social.chat_channels"],
        ignore=["created_at"],
        ignore_columns=["created_at", "updated_at"],
    ).assert_same()


@pytest.mark.covers("POST /api/chat/channels/{channel_id}/messages")
def test_send_message_media_only(pair):
    pair.call(
        "POST", "/api/chat/channels/5/messages", token=seed.token(seed.USER_ID),
        json_body={"media_url": "https://media1.giphy.com/media/abc/giphy.gif"},
        tables=["social.chat_messages", "social.chat_channels"],
        ignore=["created_at"],
        ignore_columns=["created_at", "updated_at"],
    ).assert_same()


@pytest.mark.covers("POST /api/chat/channels/{channel_id}/messages")
def test_send_message_errors(pair):
    pair.call(
        "POST", "/api/chat/channels/5/messages", token=seed.token(seed.USER_ID),
        json_body={},
    ).assert_same()  # empty
    pair.call(
        "POST", "/api/chat/channels/5/messages", token=seed.token(seed.USER_ID),
        json_body={"content": "   "},
    ).assert_same()  # blank
    pair.call(
        "POST", "/api/chat/channels/5/messages", token=seed.token(seed.USER_ID),
        json_body={"content": "hi", "reply_to_id": 2},
    ).assert_same()  # reply in another channel
    pair.call(
        "POST", "/api/chat/channels/5/messages", token=seed.token(seed.USER_ID),
        json_body={"content": "hi", "media_url": "https://evil.example/x.gif"},
    ).assert_same()  # giphy-only media
    pair.call(
        "POST", "/api/chat/channels/3/messages", token=seed.token(seed.USER_ID),
        json_body={"content": "hi"},
    ).assert_same()  # not a member
    pair.call(
        "POST", "/api/chat/channels/5/messages", token=seed.token(seed.USER_ID),
        json_body={"content": "x" * 2001},
    ).assert_same()  # 422 max length
    pair.call(
        "POST", "/api/chat/channels/5/messages", token=seed.token(seed.USER_ID),
        json_body={"content": None},
    ).assert_same()  # 422 string type


@pytest.mark.covers("PATCH /api/chat/messages/{message_id}")
def test_edit_message(pair):
    pair.call(
        "PATCH", "/api/chat/messages/8", token=seed.token(seed.USER_ID),
        json_body={"content": "edited"},
        tables=["social.chat_messages"],
        ignore=["edited_at"],
        ignore_columns=["edited_at"],
    ).assert_same()


@pytest.mark.covers("PATCH /api/chat/messages/{message_id}")
def test_edit_message_errors(pair):
    pair.call(
        "PATCH", "/api/chat/messages/8", token=seed.token(seed.OTHER_ID),
        json_body={"content": "mine?"},
    ).assert_same()  # only the sender
    pair.call(
        "PATCH", "/api/chat/messages/4", token=seed.token(seed.OTHER_ID),
        json_body={"content": "back from the dead"},
    ).assert_same()  # deleted
    pair.call(
        "PATCH", "/api/chat/messages/999", token=seed.token(seed.USER_ID),
        json_body={"content": "ghost"},
    ).assert_same()  # not found
    pair.call(
        "PATCH", "/api/chat/messages/8", token=seed.token(seed.USER_ID),
        json_body={"content": ""},
    ).assert_same()  # 422 min length
    pair.call(
        "PATCH", "/api/chat/messages/8", token=seed.token(seed.USER_ID),
        json_body={},
    ).assert_same()  # 422 missing


@pytest.mark.covers("DELETE /api/chat/messages/{message_id}")
def test_delete_message_as_owner(pair):
    pair.call(
        "DELETE", "/api/chat/messages/9", token=seed.token(seed.USER_ID),
        tables=["social.chat_messages"],
        ignore_columns=["deleted_at"],
    ).assert_same()


@pytest.mark.covers("DELETE /api/chat/messages/{message_id}")
def test_delete_message_errors(pair):
    pair.call("DELETE", "/api/chat/messages/8", token=seed.token(seed.OTHER_ID)).assert_same()
    pair.call("DELETE", "/api/chat/messages/4", token=seed.token(seed.OTHER_ID)).assert_same()
    pair.call("DELETE", "/api/chat/messages/999", token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers("POST /api/chat/messages/{message_id}/reactions")
def test_toggle_reaction_add_and_remove(pair):
    pair.call(
        "POST", "/api/chat/messages/9/reactions", token=seed.token(seed.USER_ID),
        json_body={"emoji": "🔥"},
        tables=["social.chat_message_reactions"],
        ignore_columns=["created_at"],
    ).assert_same()  # added
    pair.call(
        "POST", "/api/chat/messages/8/reactions", token=seed.token(seed.OTHER_ID),
        json_body={"emoji": "👍"},
        tables=["social.chat_message_reactions"],
    ).assert_same()  # removed (seeded reaction)


@pytest.mark.covers("POST /api/chat/messages/{message_id}/reactions")
def test_toggle_reaction_errors(pair):
    pair.call(
        "POST", "/api/chat/messages/8/reactions", token=seed.token(seed.USER_ID),
        json_body={"emoji": "not-an-emoji"},
    ).assert_same()  # not in the allowed set
    pair.call(
        "POST", "/api/chat/messages/4/reactions", token=seed.token(seed.OTHER_ID),
        json_body={"emoji": "👍"},
    ).assert_same()  # deleted
    pair.call(
        "POST", "/api/chat/messages/999/reactions", token=seed.token(seed.USER_ID),
        json_body={"emoji": "👍"},
    ).assert_same()  # not found
    pair.call(
        "POST", "/api/chat/messages/8/reactions", token=seed.token(seed.USER_ID),
        json_body={"emoji": ""},
    ).assert_same()  # 422 min length


@pytest.mark.covers("POST /api/chat/messages/{message_id}/pin")
def test_toggle_pin(pair):
    pair.call(
        "POST", "/api/chat/messages/9/pin", token=seed.token(seed.USER_ID),
        tables=["social.chat_messages"],
    ).assert_same()  # pinned
    pair.call(
        "POST", "/api/chat/messages/8/pin", token=seed.token(seed.USER_ID),
        tables=["social.chat_messages"],
    ).assert_same()  # unpinned (seeded pinned)


@pytest.mark.covers("POST /api/chat/messages/{message_id}/pin")
def test_toggle_pin_errors(pair):
    pair.call("POST", "/api/chat/messages/9/pin", token=seed.token(seed.OTHER_ID)).assert_same()
    pair.call("POST", "/api/chat/messages/4/pin", token=seed.token(seed.OTHER_ID)).assert_same()
    pair.call("POST", "/api/chat/messages/999/pin", token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers("GET /api/chat/channels/{channel_id}/pinned")
def test_get_pinned(pair):
    pair.call("GET", "/api/chat/channels/5/pinned", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("GET", "/api/chat/channels/1/pinned", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("GET", "/api/chat/channels/3/pinned", token=seed.token(seed.USER_ID)).assert_same()


# ----- Read tracking / membership -----

@pytest.mark.covers("POST /api/chat/channels/{channel_id}/read")
def test_mark_read(pair):
    pair.call(
        "POST", "/api/chat/channels/2/read", token=seed.token(seed.USER_ID),
        tables=["social.chat_channel_members"],
        ignore_columns=["last_read_at"],
    ).assert_same()


@pytest.mark.covers("POST /api/chat/channels/{channel_id}/read")
def test_mark_read_errors(pair):
    pair.call("POST", "/api/chat/channels/3/read", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("POST", "/api/chat/channels/2/read").assert_same()


@pytest.mark.covers("GET /api/chat/channels/{channel_id}/members")
def test_get_members(pair):
    pair.call("GET", "/api/chat/channels/1/members", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("GET", "/api/chat/channels/3/members", token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers("POST /api/chat/channels/{channel_id}/members")
def test_add_member(pair):
    pair.call(
        "POST", "/api/chat/channels/5/members", token=seed.token(seed.USER_ID),
        json_body={"user_id": seed.EXPIRED_MEMBER_ID},
        tables=["social.chat_channel_members"],
        ignore_columns=["joined_at"],
    ).assert_same()


@pytest.mark.covers("POST /api/chat/channels/{channel_id}/members")
def test_add_member_errors(pair):
    pair.call(
        "POST", "/api/chat/channels/5/members", token=seed.token(seed.USER_ID),
        json_body={"user_id": seed.OTHER_ID},
    ).assert_same()  # already a member
    pair.call(
        "POST", "/api/chat/channels/5/members", token=seed.token(seed.USER_ID),
        json_body={"user_id": seed.BLOCKED_TARGET_ID},
    ).assert_same()  # not a friend
    pair.call(
        "POST", "/api/chat/channels/1/members", token=seed.token(seed.USER_ID),
        json_body={"user_id": seed.EXPIRED_MEMBER_ID},
    ).assert_same()  # DM is closed
    pair.call(
        "POST", "/api/chat/channels/5/members", token=seed.token(seed.OTHER_ID),
        json_body={"user_id": seed.EXPIRED_MEMBER_ID},
    ).assert_same()  # member cannot add
    pair.call(
        "POST", "/api/chat/channels/5/members", token=seed.token(seed.USER_ID),
        json_body={"user_id": "abc"},
    ).assert_same()  # 422 int parsing


@pytest.mark.covers("DELETE /api/chat/channels/{channel_id}/members/{user_id}")
def test_remove_member(pair):
    pair.call(
        "DELETE", f"/api/chat/channels/5/members/{seed.OTHER_ID}",
        token=seed.token(seed.USER_ID),
        tables=["social.chat_channel_members"],
    ).assert_same()  # owner removes
    pair.call(
        "DELETE", f"/api/chat/channels/5/members/{seed.OTHER_ID}",
        token=seed.token(seed.OTHER_ID),
        tables=["social.chat_channel_members"],
    ).assert_same()  # self-leave


@pytest.mark.covers("DELETE /api/chat/channels/{channel_id}/members/{user_id}")
def test_remove_member_errors(pair):
    pair.call(
        "DELETE", f"/api/chat/channels/1/members/{seed.OTHER_ID}",
        token=seed.token(seed.USER_ID),
    ).assert_same()  # DM is closed
    pair.call(
        "DELETE", f"/api/chat/channels/5/members/{seed.USER_ID}",
        token=seed.token(seed.OTHER_ID),
    ).assert_same()  # member cannot remove others
    pair.call(
        "DELETE", "/api/chat/channels/5/members/abc", token=seed.token(seed.USER_ID),
    ).assert_same()  # 422 path int


# ----- Search / giphy -----

@pytest.mark.covers("GET /api/chat/search")
def test_search(pair):
    pair.call(
        "GET", "/api/chat/search", token=seed.token(seed.USER_ID), params={"q": "new"},
    ).assert_same()
    pair.call(
        "GET", "/api/chat/search", token=seed.token(seed.USER_ID),
        params={"q": "hello", "channel_id": 5},
    ).assert_same()
    pair.call(
        "GET", "/api/chat/search", token=seed.token(seed.USER_ID), params={"q": "zzz-no-match"},
    ).assert_same()
    pair.call(
        "GET", "/api/chat/search", token=seed.token(seed.USER_ID), params={"q": "new%"},
    ).assert_same()  # wildcard is escaped, matches nothing


@pytest.mark.covers("GET /api/chat/search")
def test_search_errors(pair):
    pair.call("GET", "/api/chat/search", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("GET", "/api/chat/search", token=seed.token(seed.USER_ID),
              params={"q": "a"}).assert_same()
    pair.call("GET", "/api/chat/search", token=seed.token(seed.USER_ID),
              params={"q": "new", "channel_id": 3}).assert_same()
    pair.call("GET", "/api/chat/search", token=seed.token(seed.USER_ID),
              params={"q": "new", "limit": 0}).assert_same()
    pair.call("GET", "/api/chat/search").assert_same()


@pytest.mark.covers("GET /api/chat/giphy/search")
def test_giphy_search(pair):
    pair.call(
        "GET", "/api/chat/giphy/search", token=seed.token(seed.USER_ID), params={"q": "cat"},
    ).assert_same()  # unconfigured in parity: 503
    pair.call("GET", "/api/chat/giphy/search", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("GET", "/api/chat/giphy/search").assert_same()


@pytest.mark.covers("GET /api/chat/giphy/trending")
def test_giphy_trending(pair):
    pair.call("GET", "/api/chat/giphy/trending", token=seed.token(seed.USER_ID)).assert_same()
    pair.call("GET", "/api/chat/giphy/trending", token=seed.token(seed.USER_ID),
              params={"limit": 0}).assert_same()
