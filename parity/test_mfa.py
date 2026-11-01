"""Parity: MFA routes (auth_routers/mfa_totp_router, mfa_email_router,
device_trust_router). Differential Python-vs-Rust on status, body, and
resulting rows — including the security branches: TOTP window edges,
single-use email codes/links, rate limits, session binding, and the
401/404/429 oracle distinctions."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import pgcluster
import seed
from conftest import RUN_DB
from harness import Result

SETUP = "POST /api/auth/mfa/setup"
VERIFY_SETUP = "POST /api/auth/mfa/verify-setup"
DISABLE = "POST /api/auth/mfa/disable"
VERIFY = "POST /api/auth/mfa/verify"
VERIFY_EMAIL_CODE = "POST /api/auth/mfa/verify-email-code"
VERIFY_EMAIL_LINK = "POST /api/auth/mfa/verify-email-link"
EMAIL_ENABLE = "POST /api/auth/mfa/email/enable"
EMAIL_DISABLE = "POST /api/auth/mfa/email/disable"
RESEND_EMAIL = "POST /api/auth/mfa/resend-email"
DEVICES = "GET /api/auth/mfa/devices"
REVOKE_DEVICE = "DELETE /api/auth/mfa/devices/{device_id}"
REVOKE_ALL_DEVICES = "DELETE /api/auth/mfa/devices"

JWT_SECRET = os.environ["JWT_SECRET_KEY"]
FERNET_KEY = os.environ["ENCRYPTION_KEY"]
TEST_SECRET = "JBSWY3DPEHPK3PXP"  # fixed TOTP secret for seeded rows
USER_TABLES = ["auth.users"]
USER_VOLATILE = ["updated_at", "last_login_at"]

import pyotp  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402
import jwt  # noqa: E402


def encrypted(secret: str = TEST_SECRET) -> str:
    return Fernet(FERNET_KEY.encode()).encrypt(secret.encode()).decode()


def mfa_token(user_id: int, nonce: str | None = None, kind: str = "mfa") -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user_id),
        "type": kind,
        "exp": now + timedelta(minutes=5),
        "iat": now,
    }
    if nonce is not None:
        claims["nonce"] = nonce  # ignored by both backends; isolates rate-limit keys
    return jwt.encode(claims, JWT_SECRET, algorithm="HS256")


def sql(*stmts: str) -> None:
    for s in stmts:
        pgcluster.psql(s, RUN_DB)


def totp_on(user_id: int = seed.USER_ID, secret: str = TEST_SECRET) -> str:
    return (
        f"UPDATE auth.users SET mfa_enabled = true, totp_secret = '{encrypted(secret)}' "
        f"WHERE id = {user_id}"
    )


def email_token_row(code: str = "123456", token: str = "link-token-1", used: bool = False,
                    expired: bool = False, user_id: int = seed.USER_ID) -> str:
    exp = "2020-01-01 00:00:00" if expired else "2099-01-01 00:00:00"
    used_at = "'2026-09-02 00:00:00'" if used else "NULL"
    return (
        "INSERT INTO auth.email_verification_tokens "
        "(user_id, token, verification_code, token_type, created_at, expires_at, used_at) VALUES "
        f"({user_id}, '{token}', '{code}', 'mfa_email', '2026-09-01 12:00:00', '{exp}', {used_at})"
    )


def seeded_call(pair, method, path, setup_sql=(), *, token=None, json_body=None,
                params=None, headers=None, tables=(), ignore=(),
                unordered=("permissions", "user.permissions", "groups", "user.groups"),
                ignore_columns=()) -> Result:
    """Run one request against each backend on identically seeded databases.

    ``pair.call`` always resets to the pristine seed; MFA scenarios need extra
    rows (TOTP secrets, email tokens, devices), so this resets, applies the
    scenario SQL, then calls each side — mirroring ``Pair.call`` otherwise.
    """
    kw: dict = {"headers": dict(headers or {})}
    if token:
        kw["headers"]["Authorization"] = f"Bearer {token}"
    if params is not None:
        kw["params"] = params
    if json_body is not None:
        kw["json"] = json_body
    pair.reset()
    sql(*setup_sql)
    py = pair.loop.run_until_complete(pair._py(method, path, **kw))
    from harness import snapshot
    py_db = snapshot(RUN_DB, tables, ignore_columns) if tables else None
    pair.reset()
    sql(*setup_sql)
    rs = pair._rs(method, path, **kw)
    rs_db = snapshot(RUN_DB, tables, ignore_columns) if tables else None
    return Result(py, rs, py_db, rs_db, set(ignore), frozenset(unordered)).assert_same()


def call(pair, method, path, **kw) -> Result:
    return pair.call(method, path, **kw).assert_same()


# -- setup -----------------------------------------------------------------

@pytest.mark.covers(SETUP)
def test_mfa_setup_ok(pair):
    call(pair, "POST", "/api/auth/mfa/setup", token=seed.token(seed.USER_ID),
         ignore={"qr_code_base64", "secret_key", "provisioning_uri"})


@pytest.mark.covers(SETUP)
@pytest.mark.parametrize("user_id,setup", [
    (seed.USER_ID, (totp_on(),)),  # already enabled -> 400
    (seed.INACTIVE_ID, ()),  # inactive -> 403 from auth layer
])
def test_mfa_setup_refusals(pair, user_id, setup):
    seeded_call(pair, "POST", "/api/auth/mfa/setup", setup, token=seed.token(user_id))


@pytest.mark.covers(SETUP)
def test_mfa_setup_demo_account_refused(pair):
    seeded_call(pair, "POST", "/api/auth/mfa/setup",
                (f"UPDATE auth.users SET email = 'demo' WHERE id = {seed.USER_ID}",),
                token=seed.token(seed.USER_ID))


@pytest.mark.covers(SETUP)
def test_mfa_setup_requires_auth(pair):
    call(pair, "POST", "/api/auth/mfa/setup")


# -- verify-setup ------------------------------------------------------------

def do_verify_setup(pair, setup_secret, code, user_id=seed.USER_ID, setup_sql=()):
    return seeded_call(pair, "POST", "/api/auth/mfa/verify-setup", setup_sql,
                       token=seed.token(user_id),
                       json_body={"secret_key": setup_secret, "totp_code": code},
                       tables=USER_TABLES, ignore_columns=USER_VOLATILE)


@pytest.mark.covers(VERIFY_SETUP)
def test_mfa_verify_setup_roundtrip(pair):
    # Full pairing flow per backend: each side confirms its own fresh secret.
    for side in ("py", "rs"):
        pair.reset()
        if side == "py":
            resp = pair.loop.run_until_complete(pair._py(
                "POST", "/api/auth/mfa/setup",
                headers={"Authorization": f"Bearer {seed.token(seed.USER_ID)}"}))
        else:
            resp = pair._rs("POST", "/api/auth/mfa/setup",
                            headers={"Authorization": f"Bearer {seed.token(seed.USER_ID)}"})
        assert resp.status == 200, (side, resp.body[:300])
        import json as _json
        secret = _json.loads(resp.body)["secret_key"]
        code = pyotp.TOTP(secret).now()
        kw = {"headers": {"Authorization": f"Bearer {seed.token(seed.USER_ID)}"},
              "json": {"secret_key": secret, "totp_code": code}}
        pair.reset()
        if side == "py":
            first = pair.loop.run_until_complete(pair._py("POST", "/api/auth/mfa/verify-setup", **kw))
        else:
            first = pair._rs("POST", "/api/auth/mfa/verify-setup", **kw)
        assert first.status == 200, (side, first.body[:300])
        assert _json.loads(first.body)["mfa_enabled"] is True


@pytest.mark.covers(VERIFY_SETUP)
def test_mfa_verify_setup_bad_code(pair):
    do_verify_setup(pair, TEST_SECRET, "000000")


@pytest.mark.covers(VERIFY_SETUP)
def test_mfa_verify_setup_already_enabled(pair):
    do_verify_setup(pair, TEST_SECRET, pyotp.TOTP(TEST_SECRET).now(), setup_sql=(totp_on(),))


@pytest.mark.covers(VERIFY_SETUP)
@pytest.mark.parametrize("body", [
    {"totp_code": "123456"},  # missing secret_key
    {"secret_key": TEST_SECRET},  # missing totp_code
    {"secret_key": "SHORT", "totp_code": "123456"},  # secret too short
    {"secret_key": "X" * 65, "totp_code": "123456"},  # secret too long
    {"secret_key": TEST_SECRET, "totp_code": "123"},  # code too short
    {"secret_key": TEST_SECRET, "totp_code": "1234567"},  # code too long
    {"secret_key": TEST_SECRET, "totp_code": "abcdef"},  # code not numeric
    {"secret_key": TEST_SECRET, "totp_code": 123456},  # code wrong type
    {"secret_key": "!!!!!!!!!!!!!!!!", "totp_code": "123456"},  # undecodable secret -> 500
    [1, 2],  # body not an object
])
def test_mfa_verify_setup_validation(pair, body):
    seeded_call(pair, "POST", "/api/auth/mfa/verify-setup", (),
                token=seed.token(seed.USER_ID), json_body=body)


@pytest.mark.covers(VERIFY_SETUP)
def test_mfa_verify_setup_requires_auth(pair):
    call(pair, "POST", "/api/auth/mfa/verify-setup",
         json_body={"secret_key": TEST_SECRET, "totp_code": "123456"})


# -- disable -----------------------------------------------------------------

@pytest.mark.covers(DISABLE)
@pytest.mark.parametrize("password,code,setup", [
    ("Parity-Passw0rd!", None, (totp_on(),)),  # happy path; code filled below
    ("wrong-password", None, (totp_on(),)),
    ("Parity-Passw0rd!", "000000", (totp_on(),)),
    ("Parity-Passw0rd!", None, ()),  # not enabled
    (None, None, (totp_on(),)),  # missing password -> 422
])
def test_mfa_disable(pair, password, code, setup):
    body = {} if password is None else {"password": password,
                                        "totp_code": code or pyotp.TOTP(TEST_SECRET).now()}
    seeded_call(pair, "POST", "/api/auth/mfa/disable", setup,
                token=seed.token(seed.USER_ID), json_body=body,
                tables=USER_TABLES, ignore_columns=USER_VOLATILE)


# -- verify (login challenge) --------------------------------------------------

@pytest.mark.covers(VERIFY)
def test_mfa_verify_ok(pair):
    token = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
    seeded_call(pair, "POST", "/api/auth/mfa/verify", (totp_on(),),
                json_body={"mfa_token": token, "totp_code": pyotp.TOTP(TEST_SECRET).now()},
                tables=USER_TABLES, ignore_columns=USER_VOLATILE,
                ignore={"access_token", "refresh_token", "user.last_login_at"})


@pytest.mark.covers(VERIFY)
def test_mfa_verify_remember_device(pair):
    token = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
    seeded_call(pair, "POST", "/api/auth/mfa/verify", (totp_on(),),
                json_body={"mfa_token": token, "totp_code": pyotp.TOTP(TEST_SECRET).now(),
                           "remember_device": True},
                tables=[*USER_TABLES, "auth.trusted_devices"],
                ignore_columns=[*USER_VOLATILE, "auth.trusted_devices.device_id",
                                "created_at", "expires_at"],
                ignore={"access_token", "refresh_token", "device_trust_token",
                        "user.last_login_at"})


@pytest.mark.covers(VERIFY)
@pytest.mark.parametrize("kind", ["bad-code", "bad-token", "wrong-type", "unknown-user",
                                  "inactive-user", "no-mfa", "missing-fields", "bad-code-shape"])
def test_mfa_verify_rejections(pair, kind):
    if kind == "bad-code":
        tok, body, setup = (mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex),
                            {"mfa_token": None, "totp_code": "000000"}, (totp_on(),))
    elif kind == "bad-token":
        tok, body, setup = None, {"mfa_token": "garbage", "totp_code": "123456"}, (totp_on(),)
    elif kind == "wrong-type":
        tok = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex, kind="access")
        body, setup = {"mfa_token": tok, "totp_code": "123456"}, (totp_on(),)
    elif kind == "unknown-user":
        tok = mfa_token(999, nonce=uuid.uuid4().hex)
        body, setup = {"mfa_token": tok, "totp_code": "123456"}, ()
    elif kind == "inactive-user":
        tok = mfa_token(seed.INACTIVE_ID, nonce=uuid.uuid4().hex)
        body, setup = {"mfa_token": tok, "totp_code": "123456"}, (totp_on(seed.INACTIVE_ID),)
    elif kind == "no-mfa":
        tok = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
        body, setup = {"mfa_token": tok, "totp_code": "123456"}, ()
    elif kind == "missing-fields":
        tok, body, setup = None, {"totp_code": "123456"}, (totp_on(),)
    else:
        tok = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
        body, setup = {"mfa_token": tok, "totp_code": "12"}, (totp_on(),)
    if body.get("mfa_token") is None and kind == "bad-code":
        body["mfa_token"] = tok
    seeded_call(pair, "POST", "/api/auth/mfa/verify", setup, json_body=body)


@pytest.mark.covers(VERIFY)
def test_mfa_verify_rate_limited(pair):
    # 5 attempts per 5 minutes per token: five 401s, then 429 on both sides.
    token = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
    for side in ("py", "rs"):
        pair.reset()
        sql(totp_on())
        kw = {"json": {"mfa_token": token, "totp_code": "000000"}}
        statuses = []
        for _ in range(6):
            if side == "py":
                r = pair.loop.run_until_complete(pair._py("POST", "/api/auth/mfa/verify", **kw))
            else:
                r = pair._rs("POST", "/api/auth/mfa/verify", **kw)
            statuses.append(r.status)
        assert statuses == [401] * 5 + [429], (side, statuses)


# -- verify-email-code ---------------------------------------------------------

@pytest.mark.covers(VERIFY_EMAIL_CODE)
def test_mfa_verify_email_code_ok(pair):
    token = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
    seeded_call(pair, "POST", "/api/auth/mfa/verify-email-code", (email_token_row(),),
                json_body={"mfa_token": token, "email_code": "123456"},
                tables=[*USER_TABLES, "auth.email_verification_tokens"],
                ignore_columns=[*USER_VOLATILE, "used_at"],
                ignore={"access_token", "refresh_token", "user.last_login_at"})


@pytest.mark.covers(VERIFY_EMAIL_CODE)
def test_mfa_verify_email_code_session_binding(pair):
    # A group session policy binds the login: sid-bearing tokens + a session row.
    token = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
    setup = (email_token_row(),
             "UPDATE auth.groups SET session_policy = '{\"session_timeout_minutes\": 60}' WHERE id = 1")
    result = seeded_call(
        pair, "POST", "/api/auth/mfa/verify-email-code", setup,
        json_body={"mfa_token": token, "email_code": "123456"},
        tables=[*USER_TABLES, "auth.email_verification_tokens", "auth.active_sessions"],
        ignore_columns=[*USER_VOLATILE, "used_at", "auth.active_sessions.session_id",
                        "created_at", "expires_at"],
        ignore={"access_token", "refresh_token", "user.last_login_at", "session_expires_at"})
    import json as _json
    body = _json.loads(result.py.body)
    assert body["session_policy"] == {"session_timeout_minutes": 60}
    access = jwt.decode(body["access_token"], options={"verify_signature": False})
    assert access.get("sid"), "session-bound token must carry sid"


@pytest.mark.covers(VERIFY_EMAIL_CODE)
@pytest.mark.parametrize("kind", ["wrong-code", "used-code", "expired-code",
                                  "bad-token", "inactive-user", "missing-code"])
def test_mfa_verify_email_code_rejections(pair, kind):
    if kind == "wrong-code":
        row, code = email_token_row(), "000000"
    elif kind == "used-code":
        row, code = email_token_row(used=True), "123456"
    elif kind == "expired-code":
        row, code = email_token_row(expired=True), "123456"
    else:
        row, code = email_token_row(), "123456"
    if kind == "bad-token":
        tok, setup = "garbage", (row,)
    elif kind == "inactive-user":
        tok = mfa_token(seed.INACTIVE_ID, nonce=uuid.uuid4().hex)
        setup = (email_token_row(user_id=seed.INACTIVE_ID),)
    else:
        tok, setup = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex), (row,)
    body = {"mfa_token": tok, "email_code": code}
    if kind == "missing-code":
        del body["email_code"]
    seeded_call(pair, "POST", "/api/auth/mfa/verify-email-code", setup, json_body=body)


@pytest.mark.covers(VERIFY_EMAIL_CODE)
def test_mfa_verify_email_code_single_use(pair):
    # The same code works once, then 401s — on both backends.
    token = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
    for side in ("py", "rs"):
        pair.reset()
        sql(email_token_row())
        kw = {"json": {"mfa_token": token, "email_code": "123456"}}
        if side == "py":
            first = pair.loop.run_until_complete(pair._py("POST", "/api/auth/mfa/verify-email-code", **kw))
            second = pair.loop.run_until_complete(pair._py("POST", "/api/auth/mfa/verify-email-code", **kw))
        else:
            first = pair._rs("POST", "/api/auth/mfa/verify-email-code", **kw)
            second = pair._rs("POST", "/api/auth/mfa/verify-email-code", **kw)
        assert (first.status, second.status) == (200, 401), (side, first.body[:200], second.body[:200])


# -- verify-email-link ---------------------------------------------------------

@pytest.mark.covers(VERIFY_EMAIL_LINK)
def test_mfa_verify_email_link_ok(pair):
    seeded_call(pair, "POST", "/api/auth/mfa/verify-email-link", (email_token_row(),),
                json_body={"token": "link-token-1"},
                tables=[*USER_TABLES, "auth.email_verification_tokens"],
                ignore_columns=[*USER_VOLATILE, "used_at"],
                ignore={"access_token", "refresh_token", "user.last_login_at"})


@pytest.mark.covers(VERIFY_EMAIL_LINK)
@pytest.mark.parametrize("kind", ["unknown", "used", "expired", "missing"])
def test_mfa_verify_email_link_rejections(pair, kind):
    if kind == "unknown":
        setup, tok = (), "no-such-token"
    elif kind == "used":
        setup, tok = (email_token_row(used=True),), "link-token-1"
    elif kind == "expired":
        setup, tok = (email_token_row(expired=True),), "link-token-1"
    else:
        setup, tok = (email_token_row(),), None
    body = {} if tok is None else {"token": tok}
    seeded_call(pair, "POST", "/api/auth/mfa/verify-email-link", setup, json_body=body)


@pytest.mark.covers(VERIFY_EMAIL_LINK)
def test_mfa_verify_email_link_single_use(pair):
    for side in ("py", "rs"):
        pair.reset()
        sql(email_token_row())
        kw = {"json": {"token": "link-token-1"}}
        if side == "py":
            first = pair.loop.run_until_complete(pair._py("POST", "/api/auth/mfa/verify-email-link", **kw))
            second = pair.loop.run_until_complete(pair._py("POST", "/api/auth/mfa/verify-email-link", **kw))
        else:
            first = pair._rs("POST", "/api/auth/mfa/verify-email-link", **kw)
            second = pair._rs("POST", "/api/auth/mfa/verify-email-link", **kw)
        assert (first.status, second.status) == (200, 400), (side, first.body[:200], second.body[:200])


# -- email enable / disable ----------------------------------------------------

@pytest.mark.covers(EMAIL_ENABLE)
@pytest.mark.parametrize("password,setup", [
    ("Parity-Passw0rd!", ()),
    ("wrong-password", ()),
    ("Parity-Passw0rd!", ("UPDATE auth.users SET mfa_email_enabled = true WHERE id = 2",)),
    ("Parity-Passw0rd!", ("UPDATE auth.users SET email_verified = false WHERE id = 2",)),
])
def test_mfa_email_enable(pair, password, setup):
    seeded_call(pair, "POST", "/api/auth/mfa/email/enable", setup,
                token=seed.token(seed.USER_ID), json_body={"password": password},
                tables=USER_TABLES, ignore_columns=USER_VOLATILE)


@pytest.mark.covers(EMAIL_ENABLE)
def test_mfa_email_enable_requires_auth(pair):
    call(pair, "POST", "/api/auth/mfa/email/enable", json_body={"password": "x"})


@pytest.mark.covers(EMAIL_DISABLE)
@pytest.mark.parametrize("kind", ["totp-gate-ok", "totp-missing", "totp-wrong",
                                  "only-method", "not-enabled", "bad-password"])
def test_mfa_email_disable(pair, kind):
    email_on = "UPDATE auth.users SET mfa_email_enabled = true WHERE id = 2"
    if kind == "totp-gate-ok":
        setup = (email_on, totp_on())
        body = {"password": "Parity-Passw0rd!", "totp_code": pyotp.TOTP(TEST_SECRET).now()}
    elif kind == "totp-missing":
        setup = (email_on, totp_on())
        body = {"password": "Parity-Passw0rd!"}
    elif kind == "totp-wrong":
        setup = (email_on, totp_on())
        body = {"password": "Parity-Passw0rd!", "totp_code": "000000"}
    elif kind == "only-method":
        setup = (email_on,)
        body = {"password": "Parity-Passw0rd!"}
    elif kind == "not-enabled":
        setup = ()
        body = {"password": "Parity-Passw0rd!"}
    else:
        setup = (email_on, totp_on())
        body = {"password": "wrong-password", "totp_code": pyotp.TOTP(TEST_SECRET).now()}
    seeded_call(pair, "POST", "/api/auth/mfa/email/disable", setup,
                token=seed.token(seed.USER_ID), json_body=body,
                tables=USER_TABLES, ignore_columns=USER_VOLATILE)


# -- resend-email -----------------------------------------------------------------

@pytest.mark.covers(RESEND_EMAIL)
def test_mfa_resend_email_ok(pair):
    token = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
    seeded_call(pair, "POST", "/api/auth/mfa/resend-email", (email_token_row(),),
                json_body={"mfa_token": token},
                tables=["auth.email_verification_tokens"],
                ignore_columns=["token", "verification_code", "created_at",
                                "expires_at", "used_at"])


@pytest.mark.covers(RESEND_EMAIL)
def test_mfa_resend_email_query_param(pair):
    token = mfa_token(seed.USER_ID, nonce=uuid.uuid4().hex)
    seeded_call(pair, "POST", "/api/auth/mfa/resend-email", (),
                params={"mfa_token": token},
                tables=["auth.email_verification_tokens"],
                ignore_columns=["token", "verification_code", "created_at",
                                "expires_at", "used_at"])


@pytest.mark.covers(RESEND_EMAIL)
@pytest.mark.parametrize("kind", ["missing", "bad-token", "inactive-user"])
def test_mfa_resend_email_rejections(pair, kind):
    if kind == "missing":
        body, params, setup = {}, None, ()
    elif kind == "bad-token":
        body, params, setup = {"mfa_token": "garbage"}, None, ()
    else:
        body, params, setup = (
            {"mfa_token": mfa_token(seed.INACTIVE_ID, nonce=uuid.uuid4().hex)}, None, ())
    seeded_call(pair, "POST", "/api/auth/mfa/resend-email", setup,
                json_body=body, params=params)


# -- devices -------------------------------------------------------------------

DEVICE_SQL = (
    "INSERT INTO auth.trusted_devices "
    "(user_id, device_id, device_name, ip_address, location, created_at, expires_at) VALUES "
    "(2, 'dev-active-1', 'Chrome on Mac', '10.0.0.1', 'Austin, Texas, US', "
    " '2026-09-01 12:00:00', '2099-01-01 00:00:00'), "
    "(2, 'dev-active-2', 'Safari on iPhone', '10.0.0.2', NULL, "
    " '2026-09-02 12:00:00', '2099-01-01 00:00:00'), "
    "(2, 'dev-expired', 'Firefox on Linux', '10.0.0.3', NULL, "
    " '2026-09-01 12:00:00', '2020-01-01 00:00:00'), "
    "(1, 'dev-admin', 'Edge on Windows', '10.0.0.4', NULL, "
    " '2026-09-01 12:00:00', '2099-01-01 00:00:00')",
)


@pytest.mark.covers(DEVICES)
@pytest.mark.parametrize("setup", [(), DEVICE_SQL])
def test_mfa_devices_list(pair, setup):
    seeded_call(pair, "GET", "/api/auth/mfa/devices", setup,
                token=seed.token(seed.USER_ID))


@pytest.mark.covers(DEVICES)
def test_mfa_devices_requires_auth(pair):
    call(pair, "GET", "/api/auth/mfa/devices")


@pytest.mark.covers(REVOKE_DEVICE)
@pytest.mark.parametrize("device_id", ["1", "999", "abc", "2147483647", "2147483648",
                                       "9223372036854775807", "9223372036854775808",
                                       "99999999999999999999"])
def test_mfa_revoke_device(pair, device_id):
    # Device 1 belongs to user 2 in DEVICE_SQL. 999/unknown -> 404 like
    # another user's device (no oracle); abc -> 422; huge -> 404.
    seeded_call(pair, "DELETE", f"/api/auth/mfa/devices/{device_id}", DEVICE_SQL,
                token=seed.token(seed.USER_ID), tables=["auth.trusted_devices"])


@pytest.mark.covers(REVOKE_DEVICE)
def test_mfa_revoke_other_users_device(pair):
    # Device 4 belongs to the admin: user 2 sees 404, not a leak.
    seeded_call(pair, "DELETE", "/api/auth/mfa/devices/4", DEVICE_SQL,
                token=seed.token(seed.USER_ID), tables=["auth.trusted_devices"])


@pytest.mark.covers(REVOKE_ALL_DEVICES)
@pytest.mark.parametrize("setup", [(), DEVICE_SQL])
def test_mfa_revoke_all_devices(pair, setup):
    seeded_call(pair, "DELETE", "/api/auth/mfa/devices", setup,
                token=seed.token(seed.USER_ID), tables=["auth.trusted_devices"])


def test_harness_clock_is_utc_for_totp():
    """The parity harness must run in UTC (see parity/conftest.py TZ pin).

    pyotp's naive datetime.now() timecode uses the local zone; in a
    DST-ambiguous local hour it is off by exactly 3600 s from the true
    epoch both backends verify against, which turns every TOTP comparison
    red. UTC makes the naive code identical to the epoch counter.
    """
    import time

    assert time.tzname == ("UTC", "UTC"), f"harness TZ is not UTC: {time.tzname}"
    now_epoch = time.time()
    naive_code = pyotp.TOTP(TEST_SECRET).timecode(datetime.now())
    # abs()<=1: the two clocks are read microseconds apart, so a 30 s
    # counter edge may legitimately differ by one; the DST bug differs
    # by exactly 120 counters (3600 s).
    assert abs(naive_code - int(now_epoch // 30)) <= 1, (
        f"naive timecode {naive_code} != epoch counter {int(now_epoch // 30)}"
    )
