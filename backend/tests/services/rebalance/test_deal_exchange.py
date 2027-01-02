"""Deal-exchange engine: pure slice/cover/dust/give-back math + derivation.

Design of record: docs/planning/deal-exchange-rebalancing/
(DECISIONS.md rulings win over SYNTHESIS.md; ledger model per SYNTHESIS §8,
exchange math per member-b.md as amended by the Q1 best-fit ruling).

All arithmetic is exact rational (Fraction) — conservation is asserted
with ==, never approx.
"""

import random
from fractions import Fraction

import pytest

from app.services.rebalance.deal_exchange import (
    BorrowPlan,
    DerivedState,
    LedgerEvent,
    LedgerLeg,
    Participant,
    derive_state,
    plan_borrow,
    plan_giveback,
    slice_points,
)

F = Fraction


def _p(bot_id, target, max_deals, open_deals, net=0):
    return Participant(
        bot_id=bot_id, target_pct=target, max_deals=max_deals,
        open_deals=open_deals, net_borrowed_slots=net,
    )


def _worked_example():
    """member-b §5 / synthesis §5: group $10,000; A 40/10, B 10/5, C 10/20."""
    return [
        _p(1, 40, 10, 10),   # A at cap
        _p(2, 10, 5, 3),     # B spare 2
        _p(3, 10, 20, 12),   # C spare 8 (most available, worst fit)
    ]


class TestSliceMath:
    def test_slice_points_is_target_over_max(self):
        assert slice_points(_p(1, 40, 10, 0)) == F(4)
        assert slice_points(_p(2, 10, 5, 0)) == F(2)
        assert slice_points(_p(3, 10, 20, 0)) == F(1, 2)

    def test_slice_points_zero_max_sits_out(self):
        assert slice_points(_p(1, 40, 0, 0)) is None

    def test_slice_points_zero_target_sits_out(self):
        assert slice_points(_p(1, 0, 10, 0)) is None


