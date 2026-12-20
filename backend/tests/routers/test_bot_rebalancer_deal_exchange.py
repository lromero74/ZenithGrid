"""
Step 1d: deal-exchange fields on GET /api/bots/rebalancer + the ledger GET.

The GET gains, per group, the deal_exchange_enabled flag and, per bot, the
derived exchange figures from the ONE derivation
(app.services.rebalance.deal_exchange.derive_state): net borrowed slots
(signed), effective % with its derivation inputs (points gained /
surrendered, dust balance), and configured/effective max deals. Dormant
groups/bots report the identity (net 0, effective == configured, dust 0);
a figure that cannot be computed is null, never a fabricated number.

The ledger endpoint (GET /api/bots/rebalancer/ledger) is paginated and
account_id-scoped: an account never sees another account's events.
"""

from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.bot_routers.bot_rebalancer_router import (
    get_deal_exchange_ledger,
    get_rebalancer_state,
)
from app.models import Account, Bot, BotRebalancerGroup, User
from app.models.trading_activity import DealExchangeEvent, DealExchangeLeg
from app.utils.timeutil import utcnow


_DUMMY_HASH = "x" * 8


def _make_user(db_session, email="dealx@example.com"):
    user = User(
        email=email,
        hashed_password=_DUMMY_HASH,
        is_active=True,
        is_superuser=False,
        created_at=utcnow(),
    )
    db_session.add(user)
    return user


async def _make_account(db_session, user, name="DealX Account"):
    account = Account(
        user_id=user.id, name=name, type="paper", is_active=True,
        created_at=utcnow(),
    )
    db_session.add(account)
    await db_session.flush()
    return account


