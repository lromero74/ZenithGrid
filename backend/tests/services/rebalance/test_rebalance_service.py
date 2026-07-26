from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest


@pytest.mark.asyncio
async def test_live_status_releases_db_transaction_before_exchange_io():
    """Account and position reads must not retain a pool slot during API waits."""
    from app.services.rebalance.rebalance_service import _compute_live_balances

    events = []
    db = SimpleNamespace(commit=AsyncMock(side_effect=lambda: events.append("commit")))
    account = SimpleNamespace(id=42)

    async def _balance():
        events.append("exchange")
        return 0.0

    coinbase = SimpleNamespace(
        get_usd_balance=_balance,
        get_btc_balance=_balance,
        get_eth_balance=_balance,
        get_usdc_balance=_balance,
        get_usdt_balance=_balance,
    )

    async def _products():
        events.append("exchange")
        return []

    with patch(
        "app.services.rebalance.rebalance_service._get_open_positions",
        new=AsyncMock(return_value=[]),
    ), patch(
        "app.coinbase_api.public_market_data.list_products",
        new=AsyncMock(side_effect=_products),
    ):
        await _compute_live_balances(account, db, coinbase)

    assert events[0] == "commit"
    assert events.count("exchange") == 6


@pytest.mark.asyncio
async def test_paper_status_releases_account_transaction_before_public_prices():
    """Paper status must not hold its account lookup while fetching prices."""
    from app.services.rebalance.rebalance_service import compute_rebalance_status

    events = []
    db = SimpleNamespace(commit=AsyncMock(side_effect=lambda: events.append("commit")))
    account = SimpleNamespace(is_paper_trading=True)

    async def _prices():
        events.append("prices")
        return {}

    async def _balances(_account, _db, _prices):
        events.append("balances")
        return {}

    with patch(
        "app.services.rebalance.rebalance_service._compute_paper_balances",
        new=AsyncMock(side_effect=_balances),
    ), patch(
        "app.services.rebalance.rebalance_service.compute_allocation",
        return_value={},
    ), patch(
        "app.services.rebalance.rebalance_service.build_rebalance_response",
        return_value={"ok": True},
    ):
        result = await compute_rebalance_status(
            db,
            account,
            get_prices_fn=_prices,
        )

    assert result == {"ok": True}
    assert events == ["commit", "prices", "balances"]
