"""Blacklist auto-liquidation: eligibility rules and the periodic job."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models import Account, BlacklistedCoin, Bot, Position, User
from app.services.coin_category_filter import effective_blacklist_entries, is_liquidation_eligible
from app.services.monitors import blacklist_liquidation_monitor as mon
from app.utils.timeutil import utcnow


@pytest.mark.parametrize("reason,expected", [
    (None, True),
    ("", True),
    ("[BLACKLISTED] scam", True),
    ("AI says rug pull", True),
    ("[APPROVED] fine", False),
    ("[BORDERLINE] meh", False),
    ("[QUESTIONABLE] hmm", False),
    ("[MEME] doge-ish", False),
    ("[DELIST_RISK] classifier", False),
])
def test_is_liquidation_eligible(reason, expected):
    assert is_liquidation_eligible(SimpleNamespace(reason=reason)) is expected


async def _user(db, email):
    u = User(email=email, hashed_password="x", is_active=True, created_at=utcnow())
    db.add(u)
    await db.flush()
    return u


async def _acct(db, user, toggled, paper=False):
    a = Account(user_id=user.id, name="A", type="cex", exchange="coinbase", is_active=True,
                is_paper_trading=paper, auto_liquidate_blacklisted=toggled)
    db.add(a)
    await db.flush()
    b = Bot(user_id=user.id, account_id=a.id, name=f"B{a.id}", strategy_type="macd_dca", strategy_config={})
    db.add(b)
    await db.flush()
    return a, b


async def _pos(db, acct, bot, product="SCAM-USD", **kw):
    p = Position(bot_id=bot.id, account_id=acct.id, user_id=acct.user_id, product_id=product, status="open",
                 opened_at=utcnow(), initial_quote_balance=1.0, max_quote_allowed=1.0,
                 total_quote_spent=1.0, total_base_acquired=1.0, average_buy_price=1.0, **kw)
    db.add(p)
    await db.flush()
    return p


def _bl(db, symbol, reason, user_id=None):
    db.add(BlacklistedCoin(symbol=symbol, reason=reason, user_id=user_id))


class _SM:
    def __init__(self, session):
        self.session = session

    def __call__(self):
        @asynccontextmanager
        async def ctx():
            yield self.session
        return ctx()


@pytest.mark.asyncio
async def test_user_approval_overrides_global_blacklist(db_session):
    u = await _user(db_session, "ov@example.com")
    _bl(db_session, "XYZ", "[BLACKLISTED] bad", None)
    _bl(db_session, "XYZ", "[APPROVED] mine", u.id)
    await db_session.flush()
    rows = await effective_blacklist_entries(db_session, ["XYZ"], u.id, "coinbase")
    assert not is_liquidation_eligible(rows["XYZ"])
    rows = await effective_blacklist_entries(db_session, ["XYZ"], u.id + 1000, "coinbase")
    assert is_liquidation_eligible(rows["XYZ"])


def _close_mock(status_after="closed"):
    async def fake(db, exchange, position, bot, exit_reason, current_price=None):
        position.exit_reason = exit_reason
        position.status = status_after
        return MagicMock(), 0.0, 0.0
    return AsyncMock(side_effect=fake)


@pytest.mark.asyncio
async def test_job_closes_only_eligible_positions_of_toggled_accounts(db_session):
    u = await _user(db_session, "job@example.com")
    u2 = await _user(db_session, "job2@example.com")
    on, on_bot = await _acct(db_session, u, True)
    paper_on, paper_bot = await _acct(db_session, u, True, paper=True)
    off, off_bot = await _acct(db_session, u, False)
    other, other_bot = await _acct(db_session, u2, False)
    _bl(db_session, "SCAM", None, None)               # global human blacklist
    _bl(db_session, "OKAY", "[APPROVED] fine", None)
    _bl(db_session, "DLST", "[DELIST_RISK] x", None)
    p_scam = await _pos(db_session, on, on_bot, "SCAM-USD")
    p_paper = await _pos(db_session, paper_on, paper_bot, "SCAM-USD")
    p_okay = await _pos(db_session, on, on_bot, "OKAY-USD")
    p_dlst = await _pos(db_session, on, on_bot, "DLST-USD")
    p_free = await _pos(db_session, on, on_bot, "BTC-USD")
    p_off = await _pos(db_session, off, off_bot, "SCAM-USD")
    p_other = await _pos(db_session, other, other_bot, "SCAM-USD")
    await db_session.commit()

    close = _close_mock()
    with patch.object(mon, "close_position_at_market", close), \
            patch.object(mon, "get_exchange_client_for_account", AsyncMock(return_value=object())):
        total = await mon.run_blacklist_liquidation_once(_SM(db_session))

    assert total == 2
    assert {p_scam.status, p_paper.status} == {"closed"}
    assert p_scam.exit_reason == "blacklisted"
    for untouched in (p_okay, p_dlst, p_free, p_off, p_other):
        assert untouched.status == "open"


@pytest.mark.asyncio
async def test_job_continues_after_one_failure(db_session):
    u = await _user(db_session, "fail@example.com")
    acct, bot = await _acct(db_session, u, True)
    _bl(db_session, "AAA", None, None)
    _bl(db_session, "BBB", None, None)
    first = await _pos(db_session, acct, bot, "AAA-USD")
    second = await _pos(db_session, acct, bot, "BBB-USD")
    await db_session.commit()
    first_id = first.id
    ok = _close_mock()

    async def flaky(db, exchange, position, *a, **kw):
        if position.id == first_id:
            raise RuntimeError("exchange down")
        return await ok(db, exchange, position, *a, **kw)

    with patch.object(mon, "close_position_at_market", AsyncMock(side_effect=flaky)), \
            patch.object(mon, "get_exchange_client_for_account", AsyncMock(return_value=object())):
        total = await mon.run_blacklist_liquidation_once(_SM(db_session))
    assert total == 1
    await db_session.refresh(first)
    await db_session.refresh(second)
    assert second.status == "closed"
    assert first.status == "open"


@pytest.mark.asyncio
async def test_held_position_is_not_counted_closed_and_is_retried(db_session, caplog):
    """close_position_at_market returns (None,0,0) with the position OPEN when its base is reserved."""
    import logging
    u = await _user(db_session, "held@example.com")
    acct, bot = await _acct(db_session, u, True)
    _bl(db_session, "HLD", None, None)
    pos = await _pos(db_session, acct, bot, "HLD-USD")
    await db_session.commit()
    held = AsyncMock(return_value=(None, 0.0, 0.0))
    ex = AsyncMock(return_value=object())
    with patch.object(mon, "close_position_at_market", held), \
            patch.object(mon, "get_exchange_client_for_account", ex), \
            caplog.at_level(logging.WARNING):
        assert await mon.run_blacklist_liquidation_once(_SM(db_session)) == 0
        assert pos.status == "open"
        assert "NOT closed" in caplog.text and "retry" in caplog.text
        # still eligible next cycle: retried, and counted once it finally closes
        with patch.object(mon, "close_position_at_market", _close_mock()):
            assert await mon.run_blacklist_liquidation_once(_SM(db_session)) == 1
    assert held.await_count == 1 and pos.status == "closed"
