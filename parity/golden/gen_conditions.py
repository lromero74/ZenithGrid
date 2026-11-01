"""Golden fixture for the condition evaluators, generated from the authoritative
Python implementations (rule 13):

  backend/app/indicators/conditions.py        -> ConditionEvaluator
  backend/app/indicators/phase_conditions.py  -> PhaseConditionEvaluator

The Rust port in backend-rs/src/engine/{conditions,phase_conditions}.rs must
reproduce these outputs bit-for-bit (booleans; captured detail dicts compared as
JSON). Run: backend/venv/bin/python3 parity/golden/gen_conditions.py
parity/test_golden_fixtures.py fails if the committed fixture drifts from Python.

Written with json sort_keys=True so the fixture is byte-identical regardless of
PYTHONHASHSEED (sets are sorted explicitly; no other order is hash-derived).
"""

import json
import logging
import random
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

# Golden harness: fixed test-only JWT (silences the default-secret warning)
# and no log output — fixtures compare JSON only, so every run is stderr-quiet.
os.environ.setdefault("JWT_SECRET_KEY", "parity-golden-test-only-not-for-production")
logging.disable(logging.CRITICAL)
OUT = Path(__file__).with_name("conditions.json")

from app.indicators.conditions import (  # noqa: E402
    ComparisonOperator,
    Condition,
    ConditionGroup,
    ConditionEvaluator,
    IndicatorType,
)
from app.indicators.indicator_calculator import IndicatorCalculator  # noqa: E402
from app.indicators.phase_conditions import PhaseConditionEvaluator  # noqa: E402

CE = ConditionEvaluator(IndicatorCalculator())


# ---------------------------------------------------------------------------
# conditions.py helpers
# ---------------------------------------------------------------------------

def cond_cfg(indicator, operator, value_type="static", static_value=None,
             compare_indicator=None, indicator_params=None,
             compare_indicator_params=None, extra=None):
    cfg = {"id": "c", "indicator": indicator, "operator": operator}
    if value_type != "static":
        cfg["value_type"] = value_type
    if static_value is not None:
        cfg["static_value"] = static_value
    if compare_indicator is not None:
        cfg["compare_indicator"] = compare_indicator
    if indicator_params is not None:
        cfg["indicator_params"] = indicator_params
    if compare_indicator_params is not None:
        cfg["compare_indicator_params"] = compare_indicator_params
    if extra:
        cfg.update(extra)
    return cfg


def group_cfg(logic, conditions, sub_groups=None):
    cfg = {"id": "g", "logic": logic, "conditions": conditions}
    if sub_groups is not None:
        cfg["sub_groups"] = sub_groups
    return cfg


