"""Tests for manual-only bot sync: link, sync, unlink, drift, ack, and isolation."""

import ast
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import String, select
from unittest.mock import AsyncMock, patch

from app.models import Account, Bot, BotProduct, User
from app.services.bots.bot_link_service import (
    bots_in_sync_map,
    compare_bot_config,
)


async def _make_user(db, email: str) -> User:
    user = User(email=email, hashed_password="x", is_active=True, is_superuser=False)
    db.add(user)
    await db.flush()
    return user


async def _make_account(db, user_id: int, name: str, paper: bool = False) -> Account:
    acct = Account(
        user_id=user_id, name=name, type="cex", exchange="coinbase" if not paper else "paper",
        is_active=True, is_paper_trading=paper,
    )
    db.add(acct)
    await db.flush()
    return acct


async def _make_bot(
    db, user_id: int, account_id: int, name: str = "Grid Bot",
    strategy_config: dict | None = None, product_ids: list | None = None,
) -> Bot:
    bot = Bot(
        user_id=user_id,
        name=name,
        account_id=account_id,
        strategy_type="grid_trading",
        strategy_config=strategy_config or {"upper_price": 1.0, "lower_price": 0.5, "grid_levels": 5},
        product_id="ETH-BTC",
        product_ids=product_ids if product_ids is not None else ["ETH-BTC"],
        budget_percentage=5.0,
        check_interval_seconds=300,
    )
    db.add(bot)
    await db.flush()
    db.add(BotProduct(bot_id=bot.id, product_id="ETH-BTC"))
    await db.flush()
    return bot


class TestBotLinkGroupSchema:
    def test_bot_model_has_nullable_link_group_id(self):
        column = Bot.__table__.columns["link_group_id"]
        assert isinstance(column.type, String)
        assert column.nullable is True
        assert column.default is None

    def test_migration_116_adds_link_group_id_to_bots(self):
        path = Path(__file__).resolve().parents[3] / "migrations" / "116_bot_link_group.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        src = path.read_text(encoding="utf-8")
        assert '"bots"' in src
        assert "link_group_id" in src
        assert any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body)


