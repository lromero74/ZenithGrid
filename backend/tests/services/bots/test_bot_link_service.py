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

    def test_bot_product_model_has_deselected_memory(self):
        column = BotProduct.__table__.columns["deselected"]
        assert column.nullable is False

    def test_migration_119_adds_deselected_to_bot_products(self):
        path = Path(__file__).resolve().parents[3] / "migrations" / "119_bot_product_deselected.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        src = path.read_text(encoding="utf-8")
        assert "bot_products" in src
        assert "deselected" in src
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
    async def test_sync_reconciles_stored_junction_superset_to_selected_set(self, db_session):
        """Apply heals stored junction rows down to the selected pair set.

        Regression (MACD, Dec 15 2026): the source junction held stored-
        but-unchecked pairs beyond its selected product_ids. Pushes
        propagated the selected set to the sibling yet the source
        superset survived, so preview kept reporting the extra pairs
        and the out-of-sync badge never cleared.
        """
        from app.bot_routers.bot_link_router import (
            BotSyncRequest,
            link_bot_to_account,
            BotLinkRequest,
            sync_bot_to_linked,
        )
        from app.services.bots.bot_link_service import bot_sync_diff

        user = await _make_user(db_session, "bot_sync_superset@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        paper2 = await _make_account(db_session, user.id, "Paper2", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)
        linked = await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper2.id),
            db=db_session, current_user=user,
        )
        target_id = linked["id"]

        # Selected set on both bots; the source junction additionally
        # carries a stored-but-unchecked pair.
        bot.product_ids = ["ETH-BTC", "SOL-USD"]
        target = await db_session.get(Bot, target_id)
        target.product_ids = ["ETH-BTC", "SOL-USD"]
        db_session.add(BotProduct(bot_id=bot.id, product_id="SOL-USD"))
        db_session.add(BotProduct(bot_id=bot.id, product_id="GRASS-USDC"))
        db_session.add(BotProduct(bot_id=target_id, product_id="SOL-USD"))
        await db_session.flush()

        result = await sync_bot_to_linked(
            bot_id=bot.id, body=BotSyncRequest(), db=db_session, current_user=user,
        )
        assert result["in_sync"] is True

        async def _pairs(bot_id):
            rows = (await db_session.execute(
                select(BotProduct.product_id).where(
                    BotProduct.bot_id == bot_id,
                    BotProduct.deselected.is_(False),
                )
            )).scalars().all()
            return sorted(rows)

        assert await _pairs(bot.id) == ["ETH-BTC", "SOL-USD"]
        assert await _pairs(target_id) == ["ETH-BTC", "SOL-USD"]

        # The healed-away pair is remembered as deselected, not deleted:
        # deleting the row is what let the pair monitor resurrect it as
        # "new" minutes after the heal (Dec 16 2026).
        grass = (await db_session.execute(
            select(BotProduct).where(
                BotProduct.bot_id == bot.id,
                BotProduct.product_id == "GRASS-USDC",
            )
        )).scalars().one()
        assert grass.deselected is True

        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        diff = bot_sync_diff(
            source, sibling, await _pairs(bot.id), await _pairs(target_id))
        assert diff["in_sync"] is True
        assert diff["added_pairs"] == [] and diff["removed_pairs"] == []

    @pytest.mark.asyncio
    async def test_sync_skips_budget_copy_when_source_rebalancer_managed(self, db_session):
        """A rebalancer-managed budget is recomputed, never copied.

        budget_percentage is the adaptive rebalancer's live output; the
        synced anchor is bot_rebalancer_target_pct. Copying the live
        value only churns until the target's next pass rewrites it.
        """
        from app.bot_routers.bot_link_router import (
            BotSyncRequest,
            link_bot_to_account,
            BotLinkRequest,
            sync_bot_to_linked,
        )

        user = await _make_user(db_session, "bot_sync_budget@example.com")
        paper = await _make_account(db_session, user.id, "Paper", paper=True)
        paper2 = await _make_account(db_session, user.id, "Paper2", paper=True)
        bot = await _make_bot(db_session, user.id, paper.id)
        linked = await link_bot_to_account(
            bot_id=bot.id, body=BotLinkRequest(target_account_id=paper2.id),
            db=db_session, current_user=user,
        )
        target_id = linked["id"]

        bot.bot_rebalancer_enabled = True
        bot.bot_rebalancer_target_pct = 12.5
        bot.budget_percentage = 59.47
        target = await db_session.get(Bot, target_id)
        target.bot_rebalancer_enabled = True
        target.bot_rebalancer_target_pct = 0.0
        target.budget_percentage = 69.93
        await db_session.flush()

        result = await sync_bot_to_linked(
            bot_id=bot.id, body=BotSyncRequest(), db=db_session, current_user=user,
        )
        assert result["in_sync"] is True
        after = await db_session.get(Bot, target_id)
        assert after.bot_rebalancer_target_pct == pytest.approx(12.5)
        assert after.budget_percentage == pytest.approx(69.93)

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


