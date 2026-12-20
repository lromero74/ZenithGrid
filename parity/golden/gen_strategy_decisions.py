"""Golden fixture for the indicator-based strategy DECISION logic, generated from
the authoritative Python implementation (CLAUDE.md rule 13 — Python is
authoritative, the Rust port must match exactly, not approximately):

  app/strategies/indicator_based.py :: IndicatorBasedStrategy
      validate_config, _get_dca_reference_price, _evaluate_dca_price_condition,
      _conditions_for_direction, _evaluate_phase_conditions, _build_signal_response,
      _check_entry_conditions, _calculate_bidirectional_order_amount,
      _check_base_order_conditions, _check_dca_conditions, _check_speculative_max_hold,
      _check_pattern_exit, _check_percentage_exit, should_buy, should_sell
  app/strategies/condition_mirror.py :: ConditionMirror.mirror_condition_group
  app/strategies/safety_order_calculator.py :: effective_max_safety_orders,
      count_deployed_safety_orders, entry_trades_for_position
  app/services/pnl_service.py :: fee_adjusted_tp_floor, resolve_take_profit_mode,
      position_exit_fee_rate

The Rust port in backend-rs/src/engine/{strategy,condition_mirror,pnl,sizing}.rs must
reproduce these outputs bit-for-bit. Run:

  backend/venv/bin/python3 parity/golden/gen_strategy_decisions.py

parity/test_golden_fixtures.py fails if the committed fixture drifts from Python.

IO the Python code needs is injected as plain inputs here (documented in the Rust
port): `utcnow()` is patched to a fixed naive-UTC instant, and the AI /
Fear&Greed / DB lookups never run because the decision methods are driven
directly with plain stand-in positions/trades/indicator dicts.

Written with json sort_keys=True so the fixture is byte-identical regardless of
PYTHONHASHSEED. Position/trade/condition shapes mirror the ones the backend tests
use (backend/tests/strategies/test_safety_order_cascade.py,
test_indicator_based.py) and the DCA defaults in
backend/app/strategies/indicator_params.py — no production DB is touched.
"""

import asyncio
import json
import logging
import random
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

# Golden harness: fixed test-only JWT (silences the default-secret warning)
# and no log output — fixtures compare JSON only, so every run is stderr-quiet.
os.environ.setdefault("JWT_SECRET_KEY", "parity-golden-test-only-not-for-production")
logging.disable(logging.CRITICAL)
OUT = Path(__file__).with_name("strategy_decisions.json")

from app.strategies.condition_mirror import ConditionMirror  # noqa: E402
from app.strategies.indicator_based import IndicatorBasedStrategy  # noqa: E402
from app.strategies import safety_order_calculator as SO_CALC  # noqa: E402

EPOCH = datetime(1970, 1, 1)  # naive UTC


def naive(epoch_seconds: float) -> datetime:
    return EPOCH + timedelta(seconds=epoch_seconds)


# ---------------------------------------------------------------------------
# plain-data position / trade builders
# ---------------------------------------------------------------------------

POSITION_FIELDS = [
    "id", "product_id", "direction", "average_buy_price", "short_average_sell_price",
    "total_quote_spent", "total_base_acquired", "short_total_sold_quote",
    "short_total_sold_base", "entry_fees_quote", "max_quote_allowed", "entry_stop_loss",
    "entry_take_profit_target", "trailing_stop_loss_price", "trailing_tp_active",
    "highest_price_since_tp", "highest_price_since_entry", "tp_condition_armed",
    "previous_indicators", "opened_at", "safety_order_plan", "trades",
]

# Attributes whose *presence* the Python code branches on (hasattr) and whose
# resulting value the fixture snapshots after each mutating call.
SNAPSHOT_FIELDS = [
    "max_quote_allowed", "highest_price_since_entry", "trailing_stop_loss_price",
    "trailing_tp_active", "highest_price_since_tp", "tp_condition_armed",
    "previous_indicators",
]

DEFAULT_POSITION = {
    "id": 1,
    "product_id": "BTC-USD",
    "direction": "long",
    "average_buy_price": 100.0,
    "short_average_sell_price": None,
    "total_quote_spent": 100.0,
    "total_base_acquired": 1.0,
    "short_total_sold_quote": None,
    "short_total_sold_base": None,
    "entry_fees_quote": None,
    "max_quote_allowed": 1000.0,
    "entry_stop_loss": None,
    "entry_take_profit_target": None,
    "trailing_stop_loss_price": None,
    "trailing_tp_active": None,
    "highest_price_since_tp": None,
    "highest_price_since_entry": None,
    "tp_condition_armed": False,
    "previous_indicators": None,
    "opened_at": None,
    "safety_order_plan": None,
    "trades": [],
}


def position(**overrides) -> dict:
    spec = dict(DEFAULT_POSITION)
    spec.update(overrides)
    return spec


def buy(price=100.0, timestamp=1000.0, quote_amount=None, dca_levels=1, side="buy"):
    return {"side": side, "price": price, "timestamp": timestamp,
            "quote_amount": quote_amount, "dca_levels": dca_levels}


def build_position(spec: dict):
    """A stand-in object carrying exactly the spec's attributes (minus the
    explicit `absent` list), like a MagicMock/SimpleNamespace in the unit tests."""
    absent = set(spec.get("absent") or [])
    obj = SimpleNamespace()
    for key in POSITION_FIELDS:
        if key in absent or key not in spec:
            continue
        value = spec[key]
        if key == "opened_at" and value is not None:
            value = naive(value)
        if key == "trades":
            value = [build_trade(t) for t in value]
        setattr(obj, key, value)
    return obj


def build_trade(spec: dict):
    absent = set(spec.get("absent") or [])
    obj = SimpleNamespace()
    for key in ("side", "price", "timestamp", "quote_amount", "dca_levels"):
        if key in absent or key not in spec:
            continue
        setattr(obj, key, spec[key])
    return obj


