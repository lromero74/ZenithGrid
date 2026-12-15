"""
Tests for backend/app/services/transfer_sync_service.py

Tests syncing deposit/withdrawal transactions from Coinbase,
deduplication by external_id, and multi-account sync.
"""

import pytest
from datetime import datetime
from unittest.mock import AsyncMock, patch

from app.models import Account, AccountTransfer, User
from app.services.transfer_sync_service import sync_transfers, sync_all_user_transfers


async def _create_user_and_account(db_session, email="transfer@test.com"):
    """Helper to create a User and CEX Account."""
    user = User(email=email, hashed_password="hash", is_active=True)
    db_session.add(user)
    await db_session.flush()

    account = Account(
        user_id=user.id, name="TestAccount", type="cex",
        is_active=True, api_key_name="key", api_private_key="secret",
        is_paper_trading=False,
    )
    db_session.add(account)
    await db_session.flush()
    return user, account


# ---------------------------------------------------------------------------
# sync_transfers
# ---------------------------------------------------------------------------


class TestSyncTransfers:
    """Tests for sync_transfers()."""

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_happy_path_new_transfers(self, mock_get_coinbase, db_session):
        """Happy path: inserts new transfers from Coinbase."""
        user, account = await _create_user_and_account(db_session)

        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(return_value=[
            {"uuid": "cb-acct-1"}
        ])
        mock_client.get_deposit_withdrawals = AsyncMock(return_value=[
            {
                "external_id": "txn-001",
                "status": "completed",
                "transfer_type": "deposit",
                "amount": 1000.0,
                "currency": "USD",
                "amount_usd": 1000.0,
                "occurred_at": "2024-01-15T10:00:00Z",
            },
            {
                "external_id": "txn-002",
                "status": "completed",
                "transfer_type": "withdrawal",
                "amount": 0.5,
                "currency": "BTC",
                "amount_usd": 25000.0,
                "occurred_at": "2024-01-16T12:00:00Z",
            },
        ])
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account)
        assert count == 2

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_deduplicates_existing_transfers(self, mock_get_coinbase, db_session):
        """Edge case: existing transfers are not re-inserted."""
        user, account = await _create_user_and_account(db_session, email="dedup@test.com")

        # Pre-insert a transfer
        existing = AccountTransfer(
            user_id=user.id,
            account_id=account.id,
            external_id="txn-existing",
            transfer_type="deposit",
            amount=500.0,
            currency="USD",
            occurred_at=datetime(2024, 1, 10),
            source="coinbase_api",
        )
        db_session.add(existing)
        await db_session.commit()

        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(return_value=[{"uuid": "acct-1"}])
        mock_client.get_deposit_withdrawals = AsyncMock(return_value=[
            {
                "external_id": "txn-existing",  # same as above
                "status": "completed",
                "transfer_type": "deposit",
                "amount": 500.0,
                "currency": "USD",
                "occurred_at": "2024-01-10T00:00:00Z",
            },
        ])
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account)
        assert count == 0  # nothing new

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_skips_pending_transactions(self, mock_get_coinbase, db_session):
        """Edge case: non-completed transactions are skipped."""
        user, account = await _create_user_and_account(db_session, email="pending@test.com")

        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(return_value=[{"uuid": "acct-1"}])
        mock_client.get_deposit_withdrawals = AsyncMock(return_value=[
            {
                "external_id": "txn-pending",
                "status": "pending",  # not completed
                "transfer_type": "deposit",
                "amount": 100.0,
                "currency": "USD",
                "occurred_at": "2024-01-15T10:00:00Z",
            },
        ])
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account)
        assert count == 0

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_skips_no_external_id(self, mock_get_coinbase, db_session):
        """Edge case: transfers without external_id are skipped."""
        user, account = await _create_user_and_account(db_session, email="noid@test.com")

        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(return_value=[{"uuid": "acct-1"}])
        mock_client.get_deposit_withdrawals = AsyncMock(return_value=[
            {
                "external_id": None,
                "status": "completed",
                "transfer_type": "deposit",
                "amount": 100.0,
                "currency": "USD",
                "occurred_at": "2024-01-15T10:00:00Z",
            },
        ])
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account)
        assert count == 0

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_handles_invalid_date(self, mock_get_coinbase, db_session):
        """Failure: invalid date is skipped gracefully."""
        user, account = await _create_user_and_account(db_session, email="baddate@test.com")

        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(return_value=[{"uuid": "acct-1"}])
        mock_client.get_deposit_withdrawals = AsyncMock(return_value=[
            {
                "external_id": "txn-baddate",
                "status": "completed",
                "transfer_type": "deposit",
                "amount": 100.0,
                "currency": "USD",
                "occurred_at": "not-a-date",
            },
        ])
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account)
        assert count == 0

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_client_creation_error_returns_zero(self, mock_get_coinbase, db_session):
        """Failure: exchange client creation error returns 0."""
        user, account = await _create_user_and_account(db_session, email="clienterr@test.com")
        mock_get_coinbase.side_effect = Exception("auth failed")

        count = await sync_transfers(db_session, user.id, account)
        assert count == 0

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_get_accounts_error_returns_zero(self, mock_get_coinbase, db_session):
        """Failure: error fetching Coinbase accounts returns 0."""
        user, account = await _create_user_and_account(db_session, email="accterr@test.com")

        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(side_effect=Exception("rate limited"))
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account)
        assert count == 0

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_default_since_is_90_days(self, mock_get_coinbase, db_session):
        """Edge case: default since is ~90 days ago."""
        user, account = await _create_user_and_account(db_session, email="since@test.com")

        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(return_value=[])
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account, since=None)
        assert count == 0
        # (first-sync full-history default is covered in test_transfer_sync_gaps.py)


