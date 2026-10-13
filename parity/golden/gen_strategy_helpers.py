"""Golden fixture for the indicator-based strategy helpers, generated from the
authoritative Python implementations (CLAUDE.md rule 13 — Python is authoritative,
the Rust port must match exactly, not approximately):

  app/strategies/indicator_params.py           -> INDICATOR_PARAMS + get_definition
  app/strategies/indicator_based_helpers.py    -> flatten_conditions,
                                                  needs_aggregate_indicators,
                                                  build_ai_params,
                                                  build_bull_flag_params
  app/strategies/indicator_based_indicators.py -> the timeframe->indicator map,
                                                  _calculate_traditional_indicators,
                                                  _attach_daily_atr,
                                                  the VWAP-bounce timeframe scan,
                                                  the QFL condition scan
  app/strategies/indicator_order_sizing.py     -> calculate_base_order_size (delegate),
                                                  calculate_safety_order_price
  Plus the pure pieces those call: app/strategies/safety_order_calculator.py
  get_total_multiplier / calculate_base_order_size, app/strategies/safety_order_spacing.py
  cumulative_so_deviation_pct / safety_order_price_from_deviation / target_price_from_plan,
  and the app/indicators/* dataclass parameter objects the constructors return.

The Rust port in backend-rs/src/engine/{strategy_params,indicator_params,
strategy_helpers,strategy_indicators,spacing,sizing}.rs must reproduce these
outputs bit-for-bit (floats compared by f64::to_bits). Run:

  backend/venv/bin/python3 parity/golden/gen_strategy_helpers.py

parity/test_golden_fixtures.py fails if the committed fixture drifts from Python.

Written with json sort_keys=True so the fixture is byte-identical regardless of
PYTHONHASHSEED (required-indicator sets are sorted explicitly; nothing else is
hash-order derived: every dict comparison in the Rust golden test is
order-insensitive).

Case shapes are taken from real configs: the grouped/flat condition expressions
mirror frontend/src/pages/bots/data/sampleBots.ts and the condition keys the
phase evaluator reads (type/indicator/timeframe/period/negate), and the sizing
configs mirror the DCA defaults in backend/app/strategies/indicator_params.py.
"""

import dataclasses
import json
import random
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
OUT = Path(__file__).with_name("strategy_helpers.json")

from app.indicators.fear_greed_indicator import FearGreedParams  # noqa: E402
from app.indicators.indicator_calculator import IndicatorCalculator  # noqa: E402
from app.indicators.phase_conditions import PhaseConditionEvaluator  # noqa: E402
from app.strategies import safety_order_calculator as SO_CALC  # noqa: E402
from app.strategies import safety_order_spacing as SPACING  # noqa: E402
from app.strategies.indicator_based import IndicatorBasedStrategy  # noqa: E402
from app.strategies.indicator_based_helpers import (  # noqa: E402
    build_ai_params,
    build_bull_flag_params,
    flatten_conditions,
    needs_aggregate_indicators,
)
from app.strategies.indicator_based_indicators import IndicatorCalculationMixin  # noqa: E402
from app.strategies.indicator_order_sizing import IndicatorOrderSizingMixin  # noqa: E402


# ---------------------------------------------------------------------------
# candle + config builders
# ---------------------------------------------------------------------------

def walk(rng, n, start=100.0, vol=0.02, volume_scale=1000.0):
    candles, price = [], start
    for _ in range(n):
        o = price
        c = max(1e-9, o * (1 + rng.gauss(0, vol)))
        h = max(o, c) * (1 + abs(rng.gauss(0, vol / 2)))
        low = min(o, c) * (1 - abs(rng.gauss(0, vol / 2)))
        candles.append({"open": o, "high": h, "low": low, "close": c,
                        "volume": rng.random() * volume_scale})
        price = c
    return candles


def flat(n, p=100.0, v=10.0):
    return [{"open": p, "high": p, "low": p, "close": p, "volume": v} for _ in range(n)]


def cond(type_, operator="greater_than", value=1, timeframe="FIVE_MINUTE", **kw):
    c = {"type": type_, "operator": operator, "value": value, "timeframe": timeframe}
    c.update(kw)
    return c


def grouped(conditions, logic="and", group_id="g"):
    return {"groups": [{"id": group_id, "logic": logic, "conditions": conditions}],
            "groupLogic": logic}


# DCA configs in the shape real bots store (defaults from indicator_params.py).
CFG_PERCENT = {
    "base_order_type": "percentage", "base_order_percentage": 10.0,
    "max_safety_orders": 5, "safety_order_type": "percentage_of_base",
    "safety_order_percentage": 50.0, "safety_order_step_scale": 1.0,
    "safety_order_volume_scale": 1.0, "price_deviation": 2.0,
    "auto_calculate_order_sizes": False,
}
CFG_AUTO = dict(CFG_PERCENT, auto_calculate_order_sizes=True)
CFG_SCALED = dict(CFG_PERCENT, safety_order_volume_scale=1.5,
                  safety_order_step_scale=1.3, safety_order_percentage=75.0)
CFG_FIXED = {
    "base_order_type": "fixed_usd", "base_order_fixed": 25.0, "base_order_btc": 0.0001,
    "base_order_percentage": 10.0, "max_safety_orders": 3,
    "safety_order_type": "fixed_usd", "safety_order_fixed": 12.5,
    "safety_order_btc": 0.0002, "safety_order_percentage": 50.0,
    "safety_order_step_scale": 1.2, "safety_order_volume_scale": 2.0,
    "price_deviation": 2.5, "auto_calculate_order_sizes": False,
}
CFG_FIXED_BTC = dict(CFG_FIXED, base_order_type="fixed_btc", safety_order_type="fixed_btc")
CFG_VOLATILITY = dict(CFG_PERCENT, volatility_multiplier=0.5, volatility_atr_pct=1.5,
                      dca_target_reference="average_price", take_profit_percentage=3.0,
                      take_profit_mode="trailing", trailing_deviation=1.0)

BASE_CONFIGS = [CFG_PERCENT, CFG_AUTO, CFG_SCALED, CFG_FIXED, CFG_FIXED_BTC, CFG_VOLATILITY]