class TestLinkBotToAccount:
    @pytest.mark.asyncio
    async def test_link_to_paper_needs_no_ack(self, db_session):
        """Happy path: linked twin on a paper account without acknowledgement."""
        from app.bot_routers.bot_link_router import link_bot_to_account, BotLinkRequest

        user = await _make_user(db_session, "bot_link_paper@example.com")
        live = await _make_account(db_session, user.id, "Live")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        bot = await _make_bot(db_session, user.id, live.id)

        result = await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper.id),
            db=db_session, current_user=user,
        )
        assert result["account_id"] == paper.id
        assert result["id"] != bot.id
        assert result["link_group_id"] is not None
        assert result["link_group_id"] == (await db_session.get(Bot, bot.id)).link_group_id
        assert sorted(result["linked_account_ids"]) == sorted([live.id, paper.id])
        assert result["in_sync"] is True
        # Config twin semantics: stopped, zero balances, config + products copied.
        assert result["is_active"] is False
        assert result["budget_percentage"] == pytest.approx(5.0)
        assert result["strategy_config"] == {"upper_price": 1.0, "lower_price": 0.5, "grid_levels": 5}
        rows = (await db_session.execute(
            select(BotProduct.product_id).where(BotProduct.bot_id == result["id"])
        )).scalars().all()
        assert rows == ["ETH-BTC"]

    @pytest.mark.asyncio
    async def test_link_to_live_requires_ack(self, db_session):
        """Failure then happy path: linking toward a live account needs acknowledge_live_risk."""
        from app.bot_routers.bot_link_router import link_bot_to_account, BotLinkRequest

        user = await _make_user(db_session, "bot_link_live@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        live2 = await _make_account(db_session, user.id, "Live2")
        bot = await _make_bot(db_session, user.id, paper.id)

        with pytest.raises(HTTPException) as exc_info:
            await link_bot_to_account(
                bot_id=bot.id, body=BotLinkRequest(target_account_id=live2.id),
                db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 400

        result = await link_bot_to_account(
            bot_id=bot.id,
            body=BotLinkRequest(target_account_id=live2.id, acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )
        assert result["account_id"] == live2.id
        assert result["link_group_id"] is not None

    @pytest.mark.asyncio
    async def test_link_duplicate_name_suffix(self, db_session):
        """Bot names are unique per user, so a linked twin gets a (Copy) suffix."""
        from app.bot_routers.bot_link_router import link_bot_to_account, BotLinkRequest

        user = await _make_user(db_session, "bot_link_dup@example.com")
        live = await _make_account(db_session, user.id, "Live")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        bot = await _make_bot(db_session, user.id, live.id, name="Grid Bot")

        result = await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper.id),
            db=db_session, current_user=user,
        )
        assert result["name"] == "Grid Bot (Copy)"

    @pytest.mark.asyncio
    async def test_link_unknown_bot_or_account_404(self, db_session):
        from app.bot_routers.bot_link_router import link_bot_to_account, BotLinkRequest

        user = await _make_user(db_session, "bot_link_404@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)

        with pytest.raises(HTTPException) as exc_bot:
            await link_bot_to_account(
                bot_id=99999, body=BotLinkRequest(target_account_id=paper.id),
                db=db_session, current_user=user,
            )
        assert exc_bot.value.status_code == 404

        bot = await _make_bot(db_session, user.id, paper.id)
        with pytest.raises(HTTPException) as exc_acct:
            await link_bot_to_account(
                bot_id=bot.id, body=BotLinkRequest(target_account_id=99999),
                db=db_session, current_user=user,
            )
        assert exc_acct.value.status_code == 404


class TestSyncBotToLinked:
    @pytest.mark.asyncio
    async def test_config_syncs_but_runtime_state_is_preserved(self, db_session):
        """Sync pushes strategy/params/budget/pairs; never is_active, balances, or runtime."""
        from app.bot_routers.bot_link_router import (
            BotSyncRequest,
            link_bot_to_account,
            BotLinkRequest,
            sync_bot_to_linked,
        )

        user = await _make_user(db_session, "bot_sync_cfg@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        paper2 = await _make_account(db_session, user.id, "Paper2", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)
        linked = await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper2.id),
            db=db_session, current_user=user,
        )
        target_id = linked["id"]
        # Simulate live runtime state on the target: running with reserved capital.
        target = await db_session.get(Bot, target_id)
        target.is_active = True
        target.reserved_usd_balance = 123.0
        target.budget_percentage = 5.0
        await db_session.flush()

        # Edit config directly (update_bot re-validates strategy shape; sync is what's under test).
        bot.check_interval_seconds = 600
        bot.strategy_config = {"upper_limit": 1.0, "lower_limit": 0.5, "grid_levels": 10}
        bot.budget_percentage = 9.5
        await db_session.flush()

        # Drift shows on both sides after the edit.
        sync_map = await bots_in_sync_map(db_session, [await db_session.get(Bot, bot.id)])
        assert sync_map[bot.id] is False

        result = await sync_bot_to_linked(
            bot_id=bot.id, body=BotSyncRequest(), db=db_session, current_user=user,
        )
        assert result["synced_bot_ids"] == [target_id]
        assert result["in_sync"] is True

        after = await db_session.get(Bot, target_id)
        assert after.strategy_config == {"upper_limit": 1.0, "lower_limit": 0.5, "grid_levels": 10}
        assert after.budget_percentage == pytest.approx(9.5)
        assert after.check_interval_seconds == 600
        # Untouched: enabled state, reserved balances, runtime markers.
        assert after.is_active is True
        assert after.reserved_usd_balance == pytest.approx(123.0)
        assert after.seasonality_paused is False

    @pytest.mark.asyncio
    async def test_sync_reconciles_trading_pairs(self, db_session):
        from app.bot_routers.bot_crud_router import (
            update_bot,
        )
        from app.bot_routers.bot_link_router import (
            BotSyncRequest,
            link_bot_to_account,
            BotLinkRequest,
            sync_bot_to_linked,
        )
        from app.bot_routers.schemas import BotUpdate

        user = await _make_user(db_session, "bot_sync_pairs@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        paper2 = await _make_account(db_session, user.id, "Paper2", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)
        linked = await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper2.id),
            db=db_session, current_user=user,
        )
        target_id = linked["id"]

        await update_bot(
            bot_id=bot.id,
            bot_update=BotUpdate(product_ids=["ETH-BTC", "SOL-BTC"]),
            db=db_session,
            current_user=user,
        )
        await sync_bot_to_linked(
            bot_id=bot.id, body=BotSyncRequest(), db=db_session, current_user=user,
        )
        rows = (await db_session.execute(
            select(BotProduct.product_id)
            .where(BotProduct.bot_id == target_id)
            .order_by(BotProduct.product_id)
        )).scalars().all()
        assert rows == ["ETH-BTC", "SOL-BTC"]

    @pytest.mark.asyncio
    async def test_sync_toward_live_requires_ack(self, db_session):
        from app.bot_routers.bot_link_router import (
            BotLinkRequest,
            BotSyncRequest,
            link_bot_to_account,
            sync_bot_to_linked,
        )

        user = await _make_user(db_session, "bot_sync_ack@example.com")
        live = await _make_account(db_session, user.id, "Live")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)
        await link_bot_to_account(
            bot_id=bot.id,
            body=BotLinkRequest(target_account_id=live.id, acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )

        with pytest.raises(HTTPException) as exc_info:
            await sync_bot_to_linked(
                bot_id=bot.id, body=BotSyncRequest(), db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 400

        result = await sync_bot_to_linked(
            bot_id=bot.id, body=BotSyncRequest(acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )
        assert result["in_sync"] is True

    @pytest.mark.asyncio
    async def test_sync_target_scoping_and_errors(self, db_session):
        from app.bot_routers.bot_link_router import (
            BotLinkRequest,
            BotSyncRequest,
            link_bot_to_account,
            sync_bot_to_linked,
        )

        user = await _make_user(db_session, "bot_sync_scope@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        paper2 = await _make_account(db_session, user.id, "Paper2", paper=True)
        paper3 = await _make_account(db_session, user.id, "Paper3", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)
        first = await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper2.id),
            db=db_session, current_user=user,
        )
        second = await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper3.id),
            db=db_session, current_user=user,
        )

        # Narrow to one sibling: only it is synced.
        result = await sync_bot_to_linked(
            bot_id=bot.id, body=BotSyncRequest(target_bot_id=first["id"]),
            db=db_session, current_user=user,
        )
        assert result["synced_bot_ids"] == [first["id"]]

        # Narrow by account.
        result = await sync_bot_to_linked(
            bot_id=bot.id, body=BotSyncRequest(target_account_id=paper3.id),
            db=db_session, current_user=user,
        )
        assert result["synced_bot_ids"] == [second["id"]]

        # Unknown sibling id.
        with pytest.raises(HTTPException) as exc_unknown:
            await sync_bot_to_linked(
                bot_id=bot.id, body=BotSyncRequest(target_bot_id=999999),
                db=db_session, current_user=user,
            )
        assert exc_unknown.value.status_code == 404

        # Unlinked source bot cannot sync.
        solo = await _make_bot(db_session, user.id, paper.id, name="Solo")
        with pytest.raises(HTTPException) as exc_unlinked:
            await sync_bot_to_linked(
                bot_id=solo.id, body=BotSyncRequest(), db=db_session, current_user=user,
            )
        assert exc_unlinked.value.status_code == 400

    @pytest.mark.asyncio
    async def test_link_to_same_account_rejected(self, db_session):
        from app.bot_routers.bot_link_router import link_bot_to_account, BotLinkRequest

        user = await _make_user(db_session, "bot_link_same@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)

        with pytest.raises(HTTPException) as exc_info:
            await link_bot_to_account(
                bot_id=bot.id, body=BotLinkRequest(target_account_id=paper.id),
                db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 400


class TestUnlinkBot:
    @pytest.mark.asyncio
    async def test_unlink_detaches_and_clears_singleton(self, db_session):
        from app.bot_routers.bot_link_router import (
            BotLinkRequest,
            link_bot_to_account,
            unlink_bot_endpoint,
        )

        user = await _make_user(db_session, "bot_unlink@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        paper2 = await _make_account(db_session, user.id, "Paper2", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)
        linked = await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper2.id),
            db=db_session, current_user=user,
        )

        result = await unlink_bot_endpoint(
            bot_id=linked["id"], db=db_session, current_user=user,
        )
        assert result["link_group_id"] is None
        assert result["linked_account_ids"] == []
        assert result["in_sync"] is True

        # Last sibling standing is unlinked by singleton cleanup.
        survivor = await db_session.get(Bot, bot.id)
        assert survivor.link_group_id is None


class TestBotDriftSurfaced:
    @pytest.mark.asyncio
    async def test_get_bot_reports_drift(self, db_session):
        from app.bot_routers.bot_crud_router import (
            get_bot,
        )
        from app.bot_routers.bot_link_router import (
            BotLinkRequest,
            link_bot_to_account,
        )

        user = await _make_user(db_session, "bot_drift_get@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        paper2 = await _make_account(db_session, user.id, "Paper2", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)
        await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper2.id),
            db=db_session, current_user=user,
        )

        assert (await get_bot(bot_id=bot.id, db=db_session, current_user=user)).in_sync is True
        bot.budget_percentage = 42.0
        await db_session.flush()
        assert (await get_bot(bot_id=bot.id, db=db_session, current_user=user)).in_sync is False

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_reports_drift(self, mock_coinbase, db_session):
        from app.bot_routers.bot_crud_router import (
            list_bots,
        )
        from app.bot_routers.bot_link_router import (
            BotLinkRequest,
            link_bot_to_account,
        )

        user = await _make_user(db_session, "bot_drift_list@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        paper2 = await _make_account(db_session, user.id, "Paper2", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)
        await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper2.id),
            db=db_session, current_user=user,
        )

        rows = await list_bots(db=db_session, current_user=user)
        assert len(rows) == 2
        assert all(r.in_sync is True for r in rows)
        bot.budget_percentage = 42.0
        await db_session.flush()
        rows = await list_bots(db=db_session, current_user=user)
        assert all(r.in_sync is False for r in rows)


