"""Read-only sync-preview for linked bots: what would a manual sync change?"""

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models import Account, Bot, BotProduct, User
from app.services.bots.bot_link_service import bot_sync_diff, bots_in_sync_map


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
        strategy_config=strategy_config or {"upper_price": 1.0, "lower_price": 0.5,
                                            "grid_levels": 5},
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


async def _linked_pair(db_session, email):
    from app.bot_routers.bot_link_router import BotLinkRequest, link_bot_to_account

    user = await _make_user(db_session, email)
    paper = await _make_account(db_session, user.id, "Paper", paper=True)
    paper2 = await _make_account(db_session, user.id, "Paper2", paper=True)
    bot = await _make_bot(db_session, user.id, paper.id)
    linked = await link_bot_to_account(
        bot_id=bot.id, body=BotLinkRequest(target_account_id=paper2.id),
        db=db_session, current_user=user,
    )
    return user, bot, linked["id"]


async def _products(db_session, bot_id):
    res = await db_session.execute(
        select(BotProduct.product_id).where(BotProduct.bot_id == bot_id))
    return sorted(row[0] for row in res.fetchall())


async def _snapshot_bot_state(db_session, bot_ids):
    snap = {}
    for bid in bot_ids:
        bot = await db_session.get(Bot, bid)
        snap[bid] = ((bot.description, bot.budget_percentage, bot.check_interval_seconds,
                      bot.strategy_config, bot.link_group_id),
                     tuple(await _products(db_session, bid)))
    return snap