CONFIG_NUM_KEYS = [
    "base_order_percentage", "base_order_fixed", "base_order_btc", "max_safety_orders",
    "safety_order_percentage", "safety_order_fixed", "safety_order_btc",
    "safety_order_step_scale", "safety_order_volume_scale", "price_deviation",
]
CONFIG_STR_KEYS = ["base_order_type", "safety_order_type"]
CONFIG_VALUES = {
    "base_order_percentage": [1.0, 10.0, 25.0, 100.0],
    "base_order_fixed": [0.0001, 1.0, 25.0, 1000.0],
    "base_order_btc": [0.0001, 0.001, 0.5],
    "max_safety_orders": [0, 1, 3, 5, 10],
    "safety_order_percentage": [10.0, 50.0, 100.0, 200.0, 500.0],
    "safety_order_fixed": [0.0001, 0.0005, 12.5, 100.0],
    "safety_order_btc": [0.0001, 0.0002, 0.01],
    "safety_order_step_scale": [1, 1.0, 1.2, 1.5, 2.0, 3.0],
    "safety_order_volume_scale": [1, 1.0, 1.2, 1.5, 2.0, 5.0],
    "price_deviation": [0.1, 1.0, 2.0, 2.5, 5.0, 20.0],
}
CONFIG_STR_VALUES = {
    "base_order_type": ["percentage", "fixed_btc", "fixed_usd", "fixed", "weird"],
    "safety_order_type": ["percentage_of_base", "fixed_btc", "fixed_usd", "fixed", "weird"],
}


def random_config(rng):
    cfg = dict(rng.choice(BASE_CONFIGS))
    for key in rng.sample(CONFIG_NUM_KEYS, rng.randint(1, 4)):
        cfg[key] = rng.choice(CONFIG_VALUES[key])
    for key in rng.sample(CONFIG_STR_KEYS, rng.randint(0, 2)):
        cfg[key] = rng.choice(CONFIG_STR_VALUES[key])
    if rng.random() < 0.5:
        cfg["auto_calculate_order_sizes"] = rng.choice([True, False, 1, 0, None, ""])
    if rng.random() < 0.25:
        cfg.pop(rng.choice(list(cfg)), None)
    if rng.random() < 0.15:
        cfg[rng.choice(CONFIG_NUM_KEYS)] = rng.choice([None, "10", True])
    return cfg


# ---------------------------------------------------------------------------
# a stand-in strategy: real calculator/evaluator, provided condition lists
# ---------------------------------------------------------------------------

class FakeStrategy:
    """The mixin methods run on the composed strategy; this provides the only
    attributes they read, with the real calculator/evaluator/prev-cache-key so
    the parts under test (phase evaluator -> indicator calculator) are the real
    code. `_conditions_for_direction` is the one deliberate stub: it resolves
    the short-side expressions through ConditionMirror in the real strategy,
    which is not part of this port, so the fixture feeds the resolved shorter
    expressions in instead."""

    _prev_cache_key = IndicatorCalculationMixin._prev_cache_key

    def __init__(self, config, base, safety, tp, short_base=None, short_tp=None,
                 calculator=None, product_id=None):
        self.config = config
        self.base_order_conditions = base
        self.safety_order_conditions = safety
        self.take_profit_conditions = tp
        self.indicator_calculator = calculator or IndicatorCalculator()
        self.phase_evaluator = PhaseConditionEvaluator(self.indicator_calculator)
        if product_id is not None:
            self._cache_product_id = product_id
        self._short = {"base_order": short_base, "take_profit": short_tp}

    def _conditions_for_direction(self, phase, direction):
        assert direction == "short", direction
        return self._short[phase]


class SpyCalculator(IndicatorCalculator):
    """Records the required-indicator names the real method asks for, per
    timeframe (identified by candle-list identity), delegating the math."""

    keys = ("candles", "required_indicators", "calculate_previous",
            "previous_indicators_cache", "prev_cache_key")

    def __init__(self, key_of):
        super().__init__()
        self.key_of = key_of
        self.calls = []

    def calculate_all_indicators(self, candles, required_indicators=None,
                                 calculate_previous=False, previous_indicators_cache=None,
                                 prev_cache_key=None):
        self.calls.append((self.key_of(candles), sorted(required_indicators or [])))
        return super().calculate_all_indicators(
            candles, required_indicators, calculate_previous, previous_indicators_cache,
            prev_cache_key)


class RecordingVwapEvaluator:
    """Captures the params/candles the method passes to the (unported) evaluator."""

    def __init__(self, key_of):
        self.key_of = key_of
        self.calls = []

    def _record(self, side, candles, params):
        self.calls.append({"side": side, "timeframe": params.timeframe,
                           "candles": self.key_of(candles)})
        return SimpleNamespace(signal=1 if side == "up" else 0)

    def evaluate_bounce_up(self, candles, params):
        return self._record("up", candles, params)

    def evaluate_bounce_down(self, candles, params):
        return self._record("down", candles, params)


class RecordingQflEvaluator:
    def __init__(self, key_of):
        self.key_of = key_of
        self.calls = []

    def evaluate(self, candles, params, base_candles=None):
        self.calls.append({"params": dataclasses.asdict(params),
                           "candles": self.key_of(candles),
                           "base_candles": self.key_of(base_candles)})
        return SimpleNamespace(signal=1)


# ---------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------

def definition_case():
    return IndicatorBasedStrategy.get_definition(None).model_dump(mode="json")


def flatten_cases():
    c1 = cond("rsi", "greater_than", 50, "FIFTEEN_MINUTE", period=14)
    c2 = cond("bb_percent", "crossing_below", 90, "THREE_MINUTE", period=20, std_dev=2)
    c3 = cond("ai_buy", "equal", 1, "FIFTEEN_MINUTE")
    expressions = [
        (None, []),
        ({}, []),
        ([], []),
        (0, []),
        (42, []),
        ("rsi", []),
        ({"groups": []}, []),
        ({"groups": [{"id": "g", "logic": "and", "conditions": [c1, c2]},
                     {"id": "g2", "logic": "or", "conditions": [c3]}]}, [c1, c2, c3]),
        ({"groups": [{"id": "g", "conditions": []}]}, []),
        ({"groups": [{"id": "g"}]}, []),
        ([c1, c2, c3], [c1, c2, c3]),
        ({"groups": [{"conditions": None}]}, "error"),
        ({"groups": ["not-a-dict"]}, "error"),
        ({"groups": "x"}, "error"),
        ({"groupLogic": "and"}, []),
        ({"groups": [{"id": "g", "conditions": {"nope": 1}}]}, "error"),
    ]
    cases = []
    for expression, expected in expressions:
        case = {"expression": expression}
        try:
            got = flatten_conditions(expression)
            if expected != "error":
                assert got == expected, (expression, got, expected)
            case["expected"] = got
        except Exception as e:  # noqa: BLE001 - the fixture records the error type
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def _disjoint(expressions):
    """Python compares condition dict *identity* (id()) in needs_aggregate_indicators.
    Over disjoint expressions that reduces to positional membership (base+safety vs
    take-profit), which is what the Rust port implements; prove it holds per case."""
    ids = [id(c) for x in expressions for c in flatten_conditions(x)]
    assert len(ids) == len(set(ids)), "condition objects aliased across expressions"


