from unittest.mock import AsyncMock, Mock

import pytest

from app.market_stream.websocket_auth import CoinbaseWebSocketJwtProvider


@pytest.mark.asyncio
async def test_websocket_jwt_provider_mints_from_loaded_credentials():
    credential_loader = AsyncMock(return_value=("organizations/org/apiKeys/key", "private-key"))
    jwt_builder = Mock(return_value="signed-websocket-token")
    provider = CoinbaseWebSocketJwtProvider(
        credential_loader=credential_loader,
        jwt_builder=jwt_builder,
    )

    assert await provider() == "signed-websocket-token"
    jwt_builder.assert_called_once_with("organizations/org/apiKeys/key", "private-key")


@pytest.mark.asyncio
async def test_websocket_jwt_provider_fails_closed_without_real_coinbase_credentials():
    provider = CoinbaseWebSocketJwtProvider(
        credential_loader=AsyncMock(return_value=None),
        jwt_builder=Mock(),
    )

    with pytest.raises(RuntimeError, match="requires an active real Coinbase account credential"):
        await provider()
