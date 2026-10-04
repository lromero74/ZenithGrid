"""Sync must report unresolved buy legs and never insert them."""

import pytest
from unittest.mock import AsyncMock, patch

from app.services.transfer_sync_service import TransferSyncReport, sync_transfers
from tests.services.test_transfer_sync_service import _create_user_and_account


@pytest.mark.asyncio
@patch("app.services.transfer_sync_service.get_coinbase_for_account")
async def test_unresolved_buy_legs_reported_and_not_inserted(mock_cb, db_session):
    user, account = await _create_user_and_account(db_session, email="rv1@test.com")
    leg = {
        "external_id": "bad1", "status": "completed", "transfer_type": "buy_leg", "buy_sign": 1,
        "amount": 25.0, "currency": "USDC", "amount_usd": 25.0, "wallet_uuid": "w",
        "occurred_at": "", "coinbase_type": "buy",
    }
    client = AsyncMock()
    client.get_accounts = AsyncMock(return_value=[{"uuid": "w"}])
    client.get_deposit_withdrawals = AsyncMock(return_value=[leg])
    mock_cb.return_value = client
    report = TransferSyncReport()
    assert await sync_transfers(db_session, user.id, account, report=report) == 0
    assert report.unresolved == ["bad1"] and report.partial
