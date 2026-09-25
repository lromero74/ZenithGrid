"""Tests for app/monitor/pair_filters.py — coin-category pair filtering."""
import pytest
from unittest.mock import AsyncMock, MagicMock

from app.services.coin_category_filter import filter_pairs_by_allowed_categories
from app.models import BlacklistedCoin, User


# ===========================================================================
# Class: TestFilterPairsByCategoriesAdvanced
# ===========================================================================


class TestFilterPairsByCategoriesAdvanced:
    """Additional category filter tests covering user override precedence."""

    @pytest.mark.asyncio
    async def test_user_override_takes_precedence(self, db_session):
        """User override's category wins over the global entry's category."""
        from app.models import BlacklistedCoin, User

        # Real rows through the real query (the old version mocked the
        # previous two-query implementation shape).
        user = User(id=42, email="override42@example.com", hashed_password="x", is_active=True)
        db_session.add(user)
        await db_session.flush()
        db_session.add(BlacklistedCoin(symbol="DOGE", user_id=None, reason="[MEME] meme coin"))
        db_session.add(BlacklistedCoin(symbol="DOGE", user_id=42, reason="[APPROVED] I like it"))
        await db_session.flush()

        result = await filter_pairs_by_allowed_categories(
            db_session, ["DOGE-BTC"], ["APPROVED"], user_id=42,
        )
        assert "DOGE-BTC" in result
        # Another user's override never applies.
        other = await filter_pairs_by_allowed_categories(
            db_session, ["DOGE-BTC"], ["APPROVED"], user_id=43,
        )
        assert other == []

    @pytest.mark.asyncio
    async def test_user_delist_risk_override_does_not_bleed_to_other_user(self, db_session):
        """Category overrides stay isolated to their owning user."""
        first_user = User(
            email="pair-filter-one@example.com", hashed_password="hashed", is_active=True,
        )
        second_user = User(
            email="pair-filter-two@example.com", hashed_password="hashed", is_active=True,
        )
        db_session.add_all([first_user, second_user])
        await db_session.flush()
        db_session.add_all([
            BlacklistedCoin(symbol="RISK", reason="[APPROVED] Global review", user_id=None),
            BlacklistedCoin(
                symbol="RISK",
                reason="[DELIST_RISK] First user's override",
                user_id=first_user.id,
            ),
        ])
        await db_session.flush()

        first_result = await filter_pairs_by_allowed_categories(
            db_session, ["RISK-USD"], ["APPROVED"], user_id=first_user.id,
        )
        second_result = await filter_pairs_by_allowed_categories(
            db_session, ["RISK-USD"], ["APPROVED"], user_id=second_user.id,
        )

        assert first_result == []
        assert second_result == ["RISK-USD"]


# ===========================================================================
# Class: TestFilterPairsByAllowedCategories
# ===========================================================================


