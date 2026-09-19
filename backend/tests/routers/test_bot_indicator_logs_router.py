"""
Tests for backend/app/bot_routers/bot_indicator_logs_router.py

Covers indicator log retrieval with filters and indicator log summary.
"""

import pytest
from unittest.mock import AsyncMock
from app.utils.timeutil import utcnow
from datetime import timedelta
from fastapi import HTTPException

from app.models import Account, Bot, IndicatorLog, User
from app.models.sharing import AccountMembership


# =============================================================================
# Helpers
# =============================================================================


def _make_user():
    """Create a test user."""
    user = User(
        email="indicator@example.com",
        hashed_password="hashed",
        is_active=True,
        is_superuser=False,
        created_at=utcnow(),
    )
    return user


async def _make_bot(db_session, user, name="IndicatorBot"):
    """Create, flush, and return a test bot."""
    bot = Bot(
        user_id=user.id,
        name=name,
        strategy_type="indicator_dca",
        strategy_config={"indicators": ["rsi", "macd"]},
        product_id="ETH-BTC",
        product_ids=["ETH-BTC"],
        is_active=True,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(bot)
    await db_session.flush()
    return bot


async def _make_indicator_log(db_session, bot, product_id="ETH-BTC",
                              phase="base_order", conditions_met=True,
                              timestamp=None, current_price=0.05,
                              evaluation_engine=None, candle_start=None,
                              candle_close=None, evaluation_latency_ms=None):
    """Create and flush an indicator log entry."""
    log = IndicatorLog(
        bot_id=bot.id,
        product_id=product_id,
        phase=phase,
        conditions_met=conditions_met,
        conditions_detail=[
            {"type": "rsi", "operator": "<", "threshold": 30, "actual_value": 25, "result": True}
        ],
        indicators_snapshot={"rsi": 25.0, "macd": 0.001},
        current_price=current_price,
        evaluation_engine=evaluation_engine,
        candle_start=candle_start,
        candle_close=candle_close,
        evaluation_latency_ms=evaluation_latency_ms,
        timestamp=timestamp or utcnow(),
    )
    db_session.add(log)
    await db_session.flush()
    return log


# =============================================================================
# GET /{bot_id}/indicator-logs/scan-telemetry
# =============================================================================


class TestGetIndicatorScanTelemetry:
    @pytest.mark.asyncio
    async def test_owner_can_read_latest_scan_telemetry(self, db_session, monkeypatch):
        from app.bot_routers.bot_indicator_logs_router import get_indicator_scan_telemetry

        async def fake_get_telemetry(_account_id, _bot_id):
            return {"bot_id": _bot_id, "eligible_pairs": 12, "selected_pairs": 6}

        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.get_bot_scan_telemetry",
            fake_get_telemetry,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        bot = await _make_bot(db_session, user)
        result = await get_indicator_scan_telemetry(bot.id, db_session, user)

        assert result["eligible_pairs"] == 12
        assert result["selected_pairs"] == 6
        assert result["entry_engine"] == "rest"
        assert result["position_engine"] == "rest"
        assert result["observation_engine"] is None

    @pytest.mark.asyncio
    async def test_exact_stream_canary_reports_split_entry_ownership(self, db_session, monkeypatch):
        from app.bot_routers.bot_indicator_logs_router import get_indicator_scan_telemetry

        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.load_bot_stream_telemetry", AsyncMock(return_value=None),
        )

        async def fake_get_telemetry(_account_id, _bot_id):
            return {"bot_id": _bot_id, "eligible_pairs": 12, "selected_pairs": 6}

        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.get_bot_scan_telemetry",
            fake_get_telemetry,
        )
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_market_data_enabled",
            True,
        )
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_shadow_mode",
            False,
        )
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_execution_enabled",
            True,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        account = Account(
            user_id=user.id, name="Stream Canary", type="cex",
            exchange="coinbase", is_active=True, is_default=True,
        )
        db_session.add(account)
        await db_session.flush()
        bot = await _make_bot(db_session, user, name="Stream Canary Bot")
        bot.account_id = account.id
        bot.strategy_type = "indicator_based"
        bot.strategy_config = {"base_order_conditions": [{"type": "rsi"}]}
        await db_session.flush()
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_canary_routes",
            f"{account.id}:{bot.id}:{user.id}",
        )

        result = await get_indicator_scan_telemetry(bot.id, db_session, user)

        assert result["entry_engine"] == "stream"
        assert result["position_engine"] == "rest"
        assert result["observation_engine"] is None

    @pytest.mark.asyncio
    async def test_unsupported_exact_stream_canary_reports_rest_fallback(self, db_session, monkeypatch):
        from app.bot_routers.bot_indicator_logs_router import get_indicator_scan_telemetry

        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.get_bot_scan_telemetry",
            AsyncMock(return_value={"eligible_pairs": 1, "selected_pairs": 1}),
        )
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_market_data_enabled", True,
        )
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_shadow_mode", False,
        )
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_execution_enabled", True,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        account = Account(
            user_id=user.id, name="Unsupported Canary", type="cex",
            exchange="coinbase", is_active=True, is_default=True,
        )
        db_session.add(account)
        await db_session.flush()
        bot = await _make_bot(db_session, user, name="Unsupported Canary Bot")
        bot.account_id = account.id
        bot.strategy_type = "bull_flag"
        bot.strategy_config = {}
        await db_session.flush()
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_canary_routes",
            f"{account.id}:{bot.id}:{user.id}",
        )

        result = await get_indicator_scan_telemetry(bot.id, db_session, user)

        assert result["entry_engine"] == "rest"
        assert result["position_engine"] == "rest"

    @pytest.mark.asyncio
    async def test_shadow_comparison_keeps_rest_entry_ownership(self, db_session, monkeypatch):
        from app.bot_routers.bot_indicator_logs_router import get_indicator_scan_telemetry

        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.get_bot_scan_telemetry",
            AsyncMock(return_value={"bot_id": 1}),
        )
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_market_data_enabled", True,
        )
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_shadow_mode", True,
        )
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_shadow_evaluation_enabled", True,
        )
        # Ambient .env may enable execution, which is invalid combined with shadow
        # ingestion — pin it off (same family as the Settings _env_file isolation).
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.settings.stream_execution_enabled", False,
        )
        stream_telemetry = {
            "account_id": 1,
            "bot_id": 1,
            "category_user_id": 1,
            "latest": {"eligible_pairs": 10, "evaluated_pairs": 10},
            "rolling": {"passes": 1},
            "updated_at": "2026-07-15T12:00:00+00:00",
        }
        stream_reader = AsyncMock(return_value=stream_telemetry)
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.load_bot_stream_telemetry",
            stream_reader,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        account = Account(
            user_id=user.id, name="Shadow Account", type="cex",
            exchange="coinbase", is_active=True, is_default=True,
        )
        db_session.add(account)
        await db_session.flush()
        bot = await _make_bot(db_session, user, name="Shadow Bot")
        bot.account_id = account.id
        await db_session.flush()

        result = await get_indicator_scan_telemetry(bot.id, db_session, user)

        assert result["entry_engine"] == "rest"
        assert result["observation_engine"] == "stream_shadow"
        assert result["stream"] == stream_telemetry
        stream_reader.assert_awaited_once_with(account.id, bot.id, user.id)

    @pytest.mark.asyncio
    async def test_expired_manager_creator_cannot_read_account_bot_telemetry(self, db_session, monkeypatch):
        from app.bot_routers.bot_indicator_logs_router import get_indicator_scan_telemetry

        telemetry_reader = AsyncMock(return_value={"bot_id": 1})
        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.get_bot_scan_telemetry",
            telemetry_reader,
        )
        owner = User(email="manager-bot-owner@example.com", hashed_password="x", is_active=True)
        former_manager = User(email="former-manager@example.com", hashed_password="x", is_active=True)
        db_session.add_all([owner, former_manager])
        await db_session.flush()
        account = Account(
            user_id=owner.id, name="Former Manager Account", type="cex",
            exchange="coinbase", is_active=True, is_default=True,
        )
        db_session.add(account)
        await db_session.flush()
        db_session.add(AccountMembership(
            account_id=account.id, user_id=former_manager.id, role="manager",
            invited_by_user_id=owner.id, expires_at=utcnow() - timedelta(minutes=1),
        ))
        bot = await _make_bot(db_session, former_manager, name="Former Manager Bot")
        bot.account_id = account.id
        await db_session.flush()

        with pytest.raises(HTTPException) as exc:
            await get_indicator_scan_telemetry(bot.id, db_session, former_manager)

        assert exc.value.status_code == 404
        telemetry_reader.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unrelated_user_cannot_read_scan_telemetry(self, db_session):
        from app.bot_routers.bot_indicator_logs_router import get_indicator_scan_telemetry

        owner = _make_user()
        other = User(
            email="other-indicator@example.com", hashed_password="hashed", is_active=True,
        )
        db_session.add_all([owner, other])
        await db_session.flush()
        bot = await _make_bot(db_session, owner)

        with pytest.raises(HTTPException) as exc:
            await get_indicator_scan_telemetry(bot.id, db_session, other)

        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_active_shared_member_can_read_scan_telemetry(self, db_session, monkeypatch):
        from app.bot_routers.bot_indicator_logs_router import get_indicator_scan_telemetry

        async def no_telemetry(_account_id, _bot_id):
            return None

        monkeypatch.setattr(
            "app.bot_routers.bot_indicator_logs_router.get_bot_scan_telemetry",
            no_telemetry,
        )

        owner = User(email="telemetry-owner@example.com", hashed_password="x", is_active=True)
        member = User(email="telemetry-member@example.com", hashed_password="x", is_active=True)
        db_session.add_all([owner, member])
        await db_session.flush()
        account = Account(
            user_id=owner.id, name="Telemetry Shared", type="cex",
            exchange="coinbase", is_active=True, is_default=True,
        )
        db_session.add(account)
        await db_session.flush()
        db_session.add(AccountMembership(
            account_id=account.id, user_id=member.id, role="shadow",
            invited_by_user_id=owner.id, expires_at=None,
        ))
        bot = await _make_bot(db_session, owner, name="Shared Telemetry Bot")
        bot.account_id = account.id
        await db_session.flush()

        result = await get_indicator_scan_telemetry(bot.id, db_session, member)

        assert result is None

    @pytest.mark.asyncio
    async def test_expired_shared_member_cannot_read_scan_telemetry(self, db_session):
        from app.bot_routers.bot_indicator_logs_router import get_indicator_scan_telemetry

        owner = User(email="expired-owner@example.com", hashed_password="x", is_active=True)
        member = User(email="expired-member@example.com", hashed_password="x", is_active=True)
        db_session.add_all([owner, member])
        await db_session.flush()
        account = Account(
            user_id=owner.id, name="Expired Telemetry", type="cex",
            exchange="coinbase", is_active=True, is_default=True,
        )
        db_session.add(account)
        await db_session.flush()
        db_session.add(AccountMembership(
            account_id=account.id, user_id=member.id, role="shadow",
            invited_by_user_id=owner.id, expires_at=utcnow() - timedelta(minutes=1),
        ))
        bot = await _make_bot(db_session, owner, name="Expired Shared Bot")
        bot.account_id = account.id
        await db_session.flush()

        with pytest.raises(HTTPException) as exc:
            await get_indicator_scan_telemetry(bot.id, db_session, member)

        assert exc.value.status_code == 404


