"""Tests for exchange key-scope validation (trade-only gate for live accounts).

A friend connecting a full-access key must be rejected before the account is
usable: withdraw-capable keys are refused for live accounts, invalid keys and
probe failures resolve fail-closed (never "trade_only").
"""

import pytest

from app.services.exchange_service import (
    COINBASE_KEY_PERMISSIONS_ENDPOINT,
    validate_key_scope,
)


# Test-only probe credentials — never real keys.
TEST_KEY_NAME = "organizations/test-org/apiKeys/test-key-id"
TEST_PRIVATE_KEY = "-----BEGIN EC PRIVATE KEY-----\nTEST\n-----END EC PRIVATE KEY-----\n"


class FakeClient:
    """Minimal CoinbaseClient stand-in: exposes the authenticated _request hook."""

    def __init__(self, response=None, exc=None):
        self._response = response
        self._exc = exc
        self.calls = []

    async def _request(self, method, endpoint, params=None, data=None):
        self.calls.append((method, endpoint))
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
        assert client.calls == [("GET", COINBASE_KEY_PERMISSIONS_ENDPOINT)]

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