class TestBotSyncDiffHelper:
    @pytest.mark.asyncio
    async def test_drifted_pair_names_field_and_pair_changes(self, db_session):
        user, bot, target_id = await _linked_pair(db_session, "bdiff_drift@example.com")
        bot.check_interval_seconds = 600
        bot.product_ids = ["ETH-BTC", "SOL-USD"]
        await db_session.flush()
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        diff = bot_sync_diff(source, sibling, ["ETH-BTC", "SOL-USD"], ["ETH-BTC"])
        assert diff["in_sync"] is False
        assert {"check_interval_seconds", "product_ids"} <= {
            d["field"] for d in diff["field_diffs"]}
        assert diff["added_pairs"] == ["SOL-USD"]
        assert diff["removed_pairs"] == []

    @pytest.mark.asyncio
    async def test_identical_pair_in_sync_empty(self, db_session):
        _, bot, target_id = await _linked_pair(db_session, "bdiff_same@example.com")
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        assert bot_sync_diff(source, sibling, ["ETH-BTC"], ["ETH-BTC"]) == {
            "in_sync": True, "field_diffs": [], "added_pairs": [], "removed_pairs": [],
            "sibling_account_id": sibling.account_id,
            "sibling_account_name": f"Account {sibling.account_id}"}

    @pytest.mark.asyncio
    async def test_stored_junction_superset_with_unchecked_pairs_in_sync(self, db_session):
        """Stored junction rows beyond the selected set never block sync.

        Regression (MACD, Dec 15 2026): the source bot's junction held 402
        pairs while its selected product_ids held 386 (16 stored-but-
        unchecked pairs inside checked categories). Preview compared
        junction sets while apply propagated the selected set, so the 16
        showed as perpetual additions and the badge never cleared.
        """
        _, bot, target_id = await _linked_pair(db_session, "bdiff_superset@example.com")
        bot.product_ids = ["ETH-BTC", "SOL-USD"]
        sibling = await db_session.get(Bot, target_id)
        sibling.product_ids = ["ETH-BTC", "SOL-USD"]
        await db_session.flush()
        source = await db_session.get(Bot, bot.id)
        diff = bot_sync_diff(
            source, sibling,
            ["ETH-BTC", "SOL-USD", "GRASS-USDC"], ["ETH-BTC", "SOL-USD"],
        )
        assert diff["in_sync"] is True
        assert diff["added_pairs"] == []
        assert diff["removed_pairs"] == []
        assert "product_ids" not in {d["field"] for d in diff["field_diffs"]}

    @pytest.mark.asyncio
    async def test_selected_pair_missing_from_sibling_still_added(self, db_session):
        _, bot, target_id = await _linked_pair(db_session, "bdiff_selected@example.com")
        bot.product_ids = ["ETH-BTC", "SOL-USD"]
        await db_session.flush()
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        diff = bot_sync_diff(source, sibling, ["ETH-BTC"], ["ETH-BTC"])
        assert diff["in_sync"] is False
        assert diff["added_pairs"] == ["SOL-USD"]
        assert diff["removed_pairs"] == []

    @pytest.mark.asyncio
    async def test_rebalancer_managed_budget_drift_in_sync(self, db_session):
        """budget_percentage is the rebalancer's live output, not config.

        With the rebalancer enabled on the source, the synced anchor is
        bot_rebalancer_target_pct; the live budget is recomputed per
        account group and must not re-flag drift after every push.
        """
        _, bot, target_id = await _linked_pair(db_session, "bdiff_budget@example.com")
        sibling = await db_session.get(Bot, target_id)
        bot.bot_rebalancer_enabled = True
        bot.bot_rebalancer_target_pct = 12.5
        bot.budget_percentage = 59.47
        sibling.bot_rebalancer_enabled = True
        sibling.bot_rebalancer_target_pct = 12.5
        sibling.budget_percentage = 69.93
        await db_session.flush()
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        diff = bot_sync_diff(source, sibling, ["ETH-BTC"], ["ETH-BTC"])
        assert diff["in_sync"] is True
        sync_map = await bots_in_sync_map(db_session, [source])
        assert sync_map[source.id] is True

        # Rebalancer off on the source: budget is plain config again.
        bot.bot_rebalancer_enabled = False
        sibling.bot_rebalancer_enabled = False
        await db_session.flush()
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        diff = bot_sync_diff(source, sibling, ["ETH-BTC"], ["ETH-BTC"])
        assert diff["in_sync"] is False
        assert "budget_percentage" in {d["field"] for d in diff["field_diffs"]}

    @pytest.mark.asyncio
    async def test_auto_calculated_sizing_keys_do_not_flag_drift(self, db_session):
        """Derived order sizes are per-account outputs, not synced config.

        Regression (MACD, Dec 16 2026): with auto_calculate_order_sizes on,
        the budget calculator rewrites base_order_size/safety_order_size
        (and forces base_order_type=fixed) from each account's own
        aggregate x budget. Linked twins on different accounts therefore
        store different derived sizes minutes after a clean push, and raw
        strategy_config comparison flapped the badge on every pass.
        """
        _, bot, target_id = await _linked_pair(db_session, "bdiff_sizing@example.com")
        sibling = await db_session.get(Bot, target_id)
        bot.strategy_config = {
            "auto_calculate_order_sizes": True, "base_order_type": "fixed",
            "base_order_size": 1, "safety_order_size": 1, "max_safety_orders": 5,
        }
        sibling.strategy_config = {
            "auto_calculate_order_sizes": True, "base_order_type": "fixed",
            "base_order_size": 2.5432617250656584,
            "safety_order_size": 2.5432617250656584, "max_safety_orders": 5,
        }
        await db_session.flush()
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        for src, sib in ((source, sibling), (sibling, source)):
            diff = bot_sync_diff(src, sib, ["ETH-BTC"], ["ETH-BTC"])
            assert diff["in_sync"] is True
            assert diff["field_diffs"] == []
        sync_map = await bots_in_sync_map(db_session, [source, sibling])
        assert sync_map[source.id] is True
        assert sync_map[sibling.id] is True

    @pytest.mark.asyncio
    async def test_user_owned_strategy_diff_still_flags(self, db_session):
        """Normalization covers derived sizing only; user params still diff."""
        _, bot, target_id = await _linked_pair(db_session, "bdiff_usercfg@example.com")
        sibling = await db_session.get(Bot, target_id)
        bot.strategy_config = {
            "auto_calculate_order_sizes": True, "base_order_size": 1,
            "thin_book_exit_mode": "market_chunks", "max_safety_orders": 5,
        }
        sibling.strategy_config = {
            "auto_calculate_order_sizes": True, "base_order_size": 2.5,
            "thin_book_exit_mode": "limit_ladder", "max_safety_orders": 5,
        }
        await db_session.flush()
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        diff = bot_sync_diff(source, sibling, ["ETH-BTC"], ["ETH-BTC"])
        assert diff["in_sync"] is False
        assert "strategy_config" in {d["field"] for d in diff["field_diffs"]}
        sync_map = await bots_in_sync_map(db_session, [source])
        assert sync_map[source.id] is False

        # Auto-calc off: stored sizes are user config and diff normally.
        bot.strategy_config = {"base_order_size": 1, "max_safety_orders": 5}
        sibling.strategy_config = {"base_order_size": 2.5, "max_safety_orders": 5}
        await db_session.flush()
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        diff = bot_sync_diff(source, sibling, ["ETH-BTC"], ["ETH-BTC"])
        assert diff["in_sync"] is False
        assert "strategy_config" in {d["field"] for d in diff["field_diffs"]}

    @pytest.mark.asyncio
    async def test_preview_and_badge_agree_on_superset_and_managed_fields(self, db_session):
        """Preview empty iff badge in-sync, both directions.

        Regression (Dec 16 2026 verification): after a clean push the
        badge read In sync while the re-preview listed 16 additions, and
        managed-field drift later flapped the badge. The superset
        junction + rebalancer budget + derived sizing scenario must
        agree everywhere without relying on set convergence.
        """
        _, bot, target_id = await _linked_pair(db_session, "bdiff_agree@example.com")
        sibling = await db_session.get(Bot, target_id)
        for b, budget, size in ((bot, 59.47, 1), (sibling, 69.62, 2.5432617250656584)):
            b.product_ids = ["ETH-BTC", "SOL-USD"]
            b.bot_rebalancer_enabled = True
            b.bot_rebalancer_target_pct = 12.5
            b.budget_percentage = budget
            b.strategy_config = {
                "auto_calculate_order_sizes": True, "base_order_type": "fixed",
                "base_order_size": size, "safety_order_size": size,
                "max_safety_orders": 5,
            }
        await db_session.flush()
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        superset = ["ETH-BTC", "SOL-USD", "GRASS-USDC"]
        sync_map = await bots_in_sync_map(db_session, [source, sibling])
        for src, sib, src_pairs, sib_pairs in (
            (source, sibling, superset, ["ETH-BTC", "SOL-USD"]),
            (sibling, source, ["ETH-BTC", "SOL-USD"], superset),
        ):
            diff = bot_sync_diff(src, sib, src_pairs, sib_pairs)
            assert diff["in_sync"] is True
            assert diff["added_pairs"] == []
            assert diff["removed_pairs"] == []
            assert diff["in_sync"] == sync_map[src.id]

    @pytest.mark.asyncio
    async def test_items_scope_rejected(self, db_session):
        _, bot, target_id = await _linked_pair(db_session, "bdiff_items@example.com")
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        with pytest.raises(ValueError, match="no items"):
            bot_sync_diff(source, sibling, ["ETH-BTC"], ["ETH-BTC"], scope="items")


