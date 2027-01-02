"""
Tests for backend/app/bot_routers/bot_crud_router.py

Covers bot CRUD operations: create, read, update, delete, clone,
copy-to-account, stats, and strategy listing endpoints.
"""

import pytest
from app.utils.timeutil import utcnow
from unittest.mock import AsyncMock, patch

from app.models import Account, Bot, Position, User


# =============================================================================
# Helpers
# =============================================================================


def _make_user(db_session, email="crud@example.com"):
    """Create and flush a test user."""
    user = User(
        email=email,
        hashed_password="hashed",
        is_active=True,
        is_superuser=False,
        created_at=utcnow(),
    )
    return user


async def _make_bot(db_session, user, name="TestBot", strategy_type="grid_trading",
                    product_id="ETH-BTC", is_active=False, strategy_config=None):
    """Create, flush, and return a test bot."""
    bot = Bot(
        user_id=user.id,
        name=name,
        strategy_type=strategy_type,
        strategy_config=strategy_config or {"upper_price": 1.0, "lower_price": 0.5, "grid_levels": 5},
        product_id=product_id,
        product_ids=[product_id],
        is_active=is_active,
        budget_percentage=5.0,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(bot)
    await db_session.flush()
    return bot


# =============================================================================
# POST /bots/ (create)
# =============================================================================


class TestCreateBot:
    """Tests for POST /bots/"""

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    @patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
    @patch("app.services.bot_validation_service.auto_correct_market_focus")
    @patch("app.services.bot_validation_service.validate_quote_currency", return_value="BTC")
    async def test_create_bot_success(
        self, mock_validate_quote, mock_auto_correct, mock_bidir, mock_get_strategy, db_session
    ):
        """Happy path: creates a new bot with valid data."""
        from app.bot_routers.bot_crud_router import create_bot
        from app.bot_routers.schemas import BotCreate

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        bot_data = BotCreate(
            name="My New Bot",
            strategy_type="grid_trading",
            strategy_config={"upper_limit": 1.0, "lower_limit": 0.5, "grid_levels": 5},
            product_id="ETH-BTC",
            product_ids=["ETH-BTC"],
        )

        result = await create_bot(bot_data=bot_data, db=db_session, current_user=user)
        assert result.name == "My New Bot"
        assert result.strategy_type == "grid_trading"
        assert result.is_active is False
        assert result.open_positions_count == 0

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    @patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
    @patch("app.services.bot_validation_service.auto_correct_market_focus")
    @patch("app.services.bot_validation_service.validate_quote_currency", return_value="BTC")
    async def test_create_bot_rejects_out_of_bounds_param(
        self, mock_validate_quote, mock_auto_correct, mock_bidir, mock_get_strategy, db_session
    ):
        """A strategy_config value outside the declared parameter bounds is rejected
        (max_concurrent_deals max is 1000) — closes the API-direct over-range hole."""
        from app.bot_routers.bot_crud_router import create_bot
        from app.bot_routers.schemas import BotCreate
        from app.exceptions import ValidationError

        user = _make_user(db_session, email="bounds@example.com")
        db_session.add(user)
        await db_session.flush()

        bot_data = BotCreate(
            name="Over Range Bot",
            strategy_type="indicator_based",
            strategy_config={"max_concurrent_deals": 99999},
            product_id="ETH-BTC",
            product_ids=["ETH-BTC"],
        )

        with pytest.raises(ValidationError) as exc_info:
            await create_bot(bot_data=bot_data, db=db_session, current_user=user)
        assert exc_info.value.status_code == 400
        assert "Max Concurrent Deals" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_create_bot_unknown_strategy_returns_400(self, db_session):
        """Failure: unknown strategy_type returns 400."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import create_bot
        from app.bot_routers.schemas import BotCreate

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        bot_data = BotCreate(
            name="Bad Strategy Bot",
            strategy_type="totally_fake_strategy",
            strategy_config={},
            product_id="ETH-BTC",
        )

        with pytest.raises(HTTPException) as exc_info:
            await create_bot(bot_data=bot_data, db=db_session, current_user=user)
        assert exc_info.value.status_code == 400
        assert "Unknown strategy" in exc_info.value.detail

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    @patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
    @patch("app.services.bot_validation_service.auto_correct_market_focus")
    @patch("app.services.bot_validation_service.validate_quote_currency", return_value="BTC")
    async def test_create_bot_duplicate_name_returns_400(
        self, mock_validate_quote, mock_auto_correct, mock_bidir, mock_get_strategy, db_session
    ):
        """Failure: duplicate bot name for same user returns 400."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import create_bot
        from app.bot_routers.schemas import BotCreate

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        # Create first bot
        bot = Bot(
            user_id=user.id,
            name="Duplicate Name",
            strategy_type="grid_trading",
            strategy_config={"upper_limit": 1.0, "lower_limit": 0.5, "grid_levels": 5},
            product_id="ETH-BTC",
            product_ids=["ETH-BTC"],
            is_active=False,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        db_session.add(bot)
        await db_session.flush()

        bot_data = BotCreate(
            name="Duplicate Name",
            strategy_type="grid_trading",
            strategy_config={"upper_limit": 1.0, "lower_limit": 0.5, "grid_levels": 5},
            product_id="ETH-BTC",
            product_ids=["ETH-BTC"],
        )

        with pytest.raises(HTTPException) as exc_info:
            await create_bot(bot_data=bot_data, db=db_session, current_user=user)
        assert exc_info.value.status_code == 400
        assert "already exists" in exc_info.value.detail

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    @patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
    async def test_create_bot_derives_quote_currency_from_selected_pairs(
        self, mock_bidir, mock_get_strategy, db_session
    ):
        """Regression: USD-selected bots must not persist stale USDC quote config."""
        from app.bot_routers.bot_crud_router import create_bot
        from app.bot_routers.schemas import BotCreate

        user = _make_user(db_session, email="usd_quote_create@example.com")
        db_session.add(user)
        await db_session.flush()

        bot_data = BotCreate(
            name="USD Scanner",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USDC", "max_concurrent_deals": 10},
            product_id="BTC-USD",
            product_ids=["BTC-USD", "ETH-USD", "SOL-USD"],
        )

        result = await create_bot(bot_data=bot_data, db=db_session, current_user=user)

        assert result.quote_currency == "USD"
        assert result.strategy_config["quote_currency"] == "USD"

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    async def test_create_bot_rejects_mixed_quote_pairs(self, mock_get_strategy, db_session):
        """Failure: one bot cannot mix USD, BTC, USDC, etc. quoted products."""
        from app.bot_routers.bot_crud_router import create_bot
        from app.bot_routers.schemas import BotCreate
        from app.exceptions import ValidationError

        user = _make_user(db_session, email="mixed_quote_create@example.com")
        db_session.add(user)
        await db_session.flush()

        bot_data = BotCreate(
            name="Mixed Scanner",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD"},
            product_id="BTC-USD",
            product_ids=["BTC-USD", "ETH-USDC"],
        )

        with pytest.raises(ValidationError) as exc_info:
            await create_bot(bot_data=bot_data, db=db_session, current_user=user)
        assert exc_info.value.status_code == 400
        assert "same quote currency" in exc_info.value.message


# =============================================================================
# GET /bots/{bot_id}
# =============================================================================


class TestGetBot:
    """Tests for GET /bots/{bot_id}"""

    @pytest.mark.asyncio
    async def test_get_existing_bot(self, db_session):
        """Happy path: returns bot details for valid bot_id."""
        from app.bot_routers.bot_crud_router import get_bot

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)

        result = await get_bot(bot_id=bot.id, db=db_session, current_user=user)
        assert result.id == bot.id
        assert result.name == "TestBot"

    @pytest.mark.asyncio
    async def test_get_nonexistent_bot_returns_404(self, db_session):
        """Failure: non-existent bot_id returns 404."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import get_bot

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await get_bot(bot_id=99999, db=db_session, current_user=user)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_get_bot_belonging_to_other_user_returns_404(self, db_session):
        """Security: user cannot see another user's bot."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import get_bot

        user1 = _make_user(db_session, email="user1@example.com")
        user2 = _make_user(db_session, email="user2@example.com")
        db_session.add_all([user1, user2])
        await db_session.flush()

        bot = await _make_bot(db_session, user1, name="User1Bot")

        with pytest.raises(HTTPException) as exc_info:
            await get_bot(bot_id=bot.id, db=db_session, current_user=user2)
        assert exc_info.value.status_code == 404


# =============================================================================
# GET /bots/ (list)
# =============================================================================


class TestListBots:
    """Tests for GET /bots/"""

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_empty(self, mock_coinbase, db_session):
        """Happy path: returns empty list when user has no bots."""
        from app.bot_routers.bot_crud_router import list_bots

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        result = await list_bots(db=db_session, current_user=user)
        assert result == []

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_returns_user_bots(self, mock_coinbase, db_session):
        """Happy path: returns bots for current user only."""
        from app.bot_routers.bot_crud_router import list_bots

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        await _make_bot(db_session, user, name="Bot1")
        await _make_bot(db_session, user, name="Bot2")

        result = await list_bots(db=db_session, current_user=user)
        assert len(result) == 2

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_active_only_filter(self, mock_coinbase, db_session):
        """Edge case: active_only=True filters inactive bots."""
        from app.bot_routers.bot_crud_router import list_bots

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        await _make_bot(db_session, user, name="ActiveBot", is_active=True)
        await _make_bot(db_session, user, name="InactiveBot", is_active=False)

        result = await list_bots(active_only=True, db=db_session, current_user=user)
        assert len(result) == 1
        assert result[0].name == "ActiveBot"

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_deal_exchange_fields_scoped_per_account(self, mock_coinbase, db_session):
        """Deal-exchange bot-list fields: borrower/lender net slots and the
        counting allowance come from the group's ledger, scoped to the
        bot's own account — an identically set up second account of the
        same user shows no bleed."""
        from decimal import Decimal

        from app.bot_routers.bot_crud_router import list_bots
        from app.models import BotRebalancerGroup
        from app.models.trading_activity import DealExchangeEvent, DealExchangeLeg

        user = _make_user(db_session, email="dxlist@example.com")
        db_session.add(user)
        await db_session.flush()

        async def setup_account(name):
            account = Account(user_id=user.id, name=name, type="paper", is_active=True)
            db_session.add(account)
            await db_session.flush()
            group = BotRebalancerGroup(
                account_id=account.id, base_currency="USD",
                deal_exchange_enabled=True, enabled=True,
            )
            db_session.add(group)
            await db_session.flush()
            bots = {}
            for bot_name, target in (("Borrower", 40.0), ("Lender", 10.0), ("Neutral", 10.0)):
                bot = await _make_bot(
                    db_session, user, name=f"{name}-{bot_name}",
                    strategy_type="indicator_based", product_id="BTC-USD",
                    strategy_config={"max_concurrent_deals": 10},
                )
                bot.account_id = account.id
                bot.bot_rebalancer_enabled = True
                bot.bot_rebalancer_target_pct = target
                bots[bot_name] = bot
            await db_session.flush()
            return account, group, bots

        account, group, bots = await setup_account("DXMain")
        other_account, _ogroup, other_bots = await setup_account("DXOther")

        event = DealExchangeEvent(
            account_id=account.id, group_id=group.id, cycle_key="c1",
            kind="borrow", borrower_bot_id=bots["Borrower"].id,
            borrower_points=Decimal("4"),
        )
        event.legs = [DealExchangeLeg(
            lender_bot_id=bots["Lender"].id, slots=2,
            points=Decimal("4"), dust_spent=Decimal("0"), dust_created=Decimal("0"),
        )]
        db_session.add(event)
        await db_session.flush()

        result = await list_bots(account_id=account.id, db=db_session, current_user=user)
        by_name = {b.name: b for b in result}
        borrower = by_name[f"{account.name}-Borrower"]
        assert borrower.deal_exchange_net_slots == 1
        assert borrower.effective_max_deals == 11
        lender = by_name[f"{account.name}-Lender"]
        assert lender.deal_exchange_net_slots == -2
        assert lender.effective_max_deals == 8
        neutral = by_name[f"{account.name}-Neutral"]
        assert neutral.deal_exchange_net_slots == 0
        assert neutral.effective_max_deals == 10

        # Second account (same user, no ledger activity): no bleed.
        other = await list_bots(account_id=other_account.id, db=db_session, current_user=user)
        for bot in other:
            assert bot.deal_exchange_net_slots == 0
            assert bot.effective_max_deals == 10

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_filters_by_account_id(self, mock_coinbase, db_session):
        """Happy path: account_id returns only bots from the selected accessible account."""
        from app.bot_routers.bot_crud_router import list_bots

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        account1 = Account(user_id=user.id, name="One", type="cex", is_active=True)
        account2 = Account(user_id=user.id, name="Two", type="cex", is_active=True)
        db_session.add_all([account1, account2])
        await db_session.flush()

        bot1 = await _make_bot(db_session, user, name="AccountOneBot")
        bot1.account_id = account1.id
        bot2 = await _make_bot(db_session, user, name="AccountTwoBot")
        bot2.account_id = account2.id
        await db_session.flush()

        result = await list_bots(account_id=account1.id, db=db_session, current_user=user)

        assert [bot.name for bot in result] == ["AccountOneBot"]

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_inaccessible_account_returns_404(self, mock_coinbase, db_session):
        """Security: inaccessible account_id is collapsed into 404."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import list_bots

        owner = _make_user(db_session, email="owner@example.com")
        viewer = _make_user(db_session, email="viewer@example.com")
        db_session.add_all([owner, viewer])
        await db_session.flush()

        other_account = Account(user_id=owner.id, name="Owner Account", type="cex", is_active=True)
        db_session.add(other_account)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await list_bots(account_id=other_account.id, db=db_session, current_user=viewer)

        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_does_not_leak_other_user_bots(self, mock_coinbase, db_session):
        """Security: user does not see other users' bots."""
        from app.bot_routers.bot_crud_router import list_bots

        user1 = _make_user(db_session, email="listuser1@example.com")
        user2 = _make_user(db_session, email="listuser2@example.com")
        db_session.add_all([user1, user2])
        await db_session.flush()

        await _make_bot(db_session, user1, name="User1OnlyBot")

        result = await list_bots(db=db_session, current_user=user2)
        assert len(result) == 0

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_position_counts_require_exact_returned_account(
        self, mock_coinbase, db_session
    ):
        """Position batches reject same-user and other-user account decoys."""
        from app.bot_routers.bot_crud_router import list_bots

        user = _make_user(db_session, email="position_scope@example.com")
        other_user = _make_user(db_session, email="position_scope_other@example.com")
        db_session.add_all([user, other_user])
        await db_session.flush()
        account = Account(user_id=user.id, name="Selected", type="cex", is_active=True)
        same_user_other = Account(user_id=user.id, name="Other", type="cex", is_active=True)
        different_user = Account(user_id=other_user.id, name="Foreign", type="cex", is_active=True)
        db_session.add_all([account, same_user_other, different_user])
        await db_session.flush()
        bot = await _make_bot(db_session, user, name="Selected Bot")
        bot.account_id = account.id
        foreign_bot = await _make_bot(db_session, other_user, name="Foreign Bot")
        foreign_bot.account_id = different_user.id
        await db_session.flush()

        def _position(bot_id, owner, account_id, product_id):
            return Position(
                bot_id=bot_id,
                user_id=owner.id,
                account_id=account_id,
                product_id=product_id,
                status="closed",
                initial_quote_balance=1.0,
                max_quote_allowed=1.0,
            )

        db_session.add_all([
            _position(bot.id, user, account.id, "ETH-USD"),
            _position(bot.id, user, same_user_other.id, "BTC-USD"),
            _position(foreign_bot.id, other_user, different_user.id, "SOL-USD"),
        ])
        await db_session.flush()

        result = await list_bots(
            account_id=account.id,
            db=db_session,
            current_user=user,
        )

        assert len(result) == 1
        assert result[0].total_positions_count == 1

    @pytest.mark.asyncio
    async def test_list_bots_paper_only_user_gets_stats(self, db_session):
        """Happy path: paper-only user (no real CEX) gets PnL/win rate stats."""
        from app.bot_routers.bot_crud_router import list_bots
        from app.exceptions import ExchangeUnavailableError

        user = _make_user(db_session, email="demo_paper@example.com")
        db_session.add(user)
        await db_session.flush()

        # Create paper trading account
        paper_account = Account(
            user_id=user.id, name="Paper Account", type="cex",
            is_active=True, is_paper_trading=True,
        )
        db_session.add(paper_account)
        await db_session.flush()

        bot = await _make_bot(db_session, user, name="PaperBot")
        bot.account_id = paper_account.id
        await db_session.flush()

        # Add closed positions with profit data
        pos1 = Position(
            bot_id=bot.id, user_id=user.id, product_id="ETH-BTC",
            account_id=paper_account.id, status="closed",
            profit_quote=0.02, profit_usd=2000.0,
            initial_quote_balance=1.0, max_quote_allowed=0.25,
        )
        pos2 = Position(
            bot_id=bot.id, user_id=user.id, product_id="ETH-BTC",
            account_id=paper_account.id, status="closed",
            profit_quote=-0.005, profit_usd=-500.0,
            initial_quote_balance=1.0, max_quote_allowed=0.25,
        )
        db_session.add_all([pos1, pos2])
        await db_session.flush()

        # Mock: get_coinbase_from_db raises (no real CEX account)
        # Mock: get_exchange_client_for_account returns a mock paper client
        mock_paper_client = AsyncMock()
        mock_paper_client.calculate_aggregate_btc_value = AsyncMock(return_value=0.5)
        mock_paper_client.calculate_aggregate_usd_value = AsyncMock(return_value=50000.0)
        mock_paper_client.get_current_price = AsyncMock(return_value=0.04)

        async def _agg_quote(currency, **kwargs):
            return 0.5 if currency == "BTC" else 50000.0

        mock_paper_client.calculate_market_budget = AsyncMock(side_effect=_agg_quote)

        with patch(
            "app.bot_routers.bot_crud_router.get_coinbase_from_db",
            new_callable=AsyncMock, side_effect=ExchangeUnavailableError("No CEX")
        ), patch(
            "app.bot_routers.bot_crud_router.get_exchange_client_for_account",
            new_callable=AsyncMock, return_value=mock_paper_client
        ):
            result = await list_bots(db=db_session, current_user=user)

        assert len(result) == 1
        bot_resp = result[0]
        # Stats should be populated, not zero
        assert bot_resp.win_rate == pytest.approx(50.0)
        assert bot_resp.total_pnl_btc == pytest.approx(0.015)
        assert bot_resp.closed_positions_count == 2

    @pytest.mark.asyncio
    async def test_list_bots_no_accounts_at_all_returns_basic_response(self, db_session):
        """Edge case: user with no accounts at all still gets position counts."""
        from app.bot_routers.bot_crud_router import list_bots
        from app.exceptions import ExchangeUnavailableError

        user = _make_user(db_session, email="no_accounts@example.com")
        db_session.add(user)
        await db_session.flush()

        await _make_bot(db_session, user, name="OrphanBot")

        with patch(
            "app.bot_routers.bot_crud_router.get_coinbase_from_db",
            new_callable=AsyncMock, side_effect=ExchangeUnavailableError("No CEX")
        ), patch(
            "app.bot_routers.bot_crud_router.get_exchange_client_for_account",
            new_callable=AsyncMock, return_value=None
        ):
            result = await list_bots(db=db_session, current_user=user)

        assert len(result) == 1
        assert result[0].open_positions_count == 0
        assert result[0].total_positions_count == 0


# =============================================================================
# PUT /bots/{bot_id}
# =============================================================================


class TestUpdateBot:
    """Tests for PUT /bots/{bot_id}"""

    @pytest.mark.asyncio
    @patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
    @patch("app.services.bot_validation_service.auto_correct_market_focus")
    @patch("app.services.bot_validation_service.validate_quote_currency", return_value="BTC")
    async def test_update_bot_name(
        self, mock_validate_quote, mock_auto_correct, mock_bidir, db_session
    ):
        """Happy path: bot name is updated."""
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)

        update_data = BotUpdate(name="Renamed Bot")
        result = await update_bot(
            bot_id=bot.id, bot_update=update_data, db=db_session, current_user=user
        )
        assert result.name == "Renamed Bot"

    @pytest.mark.asyncio
    async def test_update_nonexistent_bot_returns_404(self, db_session):
        """Failure: updating non-existent bot returns 404."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await update_bot(
                bot_id=99999, bot_update=BotUpdate(name="X"),
                db=db_session, current_user=user
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    @patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
    @patch("app.services.bot_validation_service.auto_correct_market_focus")
    @patch("app.services.bot_validation_service.validate_quote_currency", return_value="BTC")
    async def test_update_bot_duplicate_name_returns_400(
        self, mock_validate_quote, mock_auto_correct, mock_bidir, db_session
    ):
        """Failure: renaming bot to existing name returns 400."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        await _make_bot(db_session, user, name="ExistingName")
        bot2 = await _make_bot(db_session, user, name="OtherBot")

        with pytest.raises(HTTPException) as exc_info:
            await update_bot(
                bot_id=bot2.id, bot_update=BotUpdate(name="ExistingName"),
                db=db_session, current_user=user
            )
        assert exc_info.value.status_code == 400
        assert "already exists" in exc_info.value.detail

    @pytest.mark.asyncio
    @patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
    @patch("app.services.bot_validation_service.auto_correct_market_focus")
    @patch("app.services.bot_validation_service.validate_quote_currency", return_value="BTC")
    async def test_update_bot_invalid_strategy_config_returns_400(
        self, mock_validate_quote, mock_auto_correct, mock_bidir, db_session
    ):
        """Failure: invalid strategy config returns 400."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)

        # grid_trading validates config; pass something that triggers ValueError
        with patch(
            "app.bot_routers.bot_crud_router.StrategyRegistry.get_strategy",
            side_effect=ValueError("bad config"),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await update_bot(
                    bot_id=bot.id,
                    bot_update=BotUpdate(strategy_config={"bad": True}),
                    db=db_session, current_user=user,
                )
            assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    @patch("app.services.bot_validation_service.validate_strategy_config_bounds")
    @patch("app.services.bot_validation_service.auto_correct_market_focus")
    @patch("app.services.bot_validation_service.validate_quote_currency", return_value="BTC")
    async def test_update_bot_strategy_config_leaves_open_deal_budgets_untouched(
        self, mock_validate_quote, mock_auto_correct, mock_bounds, mock_get_strategy, db_session
    ):
        """Bot-config saves affect new deals only: open deals keep byte-identical budgets."""
        from sqlalchemy import select
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate
        from app.models import Account, Position

        user = _make_user(db_session, email="bot_save_budget@example.com")
        db_session.add(user)
        await db_session.flush()
        account = Account(
            user_id=user.id, name="Budget Account", type="cex",
            exchange="coinbase", is_active=True,
        )
        db_session.add(account)
        await db_session.flush()
        bot = await _make_bot(
            db_session, user,
            name="Budget Bot",
            strategy_type="indicator_based",
            strategy_config={
                "quote_currency": "BTC",
                "max_concurrent_deals": 10,
                "max_safety_orders": 2,
                "base_order_btc": 0.01,
                "safety_order_btc": 0.01,
                "volume_scale": 1.0,
            },
        )
        pos = Position(
            bot_id=bot.id,
            account_id=account.id,
            product_id="ETH-BTC",
            status="open",
            opened_at=utcnow(),
            initial_quote_balance=1.0,
            max_quote_allowed=0.03,
            total_quote_spent=0.01,
            total_base_acquired=0.5,
            average_buy_price=0.02,
            strategy_config_snapshot={
                "max_safety_orders": 2,
                "base_order_btc": 0.01,
                "safety_order_btc": 0.01,
                "volume_scale": 1.0,
            },
        )
        db_session.add(pos)
        await db_session.flush()
        before_budget = pos.max_quote_allowed
        before_snapshot = dict(pos.strategy_config_snapshot)

        await update_bot(
            bot_id=bot.id,
            bot_update=BotUpdate(strategy_config={
                "quote_currency": "BTC",
                "max_concurrent_deals": 10,
                "max_safety_orders": 5,
                "base_order_btc": 0.01,
                "safety_order_btc": 0.01,
                "volume_scale": 1.0,
            }),
            db=db_session, current_user=user,
        )

        db_result = await db_session.execute(select(Position).where(Position.id == pos.id))
        refreshed = db_result.scalars().first()
        assert refreshed.max_quote_allowed == before_budget
        assert refreshed.strategy_config_snapshot == before_snapshot

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    @patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
    async def test_update_bot_derives_quote_currency_from_final_pairs(
        self, mock_bidir, mock_get_strategy, db_session
    ):
        """Regression: updating to USD pairs overwrites stale strategy quote."""
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate

        user = _make_user(db_session, email="usd_quote_update@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(
            db_session,
            user,
            name="Quote Update Bot",
            product_id="ETH-USDC",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USDC", "max_concurrent_deals": 10},
        )

        result = await update_bot(
            bot_id=bot.id,
            bot_update=BotUpdate(product_ids=["BTC-USD", "ETH-USD"]),
            db=db_session,
            current_user=user,
        )

        assert result.quote_currency == "USD"
        assert result.strategy_config["quote_currency"] == "USD"

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    async def test_update_bot_quote_change_resets_only_edited_bot_rebalancer_state(
        self, mock_get_strategy, db_session
    ):
        """A group change must not carry a USD allocation into the USDC group."""
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate
        from app.services.rebalance import rebalancer_gates

        user = _make_user(db_session, email="quote_group_reset@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(
            db_session,
            user,
            name="Changing Quote Bot",
            product_id="ETH-USD",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD", "max_concurrent_deals": 10},
        )
        untouched = await _make_bot(
            db_session,
            user,
            name="Untouched Bot",
            product_id="BTC-USD",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD", "max_concurrent_deals": 10},
        )
        bot.bot_rebalancer_enabled = True
        bot.bot_rebalancer_target_pct = 30.0
        untouched.bot_rebalancer_enabled = True
        untouched.bot_rebalancer_target_pct = 20.0
        rebalancer_gates.mark_gated(bot.id)
        rebalancer_gates.mark_overweight(bot.id)
        rebalancer_gates.mark_gated(untouched.id)
        await db_session.flush()

        result = await update_bot(
            bot_id=bot.id,
            bot_update=BotUpdate(product_ids=["ETH-USDC"]),
            db=db_session,
            current_user=user,
        )

        assert result.quote_currency == "USDC"
        assert result.bot_rebalancer_enabled is False
        assert result.bot_rebalancer_target_pct == 0.0
        assert result.budget_percentage == 5.0
        assert rebalancer_gates.is_rebalancer_gated(bot.id) is False
        assert rebalancer_gates.is_rebalancer_bot_overweight(bot.id) is False
        assert untouched.bot_rebalancer_enabled is True
        assert untouched.bot_rebalancer_target_pct == 20.0
        assert rebalancer_gates.is_rebalancer_gated(untouched.id) is True
        rebalancer_gates.clear_gated(untouched.id)

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    async def test_update_bot_same_quote_preserves_rebalancer_state(
        self, mock_get_strategy, db_session
    ):
        """Changing products inside one quote group preserves its configured slot."""
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate

        user = _make_user(db_session, email="same_quote_group@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(
            db_session,
            user,
            name="Same Quote Bot",
            product_id="ETH-USD",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD", "max_concurrent_deals": 10},
        )
        bot.bot_rebalancer_enabled = True
        bot.bot_rebalancer_target_pct = 30.0
        await db_session.flush()

        result = await update_bot(
            bot_id=bot.id,
            bot_update=BotUpdate(product_ids=["BTC-USD"]),
            db=db_session,
            current_user=user,
        )

        assert result.quote_currency == "USD"
        assert result.bot_rebalancer_enabled is True
        assert result.bot_rebalancer_target_pct == 30.0

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    async def test_update_bot_replaces_loaded_junction_products_on_quote_change(
        self, mock_get_strategy, db_session
    ):
        """Changing quote currency replaces the selected junction rows;
        old-quote rows remain only as deselection memory."""
        from sqlalchemy import select

        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate
        from app.models import BotProduct

        user = _make_user(db_session, email="junction_quote_change@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(
            db_session,
            user,
            name="Junction Quote Change Bot",
            product_id="BTC-USD",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD", "max_concurrent_deals": 10},
        )
        bot.product_ids = ["BTC-USD", "ETH-USD"]
        db_session.add_all([
            BotProduct(bot_id=bot.id, product_id="BTC-USD"),
            BotProduct(bot_id=bot.id, product_id="ETH-USD"),
        ])
        await db_session.commit()
        db_session.expire(bot, ["products"])

        result = await update_bot(
            bot_id=bot.id,
            bot_update=BotUpdate(
                product_id="BTC-USDC",
                product_ids=["BTC-USDC", "ETH-USDC"],
            ),
            db=db_session,
            current_user=user,
        )
        junction_products = set(
            (
                await db_session.execute(
                    select(BotProduct.product_id).where(
                        BotProduct.bot_id == bot.id,
                        BotProduct.deselected.is_(False),
                    )
                )
            ).scalars()
        )
        deselected_products = set(
            (
                await db_session.execute(
                    select(BotProduct.product_id).where(
                        BotProduct.bot_id == bot.id,
                        BotProduct.deselected.is_(True),
                    )
                )
            ).scalars()
        )

        assert junction_products == {"BTC-USDC", "ETH-USDC"}
        # Old-quote rows stay as deselection memory, never selected.
        assert deselected_products == {"BTC-USD", "ETH-USD"}
        assert result.quote_currency == "USDC"

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    async def test_update_legacy_single_product_replaces_junction_on_quote_change(
        self, mock_get_strategy, db_session
    ):
        """A product_id-only conversion must replace the legacy junction row."""
        from sqlalchemy import select

        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate
        from app.models import BotProduct

        user = _make_user(db_session, email="legacy_junction_quote_change@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(
            db_session,
            user,
            name="Legacy Junction Quote Change Bot",
            product_id="BTC-USD",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD", "max_concurrent_deals": 10},
        )
        bot.product_ids = []
        db_session.add(BotProduct(bot_id=bot.id, product_id="BTC-USD"))
        await db_session.commit()
        db_session.expire(bot, ["products"])

        result = await update_bot(
            bot_id=bot.id,
            bot_update=BotUpdate(product_id="BTC-USDC"),
            db=db_session,
            current_user=user,
        )
        junction_products = set(
            (
                await db_session.execute(
                    select(BotProduct.product_id).where(BotProduct.bot_id == bot.id)
                )
            ).scalars()
        )

        assert junction_products == {"BTC-USDC"}
        assert result.quote_currency == "USDC"

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    async def test_product_only_update_preserves_junction_only_multi_pair_bot(
        self, mock_get_strategy, db_session
    ):
        """A legacy primary-field edit must not collapse normalized multi-pair state."""
        from sqlalchemy import select

        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate
        from app.models import BotProduct

        user = _make_user(db_session, email="junction_only_multi@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(
            db_session,
            user,
            name="Junction Only Multi Bot",
            product_id="BTC-USD",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD", "max_concurrent_deals": 10},
        )
        bot.product_ids = []
        db_session.add_all([
            BotProduct(bot_id=bot.id, product_id="BTC-USD"),
            BotProduct(bot_id=bot.id, product_id="ETH-USD"),
        ])
        await db_session.commit()
        db_session.expire(bot, ["products"])

        await update_bot(
            bot_id=bot.id,
            bot_update=BotUpdate(product_id="ETH-USD"),
            db=db_session,
            current_user=user,
        )
        junction_products = set(
            (
                await db_session.execute(
                    select(BotProduct.product_id).where(BotProduct.bot_id == bot.id)
                )
            ).scalars()
        )

        assert junction_products == {"BTC-USD", "ETH-USD"}

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    async def test_product_only_cross_quote_update_rejects_junction_only_multi_pair_bot(
        self, mock_get_strategy, db_session
    ):
        """An ambiguous quote conversion must include the complete pair list."""
        from fastapi import HTTPException
        from sqlalchemy import select

        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate
        from app.models import BotProduct

        user = _make_user(db_session, email="junction_only_cross_quote@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(
            db_session,
            user,
            name="Junction Only Cross Quote Bot",
            product_id="BTC-USD",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD", "max_concurrent_deals": 10},
        )
        bot.product_ids = []
        db_session.add_all([
            BotProduct(bot_id=bot.id, product_id="BTC-USD"),
            BotProduct(bot_id=bot.id, product_id="ETH-USD"),
        ])
        await db_session.commit()
        db_session.expire(bot, ["products"])

        with pytest.raises(HTTPException, match="complete product_ids"):
            await update_bot(
                bot_id=bot.id,
                bot_update=BotUpdate(product_id="BTC-USDC"),
                db=db_session,
                current_user=user,
            )
        junction_products = set(
            (
                await db_session.execute(
                    select(BotProduct.product_id).where(BotProduct.bot_id == bot.id)
                )
            ).scalars()
        )

        assert bot.product_id == "BTC-USD"
        assert junction_products == {"BTC-USD", "ETH-USD"}

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    async def test_update_bot_quote_change_does_not_clear_gates_when_commit_fails(
        self, mock_get_strategy, db_session
    ):
        """In-memory safety state must not change unless the DB update commits."""
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate
        from app.services.rebalance import rebalancer_gates

        user = _make_user(db_session, email="quote_group_commit_failure@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(
            db_session,
            user,
            name="Failed Quote Change Bot",
            product_id="ETH-USD",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD", "max_concurrent_deals": 10},
        )
        bot.bot_rebalancer_enabled = True
        bot.bot_rebalancer_target_pct = 30.0
        rebalancer_gates.mark_gated(bot.id)
        rebalancer_gates.mark_overweight(bot.id)
        await db_session.flush()
        db_session.commit = AsyncMock(side_effect=RuntimeError("commit failed"))

        try:
            with pytest.raises(RuntimeError, match="commit failed"):
                await update_bot(
                    bot_id=bot.id,
                    bot_update=BotUpdate(product_ids=["ETH-USDC"]),
                    db=db_session,
                    current_user=user,
                )

            assert rebalancer_gates.is_rebalancer_gated(bot.id) is True
            assert rebalancer_gates.is_rebalancer_bot_overweight(bot.id) is True
        finally:
            rebalancer_gates.clear_gated(bot.id)
            rebalancer_gates.clear_overweight(bot.id)

    @pytest.mark.asyncio
    @patch("app.strategies.StrategyRegistry.get_strategy")
    async def test_update_bot_rejects_mixed_quote_pairs(self, mock_get_strategy, db_session):
        """Failure: product updates cannot mix quote currencies."""
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate
        from app.exceptions import ValidationError

        user = _make_user(db_session, email="mixed_quote_update@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(
            db_session,
            user,
            name="Mixed Update Bot",
            product_id="BTC-USD",
            strategy_type="indicator_based",
            strategy_config={"quote_currency": "USD", "max_concurrent_deals": 10},
        )

        with pytest.raises(ValidationError) as exc_info:
            await update_bot(
                bot_id=bot.id,
                bot_update=BotUpdate(product_ids=["BTC-USD", "ETH-USDC"]),
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400
        assert "same quote currency" in exc_info.value.message


# =============================================================================
# DELETE /bots/{bot_id}
# =============================================================================


async def _make_account_group(db_session):
    """Create an account + rebalancer group for deal-exchange seeding."""
    from app.models import BotRebalancerGroup

    account = Account(name="delete-guard-acct", type="cex")
    db_session.add(account)
    await db_session.flush()
    group = BotRebalancerGroup(account_id=account.id, base_currency="USD")
    db_session.add(group)
    await db_session.flush()
    return account, group


async def _seed_exchange_event(db_session, account, group, borrower_id, lender_id,
                               cycle_key, kind="borrow", reverses_event_id=None):
    """Append one deal-exchange ledger event (borrower + one lender leg)."""
    from app.models import DealExchangeEvent, DealExchangeLeg

    event = DealExchangeEvent(
        account_id=account.id,
        group_id=group.id,
        cycle_key=cycle_key,
        kind=kind,
        borrower_bot_id=borrower_id,
        borrower_points=4,
        reverses_event_id=reverses_event_id,
    )
    event.legs = [
        DealExchangeLeg(lender_bot_id=lender_id, slots=1, points=4,
                        dust_spent=0, dust_created=0)
    ]
    db_session.add(event)
    await db_session.flush()
    return event


class TestDeleteBot:
    """Tests for DELETE /bots/{bot_id}"""

    @pytest.mark.asyncio
    async def test_delete_bot_success(self, db_session):
        """Happy path: deletes a bot with no open positions."""
        from app.bot_routers.bot_crud_router import delete_bot

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)

        with patch(
            "app.services.pending_order_cancel.cancel_pending_for_bots",
            new_callable=AsyncMock,
        ) as mock_cancel:
            result = await delete_bot(bot_id=bot.id, db=db_session, current_user=user)
        assert "deleted successfully" in result["message"]
        mock_cancel.assert_awaited()

    @pytest.mark.asyncio
    async def test_delete_nonexistent_bot_returns_404(self, db_session):
        """Failure: deleting non-existent bot returns 404."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import delete_bot

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await delete_bot(bot_id=99999, db=db_session, current_user=user)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_bot_with_open_positions_returns_400(self, db_session):
        """Failure: cannot delete bot that has open positions."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import delete_bot

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)

        # Add an open position
        position = Position(
            bot_id=bot.id,
            user_id=user.id,
            product_id="ETH-BTC",
            status="open",
            initial_quote_balance=1.0,
            max_quote_allowed=0.25,
        )
        db_session.add(position)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await delete_bot(bot_id=bot.id, db=db_session, current_user=user)
        assert exc_info.value.status_code == 400
        assert "open positions" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_delete_bot_other_user_returns_404(self, db_session):
        """Security: user cannot delete another user's bot."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import delete_bot

        user1 = _make_user(db_session, email="deluser1@example.com")
        user2 = _make_user(db_session, email="deluser2@example.com")
        db_session.add_all([user1, user2])
        await db_session.flush()
        bot = await _make_bot(db_session, user1, name="User1Bot")

        with pytest.raises(HTTPException) as exc_info:
            await delete_bot(bot_id=bot.id, db=db_session, current_user=user2)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_bot_with_borrow_history_returns_409_no_side_effects(self, db_session):
        """Failure: a bot that borrowed via deal-exchange cannot be deleted,
        and the refusal happens before any order cancellation is attempted."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import delete_bot

        user = _make_user(db_session, email="delborrow@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user, name="BorrowerBot")
        lender = await _make_bot(db_session, user, name="LenderBot")
        account, group = await _make_account_group(db_session)
        await _seed_exchange_event(db_session, account, group, bot.id, lender.id, "cycle-borrow")

        with patch(
            "app.services.pending_order_cancel.cancel_pending_for_bots",
            new_callable=AsyncMock,
        ) as mock_cancel:
            with pytest.raises(HTTPException) as exc_info:
                await delete_bot(bot_id=bot.id, db=db_session, current_user=user)
        assert exc_info.value.status_code == 409
        assert "deal-exchange history" in exc_info.value.detail
        mock_cancel.assert_not_awaited()
        assert await db_session.get(Bot, bot.id) is not None

    @pytest.mark.asyncio
    async def test_delete_bot_with_lender_history_returns_409_no_side_effects(self, db_session):
        """Failure: a bot that only lent via deal-exchange cannot be deleted
        either (legs RESTRICT-reference the lender), with no side effects."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import delete_bot

        user = _make_user(db_session, email="dellender@example.com")
        db_session.add(user)
        await db_session.flush()
        borrower = await _make_bot(db_session, user, name="BorrowerBot")
        bot = await _make_bot(db_session, user, name="LenderOnlyBot")
        account, group = await _make_account_group(db_session)
        await _seed_exchange_event(db_session, account, group, borrower.id, bot.id, "cycle-lend")

        with patch(
            "app.services.pending_order_cancel.cancel_pending_for_bots",
            new_callable=AsyncMock,
        ) as mock_cancel:
            with pytest.raises(HTTPException) as exc_info:
                await delete_bot(bot_id=bot.id, db=db_session, current_user=user)
        assert exc_info.value.status_code == 409
        assert "deal-exchange history" in exc_info.value.detail
        mock_cancel.assert_not_awaited()
        assert await db_session.get(Bot, bot.id) is not None

    @pytest.mark.asyncio
    async def test_delete_bot_with_reversed_history_returns_409_no_side_effects(self, db_session):
        """Failure: history that was fully given back still blocks deletion —
        the append-only ledger rows survive the reversal."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import delete_bot

        user = _make_user(db_session, email="delreversed@example.com")
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user, name="ReversedBot")
        lender = await _make_bot(db_session, user, name="ReversedLender")
        account, group = await _make_account_group(db_session)
        borrow = await _seed_exchange_event(
            db_session, account, group, bot.id, lender.id, "cycle-borrow")
        await _seed_exchange_event(
            db_session, account, group, bot.id, lender.id, "cycle-giveback",
            kind="giveback_reversal", reverses_event_id=borrow.id)

        with patch(
            "app.services.pending_order_cancel.cancel_pending_for_bots",
            new_callable=AsyncMock,
        ) as mock_cancel:
            with pytest.raises(HTTPException) as exc_info:
                await delete_bot(bot_id=bot.id, db=db_session, current_user=user)
        assert exc_info.value.status_code == 409
        assert "deal-exchange history" in exc_info.value.detail
        mock_cancel.assert_not_awaited()
        assert await db_session.get(Bot, bot.id) is not None


# =============================================================================
# POST /bots/{bot_id}/clone
# =============================================================================


class TestCloneBot:
    """Tests for POST /bots/{bot_id}/clone"""

    @pytest.mark.asyncio
    async def test_clone_bot_success(self, db_session):
        """Happy path: clones bot with (Copy) suffix + config fields."""
        from app.bot_routers.bot_crud_router import clone_bot

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user, name="Original Bot")
        bot.bot_rebalancer_enabled = True
        bot.bot_rebalancer_target_pct = 12.5
        bot.market_type = "spot"
        bot.check_interval_seconds = 900
        bot.webhook_token = "original-secret-token-do-not-copy"
        bot.exchange_type = "cex"
        await db_session.flush()

        result = await clone_bot(bot_id=bot.id, db=db_session, current_user=user)
        assert result.name == "Original Bot (Copy)"
        assert result.is_active is False
        assert result.strategy_type == bot.strategy_type
        assert result.bot_rebalancer_enabled is True
        assert float(result.bot_rebalancer_target_pct) == pytest.approx(12.5)
        assert result.market_type == "spot"
        # Fresh webhook token — never share the original secret
        assert result.webhook_token is not None
        assert result.webhook_token != "original-secret-token-do-not-copy"
        from sqlalchemy import select
        from app.models import Bot as BotModel
        cloned = (await db_session.execute(
            select(BotModel).where(BotModel.name == "Original Bot (Copy)")
        )).scalars().first()
        assert cloned is not None
        assert cloned.check_interval_seconds == 900
        assert cloned.exchange_type == "cex"
        assert result.check_interval_seconds == 900

    @pytest.mark.asyncio
    async def test_clone_nonexistent_bot_returns_404(self, db_session):
        """Failure: cloning non-existent bot returns 404."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import clone_bot

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await clone_bot(bot_id=99999, db=db_session, current_user=user)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_clone_already_copied_bot_increments_number(self, db_session):
        """Edge case: cloning a (Copy) bot produces (Copy 2)."""
        from app.bot_routers.bot_crud_router import clone_bot

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user, name="My Bot (Copy)")

        result = await clone_bot(bot_id=bot.id, db=db_session, current_user=user)
        assert result.name == "My Bot (Copy 2)"


