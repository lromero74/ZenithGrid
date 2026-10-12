"""Rust-served routes must send the same transactional emails Python does.

Rust-only observation: the Rust server posts to a loopback SES stand-in
(conftest.SesCapture); each captured SendEmail is compared with what the
authoritative Python templates render for the same recipient/token/code (read
back from the database the request just wrote). Never touches AWS.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

import jwt
import pytest

import pgcluster
import seed
from conftest import FRONTEND_URL, JWT_SECRET, RUN_DB, SES_SENDER

from app.services import email_service as es  # noqa: E402


def sql(*stmts):
    out = [pgcluster.psql(s, RUN_DB) for s in stmts]
    return out[-1] if out else ""


def rust(pair, cap, method, path, *, setup=(), token=None, json_body=None, params=None):
    pair.reset()
    cap.reset()
    sql(*setup)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return pair._rs(method, path, headers=headers, json=json_body, params=params)


def expected(fn, *args):
    out = {}

    def fake(to, subject, html, text):
        out.update(to=to, subject=subject, html=html, text=text)
        return True

    with mock.patch.object(es, "_send_email", fake), mock.patch.object(es, "_email_enabled", lambda: True):
        fn(*args)
    return out


def assert_sent(cap, exp):
    assert len(cap.sent) == 1, cap.sent
    got = cap.sent[0]
    assert got["auth"].startswith("AWS4-HMAC-SHA256 Credential=AKIDPARITYFAKE/")
    f = got["form"]
    assert f["Action"] == "SendEmail" and f["Source"] == SES_SENDER
    assert f["Destination.ToAddresses.member.1"] == exp["to"]
    assert f["Message.Subject.Data"] == exp["subject"]
    assert f["Message.Body.Html.Data"] == exp["html"]
    assert f["Message.Body.Text.Data"] == exp["text"]


def token_row(user_id, ttype):
    t, c = sql(
        f"SELECT token || '|' || coalesce(verification_code,'') FROM auth.email_verification_tokens "
        f"WHERE user_id={user_id} AND token_type='{ttype}' AND used_at IS NULL ORDER BY id DESC LIMIT 1"
    ).split("|")
    return t, c


def test_signup_sends_verification(pair, ses_capture):
    r = rust(pair, ses_capture, "POST", "/api/auth/signup",
             json_body={"email": "fresh-mail@gmail.com", "password": "Freshpass1!", "display_name": "Fresh"})
    assert r.status == 201
    uid = sql("SELECT id FROM auth.users WHERE email='fresh-mail@gmail.com'")
    tok, code = token_row(uid, "email_verify")
    assert_sent(ses_capture, expected(es.send_verification_email, "fresh-mail@gmail.com",
                                      f"{FRONTEND_URL}/verify-email?token={tok}", "Fresh", code))


def test_signup_survives_ses_failure(pair, ses_capture):
    pair.reset()
    ses_capture.reset()
    ses_capture.status = 500
    r = pair._rs("POST", "/api/auth/signup", json={"email": "fail-mail@gmail.com", "password": "Freshpass1!"})
    assert r.status == 201  # Python: send failure is logged, request succeeds
    assert len(ses_capture.sent) == 1


def test_forgot_password_sends_reset(pair, ses_capture):
    # @parity.test is rejected by EmailStr, so give the seeded user a real-looking domain.
    r = rust(pair, ses_capture, "POST", "/api/auth/forgot-password",
             setup=(f"UPDATE auth.users SET email='mailuser@gmail.com' WHERE id={seed.USER_ID}",),
             json_body={"email": "mailuser@gmail.com"})
    assert r.status == 200
    tok, _ = token_row(seed.USER_ID, "password_reset")
    assert_sent(ses_capture, expected(es.send_password_reset_email, "mailuser@gmail.com",
                                      f"{FRONTEND_URL}/reset-password?token={tok}", "user"))


def test_forgot_password_unknown_email_sends_nothing(pair, ses_capture):
    r = rust(pair, ses_capture, "POST", "/api/auth/forgot-password", json_body={"email": "ghost-mail@gmail.com"})
    assert r.status == 200
    assert ses_capture.sent == []


def test_resend_verification_sends(pair, ses_capture):
    r = rust(pair, ses_capture, "POST", "/api/auth/resend-verification",
             setup=(f"UPDATE auth.users SET email_verified=false WHERE id={seed.OTHER_ID}",),
             token=seed.token(seed.OTHER_ID, "other@parity.test"))
    assert r.status == 200
    tok, code = token_row(seed.OTHER_ID, "email_verify")
    assert_sent(ses_capture, expected(es.send_verification_email, "other@parity.test",
                                      f"{FRONTEND_URL}/verify-email?token={tok}", "other", code))


def _mfa_jwt(user_id):
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": str(user_id), "type": "mfa", "exp": now + timedelta(minutes=5), "iat": now,
                       "nonce": uuid.uuid4().hex}, JWT_SECRET, algorithm="HS256")


def test_mfa_resend_email_sends(pair, ses_capture):
    r = rust(pair, ses_capture, "POST", "/api/auth/mfa/resend-email", json_body={"mfa_token": _mfa_jwt(seed.USER_ID)})
    assert r.status == 200
    tok, code = token_row(seed.USER_ID, "mfa_email")
    assert_sent(ses_capture, expected(es.send_mfa_verification_email, "user@parity.test", code,
                                      f"{FRONTEND_URL}/mfa-email-verify?token={tok}", "user"))


def test_login_email_mfa_challenge_sends(pair, ses_capture):
    r = rust(pair, ses_capture, "POST", "/api/auth/login",
             setup=(f"UPDATE auth.users SET mfa_email_enabled=true WHERE id={seed.OTHER_ID}",),
             json_body={"email": "other@parity.test", "password": seed.PASSWORD})
    assert r.status == 200 and r.json["mfa_required"] is True
    tok, code = token_row(seed.OTHER_ID, "mfa_email")
    assert_sent(ses_capture, expected(es.send_mfa_verification_email, "other@parity.test", code,
                                      f"{FRONTEND_URL}/mfa-email-verify?token={tok}", "other"))


@pytest.mark.parametrize("role,label", [("shadow", "Observer"), ("manager", "Manager")])
def test_sharing_invite_sends(pair, ses_capture, role, label):
    r = rust(pair, ses_capture, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invite",
             token=seed.token(seed.USER_ID, "user@parity.test"),
             json_body={"email": "newmember@gmail.com", "role": role})
    assert r.status == 201
    tok = sql("SELECT token FROM auth.account_invitations WHERE invited_email='newmember@gmail.com'")
    name, typ = sql(f"SELECT name || '|' || type FROM trading.accounts WHERE id={seed.USER_ACCOUNT}").split("|")
    acct = f"{name} ({'CEX' if typ == 'cex' else 'DEX'})"
    assert_sent(ses_capture, expected(es.send_invitation_email, "newmember@gmail.com",
                                      f"{FRONTEND_URL}/accept-invite?token={tok}", "user", role, acct))
