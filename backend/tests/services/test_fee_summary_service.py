"""Tests for fee_summary_service — normalization, caching, and the
live-Coinbase-only guard."""
import types
from unittest.mock import AsyncMock, patch

import pytest

from app.services import fee_summary_service as svc


def _account(account_id=1, *, type="cex", exchange="coinbase", paper=False):
    return types.SimpleNamespace(
        id=account_id, type=type, exchange=exchange, is_paper_trading=paper,
    )


SAMPLE = {
    "total_volume": "1603.32",
    "total_fees": "19.24",
    "fee_tier": {"pricing_tier": "Intro 1", "maker_fee_rate": "0.006", "taker_fee_rate": "0.012"},
}


@pytest.fixture(autouse=True)
def _clear_cache():
    svc.clear_fee_summary_cache()
    yield
    svc.clear_fee_summary_cache()


@pytest.mark.asyncio
async def test_normalizes_coinbase_payload():
    """Happy path: reduces Coinbase's payload to the UI fields, floats coerced."""
    client = types.SimpleNamespace(get_transaction_summary=AsyncMock(return_value=SAMPLE))
    with patch.object(svc, "get_coinbase_for_account", AsyncMock(return_value=client)):
        out = await svc.get_fee_summary_for_account(_account())
    assert out["available"] is True
    assert out["volume_30d"] == pytest.approx(1603.32)
    assert out["fees_30d"] == pytest.approx(19.24)
    assert out["tier"] == "Intro 1"
    assert out["maker_rate"] == pytest.approx(0.006)
    assert out["taker_rate"] == pytest.approx(0.012)


@pytest.mark.asyncio
async def test_caches_within_ttl_then_refreshes():
    """Edge: second call inside TTL must NOT re-hit the exchange; force_fresh does."""
    mock_summary = AsyncMock(return_value=SAMPLE)
    client = types.SimpleNamespace(get_transaction_summary=mock_summary)
    with patch.object(svc, "get_coinbase_for_account", AsyncMock(return_value=client)):
        await svc.get_fee_summary_for_account(_account(7))
        await svc.get_fee_summary_for_account(_account(7))  # cache hit
        assert mock_summary.await_count == 1
        await svc.get_fee_summary_for_account(_account(7), force_fresh=True)  # bypass
        assert mock_summary.await_count == 2


@pytest.mark.asyncio
async def test_non_live_coinbase_accounts_return_unavailable():
    """Failure/guard: paper, DEX, and non-coinbase accounts have no Coinbase tier."""
    for acct in (
        _account(type="dex", exchange=""),
        _account(exchange="bybit"),
        _account(paper=True),
    ):
        out = await svc.get_fee_summary_for_account(acct)
        assert out["available"] is False
        assert "reason" in out