def condition_cases(rng):
    cases = []

    def add(cfg, current, previous=None):
        case = {"config": cfg, "current": current, "previous": previous}
        try:
            cond = Condition(**cfg)
            case["expected"] = CE.evaluate_condition(cond, current, previous)
        except Exception as e:  # Python raises -> Rust parse/eval must error
            case["error"] = type(e).__name__
        cases.append(case)

    R = IndicatorType.RSI
    # --- indicator-value key resolution across every indicator type ---
    add(cond_cfg(IndicatorType.PRICE, ComparisonOperator.GREATER_THAN, static_value=100.0),
        {"price": 150.0})
    add(cond_cfg(IndicatorType.VOLUME, ComparisonOperator.LESS_THAN, static_value=500.0),
        {"volume": 100.0})
    add(cond_cfg(IndicatorType.AI_BUY, ComparisonOperator.EQUAL, static_value=1.0), {"ai_buy": 1.0})
    add(cond_cfg(IndicatorType.AI_SELL, ComparisonOperator.EQUAL, static_value=1.0), {"ai_sell": 0.0})
    add(cond_cfg(IndicatorType.BULL_FLAG, ComparisonOperator.GREATER_THAN, static_value=0.0),
        {"bull_flag": 1.0})
    add(cond_cfg(R, ComparisonOperator.GREATER_THAN, static_value=30.0), {"rsi_14": 45.0})
    add(cond_cfg(R, ComparisonOperator.GREATER_THAN, static_value=30.0, indicator_params={"period": 7}),
        {"rsi_7": 45.0})
    for period in ("7", 7.0, True, None):
        add(cond_cfg(R, ComparisonOperator.GREATER_THAN, static_value=30.0,
                     indicator_params={"period": period}),
            {"rsi_" + str(period): 45.0})
    add(cond_cfg(IndicatorType.MACD, ComparisonOperator.GREATER_THAN, static_value=0.0),
        {"macd_12_26_9": 0.5})
    add(cond_cfg(IndicatorType.MACD_SIGNAL, ComparisonOperator.GREATER_THAN, static_value=0.0),
        {"macd_signal_12_26_9": 0.5})
    add(cond_cfg(IndicatorType.MACD_HISTOGRAM, ComparisonOperator.GREATER_THAN, static_value=0.0),
        {"macd_histogram_12_26_9": 0.5})
    add(cond_cfg(IndicatorType.MACD, ComparisonOperator.GREATER_THAN, static_value=0.0,
                 indicator_params={"fast_period": 5, "slow_period": 35, "signal_period": 5}),
        {"macd_5_35_5": 0.5})
    add(cond_cfg(IndicatorType.SMA, ComparisonOperator.GREATER_THAN, static_value=0.0), {"sma_20": 5.0})
    add(cond_cfg(IndicatorType.EMA, ComparisonOperator.GREATER_THAN, static_value=0.0,
                 indicator_params={"period": 50}), {"ema_50": 5.0})
    add(cond_cfg(IndicatorType.BOLLINGER_UPPER, ComparisonOperator.GREATER_THAN, static_value=0.0),
        {"bb_upper_20_2": 5.0})
    add(cond_cfg(IndicatorType.BOLLINGER_MIDDLE, ComparisonOperator.GREATER_THAN, static_value=0.0),
        {"bb_middle_20_2": 5.0})
    add(cond_cfg(IndicatorType.BOLLINGER_LOWER, ComparisonOperator.GREATER_THAN, static_value=0.0,
                 indicator_params={"period": 10, "std_dev": 1.5}), {"bb_lower_10_1.5": 5.0})
    add(cond_cfg(IndicatorType.STOCHASTIC_K, ComparisonOperator.GREATER_THAN, static_value=0.0),
        {"stoch_k_14_3": 5.0})
    add(cond_cfg(IndicatorType.STOCHASTIC_D, ComparisonOperator.GREATER_THAN, static_value=0.0,
                 indicator_params={"k_period": 5, "d_period": 5}), {"stoch_d_5_5": 5.0})
    add(cond_cfg(IndicatorType.VOLUME_RSI, ComparisonOperator.GREATER_THAN, static_value=0.0),
        {"volume_rsi_14": 5.0})
    add(cond_cfg(R, ComparisonOperator.GREATER_THAN, static_value=30.0), {})  # missing
    add(cond_cfg(R, ComparisonOperator.GREATER_THAN, static_value=None), {"rsi_14": 45.0})

    # --- simple operators, boundaries and equality ---
    for op, value, current in [
        ("greater_than", 30.0, 30.0),
        ("greater_equal", 30.0, 30.0),
        ("less_than", 30.0, 30.0),
        ("less_equal", 30.0, 30.0),
    ]:
        add(cond_cfg(R, op, static_value=value), {"rsi_14": current})
    add(cond_cfg(R, "equal", static_value=50.0), {"rsi_14": 50.0 + 1e-10})   # within 1e-9
    add(cond_cfg(R, "equal", static_value=50.0), {"rsi_14": 50.0000001})     # outside 1e-9
    add(cond_cfg(R, "equal", static_value=50.0), {"rsi_14": 50.0})

    # --- indicator vs indicator ---
    add(cond_cfg(IndicatorType.MACD, "greater_than", value_type="indicator",
                 compare_indicator=IndicatorType.MACD_SIGNAL),
        {"macd_12_26_9": 0.5, "macd_signal_12_26_9": 0.3})
    add(cond_cfg(IndicatorType.PRICE, "less_than", value_type="indicator",
                 compare_indicator=IndicatorType.BOLLINGER_LOWER),
        {"price": 89.0, "bb_lower_20_2": 90.0})
    add(cond_cfg(IndicatorType.MACD, "greater_than", value_type="indicator",
                 compare_indicator=IndicatorType.MACD_SIGNAL),
        {"macd_12_26_9": 0.5})
    add(cond_cfg(R, "greater_than", value_type="indicator"), {"rsi_14": 45.0})

    # --- crossing_above / crossing_below ---
    add(cond_cfg(R, "crossing_above", static_value=30.0), {"rsi_14": 32.0}, {"rsi_14": 28.0})
    add(cond_cfg(R, "crossing_above", static_value=30.0), {"rsi_14": 35.0}, {"rsi_14": 32.0})
    add(cond_cfg(R, "crossing_below", static_value=70.0), {"rsi_14": 68.0}, {"rsi_14": 72.0})
    add(cond_cfg(R, "crossing_below", static_value=70.0), {"rsi_14": 65.0}, {"rsi_14": 68.0})
    add(cond_cfg(R, "crossing_above", static_value=30.0), {"rsi_14": 32.0}, None)
    add(cond_cfg(R, "crossing_above", static_value=30.0), {"rsi_14": 32.0}, {})
    add(cond_cfg(IndicatorType.MACD_HISTOGRAM, "crossing_above", static_value=0.0),
        {"macd_histogram_12_26_9": 1e-8}, {"macd_histogram_12_26_9": -1e-8})
    add(cond_cfg(IndicatorType.MACD_HISTOGRAM, "crossing_above", static_value=0.0),
        {"macd_histogram_12_26_9": 0.5}, {"macd_histogram_12_26_9": -0.3})
    add(cond_cfg(IndicatorType.MACD, "crossing_above", value_type="indicator",
                 compare_indicator=IndicatorType.MACD_SIGNAL),
        {"macd_12_26_9": 0.5, "macd_signal_12_26_9": 0.3},
        {"macd_12_26_9": 0.2, "macd_signal_12_26_9": 0.3})
    add(cond_cfg(IndicatorType.MACD, "crossing_above", value_type="indicator",
                 compare_indicator=IndicatorType.MACD_SIGNAL),
        {"macd_12_26_9": 0.5, "macd_signal_12_26_9": 0.3},
        {"macd_12_26_9": 0.2})  # previous compare missing

    # --- increasing / decreasing ---
    add(cond_cfg(R, "increasing", static_value=0), {"rsi_14": 45.0}, {"rsi_14": 40.0})
    add(cond_cfg(R, "increasing", static_value=0), {"rsi_14": 35.0}, {"rsi_14": 40.0})
    add(cond_cfg(R, "decreasing", static_value=0), {"rsi_14": 35.0}, {"rsi_14": 40.0})
    add(cond_cfg(R, "increasing", static_value=10.0), {"rsi_14": 55.0}, {"rsi_14": 50.0})
    add(cond_cfg(R, "increasing", static_value=20.0), {"rsi_14": 52.0}, {"rsi_14": 50.0})
    add(cond_cfg(R, "decreasing", static_value=10.0), {"rsi_14": 45.0}, {"rsi_14": 50.0})
    add(cond_cfg(R, "increasing", static_value=0), {"rsi_14": 45.0}, None)
    add(cond_cfg(IndicatorType.MACD_HISTOGRAM, "increasing", static_value=0),
        {"macd_histogram_12_26_9": 0.5}, {"macd_histogram_12_26_9": 0.0})
    add(cond_cfg(IndicatorType.MACD_HISTOGRAM, "decreasing", static_value=0),
        {"macd_histogram_12_26_9": -0.5}, {"macd_histogram_12_26_9": 0.0})
    add(cond_cfg(IndicatorType.MACD_HISTOGRAM, "decreasing", static_value=0.0),
        {"macd_histogram_12_26_9": -1.0}, {"macd_histogram_12_26_9": -0.5})

    # --- validation errors ---
    add({"id": "c", "indicator": "not_an_indicator", "operator": "greater_than"}, {"price": 1.0})
    add({"id": "c", "indicator": "rsi", "operator": "not_an_operator"}, {"rsi_14": 1.0})
    add({"id": "c", "operator": "greater_than"}, {"price": 1.0})  # missing indicator
    add(cond_cfg(R, "greater_than", static_value=1.0, indicator_params=["bad"]), {"rsi_14": 1.0})

    # --- seeded random static comparisons across indicator/value combos ---
    keys = {
        "rsi": ["rsi_14", "rsi_7"],
        "macd": ["macd_12_26_9"],
        "macd_signal": ["macd_signal_12_26_9"],
        "macd_histogram": ["macd_histogram_12_26_9"],
        "price": ["price"],
        "sma": ["sma_20"],
        "ema": ["ema_20"],
        "bollinger_upper": ["bb_upper_20_2"],
        "bollinger_lower": ["bb_lower_20_2"],
        "stochastic_k": ["stoch_k_14_3"],
        "volume": ["volume"],
        "volume_rsi": ["volume_rsi_14"],
    }
    ops = ["greater_than", "less_than", "greater_equal", "less_equal", "equal",
           "crossing_above", "crossing_below", "increasing", "decreasing"]
    for _ in range(120):
        ind = rng.choice(list(keys))
        op = rng.choice(ops)
        k = rng.choice(keys[ind])
        cur = round(rng.uniform(-5.0, 105.0), 6)
        prev = round(rng.uniform(-5.0, 105.0), 6)
        thr = round(rng.uniform(-5.0, 105.0), 6)
        has_prev = rng.random() < 0.75
        add(cond_cfg(ind, op, static_value=thr), {k: cur},
            {k: prev} if has_prev else None)
    return cases


