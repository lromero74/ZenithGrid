"""Deal-exchange pass (Step 1b): execution against the ledger on the group tick.

DB-backed, following the adaptive-pass fixture patterns. The worked-example
group is the design's own (SYNTHESIS §5): A 40%/max10, B 10%/max5,
C 10%/max20 — A at cap borrows one slot, best-fit lender B surrenders
2 slots for exactly 4.00 points.
"""

from decimal import Decimal
from fractions import Fraction
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.models import Account, Bot, BotProduct, User
from app.models.trading import BotRebalancerGroup
from app.models.trading_activity import DealExchangeEvent, DealExchangeLeg
from app.services.rebalance import adaptive_budgets as adaptive_mod
from app.services.rebalance import deal_exchange_pass as pass_mod
from app.services.rebalance import rebalancer_gates as gates_mod
from app.services.rebalance.adaptive_budgets import reset_adaptive_pass_throttle
from app.services.rebalance.deal_exchange import LedgerEvent, Participant, derive_state
from app.services.rebalance.deal_exchange_db import load_exchange_events
from app.services.rebalance.deal_exchange_pass import run_deal_exchange_pass
from app.utils.timeutil import utcnow

F = Fraction


@pytest.fixture
def _clean_state():
    gates_mod._group_cache.clear()
    reset_adaptive_pass_throttle()
    yield
    gates_mod._group_cache.clear()
    reset_adaptive_pass_throttle()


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


async def _make_group(db, account, exchange=True, enabled=True, adaptive=False, currency="USD"):
    group = BotRebalancerGroup(
        account_id=account.id, base_currency=currency, max_total_pct=100.0,
        enabled=enabled, adaptive_enabled=adaptive, deal_exchange_enabled=exchange,
    )
    db.add(group)
    await db.flush()
    return group


async def _make_bot(db, user, account, name, target, max_deals, budget=None, strategy="macd_dca"):
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name, strategy_type=strategy,
        strategy_config={"max_concurrent_deals": max_deals},
        product_id="ETH-USD", product_ids=["ETH-USD"], is_active=True,
        budget_percentage=target if budget is None else budget,
        bot_rebalancer_enabled=True, bot_rebalancer_target_pct=target,
    )
    db.add(bot)
    await db.flush()
    db.add(BotProduct(bot_id=bot.id, product_id="ETH-USD"))
    await db.flush()
    await db.refresh(bot)
    return bot


def _exchange(aggregate=10000.0):
    exchange = MagicMock()
    exchange.calculate_market_budget = AsyncMock(return_value=aggregate)
    return exchange


def _patch_open(open_by_bot):
    return patch(
        "app.trading_engine.position_manager.get_active_positions",
        side_effect=lambda db, bot: open_by_bot.get(bot.id, []),
    )


async def _worked_group(db, email="dx-worked@example.com"):
    """A 40/10 open 10 (at cap), B 10/5 open 3, C 10/20 open 12."""
    user = await _make_user(db, email)
    account = await _make_account(db, user)
    group = await _make_group(db, account)
    a = await _make_bot(db, user, account, "A", 40.0, 10)
    b = await _make_bot(db, user, account, "B", 10.0, 5)
    c = await _make_bot(db, user, account, "C", 10.0, 20)
    await db.commit()
    return account, group, a, b, c


async def _events(db, account_id, group_id):
    # Eager-load legs (mirrors production load_exchange_events): callers
    # assert on event.legs synchronously, and a plain select leaves the
    # relationship unloaded on any row that is not already in the
    # session identity map with legs assigned — accessing it then
    # raises MissingGreenlet. That identity-map accident is what made
    # test_borrow_execution_appends_exact_planned_event flaky under
    # parallel load: it passed only while the pass-created row survived
    # in the identity map with its in-memory legs intact.
    result = await db.execute(
        select(DealExchangeEvent)
        .options(selectinload(DealExchangeEvent.legs))
        .where(
            DealExchangeEvent.account_id == account_id,
            DealExchangeEvent.group_id == group_id,
        ).order_by(DealExchangeEvent.id)
    )
    return result.scalars().all()


