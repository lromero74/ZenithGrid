"""Open-position warnings derived from the cached Coinbase product catalog."""

from unittest.mock import AsyncMock

import pytest

from app.models import Account, Position, User
from app.position_routers.untradable_positions_router import get_untradable_positions
from app.utils.timeutil import utcnow


async def _user(db, email):
    user = User(email=email, hashed_password="hashed", is_active=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    return user


async def _account(db, owner, name, exchange="coinbase", account_type="cex"):
    account = Account(user_id=owner.id, name=name, type=account_type, exchange=exchange,
                      is_active=True, is_default=True)
    db.add(account)
    await db.flush()
    return account


async def _position(db, owner, account, product_id, status="open"):
    position = Position(
        bot_id=None, user_id=owner.id, account_id=account.id, product_id=product_id,
        status=status, opened_at=utcnow(), initial_quote_balance=1000.0,
        max_quote_allowed=250.0, total_quote_spent=100.0,
        total_base_acquired=1.0, average_buy_price=1.0,
    )
    db.add(position)
    await db.flush()
    return position


def _rows(result):
    return {row["position_id"]: row for row in result}


@pytest.mark.asyncio
async def test_untradable_positions_flags_missing_disabled_and_non_online_products(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_catalog@example.com")
    account = await _account(db_session, owner, "Coinbase")
    absent = await _position(db_session, owner, account, "GRT-BTC")
    disabled = await _position(db_session, owner, account, "COMP-BTC")
    offline = await _position(db_session, owner, account, "IOTX-USD")
    online = await _position(db_session, owner, account, "BTC-USD")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[
            {"product_id": "COMP-BTC", "status": "online", "trading_disabled": True},
            {"product_id": "IOTX-USD", "status": "delisted", "trading_disabled": False},
            {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        ]),
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert set(result) == {absent.id, disabled.id, offline.id}
    assert result[absent.id]["reason"]
    assert "trading_disabled" in result[disabled.id]["reason"]
    assert "delisted" in result[offline.id]["reason"]
    assert online.id not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("catalog", [[], None])
async def test_untradable_positions_empty_catalog_fails_open(db_session, monkeypatch, catalog):
    owner = await _user(db_session, f"untradable_empty_{catalog is None}@example.com")
    account = await _account(db_session, owner, "Coinbase")
    position = await _position(db_session, owner, account, "GRT-BTC")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=catalog),
    )

    result = await get_untradable_positions(db=db_session, current_user=owner)

    assert result == []
    assert position.id not in _rows(result)


@pytest.mark.asyncio
async def test_untradable_positions_catalog_failure_fails_open(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_failure@example.com")
    account = await _account(db_session, owner, "Coinbase")
    await _position(db_session, owner, account, "GRT-BTC")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(side_effect=RuntimeError("catalog unavailable")),
    )

    assert await get_untradable_positions(db=db_session, current_user=owner) == []


@pytest.mark.asyncio
async def test_untradable_positions_only_flags_open_coinbase_accounts_and_owned_accounts(
    db_session, monkeypatch,
):
    owner = await _user(db_session, "untradable_scope_owner@example.com")
    other_user = await _user(db_session, "untradable_scope_other@example.com")
    coinbase = await _account(db_session, owner, "Coinbase")
    bybit = await _account(db_session, owner, "Bybit", exchange="bybit")
    other_coinbase = await _account(db_session, other_user, "Other Coinbase")
    own_open = await _position(db_session, owner, coinbase, "GRT-BTC")
    dex_open = await _position(db_session, owner, bybit, "GRT-BTC")
    other_open = await _position(db_session, other_user, other_coinbase, "GRT-BTC")
    closed = await _position(db_session, owner, coinbase, "GRT-BTC", status="closed")
    cancelled = await _position(db_session, owner, coinbase, "GRT-BTC", status="cancelled")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert set(result) == {own_open.id}
    assert dex_open.id not in result
    assert other_open.id not in result
    assert closed.id not in result
    assert cancelled.id not in result


@pytest.mark.asyncio
async def test_untradable_positions_recognizes_only_coinbase_cex_and_paper_venues(db_session, monkeypatch):
    owner = await _user(db_session, "untradable_venues@example.com")
    cex_null = await _account(db_session, owner, "Paper CEX null", exchange=None)
    cex_paper = await _account(db_session, owner, "Paper CEX", exchange="paper")
    cex_coinbase = await _account(db_session, owner, "Coinbase CEX")
    dex_null = await _account(db_session, owner, "DEX", exchange=None, account_type="dex")
    cex_bybit = await _account(db_session, owner, "Bybit CEX", exchange="bybit")
    positions = [
        await _position(db_session, owner, cex_null, "NULL-USD"),
        await _position(db_session, owner, cex_paper, "PAPER-USD"),
        await _position(db_session, owner, cex_coinbase, "COINBASE-USD"),
        await _position(db_session, owner, dex_null, "DEX-USD"),
        await _position(db_session, owner, cex_bybit, "BYBIT-USD"),
    ]
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BTC-USD", "status": "online"}]),
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert set(result) == {positions[0].id, positions[1].id, positions[2].id}


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["cancel_only", "view_only", "trading_disabled"])
async def test_untradable_positions_flags_sell_blocking_flags(db_session, monkeypatch, flag):
    owner = await _user(db_session, f"untradable_blocking_{flag}@example.com")
    account = await _account(db_session, owner, "Coinbase")
    position = await _position(db_session, owner, account, "BLOCKED-USD")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "BLOCKED-USD", "status": "online", flag: True}]),
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert position.id in result
    assert flag in result[position.id]["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["limit_only", "post_only", "auction_mode"])
async def test_untradable_positions_does_not_flag_sellable_restricted_modes(db_session, monkeypatch, flag):
    owner = await _user(db_session, f"untradable_sellable_{flag}@example.com")
    account = await _account(db_session, owner, "Coinbase")
    position = await _position(db_session, owner, account, "SELLABLE-USD")
    await db_session.commit()
    monkeypatch.setattr(
        "app.position_routers.untradable_positions_router.restricted_pairs.list_products",
        AsyncMock(return_value=[{"product_id": "SELLABLE-USD", "status": "online", flag: True}]),
    )

    result = _rows(await get_untradable_positions(db=db_session, current_user=owner))

    assert position.id not in result