def snapshot_position(spec: dict, obj) -> dict:
    """Post-call values of the mutable fields, so the Rust side can be checked for
    its side effects too (absent and present-null both read as null, but a field
    the call wrote is picked up even when the stand-in started without it)."""
    return {key: getattr(obj, key, None) for key in SNAPSHOT_FIELDS}


def build_signal(**overrides) -> dict:
    signal = {"price": 100.0, "base_order_signal": False, "safety_order_signal": False,
              "take_profit_signal": False}
    signal.update(overrides)
    return signal


# ---------------------------------------------------------------------------
# configs (mirrors the DCA defaults in indicator_params.py + test fixtures)
# ---------------------------------------------------------------------------

CFG_PERCENT = {
    "base_order_type": "percentage", "base_order_percentage": 10.0,
    "base_order_fixed": 0.001, "base_order_btc": 0.0001,
    "max_safety_orders": 5, "safety_order_type": "percentage_of_base",
    "safety_order_percentage": 100.0, "safety_order_step_scale": 1.0,
    "safety_order_volume_scale": 1.0, "price_deviation": 2.0,
    "auto_calculate_order_sizes": False,
    "take_profit_percentage": 3.0, "take_profit_mode": "fixed",
    "stop_loss_enabled": False, "trailing_stop_loss": False,
    "base_order_conditions": [], "base_order_logic": "and",
    "safety_order_conditions": [], "safety_order_logic": "and",
    "take_profit_conditions": [], "take_profit_logic": "and",
}
CFG_AUTO = dict(CFG_PERCENT, auto_calculate_order_sizes=True)
CFG_SCALED = dict(CFG_PERCENT, safety_order_volume_scale=1.5,
                  safety_order_step_scale=1.3, safety_order_percentage=75.0)
CFG_FIXED = dict(CFG_PERCENT, base_order_type="fixed_usd", base_order_fixed=25,
                 max_safety_orders=3, safety_order_type="fixed_usd",
                 safety_order_fixed=12.5, safety_order_step_scale=1.2,
                 safety_order_volume_scale=2.0, price_deviation=2.5)
CFG_TRAILING = dict(CFG_PERCENT, take_profit_mode="trailing", trailing_deviation=1.0)
CFG_MINIMUM = dict(CFG_PERCENT, take_profit_mode="minimum", take_profit_percentage=3.0,
                   min_profit_for_conditions=3.0,
                   take_profit_conditions=[{"type": "rsi", "operator": "greater_than",
                                            "value": 70, "timeframe": "FIVE_MINUTE"}])
CFG_TRAILING_SL = dict(CFG_PERCENT, trailing_stop_loss=True, trailing_stop_deviation=5.0)
CFG_STOP_LOSS = dict(CFG_PERCENT, stop_loss_enabled=True, stop_loss_percentage=-10.0)
CFG_GRACE = dict(CFG_PERCENT, grace_safety_orders=2)
CFG_SPECULATIVE = dict(CFG_PERCENT, speculative_max_hold_hours=6)
CFG_SPECULATIVE_F = dict(CFG_PERCENT, speculative_max_hold_hours=1.5)
CFG_BIDIR = dict(CFG_PERCENT, enable_bidirectional=True,
                 base_order_conditions=[{"type": "rsi", "operator": "less_than",
                                         "value": 30, "timeframe": "FIVE_MINUTE"}],
                 take_profit_conditions=[{"type": "rsi", "operator": "greater_than",
                                          "value": 70, "timeframe": "FIVE_MINUTE"}])
CFG_BIDIR_TAGGED = dict(CFG_PERCENT, enable_bidirectional=True,
                        short_base_order_conditions=[{"type": "rsi", "operator": "greater_than",
                                                      "value": 70, "timeframe": "FIVE_MINUTE"}],
                        base_order_conditions=[{"type": "rsi", "operator": "less_than",
                                                "value": 30, "timeframe": "FIVE_MINUTE",
                                                "direction": "long"}])
CFG_BIDIR_NO_MIRROR = dict(CFG_PERCENT, enable_bidirectional=True,
                           auto_mirror_conditions=False,
                           short_base_order_conditions=[{"type": "rsi", "operator": "greater_than",
                                                         "value": 70, "timeframe": "FIVE_MINUTE"}],
                           base_order_conditions=[{"type": "rsi", "operator": "less_than",
                                                   "value": 30, "timeframe": "FIVE_MINUTE"}])
CFG_SAFETY_COND = dict(CFG_PERCENT, safety_order_conditions=[{"type": "rsi", "operator":
                                                              "less_than", "value": 30,
                                                              "timeframe": "FIVE_MINUTE"}])
CFG_BUDGET = dict(CFG_PERCENT, budget_percentage=10.0, long_budget_percentage=60.0,
                  short_budget_percentage=40.0, enable_neutral_zone=True)
CFG_SOFT = dict(CFG_BUDGET, enable_soft_ceiling=True, max_concurrent_deals=5)

CONFIGS = [CFG_PERCENT, CFG_AUTO, CFG_SCALED, CFG_FIXED, CFG_TRAILING, CFG_MINIMUM,
           CFG_TRAILING_SL, CFG_STOP_LOSS, CFG_GRACE, CFG_SPECULATIVE, CFG_SPECULATIVE_F,
           CFG_BIDIR, CFG_BIDIR_TAGGED, CFG_BIDIR_NO_MIRROR, CFG_SAFETY_COND, CFG_BUDGET,
           CFG_SOFT, {}]


def make_strategy(config):
    return IndicatorBasedStrategy(dict(config))


# ---------------------------------------------------------------------------
# per-section generators
# ---------------------------------------------------------------------------

