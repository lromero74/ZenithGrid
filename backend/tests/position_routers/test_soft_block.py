"""Tests for soft-block losers: bottom-N ranking helper + config endpoints.

Fixed-N only, exact-N with deterministic tiebreak (symbol asc), 30d rolling
window on closed_at, strictly scoped to (account_id, product_id).
"""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from app.models import Account, Bot, Position, SoftBlockConfig, User
from app.services.soft_block_service import (
    SOFT_BLOCK_WINDOW_DAYS,
    clear_soft_block_cache,
    get_pair_rankings,
    get_soft_block_config,
    get_soft_blocked_pairs,
    set_soft_block_config,
)
from app.utils.timeutil import utcnow


@pytest.fixture(autouse=True)
def _clear_soft_block_cache():
    clear_soft_block_cache()
    yield
    clear_soft_block_cache()


@pytest.fixture
async def soft_block_setup(db_session):
    """Two users; user1 owns two accounts; loser/winner/tied pairs."""
    now = utcnow()
    user1 = User(email="sb1@example.com", hashed_password="x")
    user2 = User(email="sb2@example.com", hashed_password="x")
    db_session.add_all([user1, user2])
    await db_session.flush()

    acct1 = Account(user_id=user1.id, name="A1", type="cex", is_active=True)
    acct2 = Account(user_id=user1.id, name="A2", type="cex", is_active=True)
    acct3 = Account(user_id=user2.id, name="A3", type="cex", is_active=True)
    db_session.add_all([acct1, acct2, acct3])
    await db_session.flush()

    bot = Bot(
        name="SB Bot", user_id=user1.id, account_id=acct1.id,
        strategy_type="dca", strategy_config={}, product_id="ETH-USD",
        is_active=False,
    )
    db_session.add(bot)
    await db_session.flush()

    def closed(account_id, product_id, pnl, days_ago, user_id=None):
        return Position(
            bot_id=bot.id, account_id=account_id, user_id=user_id or user1.id,
            product_id=product_id, status="closed",
            opened_at=now - timedelta(days=days_ago + 1),
            closed_at=now - timedelta(days=days_ago),
            profit_usd=pnl, profit_quote=None,
            initial_quote_balance=100.0, max_quote_allowed=50.0,
            total_quote_spent=100.0, total_base_acquired=1.0,
        )

    # acct1: AAA-USD -50 (worst), BBB-USD -50 (tie), CCC-USD -10, DDD-USD +100
    db_session.add_all([
        closed(acct1.id, "AAA-USD", -50.0, 5),
        closed(acct1.id, "BBB-USD", -50.0, 5),
        closed(acct1.id, "CCC-USD", -10.0, 5),
        closed(acct1.id, "DDD-USD", 100.0, 5),
        # Stale close (>30d): must not count
        closed(acct1.id, "ZZZ-USD", -999.0, 60),
        # Open position: must not count
        Position(
            bot_id=bot.id, account_id=acct1.id, user_id=user1.id,
            product_id="OPEN-USD", status="open",
            opened_at=now - timedelta(days=1), closed_at=None,
            profit_usd=-500.0,
            initial_quote_balance=100.0, max_quote_allowed=50.0,
            total_quote_spent=100.0, total_base_acquired=1.0,
        ),
        # Same-user second account bleed candidate
        closed(acct2.id, "AAA-USD", -1000.0, 5),
        # Different-user bleed candidate
        closed(acct3.id, "AAA-USD", -1000.0, 5, user_id=user2.id),
    ])
    await db_session.flush()
    await db_session.commit()
    return {"user1": user1, "user2": user2, "acct1": acct1, "acct2": acct2, "acct3": acct3}


def _cfg(db_session, account_id, enabled=True, n=1):
    return set_soft_block_config(db_session, account_id, enabled=enabled, n=n)