def group_cases(rng):
    cases = []

    def add(cfg, current, previous=None):
        case = {"config": cfg, "current": current, "previous": previous}
        try:
            grp = ConditionGroup(**cfg)
            case["expected"] = CE.evaluate_group(grp, current, previous)
        except Exception as e:
            case["error"] = type(e).__name__
        cases.append(case)

    c_rsi_lt30 = cond_cfg(IndicatorType.RSI, "less_than", static_value=30.0)
    c_rsi_gt30 = cond_cfg(IndicatorType.RSI, "greater_than", static_value=30.0)
    c_price_gt100 = cond_cfg(IndicatorType.PRICE, "greater_than", static_value=100.0)
    c_vol_gt9999 = cond_cfg(IndicatorType.VOLUME, "greater_than", static_value=9999.0)
    c_macd_cross = cond_cfg(IndicatorType.MACD, "crossing_above", value_type="indicator",
                            compare_indicator=IndicatorType.MACD_SIGNAL)

    add(group_cfg("and", [c_rsi_lt30, c_price_gt100]), {"rsi_14": 25.0, "price": 150.0})
    add(group_cfg("and", [c_rsi_lt30, c_price_gt100]), {"rsi_14": 25.0, "price": 150.0},
        {"rsi_14": 26.0, "price": 140.0})
    add(group_cfg("and", [c_rsi_lt30, c_price_gt100]), {"rsi_14": 25.0, "price": 50.0})
    add(group_cfg("or", [c_rsi_lt30, c_price_gt100]), {"rsi_14": 25.0, "price": 50.0})
    add(group_cfg("or", [c_rsi_gt30, c_vol_gt9999]), {"rsi_14": 25.0, "volume": 500.0})
    add(group_cfg("and", []), {})
    add(group_cfg("or", []), {})
    inner = group_cfg("and", [c_rsi_lt30, c_price_gt100])
    add(group_cfg("or", [c_vol_gt9999], sub_groups=[inner]),
        {"rsi_14": 25.0, "price": 150.0, "volume": 500.0})
    add(group_cfg("and", [c_macd_cross], sub_groups=[group_cfg("and", [])]),
        {"macd_12_26_9": 0.5, "macd_signal_12_26_9": 0.3},
        {"macd_12_26_9": 0.2, "macd_signal_12_26_9": 0.3})
    add({"id": "g", "logic": "nonsense", "conditions": [c_rsi_lt30]}, {"rsi_14": 25.0})
    add({"id": "g", "conditions": [c_rsi_lt30]}, {"rsi_14": 25.0})  # default logic AND
    add(group_cfg("and", []), {"rsi_14": 25.0}, None)

    # seeded random nested groups
    for _ in range(60):
        conditions = []
        current = {}
        for _ in range(rng.randint(0, 3)):
            ind, k, lo = rng.choice([("rsi", "rsi_14", 0.0), ("price", "price", 100.0),
                                     ("volume", "volume", 100.0)])
            conditions.append(cond_cfg(ind, rng.choice(["greater_than", "less_than"]),
                                       static_value=round(rng.uniform(lo, lo + 50.0), 4)))
            current[k] = round(rng.uniform(lo - 20.0, lo + 70.0), 4)
        cfg = group_cfg(rng.choice(["and", "or"]), conditions)
        if rng.random() < 0.5:
            cfg["sub_groups"] = [group_cfg(rng.choice(["and", "or"]), [c_price_gt100])]
            current.setdefault("price", round(rng.uniform(90.0, 120.0), 4))
        add(cfg, current)
    return cases