class TestPlanBorrow:
    def test_borrow_best_fit_worked_example(self):
        # Best-fit (ruling Q1): B lends 2 slots exactly; most-available-first
        # would have taken 8 slots from C for the same 4.00 points.
        plan = plan_borrow(_worked_example(), borrower_id=1, dust_balances={})
        assert plan is not None
        assert plan.borrower_bot_id == 1
        assert plan.borrower_points == F(4)
        assert len(plan.legs) == 1
        leg = plan.legs[0]
        assert leg.lender_bot_id == 2
        assert leg.slots == 2
        assert leg.points == F(4)
        assert leg.dust_spent == F(0)
        assert leg.dust_created == F(0)

    def test_borrow_worked_example_derived_effective_pcts(self):
        participants = _worked_example()
        plan = plan_borrow(participants, borrower_id=1, dust_balances={})
        state = derive_state([plan.to_event(1)], participants)
        assert state[1].effective_pct == F(44)
        assert state[2].effective_pct == F(6)
        assert state[3].effective_pct == F(10)
        assert state[1].net_borrowed_slots == 1
        assert state[2].net_borrowed_slots == -2
        assert state[3].net_borrowed_slots == 0

    def test_borrow_exact_cover_equal_slices(self):
        participants = [_p(1, 20, 10, 10), _p(2, 20, 10, 4)]
        plan = plan_borrow(participants, borrower_id=1, dust_balances={})
        assert plan is not None
        assert plan.borrower_points == F(2)
        assert [(leg.lender_bot_id, leg.slots, leg.points) for leg in plan.legs] == [(2, 1, F(2))]
        assert plan.legs[0].dust_created == F(0)

    def test_borrow_over_cover_creates_dust(self):
        # Borrower slice 3.00, lender slice 2.00: 2 slots surrendered (4.00),
        # borrower credited exactly 3.00, 1.00 over-cover is lender dust.
        participants = [_p(1, 30, 10, 10), _p(2, 20, 10, 5)]
        plan = plan_borrow(participants, borrower_id=1, dust_balances={})
        assert plan is not None
        assert plan.borrower_points == F(3)
        leg = plan.legs[0]
        assert leg.slots == 2
        assert leg.points == F(4)
        assert leg.dust_created == F(1)
        state = derive_state([plan.to_event(1)], participants)
        assert state[2].dust_balance == F(1)
        assert state[2].effective_pct == F(16)
        assert state[1].effective_pct == F(33)

    def test_borrow_under_cover_returns_none(self):
        # Total spare contribution (1 slot x 2.00) < borrower slice 4.00.
        participants = [_p(1, 40, 10, 10), _p(2, 10, 5, 4), _p(3, 10, 20, 20)]
        assert plan_borrow(participants, borrower_id=1, dust_balances={}) is None

    def test_borrow_requires_borrower_at_effective_cap(self):
        participants = [_p(1, 40, 10, 9), _p(2, 10, 5, 3)]
        assert plan_borrow(participants, borrower_id=1, dust_balances={}) is None

    def test_borrow_eligibility_counts_net_borrowed_slots(self):
        # Already borrowed 1: effective cap is 11. At 11 open it may borrow
        # again; at 10 open it may not.
        at_cap = [_p(1, 40, 10, 11, net=1), _p(2, 10, 5, 3)]
        below = [_p(1, 40, 10, 10, net=1), _p(2, 10, 5, 3)]
        assert plan_borrow(at_cap, borrower_id=1, dust_balances={}) is not None
        assert plan_borrow(below, borrower_id=1, dust_balances={}) is None

    def test_borrow_never_lends_borrowed_slots(self):
        # Lender B holds a borrowed slot (net +1, allowance 6) but its
        # configured spare is max - open = 0: it cannot lend slot capacity.
        participants = [_p(1, 40, 10, 10), _p(2, 10, 5, 5, net=1)]
        assert plan_borrow(participants, borrower_id=1, dust_balances={}) is None

    def test_borrow_lender_never_lends_below_open(self):
        # Net lender: allowance 3 (lent 2 already), open 3. Configured spare
        # reads 5 - 3 = 2, but lending any slot would strand an open deal.
        participants = [_p(1, 40, 10, 10), _p(2, 10, 5, 3, net=-2)]
        assert plan_borrow(participants, borrower_id=1, dust_balances={}) is None

    def test_borrow_dust_spent_first_on_next_lend(self):
        # Lender has 1.00 dust and slice 2.00; need 3.00 -> dust first,
        # then 1 slot (2.00): contribution 3.00 exact, no new dust.
        participants = [_p(1, 30, 10, 10), _p(2, 20, 10, 5)]
        plan = plan_borrow(participants, borrower_id=1, dust_balances={2: F(1)})
        assert plan is not None
        leg = plan.legs[0]
        assert leg.dust_spent == F(1)
        assert leg.slots == 1
        assert leg.points == F(2)
        assert leg.dust_created == F(0)

    def test_borrow_dust_alone_can_cover(self):
        # Synthesis §4: a lend fully met by dust surrenders zero deals.
        participants = [_p(1, 30, 10, 10), _p(2, 20, 10, 10)]
        plan = plan_borrow(participants, borrower_id=1, dust_balances={2: F(3)})
        assert plan is not None
        leg = plan.legs[0]
        assert leg.slots == 0
        assert leg.dust_spent == F(3)
        assert leg.points == F(0)

    def test_borrow_combines_lenders_when_no_single_covers(self):
        # Borrower slice 10.00; L1 contributes 4.00, L2 contributes 6.00.
        participants = [_p(1, 50, 5, 5), _p(2, 10, 5, 3), _p(3, 30, 10, 8)]
        plan = plan_borrow(participants, borrower_id=1, dust_balances={})
        assert plan is not None
        assert plan.borrower_points == F(10)
        covered = sum(leg.dust_spent + leg.points - leg.dust_created for leg in plan.legs)
        assert covered == F(10)
        assert {leg.lender_bot_id for leg in plan.legs} == {2, 3}

    def test_borrow_sitting_out_bots_neither_borrow_nor_lend(self):
        participants = [_p(1, 0, 10, 10), _p(2, 20, 10, 0)]
        assert plan_borrow(participants, borrower_id=1, dust_balances={}) is None
        participants = [_p(1, 40, 10, 10), _p(2, 0, 10, 0), _p(3, 20, 0, 0)]
        assert plan_borrow(participants, borrower_id=1, dust_balances={}) is None


def _borrow_event(event_id, borrower, points, legs):
    return LedgerEvent(
        id=event_id, kind="borrow", borrower_bot_id=borrower,
        borrower_points=F(points),
        legs=tuple(
            LedgerLeg(
                lender_bot_id=lender, slots=slots, points=F(pts),
                dust_spent=F(spent), dust_created=F(created),
            )
            for lender, slots, pts, spent, created in legs
        ),
    )