def validate_config_cases():
    cases = []
    for config in CONFIGS:
        strategy = make_strategy(config)
        cases.append({
            "config": config,
            "expected": {
                "config": strategy.config,
                "base_order_conditions": strategy.base_order_conditions,
                "base_order_logic": strategy.base_order_logic,
                "safety_order_conditions": strategy.safety_order_conditions,
                "safety_order_logic": strategy.safety_order_logic,
                "take_profit_conditions": strategy.take_profit_conditions,
                "take_profit_logic": strategy.take_profit_logic,
                "needs": strategy._needs_cache,
            },
        })
    # a config with a null / non-string value for a key read with a default
    for config in ({"take_profit_mode": None}, {"take_profit_percentage": None},
                   {"base_order_logic": None}, {"enable_bidirectional": 1},
                   {"max_safety_orders": None}, {"grace_safety_orders": -3}):
        strategy = make_strategy(config)
        cases.append({
            "config": config,
            "expected": {
                "config": strategy.config,
                "base_order_conditions": strategy.base_order_conditions,
                "base_order_logic": strategy.base_order_logic,
                "safety_order_conditions": strategy.safety_order_conditions,
                "safety_order_logic": strategy.safety_order_logic,
                "take_profit_conditions": strategy.take_profit_conditions,
                "take_profit_logic": strategy.take_profit_logic,
                "needs": strategy._needs_cache,
            },
        })
    return cases


def dca_reference_cases(rng):
    cases = []
    strategies = [make_strategy(CFG_PERCENT),
                  make_strategy(dict(CFG_PERCENT, dca_target_reference="base_order")),
                  make_strategy(dict(CFG_PERCENT, dca_target_reference="last_buy"))]
    positions = [
        position(trades=[buy(100.0, 1000.0), buy(95.0, 1001.0)]),
        position(trades=[buy(100.0, 1000.0), buy(95.0, 1001.0)], average_buy_price=97.5),
        position(trades=[]),
        position(trades=[buy(90.0, 1000.0)]),
        position(direction="short", short_average_sell_price=110.0,
                 trades=[buy(110.0, 1000.0, side="sell"), buy(105.0, 1001.0, side="sell")]),
        position(direction="short", short_average_sell_price=None,
                 trades=[buy(110.0, 1000.0, side="sell")]),
        position(direction="short", short_average_sell_price=None, trades=[]),
        position(trades=[buy(100.0, None), buy(95.0, None)]),
        position(trades=[buy(None, 1000.0)]),
        position(trades=[buy(100.0, 1000.0), buy(95.0, None)]),
    ]
    for _ in range(20):
        trades = [buy(round(rng.uniform(80, 120), 6), float(1000 + i),
                      round(rng.uniform(1, 50), 6))
                  for i in range(rng.randint(0, 4))]
        positions.append(position(trades=trades,
                                  average_buy_price=round(rng.uniform(80, 120), 6),
                                  direction=rng.choice(["long", "short"]),
                                  short_average_sell_price=rng.choice([None, 110.0])))
    for _ in range(25):
        strategy = rng.choice(strategies)
        pos = rng.choice(positions)
        entry = SO_CALC.entry_trades_for_position(build_position(pos))
        case = {"config": strategy.config if strategy is not strategies[0] else CFG_PERCENT,
                "position": pos}
        try:
            case["expected"] = strategy._get_dca_reference_price(build_position(pos), entry)
        except Exception as e:  # noqa: BLE001 - the fixture records the error type
            case["error"] = type(e).__name__
        cases.append(case)
    # deterministic coverage of the three reference modes across crafted positions
    for ref in ("average_price", "base_order", "last_buy"):
        for pos in positions[:9]:
            strategy = make_strategy(dict(CFG_PERCENT, dca_target_reference=ref))
            entry = SO_CALC.entry_trades_for_position(build_position(pos))
            case = {"config": strategy.config, "position": pos}
            try:
                case["expected"] = strategy._get_dca_reference_price(build_position(pos), entry)
            except Exception as e:  # noqa: BLE001
                case["error"] = type(e).__name__
            cases.append(case)
    return cases


def conditions_for_direction_cases():
    cases = []
    strategy_configs = [
        (CFG_PERCENT, "base_order", "long"),
        (CFG_PERCENT, "base_order", "short"),
        (CFG_PERCENT, "safety_order", "short"),
        (CFG_PERCENT, "take_profit", "short"),
        (CFG_BIDIR, "base_order", "short"),
        (CFG_BIDIR, "take_profit", "short"),
        (CFG_BIDIR, "safety_order", "short"),
        (CFG_BIDIR_TAGGED, "base_order", "short"),
        (CFG_BIDIR_NO_MIRROR, "base_order", "short"),
        (CFG_BIDIR_NO_MIRROR, "take_profit", "short"),
        (CFG_BIDIR_NO_MIRROR, "safety_order", "short"),
    ]
    for config, phase, direction in strategy_configs:
        strategy = make_strategy(config)
        cases.append({"config": strategy.config, "phase": phase, "direction": direction,
                      "expected": strategy._conditions_for_direction(phase, direction)})
    # grouped expressions, list-shaped expressions, no "value" key, spread_pct
    grouped = {"groups": [{"id": "g", "logic": "and", "conditions": [
        {"type": "rsi", "operator": "less_than", "value": 30, "timeframe": "FIVE_MINUTE"}]}],
        "groupLogic": "and"}
    for base in (grouped, [{"type": "rsi", "operator": "less_than", "value": 30}],
                 [{"type": "bb_percent", "operator": "crossing_above", "value": 10}],
                 [{"type": "macd", "operator": "greater_than", "value": 0}],
                 [{"type": "stochastic", "operator": "greater_than", "value": 20}],
                 [{"type": "spread_pct", "operator": "less_than", "value": 1.0}],
                 [{"type": "ema_cross", "operator": "crossing_above"}],
                 [{"type": "rsi", "operator": "increasing"}],
                 [{"type": "rsi", "operator": "greater_equal", "value": 50}],
                 [{"type": "price_change", "operator": "less_than", "value": -2.0}]):
        for auto in (True, False):
            config = dict(CFG_BIDIR, base_order_conditions=base, auto_mirror_conditions=auto,
                          short_base_order_conditions=[{"type": "rsi", "operator": "greater_than",
                                                        "value": 70}])
            strategy = make_strategy(config)
            case = {"config": strategy.config, "phase": "base_order", "direction": "short"}
            try:
                case["expected"] = strategy._conditions_for_direction("base_order", "short")
            except Exception as e:  # noqa: BLE001
                case["error"] = type(e).__name__
            cases.append(case)
    return cases