# ---------------------------------------------------------------------------
# phase_conditions.py helpers
# ---------------------------------------------------------------------------

def phase_case(evaluator, expression, current, previous, legacy_logic, capture_details):
    case = {
        "mode": "expression",
        "expression": expression,
        "current": current,
        "previous": previous,
        "legacy_logic": legacy_logic,
        "direction": evaluator.position_direction,
        "capture_details": capture_details,
    }
    try:
        result = evaluator.evaluate_expression(expression, current, previous,
                                               legacy_logic, capture_details)
        if capture_details:
            case["expected"], case["details"] = result
        else:
            case["expected"] = result
    except Exception as e:
        case["error"] = type(e).__name__
    return case


def phase_state_case(evaluator, expression, current, legacy_logic, capture_details):
    case = {
        "mode": "as_state",
        "expression": expression,
        "current": current,
        "previous": None,
        "legacy_logic": legacy_logic,
        "direction": evaluator.position_direction,
        "capture_details": capture_details,
    }
    try:
        result = evaluator.evaluate_expression_as_state(
            expression, current, capture_details, legacy_logic)
        if capture_details:
            case["expected"], case["details"] = result
        else:
            case["expected"] = result
    except Exception as e:
        case["error"] = type(e).__name__
    return case


def cond_p(type_, operator, value=0, timeframe="FIVE_MINUTE", **kw):
    c = {"type": type_, "operator": operator, "value": value, "timeframe": timeframe}
    c.update(kw)
    return c


def grouped(groups, group_logic="and"):
    return {"groups": groups, "groupLogic": group_logic}


