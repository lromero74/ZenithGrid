"""
Tests for the Bot Budget Rebalancer router.

Covers:
- GET /api/bots/rebalancer?account_id=... returns bots grouped by quote currency
- PUT /api/bots/rebalancer saves group settings and rebalancer fields only (never bot.budget_percentage)
- Validation: sum > max_total_pct → 400, max_total_pct > 150 → 400
- Auth: wrong account → 404/403
- Upsert: saving twice updates existing group, doesn't duplicate
"""

import pytest
from app.utils.timeutil import utcnow
from fastapi import FastAPI
from httpx import AsyncClient, ASGITransport

from app.database import get_db
from app.auth.dependencies import get_current_user
from app.models import Account, Bot, BotProduct, User
from app.models.trading import BotRebalancerGroup


# =============================================================================
# Helpers
# =============================================================================

_SENTINEL = object()


async def _create_user(db_session, email="user@example.com") -> User:
    user = User(
        email=email,
        hashed_password="hashed",
        is_active=True,
        is_superuser=True,  # superuser bypasses RBAC for simplicity in these tests
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()
    return user


async def _create_account(db_session, user: User, name="Test Account") -> Account:
    account = Account(
        user_id=user.id,
        name=name,
        type="cex",
        exchange="coinbase",
        is_active=True,
    )
    db_session.add(account)
    await db_session.flush()
    return account


async def _create_bot(
    db_session,
    user: User,
    account: Account,
    name="Test Bot",
    product_ids=None,
) -> Bot:
    if product_ids is None:
        product_ids = ["ETH-USDC"]
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name=name,
        strategy_type="macd_dca",
        strategy_config={"base_order_fixed": 0.01},
        product_id=product_ids[0],
        product_ids=product_ids,
        is_active=False,
        budget_percentage=0.0,
        bot_rebalancer_enabled=False,
        bot_rebalancer_target_pct=0.0,
    )
    db_session.add(bot)
    await db_session.flush()
    # Create BotProduct records so get_quote_currency() reads from the junction table
    for pid in product_ids:
        db_session.add(BotProduct(bot_id=bot.id, product_id=pid))
    await db_session.flush()
    await db_session.refresh(bot)
    return bot


def _build_app(db_session, current_user: User) -> FastAPI:
    """Build a minimal FastAPI app with the rebalancer router and overridden deps."""
    from app.routers.bots import router as bots_router

    app = FastAPI()
    app.include_router(bots_router)

    async def _override_db():
        yield db_session

    async def _override_user():
        return current_user

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    return app


# =============================================================================
# Tests
# =============================================================================


