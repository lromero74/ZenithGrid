"""Live smoke comparator (deployment/rust/live_parity.py).

The smoke fetches Python then Rust sequentially, so `now()`-derived floats
can never match exactly; the comparator absorbs clock skew with a tight
epsilon while flagging material divergence. Budget fields on bots routes are
carved out (Rust has no signed exchange client; the math itself is proven by
the parity suite on paper accounts).
"""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "live_parity", ROOT / "deployment" / "rust" / "live_parity.py"
)
live_parity = importlib.util.module_from_spec(_spec)
sys.modules["live_parity"] = live_parity
_spec.loader.exec_module(live_parity)


def body(data):
    return json.dumps(data).encode()


STATS = "/api/bots/{bot_id}/stats"


def test_clock_skew_absorbed():
    first = {"running_days": 14.633551320416666, "total_profit": 1.5}
    second = {"running_days": 14.633552577083332, "total_profit": 1.5}
    assert live_parity.bodies_equal(STATS, body(first), body(second))


def test_material_divergence_flagged():
    first = {"running_days": 14.6, "total_profit": 11.825442261444024}
    second = {"running_days": 14.6, "total_profit": 0.0}
    assert not live_parity.bodies_equal(STATS, body(first), body(second))


def test_budget_fields_carved_out_on_stats():
    first = {
        "running_days": 14.6,
        "budget_utilization_percentage": 11.825442261444024,
        "budget_data_available": True,
        "insufficient_funds": False,
    }
    second = {
        "running_days": 14.6,
        "budget_utilization_percentage": 0.0,
        "budget_data_available": False,
        "insufficient_funds": False,
    }
    assert live_parity.bodies_equal(STATS, body(first), body(second))


def test_budget_fields_carved_out_on_list_items():
    first = [{"id": 68, "budget_utilization_percentage": 27.33, "budget_data_available": True}]
    second = [{"id": 68, "budget_utilization_percentage": 0.0, "budget_data_available": False}]
    assert live_parity.bodies_equal("/api/bots/", body(first), body(second))


def test_non_budget_bools_still_exact():
    first = {"id": 68, "active": True}
    second = {"id": 68, "active": False}
    assert not live_parity.bodies_equal("/api/bots/", body(first), body(second))


def test_key_sets_still_exact():
    first = {"id": 68, "stats": {"a": 1}}
    second = {"id": 68}
    assert not live_parity.bodies_equal("/api/bots/", body(first), body(second))