# =============================================================================
# POST /bots/{bot_id}/copy-to-account
# =============================================================================


class TestCopyBotToAccount:
    """Tests for POST /bots/{bot_id}/copy-to-account"""

    @pytest.mark.asyncio
    async def test_copy_to_paper_account(self, db_session):
        """Happy path: copies bot to paper trading account with (Paper) suffix."""
        from app.bot_routers.bot_crud_router import copy_bot_to_account

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        source_account = Account(
            user_id=user.id, name="Live", type="cex", is_active=True,
            is_paper_trading=False,
        )
        paper_account = Account(
            user_id=user.id, name="Paper", type="cex", is_active=True,
            is_paper_trading=True,
        )
        db_session.add_all([source_account, paper_account])
        await db_session.flush()

        bot = await _make_bot(db_session, user, name="Live Bot")
        bot.account_id = source_account.id
        await db_session.flush()

        result = await copy_bot_to_account(
            bot_id=bot.id, target_account_id=paper_account.id,
            db=db_session, current_user=user,
        )
        assert "(Paper)" in result.name
        assert result.is_active is False

    @pytest.mark.asyncio
    async def test_copy_to_nonexistent_account_returns_404(self, db_session):
        """Failure: copying to non-existent account returns 404."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import copy_bot_to_account

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)

        with pytest.raises(HTTPException) as exc_info:
            await copy_bot_to_account(
                bot_id=bot.id, target_account_id=99999,
                db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_copy_nonexistent_bot_returns_404(self, db_session):
        """Failure: copying non-existent bot returns 404."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import copy_bot_to_account

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        account = Account(
            user_id=user.id, name="Paper", type="cex", is_active=True,
            is_paper_trading=True,
        )
        db_session.add(account)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await copy_bot_to_account(
                bot_id=99999, target_account_id=account.id,
                db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 404


# =============================================================================
# GET /bots/{bot_id}/stats
# =============================================================================


class TestGetBotStats:
    """Tests for GET /bots/{bot_id}/stats"""

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_get_stats_no_positions(self, mock_coinbase, db_session):
        """Happy path: returns zeroed stats for bot with no positions."""
        from app.bot_routers.bot_crud_router import get_bot_stats

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)

        result = await get_bot_stats(bot_id=bot.id, db=db_session, current_user=user)
        assert result.total_positions == 0
        assert result.open_positions == 0
        assert result.closed_positions == 0
        assert result.win_rate == 0.0

    @pytest.mark.asyncio
    async def test_get_stats_nonexistent_bot_returns_404(self, db_session):
        """Failure: stats for non-existent bot returns 404."""
        from fastapi import HTTPException
        from app.bot_routers.bot_crud_router import get_bot_stats

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await get_bot_stats(bot_id=99999, db=db_session, current_user=user)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_get_stats_with_closed_positions(self, mock_coinbase, db_session):
        """Edge case: stats include profit and win rate from closed positions."""
        from app.bot_routers.bot_crud_router import get_bot_stats

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)

        # Add closed winning position
        pos1 = Position(
            bot_id=bot.id, user_id=user.id, product_id="ETH-BTC",
            status="closed", profit_quote=0.01,
            initial_quote_balance=1.0, max_quote_allowed=0.25,
        )
        # Add closed losing position
        pos2 = Position(
            bot_id=bot.id, user_id=user.id, product_id="ETH-BTC",
            status="closed", profit_quote=-0.005,
            initial_quote_balance=1.0, max_quote_allowed=0.25,
        )
        db_session.add_all([pos1, pos2])
        await db_session.flush()

        result = await get_bot_stats(bot_id=bot.id, db=db_session, current_user=user)
        assert result.closed_positions == 2
        assert result.win_rate == pytest.approx(50.0)
        assert result.total_profit_quote == pytest.approx(0.005)

    @pytest.mark.asyncio
    async def test_stats_uses_shared_usdc_budget_calculation(self, db_session):
        """The detail endpoint must use the same USDC budget as the bot list."""
        from app.bot_routers.bot_crud_router import get_bot_stats

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)
        bot.account_id = 123
        bot.product_id = "ETH-USDC"
        bot.product_ids = ["ETH-USDC"]
        bot.strategy_config = {"quote_currency": "USDC", "max_concurrent_deals": 2}
        await db_session.flush()

        client = AsyncMock()
        client.calculate_market_budget = AsyncMock(return_value=48.0)
        expected_budget = {
            "insufficient_funds": False,
            "budget_utilization_percentage": 7.99,
        }
        with patch(
            "app.bot_routers.bot_crud_router.get_exchange_client_for_account",
            new=AsyncMock(return_value=client),
        ), patch(
            "app.bot_routers.bot_crud_router.fetch_position_prices",
            new=AsyncMock(return_value={}),
        ), patch(
            "app.bot_routers.bot_crud_router.calculate_budget_utilization",
            return_value=expected_budget,
        ) as calculate:
            result = await get_bot_stats(bot_id=bot.id, db=db_session, current_user=user)

        client.calculate_market_budget.assert_awaited_once_with("USDC")
        # Step 1c: the router also passes the deal-exchange counting max
        # (this bot has no exchange group, so it resolves to configured 2).
        calculate.assert_called_once_with(bot, [], {}, {"USDC": 48.0}, counting_max_deals=2)
        assert result.insufficient_funds is False
        assert result.budget_data_available is True

    @pytest.mark.asyncio
    async def test_get_stats_budget_failure_marks_budget_unknown(self, db_session):
        """Failure (H3): a budget-calculation exception must NOT be reported
        as a healthy unused budget (insufficient_funds=False / 0.0%). The
        budget fields become unknown (None) with budget_data_available=False."""
        from app.bot_routers.bot_crud_router import get_bot_stats

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)
        bot.account_id = 123
        await db_session.flush()

        client = AsyncMock()
        client.calculate_market_budget = AsyncMock(side_effect=RuntimeError("exchange down"))
        with patch(
            "app.bot_routers.bot_crud_router.get_exchange_client_for_account",
            new=AsyncMock(return_value=client),
        ):
            result = await get_bot_stats(bot_id=bot.id, db=db_session, current_user=user)

        assert result.budget_data_available is False
        assert result.insufficient_funds is None
        assert result.budget_utilization_percentage is None