def _seed_borrow(db, account_id, group_id, cycle, borrower, points, legs):
    event = DealExchangeEvent(
        account_id=account_id, group_id=group_id, cycle_key=cycle, kind="borrow",
        borrower_bot_id=borrower, borrower_points=points,
    )
    event.legs = [
        DealExchangeLeg(lender_bot_id=lender, slots=slots, points=pts,
                        dust_spent=spent, dust_created=created)
        for lender, slots, pts, spent, created in legs
    ]
    db.add(event)
    return event


@pytest.mark.asyncio
async def test_borrow_execution_appends_exact_planned_event(db_session, _clean_state):
    account, group, a, b, c = await _worked_group(db_session)
    with _patch_open({a.id: [object()] * 10, b.id: [object()] * 3, c.id: [object()] * 12}):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-1")

    assert result["status"] == "completed"
    assert result["events"] == 1
    events = await _events(db_session, account.id, group.id)
    assert len(events) == 1
    event = events[0]
    assert event.kind == "borrow"
    assert event.borrower_bot_id == a.id
    assert event.borrower_points == Decimal("4.000000")
    # Per-event dust_after stays NULL: per-lender dust lives in legs +
    # derivation, never in a single event-level figure.
    assert event.dust_after is None
    assert event.payload["open_deals"][str(a.id)] == 10
    assert event.payload["reserved_aggregate"] is not None
    legs = event.legs
    assert len(legs) == 1
    assert legs[0].lender_bot_id == b.id
    assert legs[0].slots == 2
    assert legs[0].points == Decimal("4.000000")
    assert legs[0].dust_spent == 0
    assert legs[0].dust_created == 0


@pytest.mark.asyncio
async def test_giveback_appends_one_reversal_of_newest_borrow_per_cycle(db_session, _clean_state):
    account, group, a, b, c = await _worked_group(db_session, "dx-giveback@example.com")
    older = _seed_borrow(db_session, account.id, group.id, "seed-1", a.id, 4, [(b.id, 2, 4, 0, 0)])
    newer = _seed_borrow(db_session, account.id, group.id, "seed-2", a.id, 4, [(b.id, 2, 4, 0, 0)])
    await db_session.commit()
    newer_id = newer.id

    # A dropped to 9 open (< configured max 10) while holding borrowed slots.
    with _patch_open({a.id: [object()] * 9, b.id: [object()] * 3, c.id: [object()] * 12}):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-gb")

    assert result["events"] == 1
    events = await _events(db_session, account.id, group.id)
    reversals = [e for e in events if e.kind == "giveback_reversal"]
    assert len(reversals) == 1  # one give-back per borrower per cycle, not two
    reversal = reversals[0]
    assert reversal.reverses_event_id == newer_id
    assert reversal.borrower_bot_id == a.id
    assert len(reversal.legs) == 1
    assert reversal.legs[0].lender_bot_id == b.id
    assert reversal.legs[0].slots == 2
    assert reversal.legs[0].points == Decimal("4.000000")
    assert older.id != newer_id


@pytest.mark.asyncio
async def test_repeat_borrows_until_cover_exhausted(db_session, _clean_state):
    """Two borrowers at cap drain the lender's cover; a third gets nothing."""
    user = await _make_user(db_session, "dx-repeat@example.com")
    account = await _make_account(db_session, user)
    group = await _make_group(db_session, account)
    a = await _make_bot(db_session, user, account, "A", 40.0, 10)   # slice 4
    d = await _make_bot(db_session, user, account, "D", 40.0, 10)   # slice 4
    e = await _make_bot(db_session, user, account, "E", 40.0, 10)   # slice 4
    lender = await _make_bot(db_session, user, account, "L", 20.0, 10)  # slice 2, 4 spare = 8 pts
    await db_session.commit()

    open_map = {
        a.id: [object()] * 10, d.id: [object()] * 10, e.id: [object()] * 10,
        lender.id: [object()] * 6,
    }
    with _patch_open(open_map):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-repeat")

    assert result["events"] == 2
    events = await _events(db_session, account.id, group.id)
    assert sorted(ev.borrower_bot_id for ev in events) == sorted([a.id, d.id])