AI_TYPES = ["ai_opinion", "ai_confidence", "ai_reasoning"]
NEED_TYPES = ["ai_buy", "ai_sell", "bull_flag", "vwap_bounce_up", "vwap_bounce_down",
              "qfl_crack", "fear_greed", "unknown_type", "rsi"]


def needs_cases(rng):
    cases = []
    real_base = grouped([cond("bb_percent", "crossing_above", 10, "FIFTEEN_MINUTE",
                              period=20, std_dev=2)])
    real_tp = grouped([cond("bb_percent", "crossing_below", 90, "THREE_MINUTE",
                            period=20, std_dev=2)])
    real_safety = grouped([cond("rsi", "greater_than", 50, "FIVE_MINUTE", period=14)])

    expressions = [
        (real_base, real_safety, real_tp),
        (None, None, None),
        ([], [], []),
        ({}, {}, {}),
        ([cond("ai_opinion", "equal", 1)], [], []),
        ([], [], [cond("ai_opinion", "equal", 1)]),
        ([], [cond("ai_opinion", "equal", 1)], []),
        ([], [], grouped([cond("ai_confidence", "greater_than", 60)])),
        ([cond("ai_buy", "equal", 1)], [], [cond("ai_sell", "equal", 1)]),
        (grouped([cond("bull_flag", "greater_than", 0)]), None, None),
        ([cond("vwap_bounce_up", "greater_than", 0)], [cond("vwap_bounce_down", "greater_than", 0)], []),
        ([cond("qfl_crack", "greater_than", 0, "THREE_MINUTE", base_timeframe="FIFTEEN_MINUTE")], [], []),
        ([cond("fear_greed", "less_than", 25)], [], []),
        # indicator key instead of type, and uppercase types
        ([{"indicator": "ai_opinion"}], [], []),
        ([{"indicator": "BULL_FLAG"}], [], []),
        ([{"type": "AI_Opinion"}], [], []),
        # falsy type falls through to the indicator key
        ([{"type": "", "indicator": "qfl_crack"}], [], []),
        ([{"type": None, "indicator": "vwap_bounce_up"}], [], []),
        ([{"type": 0, "indicator": "fear_greed"}], [], []),
        ([{"type": "", "indicator": None}], [], []),
        ([{"type": "", "indicator": ""}], [], []),
        ([{"type": "rsi", "indicator": "ai_buy"}], [], []),
        # the same *shape* in base and tp are distinct objects -> both flags
        ([cond("ai_opinion", "equal", 1)], [], [cond("ai_opinion", "equal", 1)]),
        ([cond("ai_reasoning", "equal", 1)], [], [cond("ai_reasoning", "equal", 1)]),
        ("invalid", [], []),
        ([1, 2, 3], [], []),
        ([{"type": 5}], [], []),
        ([{"type": ["x"]}], [], []),
        ({"groups": "x"}, [], []),
        ({"groups": [{"conditions": [{"type": "ai_buy"}, None]}]}, [], []),
    ]
    for _ in range(40):
        base, safety, tp = [], [], []
        for target, needs_ai in ((base, rng.random() < 0.5), (safety, rng.random() < 0.4),
                                 (tp, rng.random() < 0.5)):
            for _ in range(rng.randint(0, 3)):
                if needs_ai and rng.random() < 0.4:
                    target.append(cond(rng.choice(AI_TYPES), "equal", 1))
                elif rng.random() < 0.3:
                    target.append(cond(rng.choice(NEED_TYPES), "greater_than", 1))
                else:
                    target.append(cond("ai_opinion" if rng.random() < 0.5 else rng.choice(AI_TYPES)))
        expressions.append((base, safety, tp))

    for base, safety, tp in expressions:
        case = {"base_order": base, "safety_order": safety, "take_profit": tp}
        try:
            _disjoint((base, safety, tp))
            case["expected"] = needs_aggregate_indicators(base, safety, tp)
        except Exception as e:  # noqa: BLE001 - the fixture records the error type
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def ai_params_cases():
    configs = [
        {},
        {"ai_model": "gpt", "ai_timeframe": "1h", "ai_min_confidence": 80,
         "enable_buy_prefilter": False},
        {"ai_model": "gemini", "ai_min_confidence": 0, "enable_buy_prefilter": 0},
        {"ai_model_override": "claude-haiku-4-5"},
        {"ai_model_override": ""},
        {"ai_model": None, "ai_timeframe": None, "ai_min_confidence": None,
         "enable_buy_prefilter": None},
        dict(CFG_VOLATILITY, ai_model="claude", ai_timeframe="15m"),
        {"ai_min_confidence": "70", "enable_buy_prefilter": "yes"},
    ]
    return [{"config": cfg, "expected": dataclasses.asdict(build_ai_params(cfg))} for cfg in configs]


def bull_flag_params_cases():
    configs = [
        {},
        {"bull_flag_timeframe": "FIVE_MINUTE", "bull_flag_min_pole_gain": 5.0},
        {"_migrated_min_pole_gain_pct": 4.0, "_migrated_min_pole_candles": 4,
         "_migrated_min_pullback_candles": 3, "_migrated_max_pullback_candles": 10,
         "_migrated_pullback_retracement_max": 40.0, "_migrated_reward_risk_ratio": 3.0},
        {"bull_flag_min_pole_gain": 6.0, "_migrated_min_pole_gain_pct": 4.0,
         "bull_flag_min_pole_candles": 5, "_migrated_min_pole_candles": 4},
        {"bull_flag_timeframe": None, "bull_flag_min_pole_gain": None},
        dict(CFG_VOLATILITY, bull_flag_timeframe="THIRTY_MINUTE"),
    ]
    return [{"config": cfg, "expected": dataclasses.asdict(build_bull_flag_params(cfg))}
            for cfg in configs]