class TestGetRebalancerState:
    @pytest.mark.asyncio
    async def test_get_rebalancer_state_returns_groups_by_currency(self, db_session):
        """GET returns bots grouped by quote currency with correct defaults."""
        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        bot1 = await _create_bot(
            db_session, user, account, name="Bot USDC 1", product_ids=["ETH-USDC"]
        )
        bot2 = await _create_bot(
            db_session, user, account, name="Bot USDC 2", product_ids=["BTC-USDC"]
        )
        bot3 = await _create_bot(
            db_session, user, account, name="Bot BTC 1", product_ids=["ETH-BTC"]
        )

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(
                f"/api/bots/rebalancer?account_id={account.id}"
            )

        assert response.status_code == 200
        data = response.json()
        # Should have two currency groups: BTC and USDC
        currencies = {g["base_currency"] for g in data}
        assert "USDC" in currencies
        assert "BTC" in currencies

        usdc_group = next(g for g in data if g["base_currency"] == "USDC")
        assert len(usdc_group["bots"]) == 2
        assert usdc_group["max_total_pct"] == 100.0

        btc_group = next(g for g in data if g["base_currency"] == "BTC")
        assert len(btc_group["bots"]) == 1
        _ = bot1.id, bot2.id, bot3.id  # ensure variables are used

    @pytest.mark.asyncio
    async def test_get_rebalancer_state_ignores_stale_cross_quote_junction_rows(
        self, db_session
    ):
        """A converted USDC bot must not remain in the USD group."""
        user = await _create_user(db_session, email="converted@example.com")
        account = await _create_account(db_session, user)
        bot = await _create_bot(
            db_session,
            user,
            account,
            name="Converted USDC Bot",
            product_ids=["BTC-USDC", "ETH-USDC"],
        )
        db_session.add(BotProduct(bot_id=bot.id, product_id="BTC-USD"))
        await db_session.commit()

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(
                f"/api/bots/rebalancer?account_id={account.id}"
            )

        assert response.status_code == 200
        data = response.json()
        assert [group["base_currency"] for group in data] == ["USDC"]
        assert data[0]["bots"][0]["quote_currency"] == "USDC"

    @pytest.mark.asyncio
    async def test_get_rebalancer_state_uses_converted_legacy_product_quote(
        self, db_session
    ):
        """A product_id-only USDC bot must not use its stale USD junction quote."""
        user = await _create_user(db_session, email="legacy-converted@example.com")
        account = await _create_account(db_session, user)
        bot = await _create_bot(
            db_session,
            user,
            account,
            name="Legacy Converted USDC Bot",
            product_ids=["BTC-USD"],
        )
        bot.product_id = "BTC-USDC"
        bot.product_ids = []
        await db_session.commit()

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(
                f"/api/bots/rebalancer?account_id={account.id}"
            )

        assert response.status_code == 200
        data = response.json()
        assert [group["base_currency"] for group in data] == ["USDC"]
        assert data[0]["bots"][0]["quote_currency"] == "USDC"

    @pytest.mark.asyncio
    async def test_get_rebalancer_state_unknown_account_returns_404(self, db_session):
        """GET with non-existent or unowned account returns 404."""
        user = await _create_user(db_session)
        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/api/bots/rebalancer?account_id=99999")

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_get_rebalancer_state_merges_existing_group_settings(
        self, db_session
    ):
        """GET merges existing BotRebalancerGroup settings for a currency."""
        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )
        # Pre-create a group
        group = BotRebalancerGroup(
            account_id=account.id,
            base_currency="USDC",
            max_total_pct=80.0,
            overweight_tolerance_pct=10.0,
            enabled=True,
        )
        db_session.add(group)
        await db_session.flush()

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(
                f"/api/bots/rebalancer?account_id={account.id}"
            )

        assert response.status_code == 200
        data = response.json()
        usdc_group = next(g for g in data if g["base_currency"] == "USDC")
        assert usdc_group["max_total_pct"] == 80.0
        assert usdc_group["overweight_tolerance_pct"] == 10.0
        assert usdc_group["adaptive_enabled"] is False

    @pytest.mark.asyncio
    async def test_get_rebalancer_state_reports_adaptive_enabled(
        self, db_session
    ):
        """GET surfaces the adaptive toggle for the group."""
        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )
        db_session.add(
            BotRebalancerGroup(
                account_id=account.id,
                base_currency="USDC",
                max_total_pct=200.0,
                overweight_tolerance_pct=5.0,
                enabled=True,
                adaptive_enabled=True,
            )
        )
        await db_session.flush()

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(
                f"/api/bots/rebalancer?account_id={account.id}"
            )

        assert response.status_code == 200
        usdc_group = next(
            g for g in response.json() if g["base_currency"] == "USDC"
        )
        assert usdc_group["adaptive_enabled"] is True

    @pytest.mark.asyncio
    async def test_get_rebalancer_state_reports_adaptive_intensity(
        self, db_session
    ):
        """GET surfaces the group's intensity, defaulting to medium."""
        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )
        db_session.add(
            BotRebalancerGroup(
                account_id=account.id,
                base_currency="USDC",
                max_total_pct=200.0,
                overweight_tolerance_pct=5.0,
                enabled=True,
                adaptive_enabled=True,
                adaptive_intensity="heavy",
            )
        )
        await db_session.flush()

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(
                f"/api/bots/rebalancer?account_id={account.id}"
            )

        assert response.status_code == 200
        usdc_group = next(
            g for g in response.json() if g["base_currency"] == "USDC"
        )
        assert usdc_group["adaptive_intensity"] == "heavy"