@pytest.mark.asyncio
async def test_pass_is_idempotent_for_same_cycle(db_session, _clean_state):
    account, group, a, b, c = await _worked_group(db_session, "dx-idem@example.com")
    open_map = {a.id: [object()] * 10, b.id: [object()] * 3, c.id: [object()] * 12}
    with _patch_open(open_map):
        first = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-x")
        second = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-x")

    assert first["events"] == 1
    assert second["status"] == "already_done"
    assert second["events"] == 0
    assert len(await _events(db_session, account.id, group.id)) == 1


@pytest.mark.asyncio
async def test_fail_closed_when_reserved_unknown(db_session, _clean_state):
    account, group, a, b, c = await _worked_group(db_session, "dx-none@example.com")
    open_map = {a.id: [object()] * 10, b.id: [object()] * 3, c.id: [object()] * 12}
    with _patch_open(open_map), patch.object(Bot, "get_reserved_balance", return_value=None):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-none")

    assert result["status"] == "skipped"
    assert result["events"] == 0
    assert await _events(db_session, account.id, group.id) == []


@pytest.mark.asyncio
async def test_fail_closed_when_reserved_aggregate_nonpositive(db_session, _clean_state):
    account, group, a, b, c = await _worked_group(db_session, "dx-zero@example.com")
    open_map = {a.id: [object()] * 10, b.id: [object()] * 3, c.id: [object()] * 12}
    with _patch_open(open_map):
        result = await run_deal_exchange_pass(
            db_session, _exchange(aggregate=0.0), account.id, "USD", cycle_id="cycle-zero")

    assert result["status"] == "skipped"
    assert result["events"] == 0
    assert await _events(db_session, account.id, group.id) == []


@pytest.mark.asyncio
async def test_disabled_group_with_open_loans_is_frozen(db_session, _clean_state):
    user = await _make_user(db_session, "dx-frozen@example.com")
    account = await _make_account(db_session, user)
    group = await _make_group(db_session, account, enabled=False)
    a = await _make_bot(db_session, user, account, "A", 40.0, 10)
    b = await _make_bot(db_session, user, account, "B", 10.0, 5)
    _seed_borrow(db_session, account.id, group.id, "seed-1", a.id, 4, [(b.id, 2, 4, 0, 0)])
    await db_session.commit()

    # A is below its configured max: an enabled group would give back here.
    with _patch_open({a.id: [object()] * 9, b.id: [object()] * 3}):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-frozen")

    assert result["status"] == "skipped"
    assert result["events"] == 0
    assert len(await _events(db_session, account.id, group.id)) == 1  # only the seed


@pytest.mark.asyncio
async def test_pass_writes_nothing_for_second_account(db_session, _clean_state):
    user = await _make_user(db_session, "dx-scope@example.com")
    acct1 = await _make_account(db_session, user, name="A1")
    acct2 = await _make_account(db_session, user, name="A2")
    group1 = await _make_group(db_session, acct1)
    group2 = await _make_group(db_session, acct2)
    a1 = await _make_bot(db_session, user, acct1, "A1bot", 40.0, 10)
    b1 = await _make_bot(db_session, user, acct1, "B1bot", 10.0, 5)
    a2 = await _make_bot(db_session, user, acct2, "A2bot", 40.0, 10)
    b2 = await _make_bot(db_session, user, acct2, "B2bot", 10.0, 5)
    _seed_borrow(db_session, acct2.id, group2.id, "seed-other", a2.id, 4, [(b2.id, 2, 4, 0, 0)])
    await db_session.commit()

    open_map = {
        a1.id: [object()] * 10, b1.id: [object()] * 3,
        a2.id: [object()] * 10, b2.id: [object()] * 3,
    }
    with _patch_open(open_map):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), acct1.id, "USD", cycle_id="cycle-scope")

    assert result["events"] == 1
    events1 = await _events(db_session, acct1.id, group1.id)
    assert len(events1) == 1 and events1[0].borrower_bot_id == a1.id
    events2 = await _events(db_session, acct2.id, group2.id)
    assert len(events2) == 1 and events2[0].cycle_key == "seed-other"  # untouched