# =============================================================================
# get_coinbase_from_db helper
# =============================================================================


class TestGetCoinbaseFromDb:
    """Tests for get_coinbase_from_db() — now imported from portfolio_service"""

    @pytest.mark.asyncio
    async def test_no_account_raises_exchange_unavailable(self, db_session):
        """Failure: no active CEX account raises ExchangeUnavailableError."""
        from app.bot_routers.bot_crud_router import get_coinbase_from_db
        from app.exceptions import ExchangeUnavailableError

        with pytest.raises(ExchangeUnavailableError):
            await get_coinbase_from_db(db_session, user_id=99999)

    @pytest.mark.asyncio
    async def test_account_without_credentials_raises_exchange_unavailable(self, db_session):
        """Failure: account without API credentials raises ExchangeUnavailableError."""
        from app.bot_routers.bot_crud_router import get_coinbase_from_db
        from app.exceptions import ExchangeUnavailableError

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()

        account = Account(
            user_id=user.id, name="No Creds", type="cex",
            exchange="coinbase", is_active=True, is_paper_trading=False,
            api_key_name=None, api_private_key=None,
        )
        db_session.add(account)
        await db_session.flush()

        with pytest.raises(ExchangeUnavailableError):
            await get_coinbase_from_db(db_session, user_id=user.id)