async def _make_bot(db_session, user, account_id, name, target_pct, max_deals):
    bot = Bot(
        user_id=user.id,
        account_id=account_id,
        name=name,
        strategy_type="indicator_based",
        strategy_config={"max_concurrent_deals": max_deals},
        product_id="BTC-USD",
        product_ids=["BTC-USD"],
        is_active=False,
        budget_percentage=5.0,
        bot_rebalancer_enabled=True,
        bot_rebalancer_target_pct=target_pct,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db_session.add(bot)
    await db_session.flush()
    return bot


async def _make_group(db_session, account_id, enabled=True):
    group = BotRebalancerGroup(
        account_id=account_id, base_currency="USD",
        deal_exchange_enabled=enabled,
    )
    db_session.add(group)
    await db_session.flush()
    return group


def _event(account_id, group_id, cycle, borrower, points, legs, kind="borrow",
           reverses=None):
    event = DealExchangeEvent(
        account_id=account_id, group_id=group_id, cycle_key=cycle, kind=kind,
        borrower_bot_id=borrower, borrower_points=Decimal(str(points)),
        reverses_event_id=reverses,
    )
    event.legs = [
        DealExchangeLeg(
            lender_bot_id=lender, slots=slots, points=Decimal(str(pts)),
            dust_spent=Decimal(str(spent)), dust_created=Decimal(str(created)),
        )
        for lender, slots, pts, spent, created in legs
    ]
    return event


async def _worked_example(db_session):
    """A (40%%, max 10) borrows one slot; B (10%%, max 5) lends 2 slots.

    The design's worked example: effective percentages land at 44 / 6 / 10
    for A / B / C (C: 10%%, max 20, untouched).
    """
    user = _make_user(db_session)
    await db_session.flush()
    account = await _make_account(db_session, user)
    group = await _make_group(db_session, account.id)
    a = await _make_bot(db_session, user, account.id, "A", 40.0, 10)
    b = await _make_bot(db_session, user, account.id, "B", 10.0, 5)
    c = await _make_bot(db_session, user, account.id, "C", 10.0, 20)
    db_session.add(_event(account.id, group.id, "c1", a.id, 4, [(b.id, 2, 4, 0, 0)]))
    await db_session.flush()
    return user, account, group, a, b, c


def _usd_group(result):
    groups = {g["base_currency"]: g for g in result}
    return groups["USD"]


def _bots_by_name(group):
    return {b["name"]: b for b in group["bots"]}


class TestGetRebalancerDealExchangeFields:
    @pytest.mark.asyncio
    async def test_worked_example_effective_percentages(self, db_session):
        user, account, _group, _a, _b, _c = await _worked_example(db_session)
        result = await get_rebalancer_state(account.id, db_session, user)
        group = _usd_group(result)
        assert group["deal_exchange_enabled"] is True
        bots = _bots_by_name(group)

        a = bots["A"]
        assert a["deal_exchange_net_slots"] == 1
        assert a["deal_exchange_points_gained"] == pytest.approx(4.0)
        assert a["deal_exchange_points_surrendered"] == pytest.approx(0.0)
        assert a["deal_exchange_dust_balance"] == pytest.approx(0.0)
        assert a["deal_exchange_effective_pct"] == pytest.approx(44.0)
        assert a["configured_max_deals"] == 10
        assert a["effective_max_deals"] == 11

        b = bots["B"]
        assert b["deal_exchange_net_slots"] == -2
        assert b["deal_exchange_points_gained"] == pytest.approx(0.0)
        assert b["deal_exchange_points_surrendered"] == pytest.approx(4.0)
        assert b["deal_exchange_effective_pct"] == pytest.approx(6.0)
        assert b["configured_max_deals"] == 5
        assert b["effective_max_deals"] == 3

        c = bots["C"]
        assert c["deal_exchange_net_slots"] == 0
        assert c["deal_exchange_effective_pct"] == pytest.approx(10.0)
        assert c["deal_exchange_dust_balance"] == pytest.approx(0.0)
        assert c["effective_max_deals"] == 20

    @pytest.mark.asyncio
    async def test_giveback_reversal_restores_identity(self, db_session):
        user, account, group, a, b, _c = await _worked_example(db_session)
        borrow = (
            await db_session.execute(
                DealExchangeEvent.__table__.select().limit(1)
            )
        )
        borrow_id = borrow.first()[0]
        # Give-back: B's 2 slots / 4 points restored in full, no dust moved.
        db_session.add(_event(
            account.id, group.id, "c2", a.id, 4, [(b.id, 2, 4, 0, 0)],
            kind="giveback_reversal", reverses=borrow_id,
        ))
        await db_session.flush()

        result = await get_rebalancer_state(account.id, db_session, user)
        bots = _bots_by_name(_usd_group(result))
        assert bots["A"]["deal_exchange_net_slots"] == 0
        assert bots["A"]["deal_exchange_effective_pct"] == pytest.approx(40.0)
        assert bots["B"]["deal_exchange_net_slots"] == 0
        assert bots["B"]["deal_exchange_effective_pct"] == pytest.approx(10.0)

    @pytest.mark.asyncio
    async def test_dust_from_over_cover_is_reported(self, db_session):
        user = _make_user(db_session)
        await db_session.flush()
        account = await _make_account(db_session, user)
        group = await _make_group(db_session, account.id)
        a = await _make_bot(db_session, user, account.id, "A", 40.0, 10)
        b = await _make_bot(db_session, user, account.id, "B", 10.0, 5)
        # B's slice is 2: covering A's 4-point slice with 3 slots (6 points)
        # over-covers by 2, which becomes B's dust.
        db_session.add(_event(account.id, group.id, "c1", a.id, 4, [(b.id, 3, 6, 0, 2)]))
        await db_session.flush()

        result = await get_rebalancer_state(account.id, db_session, user)
        bots = _bots_by_name(_usd_group(result))
        assert bots["B"]["deal_exchange_net_slots"] == -3
        assert bots["B"]["deal_exchange_dust_balance"] == pytest.approx(2.0)
        assert bots["B"]["deal_exchange_effective_pct"] == pytest.approx(4.0)
        assert bots["A"]["deal_exchange_effective_pct"] == pytest.approx(44.0)

    @pytest.mark.asyncio
    async def test_no_group_reports_identity_and_flag_off(self, db_session):
        user = _make_user(db_session)
        await db_session.flush()
        account = await _make_account(db_session, user)
        await _make_bot(db_session, user, account.id, "Solo", 25.0, 4)

        result = await get_rebalancer_state(account.id, db_session, user)
        group = _usd_group(result)
        assert group["deal_exchange_enabled"] is False
        bot = group["bots"][0]
        assert bot["deal_exchange_net_slots"] == 0
        assert bot["deal_exchange_effective_pct"] == pytest.approx(25.0)
        assert bot["deal_exchange_dust_balance"] == pytest.approx(0.0)
        assert bot["configured_max_deals"] == 4
        assert bot["effective_max_deals"] == 4

    @pytest.mark.asyncio
    async def test_flag_off_group_with_no_events_reports_identity(self, db_session):
        user = _make_user(db_session)
        await db_session.flush()
        account = await _make_account(db_session, user)
        await _make_group(db_session, account.id, enabled=False)
        await _make_bot(db_session, user, account.id, "Solo", 25.0, 4)

        result = await get_rebalancer_state(account.id, db_session, user)
        group = _usd_group(result)
        assert group["deal_exchange_enabled"] is False
        bot = group["bots"][0]
        assert bot["deal_exchange_net_slots"] == 0
        assert bot["deal_exchange_effective_pct"] == pytest.approx(25.0)

    @pytest.mark.asyncio
    async def test_derivation_failure_reports_nulls_not_fabricated_numbers(
        self, db_session, monkeypatch
    ):
        """Synthesis §9: a figure that cannot be computed is null.

        If the group's ledger derivation raises, the GET still serves the
        group (flag included) but every derived figure is null — never a
        fabricated identity that would hide the failure.
        """
        user = _make_user(db_session)
        await db_session.flush()
        account = await _make_account(db_session, user)
        await _make_group(db_session, account.id)
        await _make_bot(db_session, user, account.id, "Solo", 25.0, 4)

        async def _boom(*args, **kwargs):
            raise RuntimeError("ledger unreadable")

        monkeypatch.setattr(
            "app.bot_routers.bot_rebalancer_router.load_derived_state", _boom)

        result = await get_rebalancer_state(account.id, db_session, user)
        group = _usd_group(result)
        assert group["deal_exchange_enabled"] is True
        dumped = group["bots"][0]
        assert dumped["deal_exchange_effective_pct"] is None
        assert dumped["deal_exchange_net_slots"] is None
        assert dumped["deal_exchange_points_gained"] is None
        assert dumped["deal_exchange_points_surrendered"] is None
        assert dumped["deal_exchange_dust_balance"] is None
        assert dumped["effective_max_deals"] is None
        assert dumped["configured_max_deals"] == 4


class TestDealExchangeLedgerEndpoint:
    @pytest.mark.asyncio
    async def test_lists_events_with_legs_newest_first(self, db_session):
        user, account, group, a, b, _c = await _worked_example(db_session)
        db_session.add(_event(
            account.id, group.id, "c2", a.id, 4, [(b.id, 2, 4, 0, 0)],
            kind="giveback_reversal",
        ))
        await db_session.flush()

        page = await get_deal_exchange_ledger(account.id, db_session, user, limit=50, offset=0)
        assert page["total"] == 2
        assert page["limit"] == 50
        assert page["offset"] == 0
        kinds = [e["kind"] for e in page["events"]]
        assert kinds == ["giveback_reversal", "borrow"]  # newest first
        borrow = page["events"][1]
        assert borrow["group_id"] == group.id
        assert borrow["base_currency"] == "USD"
        assert borrow["borrower_bot_id"] == a.id
        assert borrow["borrower_points"] == pytest.approx(4.0)
        assert borrow["legs"] == [{
            "lender_bot_id": b.id, "slots": 2, "points": pytest.approx(4.0),
            "dust_spent": pytest.approx(0.0), "dust_created": pytest.approx(0.0),
        }]

    @pytest.mark.asyncio
    async def test_pagination_slices_and_reports_total(self, db_session):
        user, account, group, a, b, _c = await _worked_example(db_session)
        for i in range(3):
            db_session.add(_event(
                account.id, group.id, f"cx{i}", a.id, 4, [(b.id, 2, 4, 0, 0)],
            ))
        await db_session.flush()

        first = await get_deal_exchange_ledger(
            account.id, db_session, user, limit=2, offset=0)
        second = await get_deal_exchange_ledger(
            account.id, db_session, user, limit=2, offset=2)
        assert first["total"] == 4
        assert len(first["events"]) == 2
        assert len(second["events"]) == 2
        ids = [e["id"] for e in first["events"] + second["events"]]
        assert len(set(ids)) == 4
        assert ids == sorted(ids, reverse=True)

    @pytest.mark.asyncio
    async def test_group_filter_restricts_to_one_group(self, db_session):
        user, account, group, a, b, _c = await _worked_example(db_session)
        other = BotRebalancerGroup(account_id=account.id, base_currency="EUR")
        db_session.add(other)
        await db_session.flush()
        db_session.add(_event(account.id, other.id, "e1", a.id, 4, [(b.id, 2, 4, 0, 0)]))
        await db_session.flush()

        page = await get_deal_exchange_ledger(
            account.id, db_session, user, group_id=group.id, limit=50, offset=0)
        assert page["total"] == 1
        assert page["events"][0]["group_id"] == group.id

    @pytest.mark.asyncio
    async def test_other_account_events_never_leak(self, db_session):
        user, account, _group, _a, _b, _c = await _worked_example(db_session)
        other_user = _make_user(db_session, email="other@example.com")
        await db_session.flush()
        other_account = await _make_account(db_session, other_user, name="Other")
        other_group = await _make_group(db_session, other_account.id)
        ob = await _make_bot(db_session, other_user, other_account.id, "OB", 10.0, 5)
        db_session.add(_event(
            other_account.id, other_group.id, "c1", ob.id, 9, [(ob.id, 1, 9, 0, 0)],
        ))
        # Poison row: the other account's id but this account's group id.
        db_session.add(_event(
            other_account.id, _group.id, "c9", ob.id, 9, [(ob.id, 1, 9, 0, 0)],
        ))
        await db_session.flush()

        page = await get_deal_exchange_ledger(account.id, db_session, user, limit=50, offset=0)
        assert page["total"] == 1
        assert page["events"][0]["borrower_points"] == pytest.approx(4.0)

    @pytest.mark.asyncio
    async def test_inaccessible_account_is_404(self, db_session):
        user, account, _group, _a, _b, _c = await _worked_example(db_session)
        stranger = _make_user(db_session, email="stranger@example.com")
        await db_session.flush()
        with pytest.raises(HTTPException) as exc:
            await get_deal_exchange_ledger(account.id, db_session, stranger, limit=50, offset=0)
        assert exc.value.status_code == 404
