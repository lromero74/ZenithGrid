"""Parity: auth batch (auth_core/email_verify/password/preferences routers)
plus the sessions router. Differential Python-vs-Rust on status, body, and
resulting rows — including the no-write expiries (GET /sessions/active must
leave rows untouched while POST /terminate-others persists them).

Rate-limit budgets (all keyed per stash, never tripped — a 429 carries
wall-clock-derived retry text both sides could never agree on):
login failures 2 (limit 5/15min), signup 3 (3/hr), forgot 2 (3/hr),
refresh ~10 (60/hr), change-pw 3 (5/15min), reset/verify-email 4 each
(10/15min), resend 1, disposable-jail 1.
"""

from __future__ import annotations

import time

import pytest

import pgcluster
import seed
from conftest import RUN_DB
from harness import Result

LOGIN = "POST /api/auth/login"
REFRESH = "POST /api/auth/refresh"
CHANGE_PW = "POST /api/auth/change-password"
REGISTER = "POST /api/auth/register"
LOGOUT = "POST /api/auth/logout"
DISPOSABLE = "GET /api/auth/disposable-domains"
SIGNUP = "POST /api/auth/signup"
FORGOT = "POST /api/auth/forgot-password"
RESET = "POST /api/auth/reset-password"
VERIFY_EMAIL = "POST /api/auth/verify-email"
RESEND = "POST /api/auth/resend-verification"
VERIFY_CODE = "POST /api/auth/verify-email-code"
ACCEPT_TERMS = "POST /api/auth/accept-terms"
LASTSEEN_GET = "GET /api/auth/preferences/last-seen-history"
LASTSEEN_PUT = "PUT /api/auth/preferences/last-seen-history"
SESS_ACTIVE = "GET /api/sessions/active"
SESS_TERM = "POST /api/sessions/terminate"
SESS_TERM_OTHERS = "POST /api/sessions/terminate-others"

USER_TABLES = ["auth.users"]
USER_VOLATILE = ["last_login_at", "terms_accepted_at", "hashed_password",
                 "tokens_valid_after", "updated_at", "email_verified_at"]
UNORDERED = ("permissions", "user.permissions", "groups", "user.groups")

PASSWORD = seed.PASSWORD


def sql(*stmts: str) -> None:
    for s in stmts:
        pgcluster.psql(s, RUN_DB)


def seeded_call(pair, method, path, setup_sql=(), *, token=None, json_body=None,
                headers=None, tables=(), ignore=(),
                unordered=UNORDERED, ignore_columns=()) -> Result:
    """Like ``Pair.call`` but applies scenario SQL after each reset (both sides)."""
    kw: dict = {"headers": dict(headers or {})}
    if token:
        kw["headers"]["Authorization"] = f"Bearer {token}"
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


def refresh_token(user_id: int, **over) -> str:
    now = int(time.time())
    claims = {"sub": str(user_id), "type": "refresh",
              "jti": f"parity-r-{user_id}-{now}", "iat": now, "exp": now + 3600}
    claims.update(over)
    return seed.raw_token({k: v for k, v in claims.items() if v is not None})


def email_token_row(token="link-1", code=None, kind="email_verify", used=False,
                    expired=False, user_id=seed.USER_ID) -> str:
    exp = "2020-01-01 00:00:00" if expired else "2099-01-01 00:00:00"
    used_at = "'2026-09-02 00:00:00'" if used else "NULL"
    code = f"'{code}'" if code else "NULL"
    return (
        "INSERT INTO auth.email_verification_tokens "
        "(user_id, token, verification_code, token_type, created_at, expires_at, used_at) VALUES "
        f"({user_id}, '{token}', {code}, '{kind}', '2026-09-01 12:00:00', '{exp}', {used_at})"
    )


# -- login -------------------------------------------------------------------

LOGIN_IGNORE = {"access_token", "refresh_token",
                "user.last_login_at", "user.created_at"}