def fear_greed_params_cases():
    cases = []
    for cfg in ({}, {"fear_greed_cache_ttl": 60}, {"fear_greed_cache_ttl": "120"},
                {"fear_greed_cache_ttl": 60.7}, {"fear_greed_cache_ttl": None}, CFG_PERCENT):
        case = {"config": cfg}
        try:
            case["expected"] = dataclasses.asdict(FearGreedParams.from_config(cfg))
        except Exception as e:  # noqa: BLE001 - the fixture records the error type
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def _aggregate_cases(method, attr, configs):
    """Drive a real mixin method with a recording evaluator; the candle lists get
    stable names so the fixture can record which list an evaluator received."""
    cases = []
    for config, exprs in configs:
        named = {
            "fallback": flat(40, 50.0),
            "short_base": exprs.get("short_base"),
            "short_tp": exprs.get("short_tp"),
            "base": exprs.get("base"),
            "safety": exprs.get("safety"),
            "take_profit": exprs.get("take_profit"),
        }
        candles_by_tf = {"FIVE_MINUTE": flat(40, 100.0), "FIFTEEN_MINUTE": flat(40, 101.0),
                         "THREE_MINUTE": flat(40, 102.0), "ONE_HOUR": flat(40, 103.0),
                         "THIRTY_MINUTE": flat(40, 104.0)}

        def key_of(candles, named=named, candles_by_tf=candles_by_tf):
            for name, lst in named.items():
                if lst is not None and lst is candles:
                    return name
            for tf, lst in candles_by_tf.items():
                if lst is candles:
                    return f"tf:{tf}"
            return None

        evaluator = method(key_of)
        fake = FakeStrategy(config, exprs.get("base"), exprs.get("safety"),
                            exprs.get("take_profit"), exprs.get("short_base"),
                            exprs.get("short_tp"))
        setattr(fake, attr, evaluator)
        case = {"config": config, "expressions": exprs}
        needs = {"vwap_bounce_up": True, "vwap_bounce_down": True}
        try:
            if attr == "vwap_bounce_evaluator":
                IndicatorCalculationMixin._calculate_vwap_bounce_indicators(
                    fake, candles_by_tf, named["fallback"], needs, {})
                case["expected"] = [{"side": c["side"], "timeframe": c["timeframe"]}
                                    for c in evaluator.calls]
            else:
                IndicatorCalculationMixin._calculate_qfl_indicators(
                    fake, candles_by_tf, named["fallback"], {})
                case["expected"] = [{"params": c["params"], "candles": c["candles"],
                                     "base_candles": c["base_candles"]}
                                    for c in evaluator.calls]
        except Exception as e:  # noqa: BLE001 - the fixture records the error type
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def vwap_cases():
    real = {
        "base": grouped([cond("bb_percent", "crossing_above", 10, "FIFTEEN_MINUTE", period=20)]),
        "take_profit": grouped([cond("bb_percent", "crossing_below", 90, "THREE_MINUTE", period=20)]),
    }
    configs = [
        ({}, {"base": grouped([cond("vwap_bounce_up", "greater_than", 0, "FIVE_MINUTE")]),
              "take_profit": grouped([cond("vwap_bounce_down", "greater_than", 0, "FIFTEEN_MINUTE")])}),
        ({}, dict(real)),
        ({}, {"base": [cond("vwap_bounce_up", "greater_than", 0)],
              "safety": [cond("vwap_bounce_down", "greater_than", 0, "THIRTY_MINUTE")],
              "take_profit": [cond("vwap_bounce_up", "greater_than", 0, "ONE_HOUR")]}),
        # the *last* list holding a match wins; inside a list the first match wins
        ({}, {"base": [cond("vwap_bounce_up", "greater_than", 0, "FIVE_MINUTE"),
                       cond("vwap_bounce_down", "greater_than", 0, "THIRTY_MINUTE")],
              "take_profit": [cond("vwap_bounce_up", "greater_than", 0, "ONE_HOUR")]}),
        ({}, {"short_base": [cond("vwap_bounce_up", "greater_than", 0, "THREE_MINUTE")],
              "base": [cond("vwap_bounce_up", "greater_than", 0, "FIVE_MINUTE")]}),
        # flat lists, no match at all, and a non-string timeframe
        ({}, {"base": [cond("rsi", "greater_than", 50, "FIVE_MINUTE")], "take_profit": []}),
        ({}, {"base": [dict(cond("vwap_bounce_up", "greater_than", 0), timeframe=None)]}),
        ({}, {"base": [{"type": "vwap_bounce_up"}]}),
        ({}, {"base": [{"type": "vwap_bounce_up", "timeframe": 5}]}),
        ({}, {"base": None, "safety": None, "take_profit": None}),
    ]
    return _aggregate_cases(RecordingVwapEvaluator, "vwap_bounce_evaluator", configs)


def qfl_cases():
    qfl = cond("qfl_crack", "greater_than", 0, "FIVE_MINUTE")
    full = cond("qfl_crack", "greater_than", 0, "FIFTEEN_MINUTE", base_timeframe="ONE_HOUR",
                lookback_candles=180, bounce_pct=4.5, crack_pct=3.0, pivot_window=5)
    configs = [
        ({}, {"base": grouped([qfl]), "take_profit": grouped([cond("bb_percent", "crossing_below", 90)])}),
        ({}, {"base": grouped([full])}),
        ({}, {"base": [cond("rsi", "greater_than", 50)], "safety": [qfl]}),
        # last list wins across lists, first match wins inside a list
        ({}, {"base": [qfl, cond("qfl_crack", "greater_than", 0, "THIRTY_MINUTE")],
              "take_profit": [full]}),
        ({}, {"short_base": [qfl], "base": [full]}),
        (dict(CFG_PERCENT, qfl_base_timeframe="TWO_HOUR", qfl_bounce_pct=7.0), {"base": [qfl]}),
        # no qfl condition at all -> QFLParams.from_config(self.config)
        (dict(CFG_PERCENT, qfl_lookback_candles=250, qfl_crack_timeframe="ONE_HOUR"), {}),
        ({}, {"base": [{"type": "qfl_crack"}]}),
        ({}, {"base": [{"type": "qfl_crack", "timeframe": None, "base_timeframe": None}]}),
        (dict(CFG_PERCENT, timeframe="THREE_MINUTE"), {"base": [{"type": "qfl_crack"}]}),
    ]
    return _aggregate_cases(RecordingQflEvaluator, "qfl_evaluator", configs)