class TestBotSyncPreviewEndpoint:
    @pytest.mark.asyncio
    async def test_preview_names_delta_and_leaves_db_untouched(self, db_session):
        from app.bot_routers.bot_link_router import bot_sync_preview

        user, bot, target_id = await _linked_pair(db_session, "bprev_drift@example.com")
        bot.check_interval_seconds = 600
        await db_session.flush()
        before = await _snapshot_bot_state(db_session, [bot.id, target_id])
        preview = await bot_sync_preview(
            bot_id=bot.id, target_bot_id=target_id, scope="all",
            db=db_session, current_user=user,
        )
        entry = preview[target_id]
        assert entry["in_sync"] is False
        assert [d["field"] for d in entry["field_diffs"]] == ["check_interval_seconds"]
        assert await _snapshot_bot_state(db_session, [bot.id, target_id]) == before

    @pytest.mark.asyncio
    async def test_preview_identical_default_covers_siblings(self, db_session):
        from app.bot_routers.bot_link_router import bot_sync_preview

        user, bot, target_id = await _linked_pair(db_session, "bprev_same@example.com")
        preview = await bot_sync_preview(
            bot_id=bot.id, target_bot_id=None, scope="all",
            db=db_session, current_user=user,
        )
        sibling = await db_session.get(Bot, target_id)
        assert preview == {target_id: {"in_sync": True, "field_diffs": [],
                                       "added_pairs": [], "removed_pairs": [],
                                       "sibling_account_id": sibling.account_id,
                                       "sibling_account_name": "Paper2"}}

    @pytest.mark.asyncio
    async def test_preview_unknown_target_404_and_ungrouped_400(self, db_session):
        from app.bot_routers.bot_link_router import bot_sync_preview

        user, bot, _ = await _linked_pair(db_session, "bprev_404@example.com")
        with pytest.raises(HTTPException) as exc404:
            await bot_sync_preview(bot_id=bot.id, target_bot_id=999999,
                                   db=db_session, current_user=user)
        assert exc404.value.status_code == 404

        solo_acct = await _make_account(db_session, user.id, "Solo")
        solo = await _make_bot(db_session, user.id, solo_acct.id, name="Solo")
        assert solo.link_group_id is None
        with pytest.raises(HTTPException) as exc400:
            await bot_sync_preview(bot_id=solo.id, db=db_session, current_user=user)
        assert exc400.value.status_code == 400

    @pytest.mark.asyncio
    async def test_preview_items_scope_400(self, db_session):
        from app.bot_routers.bot_link_router import bot_sync_preview

        user, bot, _ = await _linked_pair(db_session, "bprev_items@example.com")
        with pytest.raises(HTTPException) as exc:
            await bot_sync_preview(bot_id=bot.id, scope="items",
                                   db=db_session, current_user=user)
        assert exc.value.status_code == 400


