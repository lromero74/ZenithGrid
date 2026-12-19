"""
Tests for backend/app/services/account/account_snapshot_service.py

Covers:
- get_account_value_history — query snapshots by user, days, account, paper trading
- get_latest_snapshot — get most recent aggregated snapshot
- capture_account_snapshot (via mocked portfolio services)
- capture_all_account_snapshots aggregation
"""

import pytest
from app.utils.timeutil import utcnow
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.models import Account, AccountValueSnapshot, User
from app.services.account.account_snapshot_service import (
    get_account_value_history,
    get_latest_snapshot,
    capture_account_snapshot,
)


# ---------------------------------------------------------------------------
# Helper to seed test data
# ---------------------------------------------------------------------------


async def _create_user(db, email="test@example.com"):
    """Create a test user."""
    user = User(
        email=email,
        hashed_password="hashed",
        is_active=True,
    )
    db.add(user)
    await db.flush()
    return user


async def _create_account(db, user_id, name="Test CEX", account_type="cex",
                          is_paper=False, is_active=True):
    """Create a test account."""
    account = Account(
        user_id=user_id,
        name=name,
        type=account_type,
        is_paper_trading=is_paper,
        is_active=is_active,
    )
    db.add(account)
    await db.flush()
    return account


async def _create_snapshot(db, account_id, user_id, date, btc_val, usd_val,
                           usd_portion=None, btc_portion=None):
    """Create a test snapshot."""
    snap = AccountValueSnapshot(
        account_id=account_id,
        user_id=user_id,
        snapshot_date=date,
        total_value_btc=btc_val,
        total_value_usd=usd_val,
        usd_portion_usd=usd_portion,
        btc_portion_btc=btc_portion,
    )
    db.add(snap)
    await db.flush()
    return snap


# ---------------------------------------------------------------------------
# get_account_value_history
# ---------------------------------------------------------------------------


class TestGetAccountValueHistory:
    """Tests for get_account_value_history()"""

    @pytest.mark.asyncio
    async def test_returns_snapshots_for_user(self, db_session):
        """Happy path: returns snapshots ordered by date."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        date1 = utcnow() - timedelta(days=30)
        date2 = utcnow() - timedelta(days=29)
        await _create_snapshot(db_session, acct.id, user.id, date1, 1.0, 50000.0)
        await _create_snapshot(db_session, acct.id, user.id, date2, 1.1, 55000.0)
        await db_session.commit()

        result = await get_account_value_history(db_session, user.id, days=365)

        assert len(result) == 2
        assert len(result[0]["date"]) == 10  # YYYY-MM-DD format
        assert len(result[1]["date"]) == 10
        assert result[0]["total_value_btc"] == pytest.approx(1.0)
        assert result[1]["total_value_usd"] == pytest.approx(55000.0)

    @pytest.mark.asyncio
    async def test_filters_by_days(self, db_session):
        """Edge case: only snapshots within the day limit are returned."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        old_date = utcnow() - timedelta(days=400)
        recent_date = utcnow() - timedelta(days=10)
        await _create_snapshot(db_session, acct.id, user.id, old_date, 1.0, 50000.0)
        await _create_snapshot(db_session, acct.id, user.id, recent_date, 1.1, 55000.0)
        await db_session.commit()

        result = await get_account_value_history(db_session, user.id, days=30)

        assert len(result) == 1
        assert result[0]["total_value_btc"] == pytest.approx(1.1)

    @pytest.mark.asyncio
    async def test_excludes_paper_trading_by_default(self, db_session):
        """Edge case: paper trading accounts excluded by default."""
        user = await _create_user(db_session)
        real_acct = await _create_account(db_session, user.id, name="Real", is_paper=False)
        paper_acct = await _create_account(db_session, user.id, name="Paper", is_paper=True)
        date = utcnow() - timedelta(days=30)
        await _create_snapshot(db_session, real_acct.id, user.id, date, 1.0, 50000.0)
        await _create_snapshot(db_session, paper_acct.id, user.id, date, 10.0, 500000.0)
        await db_session.commit()

        result = await get_account_value_history(
            db_session, user.id, days=365, include_paper_trading=False
        )

        assert len(result) == 1
        assert result[0]["total_value_btc"] == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_includes_paper_trading_when_requested(self, db_session):
        """Edge case: paper trading included when flag is True."""
        user = await _create_user(db_session)
        real_acct = await _create_account(db_session, user.id, name="Real", is_paper=False)
        paper_acct = await _create_account(db_session, user.id, name="Paper", is_paper=True)
        date = utcnow() - timedelta(days=30)
        await _create_snapshot(db_session, real_acct.id, user.id, date, 1.0, 50000.0)
        await _create_snapshot(db_session, paper_acct.id, user.id, date, 10.0, 500000.0)
        await db_session.commit()

        result = await get_account_value_history(
            db_session, user.id, days=365, include_paper_trading=True
        )

        # Both accounts' snapshots are on the same date, so they should be aggregated
        assert len(result) == 1
        assert result[0]["total_value_btc"] == pytest.approx(11.0)

    @pytest.mark.asyncio
    async def test_single_account_mode(self, db_session):
        """Happy path: filter by specific account_id returns only that account."""
        user = await _create_user(db_session)
        acct1 = await _create_account(db_session, user.id, name="Acct1")
        acct2 = await _create_account(db_session, user.id, name="Acct2")
        date = utcnow() - timedelta(days=30)
        await _create_snapshot(db_session, acct1.id, user.id, date, 1.0, 50000.0)
        await _create_snapshot(db_session, acct2.id, user.id, date, 2.0, 100000.0)
        await db_session.commit()

        result = await get_account_value_history(
            db_session, user.id, days=365, account_id=acct1.id
        )

        assert len(result) == 1
        assert result[0]["total_value_btc"] == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_no_snapshots_returns_empty(self, db_session):
        """Failure: no snapshots for user returns empty list."""
        user = await _create_user(db_session)
        await db_session.commit()

        result = await get_account_value_history(db_session, user.id)
        assert result == []


