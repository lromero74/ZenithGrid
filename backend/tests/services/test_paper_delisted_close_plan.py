"""Dry-run plan for open PAPER positions in confirmed-delisted products (read-only).

Estimated closes are priced only from a stored reference candle; a position without one
is left open and flagged, never closed at its entry price. Only paper accounts are
planned, every row is account-scoped, and a closed position is never planned again.
"""

import math
from dataclasses import replace

import pytest

from app.services.paper_delisted_close_plan import (
    PositionRow,
    ReferenceCandle,
    plan_delisted_paper_closes,
)

PAPER = {5, 7, 8, 9, 11}
CONFIRMED = {"OMNI-USD", "COMP-BTC"}


def _pos(position_id, account_id, product_id="OMNI-USD", **overrides):
    row = PositionRow(
        id=position_id, account_id=account_id, product_id=product_id, status="open",
        direction="long", total_base_acquired=2.0, average_buy_price=10.0,
    )
    return replace(row, **overrides)


def _ref(price=12.5):
    return {"OMNI-USD": ReferenceCandle(close=price, as_of=1_790_000_000, source="candle:ONE_MINUTE")}


def test_estimated_close_uses_the_stored_reference_candle_not_entry_price():
    plan = plan_delisted_paper_closes(
        positions=[_pos(1, 7)], paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles=_ref(12.5),
    )

    assert len(plan) == 1
    item = plan[0]
    assert (item.action, item.account_id, item.position_id) == ("close_estimated", 7, 1)
    assert item.price == 12.5
    assert item.price_source == "candle:ONE_MINUTE"
    assert item.as_of == 1_790_000_000


def test_without_a_reference_candle_the_position_stays_open_and_is_flagged():
    plan = plan_delisted_paper_closes(
        positions=[_pos(2, 8)], paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles={},
    )

    assert len(plan) == 1
    item = plan[0]
    assert item.action == "leave_open_no_reference"
    assert item.price is None  # never the entry price (that would book a fabricated zero P&L)
    assert item.price_source is None


def test_real_accounts_are_never_planned_even_for_the_same_product():
    plan = plan_delisted_paper_closes(
        positions=[_pos(3, 1), _pos(4, 7)], paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles=_ref(),
    )

    assert [(item.account_id, item.position_id) for item in plan] == [(7, 4)]


def test_another_paper_accounts_open_position_in_a_trading_product_is_untouched():
    plan = plan_delisted_paper_closes(
        positions=[_pos(5, 9, product_id="BTC-USD"), _pos(6, 9)],
        paper_account_ids=PAPER, confirmed_delisted=CONFIRMED, reference_candles=_ref(),
    )

    assert [item.position_id for item in plan] == [6]
    assert all(item.product_id in CONFIRMED for item in plan)


def test_closed_positions_are_never_planned_so_a_second_run_closes_nothing():
    positions = [_pos(7, 11), _pos(8, 11, product_id="COMP-BTC")]
    first = plan_delisted_paper_closes(
        positions=positions, paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles={"COMP-BTC": ReferenceCandle(close=0.001, as_of=1, source="candle:ONE_MINUTE")},
    )
    assert len(first) == 2

    applied = [replace(p, status="closed") if p.id in {i.position_id for i in first if i.action == "close_estimated"}
               else p for p in positions]
    second = plan_delisted_paper_closes(
        positions=applied, paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles={"COMP-BTC": ReferenceCandle(close=0.001, as_of=1, source="candle:ONE_MINUTE")},
    )
    assert [item.position_id for item in second] == [7]  # only the still-open, un-priced OMNI position


def test_short_positions_and_non_paper_accounts_are_excluded_from_the_plan():
    plan = plan_delisted_paper_closes(
        positions=[_pos(9, 7, direction="short")], paper_account_ids=PAPER,
        confirmed_delisted=CONFIRMED, reference_candles=_ref(),
    )
    assert plan == ()


def test_plan_is_deterministic_and_sorted_by_account_then_position():
    plan = plan_delisted_paper_closes(
        positions=[_pos(30, 9), _pos(10, 7), _pos(20, 7)], paper_account_ids=PAPER,
        confirmed_delisted=CONFIRMED, reference_candles=_ref(),
    )
    assert [(item.account_id, item.position_id) for item in plan] == [(7, 10), (7, 20), (9, 30)]


@pytest.mark.parametrize("bad_close", [0.0, -0.0, -1.0, float("nan"), float("inf"), float("-inf")])
def test_invalid_reference_close_is_never_used_for_an_estimated_close(bad_close):
    plan = plan_delisted_paper_closes(
        positions=[_pos(40, 7)], paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles={
            "OMNI-USD": ReferenceCandle(close=bad_close, as_of=1_790_000_000, source="candle:ONE_MINUTE"),
        },
    )

    assert [item.action for item in plan] == ["leave_open_no_reference"]
    assert plan[0].price is None
    assert plan[0].price_source is None


def test_smallest_positive_finite_close_is_accepted():
    tiny = 5e-324
    assert math.isfinite(tiny) and tiny > 0
    plan = plan_delisted_paper_closes(
        positions=[_pos(41, 7)], paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles={"OMNI-USD": ReferenceCandle(close=tiny, as_of=1_790_000_000, source="candle:ONE_MINUTE")},
    )
    assert [item.action for item in plan] == ["close_estimated"]
    assert plan[0].price == tiny


@pytest.mark.parametrize(
    "source,as_of",
    [("", 1_790_000_000), (None, 1_790_000_000), ("candle:ONE_MINUTE", None),
     ("candle:ONE_MINUTE", 0), ("candle:ONE_MINUTE", -5)],
)
def test_estimated_close_requires_usable_provenance(source, as_of):
    plan = plan_delisted_paper_closes(
        positions=[_pos(42, 7)], paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles={"OMNI-USD": ReferenceCandle(close=12.5, as_of=as_of, source=source)},
    )
    assert [item.action for item in plan] == ["leave_open_no_reference"]
    assert plan[0].price is None


def test_boolean_as_of_is_not_usable_provenance():
    plan = plan_delisted_paper_closes(
        positions=[_pos(43, 7)], paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles={"OMNI-USD": ReferenceCandle(close=12.5, as_of=True, source="candle:ONE_MINUTE")},
    )
    assert [item.action for item in plan] == ["leave_open_no_reference"]


@pytest.mark.parametrize("blank", ["   ", "\t\n"])
def test_whitespace_only_source_is_not_usable_provenance(blank):
    plan = plan_delisted_paper_closes(
        positions=[_pos(44, 7)], paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles={"OMNI-USD": ReferenceCandle(close=12.5, as_of=1_790_000_000, source=blank)},
    )
    assert [item.action for item in plan] == ["leave_open_no_reference"]


def test_huge_integer_close_is_rejected_without_raising():
    huge = 10 ** 400  # math.isfinite(int) raises OverflowError for this; it must become "no reference"
    plan = plan_delisted_paper_closes(
        positions=[_pos(45, 7)], paper_account_ids=PAPER, confirmed_delisted=CONFIRMED,
        reference_candles={"OMNI-USD": ReferenceCandle(close=huge, as_of=1_790_000_000, source="candle:ONE_MINUTE")},
    )
    assert [item.action for item in plan] == ["leave_open_no_reference"]