@pytest.mark.covers(LOGIN)
@pytest.mark.parametrize("email", ["user@parity.test", "admin@parity.test"])
def test_login_success(pair, email):
    pair.call("POST", "/api/auth/login",
              json_body={"email": email, "password": PASSWORD},
              tables=USER_TABLES, ignore=LOGIN_IGNORE, unordered=UNORDERED,
              ignore_columns=["auth.users.last_login_at",
                              "auth.users.updated_at"]).assert_same()


@pytest.mark.covers(LOGIN)
@pytest.mark.parametrize("body", [
    {"email": "user@parity.test", "password": "Wrongpass1"},  # bad password
    {"email": "nobody@parity.test", "password": "Whatever1"},  # unknown user
    {"email": "inactive@parity.test", "password": PASSWORD},  # disabled
])
def test_login_refusals(pair, body):
    pair.call("POST", "/api/auth/login", json_body=body).assert_same()


@pytest.mark.covers(LOGIN)
@pytest.mark.parametrize("body", [
    {},
    {"email": "", "password": ""},
    {"email": 5, "password": "x"},
    {"email": "user@parity.test"},
    {"email": "user@parity.test", "password": "x", "device_trust_token": 5},
])
def test_login_validation(pair, body):
    pair.call("POST", "/api/auth/login", json_body=body).assert_same()


@pytest.mark.covers(LOGIN)
def test_login_requires_body(pair):
    pair.call("POST", "/api/auth/login", json_body=None).assert_same()


@pytest.mark.covers(LOGIN)
def test_login_mfa_challenge(pair):
    seeded_call(pair, "POST", "/api/auth/login",
                (f"UPDATE auth.users SET mfa_enabled = true WHERE id = {seed.USER_ID}",),
                json_body={"email": "user@parity.test", "password": PASSWORD},
                ignore={"mfa_token"})


# -- refresh -----------------------------------------------------------------

REFRESH_IGNORE = {"access_token", "refresh_token"}


@pytest.mark.covers(REFRESH)
def test_refresh_success(pair):
    pair.call("POST", "/api/auth/refresh",
              json_body={"refresh_token": refresh_token(seed.USER_ID)},
              ignore=REFRESH_IGNORE, unordered=UNORDERED).assert_same()


@pytest.mark.covers(REFRESH)
def test_refresh_with_session(pair):
    tok = seed.raw_token({"sub": str(seed.USER_ID), "type": "refresh",
                          "jti": "parity-sess-r", "iat": int(time.time()),
                          "exp": int(time.time()) + 3600, "sid": seed.SESSION_OK})
    pair.call("POST", "/api/auth/refresh", json_body={"refresh_token": tok},
              ignore=REFRESH_IGNORE, unordered=UNORDERED).assert_same()


@pytest.mark.covers(REFRESH)
@pytest.mark.parametrize("tok", [
    "not-a-jwt",
    "expired",
    "access",
    "revoked",
    "inactive",
    "unknown",
    "bulk",
    "dead-sid",
    "ended-sid",
])
def test_refresh_refusals(pair, tok):
    now = int(time.time())
    tokens = {
        "not-a-jwt": "not-a-jwt",
        "expired": seed.raw_token({"sub": str(seed.USER_ID), "type": "refresh",
                                   "iat": now - 7200, "exp": now - 3600}),
        "access": seed.token(seed.USER_ID),
        "revoked": seed.raw_token({"sub": str(seed.USER_ID), "type": "refresh",
                                   "jti": seed.REVOKED_JTI, "iat": now, "exp": now + 600}),
        "inactive": refresh_token(seed.INACTIVE_ID),
        "unknown": refresh_token(999),
        "bulk": refresh_token(seed.BULK_REVOKED_ID),
        "dead-sid": seed.raw_token({"sub": str(seed.USER_ID), "type": "refresh",
                                    "iat": now, "exp": now + 600, "sid": "no-such-session"}),
        "ended-sid": seed.raw_token({"sub": str(seed.USER_ID), "type": "refresh",
                                     "iat": now, "exp": now + 600,
                                     "sid": seed.SESSION_ENDED}),
    }
    pair.call("POST", "/api/auth/refresh",
              json_body={"refresh_token": tokens[tok]}).assert_same()


