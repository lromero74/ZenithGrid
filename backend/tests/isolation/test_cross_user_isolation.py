"""Cross-user / cross-account isolation proof tests.

Every balance/position/budget/P&L/cache/aggregate calc must be scoped to a
single account_id (repo HARD RULE). These tests exercise the REAL router and
service handlers with two users on same-exchange accounts plus a paper
account each, asserting user B never sees user A's data and live/paper rows
never mix.

Pattern follows TestGetCoinbaseFromDbAccountScoping (failing-first proof, no
fixes here): any failure is reported as a leak with file+line+scenario, the
fix is assigned elsewhere.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Response
from fastapi.exceptions import HTTPException
from sqlalchemy import select

from app.exceptions import ExchangeUnavailableError, NotFoundError
from app.models import (
    Account,
    AccountTransfer,
    AIOpinionLog,
    Bot,
    Donation,
    OrderHistory,
    Position,
    User,
)
from app.utils.timeutil import utcnow


# ---------------------------------------------------------------------------
# World builders (mirror existing seed patterns, not new fixtures)
# ---------------------------------------------------------------------------

async def _make_user(db, email, superuser=False):
    u = User(email=email, hashed_password="hashed", is_active=True, is_superuser=superuser)
    db.add(u)
    await db.flush()
    return u


async def _make_account(db, owner, name, paper=False, balances=None, default_live=True):
    a = Account(
        user_id=owner.id,
        name=name,
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_default=(not paper) if default_live else paper,
        is_paper_trading=paper,
        paper_balances=json.dumps(balances) if balances is not None else None,
    )
    db.add(a)
    await db.flush()
    return a


async def _make_bot(db, owner, account, name="Bot"):
    b = Bot(
        user_id=owner.id,
        account_id=account.id,
        name=name,
        product_id="ETH-BTC",
        product_ids=["ETH-BTC"],
        strategy_type="macd_dca",
        strategy_config={"base_order_percentage": 5.0},
        is_active=True,
        check_interval_seconds=300,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(b)
    await db.flush()
    return b


async def _make_position(db, owner, account, bot, status="open", product_type="spot",
                         product_id="ETH-USD"):
    p = Position(
        bot_id=bot.id,
        user_id=owner.id,
        account_id=account.id,
        product_id=product_id,
        product_type=product_type,
        status=status,
        opened_at=utcnow(),
        initial_quote_balance=1.0,
        max_quote_allowed=0.25,
        total_quote_spent=0.01,
        total_base_acquired=0.5,
        average_buy_price=0.02,
        strategy_config_snapshot={"take_profit_percentage": 2.0},
    )
    db.add(p)
    await db.flush()
    return p


async def _make_order(db, bot, tag, status="success"):
    o = OrderHistory(
        bot_id=bot.id,
        product_id="ETH-BTC",
        side="BUY",
        order_type="MARKET",
        trade_type="initial",
        quote_amount=100.0,
        base_amount=0.002,
        price=50000.0,
        status=status,
        order_id=f"{tag}-order",
        timestamp=utcnow(),
    )
    db.add(o)
    await db.flush()
    return o


async def _make_transfer(db, owner, account, amount, tag):
    t = AccountTransfer(
        user_id=owner.id,
        account_id=account.id,
        transfer_type="deposit",
        amount=amount,
        currency="USD",
        amount_usd=amount,
        occurred_at=utcnow(),
        source=f"{tag}-source",
    )
    db.add(t)
    await db.flush()
    return t


async def _make_ai_log(db, owner, cost):
    row = AIOpinionLog(
        user_id=owner.id,
        product_id="BTC-USD",
        is_sell_check=False,
        signal="hold",
        confidence=0,
        reasoning="",
        ai_model="claude",
        model_used="claude-opus-4-7",
        input_tokens=100,
        output_tokens=50,
        cost_usd=cost,
        tool_calls=[],
        created_at=utcnow(),
    )
    db.add(row)
    await db.flush()
    return row


@pytest.fixture
async def two_user_world(db_session):
    """User A and user B: same-exchange live accounts + paper accounts + rows."""
    a = await _make_user(db_session, "iso_a@example.com")
    b = await _make_user(db_session, "iso_b@example.com")
    a_live = await _make_account(db_session, a, "A Live")
    a_paper = await _make_account(
        db_session, a, "A Paper", paper=True,
        balances={"BTC": 1.0, "ETH": 0.0, "USD": 1111.0, "USDC": 0.0, "USDT": 0.0},
    )
    b_live = await _make_account(db_session, b, "B Live")
    b_paper = await _make_account(
        db_session, b, "B Paper", paper=True,
        balances={"BTC": 0.0, "ETH": 2.0, "USD": 2222.0, "USDC": 0.0, "USDT": 0.0},
    )
    a_bot = await _make_bot(db_session, a, a_live, name="A Bot")
    b_bot = await _make_bot(db_session, b, b_live, name="B Bot")
    a_spot = await _make_position(db_session, a, a_live, a_bot)
    a_perp = await _make_position(
        db_session, a, a_live, a_bot, product_type="future", product_id="ETH-USD-PERP")
    b_spot = await _make_position(db_session, b, b_live, b_bot)
    b_perp = await _make_position(
        db_session, b, b_live, b_bot, product_type="future", product_id="ETH-USD-PERP")
    b_paper_pos = await _make_position(db_session, b, b_paper, b_bot, product_id="BTC-USD")
    await _make_order(db_session, a_bot, "aaa")
    await _make_order(db_session, b_bot, "bbb")
    await _make_transfer(db_session, a, a_live, 111.11, "a")
    await _make_transfer(db_session, b, b_live, 222.22, "b")
    await _make_ai_log(db_session, a, 7.77)
    await _make_ai_log(db_session, b, 0.01)
    await db_session.commit()
    return {
        "a": a, "b": b,
        "a_live": a_live, "a_paper": a_paper, "b_live": b_live, "b_paper": b_paper,
        "a_bot": a_bot, "b_bot": b_bot,
        "a_spot": a_spot, "a_perp": a_perp, "b_spot": b_spot, "b_perp": b_perp,
        "b_paper_pos": b_paper_pos,
    }


def _no_exchange(monkeypatch=None):
    """Patch exchange access so list_bots takes the DB-only counts path."""
    p1 = patch(
        "app.bot_routers.bot_crud_router.get_coinbase_from_db",
        side_effect=ExchangeUnavailableError("no creds in test"),
    )
    p2 = patch(
        "app.bot_routers.bot_crud_router.get_exchange_client_for_account",
        new_callable=AsyncMock, return_value=None,
    )
    return p1, p2


# ---------------------------------------------------------------------------
# Positions: listing + detail + trades + AI logs
# ---------------------------------------------------------------------------

def _transient_user(uid, email, superuser=False):
    """Plain (non-DB) user for sync permission-gate checks (mirrors _make_rbac_user)."""
    u = User(id=uid, email=email, hashed_password="x", is_active=True, is_superuser=superuser)
    u.groups = []
    return u


class TestPositionsIsolation:
    async def test_list_excludes_other_user(self, db_session, two_user_world):
        from app.position_routers.position_query_router import get_positions
        w = two_user_world
        rows = await get_positions(
            Response(), status=None, limit=500, offset=0, account_id=None,
            db=db_session, current_user=w["b"])
        ids = {r.id for r in rows}
        assert w["b_spot"].id in ids and w["b_paper_pos"].id in ids
        assert w["a_spot"].id not in ids and w["a_perp"].id not in ids

    async def test_pinned_foreign_account_forbidden(self, db_session, two_user_world):
        from app.position_routers.position_query_router import get_positions
        from fastapi.exceptions import HTTPException as HE
        w = two_user_world
        with pytest.raises(HE) as e:
            await get_positions(Response(), account_id=w["a_live"].id, db=db_session, current_user=w["b"])
        assert e.value.status_code == 403

    async def test_detail_foreign_404(self, db_session, two_user_world):
        from app.position_routers.position_query_router import get_position
        w = two_user_world
        with pytest.raises(HTTPException) as e:
            await get_position(w["a_spot"].id, db=db_session, current_user=w["b"])
        assert e.value.status_code == 404

    async def test_trades_foreign_404(self, db_session, two_user_world):
        from app.position_routers.position_query_router import get_position_trades
        w = two_user_world
        with pytest.raises(HTTPException) as e:
            await get_position_trades(w["a_spot"].id, db=db_session, current_user=w["b"])
        assert e.value.status_code == 404

    async def test_ai_logs_foreign_404(self, db_session, two_user_world):
        from app.position_routers.position_query_router import get_position_ai_logs
        w = two_user_world
        with pytest.raises(HTTPException) as e:
            await get_position_ai_logs(w["a_spot"].id, db=db_session, current_user=w["b"])
        assert e.value.status_code == 404


# ---------------------------------------------------------------------------
# Bots: list + detail
# ---------------------------------------------------------------------------

class TestBotsIsolation:
    async def test_list_excludes_other_user(self, db_session, two_user_world):
        from app.bot_routers.bot_crud_router import list_bots
        w = two_user_world
        p1, p2 = _no_exchange()
        with p1, p2:
            rows = await list_bots(db=db_session, current_user=w["b"])
        names = {r.name for r in rows}
        assert "B Bot" in names and "A Bot" not in names

    async def test_list_pinned_foreign_account_404(self, db_session, two_user_world):
        from app.bot_routers.bot_crud_router import list_bots
        w = two_user_world
        p1, p2 = _no_exchange()
        with p1, p2, pytest.raises(HTTPException) as e:
            await list_bots(account_id=w["a_live"].id, db=db_session, current_user=w["b"])
        assert e.value.status_code == 404

    async def test_detail_foreign_404(self, db_session, two_user_world):
        from app.bot_routers.bot_crud_router import get_bot
        w = two_user_world
        with pytest.raises(HTTPException) as e:
            await get_bot(w["a_bot"].id, db=db_session, current_user=w["b"])
        assert e.value.status_code == 404


# ---------------------------------------------------------------------------
# Trades / order history
# ---------------------------------------------------------------------------

class TestOrderHistoryIsolation:
    async def test_list_excludes_other_user(self, db_session, two_user_world):
        from app.routers.order_history import get_order_history
        w = two_user_world
        rows = await get_order_history(
            db=db_session, current_user=w["b"], bot_id=None, account_id=None,
            status=None, limit=100, offset=0)
        assert "bbb-order" in str(rows) and "aaa-order" not in str(rows)

    async def test_foreign_bot_filter_returns_empty(self, db_session, two_user_world):
        from app.routers.order_history import get_order_history
        w = two_user_world
        rows = await get_order_history(
            db=db_session, current_user=w["b"], bot_id=w["a_bot"].id,
            account_id=None, status=None, limit=100, offset=0)
        assert list(rows) == []

    async def test_foreign_account_filter_returns_empty(self, db_session, two_user_world):
        from app.routers.order_history import get_order_history
        w = two_user_world
        rows = await get_order_history(
            db=db_session, current_user=w["b"], bot_id=None,
            account_id=w["a_live"].id, status=None, limit=100, offset=0)
        assert list(rows) == []


# ---------------------------------------------------------------------------
# Transfers
# ---------------------------------------------------------------------------

class TestTransfersIsolation:
    async def test_list_excludes_other_user(self, db_session, two_user_world):
        from app.routers.transfers_router import list_transfers
        w = two_user_world
        result = await list_transfers(
            start=None, end=None, account_id=None, limit=100, offset=0,
            db=db_session, current_user=w["b"])
        assert "222.22" in str(result) and "111.11" not in str(result)

    async def test_summary_excludes_other_user(self, db_session, two_user_world):
        from app.routers.transfers_router import get_transfer_summary
        w = two_user_world
        result = await get_transfer_summary(
            start=None, end=None, account_id=None, db=db_session, current_user=w["b"])
        assert "111.11" not in str(result)

    async def test_pinned_foreign_account_empty(self, db_session, two_user_world):
        from app.routers.transfers_router import list_transfers
        w = two_user_world
        result = await list_transfers(
            start=None, end=None, account_id=w["a_live"].id, limit=100, offset=0,
            db=db_session, current_user=w["b"])
        assert "111.11" not in str(result)


# ---------------------------------------------------------------------------
# Portfolio / balances / aggregate value (paper path is offline except public
# price pulls, which are patched; live path ownership raises before any client)
# ---------------------------------------------------------------------------

class TestBalancesIsolation:
    async def test_paper_balances_are_own_only(self, db_session, two_user_world):
        from app.services.portfolio_aggregate_service import get_account_balances
        w = two_user_world
        with patch("app.coinbase_api.public_market_data.get_current_price",
                   new_callable=AsyncMock, return_value=0.05), \
             patch("app.coinbase_api.public_market_data.get_btc_usd_price",
                   new_callable=AsyncMock, return_value=100000.0):
            result = await get_account_balances(
                db_session, w["b"], account_id=w["b_paper"].id)
        assert result["usd"] == 2222.0 and result["eth"] == 2.0
        assert result["total_usd_value"] == pytest.approx(2 * 0.05 * 100000.0 + 2222.0)

    async def test_pinned_foreign_paper_raises(self, db_session, two_user_world):
        from app.services.portfolio_aggregate_service import get_account_balances
        w = two_user_world
        with pytest.raises(NotFoundError):
            await get_account_balances(db_session, w["b"], account_id=w["a_paper"].id)

    async def test_pinned_foreign_live_raises_before_client(self, db_session, two_user_world):
        """Live/paper never mix: B pinning A's LIVE account fails closed with no
        exchange client ever constructed (ownership is checked first)."""
        from app.services import portfolio_aggregate_service as ps
        w = two_user_world
        with patch.object(ps, "get_exchange_client_for_account",
                          new_callable=AsyncMock) as mk_client:
            with pytest.raises(NotFoundError):
                await ps.get_account_balances(db_session, w["b"], account_id=w["a_live"].id)
        mk_client.assert_not_awaited()


# ---------------------------------------------------------------------------
# Perps positions
# ---------------------------------------------------------------------------

class TestPerpsIsolation:
    async def test_list_excludes_other_user_and_spot(self, db_session, two_user_world):
        from app.position_routers.perps_router import list_perps_positions
        w = two_user_world
        result = await list_perps_positions(
            db=db_session, exchange=MagicMock(), current_user=w["b"])
        ids = {p["id"] for p in result["positions"]}
        assert ids == {w["b_perp"].id}
        assert result["count"] == 1


# ---------------------------------------------------------------------------
# AI cost summary
# ---------------------------------------------------------------------------

class TestAICostIsolation:
    async def test_summary_excludes_other_user(self, db_session, two_user_world):
        from app.routers.ai_cost_router import cost_summary
        w = two_user_world
        result = await cost_summary(days=7, db=db_session, current_user=w["b"])
        assert result.total_cost_usd == pytest.approx(0.01)
        assert result.total_calls == 1
        assert "7.77" not in str(result.by_model)


# ---------------------------------------------------------------------------
# Donations: self-report attribution + admin-only reads stay gated
# ---------------------------------------------------------------------------

class TestDonationsIsolation:
    async def test_report_attributes_reporter(self, db_session):
        from app.routers.donations_router import DonationReport, report_donation
        # SOCIAL_CHAT-gated endpoint; direct call bypasses the dep, reporter id is what matters.
        reporter = await _make_user(db_session, "iso_reporter@example.com", superuser=True)
        await report_donation(
            data=DonationReport(amount=25.0, payment_method="crypto"), db=db_session, current_user=reporter)
        row = (await db_session.execute(
            select(Donation).where(Donation.user_id == reporter.id))).scalar_one()
        assert row.amount == 25.0 and row.status == "pending"
        others = (await db_session.execute(
            select(Donation).where(Donation.user_id != reporter.id))).scalars().all()
        assert others == []

    async def test_admin_list_denied_for_plain_user(self):
        from app.auth.dependencies import Perm, require_permission
        check = require_permission(Perm.ADMIN_USERS)
        with pytest.raises(HTTPException) as e:
            await check(_transient_user(2, "iso_b@example.com"))
        assert e.value.status_code == 403


# ---------------------------------------------------------------------------
# Admin reads: permission choke + no credential material in user listing
# ---------------------------------------------------------------------------

class TestAdminReadsIsolation:
    async def test_admin_gate_denies_plain_user(self):
        from app.auth.dependencies import Perm, require_permission
        check = require_permission(Perm.ADMIN_USERS)
        with pytest.raises(HTTPException) as e:
            await check(_transient_user(2, "iso_b@example.com"))
        assert e.value.status_code == 403

    async def test_admin_gate_allows_superuser(self):
        from app.auth.dependencies import Perm, require_permission
        admin = _transient_user(1, "iso_admin@example.com", superuser=True)
        check = require_permission(Perm.ADMIN_USERS)
        assert await check(admin) is admin

    async def test_user_listing_exposes_no_secrets(self, db_session, two_user_world):
        from app.routers.admin_router import list_users
        admin = await _make_user(db_session, "iso_admin2@example.com", superuser=True)
        result = await list_users(db=db_session, current_user=admin)
        blob = str(result)
        assert "hashed" not in blob and "private_key" not in blob and "api_key" not in blob
        assert "iso_a@example.com" in blob and "iso_b@example.com" in blob
