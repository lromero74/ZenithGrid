"""Tests for the risk-alert rule evaluator."""
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Account, AlertRule, Bot, Position, Trade, User
from app.services.alert_rules_service import evaluate_alert_rules
from app.utils.timeutil import utcnow


async def _setup_inactive_bot(db, hours_idle: int):
    user = User(email="alert@test.com", hashed_password="x", is_active=True)
    db.add(user)
    await db.flush()
    acct = Account(user_id=user.id, name="A", type="cex", is_active=True)
    db.add(acct)
    await db.flush()
    bot = Bot(user_id=user.id, account_id=acct.id, name="Idle", strategy_type="indicator_based",
              is_active=True, strategy_config={})
    db.add(bot)
    await db.flush()
    pos = Position(bot_id=bot.id, user_id=user.id, account_id=acct.id, product_id="ETH-USD", status="open")
    db.add(pos)
    await db.flush()
    db.add(Trade(position_id=pos.id, side="buy", trade_type="initial", price=1.0,
                 base_amount=1.0, quote_amount=1.0, timestamp=utcnow() - timedelta(hours=hours_idle)))
    await db.flush()
    return user, acct


class TestEvaluateAlertRules:
    @pytest.mark.asyncio
    async def test_bot_inactivity_fires_and_sets_cooldown(self, async_engine, db_session):
        maker = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
        user, _ = await _setup_inactive_bot(db_session, hours_idle=10)
        rule = AlertRule(user_id=user.id, rule_type="bot_inactivity_hours", threshold=6.0, enabled=True)
        db_session.add(rule)
        await db_session.commit()

        with patch("app.services.alert_rules_service.ws_manager.send_to_user", new=AsyncMock()) as send:
            fired = await evaluate_alert_rules(session_maker=maker)

        assert fired == 1
        send.assert_awaited_once()
        msg = send.await_args.args[1]
        assert msg["type"] == "risk_alert"
        assert msg["rule_type"] == "bot_inactivity_hours"
        # last_triggered_at recorded
        refreshed = await db_session.get(AlertRule, rule.id)
        await db_session.refresh(refreshed)
        assert refreshed.last_triggered_at is not None

    @pytest.mark.asyncio
    async def test_cooldown_suppresses_second_fire(self, async_engine, db_session):
        maker = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
        user, _ = await _setup_inactive_bot(db_session, hours_idle=10)
        rule = AlertRule(user_id=user.id, rule_type="bot_inactivity_hours", threshold=6.0,
                         enabled=True, cooldown_minutes=600, last_triggered_at=utcnow())
        db_session.add(rule)
        await db_session.commit()

        with patch("app.services.alert_rules_service.ws_manager.send_to_user", new=AsyncMock()) as send:
            fired = await evaluate_alert_rules(session_maker=maker)

        assert fired == 0
        send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_recent_activity_does_not_fire(self, async_engine, db_session):
        maker = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
        user, _ = await _setup_inactive_bot(db_session, hours_idle=1)  # traded 1h ago
        rule = AlertRule(user_id=user.id, rule_type="bot_inactivity_hours", threshold=6.0, enabled=True)
        db_session.add(rule)
        await db_session.commit()

        with patch("app.services.alert_rules_service.ws_manager.send_to_user", new=AsyncMock()) as send:
            fired = await evaluate_alert_rules(session_maker=maker)

        assert fired == 0
        send.assert_not_awaited()