class TestPlanGiveBack:
    def test_giveback_reverses_newest_first_one_slot_only(self):
        older = _borrow_event(1, 1, 4, [(2, 2, 4, 0, 0)])
        newer = _borrow_event(2, 1, 4, [(3, 8, 4, 0, 0)])
        plan = plan_giveback([older, newer], borrower_open=10,
                             borrower_configured_max=10, dust_balances={})
        # borrower_open == configured max would block; use open below max.
        assert plan is None
        plan = plan_giveback([older, newer], borrower_open=9,
                             borrower_configured_max=10, dust_balances={})
        assert plan is not None
        assert plan.reverses_event_id == 2  # newest only: exactly one slot
        assert plan.borrower_points == F(4)
        assert [(leg.lender_bot_id, leg.slots_restored) for leg in plan.legs] == [(3, 8)]

    def test_giveback_trigger_open_at_configured_max_returns_none(self):
        event = _borrow_event(1, 1, 4, [(2, 2, 4, 0, 0)])
        plan = plan_giveback([event], borrower_open=10,
                             borrower_configured_max=10, dust_balances={})
        assert plan is None

    def test_giveback_trigger_idle_above_configured_max(self):
        # One spare stands by: 10 configured + 3 borrowed = 13 allowed.
        # At 11 open, two slots are spare — one hands back. At 12 open
        # exactly one spare stands by — nothing hands back. At the
        # allowance itself, nothing hands back either.
        event = _borrow_event(1, 1, 4, [(2, 2, 4, 0, 0)])
        plan = plan_giveback([event], borrower_open=11,
                             borrower_configured_max=10, dust_balances={},
                             borrower_net_borrowed_slots=3)
        assert plan is not None
        for open_deals in (12, 13):
            plan = plan_giveback([event], borrower_open=open_deals,
                                 borrower_configured_max=10, dust_balances={},
                                 borrower_net_borrowed_slots=3)
            assert plan is None, open_deals

    def test_giveback_trigger_no_borrowed_slots_returns_none(self):
        plan = plan_giveback([], borrower_open=3,
                             borrower_configured_max=10, dust_balances={})
        assert plan is None

    def test_giveback_legs_largest_points_first(self):
        event = _borrow_event(1, 1, 10, [(2, 2, 4, 0, 0), (3, 2, 6, 0, 0)])
        plan = plan_giveback([event], borrower_open=4,
                             borrower_configured_max=5, dust_balances={})
        assert plan is not None
        assert [leg.lender_bot_id for leg in plan.legs] == [3, 2]
        assert [leg.points_restored for leg in plan.legs] == [F(6), F(4)]

    def test_giveback_exact_reversal_restores_config(self):
        participants = _worked_example()
        plan = plan_borrow(participants, borrower_id=1, dust_balances={})
        borrow = plan.to_event(1)
        state = derive_state([borrow], participants)
        dust = {b: state[b].dust_balance for b in state}
        give = plan_giveback([borrow], borrower_open=10,
                             borrower_configured_max=10, dust_balances=dust)
        assert give is None  # open == configured max: no idle borrowed slot
        give = plan_giveback([borrow], borrower_open=9,
                             borrower_configured_max=10, dust_balances=dust)
        assert give is not None
        state = derive_state([borrow, give.to_event(2)], participants)
        for bot_id, eff in ((1, 40), (2, 10), (3, 10)):
            assert state[bot_id].effective_pct == F(eff)
            assert state[bot_id].net_borrowed_slots == 0
            assert state[bot_id].dust_balance == F(0)

    def test_giveback_dust_spent_elsewhere_reduces_points_restored(self):
        # E1: lender 2 (slice 2) lends 2 slots covering 3.00 -> 1.00 dust.
        # E2: lender 2 spends that dust lending to bot 3.
        # Give-back of E1: dust is gone, so restored points drop by the
        # 1.00 shortfall (balance arithmetic, synthesis §4/§8).
        e1 = _borrow_event(1, 1, 3, [(2, 2, 4, 0, 1)])
        e2 = _borrow_event(2, 3, 3, [(2, 1, 2, 1, 0)])
        participants = [_p(1, 30, 10, 9), _p(2, 20, 10, 5), _p(3, 30, 10, 10)]
        state = derive_state([e1, e2], participants)
        assert state[2].dust_balance == F(0)
        dust = {b: state[b].dust_balance for b in state}
        plan = plan_giveback([e1], borrower_open=9,
                             borrower_configured_max=10, dust_balances=dust)
        assert plan is not None
        leg = plan.legs[0]
        assert leg.lender_bot_id == 2
        assert leg.slots_restored == 2
        assert leg.dust_after == F(0)
        assert leg.points_restored == F(3)  # 4.00 struck - 1.00 shortfall
        state = derive_state([e1, e2, plan.to_event(3)], participants)
        assert state[2].points_surrendered == F(3)  # E2's 2.00 + 1.00 shortfall
        assert state[2].dust_balance == F(0)
        total_eff = sum(s.effective_pct for s in state.values())
        total_dust = sum(s.dust_balance for s in state.values())
        assert total_eff + total_dust == F(80)