class TestFilterPairsByAllowedCategories:
    """Tests for filter_pairs_by_allowed_categories()."""

    @pytest.mark.asyncio
    async def test_no_categories_returns_all(self, db_session):
        pairs = ["ETH-BTC", "SOL-BTC"]
        result = await filter_pairs_by_allowed_categories(db_session, pairs, None)
        assert result == pairs

    @pytest.mark.asyncio
    async def test_empty_categories_returns_all(self, db_session):
        pairs = ["ETH-BTC", "SOL-BTC"]
        result = await filter_pairs_by_allowed_categories(db_session, pairs, [])
        assert result == pairs

    @pytest.mark.asyncio
    async def test_filters_by_category(self, db_session):
        """Pairs not in allowed categories are filtered out."""
        pairs = ["ETH-BTC", "DOGE-BTC"]

        # Create mock blacklist entries
        mock_eth = MagicMock()
        mock_eth.symbol = "ETH"
        mock_eth.reason = "[APPROVED] Solid project"
        mock_eth.user_id = None

        mock_doge = MagicMock()
        mock_doge.symbol = "DOGE"
        mock_doge.reason = "[MEME] Meme coin"
        mock_doge.user_id = None

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [mock_eth, mock_doge]
        db_session.execute = AsyncMock(return_value=mock_result)

        result = await filter_pairs_by_allowed_categories(db_session, pairs, ["APPROVED"])
        assert "ETH-BTC" in result
        assert "DOGE-BTC" not in result

    @pytest.mark.asyncio
    async def test_unreviewed_coin_is_blocked(self, db_session):
        """A coin absent from the category table is blocked when a filter is set
        (it can only trade once explicitly reviewed/categorized as allowed)."""
        pairs = ["ETH-BTC", "NEWCOIN-BTC"]

        mock_eth = MagicMock()
        mock_eth.symbol = "ETH"
        mock_eth.reason = "[APPROVED] Solid project"
        mock_eth.user_id = None

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [mock_eth]  # NEWCOIN absent
        db_session.execute = AsyncMock(return_value=mock_result)

        result = await filter_pairs_by_allowed_categories(db_session, pairs, ["APPROVED"])
        assert "ETH-BTC" in result
        assert "NEWCOIN-BTC" not in result

    @pytest.mark.asyncio
    async def test_delist_risk_is_not_treated_as_blacklisted(self, db_session):
        """A bot allowing BLACKLISTED must not scan DELIST_RISK coins."""
        mock_risk = MagicMock()
        mock_risk.symbol = "RISK"
        mock_risk.reason = "[DELIST_RISK] Thin liquidity (was APPROVED)"
        mock_risk.user_id = None

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [mock_risk]
        db_session.execute = AsyncMock(return_value=mock_result)

        result = await filter_pairs_by_allowed_categories(
            db_session, ["RISK-USD"], ["BLACKLISTED"]
        )

        assert result == []

    @pytest.mark.asyncio
    async def test_delist_risk_pair_requires_explicit_allow(self, db_session):
        """DELIST_RISK pairs pass only when that distinct category is enabled."""
        mock_risk = MagicMock()
        mock_risk.symbol = "RISK"
        mock_risk.reason = "[DELIST_RISK] Thin liquidity (was APPROVED)"
        mock_risk.user_id = None

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [mock_risk]
        db_session.execute = AsyncMock(return_value=mock_result)

        result = await filter_pairs_by_allowed_categories(
            db_session, ["RISK-USD"], ["DELIST_RISK"]
        )

        assert result == ["RISK-USD"]


# ===========================================================================
# Class: TestFilterPairsByExchangeScope
# ===========================================================================