def timeframe_map_cases() -> list:
    """The timeframe->indicator grouping is inline in
    _calculate_traditional_indicators (no callable to run), so `_map_of` below is a
    verbatim mirror of those six lines; traditional_cases() cross-checks it against
    the real method through a spy calculator for every condition-producible key.
    The synthetic keys here (empty, unterminated, non-ASCII, unknown prefix) cannot
    be produced by a condition and are exactly what the mirror must handle."""
    key_sets = [
        [],
        ["FIVE_MINUTE_rsi_14"],
        ["FIFTEEN_MINUTE_rsi_14", "FIVE_MINUTE_rsi_14", "ONE_MINUTE_rsi_14"],
        ["FIFTEEN_MINUTE_bb_upper_20_2", "FIFTEEN_MINUTE_bb_lower_20_2", "FIFTEEN_MINUTE_price"],
        ["ONE_DAY_atr_14", "atr_14"],
        ["THIRTY_MINUTE_volume_rsi_14", "TEN_MINUTE_volume"],
        ["ONE_HOUR_sma_50", "TWO_HOUR_ema_20", "SIX_HOUR_macd_12_26_9"],
        ["FIVE_MINUTE_macd_histogram_12_26_9", "prev_FIVE_MINUTE_rsi_14"],
        ["ai_buy", "bull_flag", "vwap_bounce_up", "qfl_crack", "fear_greed", "price", "volume"],
        ["ONE_DAY"],
        ["FIVE"],
        [""],
        ["FIVE_MINUTE_"],
        ["FIVE_MINUTEXX_rsi"],
        ["FIVE_\u00b5MIN_rsi_14"],
        ["money_rsi_14", "FOUR_MINUTE_rsi_14", "FIFTEENrsi"],
        ["ONE_MINUTE_a_b_c", "ONE_rsi"],
    ]
    return [{"required": sorted(keys), "expected": _map_of(keys)} for keys in key_sets]


