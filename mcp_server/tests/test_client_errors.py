"""HTTP failures map to short, safe tool errors that never echo response bodies."""

from __future__ import annotations

import httpx
import pytest

from conftest import Resp
from zenithgrid_mcp import routes
from zenithgrid_mcp.errors import SafeToolError

LEAKY = {
    "detail": "internal: password=hunter2 token=eyJabc.def.ghi api_key=SK-123 Authorization: Bearer tok-access-AAAA"
}


@pytest.mark.parametrize(
    "status, code, phrase",
    [
        (400, "invalid_request", "rejected"),
        (403, "forbidden", "not permitted"),
        (404, "not_found", "not found"),
        (422, "invalid_request", "rejected"),
        (500, "server_error", "server error"),
        (502, "server_error", "server error"),
        (503, "server_error", "server error"),
        (504, "server_error", "server error"),
        (418, "http_error", "HTTP 418"),
    ],
)
async def test_status_codes_map_to_short_safe_errors(client, fake, status, code, phrase):
    fake.on("GET", "/api/accounts", Resp(status=status, json=LEAKY))
    with pytest.raises(SafeToolError) as err:
        await client.get(routes.ACCOUNTS)
    assert err.value.code == code
    text = str(err.value)
    assert phrase in text
    assert len(text) < 400
    for needle in ("hunter2", "eyJabc", "SK-123", "tok-access-AAAA", "Authorization", "internal:"):
        assert needle not in text


async def test_401_on_a_token_only_config_is_reported_as_unauthorized(client, fake):
    fake.on("GET", "/api/accounts", Resp(status=401, json=LEAKY))
    with pytest.raises(SafeToolError) as err:
        await client.get(routes.ACCOUNTS)
    assert err.value.code == "unauthorized"
    assert "hunter2" not in str(err.value)


class TestRateLimiting:
    async def test_429_honours_retry_after_once_then_succeeds(self, client, fake):
        fake.on("GET", "/api/accounts", Resp(status=429, headers={"Retry-After": "2"}), Resp(json=[1]))
        assert await client.get(routes.ACCOUNTS) == [1]
        assert fake.sleeps == [2.0]
        assert len(fake.calls("GET", "/api/accounts")) == 2

    async def test_second_429_is_surfaced_as_rate_limited(self, client, fake):
        fake.on("GET", "/api/accounts", Resp(status=429, headers={"Retry-After": "1"}, json=LEAKY))
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert err.value.code == "rate_limited"
        assert "rate limited" in str(err.value).lower()
        assert len(fake.calls("GET", "/api/accounts")) == 2  # one retry only
        assert "hunter2" not in str(err.value)

    @pytest.mark.parametrize("header, expected", [("3600", 30.0), ("abc", 1.0), (None, 1.0), ("0", 0.0), ("-5", 0.0)])
    async def test_retry_after_is_clamped_and_defaults_safely(self, client, fake, header, expected):
        headers = {"Retry-After": header} if header is not None else None
        fake.on("GET", "/api/accounts", Resp(status=429, headers=headers), Resp(json=[]))
        await client.get(routes.ACCOUNTS)
        assert fake.sleeps == [expected]


class TestTransportFailures:
    @pytest.mark.parametrize(
        "exc", [httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow"), httpx.PoolTimeout("slow")]
    )
    async def test_timeouts(self, client, fake, exc):
        fake.on("GET", "/api/accounts", exc)
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert err.value.code == "timeout"
        assert "timed out" in str(err.value)

    @pytest.mark.parametrize(
        "exc",
        [httpx.ConnectError("dns fail https://u:p@x"), httpx.ReadError("reset"), httpx.RemoteProtocolError("bad")],
    )
    async def test_connection_errors(self, client, fake, exc):
        fake.on("GET", "/api/accounts", exc)
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert err.value.code == "connection"
        assert "u:p" not in str(err.value)

    async def test_non_json_success_body_is_an_error_not_a_crash(self, client, fake):
        fake.on("GET", "/api/accounts", Resp(text="<html>gateway</html>", headers={"content-type": "text/html"}))
        with pytest.raises(SafeToolError) as err:
            await client.get(routes.ACCOUNTS)
        assert err.value.code == "bad_response"

    async def test_oversized_responses_are_refused(self, client_factory, fake):
        fake.on("GET", "/api/accounts", Resp(text='["' + "x" * 200 + '"]'))
        small = client_factory(max_response_bytes=100)
        with pytest.raises(SafeToolError) as err:
            await small.get(routes.ACCOUNTS)
        assert err.value.code == "too_large"
