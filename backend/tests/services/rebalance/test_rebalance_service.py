from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _pos(product_id, total_base_acquired, total_quote_spent=0.0):
    """Build a minimal position mock for rebalance-service tests."""
    pos = MagicMock()
    pos.product_id = product_id
    pos.total_base_acquired = total_base_acquired
    pos.total_quote_spent = total_quote_spent
    pos.entry_price = 0.0
    return pos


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


@pytest.mark.asyncio
async def test_live_balances_move_position_base_value_to_quote_bucket():
    """Regression: a USDC bot's acquired ETH was counted in BOTH the ETH
    allocation bucket (because the ETH sits in the spot wallet) and the USDC
    bucket (because the code added the position value there).  The base-coin
    wallet balance must be reduced by the amount locked in open positions
    before allocation, so value follows the deal's quote currency only."""
    from app.services.rebalance.rebalance_service import _compute_live_balances

    db = SimpleNamespace(commit=AsyncMock())
    account = SimpleNamespace(id=1)

    # Wallet: 2 ETH (1 of which was bought by an ETH-USDC bot), $3000 USDC free
    coinbase = SimpleNamespace(
        get_usd_balance=AsyncMock(return_value=0.0),
        get_btc_balance=AsyncMock(return_value=0.0),
        get_eth_balance=AsyncMock(return_value=2.0),
        get_usdc_balance=AsyncMock(return_value=3000.0),
        get_usdt_balance=AsyncMock(return_value=0.0),
    )

    with patch(
        "app.services.rebalance.rebalance_service._get_open_positions",
        new=AsyncMock(return_value=[_pos("ETH-USDC", total_base_acquired=1.0)]),
    ), patch(
        "app.coinbase_api.public_market_data.list_products",
        new=AsyncMock(return_value=[
            {"product_id": "ETH-USDC", "price": "2500.0"},
            {"product_id": "ETH-USD", "price": "2500.0"},
            {"product_id": "BTC-USD", "price": "100000.0"},
        ]),
    ):
        balances, prices = await _compute_live_balances(account, db, coinbase)

    # Only the free 1 ETH stays in ETH bucket; the other 1 ETH value moved to USDC.
    assert balances["ETH"] == pytest.approx(1.0)
    assert balances["USDC"] == pytest.approx(3000.0 + 2500.0)
    assert balances["USD"] == pytest.approx(0.0)
    assert balances["BTC"] == pytest.approx(0.0)
    # Total must NOT double-count the 1 ETH.
    from app.services.rebalance.rebalance_service import compute_allocation
    alloc = compute_allocation(balances, prices)
    assert alloc["current_eth_pct"] == pytest.approx(
        1.0 * 2500.0 / (1.0 * 2500.0 + 5500.0) * 100, rel=0.01
    )
    assert alloc["current_usdc_pct"] == pytest.approx(
        5500.0 / (1.0 * 2500.0 + 5500.0) * 100, rel=0.01
    )


@pytest.mark.asyncio
async def test_live_balances_move_btc_acquired_by_eth_bot_to_eth_bucket():
    """An ETH-quoted bot buying BTC must have BTC's value count toward ETH,
    not BTC allocation, while the wallet BTC balance is reduced."""
    from app.services.rebalance.rebalance_service import _compute_live_balances

    db = SimpleNamespace(commit=AsyncMock())
    account = SimpleNamespace(id=2)

    # Wallet: 0.1 BTC, but 0.04 BTC was bought by a BTC-ETH bot.  5 free ETH.
    coinbase = SimpleNamespace(
        get_usd_balance=AsyncMock(return_value=0.0),
        get_btc_balance=AsyncMock(return_value=0.1),
        get_eth_balance=AsyncMock(return_value=5.0),
        get_usdc_balance=AsyncMock(return_value=0.0),
        get_usdt_balance=AsyncMock(return_value=0.0),
    )

    with patch(
        "app.services.rebalance.rebalance_service._get_open_positions",
        new=AsyncMock(return_value=[_pos("BTC-ETH", total_base_acquired=0.04)]),
    ), patch(
        "app.coinbase_api.public_market_data.list_products",
        new=AsyncMock(return_value=[
            {"product_id": "BTC-ETH", "price": "25.0"},   # 1 BTC = 25 ETH
            {"product_id": "ETH-USD", "price": "2500.0"},
            {"product_id": "BTC-USD", "price": "100000.0"},
        ]),
    ):
        balances, prices = await _compute_live_balances(account, db, coinbase)

    assert balances["BTC"] == pytest.approx(0.06)  # 0.1 - 0.04 position-held
    assert balances["ETH"] == pytest.approx(5.0 + 0.04 * 25.0)  # +1.0 ETH value
    from app.services.rebalance.rebalance_service import compute_allocation
    alloc = compute_allocation(balances, prices)
    # BTC bucket should reflect only free BTC, not the locked 0.04 BTC.
    assert alloc["current_btc_pct"] == pytest.approx(
        0.06 * 100000.0 / (0.06 * 100000.0 + 6.0 * 2500.0) * 100, rel=0.01
    )


@pytest.mark.asyncio
async def test_paper_balances_move_known_base_to_quote_bucket():
    """Paper accounts mirror live behavior: ETH held by an ETH-USDC bot is
    removed from the ETH bucket and added to the USDC bucket."""
    from app.services.rebalance.rebalance_service import _compute_paper_balances

    import json
    account = SimpleNamespace(
        id=3,
        paper_balances=json.dumps({"ETH": 2.0, "USDC": 3000.0}),
    )
    db = SimpleNamespace(commit=AsyncMock())

    with patch(
        "app.services.rebalance.rebalance_service._get_open_positions",
        new=AsyncMock(return_value=[_pos("ETH-USDC", total_base_acquired=1.0)]),
    ), patch(
        "app.coinbase_api.public_market_data.list_products",
        new=AsyncMock(return_value=[
            {"product_id": "ETH-USDC", "price": "2500.0"},
            {"product_id": "ETH-USD", "price": "2500.0"},
            {"product_id": "BTC-USD", "price": "100000.0"},
        ]),
    ):
        balances = await _compute_paper_balances(account, db, {
            "ETH-USD": 2500.0,
            "USDC-USD": 1.0,
            "BTC-USD": 100000.0,
        })

    assert balances["ETH"] == pytest.approx(1.0)
    assert balances["USDC"] == pytest.approx(3000.0 + 2500.0)
    from app.services.rebalance.rebalance_service import compute_allocation
    alloc = compute_allocation(balances, {"ETH-USD": 2500.0, "USDC-USD": 1.0, "BTC-USD": 100000.0})
    assert alloc["current_eth_pct"] == pytest.approx(
        1.0 * 2500.0 / (1.0 * 2500.0 + 5500.0) * 100, rel=0.01
    )
