"""Positions API: blacklisted open positions via GET /api/positions/blacklisted/by-account."""

import pytest
from fastapi import HTTPException

from app.models import Account, BlacklistedCoin, Position, User
from app.position_routers.position_blacklisted_router import (
    get_blacklisted_positions_by_account,
)
from app.utils.timeutil import utcnow


async def _user(db, email):
    user = User(email=email, hashed_password="hashed", is_active=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    return user


async def _account(db, owner, name):
    account = Account(user_id=owner.id, name=name, type="cex", exchange="coinbase",
                      is_active=True, is_default=True)
    db.add(account)
    await db.flush()
    return account


async def _position(db, owner, account, product_id, status="open"):
    pos = Position(bot_id=None, user_id=owner.id, account_id=account.id, product_id=product_id,
                   status=status, opened_at=utcnow(), initial_quote_balance=1000.0,
                   max_quote_allowed=250.0, total_quote_spent=100.0,
                   total_base_acquired=1.0, average_buy_price=1.0)
    db.add(pos)
    await db.flush()
    return pos


def _bl(db, symbol, reason, user_id=None):
    db.add(BlacklistedCoin(symbol=symbol, reason=reason, user_id=user_id))


@pytest.mark.asyncio
async def test_eligible_coin_position_is_listed(db_session):
    owner = await _user(db_session, "bl_a@example.com")
    account = await _account(db_session, owner, "A")
    other_account = await _account(db_session, owner, "A2")
    _bl(db_session, "SCAM", None, None)  # global human blacklist (NULL reason)
    scam = await _position(db_session, owner, account, "SCAM-USD")
    free = await _position(db_session, owner, account, "BTC-USD")
    other = await _position(db_session, owner, other_account, "SCAM-USD")
    await db_session.commit()

    result = await get_blacklisted_positions_by_account(
        account_id=account.id, db=db_session, current_user=owner)
    assert result.position_ids == [scam.id]
    assert free.id not in result.position_ids
    assert other.id not in result.position_ids


@pytest.mark.asyncio
async def test_user_approved_coin_is_not_listed(db_session):
    owner = await _user(db_session, "bl_b@example.com")
    account = await _account(db_session, owner, "B")
    _bl(db_session, "XYZ", "[BLACKLISTED] bad", None)
    _bl(db_session, "XYZ", "[APPROVED] mine", owner.id)
    pos = await _position(db_session, owner, account, "XYZ-USD")
    await db_session.commit()

    result = await get_blacklisted_positions_by_account(
        account_id=account.id, db=db_session, current_user=owner)
    assert result.position_ids == []
    assert pos.id not in result.position_ids


@pytest.mark.asyncio
async def test_delist_risk_coin_is_not_listed(db_session):
    owner = await _user(db_session, "bl_c@example.com")
    account = await _account(db_session, owner, "C")
    _bl(db_session, "DLST", "[DELIST_RISK] classifier", None)
    pos = await _position(db_session, owner, account, "DLST-USD")
    await db_session.commit()

    result = await get_blacklisted_positions_by_account(
        account_id=account.id, db=db_session, current_user=owner)
    assert result.position_ids == []
    assert pos.id not in result.position_ids


@pytest.mark.asyncio
async def test_closed_positions_are_not_listed(db_session):
    owner = await _user(db_session, "bl_d@example.com")
    account = await _account(db_session, owner, "D")
    _bl(db_session, "SCAM", "[BLACKLISTED] rug", None)
    closed = await _position(db_session, owner, account, "SCAM-USD", status="closed")
    await db_session.commit()

    result = await get_blacklisted_positions_by_account(
        account_id=account.id, db=db_session, current_user=owner)
    assert result.position_ids == []
    assert closed.id not in result.position_ids


@pytest.mark.asyncio
async def test_other_user_is_denied_with_404(db_session):
    owner = await _user(db_session, "bl_e1@example.com")
    other = await _user(db_session, "bl_e2@example.com")
    account = await _account(db_session, owner, "Mine")
    _bl(db_session, "SCAM", None, None)
    await _position(db_session, owner, account, "SCAM-USD")
    await db_session.commit()

    with pytest.raises(HTTPException) as exc:
        await get_blacklisted_positions_by_account(
            account_id=account.id, db=db_session, current_user=other)
    assert exc.value.status_code == 404
