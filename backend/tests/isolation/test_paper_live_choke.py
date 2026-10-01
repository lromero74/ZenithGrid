"""Paper/live choke-point tests.

A paper-flagged account's credentials/requests must fail closed on live-only
paths. Where enforcement is per-call discipline rather than a central choke
point, the test pins current behavior and the gap is flagged as choke-point
debt in the report (not fixed here).
"""

import json

import pytest
from fastapi.exceptions import HTTPException

from app.models import Account, User


async def _make_user(db, email):
    u = User(email=email, hashed_password="hashed", is_active=True, is_superuser=False)
    db.add(u)
    await db.flush()
    return u


async def _make_account(db, owner, name, paper=False, with_keys=False):
    a = Account(
        user_id=owner.id,
        name=name,
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_default=not paper,
        is_paper_trading=paper,
        api_key_name="k" if with_keys else None,
        api_private_key="s" if with_keys else None,
        paper_balances=json.dumps({"BTC": 0.0, "USD": 500.0}) if paper else None,
    )
    db.add(a)
    await db.flush()
    return a


@pytest.fixture
async def choke_world(db_session):
    live_user = await _make_user(db_session, "choke_live@example.com")
    paper_user = await _make_user(db_session, "choke_paper@example.com")
    naked_user = await _make_user(db_session, "choke_naked@example.com")
    live_acct = await _make_account(db_session, live_user, "Live", with_keys=True)
    paper_acct = await _make_account(db_session, paper_user, "Paper", paper=True)
    await db_session.commit()
    return {
        "live_user": live_user, "paper_user": paper_user, "naked_user": naked_user,
        "live_acct": live_acct, "paper_acct": paper_acct,
    }


class TestPaperAccountSelection:
    async def test_paper_lookup_returns_own_only(self, db_session, choke_world):
        from app.bot_routers.bot_crud_router import _get_paper_account
        w = choke_world
        got = await _get_paper_account(db_session, w["paper_user"].id)
        assert got is not None and got.id == w["paper_acct"].id
        assert await _get_paper_account(db_session, w["live_user"].id) is None
        assert await _get_paper_account(db_session, w["naked_user"].id) is None

    async def test_validation_client_for_paper_user_is_paper_scoped(self, db_session, choke_world):
        """Paper-only user gets a PaperTradingClient bound to THEIR paper account,
        never another user's live account."""
        from app.bot_routers.bot_validation_router import _get_exchange_client
        from app.exchange_clients.paper_trading_client import PaperTradingClient
        w = choke_world
        client, account = await _get_exchange_client(db_session, w["paper_user"].id)
        assert isinstance(client, PaperTradingClient)
        assert account.id == w["paper_acct"].id and account.user_id == w["paper_user"].id

    async def test_validation_client_for_live_user_is_own_live(self, db_session, choke_world):
        from app.bot_routers.bot_validation_router import _get_exchange_client
        from app.exchange_clients.paper_trading_client import PaperTradingClient
        w = choke_world
        client, account = await _get_exchange_client(db_session, w["live_user"].id)
        assert account.id == w["live_acct"].id and account.user_id == w["live_user"].id
        assert not isinstance(client, PaperTradingClient)

    async def test_no_account_fails_closed_on_live_path(self, db_session, choke_world):
        from app.bot_routers.bot_validation_router import get_worst_case_minimum
        from app.bot_routers.schemas import ValidateBotConfigRequest
        w = choke_world
        with pytest.raises(HTTPException) as e:
            await get_worst_case_minimum(
                ValidateBotConfigRequest(product_ids=["BTC-USD"], strategy_config={}),
                db=db_session, current_user=w["naked_user"])
        assert e.value.status_code == 400


class TestExchangeFactoryDiscipline:
    """Pins current behavior: get_exchange_client_for_account() takes a bare
    account_id with NO ownership check (exchange_service.py:112). Every caller
    must pass an already-authorized id — per-call discipline, no choke point.
    Flagged as choke-point debt in the report."""

    async def test_factory_does_not_verify_ownership(self, db_session, choke_world):
        from app.services.exchange_service import get_exchange_client_for_account
        w = choke_world
        # A foreign paper account id yields a usable client instead of raising.
        # This documents the missing choke point; callers must scope first.
        client = await get_exchange_client_for_account(
            db_session, w["paper_acct"].id, use_cache=False)
        assert client is not None
        assert getattr(client, "account_id", None) in (None, w["paper_acct"].id)

    async def test_paper_account_never_yields_live_client(self, db_session, choke_world):
        from app.exchange_clients.paper_trading_client import PaperTradingClient
        from app.services.exchange_service import get_exchange_client_for_account
        w = choke_world
        client = await get_exchange_client_for_account(
            db_session, w["paper_acct"].id, use_cache=False)
        assert isinstance(client, PaperTradingClient)