def phase_expression_cases(rng):
    calc = IndicatorCalculator()
    cases = []
    # Real strategy shapes (frontend sampleBots.ts): BB% crossing, RSI gate,
    # AI equal, VWAP/EMA crosses.
    bb = grouped([{"id": "g1", "logic": "and", "conditions": [
        cond_p("bb_percent", "crossing_above", 10, "FIFTEEN_MINUTE", period=20, std_dev=2)]}])
    bb_tp = grouped([{"id": "g2", "logic": "or", "conditions": [
        cond_p("bb_percent", "crossing_below", 90, "THREE_MINUTE", period=20, std_dev=2)]}])
    rsi = grouped([{"id": "g3", "logic": "and", "conditions": [
        cond_p("rsi", "greater_than", 50, "FIFTEEN_MINUTE", period=14),
        cond_p("rsi", "greater_than", 55, "FIVE_MINUTE", period=14),
        cond_p("rsi", "greater_than", 60, "ONE_MINUTE", period=14)]}])
    ai = grouped([{"id": "g4", "logic": "and", "conditions": [
        cond_p("ai_buy", "equal", 1, "FIFTEEN_MINUTE"),
        cond_p("volume_rsi", "greater_than", 60, "FIFTEEN_MINUTE", period=14)]}])
    ema = [cond_p("ema_cross", "crossing_above", 0, "FIVE_MINUTE", period=50)]
    flat = [
        cond_p("rsi", "less_than", 50, "FIVE_MINUTE"),
        cond_p("volume", "greater_than", 10, "FIVE_MINUTE"),
    ]
    expressions = [
        (bb, {"FIFTEEN_MINUTE_price": 10.5, "FIFTEEN_MINUTE_bb_upper_20_2": 12.0,
              "FIFTEEN_MINUTE_bb_lower_20_2": 10.0,
              "prev_FIFTEEN_MINUTE_price": 9.9, "prev_FIFTEEN_MINUTE_bb_upper_20_2": 12.0,
              "prev_FIFTEEN_MINUTE_bb_lower_20_2": 10.0}, "and"),
        (bb_tp, {"THREE_MINUTE_price": 10.9, "THREE_MINUTE_bb_upper_20_2": 11.0,
                 "THREE_MINUTE_bb_lower_20_2": 10.0,
                 "prev_THREE_MINUTE_price": 10.95, "prev_THREE_MINUTE_bb_upper_20_2": 11.0,
                 "prev_THREE_MINUTE_bb_lower_20_2": 10.0}, "and"),
        (rsi, {"FIFTEEN_MINUTE_rsi_14": 55.0, "FIVE_MINUTE_rsi_14": 60.0,
               "ONE_MINUTE_rsi_14": 65.0}, "and"),
        (rsi, {"FIFTEEN_MINUTE_rsi_14": 55.0}, "and"),
        (ai, {"ai_buy": 1.0, "FIFTEEN_MINUTE_volume_rsi_14": 70.0}, "and"),
        (ema, {"FIVE_MINUTE_price": 101.0, "FIVE_MINUTE_ema_50": 100.0,
               "prev_FIVE_MINUTE_price": 99.0, "prev_FIVE_MINUTE_ema_50": 100.0}, "and"),
        (flat, {"FIVE_MINUTE_rsi_14": 30.0, "FIVE_MINUTE_volume": 100.0}, "and"),
        (flat, {"FIVE_MINUTE_rsi_14": 30.0}, "or"),
        (None, {}, "and"),
        ([], {}, "and"),
        ({}, {}, "and"),
        ("invalid", {}, "and"),
        ({"foo": 1}, {}, "and"),
        (grouped([], "and"), {}, "and"),
        (grouped([{"id": "g", "conditions": []}], "and"), {}, "and"),
        (grouped([{"id": "g", "logic": "or", "conditions": []}], "and"), {}, "and"),
    ]
    for expr, current, logic in expressions:
        for capture in (False, True):
            cases.append(phase_case(PhaseConditionEvaluator(calc), expr, current, None, logic, capture))

    # --- per-operator / per-indicator crafted cases ---
    def add_one(expr, current, previous=None, direction=None, logic="and", capture=True):
        cases.append(phase_case(PhaseConditionEvaluator(calc, direction),
                                expr, current, previous, logic, capture))

    # simple comparisons
    for op, cur, val in [("greater_than", 45.0, 30), ("greater_than", 25.0, 30),
                         ("less_than", 25.0, 30), ("greater_equal", 30.0, 30),
                         ("less_equal", 30.0, 30), ("equal", 30.0, 30), ("not_equal", 30.0, 30),
                         ("equal", 30.0, 30.0000000001), ("weird_op", 30.0, 30)]:
        add_one([cond_p("rsi", op, val)], {"FIVE_MINUTE_rsi_14": cur})
    # missing indicator + missing_reason
    add_one([cond_p("rsi", "greater_than", 30)], {})
    add_one([cond_p("rsi", "greater_than", 30, "ONE_DAY")],
            {"ONE_DAY_missing_reason": "not enough ONE_DAY candles: 11/30"})
    add_one([cond_p("indicator_only", "greater_than", 30)], {"indicator_only": 1.0})
    add_one([{"operator": "greater_than", "value": 30}], {"FIVE_MINUTE_price": 40.0})

    # crossing via prev_ keys / cycle fallback / noise
    add_one([cond_p("rsi", "crossing_above", 30)],
            {"FIVE_MINUTE_rsi_14": 35.0, "prev_FIVE_MINUTE_rsi_14": 25.0})
    add_one([cond_p("rsi", "crossing_above", 30)],
            {"FIVE_MINUTE_rsi_14": 35.0, "prev_FIVE_MINUTE_rsi_14": 32.0})
    add_one([cond_p("rsi", "crossing_below", 70)],
            {"FIVE_MINUTE_rsi_14": 65.0, "prev_FIVE_MINUTE_rsi_14": 75.0})
    add_one([cond_p("rsi", "crossing_above", 30)], {"FIVE_MINUTE_rsi_14": 35.0}, {"FIVE_MINUTE_rsi_14": 25.0})
    add_one([cond_p("rsi", "crossing_above", 30)], {"FIVE_MINUTE_rsi_14": 35.0})
    add_one([cond_p("rsi", "crossing_below", 90)],
            {"FIVE_MINUTE_rsi_14": 80.84, "prev_FIVE_MINUTE_rsi_14": 83.83},
            {"FIVE_MINUTE_rsi_14": 90.08})
    add_one([cond_p("rsi", "crossing_below", 90)],
            {"FIVE_MINUTE_rsi_14": 80.0, "prev_FIVE_MINUTE_rsi_14": 83.0},
            {"FIVE_MINUTE_rsi_14": 95.0})
    add_one([cond_p("macd", "crossing_above", 0, fast_period=12, slow_period=26, signal_period=9)],
            {"FIVE_MINUTE_macd_histogram_12_26_9": 1e-8,
             "prev_FIVE_MINUTE_macd_histogram_12_26_9": -1e-8})
    add_one([cond_p("bb_percent", "crossing_below", 90, "THREE_MINUTE", period=20, std_dev=2)],
            {"THREE_MINUTE_price": 1.975e-05, "THREE_MINUTE_bb_upper_20_2": 1.9812e-05,
             "THREE_MINUTE_bb_lower_20_2": 1.9489e-05,
             "prev_THREE_MINUTE_price": 1.975e-05, "prev_THREE_MINUTE_bb_upper_20_2": 1.9803e-05,
             "prev_THREE_MINUTE_bb_lower_20_2": 1.9475e-05},
            {"THREE_MINUTE_price": 1.973e-05, "THREE_MINUTE_bb_upper_20_2": 1.976e-05,
             "THREE_MINUTE_bb_lower_20_2": 1.9455e-05})
    # vwap / sma_cross / ema_cross crossings
    add_one([cond_p("vwap", "crossing_above", 0)],
            {"FIVE_MINUTE_price": 101.0, "FIVE_MINUTE_vwap": 100.0,
             "prev_FIVE_MINUTE_price": 99.0, "prev_FIVE_MINUTE_vwap": 100.0})
    add_one([cond_p("sma_cross", "crossing_above", 0, period=50)],
            {"FIVE_MINUTE_price": 101.0, "FIVE_MINUTE_sma_50": 100.0,
             "prev_FIVE_MINUTE_price": 99.0, "prev_FIVE_MINUTE_sma_50": 100.0})
    add_one([cond_p("ema_cross", "crossing_below", 0, period=50)],
            {"FIVE_MINUTE_price": 99.0, "FIVE_MINUTE_ema_50": 100.0,
             "prev_FIVE_MINUTE_price": 101.0, "prev_FIVE_MINUTE_ema_50": 100.0})

    # direction changes (cycle-first then prev_ fallback)
    add_one([cond_p("rsi", "increasing", 0)], {"FIVE_MINUTE_rsi_14": 45.0}, {"FIVE_MINUTE_rsi_14": 40.0})
    add_one([cond_p("rsi", "decreasing", 10)], {"FIVE_MINUTE_rsi_14": 45.0}, {"FIVE_MINUTE_rsi_14": 50.0})
    add_one([cond_p("rsi", "increasing", 0)],
            {"FIVE_MINUTE_rsi_14": 45.0, "prev_FIVE_MINUTE_rsi_14": 40.0})
    add_one([cond_p("rsi", "increasing", 0)], {"FIVE_MINUTE_rsi_14": 5.0},
            {"FIVE_MINUTE_rsi_14": 0.0})
    add_one([cond_p("rsi", "decreasing", 0)], {"FIVE_MINUTE_rsi_14": -5.0},
            {"FIVE_MINUTE_rsi_14": 0.0})
    add_one([cond_p("rsi", "increasing", 0)], {"FIVE_MINUTE_rsi_14": 45.0})
    add_one([cond_p("ema_cross", "increasing", 0, period=50)],
            {"FIVE_MINUTE_ema_50": 100.0}, {"FIVE_MINUTE_ema_50": 99.0})
    add_one([cond_p("vwap", "increasing", 0)],
            {"FIVE_MINUTE_vwap": 100.0}, {"FIVE_MINUTE_vwap": 99.0})

    # direction filtering
    long_only = [{"type": "rsi", "operator": "greater_than", "value": 30,
                  "timeframe": "FIVE_MINUTE", "direction": "long"}]
    short_only = [{"type": "rsi", "operator": "less_than", "value": 30,
                   "timeframe": "FIVE_MINUTE", "direction": "short"}]
    mixed = long_only + short_only
    ind = {"FIVE_MINUTE_rsi_14": 45.0}
    for d in (None, "long", "short"):
        add_one(long_only + [cond_p("volume", "greater_than", 0)], ind, direction=d, logic="and")
    for d in (None, "long", "short"):
        add_one(short_only + [cond_p("volume", "greater_than", 0)], ind, direction=d, logic="or")
    for d in (None, "long", "short"):
        add_one(mixed, ind, direction=d, logic="and")
    gdir = grouped([
        {"id": "gl", "logic": "and", "conditions": [
            {"type": "rsi", "operator": "greater_than", "value": 30,
             "timeframe": "FIVE_MINUTE", "direction": "long"}]},
        {"id": "gs", "logic": "and", "conditions": [
            {"type": "rsi", "operator": "less_than", "value": 30,
             "timeframe": "FIVE_MINUTE", "direction": "short"}]},
    ])
    for d in (None, "long", "short"):
        add_one(gdir, ind, direction=d, logic="and")

    # negate + capture details
    add_one([dict(cond_p("rsi", "less_than", 50), negate=True)], {"FIVE_MINUTE_rsi_14": 30.0})
    add_one([dict(cond_p("rsi", "less_than", 50), negate=False)], {"FIVE_MINUTE_rsi_14": 30.0})
    add_one([dict(cond_p("rsi", "less_than", 50), negate=True)], {"FIVE_MINUTE_rsi_14": 30.0},
            capture=True)

    # every indicator type through _get_indicator_value
    ind_values = {
        "rsi": cond_p("rsi", "greater_than", 0, period=7),
        "macd": cond_p("macd", "greater_than", 0),
        "bb_percent": cond_p("bb_percent", "greater_than", 0, period=20, std_dev=2),
        "ema_cross": cond_p("ema_cross", "greater_than", 0, period=50),
        "sma_cross": cond_p("sma_cross", "greater_than", 0, period=50),
        "stochastic": cond_p("stochastic", "greater_than", 0, period=14),
        "price_change": cond_p("price_change", "greater_than", 0),
        "volume": cond_p("volume", "greater_than", 0),
        "volume_rsi": cond_p("volume_rsi", "greater_than", 0, period=14),
        "gap_fill_pct": cond_p("gap_fill_pct", "greater_than", 0),
        "vwap": cond_p("vwap", "greater_than", 0),
        "ai_buy": cond_p("ai_buy", "equal", 1),
        "ai_sell": cond_p("ai_sell", "equal", 1),
        "bull_flag": cond_p("bull_flag", "greater_than", 0),
        "vwap_bounce_up": cond_p("vwap_bounce_up", "greater_than", 0),
        "vwap_bounce_down": cond_p("vwap_bounce_down", "greater_than", 0),
        "qfl_crack": cond_p("qfl_crack", "greater_than", 0),
        "spread_pct": cond_p("spread_pct", "less_than", 1),
        "unknown_type": cond_p("unknown_type", "greater_than", 0),
    }
    base_current = {
        "FIVE_MINUTE_rsi_7": 45.0, "FIVE_MINUTE_macd_histogram_12_26_9": 0.5,
        "FIVE_MINUTE_price": 100.0, "FIVE_MINUTE_bb_upper_20_2": 110.0,
        "FIVE_MINUTE_bb_lower_20_2": 90.0, "FIVE_MINUTE_ema_50": 99.0,
        "FIVE_MINUTE_sma_50": 98.0, "FIVE_MINUTE_stoch_k_14_3": 75.0,
        "prev_FIVE_MINUTE_price": 98.0, "FIVE_MINUTE_volume": 5000.0,
        "FIVE_MINUTE_volume_rsi_14": 60.0, "FIVE_MINUTE_gap_fill_pct": 5.0,
        "FIVE_MINUTE_vwap": 95.0, "ai_buy": 1.0, "ai_sell": 0.0, "bull_flag": 1.0,
        "vwap_bounce_up": 1.0, "vwap_bounce_down": 0.0, "qfl_crack": 1.0, "spread_pct": 0.5,
    }
    for cond in ind_values.values():
        add_one([cond], base_current)
    # bb_percent with upper == lower -> 50.0
    add_one([cond_p("bb_percent", "equal", 50)],
            {"FIVE_MINUTE_price": 100.0, "FIVE_MINUTE_bb_upper_20_2": 100.0,
             "FIVE_MINUTE_bb_lower_20_2": 100.0})
    # price_change with zero prev -> None
    add_one([cond_p("price_change", "greater_than", 0)],
            {"FIVE_MINUTE_price": 100.0, "prev_FIVE_MINUTE_price": 0.0})

    # evaluate_expression_as_state cases
    for expr, current in [
        (bb, {"FIFTEEN_MINUTE_price": 10.5, "FIFTEEN_MINUTE_bb_upper_20_2": 12.0,
              "FIFTEEN_MINUTE_bb_lower_20_2": 10.0}),
        ([cond_p("rsi", "crossing_above", 30)], {"FIVE_MINUTE_rsi_14": 35.0}),
        ([cond_p("rsi", "crossing_below", 70)], {"FIVE_MINUTE_rsi_14": 65.0}),
        ([cond_p("rsi", "crossing_above", 30)], {"FIVE_MINUTE_rsi_14": 25.0}),
        ([cond_p("rsi", "greater_than", 30)], {"FIVE_MINUTE_rsi_14": 35.0}),
        (grouped([{"id": "g", "conditions": [
            {"type": "rsi", "operator": "crossing_below", "value": 30, "timeframe": "FIVE_MINUTE"}]}]),
         {"FIVE_MINUTE_rsi_14": 25.0}),
    ]:
        for logic in ("and", "or"):
            for capture in (False, True):
                cases.append(phase_state_case(PhaseConditionEvaluator(calc), expr, current, logic, capture))

    # seeded random phase cases
    types = ["rsi", "macd", "bb_percent", "ema_cross", "sma_cross", "stochastic",
             "price_change", "volume", "volume_rsi", "gap_fill_pct", "vwap",
             "ai_buy", "ai_sell", "bull_flag", "spread_pct"]
    ops = ["greater_than", "less_than", "greater_equal", "less_equal", "equal",
           "not_equal", "crossing_above", "crossing_below", "increasing", "decreasing"]
    tfs = ["FIVE_MINUTE", "FIFTEEN_MINUTE", "ONE_MINUTE"]
    for _ in range(120):
        n = rng.randint(1, 3)
        conds = []
        current = {}
        for _ in range(n):
            t = rng.choice(types)
            op = rng.choice(ops)
            tf = rng.choice(tfs)
            c = cond_p(t, op, round(rng.uniform(0.0, 100.0), 6), tf)
            if rng.random() < 0.5:
                c["negate"] = rng.choice([True, False])
            conds.append(c)
            # populate a plausible current key for each indicator type
            current.update(_random_indicators(t, tf, rng))
        prev_ok = rng.random() < 0.6
        previous = current if prev_ok else None
        direction = rng.choice([None, "long", "short"])
        logic = rng.choice(["and", "or"])
        capture = rng.random() < 0.5
        if rng.random() < 0.5:
            expr = conds
        else:
            expr = grouped([{"id": "g", "logic": logic, "conditions": conds}], logic)
        cases.append(phase_case(PhaseConditionEvaluator(calc, direction), expr, current,
                                previous, logic, capture))
    return cases


