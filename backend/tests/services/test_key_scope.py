"""Tests for exchange key-scope validation (trade-only gate for live accounts).

A friend connecting a full-access key must be rejected before the account is
usable: withdraw-capable keys are refused for live accounts, invalid keys and
probe failures resolve fail-closed (never "trade_only").
"""

import pytest

import asyncio

from app.coinbase_api.account_balance_api import KEY_PERMISSIONS_ENDPOINT
from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.services import exchange_service
from app.services.exchange_service import validate_key_scope


# Test-only probe credentials — never real keys.
TEST_KEY_NAME = "organizations/test-org/apiKeys/test-key-id"
TEST_PRIVATE_KEY = "-----BEGIN EC PRIVATE KEY-----\nTEST\n-----END EC PRIVATE KEY-----\n"


class FakeClient:
    """Minimal CoinbaseClient stand-in: exposes the public permissions call only."""

    def __init__(self, response=None, exc=None):
        self._response = response
        self._exc = exc
        self.calls = []

    async def get_key_permissions(self):
        self.calls.append("get_key_permissions")
        if self._exc is not None:
            raise self._exc
        return self._response


class TestValidateKeyScope:
    async def test_trade_only_key_passes(self):
        client = FakeClient(response={
            "can_view": True, "can_trade": True, "can_transfer": False,
            "portfolio_uuid": "test-portfolio", "portfolio_type": "DEFAULT",
        })
        assert await validate_key_scope(client) == "trade_only"
        assert client.calls == ["get_key_permissions"]

    async def test_withdraw_capable_key_rejected(self):
        client = FakeClient(response={
            "can_view": True, "can_trade": True, "can_transfer": True,
            "portfolio_uuid": "test-portfolio", "portfolio_type": "DEFAULT",
        })
        assert await validate_key_scope(client) == "withdraw_capable"

    async def test_invalid_key_rejected(self):
        err = Exception("401 Client Error: Unauthorized")
        client = FakeClient(exc=err)
        assert await validate_key_scope(client) == "invalid"

    async def test_probe_failure_fails_closed(self):
        """Network/probe errors must never read as trade-only."""
        client = FakeClient(exc=TimeoutError("connection timed out"))
        assert await validate_key_scope(client) == "invalid"

    @pytest.mark.parametrize("payload", [
        {},
        {"can_view": True, "can_trade": True},  # can_transfer missing
        {"can_transfer": "yes"},  # non-boolean
        {"can_transfer": None},
        ["can_transfer"],
        None,
        {"can_view": True, "can_trade": False, "can_transfer": False},  # view-only
    ])
    async def test_unexpected_shape_fails_closed(self, payload):
        client = FakeClient(response=payload)
        assert await validate_key_scope(client) == "invalid"


class TestProbeTimeout:
    async def test_hanging_probe_fails_closed(self, monkeypatch):
        monkeypatch.setattr(exchange_service, "KEY_SCOPE_PROBE_TIMEOUT_SECONDS", 0.05)

        class HangingClient:
            async def get_key_permissions(self):
                await asyncio.sleep(5)

        assert await validate_key_scope(HangingClient()) == "invalid"


class TestClientKeyPermissions:
    async def test_public_method_gets_permissions_endpoint(self):
        client = CoinbaseClient(key_name=TEST_KEY_NAME, private_key=TEST_PRIVATE_KEY)
        calls = []

        async def fake_request(method, endpoint, params=None, data=None):
            calls.append((method, endpoint))
            return {"can_transfer": False, "can_trade": True}

        client._request = fake_request
        assert await client.get_key_permissions() == {"can_transfer": False, "can_trade": True}
        assert calls == [("GET", KEY_PERMISSIONS_ENDPOINT)]