class TestBotLinkIsolation:
    @pytest.mark.asyncio
    async def test_other_user_cannot_link_sync_or_read(self, db_session):
        """Different user: 404 on link/sync/get; same-user second account untouched."""
        from app.bot_routers.bot_crud_router import (
            get_bot,
        )
        from app.bot_routers.bot_link_router import (
            BotLinkRequest,
            BotSyncRequest,
            link_bot_to_account,
            sync_bot_to_linked,
        )

        owner = await _make_user(db_session, "bot_iso_owner@example.com")
        other = await _make_user(db_session, "bot_iso_other@example.com")
        live = await _make_account(db_session, owner.id, "Live")
        paper = await _make_account(db_session, owner.id, "Paper", paper=True)
        other_acct = await _make_account(db_session, other.id, "Other")
        bot = await _make_bot(db_session, owner.id, live.id)
        other_bot = await _make_bot(db_session, other.id, other_acct.id, name="Other Bot")

        # Other user cannot link the owner's bot anywhere.
        with pytest.raises(HTTPException) as exc_link:
            await link_bot_to_account(
                bot_id=bot.id,
                body=BotLinkRequest(target_account_id=other_acct.id, acknowledge_live_risk=True),
                db=db_session, current_user=other,
            )
        assert exc_link.value.status_code == 404

        # ...cannot sync it, and cannot read it.
        with pytest.raises(HTTPException) as exc_sync:
            await sync_bot_to_linked(
                bot_id=bot.id, body=BotSyncRequest(acknowledge_live_risk=True),
                db=db_session, current_user=other,
            )
        assert exc_sync.value.status_code == 404
        with pytest.raises(HTTPException) as exc_get:
            await get_bot(bot_id=bot.id, db=db_session, current_user=other)
        assert exc_get.value.status_code == 404

        # Owner links live<->paper; the other user's bot is unaffected and ungrouped.
        await link_bot_to_account(
            bot_id=bot.id,
            body=BotLinkRequest(target_account_id=paper.id, acknowledge_live_risk=True),
            db=db_session, current_user=owner,
        )
        await sync_bot_to_linked(
            bot_id=bot.id, body=BotSyncRequest(acknowledge_live_risk=True),
            db=db_session, current_user=owner,
        )
        assert (await db_session.get(Bot, other_bot.id)).link_group_id is None


