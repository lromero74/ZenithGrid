"""Positions API: chunked-exit progress (exit_progress) is attached per position."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException, Response

from app.models import Account, Position, Trade, User
from app.position_routers.position_query_router import get_position, get_positions

T0 = datetime(2026, 1, 1, 12, 0, 0)


async def _user(db, email):
    user = User(email=email, hashed_password="hashed", is_active=True, is_superuser=False)
    db.add(user)
    await db.flush()
    return user


async def _account(db, owner, name):
    account = Account(user_id=owner.id, name=name, type="cex", exchange="kraken",
                      is_active=True, is_default=True)
    db.add(account)
    await db.flush()
    return account


async def _position(db, owner, account, total_base=60.0):
    pos = Position(bot_id=None, user_id=owner.id, account_id=account.id, product_id="ETH-USD",
                   status="open", opened_at=T0, initial_quote_balance=1000.0,
                   max_quote_allowed=250.0, total_quote_spent=100.0,
                   total_base_acquired=total_base, average_buy_price=1.0)
    db.add(pos)
    await db.flush()
    return pos


def _trade(pos_id, side, trade_type, base, quote, price, when):
    return Trade(position_id=pos_id, side=side, base_amount=base, quote_amount=quote,
                 price=price, trade_type=trade_type, timestamp=when)


@pytest.mark.asyncio
async def test_partial_sells_since_last_buy_return_exit_progress(db_session):
    owner = await _user(db_session, "exit_a@example.com")
    account = await _account(db_session, owner, "A")
    pos = await _position(db_session, owner, account)
    db_session.add_all([
        _trade(pos.id, "buy", "initial", 100, 100, 1, T0),
        _trade(pos.id, "sell", "partial_sell", 10, 20, 2, T0 + timedelta(hours=1)),
        _trade(pos.id, "sell", "partial_sell", 30, 30, 1, T0 + timedelta(hours=2)),
    ])
    await db_session.commit()

    detail = await get_position(position_id=pos.id, db=db_session, current_user=owner)
    assert detail.exit_progress is not None
    progress = detail.exit_progress
    # Accept either a nested model or a plain mapping, but require exact values.
    get = progress.__getitem__ if isinstance(progress, dict) else lambda k: getattr(progress, k)
    assert get("sold_base") == pytest.approx(40.0)
    assert get("chunks") == 2
    assert get("avg_price") == pytest.approx(50.0 / 40.0)
    assert get("remaining_base") == pytest.approx(60.0)
    assert get("started_at") == T0 + timedelta(hours=1)
    assert get("last_chunk_at") == T0 + timedelta(hours=2)
    assert "exit_progress" in detail.model_dump()

    listed = await get_positions(response=Response(), status=None, db=db_session, current_user=owner)
    by_id = {p.id: p for p in listed}
    assert by_id[pos.id].exit_progress is not None


@pytest.mark.asyncio
async def test_no_partial_sells_returns_null_exit_progress(db_session):
    owner = await _user(db_session, "exit_b@example.com")
    account = await _account(db_session, owner, "B")
    pos = await _position(db_session, owner, account)
    db_session.add(_trade(pos.id, "buy", "initial", 100, 100, 1, T0))
    await db_session.commit()

    detail = await get_position(position_id=pos.id, db=db_session, current_user=owner)
    assert "exit_progress" in detail.model_dump()
    assert detail.exit_progress is None


@pytest.mark.asyncio
async def test_partial_sells_before_last_buy_return_null(db_session):
    owner = await _user(db_session, "exit_b2@example.com")
    account = await _account(db_session, owner, "B2")
    pos = await _position(db_session, owner, account)
    db_session.add_all([
        _trade(pos.id, "sell", "partial_sell", 5, 5, 1, T0),
        _trade(pos.id, "buy", "dca", 5, 5, 1, T0 + timedelta(hours=1)),
    ])
    await db_session.commit()

    detail = await get_position(position_id=pos.id, db=db_session, current_user=owner)
    assert detail.exit_progress is None


@pytest.mark.asyncio
async def test_other_account_progress_never_leaks(db_session):
    owner = await _user(db_session, "exit_c1@example.com")
    other = await _user(db_session, "exit_c2@example.com")
    my_account = await _account(db_session, owner, "Mine")
    other_account = await _account(db_session, other, "Theirs")
    mine = await _position(db_session, owner, my_account)
    theirs = await _position(db_session, other, other_account)
    db_session.add_all([
        _trade(mine.id, "buy", "initial", 100, 100, 1, T0),
        _trade(mine.id, "sell", "partial_sell", 10, 20, 2, T0 + timedelta(hours=1)),
        _trade(theirs.id, "buy", "initial", 100, 100, 1, T0),
        _trade(theirs.id, "sell", "partial_sell", 99, 99, 1, T0 + timedelta(hours=1)),
    ])
    await db_session.commit()

    detail = await get_position(position_id=mine.id, db=db_session, current_user=owner)
    assert detail.exit_progress is not None
    get = (detail.exit_progress.__getitem__ if isinstance(detail.exit_progress, dict)
           else lambda k: getattr(detail.exit_progress, k))
    assert get("sold_base") == pytest.approx(10.0)
    assert get("chunks") == 1

    with pytest.raises(HTTPException) as exc:
        await get_position(position_id=theirs.id, db=db_session, current_user=owner)
    assert exc.value.status_code == 404

    listed = await get_positions(response=Response(), status=None, db=db_session, current_user=owner)
    assert theirs.id not in {p.id for p in listed}