@pytest.mark.covers(REFRESH)
@pytest.mark.parametrize("body", [{}, {"refresh_token": ""}, {"refresh_token": None},
                                  {"refresh_token": 5}])
def test_refresh_validation(pair, body):
    pair.call("POST", "/api/auth/refresh", json_body=body).assert_same()


# -- change-password -----------------------------------------------------------

@pytest.mark.covers(CHANGE_PW)
def test_change_password_success(pair):
    pair.call("POST", "/api/auth/change-password", token=seed.token(seed.USER_ID),
              json_body={"current_password": PASSWORD, "new_password": "Newpassw0rd!"},
              tables=USER_TABLES,
              ignore_columns=["auth.users.hashed_password", "auth.users.tokens_valid_after",
                              "auth.users.updated_at"]).assert_same()


@pytest.mark.covers(CHANGE_PW)
def test_change_password_wrong_current(pair):
    pair.call("POST", "/api/auth/change-password", token=seed.token(seed.USER_ID),
              json_body={"current_password": "Wrongpass1", "new_password": "Newpassw0rd!"})


@pytest.mark.covers(CHANGE_PW)
def test_change_password_demo_refused(pair):
    seeded_call(pair, "POST", "/api/auth/change-password",
                (f"UPDATE auth.users SET email = 'demo' WHERE id = {seed.USER_ID}",),
                token=seed.token(seed.USER_ID),
                json_body={"current_password": PASSWORD, "new_password": "Newpassw0rd!"})


@pytest.mark.covers(CHANGE_PW)
@pytest.mark.parametrize("body", [
    {},
    {"current_password": "", "new_password": "Newpassw0rd!"},
    {"current_password": PASSWORD, "new_password": "weak"},
    {"current_password": PASSWORD, "new_password": "alllowercase1"},
    {"current_password": PASSWORD, "new_password": "ALLUPPERCASE1"},
    {"current_password": PASSWORD, "new_password": "NoDigitsHere"},
])
def test_change_password_validation(pair, body):
    pair.call("POST", "/api/auth/change-password", token=seed.token(seed.USER_ID),
              json_body=body).assert_same()


@pytest.mark.covers(CHANGE_PW)
def test_change_password_requires_auth(pair):
    pair.call("POST", "/api/auth/change-password",
              json_body={"current_password": PASSWORD,
                         "new_password": "Newpassw0rd!"}).assert_same()


# -- register ------------------------------------------------------------------

REG_TABLES = ["auth.users", "trading.accounts", "auth.user_groups"]
REG_IGNORE = {"user.created_at", "user.email_verified_at"}
REG_VOLATILE = ["auth.users.created_at", "auth.users.updated_at",
                "auth.users.hashed_password", "auth.users.email_verified_at",
                "trading.accounts.created_at", "trading.accounts.updated_at"]


@pytest.mark.covers(REGISTER)
def test_register_success(pair):
    pair.call("POST", "/api/auth/register", token=seed.token(seed.ADMIN_ID),
              json_body={"email": "newbie@parity.test", "password": "Newpassw0rd!",
                         "display_name": "Newbie"},
              tables=REG_TABLES, ignore=REG_IGNORE, unordered=UNORDERED,
              ignore_columns=REG_VOLATILE).assert_same()


@pytest.mark.covers(REGISTER)
def test_register_duplicate(pair):
    pair.call("POST", "/api/auth/register", token=seed.token(seed.ADMIN_ID),
              json_body={"email": "user@parity.test",
                         "password": "Newpassw0rd!"}).assert_same()