def mirror_cases(rng):
    cases = []
    inputs = [
        [{"type": "rsi", "operator": "crossing_above", "value": 30}],
        [{"type": "bb_percent", "operator": "less_than", "value": 10}],
        [{"type": "macd", "operator": "greater_than", "value": 0.0}],
        [{"type": "stochastic", "operator": "greater_than", "value": 20.0}],
        [{"type": "spread_pct", "operator": "less_than", "value": 1.0}],
        [{"type": "ema_cross", "operator": "crossing_above", "period": 50}],
        [{"type": "rsi", "operator": "increasing"}],
        [{"type": "rsi", "operator": "greater_equal", "value": 50, "negate": True}],
        {"groups": [{"id": "g", "logic": "and", "conditions": [
            {"type": "rsi", "operator": "crossing_above", "value": 30},
            {"type": "bb_percent", "operator": "less_than", "value": 10}]}], "groupLogic": "and"},
        {"groups": [{"id": "g", "conditions": []}]},
        {"groupLogic": "and"},
        [],
    ]
    for value in inputs:
        case = {"expression": value}
        try:
            case["expected"] = ConditionMirror.mirror_condition_group(value)
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    types = ["rsi", "stochastic", "bb_percent", "macd", "macd_signal", "macd_histogram",
             "volume", "price", "atr", "ema_cross"]
    ops = ["greater_than", "less_than", "crossing_above", "crossing_below", "increasing",
           "decreasing", "greater_equal", "less_equal", "equal"]
    for _ in range(60):
        conds = []
        for _ in range(rng.randint(1, 3)):
            cond = {"type": rng.choice(types), "operator": rng.choice(ops),
                    "value": rng.choice([0, 1, 10, 30, 50, 70, 90, 0.0, 2.5, -3])}
            if rng.random() < 0.3:
                cond["negate"] = True
            if rng.random() < 0.2:
                cond.pop("value")
            conds.append(cond)
        value = conds if rng.random() < 0.6 else {"groups": [
            {"id": "g", "logic": "or", "conditions": conds}], "groupLogic": "or"}
        case = {"expression": value}
        try:
            case["expected"] = ConditionMirror.mirror_condition_group(value)
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


BUDGET_INPUTS = [
    {},
    {"aggregate_usd_value": 1000.0},
    {"aggregate_btc_value": 0.5},
    {"aggregate_usd_value": 1000.0, "effective_max_deals": 4},
    {"aggregate_usd_value": 1000.0, "effective_max_deals": 4, "soft_ceiling_enabled": True},
    {"aggregate_usd_value": 1000.0, "effective_max_deals": 0, "soft_ceiling_enabled": True},
    {"aggregate_usd_value": 1000.0, "effective_max_deals": None, "soft_ceiling_enabled": True},
    {"aggregate_usd_value": 0.0, "aggregate_btc_value": 0.0},
    {"aggregate_usd_value": 250.0, "quote_currency": "USD"},
    {"aggregate_btc_value": 0.0, "aggregate_usd_value": 0.0, "effective_max_deals": 3},
]


def caller_bot_total_budget(config, inputs):
    """The bot_total_budget the production caller passes in (finding M1).

    The signal processor resolves the total from the Bot row via
    Bot.get_reserved_balance(aggregate): aggregate * budget_percentage / 100
    when the row's percentage is positive, else the row's legacy reserved
    balances. The harness has no Bot row; the case config's budget_percentage
    stands in for the row's, and a harness bot's legacy reserved balances
    are 0, so a non-positive percentage resolves to 0.0 (fail closed).
    """
    aggregate = inputs.get("aggregate_btc_value") or inputs.get("aggregate_usd_value") or 0
    pct = config.get("budget_percentage", 0.0)
    return aggregate * pct / 100.0 if pct > 0 else 0.0


def bidirectional_amount_cases():
    cases = []
    for config in (CFG_BUDGET, CFG_SOFT, CFG_PERCENT,
                   dict(CFG_BUDGET, long_budget_percentage=100.0),
                   dict(CFG_BUDGET, max_concurrent_deals=4),
                   dict(CFG_BUDGET, enable_dynamic_allocation=True)):
        strategy = make_strategy(config)
        for direction in ("long", "short"):
            for inputs in BUDGET_INPUTS:
                for balance in (1000.0, 0.0):
                    # Production contract (M1): the caller always passes the
                    # resolved Bot-row total; record it in the case inputs.
                    merged = dict(inputs)
                    merged["bot_total_budget"] = caller_bot_total_budget(config, inputs)
                    case = {"config": strategy.config, "direction": direction,
                            "balance": balance, "inputs": merged}
                    try:
                        case["expected"] = float(strategy._calculate_bidirectional_order_amount(
                            direction, balance, **merged))
                    except Exception as e:  # noqa: BLE001
                        case["error"] = type(e).__name__
                    cases.append(case)
            # Unresolved-budget cases: no bot_total_budget kwarg at all.
            # With an aggregate present the function must fail closed (0.0)
            # rather than derive a total from the config (finding M1).
            for inputs in ({"aggregate_usd_value": 1000.0},
                           {"aggregate_btc_value": 0.5}):
                case = {"config": strategy.config, "direction": direction,
                        "balance": 1000.0, "inputs": inputs}
                try:
                    case["expected"] = float(strategy._calculate_bidirectional_order_amount(
                        direction, 1000.0, **inputs))
                except Exception as e:  # noqa: BLE001
                    case["error"] = type(e).__name__
                cases.append(case)
    return cases