class TestDeriveState:
    def test_derive_state_from_hand_built_rows(self):
        events = [
            _borrow_event(1, 1, 4, [(2, 2, 4, 0, 0)]),
            _borrow_event(2, 1, 3, [(2, 2, 4, 0, 1)]),
        ]
        participants = [_p(1, 40, 10, 10), _p(2, 20, 10, 5), _p(3, 10, 5, 5)]
        state = derive_state(events, participants)
        assert state[1].points_gained == F(7)
        assert state[1].net_borrowed_slots == 2
        assert state[1].effective_pct == F(47)
        assert state[2].points_surrendered == F(8)
        assert state[2].net_borrowed_slots == -4
        assert state[2].dust_balance == F(1)
        assert state[2].effective_pct == F(12)
        # A bot with no ledger rows derives to its configured values.
        assert state[3].effective_pct == F(10)
        assert state[3].net_borrowed_slots == 0
        assert isinstance(state[3], DerivedState)

    def test_derive_state_empty_ledger_is_config(self):
        participants = _worked_example()
        state = derive_state([], participants)
        assert [state[b].effective_pct for b in (1, 2, 3)] == [F(40), F(10), F(10)]


class TestConservationProperty:
    def test_conservation_over_randomized_sequences(self):
        rng = random.Random(20261219)
        base = [
            _p(1, 40, 10, 10),
            _p(2, 10, 5, 3),
            _p(3, 10, 20, 12),
            _p(4, 25, 7, 7),   # slice 25/7: non-terminating, proves exactness
            _p(5, 15, 3, 1),
        ]
        opens = {p.bot_id: p.open_deals for p in base}
        maxes = {p.bot_id: p.max_deals for p in base}
        events = []
        reversed_ids = set()
        next_id = 1
        total_target = sum((p.target_pct for p in base), F(0))

        def current_participants(state):
            return [
                _p(p.bot_id, p.target_pct, p.max_deals, opens[p.bot_id],
                   net=state[p.bot_id].net_borrowed_slots)
                for p in base
            ]

        for _ in range(400):
            state = derive_state(events, base)
            dust = {b: state[b].dust_balance for b in state}
            participants = current_participants(state)
            action = rng.choice(["borrow", "borrow", "giveback", "open", "close"])
            if action == "borrow":
                borrower = rng.choice(base).bot_id
                plan = plan_borrow(participants, borrower, dust)
                if isinstance(plan, BorrowPlan):
                    events.append(plan.to_event(next_id))
                    next_id += 1
                    if rng.random() < 0.7:
                        opens[borrower] += 1
            elif action == "giveback":
                borrower = rng.choice(base).bot_id
                open_events = [
                    e for e in events
                    if e.kind == "borrow" and e.borrower_bot_id == borrower
                    and e.id not in reversed_ids
                ]
                plan = plan_giveback(open_events, opens[borrower], maxes[borrower], dust)
                if plan is not None:
                    events.append(plan.to_event(next_id))
                    reversed_ids.add(plan.reverses_event_id)
                    next_id += 1
            elif action == "open":
                bot = rng.choice(base).bot_id
                allowance = maxes[bot] + state[bot].net_borrowed_slots
                if opens[bot] < allowance:
                    opens[bot] += 1
            else:  # close
                bot = rng.choice(base).bot_id
                if opens[bot] > 0:
                    opens[bot] -= 1

            state = derive_state(events, base)
            total_eff = sum((s.effective_pct for s in state.values()), F(0))
            total_dust = sum((s.dust_balance for s in state.values()), F(0))
            assert total_eff + total_dust == total_target
            assert all(s.dust_balance >= 0 for s in state.values())

        # The random walk must actually exercise both directions.
        kinds = {e.kind for e in events}
        assert "borrow" in kinds and "giveback_reversal" in kinds


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
