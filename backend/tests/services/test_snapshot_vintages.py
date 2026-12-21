"""
Phase 0 (trade-hold foundations): immutable append-only snapshot vintages.

Proves:
- (a) two captures in one day produce two rows; the first row's values are
  unchanged after the second capture (the S7 Friday-again defect: the morning
  vintage used to be overwritten in place).
- (b) report-path readers return the SECOND (latest-created) vintage for a
  date, and surface its created_at as the balance vintage.
- (c) captures on two different days resolve per-date correctly.
- (d) compute_expense_coverage echoes balance_as_of when passed and is
  None otherwise.
"""

import pytest
from datetime import datetime
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.models import Account, AccountValueSnapshot, User
from app.services.account.account_snapshot_service import (
    capture_account_snapshot,
    get_account_value_history,
)
from app.services.expense_service import compute_expense_coverage
from app.services.reports.report_data_gathering import _get_account_value_at


async def _create_user(db, email="vintage@example.com"):
    user = User(email=email, hashed_password="hashed", is_active=True)
    db.add(user)
    await db.flush()
    return user


async def _create_account(db, user_id, name="Paper", is_paper=True):
    account = Account(
        user_id=user_id, name=name, type="cex",
        is_paper_trading=is_paper, is_active=True,
    )
    db.add(account)
    await db.flush()
    return account


async def _create_snapshot(db, account_id, user_id, date, usd, created_at, btc=0.0):
    snap = AccountValueSnapshot(
        account_id=account_id,
        user_id=user_id,
        snapshot_date=date,
        total_value_btc=btc,
        total_value_usd=usd,
        created_at=created_at,
    )
    db.add(snap)
    await db.flush()
    return snap


def _paper_client(usd_value, btc_value=1.0):
    client = AsyncMock()
    client.calculate_aggregate_btc_value = AsyncMock(return_value=btc_value)
    client.calculate_aggregate_usd_value = AsyncMock(return_value=usd_value)
    client.get_current_price = AsyncMock(return_value=100000.0)
    client.calculate_market_budget = AsyncMock(
        side_effect=lambda c, bypass_cache=False: {"BTC": 0.0, "USD": usd_value}.get(c, 0.0)
    )
    return client


class TestCaptureAppendOnly:
    """(a) Every capture INSERTs a new vintage; no capture updates a row."""

    @pytest.mark.asyncio
    async def test_two_captures_same_day_produce_two_rows_first_unchanged(self, db_session):
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        await db_session.commit()

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=_paper_client(6000.0),
        ):
            assert await capture_account_snapshot(db_session, acct) is True

        with patch(
            "app.services.account.account_snapshot_service.get_exchange_client_for_account",
            new_callable=AsyncMock,
            return_value=_paper_client(3620.0, btc_value=0.5),
        ):
            assert await capture_account_snapshot(db_session, acct) is True

        snaps = (await db_session.execute(
            select(AccountValueSnapshot)
            .where(AccountValueSnapshot.account_id == acct.id)
            .order_by(AccountValueSnapshot.id)
        )).scalars().all()
        assert len(snaps) == 2
        # The morning vintage survives the afternoon re-capture untouched.
        assert snaps[0].total_value_usd == pytest.approx(6000.0)
        assert snaps[0].total_value_btc == pytest.approx(1.0)
        assert snaps[1].total_value_usd == pytest.approx(3620.0)
        assert snaps[1].total_value_btc == pytest.approx(0.5)
        assert snaps[0].snapshot_date == snaps[1].snapshot_date


