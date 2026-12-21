"""Parity: app/auth/dependencies.get_current_user, exercised via GET /api/auth/me."""

import time

import pytest

import seed

ME = "GET /api/auth/me"
UNORDERED = {"groups", "permissions"}


def call(pair, token=None, headers=None):
    return pair.call("GET", "/api/auth/me", token=token, headers=headers, unordered=UNORDERED)


def claims(**over):
    now = int(time.time())
    base = {"sub": str(seed.USER_ID), "email": "user@parity.test", "type": "access",
            "jti": "parity-jti-1", "iat": now, "exp": now + 600}
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


@pytest.mark.covers(ME)
@pytest.mark.parametrize("user_id", [seed.ADMIN_ID, seed.USER_ID, seed.OTHER_ID])
def test_me_happy_path(pair, user_id):
    call(pair, seed.token(user_id)).assert_same()


@pytest.mark.covers(ME)
@pytest.mark.parametrize("headers", [
    None,
    {"Authorization": "Basic dXNlcjpwYXNz"},
    {"Authorization": "Bearer"},
    {"Authorization": "Token abc.def.ghi"},
])
def test_missing_or_non_bearer_credentials(pair, headers):
    call(pair, headers=headers).assert_same()


@pytest.mark.covers(ME)
@pytest.mark.parametrize("token", [
    "not-a-jwt",
    "a.b.c",
])
def test_garbage_tokens(pair, token):
    call(pair, token).assert_same()


@pytest.mark.covers(ME)
def test_lowercase_bearer_scheme_is_accepted(pair):
    call(pair, headers={"Authorization": f"bearer {seed.token(seed.USER_ID)}"}).assert_same()


@pytest.mark.covers(ME)
@pytest.mark.parametrize("name,token_claims,secret", [
    ("expired", claims(exp=int(time.time()) - 5), None),
    ("wrong-signature", claims(), "some-other-secret-that-is-long-enough"),
    ("refresh-type", claims(type="refresh"), None),
    ("no-type", claims(type=None), None),
    ("revoked-jti", claims(jti=seed.REVOKED_JTI), None),
    ("no-jti-ok", claims(jti=None), None),
    ("no-exp-ok", claims(exp=None), None),
    ("unknown-user", claims(sub="999"), None),
    ("inactive-user", claims(sub=str(seed.INACTIVE_ID)), None),
    ("bulk-revoked", claims(sub=str(seed.BULK_REVOKED_ID)), None),
    ("bulk-revoked-no-iat-ok", claims(sub=str(seed.BULK_REVOKED_ID), iat=None), None),
    ("session-ok", claims(sid=seed.SESSION_OK), None),
    ("session-expired", claims(sid=seed.SESSION_EXPIRED), None),
    ("session-ended", claims(sid=seed.SESSION_ENDED), None),
    ("session-unknown", claims(sid="00000000-0000-4000-8000-00000000ffff"), None),
    ("non-numeric-sub", claims(sub="abc"), None),
], ids=[
    "expired",
    "wrong-signature",
    "refresh-type",
    "no-type",
    "revoked-jti",
    "no-jti-ok",
    "no-exp-ok",
    "unknown-user",
    "inactive-user",
    "bulk-revoked",
    "bulk-revoked-no-iat-ok",
    "session-ok",
    "session-expired",
    "session-ended",
    "session-unknown",
    "non-numeric-sub"
])
def test_token_branches(pair, name, token_claims, secret):
    call(pair, seed.raw_token(token_claims, secret)).assert_same()