@pytest.mark.asyncio
async def test_driver_mutual_exclusion(db_session, _clean_state):
    """Exchange-enabled group: driver runs the exchange, never adaptive.

    Flag-off group in the same scan: adaptive path only, no exchange rows.
    """
    from app.services.rebalance.adaptive_budgets import run_due_adaptive_passes

    user = await _make_user(db_session, "dx-driver@example.com")
    acct_x = await _make_account(db_session, user, name="X")
    acct_y = await _make_account(db_session, user, name="Y")
    group_x = await _make_group(db_session, acct_x, exchange=True, adaptive=True)
    group_y = await _make_group(db_session, acct_y, exchange=False, adaptive=True)
    a = await _make_bot(db_session, user, acct_x, "A", 40.0, 10)
    b = await _make_bot(db_session, user, acct_x, "B", 10.0, 5)
    c = await _make_bot(db_session, user, acct_x, "C", 10.0, 20)
    y1 = await _make_bot(db_session, user, acct_y, "Y1", 50.0, 9)
    y2 = await _make_bot(db_session, user, acct_y, "Y2", 50.0, 9)
    await db_session.commit()

    async def factory(account_id):
        return _exchange()

    open_map = {
        a.id: [object()] * 10, b.id: [object()] * 3, c.id: [object()] * 12,
        y1.id: [], y2.id: [object()] * 9,
    }
    with _patch_open(open_map), patch.object(
        adaptive_mod, "run_adaptive_budget_pass", new=AsyncMock(return_value=0)
    ) as adaptive_spy:
        await run_due_adaptive_passes(db_session, factory)

    # Adaptive ran only for the flag-off group, never for the exchange group.
    adaptive_accounts = [call.args[2] for call in adaptive_spy.await_args_list]
    assert adaptive_accounts == [acct_y.id]
    assert len(await _events(db_session, acct_x.id, group_x.id)) == 1
    assert await _events(db_session, acct_y.id, group_y.id) == []


@pytest.mark.asyncio
async def test_adaptive_pass_refuses_exchange_group(db_session, _clean_state):
    """Direct adaptive call on an exchange group is a no-op (mutual exclusion)."""
    from app.services.rebalance.adaptive_budgets import run_adaptive_budget_pass

    account, group, a, b, c = await _worked_group(db_session, "dx-guard@example.com")
    group.adaptive_enabled = True
    await db_session.commit()
    gates_mod._group_cache.clear()

    moved = await run_adaptive_budget_pass(db_session, _exchange(), account.id, "USD")
    assert moved == 0


class _FakeDiag:
    def __init__(self, constraint_name):
        self.constraint_name = constraint_name


class _FakePgOrig(Exception):
    """DBAPI-error stand-in carrying a PostgreSQL-style diag object."""

    def __init__(self, message, constraint_name=None):
        super().__init__(message)
        self.diag = _FakeDiag(constraint_name) if constraint_name else None


class _FakeAsyncpgOrig(Exception):
    """DBAPI-error stand-in carrying constraint_name as a direct attribute."""

    def __init__(self, message, constraint_name):
        super().__init__(message)
        self.constraint_name = constraint_name


def _integrity(orig):
    return IntegrityError("INSERT INTO trading.deal_exchange_events ...", {}, orig)


def test_cycle_key_conflict_classification():
    from app.services.rebalance.deal_exchange_pass import _is_cycle_key_conflict

    cycle = "uq_deal_exchange_events_cycle_key"
    cases = [
        # PostgreSQL via psycopg-style diag.
        (_FakePgOrig(f'duplicate key value violates unique constraint "{cycle}"', cycle), True),
        (_FakePgOrig(
            'insert or update on table "deal_exchange_events" violates foreign key '
            'constraint "deal_exchange_events_borrower_bot_id_fkey"',
            "deal_exchange_events_borrower_bot_id_fkey"), False),
        # PostgreSQL via asyncpg-style direct attribute.
        (_FakeAsyncpgOrig("duplicate key value", cycle), True),
        (_FakeAsyncpgOrig("foreign key violation", "deal_exchange_events_group_id_fkey"), False),
        # SQLite names no constraint; it lists the failed columns instead.
        (Exception(
            "UNIQUE constraint failed: deal_exchange_events.account_id, "
            "deal_exchange_events.group_id, deal_exchange_events.cycle_key"), True),
        (Exception("FOREIGN KEY constraint failed"), False),
        (Exception("UNIQUE constraint failed: bots.name"), False),
    ]
    for orig, expected in cases:
        assert _is_cycle_key_conflict(_integrity(orig)) is expected, orig