def _random_indicators(t, tf, rng):
    v = lambda: round(rng.uniform(0.0, 100.0), 6)  # noqa: E731
    if t == "rsi":
        return {f"{tf}_rsi_14": v(), f"prev_{tf}_rsi_14": v()}
    if t == "macd":
        return {f"{tf}_macd_histogram_12_26_9": v(), f"prev_{tf}_macd_histogram_12_26_9": v()}
    if t == "bb_percent":
        return {f"{tf}_price": v(), f"{tf}_bb_upper_20_2": v() + 50.0, f"{tf}_bb_lower_20_2": v(),
                f"prev_{tf}_price": v(), f"prev_{tf}_bb_upper_20_2": v() + 50.0,
                f"prev_{tf}_bb_lower_20_2": v()}
    if t in ("ema_cross", "sma_cross", "vwap"):
        base = {"ema_cross": "ema_50", "sma_cross": "sma_50", "vwap": "vwap"}[t]
        return {f"{tf}_price": v(), f"{tf}_{base}": v(),
                f"prev_{tf}_price": v(), f"prev_{tf}_{base}": v()}
    if t == "stochastic":
        return {f"{tf}_stoch_k_14_3": v(), f"prev_{tf}_stoch_k_14_3": v()}
    if t == "price_change":
        return {f"{tf}_price": v(), f"prev_{tf}_price": v()}
    if t == "volume":
        return {f"{tf}_volume": v(), f"prev_{tf}_volume": v()}
    if t == "volume_rsi":
        return {f"{tf}_volume_rsi_14": v(), f"prev_{tf}_volume_rsi_14": v()}
    if t == "gap_fill_pct":
        return {f"{tf}_gap_fill_pct": v(), f"prev_{tf}_gap_fill_pct": v()}
    if t in ("ai_buy", "ai_sell", "bull_flag", "spread_pct"):
        return {t: round(rng.uniform(0.0, 1.0), 6), f"prev_{t}": round(rng.uniform(0.0, 1.0), 6)}
    return {}