# ---------------------------------------------------------------------------
# get_latest_snapshot
# ---------------------------------------------------------------------------


class TestGetLatestSnapshot:
    """Tests for get_latest_snapshot()"""

    @pytest.mark.asyncio
    async def test_returns_most_recent_snapshot(self, db_session):
        """Happy path: returns the latest snapshot."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        date1 = utcnow() - timedelta(days=30)
        date2 = utcnow() - timedelta(days=29)
        await _create_snapshot(db_session, acct.id, user.id, date1, 1.0, 50000.0)
        await _create_snapshot(db_session, acct.id, user.id, date2, 1.5, 75000.0)
        await db_session.commit()

        result = await get_latest_snapshot(db_session, user.id)

        assert result != {}
        assert result["date"] == date2.strftime("%Y-%m-%d")
        assert result["total_value_btc"] == pytest.approx(1.5)
        assert result["total_value_usd"] == pytest.approx(75000.0)

    @pytest.mark.asyncio
    async def test_no_snapshots_returns_empty_dict(self, db_session):
        """Failure: no snapshots returns empty dict."""
        user = await _create_user(db_session)
        await db_session.commit()

        result = await get_latest_snapshot(db_session, user.id)
        assert result == {}

    @pytest.mark.asyncio
    async def test_excludes_paper_trading_by_default(self, db_session):
        """Edge case: paper trading excluded from latest snapshot."""
        user = await _create_user(db_session)
        paper_acct = await _create_account(db_session, user.id, name="Paper", is_paper=True)
        date = utcnow() - timedelta(days=30)
        await _create_snapshot(db_session, paper_acct.id, user.id, date, 10.0, 500000.0)
        await db_session.commit()

        result = await get_latest_snapshot(db_session, user.id, include_paper_trading=False)
        assert result == {}


# ---------------------------------------------------------------------------
# capture_account_snapshot
# ---------------------------------------------------------------------------


class TestCaptureAccountSnapshot:
    """Tests for capture_account_snapshot()"""

    @pytest.mark.asyncio
    async def test_capture_paper_trading_snapshot(self, db_session):
        """Happy path: paper trading account creates snapshot via exchange client."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id, name="Paper", is_paper=True)
        await db_session.commit()

        mock_client = AsyncMock()
        mock_client.calculate_aggregate_btc_value = AsyncMock(return_value=2.5)
        mock_client.calculate_aggregate_usd_value = AsyncMock(return_value=125000.0)
        mock_client.get_current_price = AsyncMock(return_value=130000.0)

        # calculate_market_budget drives the portions (by-quote-currency view)
        async def quote_value_side_effect(currency, bypass_cache=False):
            return {"BTC": 0.5, "USD": 60000.0}.get(currency, 0.0)
        mock_client.calculate_market_budget = AsyncMock(
            side_effect=quote_value_side_effect
        )

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=mock_client,
        ):
            result = await capture_account_snapshot(db_session, acct)

        assert result is True

        # Verify snapshot was created with portion values
        snaps = (await db_session.execute(
            select(AccountValueSnapshot).where(
                AccountValueSnapshot.account_id == acct.id
            )
        )).scalars().all()
        assert len(snaps) == 1
        assert snaps[0].total_value_btc == pytest.approx(2.5)
        assert snaps[0].total_value_usd == pytest.approx(125000.0)
        # Portions come from calculate_market_budget
        assert snaps[0].usd_portion_usd == pytest.approx(60000.0)
        assert snaps[0].btc_portion_btc == pytest.approx(0.5)

    @pytest.mark.asyncio
    async def test_capture_paper_trading_no_client(self, db_session):
        """Failure: no exchange client returns False."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id, name="Paper", is_paper=True)
        await db_session.commit()

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=None,
        ):
            result = await capture_account_snapshot(db_session, acct)

        assert result is False

    @pytest.mark.asyncio
    async def test_capture_unknown_account_type(self, db_session):
        """Failure: unknown account type returns False."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id, name="Unknown", account_type="unknown")
        acct.is_paper_trading = False
        await db_session.commit()

        # Mock portfolio services to avoid import errors
        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
        ):
            result = await capture_account_snapshot(db_session, acct)

        assert result is False

    @pytest.mark.asyncio
    async def test_capture_updates_existing_snapshot(self, db_session):
        """Append-only vintages (Phase 0): a same-day re-capture INSERTs a new
        row and leaves the first capture's values untouched (was: updated in
        place). Full vintage assertions live in test_snapshot_vintages.py."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id, name="Paper", is_paper=True)
        await db_session.commit()

        mock_client = AsyncMock()
        mock_client.calculate_aggregate_btc_value = AsyncMock(return_value=1.0)
        mock_client.calculate_aggregate_usd_value = AsyncMock(return_value=50000.0)
        mock_client.get_current_price = AsyncMock(return_value=100000.0)
        mock_client.calculate_market_budget = AsyncMock(
            side_effect=lambda c, bypass_cache=False: {"BTC": 0.0, "USD": 50000.0}.get(c, 0.0)
        )

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=mock_client,
        ):
            # First capture
            await capture_account_snapshot(db_session, acct)

        # Update mock values
        mock_client.calculate_aggregate_btc_value = AsyncMock(return_value=2.0)
        mock_client.calculate_aggregate_usd_value = AsyncMock(return_value=100000.0)
        mock_client.calculate_market_budget = AsyncMock(
            side_effect=lambda c, bypass_cache=False: {"BTC": 0.0, "USD": 100000.0}.get(c, 0.0)
        )

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=mock_client,
        ):
            # Second capture same day
            await capture_account_snapshot(db_session, acct)

        # Two vintages now exist: the first capture is preserved unchanged
        # and the second capture is its own row.
        snaps = (await db_session.execute(
            select(AccountValueSnapshot).where(
                AccountValueSnapshot.account_id == acct.id
            ).order_by(AccountValueSnapshot.id)
        )).scalars().all()
        assert len(snaps) == 2
        assert snaps[0].total_value_btc == pytest.approx(1.0)
        assert snaps[0].usd_portion_usd == pytest.approx(50000.0)
        assert snaps[1].total_value_btc == pytest.approx(2.0)
        assert snaps[1].usd_portion_usd == pytest.approx(100000.0)

    @pytest.mark.asyncio
    async def test_capture_exception_returns_false(self, db_session):
        """Failure: exception during capture returns False."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id, name="Paper", is_paper=True)
        await db_session.commit()

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            side_effect=RuntimeError("Connection failed"),
        ):
            result = await capture_account_snapshot(db_session, acct)

        assert result is False

    @pytest.mark.asyncio
    async def test_capture_cex_stores_portion_values(self, db_session):
        """Happy path: CEX account stores portion values from balance breakdown."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id, name="CEX", is_paper=False)
        await db_session.commit()

        mock_portfolio = {
            "total_btc_value": 3.0,
            "total_usd_value": 150000.0,
            "balance_breakdown": {
                "usd": {"total": 40000.0},
                "usdc": {"total": 15000.0},
                "btc": {"total": 1.2},
            },
        }

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
        ), patch(
            "app.services.portfolio_fetch_service.get_cex_portfolio",
            new_callable=AsyncMock,
            return_value=mock_portfolio,
        ):
            result = await capture_account_snapshot(db_session, acct)

        assert result is True

        snaps = (await db_session.execute(
            select(AccountValueSnapshot).where(
                AccountValueSnapshot.account_id == acct.id
            )
        )).scalars().all()
        assert len(snaps) == 1
        assert snaps[0].usd_portion_usd == pytest.approx(55000.0)  # 40k + 15k
        assert snaps[0].btc_portion_btc == pytest.approx(1.2)

    @pytest.mark.asyncio
    async def test_capture_dex_has_null_portions(self, db_session):
        """Edge case: DEX accounts get null portion values."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id, name="DEX", account_type="dex")
        await db_session.commit()

        mock_portfolio = {
            "total_btc_value": 0.5,
            "total_usd_value": 25000.0,
        }

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
        ), patch(
            "app.services.portfolio_fetch_service.get_dex_portfolio",
            new_callable=AsyncMock,
            return_value=mock_portfolio,
        ):
            result = await capture_account_snapshot(db_session, acct)

        assert result is True

        snaps = (await db_session.execute(
            select(AccountValueSnapshot).where(
                AccountValueSnapshot.account_id == acct.id
            )
        )).scalars().all()
        assert len(snaps) == 1
        assert snaps[0].usd_portion_usd is None
        assert snaps[0].btc_portion_btc is None

    @pytest.mark.asyncio
    async def test_paper_btc_portion_includes_open_position_value(self, db_session):
        """BTC portion must use calculate_market_budget, not just free BTC balance.

        When BTC-quote bots deploy BTC to buy altcoins, the free BTC balance
        decreases but the open position values make up for it. btc_portion_btc
        should reflect the aggregate (free BTC + position values), not just
        the shrinking free balance.
        """
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id, name="Paper", is_paper=True)
        await db_session.commit()

        mock_client = AsyncMock()
        mock_client.calculate_aggregate_btc_value = AsyncMock(return_value=0.5)
        mock_client.calculate_aggregate_usd_value = AsyncMock(return_value=40000.0)
        mock_client.get_current_price = AsyncMock(return_value=80000.0)
        # calculate_market_budget returns per-market deployment values:
        # BTC market: 0.1 free + 0.4 in open ETH-BTC positions = 0.5 BTC total
        # USD market: $40,000 free USD (no open USD positions)

        async def quote_value_side_effect(currency, bypass_cache=False):
            return {"BTC": 0.5, "USD": 40000.0}.get(currency, 0.0)
        mock_client.calculate_market_budget = AsyncMock(
            side_effect=quote_value_side_effect
        )
        # Free BTC balance is only 0.1 (rest is deployed in open positions)
        mock_client.get_all_balances = AsyncMock(return_value={"BTC": 0.1, "USD": 40000.0})

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=mock_client,
        ):
            result = await capture_account_snapshot(db_session, acct)

        assert result is True

        snaps = (await db_session.execute(
            select(AccountValueSnapshot).where(
                AccountValueSnapshot.account_id == acct.id
            )
        )).scalars().all()
        assert len(snaps) == 1
        # btc_portion must be 0.5 (aggregate), NOT 0.1 (just free BTC)
        assert snaps[0].btc_portion_btc == pytest.approx(0.5), (
            f"Expected btc_portion_btc=0.5 (aggregate_quote_value), "
            f"got {snaps[0].btc_portion_btc} (just free BTC balance — bug!)"
        )
        # usd_portion must come from calculate_market_budget("USD")
        assert snaps[0].usd_portion_usd == pytest.approx(40000.0)