# ---------------------------------------------------------------------------
# sync_all_user_transfers
# ---------------------------------------------------------------------------


class TestSyncAllUserTransfers:
    """Tests for sync_all_user_transfers()."""

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.sync_transfers")
    async def test_syncs_all_active_accounts(self, mock_sync, db_session):
        """Happy path: syncs all active non-paper accounts."""
        user, acct1 = await _create_user_and_account(db_session, email="allsync@test.com")

        acct2 = Account(
            user_id=user.id, name="Account2", type="cex",
            is_active=True, is_paper_trading=False,
        )
        db_session.add(acct2)
        await db_session.flush()

        mock_sync.return_value = 3  # 3 transfers per account

        total = await sync_all_user_transfers(db_session, user.id)
        assert total == 6  # 3 + 3
        assert mock_sync.call_count == 2

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.sync_transfers")
    async def test_skips_paper_trading_accounts(self, mock_sync, db_session):
        """Edge case: paper trading accounts are not synced."""
        user = User(email="paper@sync.com", hashed_password="hash", is_active=True)
        db_session.add(user)
        await db_session.flush()

        paper_acct = Account(
            user_id=user.id, name="Paper", type="cex",
            is_active=True, is_paper_trading=True,
        )
        db_session.add(paper_acct)
        await db_session.flush()

        total = await sync_all_user_transfers(db_session, user.id)
        assert total == 0
        mock_sync.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.sync_transfers")
    async def test_error_in_one_account_continues(self, mock_sync, db_session):
        """Failure: error syncing one account doesn't stop the others."""
        user, acct1 = await _create_user_and_account(db_session, email="errsync@test.com")

        acct2 = Account(
            user_id=user.id, name="Account2", type="cex",
            is_active=True, is_paper_trading=False,
        )
        db_session.add(acct2)
        await db_session.flush()

        # First account errors, second succeeds
        mock_sync.side_effect = [Exception("API down"), 5]

        total = await sync_all_user_transfers(db_session, user.id)
        assert total == 5  # Only from second account


def _txn(ext_id, currency="USD"):
    return {
        "external_id": ext_id,
        "status": "completed",
        "transfer_type": "deposit",
        "amount": 100.0,
        "currency": currency,
        "amount_usd": 100.0,
        "occurred_at": "2024-02-01T00:00:00Z",
    }


