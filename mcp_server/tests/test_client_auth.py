"""Authentication: access token, login, refresh, one retry on 401, MFA limit, no secret leakage."""

from __future__ import annotations

import json
import logging

import pytest

from conftest import Resp
from zenithgrid_mcp import routes
from zenithgrid_mcp.errors import SafeToolError

LOGIN_OK = {
    "access_token": "access-1",
    "refresh_token": "refresh-1",
    "token_type": "bearer",
    "expires_in": 1800,
    "user": {"id": 42, "email": "louis@example.test"},
    "mfa_required": False,
}


def auth_of(request) -> str | None:
    return request.headers.get("authorization")


class TestAccessToken:
    async def test_token_is_sent_as_bearer_and_no_login_happens(self, client, fake):
        fake.on("GET", "/api/accounts", Resp(json=[{"id": 1}]))
        assert await client.get(routes.ACCOUNTS) == [{"id": 1}]
        assert auth_of(fake.calls("GET", "/api/accounts")[0]) == "Bearer tok-access-AAAA"
        assert fake.calls("POST") == []

    async def test_user_key_comes_from_me_once(self, client, fake):
        assert await client.user_key() == "7"
        assert await client.user_key() == "7"
        assert len(fake.calls("GET", "/api/auth/me")) == 1

    async def test_user_key_falls_back_to_a_token_hash_never_the_token(self, client_factory, fake):
        fake.on("GET", "/api/auth/me", Resp(json={"email": "no-id@example.test"}))
        key = await client_factory().user_key()
        assert "tok-access-AAAA" not in key and key.startswith("token:")


class TestLogin:
    async def test_email_password_logs_in_once_and_reuses_the_token(self, client_factory, fake):
        fake.on("POST", "/api/auth/login", Resp(json=LOGIN_OK))
        fake.on("GET", "/api/accounts", Resp(json=[]))
        client = client_factory(access_token=None, email="louis@example.test", password="pw-1")
        await client.get(routes.ACCOUNTS)
        await client.get(routes.ACCOUNTS)
        logins = fake.calls("POST", "/api/auth/login")
        assert len(logins) == 1
        assert json.loads(logins[0].content) == {"email": "louis@example.test", "password": "pw-1"}
        assert [auth_of(r) for r in fake.calls("GET", "/api/accounts")] == ["Bearer access-1"] * 2

    async def test_login_response_gives_the_user_key_without_calling_me(self, client_factory, fake):
        fake.on("POST", "/api/auth/login", Resp(json=LOGIN_OK))
        client = client_factory(access_token=None, email="louis@example.test", password="pw-1")
        assert await client.user_key() == "42"
        assert fake.calls("GET", "/api/auth/me") == []

    async def test_device_trust_token_is_sent_when_configured(self, client_factory, fake):
        fake.on("POST", "/api/auth/login", Resp(json=LOGIN_OK))
        fake.on("GET", "/api/accounts", Resp(json=[]))
        client = client_factory(
            access_token=None, email="a@b.test", password="pw", device_trust_token="device-trust-XYZ"
        )
        await client.get(routes.ACCOUNTS)
        body = json.loads(fake.calls("POST", "/api/auth/login")[0].content)
        assert body["device_trust_token"] == "device-trust-XYZ"

    async def test_wrong_password_gives_a_clear_safe_error(self, client_factory, fake):
        fake.on("POST", "/api/auth/login", Resp(status=401, json={"detail": "Invalid email or password"}))
        client = client_factory(access_token=None, email="a@b.test", password="hunter2-secret")
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert err.value.code == "login_failed"
        assert "hunter2-secret" not in str(err.value) and "a@b.test" not in str(err.value)

    async def test_account_disabled_login_is_reported(self, client_factory, fake):
        fake.on("POST", "/api/auth/login", Resp(status=403, json={"detail": "User account is disabled"}))
        client = client_factory(access_token=None, email="a@b.test", password="pw")
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert err.value.code == "login_failed"


class TestMfa:
    MFA = {"mfa_required": True, "mfa_token": "mfa-token-SECRET", "mfa_methods": ["totp"]}

    async def test_mfa_account_fails_with_a_clear_message_and_never_asks_for_a_code(self, client_factory, fake):
        fake.on("POST", "/api/auth/login", Resp(json=self.MFA))
        client = client_factory(access_token=None, email="a@b.test", password="pw")
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert err.value.code == "mfa_required"
        message = str(err.value)
        assert "multi-factor" in message.lower()
        assert "API key" in message and "Phase 2" in message
        assert "ZENITHGRID_ACCESS_TOKEN" in message
        assert "mfa-token-SECRET" not in message
        assert fake.calls("POST", "/api/auth/mfa/verify") == []  # never tries to complete MFA itself

    async def test_mfa_challenge_is_not_retried_in_a_loop(self, client_factory, fake):
        fake.on("POST", "/api/auth/login", Resp(json=self.MFA))
        client = client_factory(access_token=None, email="a@b.test", password="pw")
        for _ in range(3):
            with pytest.raises(SafeToolError):
                await client.get(routes.ACCOUNTS)
        # Each attempt may log in again, but never more than once per call.
        assert len(fake.calls("POST", "/api/auth/login")) <= 3


