"""Tests for the alert-rules CRUD router."""
import pytest
from fastapi import HTTPException

from app.models import Account, User
from app.routers.alert_rules_router import (
    AlertRuleCreate,
    AlertRuleUpdate,
    create_alert_rule,
    delete_alert_rule,
    list_alert_rules,
    update_alert_rule,
)


async def _user(db, email="ar@test.com"):
    u = User(email=email, hashed_password="x", is_active=True)
    db.add(u)
    await db.flush()
    return u


class TestAlertRulesCrud:
    @pytest.mark.asyncio
    async def test_create_list_update_delete(self, db_session):
        user = await _user(db_session)
        await db_session.commit()

        created = await create_alert_rule(
            AlertRuleCreate(rule_type="account_drawdown_pct", threshold=15.0),
            db=db_session, current_user=user,
        )
        assert created.rule_type == "account_drawdown_pct"
        assert created.enabled is True

        rules = await list_alert_rules(db=db_session, current_user=user)
        assert len(rules) == 1

        updated = await update_alert_rule(
            created.id, AlertRuleUpdate(enabled=False, threshold=20.0),
            db=db_session, current_user=user,
        )
        assert updated.enabled is False
        assert updated.threshold == 20.0

        await delete_alert_rule(created.id, db=db_session, current_user=user)
        assert await list_alert_rules(db=db_session, current_user=user) == []

    @pytest.mark.asyncio
    async def test_unknown_rule_type_rejected(self, db_session):
        # Pydantic validation rejects the bad type before the handler runs.
        with pytest.raises(ValueError):
            AlertRuleCreate(rule_type="not_a_rule", threshold=1.0)

    @pytest.mark.asyncio
    async def test_threshold_and_cooldown_bounds(self, db_session):
        with pytest.raises(ValueError):
            AlertRuleCreate(rule_type="account_drawdown_pct", threshold=-1.0)
        with pytest.raises(ValueError):
            AlertRuleCreate(rule_type="account_drawdown_pct", threshold=5.0, cooldown_minutes=0)
        with pytest.raises(ValueError):
            AlertRuleCreate(rule_type="account_drawdown_pct", threshold=1e12)

    @pytest.mark.asyncio
    async def test_per_user_rule_cap(self, db_session):
        from app.routers.alert_rules_router import MAX_RULES_PER_USER
        user = await _user(db_session, "cap@test.com")
        await db_session.commit()
        for _ in range(MAX_RULES_PER_USER):
            await create_alert_rule(
                AlertRuleCreate(rule_type="bot_inactivity_hours", threshold=6.0),
                db=db_session, current_user=user,
            )
        with pytest.raises(HTTPException) as exc:
            await create_alert_rule(
                AlertRuleCreate(rule_type="bot_inactivity_hours", threshold=6.0),
                db=db_session, current_user=user,
            )
        assert exc.value.status_code == 400

    @pytest.mark.asyncio
    async def test_cannot_pin_to_inaccessible_account(self, db_session):
        owner = await _user(db_session, "owner@test.com")
        attacker = await _user(db_session, "attacker@test.com")
        await db_session.flush()
        acct = Account(user_id=owner.id, name="Owned", type="cex", is_active=True)
        db_session.add(acct)
        await db_session.commit()

        with pytest.raises(HTTPException) as exc:
            await create_alert_rule(
                AlertRuleCreate(rule_type="bot_inactivity_hours", threshold=6.0, account_id=acct.id),
                db=db_session, current_user=attacker,
            )
        assert exc.value.status_code == 403

    @pytest.mark.asyncio
    async def test_update_other_users_rule_404(self, db_session):
        owner = await _user(db_session, "o2@test.com")
        attacker = await _user(db_session, "a2@test.com")
        await db_session.commit()
        rule = await create_alert_rule(
            AlertRuleCreate(rule_type="bot_inactivity_hours", threshold=6.0),
            db=db_session, current_user=owner,
        )
        with pytest.raises(HTTPException) as exc:
            await update_alert_rule(rule.id, AlertRuleUpdate(enabled=False),
                                    db=db_session, current_user=attacker)
        assert exc.value.status_code == 404
