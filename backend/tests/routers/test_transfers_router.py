"""
Tests for backend/app/routers/transfers_router.py

Covers:
- POST /api/transfers/sync — trigger sync
- GET /api/transfers — list with filtering
- POST /api/transfers — manual creation
- DELETE /api/transfers/{id} — deletion
- GET /api/transfers/summary — deposit/withdrawal summary
- GET /api/transfers/recent-summary — last 30 days
"""

import pytest
from app.utils.timeutil import utcnow
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from app.models import Account, AccountTransfer, User
from app.models.sharing import AccountMembership


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
async def transfers_user(db_session):
    """Create a user with an account for transfer tests."""
    user = User(
        email="transfers_test@example.com",
        hashed_password="hashed",
        display_name="Transfer Tester",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    account = Account(
        user_id=user.id,
        name="Test Account",
        type="cex",
        exchange="coinbase",
        is_active=True,
    )
    db_session.add(account)
    await db_session.flush()

    return user, account


@pytest.fixture
async def sample_transfers(db_session, transfers_user):
    """Create sample transfer records for query tests."""
    user, account = transfers_user

    transfers = []
    # 3 deposits, 2 withdrawals
    for i in range(3):
        t = AccountTransfer(
            user_id=user.id,
            account_id=account.id,
            transfer_type="deposit",
            amount=100.0 * (i + 1),
            currency="USD",
            amount_usd=100.0 * (i + 1),
            occurred_at=datetime(2026, 1, 10 + i),
            source="coinbase_api",
        )
        transfers.append(t)

    for i in range(2):
        t = AccountTransfer(
            user_id=user.id,
            account_id=account.id,
            transfer_type="withdrawal",
            amount=50.0 * (i + 1),
            currency="USD",
            amount_usd=50.0 * (i + 1),
            occurred_at=datetime(2026, 1, 15 + i),
            source="manual",
        )
        transfers.append(t)

    db_session.add_all(transfers)
    await db_session.flush()
    return user, account, transfers


# =============================================================================
# POST /api/transfers/sync
# =============================================================================


class TestSyncTransfers:
    """Tests for POST /api/transfers/sync"""

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.sync_all_user_transfers", new_callable=AsyncMock)
    async def test_sync_returns_count(self, mock_sync, db_session, transfers_user):
        """Happy path: returns new transfer count."""
        from app.routers.transfers_router import sync_transfers

        user, _ = transfers_user
        mock_sync.return_value = 5

        result = await sync_transfers(db=db_session, current_user=user)
        assert result["status"] == "ok"
        assert result["new_transfers"] == 5
        mock_sync.assert_awaited_once_with(db_session, user.id)

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.sync_all_user_transfers", new_callable=AsyncMock)
    async def test_sync_zero_new_transfers(self, mock_sync, db_session, transfers_user):
        """Edge case: no new transfers found."""
        from app.routers.transfers_router import sync_transfers

        user, _ = transfers_user
        mock_sync.return_value = 0

        result = await sync_transfers(db=db_session, current_user=user)
        assert result["status"] == "ok"
        assert result["new_transfers"] == 0

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.sync_all_user_transfers", new_callable=AsyncMock)
    async def test_sync_failure_raises_500(self, mock_sync, db_session, transfers_user):
        """Failure: sync service error raises HTTPException 500."""
        from fastapi import HTTPException
        from app.routers.transfers_router import sync_transfers

        user, _ = transfers_user
        mock_sync.side_effect = Exception("Coinbase API down")

        with pytest.raises(HTTPException) as exc_info:
            await sync_transfers(db=db_session, current_user=user)
        assert exc_info.value.status_code == 500


# =============================================================================
# GET /api/transfers
# =============================================================================


class TestListTransfers:
    """Tests for GET /api/transfers (list with filtering)"""

    @pytest.mark.asyncio
    async def test_list_all_transfers(self, db_session, sample_transfers):
        """Happy path: returns all transfers for the user."""
        from app.routers.transfers_router import list_transfers

        user, account, transfers = sample_transfers
        result = await list_transfers(
            start=None, end=None, account_id=None,
            limit=100, offset=0, db=db_session, current_user=user,
        )
        assert result["total"] == 5
        assert len(result["transfers"]) == 5

    @pytest.mark.asyncio
    async def test_list_transfers_with_date_filter(self, db_session, sample_transfers):
        """Edge case: date range filtering narrows results."""
        from app.routers.transfers_router import list_transfers

        user, _, _ = sample_transfers
        result = await list_transfers(
            start="2026-01-14", end="2026-01-16",
            account_id=None, limit=100, offset=0,
            db=db_session, current_user=user,
        )
        # Only transfers on Jan 15 and Jan 16 fall in this range
        assert result["total"] >= 1

    @pytest.mark.asyncio
    async def test_list_transfers_with_account_filter(self, db_session, sample_transfers):
        """Edge case: account_id filtering."""
        from app.routers.transfers_router import list_transfers

        user, account, _ = sample_transfers
        result = await list_transfers(
            start=None, end=None, account_id=account.id,
            limit=100, offset=0, db=db_session, current_user=user,
        )
        assert result["total"] == 5

    @pytest.mark.asyncio
    async def test_list_transfers_pagination(self, db_session, sample_transfers):
        """Edge case: limit and offset pagination."""
        from app.routers.transfers_router import list_transfers

        user, _, _ = sample_transfers
        result = await list_transfers(
            start=None, end=None, account_id=None,
            limit=2, offset=0, db=db_session, current_user=user,
        )
        assert result["total"] == 5
        assert len(result["transfers"]) == 2

    @pytest.mark.asyncio
    async def test_list_transfers_invalid_start_date(self, db_session, transfers_user):
        """Failure: invalid start date returns 400."""
        from fastapi import HTTPException
        from app.routers.transfers_router import list_transfers

        user, _ = transfers_user
        with pytest.raises(HTTPException) as exc_info:
            await list_transfers(
                start="not-a-date", end=None, account_id=None,
                limit=100, offset=0, db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_list_transfers_invalid_end_date(self, db_session, transfers_user):
        """Failure: invalid end date returns 400."""
        from fastapi import HTTPException
        from app.routers.transfers_router import list_transfers

        user, _ = transfers_user
        with pytest.raises(HTTPException) as exc_info:
            await list_transfers(
                start=None, end="bad-date", account_id=None,
                limit=100, offset=0, db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_list_transfers_empty_result(self, db_session, transfers_user):
        """Edge case: no transfers returns empty list."""
        from app.routers.transfers_router import list_transfers

        user, _ = transfers_user
        result = await list_transfers(
            start=None, end=None, account_id=None,
            limit=100, offset=0, db=db_session, current_user=user,
        )
        assert result["total"] == 0
        assert result["transfers"] == []

    @pytest.mark.asyncio
    async def test_list_transfers_isolation(self, db_session, sample_transfers):
        """Security: user cannot see other user's transfers."""
        from app.routers.transfers_router import list_transfers

        other_user = User(
            email="other_transfers@example.com",
            hashed_password="hashed",
            display_name="Other",
            is_active=True,
        )
        db_session.add(other_user)
        await db_session.flush()

        result = await list_transfers(
            start=None, end=None, account_id=None,
            limit=100, offset=0, db=db_session, current_user=other_user,
        )
        assert result["total"] == 0


# =============================================================================
# POST /api/transfers (manual create)
# =============================================================================


class TestCreateManualTransfer:
    """Tests for POST /api/transfers (manual creation)"""

    @pytest.mark.asyncio
    async def test_create_manual_deposit(self, db_session, transfers_user):
        """Happy path: create a manual deposit."""
        from app.routers.transfers_router import (
            create_manual_transfer, ManualTransferCreate,
        )

        user, account = transfers_user
        body = ManualTransferCreate(
            account_id=account.id,
            transfer_type="deposit",
            amount=500.0,
            currency="USD",
            amount_usd=500.0,
            occurred_at=datetime(2026, 2, 1),
        )

        result = await create_manual_transfer(
            body=body, db=db_session, current_user=user,
        )
        assert result["transfer_type"] == "deposit"
        assert result["amount"] == 500.0
        assert result["source"] == "manual"
        assert result["id"] is not None

    @pytest.mark.asyncio
    async def test_create_manual_withdrawal(self, db_session, transfers_user):
        """Happy path: create a manual withdrawal."""
        from app.routers.transfers_router import (
            create_manual_transfer, ManualTransferCreate,
        )

        user, account = transfers_user
        body = ManualTransferCreate(
            account_id=account.id,
            transfer_type="withdrawal",
            amount=200.0,
            currency="BTC",
            occurred_at=datetime(2026, 2, 5),
        )

        result = await create_manual_transfer(
            body=body, db=db_session, current_user=user,
        )
        assert result["transfer_type"] == "withdrawal"
        assert result["currency"] == "BTC"
        assert result["amount_usd"] is None

    @pytest.mark.asyncio
    async def test_create_transfer_wrong_account_returns_404(self, db_session, transfers_user):
        """Failure: account not owned by user returns 404."""
        from fastapi import HTTPException
        from app.routers.transfers_router import (
            create_manual_transfer, ManualTransferCreate,
        )

        user, _ = transfers_user
        body = ManualTransferCreate(
            account_id=99999,
            transfer_type="deposit",
            amount=100.0,
            currency="USD",
            occurred_at=datetime(2026, 2, 1),
        )

        with pytest.raises(HTTPException) as exc_info:
            await create_manual_transfer(
                body=body, db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.parametrize("raw,expected", [
        ("2026-09-01T12:30:45+02:00", datetime(2026, 9, 1, 10, 30, 45)),
        ("2026-09-01T12:30:45Z", datetime(2026, 9, 1, 12, 30, 45)),
        ("2026-09-01T12:30:45-05:00", datetime(2026, 9, 1, 17, 30, 45)),
        (1725148800, datetime(2024, 9, 1, 0, 0, 0)),
        ("2026-09-01T12:30:45", datetime(2026, 9, 1, 12, 30, 45)),
    ])
    def test_manual_transfer_schema_normalizes_occurred_at_to_naive_utc(self, raw, expected):
        """Aware inputs (offset, Z, Unix timestamp) become naive UTC at the boundary.

        pydantic parses them as AWARE datetimes; the column is naive UTC and
        asyncpg rejects an aware value, which made the route answer 500.
        """
        from app.routers.transfers_router import ManualTransferCreate

        body = ManualTransferCreate(
            account_id=1, transfer_type="deposit", amount=1.0, currency="USD",
            occurred_at=raw,
        )
        assert body.occurred_at.tzinfo is None
        assert body.occurred_at == expected

    @pytest.mark.asyncio
    async def test_create_manual_transfer_with_offset_datetime_stores_utc(self, db_session, transfers_user):
        """An offset timestamp is stored (and echoed) as naive UTC instead of failing."""
        from app.routers.transfers_router import (
            create_manual_transfer, ManualTransferCreate,
        )

        user, account = transfers_user
        body = ManualTransferCreate(
            account_id=account.id, transfer_type="deposit", amount=5.0, currency="USD",
            occurred_at="2026-09-01T12:30:45+02:00",
        )
        result = await create_manual_transfer(body=body, db=db_session, current_user=user)
        assert result["occurred_at"] == "2026-09-01T10:30:45"

    def test_manual_transfer_schema_rejects_invalid_type(self):
        """Failure: transfer_type must be 'deposit' or 'withdrawal'."""
        from pydantic import ValidationError
        from app.routers.transfers_router import ManualTransferCreate

        with pytest.raises(ValidationError):
            ManualTransferCreate(
                account_id=1,
                transfer_type="refund",
                amount=100.0,
                currency="USD",
                occurred_at=utcnow(),
            )

    def test_manual_transfer_schema_rejects_negative_amount(self):
        """Failure: amount must be > 0."""
        from pydantic import ValidationError
        from app.routers.transfers_router import ManualTransferCreate

        with pytest.raises(ValidationError):
            ManualTransferCreate(
                account_id=1,
                transfer_type="deposit",
                amount=-50.0,
                currency="USD",
                occurred_at=utcnow(),
            )


# =============================================================================
# DELETE /api/transfers/{transfer_id}
# =============================================================================


class TestDeleteTransfer:
    """Tests for DELETE /api/transfers/{transfer_id}"""

    @pytest.mark.asyncio
    async def test_delete_own_transfer(self, db_session, sample_transfers):
        """Happy path: delete a transfer owned by the user."""
        from app.routers.transfers_router import delete_transfer

        user, _, transfers = sample_transfers
        transfer_id = transfers[0].id

        result = await delete_transfer(
            transfer_id=transfer_id, db=db_session, current_user=user,
        )
        assert result["detail"] == "Transfer deleted"

    @pytest.mark.asyncio
    async def test_delete_nonexistent_transfer_returns_404(self, db_session, transfers_user):
        """Failure: non-existent transfer ID returns 404."""
        from fastapi import HTTPException
        from app.routers.transfers_router import delete_transfer

        user, _ = transfers_user
        with pytest.raises(HTTPException) as exc_info:
            await delete_transfer(
                transfer_id=99999, db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_other_users_transfer_returns_404(self, db_session, sample_transfers):
        """Security: cannot delete another user's transfer."""
        from fastapi import HTTPException
        from app.routers.transfers_router import delete_transfer

        _, _, transfers = sample_transfers

        other_user = User(
            email="other_del@example.com",
            hashed_password="hashed",
            is_active=True,
        )
        db_session.add(other_user)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await delete_transfer(
                transfer_id=transfers[0].id, db=db_session, current_user=other_user,
            )
        assert exc_info.value.status_code == 404


# =============================================================================
# GET /api/transfers/summary
# =============================================================================


class TestGetTransferSummary:
    """Tests for GET /api/transfers/summary"""

    @pytest.mark.asyncio
    async def test_summary_with_transfers(self, db_session, sample_transfers):
        """Happy path: correct deposit/withdrawal totals."""
        from app.routers.transfers_router import get_transfer_summary

        user, _, _ = sample_transfers
        result = await get_transfer_summary(
            start=None, end=None, account_id=None,
            db=db_session, current_user=user,
        )
        # Deposits: 100 + 200 + 300 = 600
        assert result["total_deposits_usd"] == 600.0
        # Withdrawals: 50 + 100 = 150
        assert result["total_withdrawals_usd"] == 150.0
        assert result["net_deposits_usd"] == 450.0
        assert result["deposit_count"] == 3
        assert result["withdrawal_count"] == 2

    @pytest.mark.asyncio
    async def test_summary_empty(self, db_session, transfers_user):
        """Edge case: no transfers returns all zeros."""
        from app.routers.transfers_router import get_transfer_summary

        user, _ = transfers_user
        result = await get_transfer_summary(
            start=None, end=None, account_id=None,
            db=db_session, current_user=user,
        )
        assert result["total_deposits_usd"] == 0
        assert result["total_withdrawals_usd"] == 0
        assert result["net_deposits_usd"] == 0
        assert result["deposit_count"] == 0
        assert result["withdrawal_count"] == 0

    @pytest.mark.asyncio
    async def test_summary_invalid_date_returns_400(self, db_session, transfers_user):
        """Failure: invalid date returns 400."""
        from fastapi import HTTPException
        from app.routers.transfers_router import get_transfer_summary

        user, _ = transfers_user
        with pytest.raises(HTTPException) as exc_info:
            await get_transfer_summary(
                start="bad", end=None, account_id=None,
                db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_summary_with_date_filter(self, db_session, sample_transfers):
        """Edge case: date range narrows the summary."""
        from app.routers.transfers_router import get_transfer_summary

        user, _, _ = sample_transfers
        # Only include deposits (Jan 10-12)
        result = await get_transfer_summary(
            start="2026-01-09", end="2026-01-13", account_id=None,
            db=db_session, current_user=user,
        )
        assert result["deposit_count"] == 3
        assert result["withdrawal_count"] == 0


# =============================================================================
# GET /api/transfers/recent-summary
# =============================================================================


class TestGetRecentSummary:
    """Tests for GET /api/transfers/recent-summary"""

    @pytest.mark.asyncio
    async def test_recent_summary_with_recent_transfers(self, db_session, transfers_user):
        """Happy path: returns last 30 days of transfers."""
        from app.routers.transfers_router import get_recent_summary

        user, account = transfers_user

        # Create a recent deposit
        t = AccountTransfer(
            user_id=user.id,
            account_id=account.id,
            transfer_type="deposit",
            amount=1000.0,
            currency="USD",
            amount_usd=1000.0,
            occurred_at=utcnow() - timedelta(days=5),
            source="manual",
        )
        db_session.add(t)
        await db_session.flush()

        result = await get_recent_summary(db=db_session, current_user=user)
        assert result["last_30d_deposit_count"] == 1
        assert result["last_30d_withdrawal_count"] == 0
        assert result["last_30d_net_deposits_usd"] == 1000.0
        assert len(result["transfers"]) == 1

    @pytest.mark.asyncio
    async def test_recent_summary_empty(self, db_session, transfers_user):
        """Edge case: no recent transfers returns empty summary."""
        from app.routers.transfers_router import get_recent_summary

        user, _ = transfers_user
        result = await get_recent_summary(db=db_session, current_user=user)
        assert result["last_30d_deposit_count"] == 0
        assert result["last_30d_withdrawal_count"] == 0
        assert result["last_30d_net_deposits_usd"] == 0
        assert result["transfers"] == []

    @pytest.mark.asyncio
    async def test_recent_summary_excludes_old_transfers(self, db_session, sample_transfers):
        """Edge case: transfers older than 30 days are excluded."""
        from app.routers.transfers_router import get_recent_summary

        user, _, _ = sample_transfers
        # sample_transfers are from Jan 2026, which is > 30 days ago
        result = await get_recent_summary(db=db_session, current_user=user)
        assert result["last_30d_deposit_count"] == 0
        assert result["last_30d_withdrawal_count"] == 0


# =============================================================================
# Shared-account visibility (members see managed-account transfer history)
# =============================================================================


@pytest.fixture
async def shared_account_transfers(db_session):
    """Owner account with transfers, plus a member (shadow) and a stranger.

    Also creates a SECOND owner-owned account (unrelated to the member) used to
    prove the ?account_id query param can't be used to reach out-of-scope data.
    """
    owner = User(
        email="shared_owner@example.com", hashed_password="x",
        display_name="Owner", is_active=True,
    )
    member = User(
        email="shared_member@example.com", hashed_password="x",
        display_name="Member", is_active=True,
    )
    stranger = User(
        email="shared_stranger@example.com", hashed_password="x",
        display_name="Stranger", is_active=True,
    )
    db_session.add_all([owner, member, stranger])
    await db_session.flush()

    account = Account(
        user_id=owner.id, name="Shared Account", type="cex",
        exchange="coinbase", is_active=True,
    )
    # A second account the owner has, with NO membership for `member`.
    private_account = Account(
        user_id=owner.id, name="Private Account", type="cex",
        exchange="coinbase", is_active=True,
    )
    db_session.add_all([account, private_account])
    await db_session.flush()

    db_session.add(AccountMembership(
        account_id=account.id, user_id=member.id, role="shadow",
        invited_by_user_id=owner.id, expires_at=None,
    ))
    await db_session.flush()

    transfers = [
        AccountTransfer(
            user_id=owner.id, account_id=account.id, transfer_type="deposit",
            amount=200.0, currency="USD", amount_usd=200.0,
            occurred_at=datetime(2026, 1, 10), source="coinbase_api",
        ),
        AccountTransfer(
            user_id=owner.id, account_id=account.id, transfer_type="withdrawal",
            amount=50.0, currency="USD", amount_usd=50.0,
            occurred_at=datetime(2026, 1, 12), source="manual",
        ),
        # Lives on the private account — member should never see this one.
        AccountTransfer(
            user_id=owner.id, account_id=private_account.id, transfer_type="deposit",
            amount=999.0, currency="USD", amount_usd=999.0,
            occurred_at=datetime(2026, 1, 11), source="coinbase_api",
        ),
    ]
    db_session.add_all(transfers)
    await db_session.flush()

    return {
        "owner": owner, "member": member, "stranger": stranger,
        "account": account, "private_account": private_account,
    }


class TestSharedAccountListTransfers:
    """GET /api/transfers honors shared-account membership."""

    @pytest.mark.asyncio
    async def test_member_sees_managed_account_transfers(self, db_session, shared_account_transfers):
        """Happy path: a shadow member sees the shared account's transfers."""
        from app.routers.transfers_router import list_transfers

        ctx = shared_account_transfers
        result = await list_transfers(
            start=None, end=None, account_id=None,
            limit=100, offset=0, db=db_session, current_user=ctx["member"],
        )
        # The 2 transfers on the shared account — NOT the private account's.
        assert result["total"] == 2
        acct_ids = {t["account_id"] for t in result["transfers"]}
        assert acct_ids == {ctx["account"].id}

    @pytest.mark.asyncio
    async def test_non_member_sees_nothing(self, db_session, shared_account_transfers):
        """Security: a stranger with no membership sees no transfers."""
        from app.routers.transfers_router import list_transfers

        result = await list_transfers(
            start=None, end=None, account_id=None,
            limit=100, offset=0, db=db_session,
            current_user=shared_account_transfers["stranger"],
        )
        assert result["total"] == 0

    @pytest.mark.asyncio
    async def test_member_account_id_filter_blocks_idor(self, db_session, shared_account_transfers):
        """Security: passing an out-of-scope account_id returns empty (no IDOR)."""
        from app.routers.transfers_router import list_transfers

        ctx = shared_account_transfers
        result = await list_transfers(
            start=None, end=None, account_id=ctx["private_account"].id,
            limit=100, offset=0, db=db_session, current_user=ctx["member"],
        )
        assert result["total"] == 0
        assert result["transfers"] == []

    @pytest.mark.asyncio
    async def test_member_account_id_filter_narrows_to_shared(self, db_session, shared_account_transfers):
        """Happy path: an in-scope account_id narrows correctly for a member."""
        from app.routers.transfers_router import list_transfers

        ctx = shared_account_transfers
        result = await list_transfers(
            start=None, end=None, account_id=ctx["account"].id,
            limit=100, offset=0, db=db_session, current_user=ctx["member"],
        )
        assert result["total"] == 2


class TestSharedAccountRecentSummary:
    """GET /api/transfers/recent-summary honors shared-account membership."""

    @pytest.mark.asyncio
    async def test_member_sees_recent_managed_account_transfers(self, db_session):
        """Happy path: a member sees a shared account's recent transfers."""
        from app.routers.transfers_router import get_recent_summary

        owner = User(email="rs_owner@example.com", hashed_password="x", is_active=True)
        member = User(email="rs_member@example.com", hashed_password="x", is_active=True)
        db_session.add_all([owner, member])
        await db_session.flush()

        account = Account(
            user_id=owner.id, name="RS Shared", type="cex",
            exchange="coinbase", is_active=True,
        )
        db_session.add(account)
        await db_session.flush()

        db_session.add(AccountMembership(
            account_id=account.id, user_id=member.id, role="shadow",
            invited_by_user_id=owner.id, expires_at=None,
        ))
        db_session.add(AccountTransfer(
            user_id=owner.id, account_id=account.id, transfer_type="deposit",
            amount=750.0, currency="USD", amount_usd=750.0,
            occurred_at=utcnow() - timedelta(days=3), source="coinbase_api",
        ))
        await db_session.flush()

        result = await get_recent_summary(db=db_session, current_user=member)
        assert result["last_30d_deposit_count"] == 1
        assert result["last_30d_net_deposits_usd"] == 750.0
        assert len(result["transfers"]) == 1

    @pytest.mark.asyncio
    async def test_non_member_sees_no_recent_transfers(self, db_session):
        """Security: a stranger sees no recent transfers for a private account."""
        from app.routers.transfers_router import get_recent_summary

        owner = User(email="rs_owner2@example.com", hashed_password="x", is_active=True)
        stranger = User(email="rs_stranger@example.com", hashed_password="x", is_active=True)
        db_session.add_all([owner, stranger])
        await db_session.flush()

        account = Account(
            user_id=owner.id, name="RS Private", type="cex",
            exchange="coinbase", is_active=True,
        )
        db_session.add(account)
        await db_session.flush()

        db_session.add(AccountTransfer(
            user_id=owner.id, account_id=account.id, transfer_type="deposit",
            amount=500.0, currency="USD", amount_usd=500.0,
            occurred_at=utcnow() - timedelta(days=2), source="coinbase_api",
        ))
        await db_session.flush()

        result = await get_recent_summary(db=db_session, current_user=stranger)
        assert result["last_30d_deposit_count"] == 0
        assert result["transfers"] == []


class TestRecentSummaryAccountScoping:
    """GET /api/transfers/recent-summary?account_id= scopes to ONE account."""

    async def _two_accounts(self, db_session, tag):
        user = User(email=f"rs_{tag}@example.com", hashed_password="x", is_active=True)
        db_session.add(user)
        await db_session.flush()
        acct_a = Account(user_id=user.id, name="A", type="cex", exchange="coinbase", is_active=True)
        acct_b = Account(user_id=user.id, name="B", type="cex", exchange="coinbase", is_active=True)
        db_session.add_all([acct_a, acct_b])
        await db_session.flush()
        db_session.add_all([
            AccountTransfer(
                user_id=user.id, account_id=acct_a.id, transfer_type="deposit",
                amount=1000.0, currency="USD", amount_usd=1000.0,
                occurred_at=utcnow() - timedelta(days=2), source="coinbase_api",
            ),
            AccountTransfer(
                user_id=user.id, account_id=acct_b.id, transfer_type="deposit",
                amount=50.0, currency="USD", amount_usd=50.0,
                occurred_at=utcnow() - timedelta(days=2), source="coinbase_api",
            ),
        ])
        await db_session.flush()
        return user, acct_a, acct_b

    @pytest.mark.asyncio
    async def test_scoped_to_account_b_excludes_account_a_deposits(self, db_session):
        """Same user, two accounts: account_id=B must not include A's deposits."""
        from app.routers.transfers_router import get_recent_summary

        user, _a, acct_b = await self._two_accounts(db_session, "scope")
        result = await get_recent_summary(account_id=acct_b.id, db=db_session, current_user=user)
        assert result["last_30d_net_deposits_usd"] == 50.0
        assert result["last_30d_deposit_count"] == 1
        assert len(result["transfers"]) == 1

    @pytest.mark.asyncio
    async def test_no_account_id_still_aggregates_all_accounts(self, db_session):
        """Backward compat: omitting account_id keeps the all-accounts total."""
        from app.routers.transfers_router import get_recent_summary

        user, _a, _b = await self._two_accounts(db_session, "noparam")
        result = await get_recent_summary(db=db_session, current_user=user)
        assert result["last_30d_net_deposits_usd"] == 1050.0
        assert result["last_30d_deposit_count"] == 2

    @pytest.mark.asyncio
    async def test_unreadable_account_is_rejected(self, db_session):
        """Security: another user's account id must be 404, not an empty/leaky result."""
        from fastapi import HTTPException
        from app.routers.transfers_router import get_recent_summary

        _owner, acct_a, _b = await self._two_accounts(db_session, "idor_owner")
        stranger = User(email="rs_idor_stranger@example.com", hashed_password="x", is_active=True)
        db_session.add(stranger)
        await db_session.flush()
        with pytest.raises(HTTPException) as exc_info:
            await get_recent_summary(account_id=acct_a.id, db=db_session, current_user=stranger)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_nonexistent_account_is_rejected(self, db_session):
        """Failure: an unknown account id is 404."""
        from fastapi import HTTPException
        from app.routers.transfers_router import get_recent_summary

        user, _a, _b = await self._two_accounts(db_session, "unknown")
        with pytest.raises(HTTPException) as exc_info:
            await get_recent_summary(account_id=999999, db=db_session, current_user=user)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_shared_member_can_scope_to_shared_account(self, db_session):
        """Happy path: a member may scope to an account shared with them."""
        from app.routers.transfers_router import get_recent_summary

        owner, acct_a, _b = await self._two_accounts(db_session, "shared")
        member = User(email="rs_shared_member@example.com", hashed_password="x", is_active=True)
        db_session.add(member)
        await db_session.flush()
        db_session.add(AccountMembership(
            account_id=acct_a.id, user_id=member.id, role="shadow",
            invited_by_user_id=owner.id, expires_at=None,
        ))
        await db_session.flush()
        result = await get_recent_summary(account_id=acct_a.id, db=db_session, current_user=member)
        assert result["last_30d_net_deposits_usd"] == 1000.0


class TestSharedAccountTransferSummary:
    """GET /api/transfers/summary honors shared-account membership."""

    @pytest.mark.asyncio
    async def test_member_summary_includes_managed_account(self, db_session, shared_account_transfers):
        """Happy path: a member's summary aggregates the shared account."""
        from app.routers.transfers_router import get_transfer_summary

        ctx = shared_account_transfers
        result = await get_transfer_summary(
            start=None, end=None, account_id=None,
            db=db_session, current_user=ctx["member"],
        )
        # Shared account only: deposit 200, withdrawal 50 — private 999 excluded.
        assert result["total_deposits_usd"] == 200.0
        assert result["total_withdrawals_usd"] == 50.0
        assert result["net_deposits_usd"] == 150.0
        assert result["deposit_count"] == 1
        assert result["withdrawal_count"] == 1

    @pytest.mark.asyncio
    async def test_non_member_summary_is_zero(self, db_session, shared_account_transfers):
        """Security: a stranger's summary is all zeros."""
        from app.routers.transfers_router import get_transfer_summary

        result = await get_transfer_summary(
            start=None, end=None, account_id=None,
            db=db_session, current_user=shared_account_transfers["stranger"],
        )
        assert result["total_deposits_usd"] == 0
        assert result["total_withdrawals_usd"] == 0

    @pytest.mark.asyncio
    async def test_member_summary_account_id_blocks_idor(self, db_session, shared_account_transfers):
        """Security: out-of-scope account_id yields a zeroed summary (no IDOR)."""
        from app.routers.transfers_router import get_transfer_summary

        ctx = shared_account_transfers
        result = await get_transfer_summary(
            start=None, end=None, account_id=ctx["private_account"].id,
            db=db_session, current_user=ctx["member"],
        )
        assert result["total_deposits_usd"] == 0
        assert result["total_withdrawals_usd"] == 0
        assert result["deposit_count"] == 0


# =============================================================================
# _transfer_to_dict helper
# =============================================================================


class TestTransferToDict:
    """Tests for _transfer_to_dict() helper."""

    def test_converts_transfer_to_dict(self):
        """Happy path: all fields present."""
        from app.routers.transfers_router import _transfer_to_dict

        t = MagicMock(spec=AccountTransfer)
        t.id = 1
        t.account_id = 10
        t.transfer_type = "deposit"
        t.amount = 500.0
        t.currency = "USD"
        t.amount_usd = 500.0
        t.occurred_at = datetime(2026, 1, 15, 12, 0, 0)
        t.source = "manual"
        t.created_at = datetime(2026, 1, 15, 12, 0, 0)

        result = _transfer_to_dict(t)
        assert result["id"] == 1
        assert result["transfer_type"] == "deposit"
        assert result["occurred_at"] == "2026-01-15T12:00:00"

    def test_handles_none_dates(self):
        """Edge case: None dates produce None in output."""
        from app.routers.transfers_router import _transfer_to_dict

        t = MagicMock(spec=AccountTransfer)
        t.id = 2
        t.account_id = 10
        t.transfer_type = "withdrawal"
        t.amount = 100.0
        t.currency = "BTC"
        t.amount_usd = None
        t.occurred_at = None
        t.source = "coinbase_api"
        t.created_at = None

        result = _transfer_to_dict(t)
        assert result["occurred_at"] is None
        assert result["created_at"] is None
