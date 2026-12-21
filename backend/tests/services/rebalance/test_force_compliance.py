"""Q3 force-compliance mechanism (deal-exchange Step 2).

Design of record: docs/planning/deal-exchange-rebalancing/DECISIONS.md Q3.
The prescribed value for a participant bot is its OWN configured group
target, ``bot_rebalancer_target_pct`` — the slider value the new system
treats as the bot's setting (SYNTHESIS §1: each bot keeps its
user-configured allocation %; §10 Q3: "reset-to-target per bot"). The
equal-share outcome for Louis's own bots falls out of this because his
groups' configured targets are already the equal share (QUEUE item 12:
"its configured targets were already the equal share — the inequality
lived entirely in the engine-rewritten budget_percentage"). The
mechanism therefore forces the polluted, engine-rewritable field
(``budget_percentage``) — and, for completeness, the target field
itself — to the bot's configured target. It never recomputes an equal
split: DECISIONS Q3 preserves individual control and unequal shares.

These tests use the SQLite test DB via the shared ``db_session``
fixture, following test_deal_exchange_pass.py's fixture patterns.
"""

import logging

import pytest
from sqlalchemy import func, select

from app.models import Account, Bot, BotProduct, Position, User
from app.models.trading import BotRebalancerGroup
from app.models.trading_activity import DealExchangeEvent
from app.services.rebalance.force_compliance import force_rebalancer_compliance
from app.utils.timeutil import utcnow


async def _make_user(db, email):
    user = User(email=email, hashed_password="x", is_active=True, is_superuser=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    return user


async def _make_account(db, user, name="A"):
    account = Account(user_id=user.id, name=name, type="cex", exchange="coinbase", is_active=True)
    db.add(account)
    await db.flush()
    return account


async def _make_group(db, account, currency="USD", max_total_pct=100.0):
    group = BotRebalancerGroup(
        account_id=account.id, base_currency=currency, max_total_pct=max_total_pct,
        enabled=True, deal_exchange_enabled=True,
    )
    db.add(group)
    await db.flush()
    return group


async def _make_bot(db, user, account, name, target, budget, pair="ETH-USD",
                    strategy="macd_dca", enabled=True, active=True):
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name, strategy_type=strategy,
        strategy_config={"max_concurrent_deals": 5},
        product_id=pair, product_ids=[pair], is_active=active,
        budget_percentage=budget,
        bot_rebalancer_enabled=enabled, bot_rebalancer_target_pct=target,
    )
    db.add(bot)
    await db.flush()
    db.add(BotProduct(bot_id=bot.id, product_id=pair))
    await db.flush()
    await db.refresh(bot)
    return bot


async def _polluted_account(db, email="fc-main@example.com"):
    """Account with two participants whose budget_percentage was polluted
    by the old adaptive pass (budget != configured target)."""
    user = await _make_user(db, email)
    account = await _make_account(db, user)
    group = await _make_group(db, account)
    a = await _make_bot(db, user, account, "A", target=30.0, budget=47.5)
    b = await _make_bot(db, user, account, "B", target=20.0, budget=3.25)
    await db.commit()
    return user, account, group, a, b


async def _reload(db, bot_id):
    # populate_existing: force a real DB re-read, never the identity map's
    # cached (possibly expired) instance.
    result = await db.execute(
        select(Bot).where(Bot.id == bot_id).execution_options(populate_existing=True)
    )
    return result.scalar_one()


@pytest.mark.asyncio
async def test_participants_aligned_to_configured_targets(db_session):
    user, account, group, a, b = await _polluted_account(db_session)

    report = await force_rebalancer_compliance(db_session, account.id, apply=True)

    assert report["account_id"] == account.id
    assert report["applied"] is True
    assert report["participant_count"] == 2
    assert report["changed_count"] == 2
    by_id = {entry["bot_id"]: entry for entry in report["changes"]}
    assert by_id[a.id]["prescribed_pct"] == 30.0
    assert by_id[a.id]["budget_pct_before"] == 47.5
    assert by_id[a.id]["budget_pct_after"] == 30.0
    assert by_id[a.id]["target_pct_before"] == 30.0
    assert by_id[a.id]["target_pct_after"] == 30.0
    assert by_id[a.id]["changed"] is True
    assert by_id[b.id]["budget_pct_before"] == 3.25
    assert by_id[b.id]["budget_pct_after"] == 20.0

    a_now = await _reload(db_session, a.id)
    b_now = await _reload(db_session, b.id)
    assert a_now.bot_rebalancer_target_pct == 30.0
    assert a_now.budget_percentage == 30.0
    assert b_now.bot_rebalancer_target_pct == 20.0
    assert b_now.budget_percentage == 20.0