class TestUnlinkOwnerScoping:
    """The singleton cleanup after an unlink counts and writes only the source bot's owner's rows.

    Another owner's bot can share a link_group_id (a twin on an account the caller manages
    belongs to the account owner); it must never be detached by someone else's unlink, and it
    must not stop the caller's own lone survivor from being detached.
    """

    @staticmethod
    async def _grouped(db, user_id, name: str, group: str | None, account_id=None) -> Bot:
        bot = await _make_bot(db, user_id, account_id, name=name)
        bot.link_group_id = group
        await db.flush()
        return bot

    @pytest.mark.asyncio
    async def test_other_owners_lone_survivor_is_not_detached(self, db_session):
        from app.services.bots.bot_link_service import unlink_bot

        mine = await _make_user(db_session, "scope_bot_a@example.com")
        theirs = await _make_user(db_session, "scope_bot_b@example.com")
        source = await self._grouped(db_session, mine.id, "Mine", "g-xpair")
        other = await self._grouped(db_session, theirs.id, "Theirs", "g-xpair")

        await unlink_bot(db_session, source)

        await db_session.refresh(source)
        await db_session.refresh(other)
        assert source.link_group_id is None
        assert other.link_group_id == "g-xpair"

    @pytest.mark.asyncio
    async def test_other_owners_rows_do_not_count_as_siblings(self, db_session):
        from app.services.bots.bot_link_service import unlink_bot

        mine = await _make_user(db_session, "scope_bot_c@example.com")
        theirs = await _make_user(db_session, "scope_bot_d@example.com")
        source = await self._grouped(db_session, mine.id, "Mine 1", "g-xtrio")
        survivor = await self._grouped(db_session, mine.id, "Mine 2", "g-xtrio")
        other = await self._grouped(db_session, theirs.id, "Theirs", "g-xtrio")

        await unlink_bot(db_session, source)

        for bot in (source, survivor, other):
            await db_session.refresh(bot)
        assert source.link_group_id is None
        assert survivor.link_group_id is None  # lone survivor of MY rows
        assert other.link_group_id == "g-xtrio"

    @pytest.mark.asyncio
    async def test_same_owner_group_of_three_keeps_the_rest_linked(self, db_session):
        from app.services.bots.bot_link_service import unlink_bot

        mine = await _make_user(db_session, "scope_bot_e@example.com")
        source = await self._grouped(db_session, mine.id, "A", "g-trio")
        rest = [await self._grouped(db_session, mine.id, n, "g-trio") for n in ("B", "C")]

        await unlink_bot(db_session, source)

        for bot in rest:
            await db_session.refresh(bot)
        assert [b.link_group_id for b in rest] == ["g-trio", "g-trio"]

    @pytest.mark.asyncio
    async def test_ownerless_bot_unlink_runs_no_cleanup(self, db_session):
        """A legacy bot with no user_id has no owner to scope to: nothing else is written."""
        from app.services.bots.bot_link_service import unlink_bot

        source = await self._grouped(db_session, None, "Orphan 1", "g-orphan")
        other = await self._grouped(db_session, None, "Orphan 2", "g-orphan")

        await unlink_bot(db_session, source)

        await db_session.refresh(source)
        await db_session.refresh(other)
        assert source.link_group_id is None
        assert other.link_group_id == "g-orphan"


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
        # Stored junction rows beyond the selected set are not drift...
        assert compare_bot_config(a, b, ["ETH-BTC", "GRASS-USDC"], ["ETH-BTC"]) is True
        # ...but a different selected set is.
        b.product_ids = ["SOL-USD"]
        assert compare_bot_config(a, b, ["ETH-BTC"], ["SOL-USD"]) is False
        # Rebalancer-managed budgets are live outputs, not config.
        b.product_ids = ["ETH-BTC"]
        a.bot_rebalancer_enabled = b.bot_rebalancer_enabled = True
        a.bot_rebalancer_target_pct = b.bot_rebalancer_target_pct = 12.5
        b.budget_percentage = 69.93
        assert compare_bot_config(a, b, ["ETH-BTC"], ["ETH-BTC"]) is True