class TestFilterPairsByExchangeScope:
    """Delist-risk / blacklist rows apply only to their exchange scope.

    exchange NULL = applies everywhere (human bans, legacy rows).
    A real stored string scopes the row to that exchange.
    """

    @pytest.mark.asyncio
    async def test_coinbase_scoped_risk_filters_coinbase_view_only(self, db_session):
        db_session.add(BlacklistedCoin(
            symbol="RISK", reason="[DELIST_RISK] thin (was APPROVED)",
            user_id=None, exchange="coinbase",
        ))
        await db_session.flush()

        allow = ["APPROVED", "BLACKLISTED"]
        coinbase_view = await filter_pairs_by_allowed_categories(
            db_session, ["RISK-USD"], allow, exchange="coinbase",
        )
        binance_view = await filter_pairs_by_allowed_categories(
            db_session, ["RISK-USD"], allow, exchange="binance",
        )
        # Coinbase view: DELIST_RISK is neither APPROVED nor BLACKLISTED.
        assert coinbase_view == []
        # Binance view: the coinbase row does not apply, so the coin is
        # unreviewed (default BLACKLISTED) and passes the BLACKLISTED allow.
        assert binance_view == ["RISK-USD"]

    @pytest.mark.asyncio
    async def test_binance_scoped_blacklist_ignored_on_coinbase_view(self, db_session):
        db_session.add(BlacklistedCoin(
            symbol="GONE", reason="Delisted from Binance per AI review",
            user_id=None, exchange="binance",
        ))
        await db_session.flush()

        result = await filter_pairs_by_allowed_categories(
            db_session, ["GONE-USD"], ["APPROVED", "MEME"], exchange="coinbase",
        )
        assert result == []
        # No coinbase-scoped (or global) BLACKLISTED row -> unreviewed -> blocked,
        # but crucially NOT because of the binance row: allowing BLACKLISTED
        # must still pass it on the coinbase view.
        allowed = await filter_pairs_by_allowed_categories(
            db_session, ["GONE-USD"], ["APPROVED", "MEME", "BLACKLISTED"], exchange="coinbase",
        )
        assert allowed == ["GONE-USD"]

    @pytest.mark.asyncio
    async def test_null_exchange_row_applies_everywhere(self, db_session):
        db_session.add(BlacklistedCoin(
            symbol="SCAM", reason="human ban", user_id=None, exchange=None,
        ))
        await db_session.flush()

        for view in ("coinbase", "binance"):
            result = await filter_pairs_by_allowed_categories(
                db_session, ["SCAM-USD"], ["APPROVED"], exchange=view,
            )
            assert result == []

    @pytest.mark.asyncio
    async def test_default_view_preserves_legacy_behavior(self, db_session):
        db_session.add(BlacklistedCoin(
            symbol="RISK", reason="[DELIST_RISK] thin (was APPROVED)",
            user_id=None, exchange="coinbase",
        ))
        await db_session.flush()

        result = await filter_pairs_by_allowed_categories(
            db_session, ["RISK-USD"], ["APPROVED"],
        )
        assert result == []


# ===========================================================================
# Class: TestGetAccountExchange
# ===========================================================================


class TestGetAccountExchange:
    @pytest.mark.asyncio
    async def test_returns_account_exchange_lowercased(self, db_session):
        from app.models import Account, User
        from app.services.coin_category_filter import get_account_exchange, reset_account_exchange_cache
        from app.utils.timeutil import utcnow

        reset_account_exchange_cache()
        user = User(email="exch@example.com", hashed_password="x", is_active=True,
                    is_superuser=True, created_at=utcnow())
        db_session.add(user)
        await db_session.flush()
        account = Account(user_id=user.id, name="Binance", type="cex",
                          exchange="Binance", is_active=True)
        db_session.add(account)
        await db_session.flush()

        assert await get_account_exchange(db_session, account.id) == "binance"
        reset_account_exchange_cache()

    @pytest.mark.asyncio
    async def test_unknown_account_defaults_to_coinbase(self, db_session):
        from app.services.coin_category_filter import get_account_exchange, reset_account_exchange_cache

        reset_account_exchange_cache()
        assert await get_account_exchange(db_session, 987654321) == "coinbase"
        assert await get_account_exchange(db_session, None) == "coinbase"
        reset_account_exchange_cache()


class TestFilterUsesAuthoritativeResolution:
    @pytest.mark.asyncio
    async def test_stamped_row_beats_legacy_global_row_whatever_the_insert_order(self, db_session):
        from app.models import BlacklistedCoin

        # Stamped delist-risk row inserted FIRST, legacy NULL row second: the
        # old "last row wins" map picked APPROVED and let ETH trade.
        db_session.add(BlacklistedCoin(symbol="ETH", user_id=None, reason="[DELIST_RISK] thin", exchange="coinbase"))
        await db_session.flush()
        db_session.add(BlacklistedCoin(symbol="ETH", user_id=None, reason="[APPROVED] legacy"))
        await db_session.flush()
        allowed = await filter_pairs_by_allowed_categories(db_session, ["ETH-USD"], ["APPROVED"], exchange="coinbase")
        assert allowed == []
        allowed_bn = await filter_pairs_by_allowed_categories(db_session, ["ETH-USD"], ["APPROVED"], exchange="binance")
        assert allowed_bn == ["ETH-USD"]