class TestReadersPickLatestVintage:
    """(b) Report readers return the latest-created vintage for a date."""

    @pytest.mark.asyncio
    async def test_get_account_value_at_single_account_returns_second_capture(self, db_session):
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        day = datetime(2025, 1, 15)
        morning = datetime(2025, 1, 15, 6, 5)
        afternoon = datetime(2025, 1, 15, 15, 0)
        await _create_snapshot(db_session, acct.id, user.id, day, 4320.0, morning)
        await _create_snapshot(db_session, acct.id, user.id, day, 3620.0, afternoon)
        await db_session.commit()

        result = await _get_account_value_at(
            db_session, user_id=user.id, account_id=acct.id,
            at_date=datetime(2025, 1, 15, 23, 59),
        )
        assert result["usd"] == pytest.approx(3620.0)
        assert result["snapshot_created_at"] == afternoon

    @pytest.mark.asyncio
    async def test_get_account_value_at_all_accounts_sums_latest_vintage_only(self, db_session):
        user = await _create_user(db_session)
        acct1 = await _create_account(db_session, user.id, name="A1", is_paper=False)
        acct2 = await _create_account(db_session, user.id, name="A2", is_paper=False)
        day = datetime(2025, 1, 15)
        await _create_snapshot(
            db_session, acct1.id, user.id, day, 4320.0, datetime(2025, 1, 15, 6, 5))
        await _create_snapshot(
            db_session, acct1.id, user.id, day, 3620.0, datetime(2025, 1, 15, 15, 0))
        await _create_snapshot(
            db_session, acct2.id, user.id, day, 500.0, datetime(2025, 1, 15, 6, 5))
        await db_session.commit()

        result = await _get_account_value_at(
            db_session, user_id=user.id, account_id=None,
            at_date=datetime(2025, 1, 15, 23, 59),
        )
        # Latest vintage per account only: 3620 + 500, never 4320 + 3620 + 500.
        assert result["usd"] == pytest.approx(4120.0)
        assert result["snapshot_created_at"] == datetime(2025, 1, 15, 15, 0)

    @pytest.mark.asyncio
    async def test_trading_metrics_vintage_uses_latest_capture_and_surfaces_as_of(self, db_session):
        from app.services.reports.report_data_service import (
            get_user_trading_metrics_vintage,
        )

        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        day = datetime(2025, 1, 15)
        afternoon = datetime(2025, 1, 15, 15, 0)
        await _create_snapshot(
            db_session, acct.id, user.id, day, 4320.0, datetime(2025, 1, 15, 6, 5))
        await _create_snapshot(db_session, acct.id, user.id, day, 3620.0, afternoon)
        await db_session.commit()

        _annual_pct, balance, balance_as_of = await get_user_trading_metrics_vintage(
            db_session, user.id, account_id=acct.id
        )
        assert balance == pytest.approx(3620.0)
        assert balance_as_of == afternoon


class TestPerDateResolution:
    """(c) Captures on different days resolve per-date correctly."""

    @pytest.mark.asyncio
    async def test_two_days_resolve_per_date(self, db_session):
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        day1 = datetime(2025, 1, 14)
        day2 = datetime(2025, 1, 15)
        await _create_snapshot(
            db_session, acct.id, user.id, day1, 6000.0, datetime(2025, 1, 14, 6, 5))
        await _create_snapshot(
            db_session, acct.id, user.id, day1, 5500.0, datetime(2025, 1, 14, 18, 0))
        await _create_snapshot(
            db_session, acct.id, user.id, day2, 3620.0, datetime(2025, 1, 15, 6, 5))
        await db_session.commit()

        at_day1 = await _get_account_value_at(
            db_session, user_id=user.id, account_id=acct.id,
            at_date=datetime(2025, 1, 14, 23, 59),
        )
        at_day2 = await _get_account_value_at(
            db_session, user_id=user.id, account_id=acct.id,
            at_date=datetime(2025, 1, 15, 23, 59),
        )
        assert at_day1["usd"] == pytest.approx(5500.0)
        assert at_day2["usd"] == pytest.approx(3620.0)

    @pytest.mark.asyncio
    async def test_history_returns_one_row_per_date_with_latest_values(self, db_session):
        user = await _create_user(db_session)
        acct = await _create_account(db_session, user.id)
        day1 = datetime(2025, 1, 14)
        day2 = datetime(2025, 1, 15)
        await _create_snapshot(
            db_session, acct.id, user.id, day1, 6000.0, datetime(2025, 1, 14, 6, 5))
        await _create_snapshot(
            db_session, acct.id, user.id, day1, 5500.0, datetime(2025, 1, 14, 18, 0))
        await _create_snapshot(
            db_session, acct.id, user.id, day2, 3620.0, datetime(2025, 1, 15, 6, 5))
        await db_session.commit()

        history = await get_account_value_history(
            db_session, user.id, days=3650, account_id=acct.id
        )
        assert len(history) == 2
        by_date = {row["date"]: row for row in history}
        assert by_date[day1.strftime("%Y-%m-%d")]["total_value_usd"] == pytest.approx(5500.0)
        assert by_date[day2.strftime("%Y-%m-%d")]["total_value_usd"] == pytest.approx(3620.0)


class TestCoverageBalanceAsOf:
    """(d) compute_expense_coverage echoes the balance vintage."""

    def test_balance_as_of_echoed_when_supplied(self):
        as_of = datetime(2025, 1, 15, 15, 0)
        result = compute_expense_coverage(
            [], "monthly", 1000.0, 0.0, balance_as_of=as_of
        )
        assert result["balance_as_of"] == as_of

    def test_balance_as_of_none_when_not_supplied(self):
        result = compute_expense_coverage([], "monthly", 1000.0, 0.0)
        assert result["balance_as_of"] is None
