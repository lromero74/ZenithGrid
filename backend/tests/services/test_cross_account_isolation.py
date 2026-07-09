"""Cross-account isolation guards (balances, budgets, AI tools)."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Account, Position, User
from app.utils.timeutil import utcnow


@pytest.mark.asyncio
async def test_get_account_balances_uses_selected_account_client(db_session: AsyncSession):
    """Non-default account must not use get_coinbase_from_db(default)."""
    from app.services.portfolio_service import get_account_balances

    user = User(
        email="iso@example.com", hashed_password="x", is_active=True,
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()

    default = Account(
        user_id=user.id, name="Default CEX", type="cex", exchange="coinbase",
        is_active=True, is_default=True, is_paper_trading=False,
        api_key_name="k1", api_private_key="p1",
        created_at=utcnow(), updated_at=utcnow(),
    )
    other = Account(
        user_id=user.id, name="Other CEX", type="cex", exchange="coinbase",
        is_active=True, is_default=False, is_paper_trading=False,
        api_key_name="k2", api_private_key="p2",
        created_at=utcnow(), updated_at=utcnow(),
    )
    db_session.add_all([default, other])
    await db_session.flush()

    mock_client = MagicMock()
    mock_client.get_btc_balance = AsyncMock(return_value=1.0)
    mock_client.get_eth_balance = AsyncMock(return_value=0.0)
    mock_client.get_usd_balance = AsyncMock(return_value=50.0)
    mock_client.get_usdc_balance = AsyncMock(return_value=0.0)
    mock_client.get_usdt_balance = AsyncMock(return_value=0.0)
    mock_client.get_current_price = AsyncMock(return_value=0.05)
    mock_client.get_btc_usd_price = AsyncMock(return_value=100000.0)

    with (
        patch(
            "app.services.portfolio_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=mock_client,
        ) as mock_get_acct,
        patch(
            "app.services.portfolio_service.get_coinbase_from_db",
            new_callable=AsyncMock,
        ) as mock_default,
    ):
        result = await get_account_balances(db_session, user, other.id)

    mock_get_acct.assert_awaited()
    # Must be the selected account, not the default
    assert mock_get_acct.await_args.args[1] == other.id
    mock_default.assert_not_awaited()
    assert result["usd"] == pytest.approx(50.0)
    assert result["btc"] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_calculate_market_budget_requires_account_id():
    from app.coinbase_api.account_balance_api import calculate_market_budget

    with pytest.raises(ValueError, match="account_id"):
        await calculate_market_budget(
            AsyncMock(), "USD", AsyncMock(), account_id=None,
        )


@pytest.mark.asyncio
async def test_calculate_aggregate_btc_requires_account_id():
    from app.coinbase_api.account_balance_api import calculate_aggregate_btc_value

    with pytest.raises(ValueError, match="account_id"):
        await calculate_aggregate_btc_value(
            AsyncMock(), "cloud", AsyncMock(), account_id=None,
        )


@pytest.mark.asyncio
async def test_ai_trade_history_scopes_to_account(db_session: AsyncSession):
    from app.indicators.ai_tools.base import ToolContext
    from app.indicators.ai_tools.trade_history import _run

    user = User(
        email="ai-iso@example.com", hashed_password="x", is_active=True,
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()
    a1 = Account(
        user_id=user.id, name="A1", type="cex", is_active=True,
        is_paper_trading=False, created_at=utcnow(), updated_at=utcnow(),
    )
    a2 = Account(
        user_id=user.id, name="A2", type="cex", is_active=True,
        is_paper_trading=True, created_at=utcnow(), updated_at=utcnow(),
    )
    db_session.add_all([a1, a2])
    await db_session.flush()

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for acct, pnl in ((a1, 5.0), (a2, -99.0)):
        db_session.add(Position(
            user_id=user.id, account_id=acct.id, bot_id=None,
            product_id="ETH-USD", status="closed",
            total_base_acquired=1.0, total_quote_spent=100.0,
            average_buy_price=100.0, sell_price=105.0,
            profit_percentage=pnl,
            opened_at=now, closed_at=now,
        ))
    await db_session.flush()

    ctx = ToolContext(
        db=db_session,
        user_id=user.id,
        product_id="ETH-USD",
        current_price=100.0,
        account_id=a1.id,
    )
    out = await _run({"lookback_days": 30, "n": 10}, ctx)
    assert out["summary"]["count"] == 1
    assert out["trades"][0]["profit_percentage"] == pytest.approx(5.0)


@pytest.mark.asyncio
async def test_calculate_available_usd_requires_account_id(db_session):
    from app.services.budget_calculator import calculate_available_usd

    with pytest.raises(ValueError, match="account_id"):
        await calculate_available_usd(db_session, 100.0, 50000.0, account_id=None)