class TestBuildAccountBudgetAggregates:
    """Budget aggregates must be scoped per account (CLAUDE rule 12): a bot's
    budget reflects ITS OWN account's balance, never the default account's."""

    @pytest.mark.asyncio
    async def test_scopes_aggregates_per_account(self):
        from types import SimpleNamespace
        from app.bot_routers.bot_crud_router import build_account_budget_aggregates

        bot_a = SimpleNamespace(account_id=1, get_quote_currency=lambda: "USDC")
        bot_b = SimpleNamespace(account_id=2, get_quote_currency=lambda: "USD")
        client_a, client_b = object(), object()

        async def _factory(db, acct_id):
            return {1: client_a, 2: client_b}[acct_id]

        async def _agg(client, quote_currencies):
            assert quote_currencies == ({"USDC"} if client is client_a else {"USD"})
            return {client_a: {"USDC": 100000.0}, client_b: {"USD": 10000.0}}[client]

        with patch("app.bot_routers.bot_crud_router.get_exchange_client_for_account",
                   new=AsyncMock(side_effect=_factory)), \
             patch("app.bot_routers.bot_crud_router.fetch_aggregate_values",
                   new=AsyncMock(side_effect=_agg)):
            result = await build_account_budget_aggregates(
                db=None, bots=[bot_a, bot_b]
            )

        assert result[1] == {"USDC": 100000.0}
        assert result[2] == {"USD": 10000.0}

    @pytest.mark.asyncio
    async def test_fetches_each_quote_currency_used_by_one_account(self):
        from types import SimpleNamespace
        from app.bot_routers.bot_crud_router import build_account_budget_aggregates

        client = object()
        bots = [
            SimpleNamespace(account_id=1, get_quote_currency=lambda: "USD"),
            SimpleNamespace(account_id=1, get_quote_currency=lambda: "USDC"),
        ]

        with patch(
            "app.bot_routers.bot_crud_router.get_exchange_client_for_account",
            new=AsyncMock(return_value=client),
        ), patch(
            "app.bot_routers.bot_crud_router.fetch_aggregate_values",
            new=AsyncMock(return_value={"USD": 0.51, "USDC": 48.74}),
        ) as fetch:
            result = await build_account_budget_aggregates(db=None, bots=bots)

        fetch.assert_awaited_once_with(client, {"USD", "USDC"})
        assert result == {1: {"USD": 0.51, "USDC": 48.74}}

    @pytest.mark.asyncio
    async def test_releases_db_transaction_before_exchange_balance_calls(self):
        """Slow exchange I/O must not retain a web-pool connection."""
        from types import SimpleNamespace
        from app.bot_routers.bot_crud_router import build_account_budget_aggregates

        events = []
        db = SimpleNamespace(commit=AsyncMock(side_effect=lambda: events.append("commit")))
        client = object()

        async def _factory(_db, _account_id):
            events.append("client")
            return client

        async def _aggregates(_client, _quote_currencies):
            events.append("exchange")
            return {"USDC": 100.0}

        with patch(
            "app.bot_routers.bot_crud_router.get_exchange_client_for_account",
            new=AsyncMock(side_effect=_factory),
        ), patch(
            "app.bot_routers.bot_crud_router.fetch_aggregate_values",
            new=AsyncMock(side_effect=_aggregates),
        ):
            result = await build_account_budget_aggregates(
                db=db,
                bots=[SimpleNamespace(account_id=1, get_quote_currency=lambda: "USDC")],
            )

        assert result == {1: {"USDC": 100.0}}
        assert events == ["client", "commit", "exchange"]

    @pytest.mark.asyncio
    async def test_marks_account_unavailable_when_client_unavailable(self):
        from types import SimpleNamespace
        from app.bot_routers.bot_crud_router import build_account_budget_aggregates
        from app.exceptions import ExchangeUnavailableError

        bot_a = SimpleNamespace(account_id=1, get_quote_currency=lambda: "USDC")

        async def _factory(db, acct_id):
            raise ExchangeUnavailableError("no creds")

        with patch("app.bot_routers.bot_crud_router.get_exchange_client_for_account",
                   new=AsyncMock(side_effect=_factory)), \
             patch("app.bot_routers.bot_crud_router.fetch_aggregate_values",
                   new=AsyncMock(return_value={"USDC": 2.0})):
            result = await build_account_budget_aggregates(
                db=None, bots=[bot_a]
            )

        assert result[1] == {"USDC": None}

    @pytest.mark.asyncio
    async def test_fetches_distinct_accounts_concurrently(self):
        """Per-account balance fetches are independent: they must overlap in
        time (sum-latency becomes max-latency), never run serially."""
        import asyncio
        from types import SimpleNamespace
        from app.bot_routers.bot_crud_router import build_account_budget_aggregates

        entered_a = asyncio.Event()
        entered_b = asyncio.Event()

        async def _factory(db, acct_id):
            return {1: "client-a", 2: "client-b"}[acct_id]

        async def _agg(client, quote_currencies):
            entered = entered_a if client == "client-a" else entered_b
            sibling = entered_b if client == "client-a" else entered_a
            entered.set()
            # Passes only if the sibling fetch is already in flight: on serial
            # code this times out (red); on concurrent code both proceed.
            await asyncio.wait_for(sibling.wait(), timeout=5)
            return {"USDC": 100.0} if client == "client-a" else {"USD": 200.0}

        with patch("app.bot_routers.bot_crud_router.get_exchange_client_for_account",
                   new=AsyncMock(side_effect=_factory)), \
             patch("app.bot_routers.bot_crud_router.fetch_aggregate_values",
                   new=AsyncMock(side_effect=_agg)):
            result = await build_account_budget_aggregates(
                db=None,
                bots=[
                    SimpleNamespace(account_id=1, get_quote_currency=lambda: "USDC"),
                    SimpleNamespace(account_id=2, get_quote_currency=lambda: "USD"),
                ],
            )

        assert result == {1: {"USDC": 100.0}, 2: {"USD": 200.0}}

    @pytest.mark.asyncio
    async def test_contains_per_account_fetch_failure(self):
        """One sick account's exchange failure must not fail the whole bots
        list: the failing account reads unavailable, the healthy one resolves."""
        from types import SimpleNamespace
        from app.bot_routers.bot_crud_router import build_account_budget_aggregates

        async def _factory(db, acct_id):
            return {1: "client-a", 2: "client-b"}[acct_id]

        async def _agg(client, quote_currencies):
            if client == "client-b":
                raise RuntimeError("exchange boom")
            return {"USDC": 100.0}

        with patch("app.bot_routers.bot_crud_router.get_exchange_client_for_account",
                   new=AsyncMock(side_effect=_factory)), \
             patch("app.bot_routers.bot_crud_router.fetch_aggregate_values",
                   new=AsyncMock(side_effect=_agg)):
            result = await build_account_budget_aggregates(
                db=None,
                bots=[
                    SimpleNamespace(account_id=1, get_quote_currency=lambda: "USDC"),
                    SimpleNamespace(account_id=2, get_quote_currency=lambda: "USD"),
                ],
            )

        assert result[1] == {"USDC": 100.0}
        assert result[2] == {"USD": None}

    @pytest.mark.asyncio
    async def test_ignores_bots_without_account(self):
        from types import SimpleNamespace
        from app.bot_routers.bot_crud_router import build_account_budget_aggregates

        bot = SimpleNamespace(account_id=None)
        with patch("app.bot_routers.bot_crud_router.get_exchange_client_for_account",
                   new=AsyncMock()), \
             patch("app.bot_routers.bot_crud_router.fetch_aggregate_values",
                   new=AsyncMock()):
            result = await build_account_budget_aggregates(
                db=None, bots=[bot]
            )

        assert result == {}