class TestCompareBotConfig:
    def test_pure_compare_ignores_runtime_and_name(self):
        a = Bot(
            name="Grid", description="d", strategy_type="grid_trading",
            strategy_config={"k": 1}, product_id="ETH-BTC", product_ids=["ETH-BTC"],
            split_budget_across_pairs=False, budget_percentage=5.0,
            exchange_type="cex", market_type="spot", chain_id=None,
            dex_router=None, rpc_url=None, wallet_address=None,
            check_interval_seconds=300, bot_rebalancer_enabled=False,
            bot_rebalancer_target_pct=0.0, is_active=True,
            reserved_usd_balance=999.0,
        )
        b = Bot(
            name="Grid (Copy)", description="d", strategy_type="grid_trading",
            strategy_config={"k": 1}, product_id="ETH-BTC", product_ids=["ETH-BTC"],
            split_budget_across_pairs=False, budget_percentage=5.0,
            exchange_type="cex", market_type="spot", chain_id=None,
            dex_router=None, rpc_url=None, wallet_address=None,
            check_interval_seconds=300, bot_rebalancer_enabled=False,
            bot_rebalancer_target_pct=0.0, is_active=False,
            reserved_usd_balance=0.0,
        )
        assert compare_bot_config(a, b, ["ETH-BTC"], ["ETH-BTC"]) is True
        b.budget_percentage = 6.0
        assert compare_bot_config(a, b, ["ETH-BTC"], ["ETH-BTC"]) is False
        b.budget_percentage = 5.0
        assert compare_bot_config(a, b, ["ETH-BTC"], ["SOL-USD"]) is False
