"""Golden fixture for per-safety-order conditions + grace-budget cap, generated
from the authoritative Python implementation (Python is authoritative):

  app/strategies/indicator_based.py :: IndicatorBasedStrategy
      (_so_override_index, _so_level_eval, _evaluate_phase_conditions,
       _check_dca_conditions, _resolve_grace_cap_pct)
  app/strategies/safety_order_calculator.py :: resolve_safety_order_sets
  app/services/bot_validation_service.py :: build_so_condition_preview,
      collect_safety_order_config_errors

Wire shape per the frontend contract (list of {order_number, mode,
'escalate'|'custom', conditions}). Covers: unset keys identical to today
(safety_order_details incl price_drop), escalated TF for SO2+ only, custom
set replacing shared, cascade across a set boundary with per-fill
diagnostics, grace cap block/within, short-side unmirrored, preview
inheritance, save rejections with named codes.

Run:

  backend/.venv/bin/python3 parity/golden/gen_so_per_order.py

parity/test_golden_fixtures.py fails if the committed fixture drifts from
Python. Written with json sort_keys=True so the fixture is byte-identical
regardless of PYTHONHASHSEED. Rust is deliberately untouched by this feature
(no new timeframes/kernels); no Rust golden test consumes this file.
"""

import json
import logging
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
OUT = Path(__file__).with_name("so_per_order.json")

from app.services.bot_validation_service import (  # noqa: E402
    build_so_condition_preview,
    collect_safety_order_config_errors,
)
from app.strategies.indicator_based import IndicatorBasedStrategy  # noqa: E402


def make_strategy(config):
    return IndicatorBasedStrategy(dict(config))


CFG_BASE = {
    "base_order_type": "percentage", "base_order_percentage": 10.0,
    "max_safety_orders": 3, "safety_order_type": "percentage_of_base",
    "safety_order_percentage": 100.0, "safety_order_volume_scale": 1.0,
    "safety_order_step_scale": 1.0, "price_deviation": 2.0,
    "auto_calculate_order_sizes": False,
    "take_profit_percentage": 3.0, "take_profit_mode": "fixed",
    "stop_loss_enabled": False, "trailing_stop_loss": False,
    "base_order_conditions": [], "base_order_logic": "and",
    "safety_order_conditions": [], "safety_order_logic": "and",
    "take_profit_conditions": [], "take_profit_logic": "and",
}

RSI_LOW = {"id": "c1", "type": "rsi", "operator": "less_than",
           "value": 30, "timeframe": "FIVE_MINUTE"}
RSI_HIGH = {"id": "c1", "type": "rsi", "operator": "greater_than",
            "value": 70, "timeframe": "FIVE_MINUTE"}

CFG_UNSET = dict(CFG_BASE, safety_order_conditions=[dict(RSI_LOW)])
RSI_LOW_1H = dict(RSI_LOW, timeframe="ONE_HOUR")
CFG_ESCALATED = dict(CFG_UNSET, safety_order_overrides=[
    {"order_number": 2, "mode": "escalate", "conditions": [RSI_LOW_1H]}])
CFG_CUSTOM = dict(CFG_UNSET, safety_order_overrides=[
    {"order_number": 2, "mode": "custom", "conditions": [dict(RSI_HIGH)]}])
CFG_GRACE_CAP = dict(CFG_BASE, max_safety_orders=2, grace_safety_orders=2,
                     grace_budget_pct=10.0)
CFG_GRACE_OPEN = dict(CFG_BASE, max_safety_orders=2, grace_safety_orders=2,
                      grace_budget_pct=50.0)

IND_LOW_5M = {"FIVE_MINUTE_rsi_14": 25.0}
IND_LOW_5M_HIGH_1H = {"FIVE_MINUTE_rsi_14": 25.0, "ONE_HOUR_rsi_14": 80.0}


def trade(price, ts, side="buy", quote_amount=10.0, dca_levels=1):
    obj = SimpleNamespace()
    obj.side = side
    obj.price = price
    obj.timestamp = ts
    obj.quote_amount = quote_amount
    obj.dca_levels = dca_levels
    return obj


def position(num_entries=1, direction="long", max_quote=1000.0,
             product_id="ETH-USD", avg=100.0):
    side = "sell" if direction == "short" else "buy"
    pos = SimpleNamespace()
    pos.id = 1
    pos.product_id = product_id
    pos.direction = direction
    pos.average_buy_price = avg
    pos.short_average_sell_price = avg
    pos.total_quote_spent = 10.0 * num_entries
    pos.total_base_acquired = 0.1
    pos.short_total_sold_quote = 10.0 * num_entries
    pos.short_total_sold_base = 0.1
    pos.max_quote_allowed = max_quote
    pos.entry_stop_loss = None
    pos.highest_price_since_entry = None
    pos.previous_indicators = None
    pos.tp_condition_armed = False
    pos.safety_order_plan = None
    pos.trades = [trade(avg - i * 2.0, 1000.0 + i, side=side)
                  for i in range(num_entries)]
    return pos


def snapshot(obj):
    return {"max_quote_allowed": getattr(obj, "max_quote_allowed", None),
            "grace_baseline": getattr(obj, "_grace_baseline_quote", None)}