@pytest.mark.asyncio
async def test_unequal_configured_targets_are_preserved(db_session):
    """Individual control (DECISIONS Q3): the mechanism must NOT impose an
    equal split — a 50/10 configured split stays 50/10."""
    user = await _make_user(db_session, "fc-unequal@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account, max_total_pct=60.0)
    a = await _make_bot(db_session, user, account, "A", target=50.0, budget=12.0)
    b = await _make_bot(db_session, user, account, "B", target=10.0, budget=44.0)
    await db_session.commit()

    await force_rebalancer_compliance(db_session, account.id, apply=True)

    assert (await _reload(db_session, a.id)).budget_percentage == 50.0
    assert (await _reload(db_session, b.id)).budget_percentage == 10.0


@pytest.mark.asyncio
async def test_non_participants_untouched(db_session):
    user, account, group, a, b = await _polluted_account(db_session, "fc-nonpart@example.com")
    disabled = await _make_bot(db_session, user, account, "OFF", target=25.0, budget=88.0, enabled=False)
    grid = await _make_bot(db_session, user, account, "GRID", target=25.0, budget=88.0, strategy="grid")
    bull = await _make_bot(db_session, user, account, "BULL", target=25.0, budget=88.0, strategy="bull_flag")
    zero = await _make_bot(db_session, user, account, "ZERO", target=0.0, budget=88.0)
    # Bot whose quote currency has NO group row for this account: not in any group.
    orphan = await _make_bot(db_session, user, account, "ORPHAN", target=25.0, budget=88.0, pair="ETH-BTC")
    await db_session.commit()

    report = await force_rebalancer_compliance(db_session, account.id, apply=True)

    reported_ids = {entry["bot_id"] for entry in report["changes"]}
    for bot in (disabled, grid, bull, zero, orphan):
        assert bot.id not in reported_ids
        now = await _reload(db_session, bot.id)
        assert now.budget_percentage == 88.0
        assert now.bot_rebalancer_target_pct == (0.0 if bot is zero else 25.0)


@pytest.mark.asyncio
async def test_other_account_bots_untouched(db_session):
    user, account, group, a, b = await _polluted_account(db_session, "fc-owner@example.com")
    other_user = await _make_user(db_session, "fc-other@example.com")
    other_account = await _make_account(db_session, other_user, name="B")
    await _make_group(db_session, other_account)
    foreign = await _make_bot(db_session, other_user, other_account, "FOREIGN", target=15.0, budget=71.0)
    await db_session.commit()

    report = await force_rebalancer_compliance(db_session, account.id, apply=True)

    assert foreign.id not in {entry["bot_id"] for entry in report["changes"]}
    foreign_now = await _reload(db_session, foreign.id)
    assert foreign_now.budget_percentage == 71.0
    assert foreign_now.bot_rebalancer_target_pct == 15.0


@pytest.mark.asyncio
async def test_second_apply_is_noop(db_session):
    user, account, group, a, b = await _polluted_account(db_session, "fc-idem@example.com")

    first = await force_rebalancer_compliance(db_session, account.id, apply=True)
    second = await force_rebalancer_compliance(db_session, account.id, apply=True)

    assert first["changed_count"] == 2
    assert second["changed_count"] == 0
    assert all(entry["changed"] is False for entry in second["changes"])
    assert (await _reload(db_session, a.id)).budget_percentage == 30.0


@pytest.mark.asyncio
async def test_dry_run_writes_nothing(db_session):
    user, account, group, a, b = await _polluted_account(db_session, "fc-dry@example.com")

    report = await force_rebalancer_compliance(db_session, account.id, apply=False)

    assert report["applied"] is False
    assert report["changed_count"] == 2  # would change
    by_id = {entry["bot_id"]: entry for entry in report["changes"]}
    assert by_id[a.id]["budget_pct_after"] == 30.0  # the prescribed outcome, reported only
    a_id, b_id = a.id, b.id  # capture now: rollback expires the instances
    await db_session.rollback()
    # Column selects (no ORM instance refresh): the stored values are the
    # original polluted ones — the dry run wrote nothing.
    stored = {
        bot_id: budget
        for bot_id, budget in (await db_session.execute(
            select(Bot.id, Bot.budget_percentage).where(Bot.id.in_([a_id, b_id]))
        )).all()
    }
    assert stored[a_id] == 47.5
    assert stored[b_id] == 3.25


@pytest.mark.asyncio
async def test_no_ledger_writes_and_open_positions_untouched(db_session):
    user, account, group, a, b = await _polluted_account(db_session, "fc-planes@example.com")
    now = utcnow()
    position = Position(
        bot_id=a.id, account_id=account.id, user_id=user.id,
        product_id="ETH-USD", status="open", opened_at=now,
        initial_quote_balance=100.0, max_quote_allowed=50.0,
        total_quote_spent=40.0, total_base_acquired=0.5,
    )
    db_session.add(position)
    await db_session.commit()
    position_id = position.id

    await force_rebalancer_compliance(db_session, account.id, apply=True)

    ledger_count = await db_session.scalar(select(func.count()).select_from(DealExchangeEvent))
    assert ledger_count == 0
    result = await db_session.execute(select(Position).where(Position.id == position_id))
    stored = result.scalar_one()
    assert stored.status == "open"
    assert stored.total_quote_spent == 40.0
    assert stored.opened_at == now


@pytest.mark.asyncio
async def test_audit_log_line_lists_changes(db_session, caplog):
    user, account, group, a, b = await _polluted_account(db_session, "fc-audit@example.com")

    with caplog.at_level(logging.INFO, logger="app.services.rebalance.force_compliance"):
        await force_rebalancer_compliance(db_session, account.id, apply=True)

    lines = [r.message for r in caplog.records if "force_rebalancer_compliance" in r.message]
    assert lines, "expected a structured audit log line"
    line = lines[-1]
    assert f"account={account.id}" in line
    assert "applied=True" in line
    assert "changed=2" in line
    assert f"bot={a.id}" in line and "budget 47.5->30.0" in line
    assert f"bot={b.id}" in line and "budget 3.25->20.0" in line
