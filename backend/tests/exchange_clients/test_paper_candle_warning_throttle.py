"""Paper candle-fetch warnings are throttled per pair, shared across paper clients.

Regression for the v3.63.42 finding: 'Public API candles fetch failed' logged
unthrottled (~28 lines/min from delisted positions) while the price warning was
already throttled. A delisted pair must warn once per window, not per fetch.
"""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.exchange_clients import paper_trading_client as ptc
from app.exchange_clients.paper_trading_client import PaperTradingClient


def _paper_client():
    account = MagicMock()
    account.id = 7
    account.is_paper_trading = True
    account.paper_balances = None
    return PaperTradingClient(account)


def _candle_warnings(caplog):
    return [
        r for r in caplog.records
        if r.levelno == logging.WARNING and "candles fetch failed" in r.getMessage()
    ]


@pytest.fixture(autouse=True)
def _fresh_throttle_state():
    ptc._WARN_STATE.clear()
    yield
    ptc._WARN_STATE.clear()


@pytest.mark.asyncio
async def test_candle_failures_for_one_pair_warn_once_per_window(caplog):
    client = _paper_client()
    failing = AsyncMock(side_effect=RuntimeError("404 NOT_FOUND"))
    with patch("app.coinbase_api.public_endpoints.get_candles", failing), caplog.at_level(logging.DEBUG):
        for _ in range(5):
            await client.get_candles("OMNI-USD", 0, 60, "ONE_MINUTE")

    assert failing.await_count == 5
    assert len(_candle_warnings(caplog)) == 1


@pytest.mark.asyncio
async def test_candle_warning_is_per_pair(caplog):
    client = _paper_client()
    failing = AsyncMock(side_effect=RuntimeError("404 NOT_FOUND"))
    with patch("app.coinbase_api.public_endpoints.get_candles", failing), caplog.at_level(logging.DEBUG):
        await client.get_candles("OMNI-USD", 0, 60, "ONE_MINUTE")
        await client.get_candles("IOTX-USD", 0, 60, "ONE_MINUTE")

    assert len(_candle_warnings(caplog)) == 2


@pytest.mark.asyncio
async def test_candle_window_is_shared_across_paper_clients(caplog):
    failing = AsyncMock(side_effect=RuntimeError("404 NOT_FOUND"))
    with patch("app.coinbase_api.public_endpoints.get_candles", failing), caplog.at_level(logging.DEBUG):
        await _paper_client().get_candles("OMNI-USD", 0, 60, "ONE_MINUTE")
        await _paper_client().get_candles("OMNI-USD", 0, 60, "ONE_MINUTE")

    assert len(_candle_warnings(caplog)) == 1


@pytest.mark.asyncio
async def test_candle_and_price_warnings_keep_separate_windows(caplog):
    client = _paper_client()
    failing = AsyncMock(side_effect=RuntimeError("404 NOT_FOUND"))
    with patch("app.coinbase_api.public_endpoints.get_candles", failing), \
         patch("app.coinbase_api.public_endpoints.get_current_price", failing), \
         caplog.at_level(logging.DEBUG):
        await client.get_candles("OMNI-USD", 0, 60, "ONE_MINUTE")
        await client.get_price("OMNI-USD")
        assert failing.await_count == 2  # both mocks effective, not bypassed

    assert len(_candle_warnings(caplog)) == 1
    price_warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and "price fetch failed" in r.getMessage()
    ]
    assert len(price_warnings) == 1