# =============================================================================
# GET /{bot_id}/indicator-logs
# =============================================================================


class TestGetIndicatorLogs:
    """Tests for GET /{bot_id}/indicator-logs"""

    @pytest.mark.asyncio
    async def test_get_indicator_logs_success(self, db_session):
        """Happy path: returns indicator logs in reverse chronological order."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)

        t1 = utcnow() - timedelta(hours=2)
        t2 = utcnow()
        await _make_indicator_log(db_session, bot, phase="base_order", timestamp=t1)
        await _make_indicator_log(
            db_session,
            bot,
            phase="take_profit",
            timestamp=t2,
            evaluation_engine="stream",
            candle_start=t2 - timedelta(minutes=1),
            candle_close=t2,
            evaluation_latency_ms=41000.25,
        )

        result = await get_indicator_logs(
            bot_id=bot.id, limit=50, offset=0,
            db=db_session, current_user=user
        )

        assert len(result) == 2
        # Most recent first
        assert result[0].phase == "take_profit"
        assert result[0].evaluation_engine == "stream"
        assert result[0].candle_start == t2 - timedelta(minutes=1)
        assert result[0].candle_close == t2
        assert result[0].evaluation_latency_ms == 41000.25
        assert result[1].phase == "base_order"

    @pytest.mark.asyncio
    async def test_get_indicator_logs_filter_by_product(self, db_session):
        """Edge case: product_id filter returns only matching logs."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)
        await _make_indicator_log(db_session, bot, product_id="ETH-BTC")
        await _make_indicator_log(db_session, bot, product_id="SOL-BTC")

        result = await get_indicator_logs(
            bot_id=bot.id, limit=50, offset=0, product_id="ETH-BTC",
            db=db_session, current_user=user
        )

        assert len(result) == 1
        assert result[0].product_id == "ETH-BTC"

    @pytest.mark.asyncio
    async def test_get_indicator_logs_filter_by_phase(self, db_session):
        """Edge case: phase filter returns only matching logs."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)
        await _make_indicator_log(db_session, bot, phase="base_order")
        await _make_indicator_log(db_session, bot, phase="safety_order")
        await _make_indicator_log(db_session, bot, phase="take_profit")

        result = await get_indicator_logs(
            bot_id=bot.id, limit=50, offset=0, phase="safety_order",
            db=db_session, current_user=user
        )

        assert len(result) == 1
        assert result[0].phase == "safety_order"

    @pytest.mark.asyncio
    async def test_get_indicator_logs_filter_by_conditions_met(self, db_session):
        """Edge case: conditions_met filter returns matching logs."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)
        await _make_indicator_log(db_session, bot, conditions_met=True)
        await _make_indicator_log(db_session, bot, conditions_met=False)

        result = await get_indicator_logs(
            bot_id=bot.id, limit=50, offset=0, conditions_met=True,
            db=db_session, current_user=user
        )

        assert len(result) == 1
        assert result[0].conditions_met is True

    @pytest.mark.asyncio
    async def test_get_indicator_logs_filter_by_since(self, db_session):
        """Edge case: since filter returns only recent logs."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)
        old_time = utcnow() - timedelta(hours=48)
        new_time = utcnow()
        await _make_indicator_log(db_session, bot, timestamp=old_time)
        await _make_indicator_log(db_session, bot, timestamp=new_time)

        since = utcnow() - timedelta(hours=1)
        result = await get_indicator_logs(
            bot_id=bot.id, limit=50, offset=0, since=since,
            db=db_session, current_user=user
        )

        assert len(result) == 1

    @pytest.mark.asyncio
    async def test_get_indicator_logs_bot_not_found_raises_404(self, db_session):
        """Failure: getting logs for nonexistent bot raises 404."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await get_indicator_logs(
                bot_id=99999, limit=50, offset=0,
                db=db_session, current_user=user
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_get_indicator_logs_empty_result(self, db_session):
        """Edge case: returns empty list when no logs exist."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)

        result = await get_indicator_logs(
            bot_id=bot.id, limit=50, offset=0,
            db=db_session, current_user=user
        )

        assert result == []

    @pytest.mark.asyncio
    async def test_get_indicator_logs_respects_limit(self, db_session):
        """Edge case: limit parameter restricts results count."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)
        for i in range(5):
            ts = utcnow() - timedelta(minutes=i)
            await _make_indicator_log(db_session, bot, timestamp=ts)

        result = await get_indicator_logs(
            bot_id=bot.id, limit=2, offset=0,
            db=db_session, current_user=user
        )

        assert len(result) == 2