def entry_conditions_cases():
    cases = []
    for config in (CFG_PERCENT, CFG_BIDIR, CFG_BIDIR_TAGGED, CFG_BIDIR_NO_MIRROR):
        strategy = make_strategy(config)
        signals = [
            {},
            {"base_order_signal": True},
            {"base_order_signal": False},
            {"entry_signals": {"long": True, "short": False}},
            {"entry_signals": {"long": False, "short": True}},
            {"entry_signals": {"long": True, "short": True}},
            {"entry_signals": {}},
            {"base_order_signal": 1},
            {"base_order_signal": None},
        ]
        for signal in signals:
            for direction in ("long", "short"):
                cases.append({"config": strategy.config, "signal_data": signal,
                              "direction": direction,
                              "expected": strategy._check_entry_conditions(signal, direction)})
    return cases


def base_order_cases():
    cases = []
    quote_inputs = [
        {},
        {"quote_currency": "USD"},
        {"quote_currency": None},
        {"budget_note": "pair pool exhausted"},
        {"quote_currency": "USDC", "budget_note": "sibling deal"},
    ]
    signal_shapes = [
        {},
        {"base_order_signal": True},
        {"base_order_signal": False},
        {"base_order_signal": True, "entry_signals": {"long": True, "short": False}},
        {"base_order_signal": False, "entry_signals": {"long": True, "short": True}},
        {"entry_signals": {"long": False, "short": False}},
        {"base_order_signal": None},
    ]
    for config in (CFG_PERCENT, CFG_FIXED, CFG_AUTO, CFG_BIDIR, CFG_BIDIR_TAGGED,
                   CFG_BIDIR_NO_MIRROR, CFG_SOFT, CFG_BUDGET):
        strategy = make_strategy(config)
        # Aggregate-bearing inputs carry the caller-resolved bot_total_budget
        # (finding M1), exactly as the production signal-processor call does.
        aggregate_inputs = []
        for raw in ({"aggregate_usd_value": 500.0},
                    {"aggregate_usd_value": 500.0,
                     "effective_max_deals": 3,
                     "soft_ceiling_enabled": True}):
            merged = dict(raw)
            merged["bot_total_budget"] = caller_bot_total_budget(config, raw)
            aggregate_inputs.append(merged)
        for signal in signal_shapes:
            for inputs in quote_inputs + aggregate_inputs:
                for balance in (1000.0, 5.0, 0.0):
                    data = dict(signal)
                    case = {"config": strategy.config, "signal_data": signal,
                            "balance": balance, "inputs": inputs}
                    try:
                        should, amount, reason = strategy._check_base_order_conditions(
                            data, balance, **inputs)
                        case["expected"] = [bool(should), float(amount), reason]
                        case["signal_data_after"] = data
                    except Exception as e:  # noqa: BLE001
                        case["error"] = type(e).__name__
                    cases.append(case)
    return cases


