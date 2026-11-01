"""Golden fixture for the bull-flag exit guards and the order-book slippage
guard PURE logic, generated from the authoritative Python implementation
(CLAUDE.md rule 13 - Python is authoritative, the Rust port must match exactly):

  app/trading_engine/trailing_stops.py ::
      step_update_trailing_stop_loss, step_update_trailing_take_profit,
      step_check_bull_flag_exit, setup_bull_flag_position_stops
  app/trading_engine/book_depth_guard.py ::
      _fmt_price, calculate_vwap_from_bids, calculate_vwap_from_asks, and the
      pure decision core of check_sell_slippage / check_buy_slippage (the async
      exchange fetch stays at the Python boundary; the order book is injected
      here as data through a stub exchange)

The Rust port in backend-rs/src/engine/{trailing_stops,book_depth}.rs must
reproduce these outputs bit-for-bit. Run:

  backend/venv/bin/python3 parity/golden/gen_exit_guards.py

parity/test_golden_fixtures.py fails if the committed fixture drifts from
Python (and requires the output to be identical under two PYTHONHASHSEEDs).
Written with json sort_keys=True so it is byte-identical regardless of the
hash seed.

Crafted edges: TSL/TTP exactly-at-activation and one tick either side, a
ratchet-up then retrace to exactly the stop, the 1e-12 fill tolerance, empty
books, depth exactly equal to size, one level short, a partial last level, and
slippage exactly at the threshold (strict `>` / strict `<`).
"""

import asyncio
import json
import logging
import random
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

# Golden harness: fixed test-only JWT (silences the default-secret warning)
# and no log output — fixtures compare JSON only, so every run is stderr-quiet.
os.environ.setdefault("JWT_SECRET_KEY", "parity-golden-test-only-not-for-production")
logging.disable(logging.CRITICAL)
OUT = Path(__file__).with_name("exit_guards.json")

from app.trading_engine import book_depth_guard as BD  # noqa: E402
from app.trading_engine import trailing_stops as TS  # noqa: E402

STOP_FIELDS = (
    "average_buy_price", "entry_stop_loss", "entry_take_profit_target",
    "trailing_stop_loss_price", "trailing_stop_loss_active", "trailing_tp_active",
    "highest_price_since_tp", "highest_price_since_entry", "exit_reason",
)
SETUP_FIELDS = (
    "entry_stop_loss", "entry_take_profit_target", "trailing_stop_loss_price",
    "trailing_stop_loss_active", "trailing_tp_active", "highest_price_since_tp",
    "highest_price_since_entry", "pattern_data",
)


def base_state(**over):
    state = {
        "average_buy_price": 100.0,
        "entry_stop_loss": 95.0,
        "entry_take_profit_target": 110.0,
        "trailing_stop_loss_price": 95.0,
        "trailing_stop_loss_active": True,
        "trailing_tp_active": False,
        "highest_price_since_tp": None,
        "highest_price_since_entry": 100.0,
        "exit_reason": None,
    }
    state.update(over)
    return state


def snap(pos, fields):
    return {f: getattr(pos, f, None) for f in fields}


def run_step(fn, state, price):
    pos = SimpleNamespace(id=7, **state)
    case = {"state": state, "current_price": price}
    try:
        should_sell, reason, changed = fn(pos, price)
    except Exception as exc:  # noqa: BLE001 - fixture records the exception name
        case["error"] = type(exc).__name__
        return case
    case["expected"] = {
        "should_sell": should_sell,
        "reason": reason,
        "changed": changed,
        "state": snap(pos, STOP_FIELDS),
    }
    return case


def run_setup(avg, pattern):
    # `json.dumps(pattern_data)` walks the dict in insertion order, and the
    # fixture is written with sort_keys=True - so store the order-sensitive dict
    # as [key, value] pairs (like gen_signal_sell.py) to survive the sort.
    pairs = [[k, v] for k, v in pattern.items()]
    pos = SimpleNamespace(id=7, average_buy_price=avg)
    case = {"average_buy_price": avg, "pattern_data": pairs}
    try:
        TS.setup_bull_flag_position_stops(pos, pattern)
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
        return case
    case["expected"] = snap(pos, SETUP_FIELDS)
    return case


def run_vwap(fn, levels, amount, key):
    case = {key: levels, "amount": amount}
    try:
        vwap, filled, fully = fn(levels, amount)
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
        return case
    case["expected"] = {"vwap": vwap, "filled": filled, "fully_filled": fully}
    return case


class StubBook:
    """The async fetch boundary: the pure core only ever reads `bids`/`asks`."""

    def __init__(self, bids=None, asks=None):
        self.bids = bids or []
        self.asks = asks or []

    async def get_product_book(self, product_id):
        return {"pricebook": {"bids": self.bids, "asks": self.asks}}