@pytest.mark.asyncio
class TestPairRankings:
    async def test_ranking_asc_with_symbol_tiebreak(self, db_session, soft_block_setup):
        acct1 = soft_block_setup["acct1"]
        rows = await get_pair_rankings(db_session, acct1.id)
        assert SOFT_BLOCK_WINDOW_DAYS == 30
        products = [r["product_id"] for r in rows]
        # Ascending by pnl; tie (-50) broken by symbol asc; stale/open excluded
        assert products == ["AAA-USD", "BBB-USD", "CCC-USD", "DDD-USD"]
        assert [r["rank"] for r in rows] == [1, 2, 3, 4]
        assert rows[0]["pnl_usd"] == pytest.approx(-50.0)
        assert "ZZZ-USD" not in products
        assert "OPEN-USD" not in products

    async def test_zero_close_pairs_unranked(self, db_session, soft_block_setup):
        acct1 = soft_block_setup["acct1"]
        rows = await get_pair_rankings(db_session, acct1.id)
        assert all(r["product_id"] not in ("ZZZ-USD", "OPEN-USD") for r in rows)

    async def test_strict_account_scoping(self, db_session, soft_block_setup):
        s = soft_block_setup
        rows = await get_pair_rankings(db_session, s["acct1"].id)
        aaa = next(r for r in rows if r["product_id"] == "AAA-USD")
        # Only acct1's own -50 counts; acct2 (-1000) and acct3 (-1000) must not bleed in
        assert aaa["pnl_usd"] == pytest.approx(-50.0)

    async def test_n_zero_means_off(self, db_session, soft_block_setup):
        acct1 = soft_block_setup["acct1"]
        await _cfg(db_session, acct1.id, enabled=True, n=0)
        assert await get_soft_blocked_pairs(db_session, acct1.id) == {}

    async def test_disabled_means_off(self, db_session, soft_block_setup):
        acct1 = soft_block_setup["acct1"]
        await _cfg(db_session, acct1.id, enabled=False, n=2)
        assert await get_soft_blocked_pairs(db_session, acct1.id) == {}

    async def test_exact_n_blocked(self, db_session, soft_block_setup):
        acct1 = soft_block_setup["acct1"]
        await _cfg(db_session, acct1.id, enabled=True, n=2)
        blocked = await get_soft_blocked_pairs(db_session, acct1.id)
        assert sorted(blocked) == ["AAA-USD", "BBB-USD"]
        assert blocked["AAA-USD"]["rank"] == 1
        assert blocked["BBB-USD"]["rank"] == 2

    async def test_no_config_means_off(self, db_session, soft_block_setup):
        acct1 = soft_block_setup["acct1"]
        assert await get_soft_block_config(db_session, acct1.id) is None
        assert await get_soft_blocked_pairs(db_session, acct1.id) == {}

    async def test_negative_n_rejected(self, db_session, soft_block_setup):
        acct1 = soft_block_setup["acct1"]
        with pytest.raises(ValueError):
            await set_soft_block_config(db_session, acct1.id, enabled=True, n=-1)

    async def test_config_defaults(self, db_session, soft_block_setup):
        acct2 = soft_block_setup["acct2"]
        cfg = await set_soft_block_config(db_session, acct2.id, enabled=True, n=1)
        assert isinstance(cfg, SoftBlockConfig)
        assert cfg.account_id == acct2.id
        assert cfg.enabled is True
        assert cfg.n == 1


@pytest.mark.asyncio
class TestSoftBlockEndpoints:
    async def test_by_pair_flags_match_helper(self, db_session, soft_block_setup):
        from app.position_routers.position_query_router import get_realized_pnl

        s = soft_block_setup
        await _cfg(db_session, s["acct1"].id, enabled=True, n=1)
        mock_user = MagicMock()
        mock_user.id = s["user1"].id
        result = await get_realized_pnl(
            account_id=s["acct1"].id, db=db_session,
            current_user=mock_user, by_pair=True,
        )
        assert result["enabled"] is True
        assert result["n"] == 1
        assert result["window_days"] == 30
        by_id = {r["product_id"]: r for r in result["pairs"]}
        assert by_id["AAA-USD"]["blocked"] is True
        assert by_id["AAA-USD"]["rank"] == 1
        assert by_id["AAA-USD"]["pnl_usd"] == pytest.approx(-50.0)
        assert by_id["DDD-USD"]["blocked"] is False

    async def test_default_response_unchanged(self, db_session, soft_block_setup):
        from app.position_routers.position_query_router import get_realized_pnl

        s = soft_block_setup
        mock_user = MagicMock()
        mock_user.id = s["user1"].id
        result = await get_realized_pnl(
            account_id=s["acct1"].id, db=db_session, current_user=mock_user,
        )
        assert "daily_profit_usd" in result
        assert "pairs" not in result

    async def test_put_config_roundtrip_and_validation(self, db_session, soft_block_setup):
        from app.position_routers.position_query_router import (
            SoftBlockConfigRequest,
            set_soft_block_config_endpoint,
        )

        s = soft_block_setup
        mock_user = MagicMock()
        mock_user.id = s["user1"].id
        result = await set_soft_block_config_endpoint(
            account_id=s["acct1"].id,
            body=SoftBlockConfigRequest(enabled=True, n=2),
            db=db_session, current_user=mock_user,
        )
        assert result["enabled"] is True
        assert result["n"] == 2
        cfg = await get_soft_block_config(db_session, s["acct1"].id)
        assert cfg.enabled is True and cfg.n == 2

    async def test_put_negative_n_rejected(self, db_session, soft_block_setup):
        from fastapi import HTTPException

        from app.position_routers.position_query_router import (
            SoftBlockConfigRequest,
            set_soft_block_config_endpoint,
        )

        s = soft_block_setup
        mock_user = MagicMock()
        mock_user.id = s["user1"].id
        with pytest.raises(HTTPException):
            await set_soft_block_config_endpoint(
                account_id=s["acct1"].id,
                body=SoftBlockConfigRequest(enabled=True, n=-1),
                db=db_session, current_user=mock_user,
            )

    async def test_put_foreign_account_forbidden(self, db_session, soft_block_setup):
        from fastapi import HTTPException

        from app.position_routers.position_query_router import (
            SoftBlockConfigRequest,
            set_soft_block_config_endpoint,
        )

        s = soft_block_setup
        mock_user = MagicMock()
        mock_user.id = s["user1"].id  # user1 must not configure user2's account
        with pytest.raises(HTTPException):
            await set_soft_block_config_endpoint(
                account_id=s["acct3"].id,
                body=SoftBlockConfigRequest(enabled=True, n=1),
                db=db_session, current_user=mock_user,
            )