@pytest.mark.covers(REGISTER)
def test_register_forbidden(pair):
    pair.call("POST", "/api/auth/register", token=seed.token(seed.OTHER_ID),
              json_body={"email": "newbie@parity.test",
                         "password": "Newpassw0rd!"}).assert_same()


@pytest.mark.covers(REGISTER)
def test_register_requires_auth(pair):
    pair.call("POST", "/api/auth/register",
              json_body={"email": "newbie@parity.test",
                         "password": "Newpassw0rd!"}).assert_same()


@pytest.mark.covers(REGISTER)
@pytest.mark.parametrize("body", [
    {},
    {"email": "not-an-email", "password": "Newpassw0rd!"},
    {"email": "newbie@parity.test", "password": "weak"},
])
def test_register_validation(pair, body):
    pair.call("POST", "/api/auth/register", token=seed.token(seed.ADMIN_ID),
              json_body=body).assert_same()


# -- logout --------------------------------------------------------------------

@pytest.mark.covers(LOGOUT)
def test_logout_with_session(pair):
    tok = seed.token(seed.USER_ID, session_id=seed.SESSION_OK)
    pair.call("POST", "/api/auth/logout", token=tok,
              tables=["auth.revoked_tokens", "auth.active_sessions"],
              ignore_columns=["auth.revoked_tokens.revoked_at",
                              "auth.active_sessions.ended_at"]).assert_same()


@pytest.mark.covers(LOGOUT)
def test_logout_no_session(pair):
    pair.call("POST", "/api/auth/logout", token=seed.token(seed.USER_ID),
              tables=["auth.revoked_tokens", "auth.active_sessions"],
              ignore_columns=["auth.revoked_tokens.revoked_at",
                              "auth.active_sessions.ended_at"]).assert_same()


@pytest.mark.covers(LOGOUT)
def test_logout_lowercase_scheme_keeps_rows(pair):
    # The auth extractor accepts any bearer casing, but the handler only
    # revokes on the exact "Bearer " prefix: same message, no writes.
    tok = seed.token(seed.USER_ID, session_id=seed.SESSION_OK)
    pair.call("POST", "/api/auth/logout",
              headers={"Authorization": f"bearer {tok}"},
              tables=["auth.revoked_tokens", "auth.active_sessions"]).assert_same()


@pytest.mark.covers(LOGOUT)
def test_logout_requires_auth(pair):
    pair.call("POST", "/api/auth/logout").assert_same()


# -- disposable-domains --------------------------------------------------------

@pytest.mark.covers(DISPOSABLE)
def test_disposable_domains(pair):
    pair.call("GET", "/api/auth/disposable-domains").assert_same()


# -- signup --------------------------------------------------------------------

SIGNUP_IGNORE = {"access_token", "refresh_token", "user.created_at",
                 "user.last_login_at"}
SIGNUP_VOLATILE = ["auth.users.created_at", "auth.users.updated_at",
                   "auth.users.hashed_password", "auth.users.last_login_at",
                   "trading.accounts.created_at", "trading.accounts.updated_at",
                   "auth.email_verification_tokens.token",
                   "auth.email_verification_tokens.verification_code",
                   "auth.email_verification_tokens.created_at",
                   "auth.email_verification_tokens.expires_at"]


@pytest.mark.covers(SIGNUP)
def test_signup_success(pair):
    pair.call("POST", "/api/auth/signup",
              json_body={"email": "fresh@parity.test", "password": "Freshpass1!"},
              tables=[*REG_TABLES, "auth.email_verification_tokens"],
              ignore=SIGNUP_IGNORE, unordered=UNORDERED,
              ignore_columns=SIGNUP_VOLATILE).assert_same()


@pytest.mark.covers(SIGNUP)
def test_signup_duplicate(pair):
    pair.call("POST", "/api/auth/signup",
              json_body={"email": "user@parity.test",
                         "password": "Freshpass1!"}).assert_same()


