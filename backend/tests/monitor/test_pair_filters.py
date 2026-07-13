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
        pairs = ["DOGE-BTC"]

        # Global entry: MEME (should be filtered out under APPROVED-only allow)
        # User override: APPROVED (should be allowed)
        mock_global = MagicMock()
        mock_global.symbol = "DOGE"
        mock_global.reason = "[MEME] meme coin"
        mock_global.user_id = None

        mock_override = MagicMock()
        mock_override.symbol = "DOGE"
        mock_override.reason = "[APPROVED] I like it"
        mock_override.user_id = 42

        # First call returns global entries, second call returns overrides
        call_count = {"n": 0}

        def execute_side_effect(query):
            call_count["n"] += 1
            mock_result = MagicMock()
            if call_count["n"] == 1:
                mock_result.scalars.return_value.all.return_value = [mock_global]
            else:
                mock_result.scalars.return_value.all.return_value = [mock_override]
            return mock_result

        db_session.execute = AsyncMock(side_effect=execute_side_effect)

        result = await filter_pairs_by_allowed_categories(
            db_session, pairs, ["APPROVED"], user_id=42,
        )
        assert "DOGE-BTC" in result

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