class TestRefreshOnce:
    async def test_401_triggers_a_refresh_then_exactly_one_retry(self, client_factory, fake):
        fake.on("GET", "/api/accounts", Resp(status=401, json={"detail": "expired"}), Resp(json=[{"id": 1}]))
        fake.on(
            "POST",
            "/api/auth/refresh",
            Resp(json={**LOGIN_OK, "access_token": "access-2", "refresh_token": "refresh-2"}),
        )
        client = client_factory(refresh_token="refresh-0")
        assert await client.get(routes.ACCOUNTS) == [{"id": 1}]
        refreshes = fake.calls("POST", "/api/auth/refresh")
        assert len(refreshes) == 1
        assert json.loads(refreshes[0].content) == {"refresh_token": "refresh-0"}
        assert [auth_of(r) for r in fake.calls("GET", "/api/accounts")] == ["Bearer tok-access-AAAA", "Bearer access-2"]

    async def test_new_tokens_are_reused_afterwards(self, client_factory, fake):
        fake.on("GET", "/api/accounts", Resp(status=401), Resp(json=[]), Resp(json=[]))
        fake.on(
            "POST",
            "/api/auth/refresh",
            Resp(json={**LOGIN_OK, "access_token": "access-2", "refresh_token": "refresh-2"}),
        )
        client = client_factory(refresh_token="refresh-0")
        await client.get(routes.ACCOUNTS)
        await client.get(routes.ACCOUNTS)
        assert len(fake.calls("POST", "/api/auth/refresh")) == 1
        assert auth_of(fake.calls("GET", "/api/accounts")[-1]) == "Bearer access-2"

    async def test_a_second_401_after_refresh_is_surfaced_not_looped(self, client_factory, fake):
        fake.on("GET", "/api/accounts", Resp(status=401, json={"detail": "nope"}))
        fake.on("POST", "/api/auth/refresh", Resp(json={**LOGIN_OK, "access_token": "access-2"}))
        client = client_factory(refresh_token="refresh-0")
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert err.value.code == "unauthorized"
        assert len(fake.calls("GET", "/api/accounts")) == 2
        assert len(fake.calls("POST", "/api/auth/refresh")) == 1

    async def test_failed_refresh_falls_back_to_login_once(self, client_factory, fake):
        fake.on("GET", "/api/accounts", Resp(status=401), Resp(json=[]))
        fake.on("POST", "/api/auth/refresh", Resp(status=401, json={"detail": "Refresh token expired"}))
        fake.on("POST", "/api/auth/login", Resp(json=LOGIN_OK))
        client = client_factory(refresh_token="stale", email="a@b.test", password="pw")
        assert await client.get(routes.ACCOUNTS) == []
        assert len(fake.calls("POST", "/api/auth/refresh")) == 1
        assert len(fake.calls("POST", "/api/auth/login")) == 1
        assert auth_of(fake.calls("GET", "/api/accounts")[-1]) == "Bearer access-1"

    async def test_after_a_login_a_401_is_recovered_with_the_refresh_token_the_login_returned(
        self, client_factory, fake
    ):
        fake.on("POST", "/api/auth/login", Resp(json=LOGIN_OK))
        fake.on("POST", "/api/auth/refresh", Resp(json={**LOGIN_OK, "access_token": "access-9"}))
        fake.on("GET", "/api/accounts", Resp(status=401), Resp(json=[{"id": 2}]))
        client = client_factory(access_token=None, email="a@b.test", password="pw")
        assert await client.get(routes.ACCOUNTS) == [{"id": 2}]
        assert len(fake.calls("POST", "/api/auth/login")) == 1
        assert json.loads(fake.calls("POST", "/api/auth/refresh")[0].content) == {"refresh_token": "refresh-1"}
        assert len(fake.calls("GET", "/api/accounts")) == 2

    async def test_login_without_a_refresh_token_relogs_in_on_401(self, client_factory, fake):
        no_refresh = {**LOGIN_OK, "refresh_token": None}
        fake.on("POST", "/api/auth/login", Resp(json=no_refresh), Resp(json={**no_refresh, "access_token": "access-9"}))
        fake.on("GET", "/api/accounts", Resp(status=401), Resp(json=[{"id": 2}]))
        client = client_factory(access_token=None, email="a@b.test", password="pw")
        assert await client.get(routes.ACCOUNTS) == [{"id": 2}]
        assert len(fake.calls("POST", "/api/auth/login")) == 2
        assert fake.calls("POST", "/api/auth/refresh") == []
        assert len(fake.calls("GET", "/api/accounts")) == 2

    async def test_token_only_config_cannot_recover_and_says_how_to_fix_it(self, client, fake):
        fake.on("GET", "/api/accounts", Resp(status=401, json={"detail": "Invalid or expired token"}))
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert err.value.code == "unauthorized"
        assert "ZENITHGRID_REFRESH_TOKEN" in str(err.value) or "ZENITHGRID_EMAIL" in str(err.value)
        assert len(fake.calls("GET", "/api/accounts")) == 1  # nothing to retry with


class TestNoSecretLeakage:
    async def test_secrets_never_reach_logs_or_error_text(self, client_factory, fake, caplog):
        caplog.set_level(logging.DEBUG)
        secrets = ("tok-access-AAAA", "refresh-0", "pw-secret-9", "access-1", "refresh-1", "device-zzz")
        fake.on("POST", "/api/auth/login", Resp(json=LOGIN_OK))
        fake.on(
            "GET",
            "/api/accounts",
            Resp(status=401, json={"detail": "bad token tok-access-AAAA"}),
            Resp(status=500, json={"detail": "boom access-1 refresh-1"}),
        )
        fake.on("POST", "/api/auth/refresh", Resp(status=401, json={"detail": "refresh-0 expired"}))
        client = client_factory(
            refresh_token="refresh-0", email="a@b.test", password="pw-secret-9", device_trust_token="device-zzz"
        )
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        everything = caplog.text + str(err.value) + repr(client)
        for secret in secrets:
            assert secret not in everything, secret