def required_cases():
    calc = IndicatorCalculator()
    ev = PhaseConditionEvaluator(calc)
    expressions = []
    # one expression per indicator type, grouped and flat
    all_conds = [
        cond_p("rsi", "greater_than", 30, "FIVE_MINUTE", period=7),
        cond_p("macd", "greater_than", 0, "FIVE_MINUTE", fast_period=5, slow_period=35, signal_period=5),
        cond_p("bb_percent", "less_than", 20, "FIFTEEN_MINUTE", period=10, std_dev=1.5),
        cond_p("ema_cross", "greater_than", 0, "FIVE_MINUTE"),
        cond_p("ema", "greater_than", 0, "FIVE_MINUTE", period=9),
        cond_p("sma_cross", "greater_than", 0, "FIVE_MINUTE"),
        cond_p("sma", "greater_than", 0, "FIVE_MINUTE", period=5),
        cond_p("stochastic", "greater_than", 0, "FIVE_MINUTE", period=5),
        cond_p("volume", "greater_than", 0, "FIVE_MINUTE"),
        cond_p("volume_rsi", "greater_than", 0, "FIVE_MINUTE", period=7),
        cond_p("gap_fill_pct", "greater_than", 0, "FIVE_MINUTE"),
        cond_p("price_change", "greater_than", 0, "FIVE_MINUTE"),
        cond_p("vwap", "greater_than", 0, "FIVE_MINUTE"),
        cond_p("qfl_crack", "greater_than", 0, "THREE_MINUTE", base_timeframe="FIFTEEN_MINUTE"),
        cond_p("ai_buy", "equal", 1, "FIFTEEN_MINUTE"),
        cond_p("bull_flag", "greater_than", 0, "FIVE_MINUTE"),
        cond_p("vwap_bounce_up", "greater_than", 0, "FIVE_MINUTE"),
        cond_p("unknown_type", "greater_than", 0, "FIVE_MINUTE"),
        {"indicator": "rsi", "operator": "greater_than", "value": 30, "timeframe": "FIVE_MINUTE"},
    ]
    expressions.append(all_conds)
    expressions.append(grouped([{"id": "g", "conditions": all_conds}]))
    expressions.append(grouped([{"id": "g", "conditions": []}]))
    expressions.append([])
    expressions.append({})
    expressions.append(None)
    expressions.append("invalid")
    expressions.append(grouped([]))
    expressions.append([cond_p("rsi", "greater_than", 30)])  # all defaults
    expressions.append([cond_p("macd", "greater_than", 0)])  # all defaults
    expressions.append([cond_p("vwap", "greater_than", 0, "ONE_MINUTE")])
    cases = []
    for expr in expressions:
        case = {"expression": expr}
        try:
            case["expected"] = sorted(ev.get_required_indicators_from_expression(expr))
        except Exception as e:
            case["error"] = type(e).__name__
        cases.append(case)
    # direct get_required_indicators over a flat list
    for conds in ([], [cond_p("rsi", "greater_than", 30)], all_conds):
        case = {"expression": conds}
        try:
            case["expected"] = sorted(ev.get_required_indicators(conds))
        except Exception as e:
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def main():
    rng = random.Random(20261013)
    data = {
        "condition": condition_cases(rng),
        "group": group_cases(rng),
        "phase": phase_expression_cases(rng),
        "required": required_cases(),
    }
    OUT.write_text(json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n")
    print(f"wrote {len(data['condition'])} condition / {len(data['group'])} group / "
          f"{len(data['phase'])} phase / {len(data['required'])} required cases to "
          f"{OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