def dca_cases(rng):
    cases = []
    positions = [
        position(trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
        position(trades=[buy(100.0, 1000.0, quote_amount=10.0),
                         buy(98.0, 1001.0, quote_amount=10.0, dca_levels=1)]),
        position(trades=[buy(100.0, 1000.0, quote_amount=10.0),
                         buy(96.0, 1001.0, quote_amount=20.0, dca_levels=2)]),
        position(trades=[buy(100.0, 1000.0, quote_amount=10.0),
                         buy(94.0, 1001.0, quote_amount=30.0, dca_levels=3)]),
        position(trades=[]),
        position(trades=[buy(100.0, 1000.0, quote_amount=None)]),
        position(trades=[buy(100.0, 1000.0, quote_amount=0.0)]),
        position(entry_stop_loss=95.0, trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
        position(direction="short", short_average_sell_price=100.0,
                 trades=[buy(100.0, 1000.0, quote_amount=10.0, side="sell"),
                         buy(102.0, 1001.0, quote_amount=10.0, side="sell")]),
        position(max_quote_allowed=10.0,
                 trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
        position(max_quote_allowed=0.0, trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
        position(average_buy_price=100.0, total_quote_spent=100.0,
                 trades=[buy(100.0, 1000.0, quote_amount=None)]),
    ]
    prices = [110.0, 100.0, 98.0, 97.0, 96.0, 95.0, 94.0, 92.0, 90.0, 85.0]
    amounts = [1000.0, 30.0, 20.0, 10.0, 5.0, 0.0]
    tolerances = [(0.0, 0.0), (0.0001, 0.00000001), (0.5, 0.001)]
    for config in (CFG_PERCENT, CFG_AUTO, CFG_SCALED, CFG_FIXED, CFG_GRACE, CFG_SAFETY_COND,
                   dict(CFG_PERCENT, max_safety_orders=0),
                   dict(CFG_PERCENT, max_safety_orders=3),
                   dict(CFG_FIXED, grace_safety_orders=1)):
        strategy = make_strategy(config)
        for pos in positions:
            for price in prices[:6]:
                for balance in amounts[:4]:
                    tol, inc = tolerances[0]
                    data = build_signal(price=price)
                    obj = build_position(pos)
                    case = {"config": strategy.config, "signal_data": dict(data),
                            "position": pos, "balance": balance,
                            "dca_rounding_tolerance": tol, "quote_increment": inc}
                    try:
                        should, amount, reason = strategy._check_dca_conditions(
                            data, obj, balance, dca_rounding_tolerance=tol,
                            quote_increment=inc)
                        case["expected"] = [bool(should), float(amount), reason]
                        case["signal_data_after"] = data
                        case["position_after"] = snapshot_position(pos, obj)
                    except Exception as e:  # noqa: BLE001
                        case["error"] = type(e).__name__
                    cases.append(case)
    # safety_order_signal gate + rounding tolerance
    for config in (CFG_SAFETY_COND, CFG_PERCENT):
        strategy = make_strategy(config)
        for sig in (False, True):
            for tol, inc in tolerances:
                pos = position(trades=[buy(100.0, 1000.0, quote_amount=10.0)])
                data = build_signal(price=96.0, safety_order_signal=sig)
                obj = build_position(pos)
                case = {"config": strategy.config, "signal_data": dict(data),
                        "position": pos, "balance": 19.99999,
                        "dca_rounding_tolerance": tol, "quote_increment": inc}
                try:
                    should, amount, reason = strategy._check_dca_conditions(
                        data, obj, 19.99999, dca_rounding_tolerance=tol, quote_increment=inc)
                    case["expected"] = [bool(should), float(amount), reason]
                    case["signal_data_after"] = data
                    case["position_after"] = snapshot_position(pos, obj)
                except Exception as e:  # noqa: BLE001
                    case["error"] = type(e).__name__
                cases.append(case)
    for _ in range(60):
        config = dict(rng.choice(CONFIGS))
        strategy = make_strategy(config)
        pos = rng.choice(positions)
        price = round(rng.uniform(80, 120), 6)
        balance = round(rng.uniform(0, 100), 6)
        tol, inc = rng.choice(tolerances)
        data = build_signal(price=price)
        obj = build_position(pos)
        case = {"config": strategy.config, "signal_data": dict(data),
                "position": pos, "balance": balance,
                "dca_rounding_tolerance": tol, "quote_increment": inc}
        try:
            should, amount, reason = strategy._check_dca_conditions(
                data, obj, balance, dca_rounding_tolerance=tol, quote_increment=inc)
            case["expected"] = [bool(should), float(amount), reason]
            case["signal_data_after"] = data
            case["position_after"] = snapshot_position(pos, obj)
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def dca_price_condition_cases():
    cases = []
    for config in (CFG_PERCENT, CFG_SCALED, CFG_GRACE):
        strategy = make_strategy(config)
        positions = [
            position(trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(trades=[buy(100.0, 1000.0, quote_amount=10.0),
                             buy(96.0, 1001.0, quote_amount=20.0, dca_levels=2)]),
            position(direction="short", short_average_sell_price=100.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0, side="sell")]),
        ]
        for pos in positions:
            for price in (110.0, 100.0, 98.0, 96.0, 90.0):
                for signal in (True, False):
                    details = []
                    case = {"config": strategy.config, "position": pos,
                            "current_price": price, "indicator_signal": signal}
                    try:
                        case["expected"] = strategy._evaluate_dca_price_condition(
                            build_position(pos), price, signal, details)
                        case["details"] = details
                    except Exception as e:  # noqa: BLE001
                        case["error"] = type(e).__name__
                    cases.append(case)
    return cases


def speculative_max_hold_cases():
    cases = []
    now = naive(1_700_000_000.0)
    for config in (CFG_SPECULATIVE, CFG_SPECULATIVE_F, CFG_PERCENT,
                   dict(CFG_PERCENT, speculative_max_hold_hours=1)):
        strategy = make_strategy(config)
        for age_seconds in (0.0, 3599.0, 3600.0, 5400.0, 21600.0, 100000.0):
            for opened in (True, False):
                pos = position(opened_at=1_700_000_000.0 - age_seconds if opened else None)
                case = {"config": strategy.config, "position": pos,
                        "now_epoch": 1_700_000_000.0}
                try:
                    with patch("app.strategies.indicator_based.utcnow", return_value=now):
                        result = strategy._check_speculative_max_hold(build_position(pos))
                    case["expected"] = None if result is None else [bool(result[0]), result[1]]
                except Exception as e:  # noqa: BLE001
                    case["error"] = type(e).__name__
                cases.append(case)
    # a null / non-numeric max-hold value
    for value in (None, 0, "", "6", True):
        config = dict(CFG_PERCENT, speculative_max_hold_hours=value)
        strategy = make_strategy(config)
        pos = position(opened_at=1_700_000_000.0 - 4000.0)
        case = {"config": strategy.config, "position": pos, "now_epoch": 1_700_000_000.0}
        try:
            with patch("app.strategies.indicator_based.utcnow", return_value=now):
                result = strategy._check_speculative_max_hold(build_position(pos))
            case["expected"] = None if result is None else [bool(result[0]), result[1]]
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def pattern_exit_cases():
    cases = []
    for config in (CFG_PERCENT, CFG_TRAILING, CFG_TRAILING_SL):
        strategy = make_strategy(config)
        positions = [
            position(entry_stop_loss=95.0, entry_take_profit_target=110.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(entry_stop_loss=95.0, entry_take_profit_target=110.0,
                     highest_price_since_entry=105.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(entry_stop_loss=95.0, entry_take_profit_target=110.0,
                     highest_price_since_entry=112.0, trailing_tp_active=True,
                     highest_price_since_tp=112.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(entry_stop_loss=95.0, entry_take_profit_target=110.0,
                     highest_price_since_entry=112.0, trailing_tp_active=True,
                     highest_price_since_tp=112.0, trailing_stop_loss_price=108.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(entry_stop_loss=95.0, entry_take_profit_target=None,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(entry_stop_loss=None, entry_take_profit_target=110.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(direction="short", entry_stop_loss=95.0,
                     short_average_sell_price=100.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0, side="sell")]),
            position(entry_stop_loss=95.0, entry_take_profit_target=110.0,
                     highest_price_since_entry=None,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(entry_stop_loss=95.0, entry_take_profit_target=110.0,
                     absent=["trailing_tp_active", "highest_price_since_tp"],
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
        ]
        for pos in positions:
            for price in (90.0, 94.0, 95.0, 100.0, 105.0, 108.0, 110.0, 111.0, 115.0):
                for profit in (-5.0, 0.0, 3.5, 12.0):
                    obj = build_position(pos)
                    case = {"config": strategy.config, "position": pos, "current_price": price,
                            "avg_price": pos["average_buy_price"], "profit_pct": profit}
                    try:
                        result = strategy._check_pattern_exit(obj, price,
                                                              pos["average_buy_price"], profit)
                        case["expected"] = None if result is None else [bool(result[0]), result[1]]
                        case["position_after"] = snapshot_position(pos, obj)
                    except Exception as e:  # noqa: BLE001
                        case["error"] = type(e).__name__
                    cases.append(case)
    return cases


def percentage_exit_cases():
    cases = []
    for config in (CFG_PERCENT, CFG_TRAILING, CFG_TRAILING_SL, CFG_STOP_LOSS, CFG_MINIMUM,
                   dict(CFG_MINIMUM, take_profit_percentage=None)):
        strategy = make_strategy(config)
        positions = [
            position(trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(highest_price_since_entry=105.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(direction="short", short_average_sell_price=100.0,
                     short_total_sold_quote=100.0, short_total_sold_base=1.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0, side="sell")]),
            position(trailing_tp_active=True, highest_price_since_tp=105.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(absent=["trailing_tp_active", "highest_price_since_tp"],
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(entry_fees_quote=0.6, trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
        ]
        for pos in positions:
            for price in (85.0, 100.0, 105.0, 115.0):
                for direction in ("long", "short"):
                    for profit in (-15.0, -10.0, 0.0, 3.5, 12.0):
                        for tp_signal in (False, True):
                            obj = build_position(pos)
                            case = {"config": strategy.config, "position": pos,
                                    "current_price": price, "avg_price":
                                    pos["average_buy_price"], "profit_pct": profit,
                                    "direction": direction, "take_profit_signal": tp_signal}
                            try:
                                should, reason = strategy._check_percentage_exit(
                                    obj, price, pos["average_buy_price"], profit, direction,
                                    tp_signal)
                                case["expected"] = [bool(should), reason]
                                case["position_after"] = snapshot_position(pos, obj)
                            except Exception as e:  # noqa: BLE001
                                case["error"] = type(e).__name__
                            cases.append(case)
    return cases


def phase_conditions_cases(rng):
    cases = []
    indicators_sets = [
        {},
        {"FIVE_MINUTE_rsi_14": 25.0, "FIVE_MINUTE_price": 100.0},
        {"FIVE_MINUTE_rsi_14": 75.0, "FIVE_MINUTE_price": 100.0,
         "FIVE_MINUTE_bb_upper_20_2": 110.0, "FIVE_MINUTE_bb_lower_20_2": 90.0},
        {"FIVE_MINUTE_rsi_14": 55.0, "prev_FIVE_MINUTE_rsi_14": 45.0},
        {"FIVE_MINUTE_bb_upper_20_2": 110.0, "FIVE_MINUTE_bb_lower_20_2": 90.0,
         "FIVE_MINUTE_price": 95.0},
        {"ai_buy": 1},
        {"FIVE_MINUTE_rsi_14": 25.0, "prev_FIVE_MINUTE_rsi_14": 35.0},
    ]
    configs = [CFG_PERCENT, CFG_BIDIR, CFG_BIDIR_TAGGED, CFG_SAFETY_COND, CFG_MINIMUM]
    for config in configs:
        strategy = make_strategy(config)
        for indicators in indicators_sets:
            for price in (95.0,):
                for pos in (None, position(trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
                            position(direction="short", short_average_sell_price=100.0,
                                     trades=[buy(100.0, 1000.0, quote_amount=10.0, side="sell")]),
                            position(tp_condition_armed=True,
                                     trades=[buy(100.0, 1000.0, quote_amount=10.0)])):
                    for previous in (None, {"FIVE_MINUTE_rsi_14": 45.0}):
                        for direction in (None, "long", "short"):
                            obj = None if pos is None else build_position(pos)
                            case = {"config": strategy.config,
                                    "current_indicators": indicators, "current_price": price,
                                    "position": pos, "direction": direction,
                                    "previous_indicators": previous}
                            try:
                                strategy.previous_indicators = previous
                                result = strategy._evaluate_phase_conditions(
                                    dict(indicators), price, obj, direction)
                                case["expected"] = [
                                    bool(result[0]), result[1], bool(result[2]), result[3],
                                    bool(result[4]), result[5]]
                                if obj is not None:
                                    case["position_after"] = snapshot_position(pos, obj)
                            except Exception as e:  # noqa: BLE001
                                case["error"] = type(e).__name__
                            cases.append(case)
    for _ in range(25):
        config = dict(rng.choice(configs))
        config["base_order_conditions"] = [{"type": "rsi", "operator":
                                            rng.choice(["less_than", "greater_than"]),
                                            "value": rng.choice([30, 50, 70]),
                                            "timeframe": "FIVE_MINUTE"}]
        config["take_profit_conditions"] = [{"type": "rsi", "operator":
                                             rng.choice(["less_than", "greater_than"]),
                                             "value": rng.choice([30, 50, 70]),
                                             "timeframe": "FIVE_MINUTE"}]
        strategy = make_strategy(config)
        indicators = {"FIVE_MINUTE_rsi_14": round(rng.uniform(10, 90), 4)}
        previous = {"FIVE_MINUTE_rsi_14": round(rng.uniform(10, 90), 4)}
        case = {"config": strategy.config, "current_indicators": indicators,
                "current_price": 100.0, "position": None, "direction": None,
                "previous_indicators": previous}
        try:
            strategy.previous_indicators = previous
            result = strategy._evaluate_phase_conditions(dict(indicators), 100.0, None, None)
            case["expected"] = [bool(result[0]), result[1], bool(result[2]), result[3],
                                bool(result[4]), result[5]]
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def build_signal_response_cases():
    cases = []
    for config in (CFG_PERCENT, CFG_BIDIR):
        strategy = make_strategy(config)
        for previous in (None, {"FIVE_MINUTE_rsi_14": 45.0}):
            for pos in (None, position(), position(absent=["previous_indicators"])):
                strategy.previous_indicators = previous
                obj = None if pos is None else build_position(pos)
                indicators = {"FIVE_MINUTE_rsi_14": 55.0, "price": 100.0}
                case = {"config": strategy.config, "current_indicators": indicators,
                        "current_price": 100.0, "position": pos,
                        "base_order_signal": True,
                        "base_order_details": [{"type": "rsi", "result": True}],
                        "safety_order_signal": False, "safety_order_details": [],
                        "take_profit_signal": False, "take_profit_details": []}
                try:
                    result = strategy._build_signal_response(
                        dict(indicators), 100.0, obj, True,
                        [{"type": "rsi", "result": True}], False, [], False, [])
                    case["expected"] = result
                    case["strategy_previous_after"] = strategy.previous_indicators
                    if obj is not None:
                        case["previous_indicators_after"] = getattr(
                            obj, "previous_indicators", None)
                except Exception as e:  # noqa: BLE001
                    case["error"] = type(e).__name__
                cases.append(case)
    return cases


def should_buy_cases():
    cases = []
    for config in (CFG_PERCENT, CFG_FIXED, CFG_BIDIR, CFG_BIDIR_TAGGED, CFG_GRACE, CFG_SOFT):
        strategy = make_strategy(config)
        signals = [{}, {"base_order_signal": True},
                   {"base_order_signal": True, "entry_signals": {"long": True, "short": False}},
                   {"price": 95.0, "safety_order_signal": True}]
        positions = [None,
                     position(trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
                     position(trades=[buy(100.0, 1000.0, quote_amount=10.0),
                                      buy(96.0, 1001.0, quote_amount=20.0, dca_levels=2)])]
        for signal in signals:
            for pos in positions:
                for balance in (1000.0, 20.0, 0.0):
                    data = dict(signal)
                    obj = None if pos is None else build_position(pos)
                    case = {"config": strategy.config, "signal_data": signal, "position": pos,
                            "balance": balance, "inputs": {"quote_currency": "USD",
                                                           "dca_rounding_tolerance": 0.0,
                                                           "quote_increment": 0.0}}
                    try:
                        should, amount, reason = asyncio.run(strategy.should_buy(
                            data, obj, balance, **case["inputs"]))
                        case["expected"] = [bool(should), float(amount), reason]
                        case["signal_data_after"] = data
                        if obj is not None:
                            case["position_after"] = snapshot_position(pos, obj)
                    except Exception as e:  # noqa: BLE001
                        case["error"] = type(e).__name__
                    cases.append(case)
    return cases


def should_sell_cases():
    cases = []
    now = naive(1_700_000_000.0)
    for config in (CFG_PERCENT, CFG_TRAILING, CFG_TRAILING_SL, CFG_STOP_LOSS, CFG_MINIMUM,
                   CFG_SPECULATIVE):
        strategy = make_strategy(config)
        positions = [
            position(trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(highest_price_since_entry=105.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(direction="short", short_average_sell_price=100.0,
                     short_total_sold_quote=100.0, short_total_sold_base=1.0,
                     total_quote_spent=0.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0, side="sell")]),
            position(opened_at=1_700_000_000.0 - 40000.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(entry_stop_loss=95.0, entry_take_profit_target=110.0,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
            position(total_base_acquired=None,
                     trades=[buy(100.0, 1000.0, quote_amount=10.0)]),
        ]
        for pos in positions:
            for price in (85.0, 94.0, 100.0, 103.5, 108.0, 115.0):
                for tp_signal in (False, True):
                    obj = build_position(pos)
                    case = {"config": strategy.config, "position": pos,
                            "signal_data": {"take_profit_signal": tp_signal,
                                            "price": price},
                            "current_price": price, "now_epoch": 1_700_000_000.0}
                    try:
                        with patch("app.strategies.indicator_based.utcnow",
                                   return_value=now):
                            should, reason = asyncio.run(strategy.should_sell(
                                case["signal_data"], obj, price))
                        case["expected"] = [bool(should), reason]
                        case["position_after"] = snapshot_position(pos, obj)
                    except Exception as e:  # noqa: BLE001
                        case["error"] = type(e).__name__
                    cases.append(case)
    return cases


class Pool:
    """Interns repeated plain-data values so the fixture stays small; cases refer
    to them by index (configs, resolved configs, positions, indicator sets)."""

    def __init__(self):
        self.items = []
        self.index = {}

    def add(self, value):
        key = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
        got = self.index.get(key)
        if got is None:
            got = len(self.items)
            self.index[key] = got
            self.items.append(value)
        return got


def intern(sections, configs, resolved, positions, indicators):
    def rewrite(case):
        if "config" in case:
            case["config"] = configs.add(case.pop("config"))
        if "position" in case:
            case["position"] = (None if case["position"] is None
                                else positions.add(case.pop("position")))
        if "current_indicators" in case:
            case["current_indicators"] = indicators.add(case.pop("current_indicators"))
        expected = case.get("expected")
        if isinstance(expected, dict) and "config" in expected:
            expected["config"] = resolved.add(expected.pop("config"))
        return case

    return {name: [rewrite(case) for case in cases] for name, cases in sections.items()}


def main():
    rng = random.Random(20261013)
    data = {
        "validate_config": validate_config_cases(),
        "dca_reference": dca_reference_cases(rng),
        "conditions_for_direction": conditions_for_direction_cases(),
        "mirror": mirror_cases(rng),
        "bidirectional_amount": bidirectional_amount_cases(),
        "entry_conditions": entry_conditions_cases(),
        "base_order": base_order_cases(),
        "dca": dca_cases(rng),
        "dca_price_condition": dca_price_condition_cases(),
        "speculative_max_hold": speculative_max_hold_cases(),
        "pattern_exit": pattern_exit_cases(),
        "percentage_exit": percentage_exit_cases(),
        "phase_conditions": phase_conditions_cases(rng),
        "build_signal_response": build_signal_response_cases(),
        "should_buy": should_buy_cases(),
        "should_sell": should_sell_cases(),
    }
    configs, resolved, positions, indicators = Pool(), Pool(), Pool(), Pool()
    sections = intern(data, configs, resolved, positions, indicators)
    outp = {
        "configs": configs.items,
        "resolved_configs": resolved.items,
        "positions": positions.items,
        "indicator_sets": indicators.items,
        **sections,
    }
    OUT.write_text(json.dumps(outp, allow_nan=False, sort_keys=True,
                              separators=(",", ":")) + "\n")
    counts = (f"{len(configs.items)} configs / {len(resolved.items)} resolved / "
              f"{len(positions.items)} positions / {len(indicators.items)} indicator_sets / "
              + " / ".join(f"{len(v)} {k}" for k, v in sections.items()))
    print(f"wrote {counts} to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
