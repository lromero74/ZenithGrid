"""Regression: HMAC ticker price contract for GET /api/ticker/{product_id}.

Certification evidence for the PYTHON_ONLY verdict on the live market-data
routes (parity/ledger.py): the live route serves the HMAC **last-trade**
``price`` field via the authenticated (non-/market) ticker endpoint — NOT
the public mid-price. A Rust port serving ``ticker_mid_price`` would silently
diverge, and parity blocks network so green would prove nothing live.

All HTTP is mocked; no network. Pins, against
``CoinbaseClient._hmac_current_price``:
- USD-equivalent stable pairs resolve to 1.0 without any HTTP.
- last-trade ``price`` wins even when best_bid/best_ask imply another mid.
- zero / negative / missing price raises ValueError (refuse-zero guard).
- the authenticated endpoint path (no ``/market`` segment) is used.
"""

import pytest
from unittest.mock import AsyncMock

from app.exchange_clients.coinbase_unified_client import CoinbaseClient


def hmac_client(**kw):
    return CoinbaseClient(api_key="k", api_secret="s", **kw)


@pytest.mark.asyncio
async def test_stable_pair_shortcut_skips_http():
    client = hmac_client()
    client._request = AsyncMock()
    assert await client._hmac_current_price("USDC-USD") == 1.0
    client._request.assert_not_called()


@pytest.mark.asyncio
async def test_last_trade_price_wins_over_mid():
    """price=101.5 with bid/ask implying mid 101.0 must return 101.5."""
    client = hmac_client()
    client._request = AsyncMock(
        return_value={"price": "101.5", "best_bid": "100", "best_ask": "102"}
    )
    assert await client._hmac_current_price("ETH-BTC") == 101.5


@pytest.mark.asyncio
async def test_authenticated_ticker_endpoint_path():
    client = hmac_client()
    client._request = AsyncMock(return_value={"price": "50"})
    await client._hmac_current_price("ETH-BTC")
    client._request.assert_called_once_with(
        "GET", "/api/v3/brokerage/products/ETH-BTC/ticker"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{"price": "0"}, {"price": "-5"}, {}])
async def test_refuse_zero_negative_missing_price(bad):
    client = hmac_client()
    client._request = AsyncMock(return_value=bad)
    with pytest.raises(ValueError):
        await client._hmac_current_price("ETH-BTC")


@pytest.mark.asyncio
async def test_get_current_price_dispatches_hmac_for_hmac_client():
    client = hmac_client()
    assert client.auth_type == "hmac"
    client._request = AsyncMock(return_value={"price": "7"})
    assert await client.get_current_price("BTC-USD") == 7.0