class TestSaveRebalancer:
    @pytest.mark.asyncio
    async def test_save_rebalancer_does_not_write_budget_percentage(self, db_session):
        """PUT saves group + rebalancer fields but never bot.budget_percentage."""
        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        bot = await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )
        bot.budget_percentage = 33.0  # User-set value, different from the target below
        await db_session.flush()

        payload = {
            "account_id": account.id,
            "base_currency": "USDC",
            "max_total_pct": 100.0,
            "overweight_tolerance_pct": 5.0,
            "bots": [
                {"bot_id": bot.id, "enabled": True, "target_pct": 60.0}
            ],
        }

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.put("/api/bots/rebalancer", json=payload)

        assert response.status_code == 200
        assert response.json()["ok"] is True

        # Reload bot and verify
        await db_session.refresh(bot)
        assert bot.bot_rebalancer_enabled is True
        assert bot.bot_rebalancer_target_pct == 60.0
        assert bot.budget_percentage == 33.0

    @pytest.mark.asyncio
    async def test_save_rebalancer_toggles_adaptive_without_touching_it_when_omitted(
        self, db_session
    ):
        """PUT sets adaptive_enabled explicitly, and leaves it alone when omitted."""
        from sqlalchemy import select

        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        bot = await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )

        def payload(adaptive=_SENTINEL):
            body = {
                "account_id": account.id,
                "base_currency": "USDC",
                "max_total_pct": 100.0,
                "overweight_tolerance_pct": 5.0,
                "bots": [
                    {"bot_id": bot.id, "enabled": True, "target_pct": 60.0}
                ],
            }
            if adaptive is not _SENTINEL:
                body["adaptive_enabled"] = adaptive
            return body

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.put("/api/bots/rebalancer", json=payload(True))
            assert response.status_code == 200

            async def adaptive_flag():
                res = await db_session.execute(
                    select(BotRebalancerGroup).where(
                        BotRebalancerGroup.account_id == account.id,
                        BotRebalancerGroup.base_currency == "USDC",
                    )
                )
                return res.scalar_one().adaptive_enabled

            assert await adaptive_flag() is True

            # Omitted toggle preserves the stored value.
            response = await client.put("/api/bots/rebalancer", json=payload())
            assert response.status_code == 200
            assert await adaptive_flag() is True

            response = await client.put("/api/bots/rebalancer", json=payload(False))
            assert response.status_code == 200
            assert await adaptive_flag() is False

    @pytest.mark.asyncio
    async def test_save_rebalancer_toggles_deal_exchange_without_touching_it_when_omitted(
        self, db_session
    ):
        """Step 1f: PUT sets deal_exchange_enabled explicitly, leaves it alone when omitted.

        Mirrors the adaptive_enabled pattern: absent = unchanged (both
        stored states), explicit true sets it, explicit false clears it,
        and GET reflects the saved value.
        """
        from sqlalchemy import select

        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        bot = await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )

        def payload(flag=_SENTINEL):
            body = {
                "account_id": account.id,
                "base_currency": "USDC",
                "max_total_pct": 100.0,
                "overweight_tolerance_pct": 5.0,
                "bots": [
                    {"bot_id": bot.id, "enabled": True, "target_pct": 60.0}
                ],
            }
            if flag is not _SENTINEL:
                body["deal_exchange_enabled"] = flag
            return body

        async def stored_flag():
            res = await db_session.execute(
                select(BotRebalancerGroup).where(
                    BotRebalancerGroup.account_id == account.id,
                    BotRebalancerGroup.base_currency == "USDC",
                )
            )
            return res.scalar_one().deal_exchange_enabled

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            # Absent on a fresh group: stays off (column default).
            response = await client.put("/api/bots/rebalancer", json=payload())
            assert response.status_code == 200
            assert await stored_flag() is False

            # Explicit true sets it; GET reflects the saved value.
            response = await client.put("/api/bots/rebalancer", json=payload(True))
            assert response.status_code == 200
            assert await stored_flag() is True
            response = await client.get(
                "/api/bots/rebalancer", params={"account_id": account.id}
            )
            assert response.status_code == 200
            groups = {g["base_currency"]: g for g in response.json()}
            assert groups["USDC"]["deal_exchange_enabled"] is True

            # Omitted preserves the stored true.
            response = await client.put("/api/bots/rebalancer", json=payload())
            assert response.status_code == 200
            assert await stored_flag() is True

            # Explicit false clears it.
            response = await client.put("/api/bots/rebalancer", json=payload(False))
            assert response.status_code == 200
            assert await stored_flag() is False

    @pytest.mark.asyncio
    async def test_save_rebalancer_sets_keeps_and_rejects_intensity(
        self, db_session
    ):
        """PUT stores a valid intensity, keeps it when omitted, 400s garbage."""
        from sqlalchemy import select

        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        bot = await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )

        def payload(intensity=_SENTINEL):
            body = {
                "account_id": account.id,
                "base_currency": "USDC",
                "max_total_pct": 100.0,
                "overweight_tolerance_pct": 5.0,
                "bots": [
                    {"bot_id": bot.id, "enabled": True, "target_pct": 60.0}
                ],
            }
            if intensity is not _SENTINEL:
                body["adaptive_intensity"] = intensity
            return body

        async def stored_intensity():
            res = await db_session.execute(
                select(BotRebalancerGroup).where(
                    BotRebalancerGroup.account_id == account.id,
                    BotRebalancerGroup.base_currency == "USDC",
                )
            )
            return res.scalar_one().adaptive_intensity

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.put("/api/bots/rebalancer", json=payload("heavy"))
            assert response.status_code == 200
            assert await stored_intensity() == "heavy"

            # Omitted intensity preserves the stored value.
            response = await client.put("/api/bots/rebalancer", json=payload())
            assert response.status_code == 200
            assert await stored_intensity() == "heavy"

            # Unknown intensity is rejected, stored value untouched.
            response = await client.put("/api/bots/rebalancer", json=payload("turbo"))
            assert response.status_code == 400
            assert await stored_intensity() == "heavy"

    @pytest.mark.asyncio
    async def test_save_rebalancer_sum_exceeds_max_returns_400(self, db_session):
        """PUT returns 400 when sum of enabled bot target_pcts > max_total_pct."""
        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        bot1 = await _create_bot(
            db_session, user, account, name="Bot A", product_ids=["ETH-USDC"]
        )
        bot2 = await _create_bot(
            db_session, user, account, name="Bot B", product_ids=["BTC-USDC"]
        )

        payload = {
            "account_id": account.id,
            "base_currency": "USDC",
            "max_total_pct": 100.0,
            "overweight_tolerance_pct": 5.0,
            "bots": [
                {"bot_id": bot1.id, "enabled": True, "target_pct": 70.0},
                {"bot_id": bot2.id, "enabled": True, "target_pct": 50.0},  # 120 > 100
            ],
        }

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.put("/api/bots/rebalancer", json=payload)

        assert response.status_code == 400
        assert "exceeds" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_save_rebalancer_invalid_max_pct_returns_400(self, db_session):
        """PUT returns 400 when max_total_pct > 300 (the schema max)."""
        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        bot = await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )

        payload = {
            "account_id": account.id,
            "base_currency": "USDC",
            "max_total_pct": 400.0,  # Invalid: > 300
            "overweight_tolerance_pct": 5.0,
            "bots": [{"bot_id": bot.id, "enabled": True, "target_pct": 100.0}],
        }

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.put("/api/bots/rebalancer", json=payload)

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_save_rebalancer_wrong_account_returns_403(self, db_session):
        """PUT returns 403 when account_id belongs to a different user."""
        owner = await _create_user(db_session, email="owner@example.com")
        attacker = await _create_user(db_session, email="attacker@example.com")
        account = await _create_account(db_session, owner)
        bot = await _create_bot(
            db_session, owner, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )

        payload = {
            "account_id": account.id,
            "base_currency": "USDC",
            "max_total_pct": 100.0,
            "overweight_tolerance_pct": 5.0,
            "bots": [{"bot_id": bot.id, "enabled": True, "target_pct": 50.0}],
        }

        # Request made as the attacker
        app = _build_app(db_session, attacker)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.put("/api/bots/rebalancer", json=payload)

        assert response.status_code == 403

    @pytest.mark.asyncio
    async def test_save_rebalancer_upserts_group(self, db_session):
        """Saving twice updates the existing group, does not create a duplicate."""
        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        bot = await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )

        payload = {
            "account_id": account.id,
            "base_currency": "USDC",
            "max_total_pct": 100.0,
            "overweight_tolerance_pct": 5.0,
            "bots": [{"bot_id": bot.id, "enabled": True, "target_pct": 40.0}],
        }

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            r1 = await client.put("/api/bots/rebalancer", json=payload)
        assert r1.status_code == 200

        # Save again with different values
        payload["max_total_pct"] = 120.0
        payload["bots"][0]["target_pct"] = 80.0

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            r2 = await client.put("/api/bots/rebalancer", json=payload)
        assert r2.status_code == 200

        # Verify only one group exists
        from sqlalchemy import select, func
        count_q = await db_session.execute(
            select(func.count()).where(
                BotRebalancerGroup.account_id == account.id,
                BotRebalancerGroup.base_currency == "USDC",
            )
        )
        assert count_q.scalar() == 1

        # Verify updated values
        group_q = await db_session.execute(
            select(BotRebalancerGroup).where(
                BotRebalancerGroup.account_id == account.id,
                BotRebalancerGroup.base_currency == "USDC",
            )
        )
        group = group_q.scalar_one()
        assert group.max_total_pct == 120.0

        await db_session.refresh(bot)
        # Save never writes budget_percentage: it stays at its created value
        # even though the slot targets moved 40.0 -> 80.0 across the two saves.
        assert bot.budget_percentage == 0.0

    @pytest.mark.asyncio
    async def test_save_rebalancer_disabled_bot_not_written(self, db_session):
        """Disabled bot slot: sets rebalancer_enabled=False but does not change budget_percentage."""
        user = await _create_user(db_session)
        account = await _create_account(db_session, user)
        bot = await _create_bot(
            db_session, user, account, name="Bot USDC", product_ids=["ETH-USDC"]
        )
        bot.budget_percentage = 33.0  # Pre-set budget
        await db_session.flush()

        payload = {
            "account_id": account.id,
            "base_currency": "USDC",
            "max_total_pct": 100.0,
            "overweight_tolerance_pct": 5.0,
            "bots": [{"bot_id": bot.id, "enabled": False, "target_pct": 0.0}],
        }

        app = _build_app(db_session, user)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.put("/api/bots/rebalancer", json=payload)

        assert response.status_code == 200
        await db_session.refresh(bot)
        assert bot.bot_rebalancer_enabled is False
        # budget_percentage should NOT be overwritten for disabled slots
        assert bot.budget_percentage == 33.0


