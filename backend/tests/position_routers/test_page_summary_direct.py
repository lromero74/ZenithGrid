"""Regression test for the page-summary 500 (v3.62.21/22).

`get_positions_summary` called sibling endpoints positionally; after v1
inserted `by_pair: bool = False` as the 2nd parameter of `get_realized_pnl`,
the db session bound to `by_pair` and the user bound to `db`, leaving
`current_user` on its `Depends` default -> 500 on every call.

This test calls `get_positions_summary` DIRECTLY as a plain function (no
HTTP, no dependency overrides) and asserts the three panels come back.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models import Account, User
from app.position_routers import position_query_router as router


@pytest.fixture
async def page_summary_setup(db_session):
    user = User(email="pagesum@example.com", hashed_password="x", is_active=True)
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="PS", type="cex", is_active=True)
    db_session.add(account)
    await db_session.flush()
    await db_session.commit()
    router._positions_summary_cache.clear()
    yield {"user": user, "account": account}
    router._positions_summary_cache.clear()


async def test_page_summary_direct_call_returns_three_panels(
    db_session, page_summary_setup
):
    """Direct call (no HTTP layer) returns completed_stats/realized_pnl/balances."""
    user = page_summary_setup["user"]
    account = page_summary_setup["account"]
    current_user = MagicMock()
    current_user.id = user.id

    with patch.object(
        router, "get_account_balances", new=AsyncMock(return_value={"total_usd": 0.0})
    ) as mock_balances:
        result = await router.get_positions_summary(
            account_id=account.id, db=db_session, current_user=current_user
        )

    assert set(result.keys()) == {"completed_stats", "realized_pnl", "balances"}
    # Sibling cross-endpoint calls must stay keyword-bound (positional
    # fragility is what 500'd prod when `by_pair` was inserted).
    _, balances_kwargs = mock_balances.call_args
    assert balances_kwargs["account_id"] == account.id
    assert "db" in balances_kwargs and "current_user" in balances_kwargs