def phase_cases():
    """Headline safety eval per next-order number (unset/escalated/custom)."""
    cases = []
    scenarios = [
        ("unset_next1", CFG_UNSET, IND_LOW_5M, 97.0, 1, "long"),
        ("escalated_next1_global", CFG_ESCALATED, IND_LOW_5M_HIGH_1H, 97.0, 1, "long"),
        ("escalated_next2_one_hour", CFG_ESCALATED, IND_LOW_5M_HIGH_1H, 95.0, 2, "long"),
        ("custom_next2_replaces", CFG_CUSTOM, IND_LOW_5M, 95.0, 2, "long"),
        ("custom_gap_inherits_so3", CFG_CUSTOM, IND_LOW_5M, 90.0, 3, "long"),
        ("custom_short_unmirrored", CFG_CUSTOM, IND_LOW_5M, 103.0, 1, "short"),
    ]
    for name, cfg, indicators, price, entries, direction in scenarios:
        strategy = make_strategy(cfg)
        pos = position(num_entries=entries, direction=direction)
        sink = {}
        try:
            result = strategy._evaluate_phase_conditions(
                dict(indicators), price, pos, direction, level_sink=sink)
            cases.append({
                "name": name, "config": strategy.config,
                "indicators": indicators, "price": price,
                "deployed": entries, "direction": direction,
                "expected": {
                    "safety_signal": bool(result[2]),
                    "safety_details": result[3],
                    "level_signals": {
                        str(order): {
                            "signal": lvl["signal"], "source": lvl["source"],
                            "timeframes": lvl["timeframes"],
                            "has_conditions": lvl["has_conditions"],
                        } for order, lvl in sorted(sink.items())
                    },
                },
            })
        except Exception as exc:  # noqa: BLE001
            cases.append({"name": name, "error": type(exc).__name__})
    return cases


def cascade_cases():
    """ONE placement event across a set boundary + per-fill diagnostics."""
    cases = []
    # Global passes at rsi 25, SO2 custom (rsi > 70) fails -> only SO1.
    strategy = make_strategy(CFG_CUSTOM)
    pos = position(num_entries=1)
    sink = {}
    strategy._evaluate_phase_conditions(dict(IND_LOW_5M), 90.0, pos, "long",
                                        level_sink=sink)
    signal = {"price": 90.0, "base_order_signal": False,
              "safety_order_signal": True, "indicators": dict(IND_LOW_5M),
              "so_level_signals": sink}
    should, amount, reason = strategy._check_dca_conditions(
        signal, pos, 1000.0)
    cases.append({"name": "cascade_stops_at_failing_custom",
                  "expected": {"should": should, "amount": amount,
                               "reason": reason,
                               "diagnostics": signal.get("so_fill_diagnostics")}})
    # Next is SO2 with rsi 80: custom passes, SO3 inherits -> SO2..SO3.
    pos2 = position(num_entries=2)
    ind80 = {"FIVE_MINUTE_rsi_14": 80.0}
    sink2 = {}
    strategy._evaluate_phase_conditions(dict(ind80), 90.0, pos2, "long",
                                        level_sink=sink2)
    signal2 = {"price": 90.0, "base_order_signal": False,
               "safety_order_signal": True, "indicators": dict(ind80),
               "so_level_signals": sink2}
    should2, amount2, reason2 = strategy._check_dca_conditions(
        signal2, pos2, 1000.0)
    cases.append({"name": "cascade_covers_passing_custom",
                  "expected": {"should": should2, "amount": amount2,
                               "reason": reason2,
                               "diagnostics": signal2.get("so_fill_diagnostics")}})
    return cases


def grace_cases():
    """Grace cap block vs within-cap (original budget 30 = 10+10+10)."""
    cases = []
    for name, cfg in (("grace_cap_blocks", CFG_GRACE_CAP),
                      ("grace_cap_within", CFG_GRACE_OPEN)):
        strategy = make_strategy(cfg)
        pos = position(num_entries=3, max_quote=30.0)
        for t in pos.trades:
            t.quote_amount = 10.0
        pos.total_quote_spent = 30.0
        signal = {"price": 80.0, "base_order_signal": False,
                  "safety_order_signal": False}
        should, amount, reason = strategy._check_dca_conditions(
            signal, pos, 0.0)
        cases.append({"name": name, "config": strategy.config,
                      "expected": {"should": should, "amount": amount,
                                   "reason": reason,
                                   "position_after": snapshot(pos)}})
    return cases


def preview_cases():
    return [{"name": "preview_inheritance",
             "expected": build_so_condition_preview(CFG_CUSTOM)}]


def rejection_cases():
    return [{"name": "rejections",
             "expected": {
                 "order_zero": collect_safety_order_config_errors(
                     {"max_safety_orders": 3,
                      "safety_order_overrides": [
                          {"order_number": 0, "mode": "custom",
                           "conditions": [dict(RSI_LOW)]}]}),
                 "duplicate": collect_safety_order_config_errors(
                     {"max_safety_orders": 3,
                      "safety_order_overrides": [
                          {"order_number": 2, "mode": "custom",
                           "conditions": [dict(RSI_LOW)]},
                          {"order_number": 2, "mode": "custom",
                           "conditions": [dict(RSI_LOW)]}]}),
                 "non_list": collect_safety_order_config_errors(
                     {"max_safety_orders": 3,
                      "safety_order_overrides": {"2": "custom"}}),
                 "bad_budget": collect_safety_order_config_errors(
                     {"max_safety_orders": 3, "grace_budget_pct": -5}),
                 "pair_key_removed": collect_safety_order_config_errors(
                     {"max_safety_orders": 3,
                      "grace_budget_pct_by_pair": {"ETH-USD": 50.0}}),
                 "clean": collect_safety_order_config_errors(
                     {"max_safety_orders": 3}),
             }}]


def main():
    fixture = {
        "phase": phase_cases(),
        "cascade": cascade_cases(),
        "grace": grace_cases(),
        "preview": preview_cases(),
        "rejections": rejection_cases(),
    }
    OUT.write_text(json.dumps(fixture, indent=1, sort_keys=True) + "\n")
    print(f"wrote {OUT} ({len(json.dumps(fixture))} chars)")


if __name__ == "__main__":
    main()