@pytest.mark.asyncio
@patch("app.strategies.StrategyRegistry.get_strategy")
@patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
async def test_streaming_preference_round_trip_preserves_deals_and_scope(mock_bidir, mock_strategy, db_session):
    """Preference changes affect only the requested bot and preserve frozen deals."""
    from fastapi import HTTPException
    from app.bot_routers.bot_crud_router import create_bot, update_bot
    from app.bot_routers.schemas import BotCreate, BotUpdate

    owner = _make_user(db_session, email="stream-owner@example.com")
    stranger = _make_user(db_session, email="stream-stranger@example.com")
    db_session.add_all([owner, stranger])
    await db_session.flush()
    accounts = [Account(user_id=user.id, name=f"Stream {i}", type="cex", exchange="coinbase")
                for i, user in enumerate([owner, owner, stranger])]
    db_session.add_all(accounts)
    await db_session.flush()
    bots = []
    for i, account in enumerate(accounts):
        result = await create_bot(
            bot_data=BotCreate(name=f"Stream bot {i}", strategy_type="indicator_based", account_id=account.id,
                               product_ids=["ETH-USDC"], strategy_config={"streaming_enabled": True}),
            db=db_session, current_user=owner if i < 2 else stranger,
        )
        assert result.strategy_config["streaming_enabled"] is True
        assert result.is_active is False
        bots.append(await db_session.get(Bot, result.id))
    snapshot = {"streaming_enabled": True, "take_profit_percentage": 2.0}
    position = Position(bot_id=bots[0].id, account_id=accounts[0].id, product_id="ETH-USDC",
                        status="open", strategy_config_snapshot=snapshot)
    db_session.add(position)
    await db_session.flush()
    await update_bot(bot_id=bots[0].id, bot_update=BotUpdate(strategy_config={"streaming_enabled": False}),
                     db=db_session, current_user=owner)
    await db_session.refresh(position)
    assert position.status == "open"
    assert position.strategy_config_snapshot == snapshot
    assert bots[0].is_active is False
    assert bots[0].strategy_config["streaming_enabled"] is False
    assert bots[1].strategy_config["streaming_enabled"] is True
    assert bots[2].strategy_config["streaming_enabled"] is True
    with pytest.raises(HTTPException) as error:
        await update_bot(bot_id=bots[0].id, bot_update=BotUpdate(strategy_config={"streaming_enabled": True}),
                         db=db_session, current_user=stranger)
    assert error.value.status_code == 404
    assert bots[0].strategy_config["streaming_enabled"] is False


