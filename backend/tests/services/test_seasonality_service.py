"""Tests for seasonality_service — business logic extracted from seasonality_router."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.seasonality_service import (
    auto_manage_bots,
    build_seasonality_response,
    run_seasonality_mode_check,
)


class TestAutoManageBots:
    """Tests for auto_manage_bots business logic."""

    def _make_bot(self, quote="USD", strategy="dca", is_active=True, bot_id=1, name="TestBot"):
        bot = MagicMock()
        bot.id = bot_id
        bot.name = name
        bot.is_active = is_active
        bot.strategy_type = strategy
        bot.get_quote_currency.return_value = quote
        bot.updated_at = None
        bot.last_started_at = None
        bot.total_running_seconds = 0.0
        return bot

    def _make_status(self, mode="risk_off"):
        status = MagicMock()
        status.mode = mode
        status.btc_bots_allowed = mode == "risk_on"
        status.usd_bots_allowed = mode == "risk_off"
        return status

    @pytest.mark.asyncio
    async def test_risk_off_disables_btc_bots(self, db_session):
        """Risk-off mode should disable BTC bots but not USD bots."""
        btc_bot = self._make_bot(quote="BTC", bot_id=1, name="BTC Bot")
        usd_bot = self._make_bot(quote="USD", bot_id=2, name="USD Bot")
        status = self._make_status(mode="risk_off")

        result = await auto_manage_bots(
            bots=[btc_bot, usd_bot],
            status=status,
        )

        assert result["disabled_btc"] == 1
        assert result["disabled_usd"] == 0
        assert result["disabled_bots"] == [btc_bot]
        assert btc_bot.is_active is False
        assert usd_bot.is_active is True

    @pytest.mark.asyncio
    async def test_risk_on_disables_usd_bots(self):
        """Risk-on mode should disable USD bots but not BTC bots."""
        btc_bot = self._make_bot(quote="BTC", bot_id=1)
        usd_bot = self._make_bot(quote="USD", bot_id=2)
        status = self._make_status(mode="risk_on")

        result = await auto_manage_bots(
            bots=[btc_bot, usd_bot],
            status=status,
        )

        assert result["disabled_btc"] == 0
        assert result["disabled_usd"] == 1
        assert result["disabled_bots"] == [usd_bot]
        assert btc_bot.is_active is True
        assert usd_bot.is_active is False

    @pytest.mark.asyncio
    async def test_grid_bots_exempt_from_seasonality(self):
        """Grid trading bots should never be disabled by seasonality."""
        grid_bot = self._make_bot(quote="BTC", strategy="grid_trading", bot_id=1)
        status = self._make_status(mode="risk_off")

        result = await auto_manage_bots(bots=[grid_bot], status=status)

        assert result["disabled_btc"] == 0
        assert grid_bot.is_active is True

    @pytest.mark.asyncio
    async def test_empty_bot_list_returns_zeros(self):
        """No bots = no changes."""
        status = self._make_status(mode="risk_off")

        result = await auto_manage_bots(bots=[], status=status)

        assert result["disabled_btc"] == 0
        assert result["disabled_usd"] == 0
        assert result["disabled_bots"] == []


class TestBuildSeasonalityResponse:
    """Tests for building the seasonality response dict."""

    def _make_season_info(self):
        info = MagicMock()
        info.season = "accumulation"
        info.name = "Spring"
        info.subtitle = "Accumulation Phase"
        info.description = "Market is accumulating"
        info.progress = 0.45
        info.confidence = 0.8
        info.signals = ["signal1", "signal2"]
        info.halving_days = 200
        info.cycle_position = "Early cycle"
        return info

    def _make_status(self, mode="risk_on"):
        status = MagicMock()
        status.season_info = self._make_season_info()
        status.mode = mode
        status.btc_bots_allowed = True
        status.usd_bots_allowed = False
        status.threshold_crossed = False
        return status

    def test_disabled_seasonality_allows_all_bots(self):
        """When seasonality is disabled, both bot types should be allowed."""
        status = self._make_status(mode="risk_off")
        status.btc_bots_allowed = False

        result = build_seasonality_response(
            status=status,
            enabled=False,
            last_transition=None,
        )

        assert result["btc_bots_allowed"] is True
        assert result["usd_bots_allowed"] is True
        assert result["enabled"] is False

    def test_enabled_seasonality_respects_mode(self):
        """When enabled, bot allowed flags come from status."""
        status = self._make_status(mode="risk_on")
        status.btc_bots_allowed = True
        status.usd_bots_allowed = False

        result = build_seasonality_response(
            status=status,
            enabled=True,
            last_transition="2026-01-15T00:00:00",
        )

        assert result["btc_bots_allowed"] is True
        assert result["usd_bots_allowed"] is False
        assert result["enabled"] is True
        assert result["last_transition"] == "2026-01-15T00:00:00"

    def test_response_includes_season_fields(self):
        """Response includes all season info fields."""
        status = self._make_status()

        result = build_seasonality_response(
            status=status, enabled=True, last_transition=None,
        )

        assert result["season"] == "accumulation"
        assert result["season_name"] == "Spring"
        assert result["progress"] == 0.45
        assert result["confidence"] == 0.8
        assert result["halving_days"] == 200


class TestRunSeasonalityModeCheck:
    """Continuous mode-transition re-apply (scheduler path)."""

    @pytest.mark.asyncio
    async def test_skips_when_disabled(self):
        db = AsyncMock()
        with patch(
            "app.services.seasonality_service._get_setting_value",
            new_callable=AsyncMock,
            return_value="false",
        ):
            result = await run_seasonality_mode_check(db)
        assert result["skipped"] is True

    @pytest.mark.asyncio
    async def test_no_op_when_mode_unchanged(self):
        db = AsyncMock()
        status = MagicMock()
        status.mode = "risk_off"

        async def _get(db, key):
            return {
                "seasonality_enabled": "true",
                "seasonality_mode": "risk_off",
            }.get(key)

        with (
            patch(
                "app.services.seasonality_service._get_setting_value",
                new_callable=AsyncMock,
                side_effect=_get,
            ),
            patch(
                "app.services.season_detector.get_seasonality_status",
                new_callable=AsyncMock,
                return_value=status,
            ),
        ):
            result = await run_seasonality_mode_check(db)
        assert result["changed"] is False
        assert result["mode"] == "risk_off"

    @pytest.mark.asyncio
    async def test_mode_flip_disables_and_cancels(self):
        db = AsyncMock()
        btc_bot = MagicMock()
        btc_bot.id = 1
        btc_bot.name = "BTC"
        btc_bot.is_active = True
        btc_bot.strategy_type = "dca"
        btc_bot.get_quote_currency.return_value = "BTC"
        btc_bot.updated_at = None

        status = MagicMock()
        status.mode = "risk_off"

        scalars = MagicMock()
        scalars.all.return_value = [btc_bot]
        result_mock = MagicMock()
        result_mock.scalars.return_value = scalars
        db.execute = AsyncMock(return_value=result_mock)
        db.commit = AsyncMock()

        async def _get(db, key):
            return {
                "seasonality_enabled": "true",
                "seasonality_mode": "risk_on",  # previous
            }.get(key)

        with (
            patch(
                "app.services.seasonality_service._get_setting_value",
                new_callable=AsyncMock,
                side_effect=_get,
            ),
            patch(
                "app.services.seasonality_service._set_setting_value",
                new_callable=AsyncMock,
            ) as mock_set,
            patch(
                "app.services.season_detector.get_seasonality_status",
                new_callable=AsyncMock,
                return_value=status,
            ),
            patch(
                "app.services.pending_order_cancel.cancel_pending_for_bots",
                new_callable=AsyncMock,
            ) as mock_cancel,
        ):
            result = await run_seasonality_mode_check(db)

        assert result["changed"] is True
        assert result["mode"] == "risk_off"
        assert result["disabled_btc"] == 1
        assert btc_bot.is_active is False
        assert btc_bot.seasonality_paused is True
        mock_cancel.assert_awaited()
        assert mock_set.await_count >= 2
        db.commit.assert_awaited()

    @pytest.mark.asyncio
    async def test_mode_flip_reenables_paused_bots(self):
        """USD bot seasonality_paused under risk_on is re-enabled on risk_off."""
        db = AsyncMock()
        usd_bot = MagicMock()
        usd_bot.id = 2
        usd_bot.name = "USD"
        usd_bot.is_active = False
        usd_bot.strategy_type = "dca"
        usd_bot.seasonality_paused = True
        usd_bot.get_quote_currency.return_value = "USD"
        usd_bot.updated_at = None
        usd_bot.last_started_at = None
        usd_bot.total_running_seconds = 0.0

        status = MagicMock()
        status.mode = "risk_off"
        status.btc_bots_allowed = False
        status.usd_bots_allowed = True
        status.season_info = MagicMock()
        status.season_info.name = "Winter"

        # First execute: active bots (none). Second: seasonality_paused candidates.
        active_scalars = MagicMock()
        active_scalars.all.return_value = []
        active_result = MagicMock()
        active_result.scalars.return_value = active_scalars

        paused_scalars = MagicMock()
        paused_scalars.all.return_value = [usd_bot]
        paused_result = MagicMock()
        paused_result.scalars.return_value = paused_scalars

        db.execute = AsyncMock(side_effect=[active_result, paused_result])
        db.commit = AsyncMock()

        async def _get(db, key):
            return {
                "seasonality_enabled": "true",
                "seasonality_mode": "risk_on",
            }.get(key)

        with (
            patch(
                "app.services.seasonality_service._get_setting_value",
                new_callable=AsyncMock,
                side_effect=_get,
            ),
            patch(
                "app.services.seasonality_service._set_setting_value",
                new_callable=AsyncMock,
            ),
            patch(
                "app.services.season_detector.get_seasonality_status",
                new_callable=AsyncMock,
                return_value=status,
            ),
            patch(
                "app.services.bot_lifecycle.check_seasonality_allows_bot",
                new_callable=AsyncMock,
                return_value=(True, None),
            ),
        ):
            result = await run_seasonality_mode_check(db)

        assert result["changed"] is True
        assert result["enabled_usd"] == 1
        assert usd_bot.is_active is True
        assert usd_bot.seasonality_paused is False


class TestAutoManageSetsSeasonalityPaused:
    def _make_bot(self, quote="BTC", strategy="dca", bot_id=1):
        bot = MagicMock()
        bot.id = bot_id
        bot.name = f"{quote}Bot"
        bot.is_active = True
        bot.strategy_type = strategy
        bot.seasonality_paused = False
        bot.get_quote_currency.return_value = quote
        bot.updated_at = None
        bot.last_started_at = None
        bot.total_running_seconds = 0.0
        return bot

    @pytest.mark.asyncio
    async def test_disable_sets_seasonality_paused(self):
        bot = self._make_bot(quote="BTC")
        status = MagicMock()
        status.mode = "risk_off"
        result = await auto_manage_bots(bots=[bot], status=status)
        assert result["disabled_btc"] == 1
        assert bot.is_active is False
        assert bot.seasonality_paused is True

    @pytest.mark.asyncio
    async def test_risk_on_disables_usdc_bots(self):
        """USDC-quoted bots are USD-side for seasonality (not exact 'USD' only)."""
        usdc = self._make_bot(quote="USDC", bot_id=3)
        status = MagicMock()
        status.mode = "risk_on"
        result = await auto_manage_bots(bots=[usdc], status=status)
        assert result["disabled_usd"] == 1
        assert usdc.is_active is False
        assert usdc.seasonality_paused is True

    @pytest.mark.asyncio
    async def test_release_seasonality_paused_bots_reenables(self):
        from app.services.seasonality_service import release_seasonality_paused_bots

        bot = MagicMock()
        bot.id = 9
        bot.name = "Paused"
        bot.is_active = False
        bot.seasonality_paused = True
        bot.strategy_type = "dca"
        bot.last_started_at = None
        bot.total_running_seconds = 0.0
        bot.updated_at = None

        db = AsyncMock()
        scalars = MagicMock()
        scalars.all.return_value = [bot]
        result_mock = MagicMock()
        result_mock.scalars.return_value = scalars
        db.execute = AsyncMock(return_value=result_mock)

        with patch(
            "app.services.bot_lifecycle.check_seasonality_allows_bot",
            new_callable=AsyncMock,
            return_value=(True, None),
        ):
            out = await release_seasonality_paused_bots(db)

        assert out["enabled"] == 1
        assert bot.is_active is True
        assert bot.seasonality_paused is False


class TestUsdLikeQuotes:
    def test_usdc_usdt_are_usd_like(self):
        from app.services.seasonality_service import _quote_is_usd_like, _quote_is_btc
        assert _quote_is_usd_like("USDC")
        assert _quote_is_usd_like("usdt")
        assert _quote_is_usd_like("USD")
        assert _quote_is_usd_like("DAI")
        assert not _quote_is_usd_like("BTC")
        assert not _quote_is_usd_like("EUR")
        assert not _quote_is_usd_like("GBP")
        assert _quote_is_btc("BTC")
