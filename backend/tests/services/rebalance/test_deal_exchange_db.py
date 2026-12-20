"""Deal-exchange ledger: models, migration 121, and the account-scoped DB read.

The DB-read test proves account scoping the AGENTS.md way: rows belonging
to a second account — including a row whose group_id points at the first
account's group — must never enter the first account's derivation.
"""

from fractions import Fraction
from pathlib import Path

import pytest
from sqlalchemy import Boolean, Numeric, String

from app.models import BotRebalancerGroup
from app.models.trading_activity import DealExchangeEvent, DealExchangeLeg
from app.services.rebalance.deal_exchange import Participant
from app.services.rebalance.deal_exchange_db import load_derived_state, load_exchange_events

F = Fraction


class TestModels:
    def test_event_columns_match_migration_spec(self):
        cols = DealExchangeEvent.__table__.columns
        for name in ("id", "account_id", "group_id", "cycle_key", "kind",
                     "borrower_bot_id", "borrower_points", "dust_after",
                     "payload", "reverses_event_id", "created_at",
                     "borrower_points_frac"):
            assert name in cols, name
        for name in ("borrower_points", "dust_after"):
            assert isinstance(cols[name].type, Numeric), name
            assert cols[name].type.precision == 12, name
            assert cols[name].type.scale == 6, name
        assert cols["dust_after"].nullable is True
        assert cols["reverses_event_id"].nullable is True
        # Migration 122: the exact-rational copy is nullable text —
        # NULL marks a pre-122 row (readers fall back to the Numeric).
        assert isinstance(cols["borrower_points_frac"].type, String)
        assert cols["borrower_points_frac"].nullable is True
        assert DealExchangeEvent.__table__.schema == "trading"

    def test_leg_columns_match_migration_spec(self):
        cols = DealExchangeLeg.__table__.columns
        for name in ("id", "event_id", "lender_bot_id", "slots", "points",
                     "dust_spent", "dust_created", "created_at",
                     "points_frac", "dust_spent_frac", "dust_created_frac"):
            assert name in cols, name
        for name in ("points", "dust_spent", "dust_created"):
            assert isinstance(cols[name].type, Numeric), name
            assert cols[name].type.precision == 12, name
            assert cols[name].type.scale == 6, name
        for name in ("points_frac", "dust_spent_frac", "dust_created_frac"):
            assert isinstance(cols[name].type, String), name
            assert cols[name].nullable is True, name
        assert DealExchangeLeg.__table__.schema == "trading"

    def test_group_has_deal_exchange_enabled_default_off(self):
        col = BotRebalancerGroup.__table__.columns["deal_exchange_enabled"]
        assert isinstance(col.type, Boolean)
        assert col.default is not None and not col.default.arg
        assert col.nullable is False

    def test_all_ledger_fks_declare_ondelete(self):
        for model in (DealExchangeEvent, DealExchangeLeg):
            for col in model.__table__.columns:
                for fk in col.foreign_keys:
                    assert fk.ondelete, f"{model.__name__}.{col.name}"


class TestMigration:
    def test_migration_121_creates_ledger_and_flag(self):
        path = (
            Path(__file__).resolve().parents[3]
            / "migrations" / "121_deal_exchange_ledger.py"
        )
        text = path.read_text(encoding="utf-8")
        assert "deal_exchange_events" in text
        assert "deal_exchange_legs" in text
        assert "deal_exchange_enabled" in text
        assert "def run" in text

    def test_migration_122_adds_exact_fraction_columns_and_backfills(self):
        path = (
            Path(__file__).resolve().parents[3]
            / "migrations" / "122_deal_exchange_exact_fractions.py"
        )
        text = path.read_text(encoding="utf-8")
        for name in ("borrower_points_frac", "points_frac",
                     "dust_spent_frac", "dust_created_frac"):
            assert name in text, name
        # The backfill only fills NULL frac columns (idempotent) and is
        # value-preserving by construction (Fraction of the stored value).
        assert "IS NULL" in text
        assert "Fraction" in text
        assert "def run" in text


async def _seed_group(db, account_id, currency="USD"):
    group = BotRebalancerGroup(account_id=account_id, base_currency=currency)
    db.add(group)
    await db.flush()
    return group


def _event(account_id, group_id, cycle, borrower, points, legs, kind="borrow",
           reverses=None):
    event = DealExchangeEvent(
        account_id=account_id, group_id=group_id, cycle_key=cycle, kind=kind,
        borrower_bot_id=borrower, borrower_points=points,
        reverses_event_id=reverses,
    )
    event.legs = [
        DealExchangeLeg(
            lender_bot_id=lender, slots=slots, points=pts,
            dust_spent=spent, dust_created=created,
        )
        for lender, slots, pts, spent, created in legs
    ]
    return event