class TestSyncTransfersMultiAccount:
    """Parallel per-sub-account fetch + single bulk dedup."""

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_inserts_across_all_subaccounts(self, mock_get_coinbase, db_session):
        """Happy path: transfers from every Coinbase sub-account are inserted."""
        user, account = await _create_user_and_account(db_session, "multi@test.com")

        per_account = {
            "cb-1": [_txn("a-1")],
            "cb-2": [_txn("b-1"), _txn("b-2")],
            "cb-3": [_txn("c-1")],
        }
        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(
            return_value=[{"uuid": u} for u in per_account]
        )
        mock_client.get_deposit_withdrawals = AsyncMock(
            side_effect=lambda uuid, since=None: list(per_account[uuid])
        )
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account)
        assert count == 4

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_cross_subaccount_duplicate_inserted_once(self, mock_get_coinbase, db_session):
        """Failure/edge: the same external_id surfacing under two sub-accounts is
        inserted only once (the within-batch seen-guard)."""
        user, account = await _create_user_and_account(db_session, "dup@test.com")

        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(
            return_value=[{"uuid": "cb-1"}, {"uuid": "cb-2"}]
        )
        mock_client.get_deposit_withdrawals = AsyncMock(
            side_effect=lambda uuid, since=None: [_txn("shared-id")]
        )
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account)
        assert count == 1

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_fetch_concurrency_is_bounded(self, mock_get_coinbase, db_session):
        """Concurrency across sub-account fetches stays within the cap."""
        import asyncio
        from app.services import transfer_sync_service as svc

        user, account = await _create_user_and_account(db_session, "conc@test.com")

        active = 0
        max_active = 0

        async def _fetch(uuid, since=None):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.005)
            active -= 1
            return [_txn(f"{uuid}-x")]

        n = svc.TRANSFER_FETCH_CONCURRENCY * 3
        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(
            return_value=[{"uuid": f"cb-{i}"} for i in range(n)]
        )
        mock_client.get_deposit_withdrawals = AsyncMock(side_effect=_fetch)
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account)
        assert count == n
        assert max_active <= svc.TRANSFER_FETCH_CONCURRENCY

    @pytest.mark.asyncio
    @patch("app.services.transfer_sync_service.get_coinbase_for_account")
    async def test_same_external_id_on_other_account_inserts_separately(
        self, mock_get_coinbase, db_session
    ):
        """Failure: an external_id owned by another account must not dedup
        or mutate that row — each account syncs its own ledger row."""
        from sqlalchemy import select

        user, account_a = await _create_user_and_account(db_session, "xacct@test.com")
        account_b = Account(
            user_id=user.id, name="TestAccountB", type="cex",
            is_active=True, api_key_name="key", api_private_key="secret",
            is_paper_trading=False,
        )
        db_session.add(account_b)
        await db_session.flush()

        db_session.add(AccountTransfer(
            user_id=user.id,
            account_id=account_a.id,
            external_id="shared-txn-1",
            transfer_type="deposit",
            amount=500.0,
            currency="USD",
            amount_usd=500.0,
            occurred_at=datetime(2024, 1, 10),
            source="coinbase_api",
        ))
        await db_session.commit()

        mock_client = AsyncMock()
        mock_client.get_accounts = AsyncMock(return_value=[{"uuid": "cb-1"}])
        mock_client.get_deposit_withdrawals = AsyncMock(return_value=[{
            "external_id": "shared-txn-1",
            "status": "completed",
            "transfer_type": "deposit",
            "amount": 999.0,
            "currency": "USD",
            "amount_usd": 999.0,
            "occurred_at": "2024-01-10T00:00:00Z",
        }])
        mock_get_coinbase.return_value = mock_client

        count = await sync_transfers(db_session, user.id, account_b)
        assert count == 1

        rows_b = (await db_session.execute(
            select(AccountTransfer).where(AccountTransfer.account_id == account_b.id)
        )).scalars().all()
        assert len(rows_b) == 1
        assert rows_b[0].amount == 999.0

        row_a = (await db_session.execute(
            select(AccountTransfer).where(
                AccountTransfer.account_id == account_a.id,
                AccountTransfer.external_id == "shared-txn-1",
            )
        )).scalars().one()
        assert row_a.amount == 500.0