class TestRebalancerSharedMemberAccess:
    """Rebalancer GET is visible to any account member; PUT is owner-only."""

    @pytest.mark.asyncio
    async def test_shadow_member_sees_owner_bots_in_rebalancer(self, db_session):
        """Shadow-member access: rebalancer GET lists the owner's bots on a shared account."""
        from app.models.sharing import AccountMembership

        owner = await _create_user(db_session, email="reb_owner@example.com")
        member = User(
            email="reb_shadow@example.com",
            hashed_password="x", is_active=True, is_superuser=False,
            created_at=utcnow(),
        )
        db_session.add(member)
        await db_session.flush()

        account = await _create_account(db_session, owner, name="Shared reb")
        await _create_bot(
            db_session, owner, account, name="Owner Bot", product_ids=["ETH-USDC"]
        )

        db_session.add(AccountMembership(
            account_id=account.id, user_id=member.id, role="shadow",
            invited_by_user_id=owner.id, expires_at=None,
        ))
        await db_session.flush()

        app = _build_app(db_session, member)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(f"/api/bots/rebalancer?account_id={account.id}")

        assert response.status_code == 200
        data = response.json()
        usdc_group = next(g for g in data if g["base_currency"] == "USDC")
        assert len(usdc_group["bots"]) == 1
        assert usdc_group["bots"][0]["name"] == "Owner Bot"

    @pytest.mark.asyncio
    async def test_shadow_member_cannot_save_rebalancer(self, db_session):
        """Security: non-owner members get 403 when trying to save rebalancer settings."""
        from app.models.sharing import AccountMembership

        owner = await _create_user(db_session, email="reb_owner2@example.com")
        from app.models import Group, Permission, Role

        # Holds bots:write so the RBAC guard passes and the account-ownership
        # check (non-owner members cannot save rebalancer settings) is what rejects.
        write_role = Role(name="reb_writer", is_system=False)
        write_role.permissions = [Permission(name="bots:write")]
        write_group = Group(name="reb_writers", is_system=False)
        write_group.roles = [write_role]
        manager = User(
            email="reb_manager@example.com",
            hashed_password="x", is_active=True, is_superuser=False,
            created_at=utcnow(),
        )
        manager.groups = [write_group]
        db_session.add(manager)
        await db_session.flush()

        account = await _create_account(db_session, owner, name="Shared reb 2")
        bot = await _create_bot(
            db_session, owner, account, name="Owner Bot 2", product_ids=["ETH-USDC"]
        )

        db_session.add(AccountMembership(
            account_id=account.id, user_id=manager.id, role="manager",
            invited_by_user_id=owner.id, expires_at=None,
        ))
        await db_session.flush()

        payload = {
            "account_id": account.id,
            "base_currency": "USDC",
            "max_total_pct": 100.0,
            "overweight_tolerance_pct": 5.0,
            "bots": [{"bot_id": bot.id, "enabled": True, "target_pct": 50.0}],
        }

        app = _build_app(db_session, manager)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.put("/api/bots/rebalancer", json=payload)

        assert response.status_code == 403