@pytest.mark.asyncio
async def test_load_derived_state_is_account_scoped(db_session):
    from app.models import Account, Bot

    acct1 = Account(name="acct-1", type="cex")
    acct2 = Account(name="acct-2", type="cex")
    db_session.add_all([acct1, acct2])
    await db_session.flush()
    group1 = await _seed_group(db_session, acct1.id)
    group2 = await _seed_group(db_session, acct2.id)
    bots = [Bot(name=f"bot-{i}", account_id=acct1.id) for i in range(3)]
    db_session.add_all(bots)
    await db_session.flush()
    a, b, c = (bot.id for bot in bots)

    # Account 1 / group 1: A borrows 4.00 covered by B's 2 slots.
    db_session.add(_event(acct1.id, group1.id, "c1", a, 4, [(b, 2, 4, 0, 0)]))
    # Account 2 / group 2: a much larger borrow that must not bleed in.
    db_session.add(_event(acct2.id, group2.id, "c1", a, 40, [(c, 20, 40, 0, 0)]))
    # Cross-scoped poison row: account 2, but group 1's id.
    db_session.add(_event(acct2.id, group1.id, "c2", a, 400, [(c, 200, 400, 0, 0)]))
    await db_session.flush()

    participants = [
        Participant(bot_id=a, target_pct=40, max_deals=10, open_deals=10),
        Participant(bot_id=b, target_pct=10, max_deals=5, open_deals=3),
        Participant(bot_id=c, target_pct=10, max_deals=20, open_deals=12),
    ]
    events = await load_exchange_events(db_session, acct1.id, group1.id)
    assert len(events) == 1
    assert events[0].borrower_points == F(4)

    state = await load_derived_state(db_session, acct1.id, group1.id, participants)
    assert state[a].effective_pct == F(44)
    assert state[b].effective_pct == F(6)
    assert state[c].effective_pct == F(10)

    # The other account sees only its own rows.
    events2 = await load_exchange_events(db_session, acct2.id, group2.id)
    assert len(events2) == 1
    assert events2[0].borrower_points == F(40)


@pytest.mark.asyncio
async def test_writer_stores_exact_fractions_and_loader_replays_them(db_session):
    """Q6: the pass writer persists each point value twice — the exact
    rational in the *_frac column and the rounded display copy in the
    Numeric column — and the loader derives from the exact one, so a
    stored 1/3 comes back as 1/3, not 333333/1000000."""
    from decimal import Decimal

    from app.models import Account, Bot
    from app.services.rebalance.deal_exchange_pass import _append_event

    acct = Account(name="acct-exact", type="cex")
    db_session.add(acct)
    await db_session.flush()
    group = await _seed_group(db_session, acct.id)
    bots = [Bot(name=f"bot-x{i}", account_id=acct.id) for i in range(2)]
    db_session.add_all(bots)
    await db_session.flush()
    a, b = (bot.id for bot in bots)

    row = await _append_event(
        db_session, account_id=acct.id, group_id=group.id, cycle_id="cx",
        seq=1, kind="borrow", borrower_id=a, borrower_points=F(1, 3),
        legs=[(b, 1, F(2, 3), F(0), F(1, 3))], reverses_id=None,
        open_by_bot={}, reserved_by_bot={}, aggregate=None, events=[], derived={},
    )
    await db_session.commit()

    # The Numeric columns keep today's rounded display values...
    assert row.borrower_points == Decimal("0.333333")
    assert row.legs[0].points == Decimal("0.666667")
    assert row.legs[0].dust_created == Decimal("0.333333")
    # ...while the *_frac columns carry the exact rationals.
    assert row.borrower_points_frac == "1/3"
    assert row.legs[0].points_frac == "2/3"
    assert row.legs[0].dust_spent_frac == "0"
    assert row.legs[0].dust_created_frac == "1/3"

    # Write-time invariant (Q6 amendment): the two copies can never
    # desync — every Numeric column is exactly _dec of its *_frac twin.
    from app.services.rebalance.deal_exchange_pass import _dec

    assert row.borrower_points == _dec(F(row.borrower_points_frac))
    leg = row.legs[0]
    assert leg.points == _dec(F(leg.points_frac))
    assert leg.dust_spent == _dec(F(leg.dust_spent_frac))
    assert leg.dust_created == _dec(F(leg.dust_created_frac))

    events = await load_exchange_events(db_session, acct.id, group.id)
    assert len(events) == 1
    assert events[0].borrower_points == F(1, 3)
    assert events[0].legs[0].points == F(2, 3)
    assert events[0].legs[0].dust_created == F(1, 3)


@pytest.mark.asyncio
async def test_legacy_row_without_frac_columns_loads_numeric_values(db_session):
    """Pre-122 rows (frac NULL, incl. any written by a pre-122 binary)
    load from the Numeric columns with their stored values unchanged:
    a stored 0.333333 derives as 333333/1000000, never silently as 1/3."""
    from decimal import Decimal

    from app.models import Account, Bot

    acct = Account(name="acct-legacy", type="cex")
    db_session.add(acct)
    await db_session.flush()
    group = await _seed_group(db_session, acct.id)
    bots = [Bot(name=f"bot-l{i}", account_id=acct.id) for i in range(2)]
    db_session.add_all(bots)
    await db_session.flush()
    a, b = (bot.id for bot in bots)

    db_session.add(_event(
        acct.id, group.id, "c1", a, Decimal("0.333333"),
        [(b, 1, Decimal("0.666667"), Decimal("0"), Decimal("0.333333"))],
    ))
    await db_session.flush()

    events = await load_exchange_events(db_session, acct.id, group.id)
    assert len(events) == 1
    assert events[0].borrower_points == F(333333, 1000000)
    assert events[0].legs[0].points == F(666667, 1000000)
    assert events[0].legs[0].dust_created == F(333333, 1000000)


@pytest.mark.asyncio
async def test_load_exchange_events_empty_group(db_session):
    from app.models import Account

    acct = Account(name="acct-empty", type="cex")
    db_session.add(acct)
    await db_session.flush()
    group = await _seed_group(db_session, acct.id)
    assert await load_exchange_events(db_session, acct.id, group.id) == []
    state = await load_derived_state(db_session, acct.id, group.id, [
        Participant(bot_id=1, target_pct=40, max_deals=10, open_deals=0),
    ])
    assert state[1].effective_pct == F(40)