# ---------------------------------------------------------------------------
# Portion fields in history queries
# ---------------------------------------------------------------------------


class TestPortionFieldsInHistory:
    """Tests for portion fields in get_account_value_history()"""

    @pytest.mark.asyncio
    async def test_history_returns_portion_fields(self, db_session):
        """Happy path: snapshots with portion data include them in response."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        date = utcnow() - timedelta(days=5)
        await _create_snapshot(
            db_session, acct.id, user.id, date, 2.0, 100000.0,
            usd_portion=60000.0, btc_portion=0.8
        )
        await db_session.commit()

        result = await get_account_value_history(db_session, user.id, days=30)

        assert len(result) == 1
        assert result[0]["usd_portion_usd"] == pytest.approx(60000.0)
        assert result[0]["btc_portion_btc"] == pytest.approx(0.8)

    @pytest.mark.asyncio
    async def test_history_returns_null_for_old_snapshots(self, db_session):
        """Edge case: pre-migration snapshots return null portion fields."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        date = utcnow() - timedelta(days=5)
        await _create_snapshot(db_session, acct.id, user.id, date, 1.0, 50000.0)
        await db_session.commit()

        result = await get_account_value_history(db_session, user.id, days=30)

        assert len(result) == 1
        assert result[0]["usd_portion_usd"] is None
        assert result[0]["btc_portion_btc"] is None

    @pytest.mark.asyncio
    async def test_aggregation_sums_portions_across_accounts(self, db_session):
        """Happy path: aggregated mode sums portions across accounts."""
        user = await _create_user(db_session)
        acct1 = await _create_account(db_session, user.id, name="Acct1")
        acct2 = await _create_account(db_session, user.id, name="Acct2")
        date = utcnow() - timedelta(days=5)
        await _create_snapshot(
            db_session, acct1.id, user.id, date, 1.0, 50000.0,
            usd_portion=30000.0, btc_portion=0.5
        )
        await _create_snapshot(
            db_session, acct2.id, user.id, date, 2.0, 100000.0,
            usd_portion=70000.0, btc_portion=1.0
        )
        await db_session.commit()

        result = await get_account_value_history(db_session, user.id, days=30)

        assert len(result) == 1
        assert result[0]["total_value_btc"] == pytest.approx(3.0)
        assert result[0]["total_value_usd"] == pytest.approx(150000.0)
        assert result[0]["usd_portion_usd"] == pytest.approx(100000.0)
        assert result[0]["btc_portion_btc"] == pytest.approx(1.5)

    @pytest.mark.asyncio
    async def test_single_account_returns_portion_fields(self, db_session):
        """Happy path: single-account mode includes portion fields."""
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        date = utcnow() - timedelta(days=5)
        await _create_snapshot(
            db_session, acct.id, user.id, date, 1.5, 75000.0,
            usd_portion=45000.0, btc_portion=0.3
        )
        await db_session.commit()

        result = await get_account_value_history(
            db_session, user.id, days=30, account_id=acct.id
        )

        assert len(result) == 1
        assert result[0]["usd_portion_usd"] == pytest.approx(45000.0)
        assert result[0]["btc_portion_btc"] == pytest.approx(0.3)


@pytest.mark.asyncio
async def test_snapshot_job_swallows_cancellederror_on_shutdown():
    """Regression: a CancelledError (app shutdown mid retry-backoff) must NOT
    surface as a job failure/traceback — the scheduled job returns quietly."""
    import asyncio
    import types
    from app.services.account import account_snapshot_service as svc

    user = types.SimpleNamespace(id=1, is_active=True)
    mock_db = AsyncMock()
    mock_db.execute = AsyncMock(return_value=types.SimpleNamespace(
        scalars=lambda: types.SimpleNamespace(all=lambda: [user])))

    class _SM:
        async def __aenter__(self):
            return mock_db

        async def __aexit__(self, *a):
            return False

    with patch.object(svc, "capture_all_account_snapshots",
                      AsyncMock(side_effect=asyncio.CancelledError())):
        # Must complete without propagating the CancelledError.
        await svc.run_account_snapshot_once(session_maker=lambda: _SM())