@pytest.mark.covers(SIGNUP)
def test_signup_disposable_first_offence(pair):
    # First throwaway-domain signup still succeeds (strike recorded).
    pair.call("POST", "/api/auth/signup",
              json_body={"email": "someone@mailinator.com", "password": "Freshpass1!"},
              tables=[*REG_TABLES, "auth.email_verification_tokens"],
              ignore=SIGNUP_IGNORE, unordered=UNORDERED,
              ignore_columns=SIGNUP_VOLATILE).assert_same()


@pytest.mark.covers(SIGNUP)
@pytest.mark.parametrize("body", [
    {},
    {"email": "not-an-email", "password": "Freshpass1!"},
    {"email": "fresh@parity.test", "password": "short"},
    {"email": "fresh@parity.test", "password": "alllowercase1"},
])
def test_signup_validation(pair, body):
    pair.call("POST", "/api/auth/signup", json_body=body).assert_same()


# -- forgot-password -------------------------------------------------------------

@pytest.mark.covers(FORGOT)
def test_forgot_password_known(pair):
    pair.call("POST", "/api/auth/forgot-password",
              json_body={"email": "user@parity.test"},
              tables=["auth.email_verification_tokens"],
              ignore_columns=["auth.email_verification_tokens.token",
                              "auth.email_verification_tokens.created_at",
                              "auth.email_verification_tokens.expires_at"]).assert_same()


@pytest.mark.covers(FORGOT)
def test_forgot_password_unknown(pair):
    # Same message, no rows: the endpoint never leaks email existence.
    pair.call("POST", "/api/auth/forgot-password",
              json_body={"email": "ghost@parity.test"},
              tables=["auth.email_verification_tokens"]).assert_same()


@pytest.mark.covers(FORGOT)
@pytest.mark.parametrize("body", [{}, {"email": "not-an-email"}])
def test_forgot_password_validation(pair, body):
    pair.call("POST", "/api/auth/forgot-password", json_body=body).assert_same()


# -- reset-password --------------------------------------------------------------

@pytest.mark.covers(RESET)
def test_reset_password_success(pair):
    seeded_call(pair, "POST", "/api/auth/reset-password",
                (email_token_row(token="reset-valid-1", kind="password_reset"),),
                json_body={"token": "reset-valid-1", "new_password": "Resetpass1!"},
                tables=["auth.users", "auth.email_verification_tokens"],
                ignore_columns=["auth.users.hashed_password", "auth.users.updated_at",
                                "auth.users.tokens_valid_after",
                                "auth.email_verification_tokens.used_at"]).assert_same()


@pytest.mark.covers(RESET)
@pytest.mark.parametrize("token,setup", [
    ("no-such-token", ()),
    ("reset-used-1", (email_token_row(token="reset-used-1", kind="password_reset",
                                      used=True),)),
    ("reset-expired-1", (email_token_row(token="reset-expired-1", kind="password_reset",
                                         expired=True),)),
])
def test_reset_password_refusals(pair, token, setup):
    seeded_call(pair, "POST", "/api/auth/reset-password", setup,
                json_body={"token": token, "new_password": "Resetpass1!"})


@pytest.mark.covers(RESET)
@pytest.mark.parametrize("body", [
    {},
    {"token": "", "new_password": "Resetpass1!"},
    {"token": "reset-valid-1", "new_password": "weak"},
])
def test_reset_password_validation(pair, body):
    pair.call("POST", "/api/auth/reset-password", json_body=body).assert_same()


# -- verify-email ------------------------------------------------------------------

@pytest.mark.covers(VERIFY_EMAIL)
def test_verify_email_success(pair):
    seeded_call(pair, "POST", "/api/auth/verify-email",
                (email_token_row(token="verify-valid-1", code="111111"),),
                json_body={"token": "verify-valid-1"},
                tables=["auth.users", "auth.email_verification_tokens"],
                unordered=UNORDERED,
                ignore={"email_verified_at"},
                ignore_columns=["auth.users.email_verified_at", "auth.users.updated_at",
                                "auth.email_verification_tokens.used_at"]).assert_same()


