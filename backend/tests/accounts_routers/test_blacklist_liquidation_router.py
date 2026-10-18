"""GET/PUT /api/accounts/{id}/blacklist-liquidation-settings: toggle + ownership."""

import pytest
from fastapi import HTTPException

from app.accounts_routers.blacklist_liquidation_router import (
    BlacklistLiquidationSettings,
    get_blacklist_liquidation_settings,
    update_blacklist_liquidation_settings,
)
from app.models import Account, User
from app.utils.timeutil import utcnow


async def _user(db, email):
    user = User(email=email, hashed_password="x", is_active=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    return user


async def _account(db, user):
    acct = Account(user_id=user.id, name="A", type="cex", exchange="coinbase", is_active=True)
    db.add(acct)
    await db.flush()
    return acct


@pytest.mark.asyncio
async def test_default_off_then_owner_can_toggle_on_and_off(db_session):
    owner = await _user(db_session, "bl_owner@example.com")
    acct = await _account(db_session, owner)
    assert await get_blacklist_liquidation_settings(acct.id, db_session, owner) == {
        "auto_liquidate_blacklisted": False
    }
    out = await update_blacklist_liquidation_settings(
        acct.id, BlacklistLiquidationSettings(auto_liquidate_blacklisted=True), db_session, owner
    )
    assert out == {"auto_liquidate_blacklisted": True}
    assert (await get_blacklist_liquidation_settings(acct.id, db_session, owner))["auto_liquidate_blacklisted"]
    await update_blacklist_liquidation_settings(
        acct.id, BlacklistLiquidationSettings(auto_liquidate_blacklisted=False), db_session, owner
    )
    assert acct.auto_liquidate_blacklisted is False


@pytest.mark.asyncio
async def test_other_user_cannot_read_or_write(db_session):
    owner = await _user(db_session, "bl_owner2@example.com")
    other = await _user(db_session, "bl_other@example.com")
    acct = await _account(db_session, owner)
    with pytest.raises(HTTPException) as exc:
        await get_blacklist_liquidation_settings(acct.id, db_session, other)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        await update_blacklist_liquidation_settings(
            acct.id, BlacklistLiquidationSettings(auto_liquidate_blacklisted=True), db_session, other
        )
    assert exc.value.status_code == 404
    assert not acct.auto_liquidate_blacklisted


@pytest.mark.asyncio
async def test_unknown_account_404(db_session):
    owner = await _user(db_session, "bl_owner3@example.com")
    with pytest.raises(HTTPException) as exc:
        await update_blacklist_liquidation_settings(
            99999, BlacklistLiquidationSettings(auto_liquidate_blacklisted=True), db_session, owner
        )
    assert exc.value.status_code == 404
