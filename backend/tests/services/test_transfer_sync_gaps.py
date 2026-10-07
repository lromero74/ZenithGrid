"""Regression tests for transfer sync gaps (full-history first sync, partial reporting, upsert, buys)."""

import pytest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.coinbase_api.transaction_api import TransferFetchError
from app.models import AccountTransfer
from app.services.transfer_sync_service import (
    FULL_HISTORY_SINCE, PENDING_RECHECK_DAYS, TransferSyncReport, sync_transfers,
)
from tests.services.test_transfer_sync_service import _create_user_and_account, _txn

P = "app.services.transfer_sync_service.get_coinbase_for_account"


def _client(wallets, fn):
    c = AsyncMock()
    c.get_accounts = AsyncMock(return_value=[{"uuid": w} for w in wallets])
    c.get_deposit_withdrawals = fn
    return c


@pytest.mark.asyncio
@patch(P)
async def test_first_sync_scans_full_history(mock_cb, db_session):
    user, account = await _create_user_and_account(db_session, email="g1@test.com")
    fn = AsyncMock(return_value=[])
    mock_cb.return_value = _client(["w1"], fn)
    await sync_transfers(db_session, user.id, account)
    assert fn.call_args.kwargs["since"] == FULL_HISTORY_SINCE


@pytest.mark.asyncio
@patch(P)
async def test_incremental_sync_rescans_pending_window(mock_cb, db_session):
    user, account = await _create_user_and_account(db_session, email="g2@test.com")
    newest = datetime(2026, 9, 1, 12, 0, 0)
    db_session.add(AccountTransfer(
        user_id=user.id, account_id=account.id, external_id="old", transfer_type="deposit",
        amount=1.0, currency="USD", occurred_at=newest, source="coinbase_api",
    ))
    await db_session.flush()
    fn = AsyncMock(return_value=[])
    mock_cb.return_value = _client(["w1"], fn)
    await sync_transfers(db_session, user.id, account)
    assert fn.call_args.kwargs["since"] == newest - timedelta(days=PENDING_RECHECK_DAYS)


@pytest.mark.asyncio
@patch(P)
async def test_failed_wallet_reports_partial_and_keeps_partial_rows(mock_cb, db_session, caplog):
    user, account = await _create_user_and_account(db_session, email="g3@test.com")

    async def fake(uuid, since=None):
        if uuid == "good":
            return [_txn("g1")]
        if uuid == "bad":
            raise TransferFetchError("page 3 failed", [_txn("b1")])
        raise RuntimeError("boom")

    mock_cb.return_value = _client(["good", "bad", "dead"], fake)
    report = TransferSyncReport()
    with caplog.at_level("ERROR"):
        count = await sync_transfers(db_session, user.id, account, report=report)
    assert count == 2
    assert report.partial and sorted(report.failed_wallets) == ["bad", "dead"]
    assert "PARTIAL" in caplog.text


@pytest.mark.asyncio
@patch(P)
async def test_pending_then_completed_then_revised(mock_cb, db_session):
    user, account = await _create_user_and_account(db_session, email="g4@test.com")

    async def run(txn):
        mock_cb.return_value = _client(["w1"], AsyncMock(return_value=[txn]))
        report = TransferSyncReport()
        return await sync_transfers(db_session, user.id, account, report=report), report

    assert (await run(dict(_txn("p1"), status="pending")))[0] == 0
    assert (await run(dict(_txn("p1"), status="completed")))[0] == 1
    count, report = await run(dict(_txn("p1"), amount=90.0, amount_usd=90.0))
    assert count == 0 and report.updated == 1
    q = select(AccountTransfer).where(AccountTransfer.external_id == "p1")
    rows = (await db_session.execute(q)).scalars().all()
    assert len(rows) == 1 and rows[0].amount == 90.0


@pytest.mark.asyncio
@patch(P)
async def test_dry_run_plans_without_inserting(mock_cb, db_session):
    user, account = await _create_user_and_account(db_session, email="g5@test.com")
    mock_cb.return_value = _client(["w1"], AsyncMock(return_value=[_txn("d1")]))
    report = TransferSyncReport()
    count = await sync_transfers(db_session, user.id, account, report=report, dry_run=True)
    assert count == 1 and len(report.planned) == 1
    assert (await db_session.execute(select(AccountTransfer))).scalars().all() == []


@pytest.mark.asyncio
@patch(P)
async def test_bank_funded_buy_becomes_deposit(mock_cb, db_session):
    user, account = await _create_user_and_account(db_session, email="g6@test.com")
    leg = {
        "external_id": "buy1", "status": "completed", "transfer_type": "buy_leg", "buy_sign": 1,
        "amount": 25.0, "currency": "USDC", "amount_usd": 25.0,
        "occurred_at": "2026-09-25T15:10:36Z", "coinbase_type": "buy",
    }
    mock_cb.return_value = _client(["usdc"], AsyncMock(return_value=[leg]))
    assert await sync_transfers(db_session, user.id, account) == 1
    row = (await db_session.execute(select(AccountTransfer))).scalars().one()
    assert (row.transfer_type, row.amount_usd, row.original_type) == ("deposit", 25.0, "buy")