def run_sell(bids, position, config):
    case = {"bids": bids, "position": position, "config": config}
    try:
        proceed, reason = asyncio.run(
            BD.check_sell_slippage(StubBook(bids=bids), "X-USD", SimpleNamespace(**position), config)
        )
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
        return case
    case["expected"] = {"proceed": proceed, "reason": reason}
    return case


def run_buy(asks, quote_amount, config):
    case = {"asks": asks, "quote_amount": quote_amount, "config": config}
    try:
        proceed, reason = asyncio.run(
            BD.check_buy_slippage(StubBook(asks=asks), "X-USD", quote_amount, config)
        )
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
        return case
    case["expected"] = {"proceed": proceed, "reason": reason}
    return case


def lvl(price, size):
    return {"price": str(price), "size": str(size)}


def book_pos(**over):
    pos = {
        "total_base_acquired": 10.0,
        "average_buy_price": 100.0,
        "total_quote_spent": 1000.0,
        "entry_fees_quote": 5.0,
        "short_total_sold_quote": None,
    }
    pos.update(over)
    return pos


def build():
    tsl, ttp, bfe, setup, vwap_bids, vwap_asks, sell, buy = [], [], [], [], [], [], [], []

    # ---- TSL: activation / ratchet boundaries -------------------------------
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(), 95.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(), 94.9999))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(), 95.0001))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(), 120.0))
    # ratcheted to 115, then retraced to exactly the stop
    ratcheted = base_state(trailing_stop_loss_price=115.0, highest_price_since_entry=120.0)
    tsl.append(run_step(TS.step_update_trailing_stop_loss, ratcheted, 115.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, ratcheted, 114.9999))
    # TSL must not trail down
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(), 96.0))
    # disabled / unset / degenerate inputs
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(trailing_tp_active=True), 90.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(trailing_stop_loss_active=False), 90.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(entry_stop_loss=None), 90.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(entry_stop_loss=0.0), 90.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(average_buy_price=0.0), 90.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(average_buy_price=None), 90.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(average_buy_price=-1.0), 90.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(entry_stop_loss=100.0), 90.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss, base_state(trailing_stop_loss_price=0.0), 95.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss,
                        base_state(highest_price_since_entry=None), 120.0))
    tsl.append(run_step(TS.step_update_trailing_stop_loss,
                        base_state(highest_price_since_entry=0.0), 120.0))

    # ---- TTP: activation / peak / trigger boundaries ------------------------
    ttp.append(run_step(TS.step_update_trailing_take_profit, base_state(), 110.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit, base_state(), 109.9999))
    ttp.append(run_step(TS.step_update_trailing_take_profit, base_state(), 110.0001))
    ttp.append(run_step(TS.step_update_trailing_take_profit,
                        base_state(trailing_tp_active=True, highest_price_since_tp=105.0), 120.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit,
                        base_state(trailing_tp_active=True, highest_price_since_tp=120.0), 115.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit,
                        base_state(trailing_tp_active=True, highest_price_since_tp=120.0), 114.9999))
    ttp.append(run_step(TS.step_update_trailing_take_profit,
                        base_state(trailing_tp_active=True, highest_price_since_tp=None), 105.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit,
                        base_state(trailing_tp_active=True, highest_price_since_tp=0.0), 105.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit,
                        base_state(trailing_tp_active=True, highest_price_since_tp=120.0), 100.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit, base_state(average_buy_price=None), 120.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit, base_state(entry_stop_loss=None), 120.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit,
                        base_state(entry_take_profit_target=None), 120.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit,
                        base_state(entry_take_profit_target=0.0), 120.0))
    ttp.append(run_step(TS.step_update_trailing_take_profit, base_state(entry_stop_loss=100.0), 120.0))

    # ---- composite: TTP priority, then TSL ----------------------------------
    bfe.append(run_step(TS.step_check_bull_flag_exit, base_state(), 112.0))
    bfe.append(run_step(TS.step_check_bull_flag_exit, base_state(), 90.0))
    bfe.append(run_step(TS.step_check_bull_flag_exit,
                        base_state(trailing_tp_active=True, highest_price_since_tp=120.0), 115.0))
    bfe.append(run_step(TS.step_check_bull_flag_exit,
                        base_state(trailing_tp_active=True, highest_price_since_tp=120.0), 118.0))
    bfe.append(run_step(TS.step_check_bull_flag_exit, base_state(trailing_stop_loss_active=False), 90.0))
    bfe.append(run_step(TS.step_check_bull_flag_exit, base_state(entry_stop_loss=None), 120.0))

    # ---- setup --------------------------------------------------------------
    setup.append(run_setup(100.0, {"stop_loss": 95.0, "take_profit_target": 110.0,
                                   "pattern_valid": True, "pole_gain_pct": 5.0}))
    setup.append(run_setup(0.0, {"stop_loss": 0.5, "take_profit_target": 0.9,
                                 "pattern_valid": False, "retracement_pct": 33.3}))
    setup.append(run_setup(12.5, {"stop_loss": 95, "take_profit_target": 110,
                                  "risk_reward_ratio": 2.0}))
    setup.append(run_setup(100.0, {"take_profit_target": 110.0}))
    setup.append(run_setup(100.0, {"stop_loss": 95.0}))
    setup.append(run_setup("100.0", {"stop_loss": 95.0, "take_profit_target": 110.0}))
    setup.append(run_setup(100.0, {"stop_loss": None, "take_profit_target": 110.0}))

    # ---- VWAP from bids -----------------------------------------------------
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [], 1.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [lvl(100, 1)], 0.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [lvl(100, 1)], -1.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [lvl(100, 1)], 1.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [lvl(100, 1), lvl(99, 1)], 2.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [lvl(100, 1), lvl(99, 1)], 3.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [lvl(100, 1), lvl(99, 1)], 2.0 + 5e-13, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [lvl(100, 1), lvl(99, 1)], 2.0 + 1e-9, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids,
                              [lvl(0, 1), lvl(100, 2), lvl(-1, 1), lvl(99, 0)], 1.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [{"price": "abc", "size": "1"}], 1.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [{"size": "1"}], 1.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, [{"price": None, "size": "1"}], 1.0, "bids"))
    vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, ["nope"], 1.0, "bids"))

    # ---- VWAP from asks -----------------------------------------------------
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, [], 1.0, "asks"))
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, [lvl(100, 1)], 0.0, "asks"))
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, [lvl(100, 1)], 100.0, "asks"))
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, [lvl(100, 1), lvl(101, 1)], 200.0, "asks"))
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, [lvl(100, 1), lvl(101, 1)], 250.0, "asks"))
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, [lvl(100, 1), lvl(101, 1)], 150.0, "asks"))
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks,
                              [lvl(0, 1), lvl(100, 2), lvl(101, 1)], 150.0, "asks"))
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, [{"price": None, "size": "1"}], 1.0, "asks"))
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, [{"size": "1"}], 1.0, "asks"))
    vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, [lvl(100, "x")], 1.0, "asks"))

    # ---- sell slippage ------------------------------------------------------
    sell.append(run_sell([], book_pos(), {}))
    sell.append(run_sell([lvl(100, 1)], book_pos(total_base_acquired=0.0), {}))
    sell.append(run_sell([lvl(100, 1)], book_pos(total_base_acquired=None), {}))
    sell.append(run_sell([lvl(100, 5)], book_pos(total_base_acquired=10.0), {}))
    sell.append(run_sell([lvl(0, 1)], book_pos(total_base_acquired=1.0), {}))
    # fixed mode, slippage exactly at / just above the threshold
    book = [lvl(100, 5), lvl(99, 5)]
    sell.append(run_sell(book, book_pos(total_base_acquired=10.0), {"max_sell_slippage_pct": 0.5}))
    sell.append(run_sell(book, book_pos(total_base_acquired=10.0), {"max_sell_slippage_pct": 0.49}))
    # best bid <= 0 while a deeper level is valid
    sell.append(run_sell([lvl(0, 1), lvl(100, 1)], book_pos(total_base_acquired=1.0), {}))
    # minimum / trailing profit-floor mode
    sell.append(run_sell([lvl(101, 10)], book_pos(total_base_acquired=10.0),
                         {"take_profit_mode": "minimum", "take_profit_percentage": 3.0}))
    sell.append(run_sell([lvl(101, 10)], book_pos(total_base_acquired=10.0),
                         {"take_profit_mode": "trailing", "take_profit_percentage": 3.0}))
    sell.append(run_sell([lvl(110, 10)], book_pos(total_base_acquired=10.0),
                         {"trailing_take_profit": True, "take_profit_percentage": 3.0}))
    sell.append(run_sell([lvl(110, 10)], book_pos(total_base_acquired=10.0),
                         {"min_profit_for_conditions": 3}))
    sell.append(run_sell([lvl(110, 10)], book_pos(total_base_acquired=10.0),
                         {"take_profit_mode": "minimum", "take_profit_percentage": 0}))
    sell.append(run_sell([lvl(110, 10)], book_pos(total_base_acquired=10.0, average_buy_price=0.0),
                         {"take_profit_mode": "minimum", "take_profit_percentage": 3.0}))
    sell.append(run_sell([lvl(110, 10)], book_pos(total_base_acquired=10.0, average_buy_price=None),
                         {"take_profit_mode": "minimum", "take_profit_percentage": 3.0}))
    # errors raised inside the core
    sell.append(run_sell([{"size": "1"}], book_pos(total_base_acquired=1.0), {}))
    sell.append(run_sell([{"price": None, "size": "1"}], book_pos(total_base_acquired=1.0), {}))
    sell.append(run_sell([{"price": "abc", "size": "1"}], book_pos(total_base_acquired=1.0), {}))
    sell.append(run_sell([{"price": "100", "size": None}], book_pos(total_base_acquired=1.0), {}))
    sell.append(run_sell([lvl(110, 10)], book_pos(total_base_acquired=10.0),
                         {"take_profit_mode": "minimum", "take_profit_percentage": "3"}))

    # ---- buy slippage -------------------------------------------------------
    buy.append(run_buy([], 100.0, {}))
    buy.append(run_buy([lvl(100, 1)], 0.0, {}))
    buy.append(run_buy([lvl(100, 1)], -5.0, {}))
    buy.append(run_buy([lvl(100, 1)], 100.0, {}))
    buy.append(run_buy([lvl(100, 1)], 500.0, {}))
    buy.append(run_buy([lvl(100, 5), lvl(101, 5)], 1000.0, {}))
    buy.append(run_buy([lvl(0, 1)], 1.0, {}))
    buy.append(run_buy([lvl(100, 5), lvl(101, 5)], 1000.0, {"max_buy_slippage_pct": 0.5}))
    buy.append(run_buy([lvl(100, 5), lvl(101, 5)], 1000.0, {"max_buy_slippage_pct": 0.4}))
    buy.append(run_buy([{"price": None, "size": "1"}], 1.0, {}))
    buy.append(run_buy([{"size": "1"}], 1.0, {}))
    buy.append(run_buy([lvl(100, 1)], 100.0, {"max_buy_slippage_pct": None}))

    # ---- seeded random coverage --------------------------------------------
    rng = random.Random(20261013)
    for _ in range(60):
        entry = rng.choice([10.0, 100.0, 1.0, 0.5, 0.0001])
        stop = entry * rng.choice([0.8, 0.9, 0.95, 1.0, 1.1])
        tp = entry * rng.choice([1.05, 1.1, 1.2, 1.5])
        state = {
            "average_buy_price": entry,
            "entry_stop_loss": stop,
            "entry_take_profit_target": tp,
            "trailing_stop_loss_price": rng.choice([stop, None]),
            "trailing_stop_loss_active": rng.random() < 0.8,
            "trailing_tp_active": rng.random() < 0.3,
            "highest_price_since_tp": entry * rng.choice([1.0, 1.1, 1.3]),
            "highest_price_since_entry": entry * rng.choice([1.0, 1.05, 1.2]),
            "exit_reason": None,
        }
        price = entry * rng.uniform(0.7, 1.6)
        tsl.append(run_step(TS.step_update_trailing_stop_loss, state, price))
        ttp.append(run_step(TS.step_update_trailing_take_profit, state, price))
        bfe.append(run_step(TS.step_check_bull_flag_exit, state, price))

        levels = [lvl(round(entry * rng.uniform(0.9, 1.0), 6), rng.uniform(0.1, 5))
                  for _ in range(rng.randint(1, 5))]
        amount = rng.uniform(0.1, 8)
        vwap_bids.append(run_vwap(BD.calculate_vwap_from_bids, levels, amount, "bids"))
        asks = [lvl(round(entry * rng.uniform(1.0, 1.1), 6), rng.uniform(0.1, 5))
                for _ in range(rng.randint(1, 5))]
        vwap_asks.append(run_vwap(BD.calculate_vwap_from_asks, asks, rng.uniform(1, 200), "asks"))

        pos = book_pos(total_base_acquired=rng.uniform(0.1, 12),
                       average_buy_price=entry,
                       total_quote_spent=rng.choice([0.0, 1000.0]),
                       entry_fees_quote=rng.choice([0.0, 5.0]))
        config = rng.choice([
            {},
            {"max_sell_slippage_pct": rng.choice([0.2, 0.5, 1.0])},
            {"take_profit_mode": "minimum", "take_profit_percentage": rng.choice([1.0, 3.0, 5.0])},
            {"take_profit_mode": "trailing", "take_profit_percentage": rng.choice([2.0, 4.0])},
        ])
        sell.append(run_sell(levels, pos, config))
        buy.append(run_buy(asks, rng.uniform(1, 200),
                           rng.choice([{}, {"max_buy_slippage_pct": rng.choice([0.2, 0.5, 1.0])}])))

    return {
        "tsl": tsl,
        "ttp": ttp,
        "bull_flag_exit": bfe,
        "setup": setup,
        "vwap_bids": vwap_bids,
        "vwap_asks": vwap_asks,
        "sell_slippage": sell,
        "buy_slippage": buy,
    }


def main():
    groups = build()
    OUT.write_text(json.dumps(groups, sort_keys=True, indent=1) + "\n")
    total = sum(len(v) for v in groups.values())
    print(f"wrote {total} cases to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