# =============================================================================
# Webhook token exposure (bearer secret must not leak via read APIs)
# =============================================================================


class TestWebhookTokenExposure:
    """GET/LIST/PUT must never return the webhook bearer secret.

    The token fires real trades for whoever holds it, but the read
    endpoints only require an authenticated user (shared-account viewers
    included). Only fresh issuance (create/regenerate/clone) reveals it.
    """

    @pytest.mark.asyncio
    async def test_get_bot_hides_webhook_token(self, db_session):
        """Failure (pre-fix): GET /bots/{id} leaks the trade-firing secret."""
        from app.bot_routers.bot_crud_router import get_bot

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)
        bot.webhook_token = "live-trade-secret"
        await db_session.flush()

        result = await get_bot(bot_id=bot.id, db=db_session, current_user=user)
        assert result.webhook_token is None
        assert result.webhook_configured is True

    @pytest.mark.asyncio
    @patch("app.bot_routers.bot_crud_router.get_coinbase_from_db", new_callable=AsyncMock, return_value=None)
    async def test_list_bots_hides_webhook_tokens(self, mock_coinbase, db_session):
        """Failure (pre-fix): GET /bots/ leaks secrets for every bot."""
        from app.bot_routers.bot_crud_router import list_bots

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user, name="HookedBot")
        bot.webhook_token = "live-trade-secret"
        await db_session.flush()

        result = await list_bots(db=db_session, current_user=user)
        assert len(result) == 1
        assert result[0].webhook_token is None
        assert result[0].webhook_configured is True

    @pytest.mark.asyncio
    @patch("app.services.bot_validation_service.validate_bidirectional_budget_config", new_callable=AsyncMock)
    @patch("app.services.bot_validation_service.auto_correct_market_focus")
    @patch("app.services.bot_validation_service.validate_quote_currency", return_value="BTC")
    async def test_update_bot_hides_webhook_token(
        self, mock_validate_quote, mock_auto_correct, mock_bidir, db_session
    ):
        """Failure (pre-fix): PUT /bots/{id} echoes the secret back."""
        from app.bot_routers.bot_crud_router import update_bot
        from app.bot_routers.schemas import BotUpdate

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)
        bot.webhook_token = "live-trade-secret"
        await db_session.flush()

        result = await update_bot(
            bot_id=bot.id, bot_update=BotUpdate(name="Renamed"),
            db=db_session, current_user=user,
        )
        assert result.webhook_token is None
        assert result.webhook_configured is True

    @pytest.mark.asyncio
    async def test_regenerate_webhook_token_still_reveals_fresh_secret(self, db_session):
        """Issuance path preserved: rotation returns the new secret once."""
        from app.bot_routers.bot_crud_router import regenerate_webhook_token

        user = _make_user(db_session)
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)
        bot.webhook_token = "old-secret"
        await db_session.flush()

        result = await regenerate_webhook_token(
            bot_id=bot.id, db=db_session, current_user=user
        )
        assert result.webhook_token is not None
        assert result.webhook_token != "old-secret"
        assert result.webhook_configured is True