_TF_PREFIXES = frozenset(["ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "TEN", "FIFTEEN", "THIRTY"])


def _map_of(keys):
    tf_to = {}
    for indicator_key in keys:
        parts = indicator_key.split("_", 2)
        if len(parts) >= 2 and parts[0] in _TF_PREFIXES:
            timeframe = f"{parts[0]}_{parts[1]}"
            indicator_name = indicator_key[len(timeframe) + 1:]
            tf_to.setdefault(timeframe, set()).add(indicator_name)
    return {tf: sorted(names) for tf, names in tf_to.items()}


def traditional_cases(rng):
    min_needed = 15
    cases = []

    def key_of(candles_by_tf, fallback):
        def find(candles):
            for tf, lst in candles_by_tf.items():
                if lst is candles:
                    return f"tf:{tf}"
            return None if candles is fallback else "tf:?"
        return find

    def add(base, safety, tp, candles_by_tf, fallback, config=None, short_base=None,
            short_tp=None, min_candles=None, expect_error=False, product_id=None):
        case = {
            "config": config if config is not None else {"enable_bidirectional": False},
            "base_order": base, "safety_order": safety, "take_profit": tp,
            "short_base_order": short_base, "short_take_profit": short_tp,
            "candles_by_timeframe": candles_by_tf, "candles": fallback,
            "min_candles_needed": min_needed if min_candles is None else min_candles,
        }
        spy = SpyCalculator(key_of(candles_by_tf, fallback))
        try:
            fake = FakeStrategy(case["config"], base, safety, tp, short_base, short_tp,
                                calculator=spy, product_id=product_id)
            got = IndicatorCalculationMixin._calculate_traditional_indicators(
                fake, candles_by_tf, fallback, case["min_candles_needed"])
            case["expected"] = got
            if expect_error:
                raise AssertionError("expected an error")
            # the grouping the real method performed must equal the mirror `_map_of`
            observed = {tag[3:]: names for tag, names in spy.calls
                        if tag and tag.startswith("tf:") and tag != "tf:?"}
            required = set()
            for expr in (base, safety, tp):
                required |= fake.phase_evaluator.get_required_indicators_from_expression(expr)
            if case["config"].get("enable_bidirectional", False):
                for expr in (short_base, short_tp):
                    required |= fake.phase_evaluator.get_required_indicators_from_expression(expr)
            mirror = _map_of(sorted(required))
            assert set(observed) <= set(mirror), (observed, mirror, case)
            for tf, names in mirror.items():
                if f"{tf}_missing_reason" in got or not observed:
                    continue
                assert observed.get(tf) == names or tf not in observed, (tf, observed, mirror)
        except Exception as e:  # noqa: BLE001 - the fixture records the error type
            case["error"] = type(e).__name__
        cases.append(case)

    tf_candles = {"FIVE_MINUTE": flat(40, 100.0), "FIFTEEN_MINUTE": walk(rng, 40, 10.0, 0.01),
                  "THREE_MINUTE": flat(40, 102.0), "ONE_MINUTE": flat(40, 103.0),
                  "ONE_DAY": flat(40, 104.0), "ONE_HOUR": flat(40, 105.0)}
    fallback = flat(40, 99.0)

    # grouped expressions in the real sampleBots shapes
    add(grouped([cond("bb_percent", "crossing_above", 10, "FIFTEEN_MINUTE", period=20, std_dev=2)]),
        grouped([cond("bb_percent", "crossing_above", 5, "FIVE_MINUTE", period=20)]),
        grouped([cond("bb_percent", "crossing_below", 90, "THREE_MINUTE", period=20)]),
        tf_candles, fallback)
    add(grouped([cond("rsi", "greater_than", 50, "FIFTEEN_MINUTE", period=14),
                 cond("rsi", "greater_than", 55, "FIVE_MINUTE", period=14),
                 cond("rsi", "greater_than", 60, "ONE_MINUTE", period=14)]),
        grouped([cond("rsi", "greater_than", 50, "FIVE_MINUTE", period=14)]),
        grouped([cond("volume_rsi", "greater_than", 70, "THREE_MINUTE", period=14)]),
        tf_candles, fallback)
    add(grouped([cond("ai_buy", "equal", 1, "FIFTEEN_MINUTE"),
                 cond("volume_rsi", "greater_than", 60, "FIFTEEN_MINUTE", period=14)]),
        None, grouped([cond("ai_sell", "equal", 1, "FIFTEEN_MINUTE")]), tf_candles, fallback)
    # flat lists + crossing/prev_ keys
    add([cond("ema_cross", "crossing_above", 0, "FIVE_MINUTE", period=50)],
        [cond("rsi", "crossing_below", 30, "FIVE_MINUTE", period=14)],
        [cond("bb_percent", "crossing_above", 50, "FIVE_MINUTE", period=20)],
        tf_candles, fallback)
    # a required timeframe missing from candles_by_timeframe -> fallback + missing_reason
    add([cond("rsi", "greater_than", 50, "ONE_HOUR", period=14)], [], [],
        {k: v for k, v in tf_candles.items() if k != "ONE_HOUR"}, fallback)
    add([cond("rsi", "greater_than", 50, "ONE_HOUR", period=14)], [], [], tf_candles, fallback)
    # timeframe present but null -> len(None) TypeError
    add([cond("rsi", "greater_than", 50, "FIVE_MINUTE", period=14)], [], [],
        {"FIVE_MINUTE": None}, fallback, expect_error=True)
    # not enough candles in the fallback list
    add([cond("rsi", "greater_than", 50, "SIX_HOUR", period=14)], [], [], tf_candles, flat(3, 98.0))
    add([cond("rsi", "greater_than", 50, "SIX_HOUR", period=14)], [], [], tf_candles, flat(14, 98.0))
    # empty / missing required indicators
    add([], [], [], tf_candles, fallback)
    add(None, None, None, tf_candles, fallback)
    add([{"operator": "greater_than", "value": 1}], [], [], tf_candles, fallback)
    # a warm cache key must not change the snapshot (the Rust port recomputes)
    add([cond("rsi", "greater_than", 50, "FIVE_MINUTE", period=14)], [], [],
        tf_candles, fallback, product_id="BTC-USD")
    # bidirectional: explicit short-side expressions resolved by the caller
    add(grouped([cond("rsi", "greater_than", 50, "FIFTEEN_MINUTE", period=14)]), [], [],
        tf_candles, fallback, config={"enable_bidirectional": True},
        short_base=grouped([cond("rsi", "less_than", 40, "FIFTEEN_MINUTE", period=14)]),
        short_tp=grouped([cond("rsi", "greater_than", 70, "ONE_MINUTE", period=14)]))
    add([cond("rsi", "greater_than", 50, "FIFTEEN_MINUTE", period=14)], [], [],
        tf_candles, fallback, config={"enable_bidirectional": 0},
        short_base=[cond("ema_200", "greater_than", 0, "ONE_HOUR")])
    # min_candles_needed boundaries
    add([cond("rsi", "greater_than", 50, "FIVE_MINUTE", period=14)], [], [],
        tf_candles, fallback, min_candles=40)
    add([cond("rsi", "greater_than", 50, "FIVE_MINUTE", period=14)], [], [],
        tf_candles, fallback, min_candles=41)
    add([cond("rsi", "greater_than", 50, "FIVE_MINUTE", period=14)], [], [],
        tf_candles, fallback, min_candles=0)

    # every indicator type the phase evaluator can ask for, through the real calculator
    all_types = ["rsi", "macd", "bb_percent", "ema_cross", "sma_cross", "stochastic",
                 "price_change", "volume", "volume_rsi", "gap_fill_pct", "vwap", "atr"]
    add([cond(t, "greater_than", 0, "FIVE_MINUTE") for t in all_types], [], [],
        tf_candles, fallback)
    add(grouped([cond(t, "greater_than", 0, "FIFTEEN_MINUTE", period=7) for t in all_types]),
        [], [], tf_candles, fallback)

    # seeded random required-indicator sets over the real timeframes
    for _ in range(30):
        keys = ["FIVE_MINUTE", "FIFTEEN_MINUTE", "ONE_MINUTE", "ONE_DAY", "ONE_HOUR",
                "THREE_MINUTE", "FOUR_MINUTE", "SIX_HOUR"]
        conds = []
        for _ in range(rng.randint(1, 4)):
            tf = rng.choice(keys)
            conds.append(cond(rng.choice(all_types), rng.choice(
                ["greater_than", "less_than", "crossing_above", "increasing"]), 0, tf))
        subset = {k: v for k, v in tf_candles.items() if rng.random() < 0.85}
        add(conds if rng.random() < 0.5 else grouped(conds), [], [], subset,
            walk(rng, rng.choice([10, 15, 40]), 99.0, 0.03))
    return cases


def daily_atr_cases():
    big = flat(20, 100.0)
    for c in big:
        c["high"] = 101.0
        c["low"] = 99.0
    # a non-finite true range makes calculate_atr return None -> "ATR not computable"
    inf_candles = flat(20, 100.0)
    inf_candles[2]["high"] = 1e308
    inf_candles[2]["low"] = -1e308
    inputs = [
        ({}, 100.0),
        ({}, None),
        ({"FIVE_MINUTE": big}, 0.0),
        ({"ONE_DAY": big}, 12345.678),
        ({"ONE_DAY": big}, -5.0),
        ({"ONE_DAY": flat(16, 100.0)}, 4.2),
        ({"ONE_DAY": flat(15, 100.0)}, 4.2),
        ({"ONE_DAY": []}, 4.2),
        ({"ONE_DAY": inf_candles}, 4.2),
        ({"ONE_DAY": big, "ONE_HOUR": big}, 50.0),
    ]
    cases = []
    for candles_by_tf, price in inputs:
        existing = {"FIVE_MINUTE_rsi_14": 55.0}
        if candles_by_tf:
            existing["ONE_DAY_atr_14"] = -1.0  # overwritten when ATR computes
        case = {"candles_by_timeframe": candles_by_tf, "current_indicators": dict(existing),
                "current_price": price}
        current = dict(existing)
        try:
            fake = FakeStrategy({}, [], [], [])
            IndicatorCalculationMixin._attach_daily_atr(fake, candles_by_tf, current, price)
            case["expected"] = current
        except Exception as e:  # noqa: BLE001 - the fixture records the error type
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def total_multiplier_cases(rng):
    cases = []
    for cfg in BASE_CONFIGS + [{}]:
        case = {"config": cfg}
        try:
            case["expected"] = SO_CALC.get_total_multiplier(cfg)
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    for _ in range(120):
        cfg = random_config(rng)
        case = {"config": cfg}
        try:
            case["expected"] = SO_CALC.get_total_multiplier(cfg)
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    # edge shapes the formula branches on
    for cfg in ({"max_safety_orders": 0}, {"max_safety_orders": -3},
                {"max_safety_orders": 2}, {"max_safety_orders": 2.5},
                {"max_safety_orders": True}, {"max_safety_orders": None},
                {"max_safety_orders": "5"}, {"max_safety_orders": 5,
                                             "safety_order_type": "percentage_of_base",
                                             "safety_order_percentage": 100.0,
                                             "safety_order_volume_scale": 1},
                {"max_safety_orders": 5, "safety_order_type": "fixed_btc"},
                {"max_safety_orders": 5, "safety_order_type": "fixed"},
                {"max_safety_orders": 1, "safety_order_type": "fixed"},
                {"max_safety_orders": 5, "safety_order_type": "fixed",
                 "safety_order_volume_scale": 1.5},
                {"max_safety_orders": 5, "safety_order_type": "weird"},
                {"max_safety_orders": 5, "safety_order_type": None},
                {"max_safety_orders": 5, "safety_order_percentage": "50"},
                {"max_safety_orders": 5, "safety_order_volume_scale": 5},
                {"max_safety_orders": 100, "safety_order_volume_scale": 5},
                {"max_safety_orders": 12, "safety_order_type": "fixed",
                 "safety_order_volume_scale": 3},
                {"max_safety_orders": 5, "safety_order_volume_scale": 0},
                {"max_safety_orders": 5, "safety_order_volume_scale": 0.5},
                {"max_safety_orders": 5, "safety_order_volume_scale": "2"}):
        case = {"config": cfg}
        try:
            case["expected"] = SO_CALC.get_total_multiplier(cfg)
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def base_order_size_cases(rng):
    """One Python shape is deliberately not reproduced as a value: the
    non-percentage/non-fixed branch returns `config.get("base_order_fixed")`
    *unconverted*, so a non-numeric `base_order_btc`/`base_order_fixed` comes back
    as a string (it would raise at the caller's first arithmetic use). Those cases
    are marked `non_numeric_python` and the Rust port is required to raise."""
    cases = []
    balances = [0.0, 1.0, 50.0, 1234.5678, 100000.0, -10.0]

    def record(case, cfg, balance):
        try:
            value = SO_CALC.calculate_base_order_size(cfg, balance)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                case["non_numeric_python"] = repr(value)
            else:
                case["expected"] = value
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)

    for cfg in BASE_CONFIGS + [{}]:
        for balance in balances:
            record({"config": cfg, "balance": balance}, cfg, balance)
    for _ in range(120):
        cfg = random_config(rng)
        balance = rng.choice(balances + [round(rng.uniform(0, 5000), 4)])
        record({"config": cfg, "balance": balance}, cfg, balance)
    auto_pct = dict(CFG_PERCENT, auto_calculate_order_sizes=True)
    for cfg in (auto_pct, dict(CFG_PERCENT, auto_calculate_order_sizes=True,
                               safety_order_type="fixed"),
                dict(CFG_PERCENT, auto_calculate_order_sizes=True, max_safety_orders=0),
                dict(CFG_AUTO, base_order_type="fixed_usd", base_order_fixed=25.0),
                dict(CFG_AUTO, base_order_type="fixed_btc", base_order_btc=0.001),
                dict(CFG_AUTO, base_order_type="fixed_usd", base_order_fixed=25.0,
                     safety_order_volume_scale=1.5),
                dict(CFG_AUTO, base_order_type="fixed_usd", max_safety_orders=0),
                dict(CFG_AUTO, base_order_type="fixed_usd", base_order_fixed=0.0),
                {"base_order_type": "weird", "base_order_fixed": 7.5},
                {"base_order_type": "weird"},
                {"base_order_type": "percentage"},
                {"base_order_type": "fixed_btc", "base_order_btc": 0.002,
                 "base_order_fixed": 0.001},
                {"base_order_type": "fixed_usd", "base_order_btc": 0.0005,
                 "base_order_fixed": 0.001},
                {"base_order_type": "fixed_usd", "base_order_btc": 0.0001,
                 "base_order_fixed": 0.001},
                {"base_order_type": "fixed_usd", "base_order_btc": 0.0001},
                {"base_order_type": "percentage", "base_order_percentage": 0},
                {"base_order_type": "percentage", "base_order_percentage": None},
                {"base_order_type": "percentage", "base_order_percentage": "10"},
                {"base_order_type": True},
                {"base_order_type": "percentage", "max_safety_orders": None},
                {"base_order_type": "percentage", "auto_calculate_order_sizes": True,
                 "max_safety_orders": None},
                {"base_order_type": "percentage", "auto_calculate_order_sizes": True,
                 "max_safety_orders": "5"}):
        for balance in (0.0, 100.0):
            record({"config": cfg, "balance": balance}, cfg, balance)

    # Strict numeric_config_value keys: base_order_btc / base_order_fixed are read
    # through numeric_config_value by resolve_fixed_base_order_size, so the fixed
    # Python rejects a present non-number (bool, null, string) or a non-finite
    # number for either key, regardless of which type wins. A non-finite f64
    # cannot ride in a serde_json number (it rejects the token), so the non-finite
    # shapes are the JSON string spellings here; backend-rs/src/engine/pyconfig.rs
    # unit-tests the f64 NaN/inf path directly.
    for bad in (True, False, None, "10", "NaN", "Infinity", "-Infinity"):
        for order_type in ("fixed", "fixed_btc"):
            for key in ("base_order_btc", "base_order_fixed"):
                cfg = {"base_order_type": order_type, "max_safety_orders": 1, key: bad}
                record({"config": cfg, "balance": 100.0}, cfg, 100.0)
    return cases


def series_cases(rng):
    """cumulative_so_deviation_pct / safety_order_price_from_deviation, plus the
    cross-check that the inline series in calculate_safety_order_price and the
    shared one in safety_order_spacing.py agree (one formula, two call sites)."""
    cases = []
    combos = []
    for order in (-2, -1, 0, 1, 2, 3, 5, 10):
        for scale in (0.0, 0.5, 1, 1.0, 1.3, 1.5, 2.0, 3.0):
            combos.append((2.0, scale, order))
    for _ in range(60):
        combos.append((round(rng.uniform(0.1, 20.0), 6),
                       rng.choice([1, 1.0, 1.05, 1.5, 2.0, 0.75]),
                       rng.randint(0, 12)))
    for dev, scale, order in combos:
        for direction in ("long", "short"):
            entry = round(rng.uniform(0.00001, 50000.0), 8)
            case = {"deviation": dev, "step_scale": scale, "order_number": order,
                    "entry_price": entry, "direction": direction}
            try:
                total = SPACING.cumulative_so_deviation_pct(dev, scale, order)
                case["expected_total_deviation"] = total
                case["expected_price"] = SPACING.safety_order_price_from_deviation(
                    entry, total, direction)
            except Exception as e:  # noqa: BLE001
                case["error"] = type(e).__name__
                cases.append(case)
                continue
            # same closed form, reached through the strategy's own method
            strategy_price = IndicatorOrderSizingMixin.calculate_safety_order_price(
                SimpleNamespace(config={"price_deviation": dev,
                                        "safety_order_step_scale": scale}),
                entry, order, direction)
            assert strategy_price == case["expected_price"], (
                "calculate_safety_order_price diverged from the shared series: "
                f"{strategy_price!r} != {case['expected_price']!r} for {case}")
            cases.append(case)
    return cases


def safety_order_price_cases(rng):
    cases = []
    plans = [None, {"locked": True, "targets": []},
             {"locked": True, "base_deviation_pct": 1.5, "step_scale": 1.25,
              "entry_price": 200.0, "direction": "short",
              "targets": [{"order_number": 1, "deviation_pct": 1.5, "price": 203.0},
                          {"order_number": 2, "deviation_pct": 3.375, "price": 206.75}]},
             {"base_deviation_pct": 0.75, "step_scale": 1, "entry_price": 99.0},
             {"base_deviation_pct": 0.75, "entry_price": 99.0},
             {"base_deviation_pct": None, "entry_price": 99.0},
             {"base_deviation_pct": "1.5", "entry_price": 99.0},
             {"base_deviation_pct": 2.0, "entry_price": 0.0},
             {"base_deviation_pct": 2.0, "entry_price": None},
             {"base_deviation_pct": 2.0, "entry_price": -5.0},
             {"base_deviation_pct": 2.0, "entry_price": 99.0, "direction": "short",
              "step_scale": 1.5},
             {}]
    for cfg in (CFG_PERCENT, CFG_VOLATILITY, {"price_deviation": 3.5, "safety_order_step_scale": 1.4},
                {"price_deviation": 0.0, "safety_order_step_scale": 1.0}, {}):
        for plan in plans:
            for order in (0, 1, 2, 4):
                for direction in ("long", "short"):
                    position = None if plan is None else SimpleNamespace(safety_order_plan=plan)
                    case = {"config": cfg, "entry_price": 100.0, "order_number": order,
                            "direction": direction,
                            "plan": None if plan is None else plan}
                    try:
                        case["expected"] = IndicatorOrderSizingMixin.calculate_safety_order_price(
                            SimpleNamespace(config=cfg), 100.0, order, direction, position)
                    except Exception as e:  # noqa: BLE001
                        case["error"] = type(e).__name__
                    cases.append(case)
    for _ in range(90):
        cfg = {"price_deviation": round(rng.uniform(0.1, 20.0), 6),
               "safety_order_step_scale": rng.choice([1, 1.0, 1.2, 1.5, 2.0])}
        plan = {"base_deviation_pct": round(rng.uniform(0.1, 5.0), 6),
                "step_scale": rng.choice([1, 1.0, 1.4]),
                "entry_price": round(rng.uniform(1.0, 5000.0), 6)}
        entry = round(rng.uniform(1.0, 5000.0), 6)
        order = rng.randint(0, 8)
        direction = rng.choice(["long", "short"])
        case = {"config": cfg, "entry_price": entry, "order_number": order,
                "direction": direction, "plan": plan}
        try:
            case["expected"] = IndicatorOrderSizingMixin.calculate_safety_order_price(
                SimpleNamespace(config=cfg), entry, order, direction,
                SimpleNamespace(safety_order_plan=plan))
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    # position absent vs plan absent are the same fall-through
    for order in (1, 3):
        case = {"config": CFG_PERCENT, "entry_price": 250.0, "order_number": order,
                "direction": "long", "plan": None}
        case["expected"] = IndicatorOrderSizingMixin.calculate_safety_order_price(
            SimpleNamespace(config=CFG_PERCENT), 250.0, order, "long", None)
        cases.append(case)
    return cases


def target_price_cases():
    cases = []
    plans = [
        None,
        [],
        "not-a-plan",
        42,
        {},
        {"targets": None},
        {"targets": []},
        {"targets": []},
        {"base_deviation_pct": 2.0},
        {"base_deviation_pct": 2.0, "step_scale": 1.0, "entry_price": 100.0},
        {"base_deviation_pct": 2.0, "step_scale": 1.5, "entry_price": 100.0, "direction": "short"},
        {"base_deviation_pct": 2.0, "step_scale": None, "entry_price": 100.0},
        {"base_deviation_pct": 2.0, "step_scale": 0, "entry_price": 100.0},
        {"base_deviation_pct": "2.0", "step_scale": "1.5", "entry_price": "100"},
        {"base_deviation_pct": "abc", "entry_price": 100.0},
        {"base_deviation_pct": None},
        {"locked": True, "base_deviation_pct": 9.0, "entry_price": 100.0,
         "targets": [{"order_number": 1, "price": 98.0},
                     {"order_number": 2, "price": None},
                     {"order_number": 3, "price": 94.0},
                     {"order_number": "4", "price": 92.0},
                     {"order_number": 2.0, "price": 95.0}]},
        {"locked": True, "targets": [{"order_number": 1}]},
        {"locked": True, "targets": [{"order_number": 1, "price": "99.5"}]},
        {"locked": True, "targets": [{"order_number": None, "price": 88.0},
                                     {"order_number": 1, "price": 97.0}]},
        {"locked": True, "base_deviation_pct": 1.0, "entry_price": 50.0,
         "targets": [{"order_number": 2, "price": 48.5}]},
        {"locked": True, "targets": ["nope"]},
        {"locked": True, "targets": [{"order_number": "x", "price": 1.0}]},
        {"locked": True, "targets": [{"order_number": 1, "price": None}]},
        {"targets": "nope"},
    ]
    for plan in plans:
        for order in (-1, 0, 1, 2, 4):
            for entry in (None, 0.0, 150.0, -3.0):
                for direction in (None, "long", "short"):
                    case = {"plan": plan, "order_number": order, "entry_price": entry,
                            "direction": direction}
                    try:
                        case["expected"] = SPACING.target_price_from_plan(
                            plan, order, entry, direction)
                    except Exception as e:  # noqa: BLE001
                        case["error"] = type(e).__name__
                    cases.append(case)
    return cases


def main():
    rng = random.Random(20261013)
    data = {
        "definition": definition_case(),
        "flatten": flatten_cases(),
        "needs": needs_cases(rng),
        "ai_params": ai_params_cases(),
        "bull_flag_params": bull_flag_params_cases(),
        "fear_greed_params": fear_greed_params_cases(),
        "vwap": vwap_cases(),
        "qfl": qfl_cases(),
        "timeframe_map": timeframe_map_cases(),
        "traditional": traditional_cases(rng),
        "daily_atr": daily_atr_cases(),
        "total_multiplier": total_multiplier_cases(rng),
        "base_order_size": base_order_size_cases(rng),
        "series": series_cases(rng),
        "safety_order_price": safety_order_price_cases(rng),
        "target_price": target_price_cases(),
    }
    OUT.write_text(json.dumps(data, allow_nan=False, sort_keys=True,
                              separators=(",", ":")) + "\n")
    print("wrote " + " / ".join(f"{len(v) if isinstance(v, list) else 1} {k}"
                                for k, v in data.items()) + f" to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