class TestBotSyncPreviewSiblingIdentity:
    @pytest.mark.asyncio
    async def test_preview_entry_carries_sibling_identity(self, db_session):
        from app.bot_routers.bot_link_router import bot_sync_preview

        user, bot, target_id = await _linked_pair(db_session, "bprev_sib@example.com")
        sibling = await db_session.get(Bot, target_id)
        preview = await bot_sync_preview(
            bot_id=bot.id, target_bot_id=target_id, scope="all",
            db=db_session, current_user=user,
        )
        entry = preview[target_id]
        assert entry["sibling_account_id"] == sibling.account_id
        assert entry["sibling_account_name"] == "Paper2"

    @pytest.mark.asyncio
    async def test_diff_without_name_falls_back_to_account_label(self, db_session):
        _, bot, target_id = await _linked_pair(db_session, "bdiff_sib@example.com")
        source = await db_session.get(Bot, bot.id)
        sibling = await db_session.get(Bot, target_id)
        diff = bot_sync_diff(source, sibling, ["ETH-BTC"], ["ETH-BTC"])
        assert diff["sibling_account_id"] == sibling.account_id
        assert diff["sibling_account_name"] == f"Account {sibling.account_id}"


class TestBotSyncScope:
    @pytest.mark.asyncio
    async def test_definition_scope_syncs_config(self, db_session):
        from app.bot_routers.bot_link_router import BotSyncRequest, sync_bot_to_linked

        user, bot, target_id = await _linked_pair(db_session, "bscope_def@example.com")
        bot.check_interval_seconds = 600
        await db_session.flush()
        result = await sync_bot_to_linked(
            bot_id=bot.id, body=BotSyncRequest(scope="definition"),
            db=db_session, current_user=user,
        )
        assert result["synced_bot_ids"] == [target_id]
        assert (await db_session.get(Bot, target_id)).check_interval_seconds == 600
        assert (await bots_in_sync_map(db_session, [await db_session.get(Bot, bot.id)]))[bot.id]

    @pytest.mark.asyncio
    async def test_items_scope_sync_rejected(self, db_session):
        from app.bot_routers.bot_link_router import BotSyncRequest

        user, bot, _ = await _linked_pair(db_session, "bscope_items@example.com")
        body = BotSyncRequest(scope="items")
        assert body.scope == "items"  # schema accepts; service/router refuses below
        from app.services.bots.bot_link_service import sync_bot_config

        with pytest.raises(ValueError, match="no items"):
            await sync_bot_config(db_session, bot, scope="items")