@pytest.mark.asyncio
async def test_append_cycle_key_conflict_still_reports_already_done(db_session, _clean_state):
    """A flush-time cycle-key conflict (concurrent tick) maps to already_done."""
    account, group, a, b, c = await _worked_group(db_session, "dx-conflict@example.com")
    err = _integrity(_FakePgOrig(
        'duplicate key value violates unique constraint "uq_deal_exchange_events_cycle_key"',
        "uq_deal_exchange_events_cycle_key"))
    open_map = {a.id: [object()] * 10, b.id: [object()] * 3, c.id: [object()] * 12}
    with _patch_open(open_map), patch.object(
        pass_mod, "_append_event", new=AsyncMock(side_effect=err)
    ):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-conflict")

    assert result["status"] == "already_done"
    assert result["reason"] == "cycle_key_conflict"
    assert result["events"] == 0


@pytest.mark.asyncio
async def test_unrelated_integrity_error_surfaces_as_failure(db_session, _clean_state):
    """An FK IntegrityError is NOT a recorded cycle: it must propagate."""
    account, group, a, b, c = await _worked_group(db_session, "dx-fk@example.com")
    account_id, group_id = account.id, group.id
    err = _integrity(_FakePgOrig(
        'insert or update on table "deal_exchange_events" violates foreign key '
        'constraint "deal_exchange_events_borrower_bot_id_fkey"',
        "deal_exchange_events_borrower_bot_id_fkey"))
    open_map = {a.id: [object()] * 10, b.id: [object()] * 3, c.id: [object()] * 12}
    with _patch_open(open_map), patch.object(
        pass_mod, "_append_event", new=AsyncMock(side_effect=err)
    ):
        with pytest.raises(IntegrityError):
            await run_deal_exchange_pass(
                db_session, _exchange(), account_id, "USD", cycle_id="cycle-fk")

    assert await _events(db_session, account_id, group_id) == []


@pytest.mark.asyncio
async def test_real_sqlite_cycle_key_conflict_reports_already_done(db_session, _clean_state):
    """Genuine SQLite unique conflict on cycle_key, raced past the pre-check."""
    account, group, a, b, c = await _worked_group(db_session, "dx-race@example.com")
    account_id, group_id = account.id, group.id
    real_load = pass_mod.load_exchange_events

    async def load_then_seed(db, account_id, group_id):
        events = await real_load(db, account_id, group_id)
        # A concurrent tick's row, pending in this session: invisible to
        # the loaded events and (patched) pre-check, hit at flush time.
        conflict = DealExchangeEvent(
            account_id=account_id, group_id=group_id,
            cycle_key=f"cycle-race:001:borrow:{a.id}", kind="borrow",
            borrower_bot_id=c.id, borrower_points=Decimal("0.5"),
        )
        conflict.legs = []
        db.add(conflict)
        return events

    open_map = {a.id: [object()] * 10, b.id: [object()] * 3, c.id: [object()] * 12}
    with _patch_open(open_map), patch.object(
        pass_mod, "load_exchange_events", side_effect=load_then_seed
    ), patch.object(pass_mod, "_existing_cycle_keys", new=AsyncMock(return_value=[])):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account_id, "USD", cycle_id="cycle-race")

    assert result["status"] == "already_done"
    assert result["reason"] == "cycle_key_conflict"
    assert await _events(db_session, account_id, group_id) == []