# =============================================================================
# GET /{bot_id}/indicator-logs/summary
# =============================================================================


class TestGetIndicatorLogsSummary:
    """Tests for GET /{bot_id}/indicator-logs/summary"""

    @pytest.mark.asyncio
    async def test_summary_success(self, db_session):
        """Happy path: returns aggregated summary by phase and product."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs_summary

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)

        now = utcnow()
        await _make_indicator_log(
            db_session, bot, phase="base_order",
            conditions_met=True, product_id="ETH-BTC",
            timestamp=now - timedelta(hours=1)
        )
        await _make_indicator_log(
            db_session, bot, phase="base_order",
            conditions_met=False, product_id="ETH-BTC",
            timestamp=now - timedelta(hours=2)
        )
        await _make_indicator_log(
            db_session, bot, phase="take_profit",
            conditions_met=True, product_id="SOL-BTC",
            timestamp=now - timedelta(hours=3)
        )

        result = await get_indicator_logs_summary(
            bot_id=bot.id, hours=24,
            db=db_session, current_user=user
        )

        assert result["total_evaluations"] == 3
        assert result["time_period_hours"] == 24

        # Check by_phase
        assert "base_order" in result["by_phase"]
        assert result["by_phase"]["base_order"]["total"] == 2
        assert result["by_phase"]["base_order"]["met"] == 1
        assert result["by_phase"]["base_order"]["not_met"] == 1

        assert "take_profit" in result["by_phase"]
        assert result["by_phase"]["take_profit"]["total"] == 1
        assert result["by_phase"]["take_profit"]["met"] == 1

        # Check by_product
        assert "ETH-BTC" in result["by_product"]
        assert result["by_product"]["ETH-BTC"]["total"] == 2
        assert "SOL-BTC" in result["by_product"]
        assert result["by_product"]["SOL-BTC"]["total"] == 1

    @pytest.mark.asyncio
    async def test_summary_excludes_old_logs(self, db_session):
        """Edge case: logs older than the hours window are excluded."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs_summary

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)

        old_time = utcnow() - timedelta(hours=48)
        new_time = utcnow() - timedelta(hours=1)
        await _make_indicator_log(db_session, bot, timestamp=old_time)
        await _make_indicator_log(db_session, bot, timestamp=new_time)

        result = await get_indicator_logs_summary(
            bot_id=bot.id, hours=24,
            db=db_session, current_user=user
        )

        assert result["total_evaluations"] == 1

    @pytest.mark.asyncio
    async def test_summary_empty_result(self, db_session):
        """Edge case: returns zero totals when no logs exist."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs_summary

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)

        result = await get_indicator_logs_summary(
            bot_id=bot.id, hours=24,
            db=db_session, current_user=user
        )

        assert result["total_evaluations"] == 0
        assert result["by_phase"] == {}
        assert result["by_product"] == {}

    @pytest.mark.asyncio
    async def test_summary_bot_not_found_raises_404(self, db_session):
        """Failure: getting summary for nonexistent bot raises 404."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs_summary

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await get_indicator_logs_summary(
                bot_id=99999, db=db_session, current_user=user
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_shared_member_can_read_indicator_logs(self, db_session):
        """Shared-member access: a shadow member can read logs on the owner's bot."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        owner = User(email="owner_ind@example.com", hashed_password="x", is_active=True)
        member = User(email="member_ind@example.com", hashed_password="x", is_active=True)
        db_session.add_all([owner, member])
        await db_session.flush()

        account = Account(
            user_id=owner.id, name="SharedInd", type="cex",
            exchange="coinbase", is_active=True, is_default=True,
        )
        db_session.add(account)
        await db_session.flush()

        db_session.add(AccountMembership(
            account_id=account.id, user_id=member.id, role="shadow",
            invited_by_user_id=owner.id, expires_at=None,
        ))
        await db_session.flush()

        bot = Bot(
            user_id=owner.id, account_id=account.id, name="OwnerBot",
            strategy_type="indicator_dca", strategy_config={"indicators": ["rsi"]},
            product_id="ETH-BTC", product_ids=["ETH-BTC"], is_active=True,
            created_at=utcnow(), updated_at=utcnow(),
        )
        db_session.add(bot)
        await db_session.flush()
        await _make_indicator_log(db_session, bot, phase="base_order")

        result = await get_indicator_logs(
            bot_id=bot.id, limit=50, offset=0, db=db_session, current_user=member
        )
        assert len(result) == 1
        assert result[0].phase == "base_order"

    @pytest.mark.asyncio
    async def test_unrelated_user_cannot_read_indicator_logs(self, db_session):
        """Security: a user with no membership still gets 404."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs

        owner = User(email="owner_ind2@example.com", hashed_password="x", is_active=True)
        stranger = User(email="stranger_ind@example.com", hashed_password="x", is_active=True)
        db_session.add_all([owner, stranger])
        await db_session.flush()

        account = Account(
            user_id=owner.id, name="PrivInd", type="cex",
            exchange="coinbase", is_active=True, is_default=True,
        )
        db_session.add(account)
        await db_session.flush()

        bot = Bot(
            user_id=owner.id, account_id=account.id, name="OwnerBot2",
            strategy_type="indicator_dca", strategy_config={"indicators": ["rsi"]},
            product_id="ETH-BTC", product_ids=["ETH-BTC"], is_active=True,
            created_at=utcnow(), updated_at=utcnow(),
        )
        db_session.add(bot)
        await db_session.flush()
        await _make_indicator_log(db_session, bot, phase="base_order")

        with pytest.raises(HTTPException) as exc_info:
            await get_indicator_logs(
                bot_id=bot.id, limit=50, offset=0,
                db=db_session, current_user=stranger
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_summary_with_product_filter(self, db_session):
        """Edge case: product_id filter narrows the summary."""
        from app.bot_routers.bot_indicator_logs_router import get_indicator_logs_summary

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        bot = await _make_bot(db_session, user)

        now = utcnow()
        await _make_indicator_log(
            db_session, bot, product_id="ETH-BTC",
            timestamp=now - timedelta(hours=1)
        )
        await _make_indicator_log(
            db_session, bot, product_id="SOL-BTC",
            timestamp=now - timedelta(hours=1)
        )

        result = await get_indicator_logs_summary(
            bot_id=bot.id, product_id="ETH-BTC", hours=24,
            db=db_session, current_user=user
        )

        assert result["total_evaluations"] == 1
        assert "ETH-BTC" in result["by_product"]
        assert "SOL-BTC" not in result["by_product"]


@pytest.mark.asyncio
@pytest.mark.parametrize("exchange,market_type,preference,expected", [
    ("coinbase", "spot", True, "stream"),
    ("coinbase", "spot", False, "rest"),
    ("bybit", "spot", True, "rest"),
    ("coinbase", "perps", True, "rest"),
])
async def test_editor_streaming_preference_reports_supported_engine(
    db_session, monkeypatch, exchange, market_type, preference, expected,
):
    from app.bot_routers.bot_indicator_logs_router import get_indicator_scan_telemetry

    monkeypatch.setattr(
        "app.bot_routers.bot_indicator_logs_router.get_bot_scan_telemetry",
        AsyncMock(return_value={"eligible_pairs": 1, "selected_pairs": 1}),
    )
    reader = AsyncMock(return_value=None)
    monkeypatch.setattr("app.bot_routers.bot_indicator_logs_router.load_bot_stream_telemetry", reader)
    for key, value in {"stream_market_data_enabled": True, "stream_shadow_mode": False,
                       "stream_execution_enabled": True, "stream_canary_routes": ""}.items():
        monkeypatch.setattr(f"app.bot_routers.bot_indicator_logs_router.settings.{key}", value)
    user = _make_user()
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Preference", type="cex", exchange=exchange)
    db_session.add(account)
    await db_session.flush()
    bot = await _make_bot(db_session, user)
    bot.account_id = account.id
    bot.strategy_type = "indicator_based"
    bot.market_type = market_type
    bot.strategy_config = {"streaming_enabled": preference}
    await db_session.flush()
    result = await get_indicator_scan_telemetry(bot.id, db_session, user)
    assert result["entry_engine"] == expected
    if expected == "stream":
        reader.assert_awaited_once_with(account.id, bot.id, user.id)
    else:
        reader.assert_not_awaited()