class TestBotSyncPreviewSiblingAccess:
    """Preview siblings are read-scoped rows, not group-membership rows."""

    @pytest.mark.asyncio
    async def test_preview_excludes_sibling_on_inaccessible_account(
        self, db_session
    ):
        from app.bot_routers.bot_link_router import (
            BotLinkRequest,
            bot_sync_preview,
            link_bot_to_account,
        )
        from app.models.sharing import AccountMembership

        owner = await _make_user(db_session, "bprev_own@example.com")
        live = await _make_account(db_session, owner.id, "Live")
        paper = await _make_account(db_session, owner.id, "Paper", paper=True)
        paper2 = await _make_account(db_session, owner.id, "Paper2", paper=True)
        src = await _make_bot(db_session, owner.id, live.id, name="Live Bot")
        hidden = await link_bot_to_account(
            bot_id=src.id, body=BotLinkRequest(target_account_id=paper.id),
            db=db_session, current_user=owner,
        )
        await link_bot_to_account(
            bot_id=src.id, body=BotLinkRequest(target_account_id=paper2.id),
            db=db_session, current_user=owner,
        )
        sib2_res = await db_session.execute(
            select(Bot.id).where(
                Bot.link_group_id == src.link_group_id, Bot.account_id == paper2.id,
            )
        )
        sib2_id = sib2_res.scalar_one()

        mgr = await _make_user(db_session, "bprev_mgr@example.com")
        db_session.add_all([
            AccountMembership(
                account_id=live.id, user_id=mgr.id, role="manager", expires_at=None,
            ),
            AccountMembership(
                account_id=paper2.id, user_id=mgr.id, role="manager", expires_at=None,
            ),
        ])
        await db_session.flush()

        # The manager reads the live source fine and sees the granted
        # Paper2 sibling, but the Paper sibling sits on an account they
        # cannot read: preview must name the former and neither the row
        # nor identifying metadata of the latter.
        preview = await bot_sync_preview(
            bot_id=src.id, target_bot_id=None, scope="all",
            db=db_session, current_user=mgr,
        )
        assert set(preview) == {sib2_id}
        assert preview[sib2_id]["sibling_account_name"] == "Paper2"
        with pytest.raises(HTTPException) as exc:
            await bot_sync_preview(
                bot_id=src.id, target_bot_id=hidden["id"],
                db=db_session, current_user=mgr,
            )
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_preview_stranger_cannot_read_source(self, db_session):
        from app.bot_routers.bot_link_router import bot_sync_preview

        _, bot, _ = await _linked_pair(db_session, "bprev_stranger@example.com")
        stranger = await _make_user(db_session, "bprev_stranger2@example.com")
        with pytest.raises(HTTPException) as exc:
            await bot_sync_preview(
                bot_id=bot.id, db=db_session, current_user=stranger,
            )
        assert exc.value.status_code == 404