@pytest.mark.asyncio
async def test_pass_replay_matches_persisted_rows_nonterminating_slice(db_session, _clean_state):
    """Replay-equality: the pass's in-cycle derivation must be computed from
    the STORED values, so it equals derive_state over the persisted rows
    exactly — here with slice 10/3. (Since Q6 / migration 122 the stored
    values are the exact rationals in the *_frac columns; the
    Numeric(12,6) columns are display copies.)"""
    user = await _make_user(db_session, "dx-rounding@example.com")
    account = await _make_account(db_session, user)
    group = await _make_group(db_session, account)
    a = await _make_bot(db_session, user, account, "A", 10.0, 3)   # slice 10/3
    d = await _make_bot(db_session, user, account, "D", 10.0, 3)   # slice 10/3
    lender = await _make_bot(db_session, user, account, "L", 10.0, 5)  # slice 2
    await db_session.commit()

    open_map = {a.id: [object()] * 3, d.id: [object()] * 3, lender.id: []}
    with _patch_open(open_map):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-round")

    assert result["status"] == "completed"
    assert result["events"] == 2
    rows = await _events(db_session, account.id, group.id)
    assert len(rows) == 2
    # The second event's payload snapshots the derived state it was
    # planned against: the pass's own replay after the first append.
    snapshot = rows[1].payload["derived"]
    participants = [
        Participant(bot_id=bot.id, target_pct=F(str(float(bot.bot_rebalancer_target_pct))),
                    max_deals=bot.strategy_config["max_concurrent_deals"],
                    open_deals=len(open_map[bot.id]))
        for bot in (a, d, lender)
    ]
    persisted = derive_state(
        (await load_exchange_events(db_session, account.id, group.id))[:1], participants)
    for bot_id, state in persisted.items():
        snap = snapshot[str(bot_id)]
        assert F(snap["effective_pct"]) == state.effective_pct
        assert F(snap["dust_balance"]) == state.dust_balance
        assert snap["net_borrowed_slots"] == state.net_borrowed_slots


@pytest.mark.asyncio
async def test_persisted_dust_funds_zero_slot_loan_gpt_precision_case(db_session, _clean_state):
    """Committee Q6 precision case (external review, Dec 20, 2026):
    A(target 1, max 3, open 3), B(2, 3, 2), C(1, 3, 3). A borrows one
    slot from B: B surrenders 2/3 pts, A is credited 1/3, and B holds
    1/3 dust. C, also at cap, then borrows against that dust alone —
    a zero-slot loan (SYNTHESIS §4: a lend whose need is fully met by
    dust surrenders zero deals). The dust must survive persistence
    EXACTLY: at Numeric(12,6) the stored 0.333333 is less than 1/3,
    the loan was denied, and the stored replay broke conservation
    (sum eff + sum dust = 3.999999 != 4)."""
    user = await _make_user(db_session, "dx-dust-gpt@example.com")
    account = await _make_account(db_session, user)
    group = await _make_group(db_session, account)
    a = await _make_bot(db_session, user, account, "A", 1.0, 3)
    b = await _make_bot(db_session, user, account, "B", 2.0, 3)
    c = await _make_bot(db_session, user, account, "C", 1.0, 3)
    await db_session.commit()

    open_map = {a.id: [object()] * 3, b.id: [object()] * 2, c.id: [object()] * 3}
    with _patch_open(open_map):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-dust")

    assert result["status"] == "completed"
    assert result["events"] == 2  # A's borrow + C's dust-funded zero-slot loan
    events = await load_exchange_events(db_session, account.id, group.id)
    assert len(events) == 2
    first, second = events
    assert first.borrower_bot_id == a.id and first.borrower_points == F(1, 3)
    assert first.legs[0].lender_bot_id == b.id
    assert first.legs[0].slots == 1 and first.legs[0].points == F(2, 3)
    assert first.legs[0].dust_created == F(1, 3)
    assert second.borrower_bot_id == c.id and second.borrower_points == F(1, 3)
    assert second.legs[0].lender_bot_id == b.id
    assert second.legs[0].slots == 0 and second.legs[0].points == 0
    assert second.legs[0].dust_spent == F(1, 3)

    participants = [
        Participant(bot_id=bot.id, target_pct=F(str(float(bot.bot_rebalancer_target_pct))),
                    max_deals=bot.strategy_config["max_concurrent_deals"],
                    open_deals=len(open_map[bot.id]))
        for bot in (a, b, c)
    ]
    derived = derive_state(events, participants)
    assert derived[b.id].dust_balance == 0  # the dust was spent, exactly
    total = sum(s.effective_pct for s in derived.values()) \
        + sum(s.dust_balance for s in derived.values())
    assert total == F(4)  # conservation exact against configured targets