@pytest.mark.covers(VERIFY_EMAIL)
@pytest.mark.parametrize("token,setup", [
    ("no-such-token", ()),
    ("verify-used-1", (email_token_row(token="verify-used-1", used=True),)),
    ("verify-expired-1", (email_token_row(token="verify-expired-1", expired=True),)),
])
def test_verify_email_refusals(pair, token, setup):
    seeded_call(pair, "POST", "/api/auth/verify-email", setup,
                json_body={"token": token})


@pytest.mark.covers(VERIFY_EMAIL)
@pytest.mark.parametrize("body", [{}, {"token": ""}])
def test_verify_email_validation(pair, body):
    pair.call("POST", "/api/auth/verify-email", json_body=body).assert_same()


# -- resend-verification -------------------------------------------------------------

@pytest.mark.covers(RESEND)
def test_resend_verification_success(pair):
    seeded_call(pair, "POST", "/api/auth/resend-verification",
                (f"UPDATE auth.users SET email_verified = false WHERE id = {seed.USER_ID}",),
                token=seed.token(seed.USER_ID),
                tables=["auth.email_verification_tokens"],
                ignore_columns=["auth.email_verification_tokens.token",
                                "auth.email_verification_tokens.verification_code",
                                "auth.email_verification_tokens.created_at",
                                "auth.email_verification_tokens.expires_at"]).assert_same()


