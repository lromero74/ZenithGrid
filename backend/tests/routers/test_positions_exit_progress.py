"""Positions API: chunked-exit progress via GET /api/positions/exit-progress/by-account."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from app.models import Account, Position, Trade, User
from app.position_routers.position_exit_progress_router import get_positions_exit_progress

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


async def _position(db, owner, account, total_base=60.0, status="open"):
    pos = Position(bot_id=None, user_id=owner.id, account_id=account.id, product_id="ETH-USD",
                   status=status, opened_at=T0, initial_quote_balance=1000.0,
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

    result = await get_positions_exit_progress(account_id=account.id, db=db_session, current_user=owner)
    assert pos.id in result
    progress = result[pos.id]
    assert progress.sold_base == pytest.approx(40.0)
    assert progress.chunks == 2
    assert progress.avg_price == pytest.approx(50.0 / 40.0)
    assert progress.remaining_base == pytest.approx(60.0)
    assert progress.started_at == T0 + timedelta(hours=1)
    assert progress.last_chunk_at == T0 + timedelta(hours=2)


@pytest.mark.asyncio
async def test_no_partial_sells_returns_empty(db_session):
    owner = await _user(db_session, "exit_b@example.com")
    account = await _account(db_session, owner, "B")
    pos = await _position(db_session, owner, account)
    db_session.add(_trade(pos.id, "buy", "initial", 100, 100, 1, T0))
    await db_session.commit()

    result = await get_positions_exit_progress(account_id=account.id, db=db_session, current_user=owner)
    assert result == {}
    assert pos.id not in result


@pytest.mark.asyncio
async def test_partial_sells_before_last_buy_are_ignored(db_session):
    owner = await _user(db_session, "exit_b2@example.com")
    account = await _account(db_session, owner, "B2")
    pos = await _position(db_session, owner, account)
    db_session.add_all([
        _trade(pos.id, "sell", "partial_sell", 5, 5, 1, T0),
        _trade(pos.id, "buy", "dca", 5, 5, 1, T0 + timedelta(hours=1)),
    ])
    await db_session.commit()

    result = await get_positions_exit_progress(account_id=account.id, db=db_session, current_user=owner)
    assert result == {}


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

    result = await get_positions_exit_progress(account_id=my_account.id, db=db_session, current_user=owner)
    assert mine.id in result
    assert result[mine.id].sold_base == pytest.approx(10.0)
    assert result[mine.id].chunks == 1
    assert theirs.id not in result
    assert other_account.id not in [mine.account_id]


@pytest.mark.asyncio
async def test_other_user_cannot_read_account_progress(db_session):
    owner = await _user(db_session, "exit_d1@example.com")
    other = await _user(db_session, "exit_d2@example.com")
    account = await _account(db_session, owner, "Mine")
    pos = await _position(db_session, owner, account)
    db_session.add_all([
        _trade(pos.id, "buy", "initial", 100, 100, 1, T0),
        _trade(pos.id, "sell", "partial_sell", 10, 20, 2, T0 + timedelta(hours=1)),
    ])
    await db_session.commit()

    with pytest.raises(HTTPException) as exc:
        await get_positions_exit_progress(account_id=account.id, db=db_session, current_user=other)
    assert exc.value.status_code in (403, 404)


# ---- limit-ladder steps ride along with exit progress ----

from unittest.mock import AsyncMock, MagicMock, patch  # noqa: E402

from app.models import Bot  # noqa: E402
from app.trading_engine.ladder_exit import place_ladder_exit  # noqa: E402

_LADDER_CFG = {"take_profit_mode": "fixed", "max_sell_slippage_pct": 0.5,
               "thin_book_ladder_steps": 3, "thin_book_ladder_step_pct": 0.5}
_MINS = {"base_min_size": "1", "quote_min_size": "1", "base_increment": "1", "quote_increment": "0.0001"}


async def _ladder(db, owner, account, pos):
    bot = Bot(user_id=owner.id, account_id=account.id, name="lb", strategy_type="indicator_based",
              strategy_config={}, product_ids=["ETH-USD"])
    db.add(bot)
    await db.flush()
    pos.bot_id = bot.id
    ex = MagicMock()
    ex.get_product_book = AsyncMock(return_value={"pricebook": {
        "bids": [{"price": "1.01", "size": "1000"}], "asks": []}})
    n = {"i": 0}

    async def create(**kw):
        n["i"] += 1
        return {"success_response": {"order_id": f"{pos.id}-ord-{n['i']}"}}

    ex.create_limit_order = AsyncMock(side_effect=create)
    with patch("app.trading_engine.ladder_exit.get_product_minimums", new_callable=AsyncMock,
               return_value=_MINS):
        placed, _ = await place_ladder_exit(db, ex, bot, pos, _LADDER_CFG)
    assert placed


@pytest.mark.asyncio
async def test_resting_ladder_alone_is_a_sale_in_progress_with_steps(db_session):
    owner = await _user(db_session, "exit_l1@example.com")
    account = await _account(db_session, owner, "L1")
    pos = await _position(db_session, owner, account, total_base=300.0)
    await _ladder(db_session, owner, account, pos)

    result = await get_positions_exit_progress(account_id=account.id, db=db_session, current_user=owner)
    progress = result[pos.id]
    assert progress.sold_base == 0 and progress.chunks == 0
    assert progress.remaining_base == pytest.approx(300.0)
    assert [s.status for s in progress.ladder_steps] == ["placed"] * 3
    assert sum(s.base_size for s in progress.ladder_steps) == pytest.approx(300.0)
    assert progress.ladder_steps[0].price < progress.ladder_steps[2].price


@pytest.mark.asyncio
async def test_ladder_steps_attach_to_existing_chunk_progress(db_session):
    owner = await _user(db_session, "exit_l2@example.com")
    account = await _account(db_session, owner, "L2")
    pos = await _position(db_session, owner, account, total_base=300.0)
    db_session.add_all([
        _trade(pos.id, "buy", "initial", 100, 100, 1, T0),
        _trade(pos.id, "sell", "partial_sell", 10, 20, 2, T0 + timedelta(hours=1)),
    ])
    await _ladder(db_session, owner, account, pos)

    result = await get_positions_exit_progress(account_id=account.id, db=db_session, current_user=owner)
    assert result[pos.id].chunks == 1 and len(result[pos.id].ladder_steps) == 3


@pytest.mark.asyncio
async def test_ladder_steps_never_leak_across_accounts_or_users(db_session):
    owner = await _user(db_session, "exit_l3@example.com")
    other = await _user(db_session, "exit_l4@example.com")
    mine = await _account(db_session, owner, "Mine")
    theirs = await _account(db_session, other, "Theirs")
    my_pos = await _position(db_session, owner, mine)
    their_pos = await _position(db_session, other, theirs)
    await _ladder(db_session, other, theirs, their_pos)

    result = await get_positions_exit_progress(account_id=mine.id, db=db_session, current_user=owner)
    assert result == {} and my_pos.id not in result
    with pytest.raises(HTTPException):
        await get_positions_exit_progress(account_id=theirs.id, db=db_session, current_user=owner)