async def _recall_group(db, email):
    """N at cap needs a slot; L lent all 10 of its slots to H in one seed
    borrow; H (open 10, effective 11) holds that borrowed slot idle."""
    user = await _make_user(db, email)
    account = await _make_account(db, user)
    group = await _make_group(db, account)
    needy = await _make_bot(db, user, account, "N", 40.0, 10)
    holder = await _make_bot(db, user, account, "H", 40.0, 10)
    lender = await _make_bot(db, user, account, "L", 40.0, 10)
    # Two borrow events (net +2, effective 12) with legs covering all
    # 10 of the lender's slots, so the lender is tapped out and the
    # holder (open 10) has two spare, one beyond the standby.
    seed = _seed_borrow(db, account.id, group.id, "seed-1", holder.id, 4,
                        [(lender.id, 5, 20, 0, 0)])
    _seed_borrow(db, account.id, group.id, "seed-2", holder.id, 4,
                 [(lender.id, 5, 20, 0, 0)])
    await db.commit()
    return account, group, needy, holder, lender, seed


@pytest.mark.asyncio
async def test_idle_handback_frees_slot_for_needy_bot(db_session, _clean_state):
    account, group, needy, holder, lender, seed = await _recall_group(
        db_session, "dx-recall@example.com")
    # The reversal targets the NEWEST seed borrow (LIFO), not the first.
    seed_id = (await _events(db_session, account.id, group.id))[-1].id
    open_map = {needy.id: [object()] * 10, holder.id: [object()] * 10, lender.id: []}
    with _patch_open(open_map):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-recall")

    # The holder hands its idle borrowed slot back to the lender first,
    # then the needy bot borrows it, in the same cycle. Without the idle
    # handback the tapped-out lender leaves the needy bot with nothing.
    assert result["events"] == 2
    events = (await _events(db_session, account.id, group.id))[2:]
    assert events[0].kind == "giveback_reversal"
    assert events[0].borrower_bot_id == holder.id
    assert events[0].reverses_event_id == seed_id
    assert events[1].kind == "borrow"
    assert events[1].borrower_bot_id == needy.id
    assert events[1].legs[0].lender_bot_id == lender.id


@pytest.mark.asyncio
async def test_idle_handback_even_without_a_needy_bot(db_session, _clean_state):
    account, group, needy, holder, lender, _seed = await _recall_group(
        db_session, "dx-norecall@example.com")
    # Nobody is at its cap, but the holder's borrowed slot is still idle:
    # it hands back to the lender anyway (one per cycle).
    open_map = {needy.id: [object()] * 5, holder.id: [object()] * 10, lender.id: []}
    with _patch_open(open_map):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-norecall")
    assert result["events"] == 1
    new_events = (await _events(db_session, account.id, group.id))[2:]
    assert new_events[0].kind == "giveback_reversal"
    assert new_events[0].borrower_bot_id == holder.id


@pytest.mark.asyncio
async def test_idle_handback_precedes_direct_borrow(db_session, _clean_state):
    account, group, needy, holder, lender, _seed = await _recall_group(
        db_session, "dx-spare@example.com")
    # The lender gave up only 4 of its 10 slots in this variant: the
    # holder still hands its idle slot back first, then the needy bot
    # borrows from the lender's spare — give-backs always run first.
    events = await _events(db_session, account.id, group.id)
    for event in events:
        event.legs[0].slots = 2
        event.legs[0].points = Decimal("8.000000")
    await db_session.commit()
    open_map = {needy.id: [object()] * 10, holder.id: [object()] * 10, lender.id: []}
    with _patch_open(open_map):
        result = await run_deal_exchange_pass(
            db_session, _exchange(), account.id, "USD", cycle_id="cycle-spare")
    assert result["events"] == 2
    new_events = (await _events(db_session, account.id, group.id))[2:]
    assert new_events[0].kind == "giveback_reversal"
    assert new_events[0].borrower_bot_id == holder.id
    assert new_events[1].kind == "borrow"
    assert new_events[1].borrower_bot_id == needy.id


def test_derive_state_ignores_unknown_event_kind():
    participants = [Participant(bot_id=1, target_pct=40, max_deals=10, open_deals=0)]
    future = LedgerEvent(id=1, kind="future_kind", borrower_bot_id=1, borrower_points=F(4))
    state = derive_state([future], participants)
    assert state[1].effective_pct == F(40)
    assert state[1].net_borrowed_slots == 0