@pytest.mark.covers(RESEND)
def test_resend_verification_already_verified(pair):
    pair.call("POST", "/api/auth/resend-verification",
              token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers(RESEND)
def test_resend_verification_requires_auth(pair):
    pair.call("POST", "/api/auth/resend-verification").assert_same()


# -- verify-email-code ---------------------------------------------------------------

@pytest.mark.covers(VERIFY_CODE)
def test_verify_email_code_success(pair):
    seeded_call(pair, "POST", "/api/auth/verify-email-code",
                (f"UPDATE auth.users SET email_verified = false WHERE id = {seed.USER_ID}",
                 email_token_row(token="code-valid-1", code="123456"),),
                token=seed.token(seed.USER_ID),
                json_body={"code": "123456"},
                tables=["auth.users", "auth.email_verification_tokens"],
                unordered=UNORDERED,
                ignore={"email_verified_at"},
                ignore_columns=["auth.users.email_verified_at", "auth.users.updated_at",
                                "auth.email_verification_tokens.used_at"]).assert_same()


@pytest.mark.covers(VERIFY_CODE)
def test_verify_email_code_already_verified(pair):
    pair.call("POST", "/api/auth/verify-email-code", token=seed.token(seed.USER_ID),
              json_body={"code": "123456"}).assert_same()


@pytest.mark.covers(VERIFY_CODE)
@pytest.mark.parametrize("code,setup", [
    ("000000", (f"UPDATE auth.users SET email_verified = false WHERE id = {seed.USER_ID}",
                email_token_row(token="code-wrong-1", code="123456"),)),
    ("123456", (f"UPDATE auth.users SET email_verified = false WHERE id = {seed.USER_ID}",
                email_token_row(token="code-exp-1", code="123456", expired=True),)),
])
def test_verify_email_code_refusals(pair, code, setup):
    seeded_call(pair, "POST", "/api/auth/verify-email-code", setup,
                token=seed.token(seed.USER_ID), json_body={"code": code})


@pytest.mark.covers(VERIFY_CODE)
@pytest.mark.parametrize("body", [
    {},
    {"code": "abc"},
    {"code": "12345"},
    {"code": "1234567"},
    {"code": 123456},
])
def test_verify_email_code_validation(pair, body):
    pair.call("POST", "/api/auth/verify-email-code", token=seed.token(seed.USER_ID),
              json_body=body).assert_same()


@pytest.mark.covers(VERIFY_CODE)
def test_verify_email_code_requires_auth(pair):
    pair.call("POST", "/api/auth/verify-email-code",
              json_body={"code": "123456"}).assert_same()


# -- accept-terms ----------------------------------------------------------------------

@pytest.mark.covers(ACCEPT_TERMS)
def test_accept_terms(pair):
    pair.call("POST", "/api/auth/accept-terms", token=seed.token(seed.USER_ID),
              tables=USER_TABLES, ignore={"terms_accepted_at"}, unordered=UNORDERED,
              ignore_columns=["auth.users.terms_accepted_at",
                              "auth.users.updated_at"]).assert_same()


@pytest.mark.covers(ACCEPT_TERMS)
def test_accept_terms_requires_auth(pair):
    pair.call("POST", "/api/auth/accept-terms").assert_same()


# -- last-seen-history -------------------------------------------------------------------

@pytest.mark.covers(LASTSEEN_GET)
def test_last_seen_history_get(pair):
    pair.call("GET", "/api/auth/preferences/last-seen-history",
              token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers(LASTSEEN_GET)
def test_last_seen_history_get_requires_auth(pair):
    pair.call("GET", "/api/auth/preferences/last-seen-history").assert_same()


@pytest.mark.covers(LASTSEEN_PUT)
@pytest.mark.parametrize("body,expected", [
    ({"count": 3, "failed_count": 2}, {"last_seen_history_count": 3,
                                       "last_seen_failed_count": 2}),
    ({"count": 5}, {"last_seen_history_count": 5, "last_seen_failed_count": 0}),
    ({}, {"last_seen_history_count": 7, "last_seen_failed_count": 0}),
    ({"count": None, "failed_count": None},
     {"last_seen_history_count": 7, "last_seen_failed_count": 0}),
])
def test_last_seen_history_put(pair, body, expected):
    r = pair.call("PUT", "/api/auth/preferences/last-seen-history",
                  token=seed.token(seed.USER_ID), json_body=body,
                  tables=USER_TABLES,
                  ignore_columns=["auth.users.updated_at"]).assert_same()
    assert r.py.json == expected


@pytest.mark.covers(LASTSEEN_PUT)
@pytest.mark.parametrize("body", [
    {"count": -1},
    {"failed_count": -2},
    {"count": "x"},
    {"count": 5.5},
    {"count": [1]},
])
def test_last_seen_history_put_validation(pair, body):
    pair.call("PUT", "/api/auth/preferences/last-seen-history",
              token=seed.token(seed.USER_ID), json_body=body).assert_same()


@pytest.mark.covers(LASTSEEN_PUT)
def test_last_seen_history_put_requires_auth(pair):
    pair.call("PUT", "/api/auth/preferences/last-seen-history",
              json_body={"count": 1}).assert_same()


# -- sessions ----------------------------------------------------------------------------

SESS_TABLES = ["auth.active_sessions"]


@pytest.mark.covers(SESS_ACTIVE)
def test_sessions_active_own_excluded(pair):
    # USER_ID holds OK (own, excluded), EXPIRED (filtered), ENDED (inactive):
    # an sid-less token sees just SESSION_OK, and the rows are untouched.
    r = pair.call("GET", "/api/sessions/active", token=seed.token(seed.USER_ID),
                  tables=SESS_TABLES).assert_same()
    assert [s["session_id"] for s in r.py.json] == [seed.SESSION_OK]


@pytest.mark.covers(SESS_ACTIVE)
def test_sessions_active_ordering(pair):
    # OTHER_ID holds two sessions with distinct created_at: newest first.
    # This proves the ORDER BY (Python and Rust agree on the sequence).
    r = pair.call("GET", "/api/sessions/active", token=seed.token(seed.OTHER_ID),
                  tables=SESS_TABLES).assert_same()
    assert [s["session_id"] for s in r.py.json] == [
        "00000000-0000-4000-8000-000000000011",
        "00000000-0000-4000-8000-000000000010",
    ]


@pytest.mark.covers(SESS_ACTIVE)
def test_sessions_active_excludes_caller(pair):
    tok = seed.token(seed.OTHER_ID,
                     session_id="00000000-0000-4000-8000-000000000011")
    r = pair.call("GET", "/api/sessions/active", token=tok,
                  tables=SESS_TABLES).assert_same()
    assert [s["session_id"] for s in r.py.json] == [
        "00000000-0000-4000-8000-000000000010",
    ]


@pytest.mark.covers(SESS_ACTIVE)
def test_sessions_active_requires_auth(pair):
    pair.call("GET", "/api/sessions/active").assert_same()


@pytest.mark.covers(SESS_TERM)
def test_terminate_session(pair):
    tok = seed.token(seed.OTHER_ID,
                     session_id="00000000-0000-4000-8000-000000000011")
    r = pair.call("POST", "/api/sessions/terminate", token=tok,
                  json_body={"session_ids": ["00000000-0000-4000-8000-000000000010"]},
                  tables=SESS_TABLES,
                  ignore_columns=["auth.active_sessions.ended_at"]).assert_same()
    assert r.py.json == {"terminated": 1}


@pytest.mark.covers(SESS_TERM)
@pytest.mark.parametrize("sids", [
    ["00000000-0000-4000-8000-000000000011"],  # own session: skipped
    (["no-such-session"]),  # missing: skipped
    ([seed.SESSION_OK]),  # another user's session: skipped
    (["00000000-0000-4000-8000-000000000011", "no-such-session",
      "00000000-0000-4000-8000-000000000010"]),  # mixed: only 010 ends
])
def test_terminate_skips(pair, sids):
    tok = seed.token(seed.OTHER_ID,
                     session_id="00000000-0000-4000-8000-000000000011")
    expected = 1 if "00000000-0000-4000-8000-000000000010" in sids else 0
    r = pair.call("POST", "/api/sessions/terminate", token=tok,
                  json_body={"session_ids": sids},
                  tables=SESS_TABLES,
                  ignore_columns=["auth.active_sessions.ended_at"]).assert_same()
    assert r.py.json == {"terminated": expected}


@pytest.mark.covers(SESS_TERM)
@pytest.mark.parametrize("body", [
    {},
    {"session_ids": "x"},
    {"session_ids": [1]},
    {"session_ids": None},
])
def test_terminate_validation(pair, body):
    pair.call("POST", "/api/sessions/terminate", token=seed.token(seed.OTHER_ID),
              json_body=body).assert_same()


@pytest.mark.covers(SESS_TERM)
def test_terminate_requires_auth(pair):
    pair.call("POST", "/api/sessions/terminate",
              json_body={"session_ids": []}).assert_same()


@pytest.mark.covers(SESS_TERM_OTHERS)
def test_terminate_others(pair):
    tok = seed.token(seed.OTHER_ID,
                     session_id="00000000-0000-4000-8000-000000000011")
    r = pair.call("POST", "/api/sessions/terminate-others", token=tok,
                  tables=SESS_TABLES,
                  ignore_columns=["auth.active_sessions.ended_at"]).assert_same()
    assert r.py.json == {"terminated": 1}


@pytest.mark.covers(SESS_TERM_OTHERS)
def test_terminate_others_persists_expiry(pair):
    # USER_ID (sid-less): SESSION_OK ends now; SESSION_EXPIRED keeps
    # ended_at = its expiry (the flush-then-commit path), ENDED untouched.
    r = pair.call("POST", "/api/sessions/terminate-others",
                  token=seed.token(seed.USER_ID),
                  tables=SESS_TABLES,
                  ignore_columns=["auth.active_sessions.ended_at"]).assert_same()
    assert r.py.json == {"terminated": 1}


@pytest.mark.covers(SESS_TERM_OTHERS)
def test_terminate_others_requires_auth(pair):
    pair.call("POST", "/api/sessions/terminate-others").assert_same()
