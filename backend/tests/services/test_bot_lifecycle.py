"""Tests for app.services.bot_lifecycle activate/deactivate + seasonality."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.bot_lifecycle import (
    BotStartBlocked,
    activate_bot,
    check_seasonality_allows_bot,
    deactivate_bot,
)
from app.utils.timeutil import utcnow


def _bot(**kwargs):
    bot = MagicMock()
    bot.id = kwargs.get("id", 1)
    bot.name = kwargs.get("name", "Test")
    bot.is_active = kwargs.get("is_active", False)
    bot.strategy_type = kwargs.get("strategy_type", "macd_dca")
    bot.account_id = kwargs.get("account_id", 10)
    bot.last_started_at = kwargs.get("last_started_at", None)
    bot.total_running_seconds = kwargs.get("total_running_seconds", 0.0)
    bot.updated_at = None
    bot.get_quote_currency = MagicMock(return_value=kwargs.get("quote", "BTC"))
    return bot


class TestCheckSeasonality:
    @pytest.mark.asyncio
    async def test_disabled_allows_all(self):
        db = AsyncMock()
        result = MagicMock()
        result.scalars.return_value.first.return_value = None
        db.execute = AsyncMock(return_value=result)
        allowed, reason = await check_seasonality_allows_bot(db, _bot())
        assert allowed is True
        assert reason is None

    @pytest.mark.asyncio
    async def test_risk_off_blocks_btc(self):
        db = AsyncMock()
        setting = MagicMock()
        setting.value = "true"
        result = MagicMock()
        result.scalars.return_value.first.return_value = setting
        db.execute = AsyncMock(return_value=result)

        status = MagicMock()
        status.mode = "risk_off"
        status.btc_bots_allowed = False
        status.usd_bots_allowed = True
        status.season_info.name = "Fall"

        with patch(
            "app.services.season_detector.get_seasonality_status",
            new_callable=AsyncMock,
            return_value=status,
        ):
            allowed, reason = await check_seasonality_allows_bot(db, _bot(quote="BTC"))
        assert allowed is False
        assert "BTC" in reason


class TestActivateBot:
    @pytest.mark.asyncio
    async def test_activate_sets_flags(self):
        db = AsyncMock()
        bot = _bot(is_active=False)
        with patch(
            "app.services.bot_lifecycle.check_seasonality_allows_bot",
            new_callable=AsyncMock,
            return_value=(True, None),
        ):
            await activate_bot(db, bot)
        assert bot.is_active is True
        assert bot.last_started_at is not None

    @pytest.mark.asyncio
    async def test_activate_blocked_by_seasonality(self):
        db = AsyncMock()
        bot = _bot(is_active=False)
        with patch(
            "app.services.bot_lifecycle.check_seasonality_allows_bot",
            new_callable=AsyncMock,
            return_value=(False, "BTC bots blocked"),
        ):
            with pytest.raises(BotStartBlocked) as exc:
                await activate_bot(db, bot)
        assert "BTC" in exc.value.reason
        assert bot.is_active is False


class TestDeactivateBot:
    @pytest.mark.asyncio
    async def test_accumulates_running_seconds(self):
        db = AsyncMock()
        started = utcnow() - timedelta(seconds=120)
        bot = _bot(is_active=True, last_started_at=started, total_running_seconds=10.0)
        await deactivate_bot(db, bot, cancel_orders=False)
        assert bot.is_active is False
        assert bot.last_started_at is None
        assert bot.total_running_seconds >= 100.0  # ~120 + 10

    @pytest.mark.asyncio
    async def test_cancels_pending_when_exchange_provided(self):
        db = AsyncMock()
        bot = _bot(is_active=True, last_started_at=utcnow())
        exchange = MagicMock()
        with patch(
            "app.services.pending_order_cancel.cancel_pending_orders_on_exchange",
            new_callable=AsyncMock,
        ) as mock_cancel, patch(
            "app.services.pending_order_cancel.clear_limit_closes_for_bot",
            new_callable=AsyncMock,
            return_value=0,
        ) as mock_clear:
            await deactivate_bot(db, bot, exchange=exchange, cancel_orders=True)
        mock_cancel.assert_awaited()
        mock_clear.assert_awaited()
