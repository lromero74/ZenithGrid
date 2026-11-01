"""Golden fixture for the signal-processor SELL decision PURE logic, generated
from the authoritative Python implementation (CLAUDE.md rule 13 — Python is
authoritative, the Rust port must match exactly, not approximately):

  app/trading_engine/execution_mode.py :: resolve_execution_type, mid_price
  app/trading_engine/signal_processor/sell_decision.py ::
      _is_protective_exit, _verify_mark_profit_allows_sell (pure inner),
      _build_market_context, _prepare_market_context_with_previous,
      _resolve_sell_decision, _check_sell_gates
      (and the decide->classify->gate sequence _decide_and_execute_sell runs)
  app/trading_engine/signal_processor/collapse_gate.py :: _safe_new_deal_block
  app/trading_engine/signal_processor/post_admission_checks.py ::
      min_sellable_quote, apply_sellable_floor, _enforce_sellable_floor,
      _run_post_admission_checks

The Rust port in backend-rs/src/engine/signal/ must reproduce these outputs
bit-for-bit. Run:

  backend/venv/bin/python3 parity/golden/gen_signal_sell.py

parity/test_golden_fixtures.py fails if the committed fixture drifts from Python.

IO the Python code needs is injected here as plain inputs / stub objects, exactly
as the Rust port documents: the exchange ticker and order-book lookups, the DB
cooldown + speculative-bucket reads and the collapse-risk store read are stubbed;
`utcnow()` is a fixed naive-UTC instant; `_record_signal` (Signal persistence) and
the ceiling-reservation release are no-ops. No production DB is touched.

Crafted edge cases requested for this port: exactly-at-TP and just-below-TP-after
-fees around the fee-calibrated mark-profit floor, TSL/stop-loss/protective-exit
classification boundaries (including the exit_kind override), the gate ordering
(mark-profit before slippage before pending-limit), and missing/None fields.

Written with json sort_keys=True so the fixture is byte-identical regardless of
PYTHONHASHSEED. Order-sensitive dict inputs (signal_data indicators /
candles_by_timeframe) are stored as arrays of pairs so the Python insertion order
that the indicator assembly walks survives the sort.
"""

import asyncio
import json
import logging
import random
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

# Golden harness: fixed test-only JWT (silences the default-secret warning)
# and no log output — fixtures compare JSON only, so every run is stderr-quiet.
os.environ.setdefault("JWT_SECRET_KEY", "parity-golden-test-only-not-for-production")
logging.disable(logging.CRITICAL)
OUT = Path(__file__).with_name("signal_sell.json")

from app.services.pnl_service import fee_adjusted_tp_floor  # noqa: E402
from app.strategies.indicator_based import IndicatorBasedStrategy  # noqa: E402
from app.trading_engine.signal_processor import collapse_gate as CG  # noqa: E402
from app.trading_engine.signal_processor import post_admission_checks as PAC  # noqa: E402
from app.trading_engine.signal_processor import sell_decision as SD  # noqa: E402


# ---------------------------------------------------------------------------
# plain-data position / ticker / config builders
# ---------------------------------------------------------------------------

POS_FIELDS = [
    "id", "product_id", "direction", "average_buy_price", "short_average_sell_price",
    "total_quote_spent", "total_base_acquired", "short_total_sold_quote",
    "short_total_sold_base", "entry_fees_quote", "execution_override",
    "closing_via_limit", "limit_close_order_id", "entry_stop_loss",
    "entry_take_profit_target", "trailing_stop_loss_price", "trailing_tp_active",
    "highest_price_since_tp", "highest_price_since_entry", "tp_condition_armed",
    "opened_at", "strategy_config_snapshot",
]

SNAPSHOT_FIELDS = [
    "highest_price_since_entry", "trailing_stop_loss_price", "trailing_tp_active",
    "highest_price_since_tp", "tp_condition_armed",
]

DEFAULT_POS = {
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
    "execution_override": None,
    "closing_via_limit": False,
    "limit_close_order_id": None,
    "entry_stop_loss": None,
    "entry_take_profit_target": None,
    "trailing_stop_loss_price": None,
    "trailing_tp_active": None,
    "highest_price_since_tp": None,
    "highest_price_since_entry": None,
    "tp_condition_armed": False,
    "opened_at": None,
    "strategy_config_snapshot": None,
}


def pos(**overrides) -> dict:
    spec = dict(DEFAULT_POS)
    spec.update(overrides)
    return spec


def build_pos(spec: dict):
    """A stand-in carrying the spec's attributes (minus the `absent` list). A
    present `null` stays present, exactly like the SimpleNamespace/MagicMock
    stand-ins backend unit tests use."""
    absent = set(spec.get("absent") or [])
    obj = SimpleNamespace()
    for key in POS_FIELDS:
        if key in absent or key not in spec:
            continue
        setattr(obj, key, spec[key])
    return obj


def snapshot_pos(obj) -> dict:
    return {key: getattr(obj, key, None) for key in SNAPSHOT_FIELDS}


# Deterministic thin book for the chunked-exit path (ab9b6b5ad): 0.5 base
# at the ticker best bid and nothing else. Mirrors the crafted HoldGateRecorder
# premise in the market_guard depth-block cases ('0.5 of 1.0 fillable') so
# `plan_chunked_exit` computes a real 0.5 chunk instead of the
# 'book/minimums unavailable' paused hold (which would leak the stub's name
# into the golden reasons). Only the 5 market_guard + depth-block + non-
# protective `check_sell_gates` cases reach this path: every other section
# patches `check_sell_slippage` the same way and never calls `get_product_book`.
THIN_BOOK_BIDS = [{"price": "103.60", "size": "0.5"}]


class StubExchange:
    def __init__(self, ticker):
        self._ticker = ticker

    async def get_ticker(self, product_id):
        if isinstance(self._ticker, Exception):
            raise self._ticker
        return self._ticker

    async def get_product_book(self, product_id, limit=None):
        return {"bids": [dict(level) for level in THIN_BOOK_BIDS]}


class _EmptyExecuteResult:
    """No rows: `.first()` -> None (no resting ladder), `.all()` -> []."""

    def first(self):
        return None

    def all(self):
        return []

    def scalars(self):
        return self

    def scalar(self):
        return None


class StubEmptyDB:
    """DB stand-in with empty tables: `has_active_ladder` -> False (the
    00c949654 ladder guard in `_check_sell_gates` needs a live `db.execute`).
    No `db is None` branches exist on the sell path, so swapping the old
    `db=None` for this stub changes nothing else."""

    async def execute(self, _query):
        return _EmptyExecuteResult()

    async def commit(self):
        return None

    async def rollback(self):
        return None


def ctx_for(ticker, current_price, product_id="BTC-USD"):
    return SimpleNamespace(
        db=StubEmptyDB(), exchange=StubExchange(ticker), trading_client=None, bot=None,
        product_id=product_id, current_price=current_price, strategy=None,
        entry_authorization=None, budget_note=None,
    )


async def _noop_record_signal(*args, **kwargs):
    return None


class HoldGateRecorder:
    """Patch for ``SD.check_sell_slippage`` recording the call and returning the
    crafted outcome."""

    def __init__(self, proceed, reason):
        self.proceed = proceed
        self.reason = reason

    async def __call__(self, exchange, product_id, position, config):
        return self.proceed, self.reason


# ---------------------------------------------------------------------------
# configs
# ---------------------------------------------------------------------------

BASE_CFG = {
    "take_profit_percentage": 3.0, "take_profit_mode": "fixed",
    "stop_loss_enabled": False, "trailing_stop_loss": False,
    "base_order_conditions": [], "safety_order_conditions": [],
    "take_profit_conditions": [], "base_order_logic": "and",
    "safety_order_logic": "and", "take_profit_logic": "and",
}
CFG_FIXED = dict(BASE_CFG)
CFG_TRAILING = dict(BASE_CFG, take_profit_mode="trailing", trailing_deviation=1.0)
CFG_STOP = dict(BASE_CFG, stop_loss_enabled=True, stop_loss_percentage=-10.0)
CFG_TSL = dict(BASE_CFG, trailing_stop_loss=True, trailing_stop_deviation=5.0)

GATE_CFGS = {
    "limit3": {"take_profit_order_type": "limit", "take_profit_percentage": 3.0},
    "limit_default": {"take_profit_order_type": "limit"},
    "post_only": {"take_profit_order_type": "post_only_limit",
                  "take_profit_percentage": 1.0},
    "market": {"take_profit_order_type": "market", "take_profit_percentage": 3.0},
    "market_guard": {"take_profit_order_type": "market", "take_profit_percentage": 3.0,
                     "slippage_guard": True},
    "empty": {},
}


# ---------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------

def execution_type_cases():
    cases = []
    for override in (None, "market", "post_only_limit", "limit", "junk", 5, True, ""):
        for config in (None, {}, {"take_profit_order_type": "limit"},
                       {"take_profit_order_type": "post_only_limit"},
                       {"base_execution_type": "limit"},
                       {"take_profit_order_type": "junk"},
                       {"take_profit_order_type": None}):
            for leg in ("take_profit_order_type", "base_execution_type",
                        "dca_execution_type"):
                obj = build_pos(pos(execution_override=override))
                case = {"execution_override": override, "config": config, "leg": leg}
                try:
                    case["expected"] = SD.resolve_execution_type(obj, config, leg)
                except Exception as e:  # noqa: BLE001
                    case["error"] = type(e).__name__
                cases.append(case)
    return cases


def mid_price_cases():
    cases = []
    tickers = [
        None, {}, {"best_bid": "100", "best_ask": "102"},
        {"bid": 1.5, "ask": 2.5}, {"best_bid": 0, "best_ask": 0},
        {"best_bid": 100}, {"best_ask": 102}, {"best_bid": 0.0, "best_ask": 3.0},
        {"best_bid": 1, "best_ask": 1},
    ]
    for ticker in tickers:
        case = {"ticker": ticker}
        try:
            case["expected"] = SD.mid_price(ticker)
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


def is_protective_exit_cases():
    cases = []
    reasons = [
        "", "Stop loss triggered at -10.00%",
        "Trailing stop loss triggered at 1.23000000",
        "Trailing TP triggered (profit: 2.00%)",
        "Take profit target reached (net of fees): 3.00%",
        "Pattern TSL triggered: $1.0000 <= TSL $2.0000 (profit: -5.00%)",
        "Pattern TTP triggered: $1.0000 (peak $2.0000, profit: 2.00%)",
        "Pattern TTP active: holding for more (profit: 2.00%, peak $2.0000)",
        "TSL triggered", "Stop Loss", "trailing stop hit",
        "Conditions met but profit too low after fees (1.00% < 2.00%)",
        "TradingView webhook sell", "Slippage guard: not enough depth",
        "Holding (profit: 1.00%, target: 3.0%)",
    ]
    signal_datas = [
        None, {},
        {"exit_kind": "stop_loss"}, {"exit_kind": "trailing_stop"},
        {"exit_kind": "trailing_stop_loss"}, {"exit_kind": "tsl"},
        {"exit_kind": "trailing_tp"}, {"exit_kind": "trailing_take_profit"},
        {"exit_kind": "ttp"}, {"exit_kind": "webhook"}, {"exit_kind": "force_market"},
        {"exit_kind": "force"}, {"exit_kind": "take_profit"}, {"exit_kind": "tp"},
        {"exit_kind": "signal"}, {"exit_kind": "conditions"},
        {"exit_kind": "protective"}, {"exit_kind": ""},
        {"exit_kind": None, "exit_type": "tsl"}, {"exit_type": "stop_loss"},
        {"exit_kind": "STOP_LOSS"}, {"exit_kind": "TRAILING_TP"},
        {"exit_kind": True}, {"exit_kind": 5}, {"exit_kind": "Stop Loss"},
        {"exit_kind": "webhook", "exit_type": "stop_loss"},
    ]
    for reason in reasons:
        for sd in signal_datas:
            cases.append({"sell_reason": reason, "signal_data": sd,
                          "expected": SD._is_protective_exit(reason, sd)})
    return cases


def classify_protective_exit_cases():
    """The pure sequence _decide_and_execute_sell runs before the gates."""
    cases = []
    for reason in ("", "Stop loss triggered at -10.00%",
                   "Trailing TP triggered (profit: 2.00%)",
                   "Take profit target reached (net of fees): 3.00%",
                   "TradingView webhook sell"):
        for force in (False, True):
            for sd in ({}, {"exit_kind": "webhook"}, {"exit_kind": "protective"},
                       {"exit_kind": "take_profit"}, {"exit_kind": ""},
                       {"exit_kind": None}):
                signal_data = dict(sd)
                is_protective = SD._is_protective_exit(reason, signal_data) or force
                signal_data["exit_trigger_reason"] = reason
                if is_protective and not signal_data.get("exit_kind"):
                    signal_data["exit_kind"] = "protective" if not force else "webhook"
                cases.append({
                    "sell_reason": reason, "force_webhook": force, "signal_data": sd,
                    "expected": {"is_protective": bool(is_protective),
                                 "signal_data": signal_data},
                })
    return cases


def resolve_sell_decision_cases():
    cases = []
    signals = [
        {},
        {"_webhook_force_sell": True},
        {"_force_sell": True},
        {"_webhook_force_sell": True, "exit_trigger_reason": "custom tv reason"},
        {"_force_sell": 1, "exit_kind": "protective"},
        {"_webhook_force_sell": True, "exit_kind": "webhook"},
        {"_webhook_force_sell": False, "_force_sell": False},
        {"_webhook_force_sell": None, "exit_trigger_reason": "pre-set"},
    ]
    strategy_results = [(False, "Holding (profit: 1.00%, target: 3.0%)"),
                        (True, "Take profit target reached (net of fees): 3.00%"),
                        (True, "Stop loss triggered at -10.00%")]
    for signal in signals:
        for result in strategy_results:
            class StubStrategy:
                async def should_sell(self, signal_data, position, current_price, market_context=None):
                    return result

            signal_data = dict(signal)
            case = {"signal_data": signal, "strategy_result": list(result)}
            try:
                should, reason, force = asyncio.run(SD._resolve_sell_decision(
                    StubStrategy(), signal_data, None, 100.0, {}))
                case["expected"] = [bool(should), reason, bool(force)]
                case["signal_data_after"] = signal_data
            except Exception as e:  # noqa: BLE001
                case["error"] = type(e).__name__
            cases.append(case)
    return cases


def _mark_for_floor(pos_spec, cfg, tp_pct):
    """A mark price landing the mark-profit % exactly on the fee-adjusted floor."""
    basis = (pos_spec["short_total_sold_quote"] if pos_spec["direction"] == "short"
             else pos_spec["total_quote_spent"]) or 0.0
    base = (pos_spec["short_total_sold_base"] if pos_spec["direction"] == "short"
            else pos_spec["total_base_acquired"]) or 0.0
    if basis <= 0 or not base:
        return None
    floor = fee_adjusted_tp_floor(build_pos(pos_spec), tp_pct)
    if pos_spec["direction"] == "short":
        return basis * (1.0 - floor / 100.0) / base
    return basis * (1.0 + floor / 100.0) / base


def mark_profit_gate_cases():
    cases = []
    poss = {
        "long_fee": pos(entry_fees_quote=0.6),
        "long_nofee": pos(entry_fees_quote=None),
        "long_zero_basis": pos(total_quote_spent=0.0),
        "long_frac_base": pos(total_base_acquired=0.5),
        "short": pos(direction="short", short_total_sold_quote=100.0,
                     short_total_sold_base=1.0, total_quote_spent=0.0),
        "short_fee": pos(direction="short", short_total_sold_quote=100.0,
                         short_total_sold_base=1.0, total_quote_spent=0.0,
                         entry_fees_quote=0.6),
        "short_zero_basis": pos(direction="short", short_total_sold_quote=0.0,
                                short_total_sold_base=1.0, total_quote_spent=0.0),
        "long_null_base": pos(total_base_acquired=None),
        "short_null_sold_quote": pos(direction="short", short_total_sold_quote=None,
                                     short_total_sold_base=1.0, total_quote_spent=0.0),
        "short_null_sold_base": pos(direction="short", short_total_sold_quote=100.0,
                                    short_total_sold_base=None, total_quote_spent=0.0),
    }
    for cfg_name, cfg in GATE_CFGS.items():
        tp_pct = cfg.get("take_profit_percentage", 3.0)
        for pos_name, spec in poss.items():
            mid = _mark_for_floor(spec, cfg, tp_pct)
            marks = []
            if mid and mid > 0:
                for d in (-0.02, -0.005, -0.001, -1e-9, 0.0, 1e-9, 0.001, 0.005, 0.02):
                    marks.append(mid * (1.0 + d))
                marks.append(mid)
            # ticker missing -> mid_price None -> falls back to current_price
            for ticker, price in [(None, 100.0), ({}, 103.5),
                                  ({"best_bid": 0, "best_ask": 0}, 102.0)]:
                case = {"config": cfg, "position": spec, "ticker": ticker,
                        "current_price": price}
                try:
                    allowed, reason = asyncio.run(SD._verify_mark_profit_allows_sell(
                        ctx_for(ticker, price), build_pos(spec), cfg))
                    case["expected"] = [bool(allowed), reason]
                except Exception as e:  # noqa: BLE001
                    case["error"] = type(e).__name__
                cases.append(case)
            for mark in marks:
                ticker = {"best_bid": mark, "best_ask": mark}
                case = {"config": cfg, "position": spec, "ticker": ticker,
                        "current_price": 100.0}
                try:
                    allowed, reason = asyncio.run(SD._verify_mark_profit_allows_sell(
                        ctx_for(ticker, 100.0), build_pos(spec), cfg))
                    case["expected"] = [bool(allowed), reason]
                except Exception as e:  # noqa: BLE001
                    case["error"] = type(e).__name__
                cases.append(case)
    return cases


def check_sell_gates_cases():
    cases = []
    poss = {
        "long": pos(),
        "long_fee": pos(entry_fees_quote=0.6),
        "pending_limit": pos(closing_via_limit=True, limit_close_order_id=77),
        "short": pos(direction="short", short_total_sold_quote=100.0,
                     short_total_sold_base=1.0, total_quote_spent=0.0),
        "short_pending": pos(direction="short", short_total_sold_quote=100.0,
                             short_total_sold_base=1.0, total_quote_spent=0.0,
                             closing_via_limit=True, limit_close_order_id=7),
    }
    slippages = [(True, None), (False, "Insufficient book depth: only 0.5 of 1.0 base fillable"),
                 (False, "VWP profit 0.50% < floor 2.10%"), (True, "")]
    for cfg_name, cfg in GATE_CFGS.items():
        for pos_name, spec in poss.items():
            for protective in (False, True):
                for slip in slippages:
                    ticker = {"best_bid": 103.6, "best_ask": 103.6}
                    sd = {"take_profit_signal": True}
                    case = {"config": cfg, "position": spec, "is_protective": protective,
                            "ticker": ticker, "current_price": 103.5,
                            "slippage_proceed": slip[0], "slippage_reason": slip[1]}
                    with patch.object(SD, "_record_signal", _noop_record_signal), \
                            patch.object(SD, "check_sell_slippage",
                                         HoldGateRecorder(slip[0], slip[1])):
                        try:
                            result = asyncio.run(SD._check_sell_gates(
                                ctx_for(ticker, 103.5), build_pos(spec), sd, cfg,
                                protective))
                            case["expected"] = None if result is None else result["reason"]
                        except Exception as e:  # noqa: BLE001
                            case["error"] = type(e).__name__
                    cases.append(case)
    return cases


def decide_sell_cases(rng):
    """The composed decision _decide_and_execute_sell runs: resolve -> classify
    -> gates. Market context is built by the real code but never read by
    should_sell, so the Rust port assembles it at the caller boundary (see the
    module docs) and this section pins the decision only."""
    cases = []
    gate_limit = dict(GATE_CFGS["limit3"])
    gate_market = dict(GATE_CFGS["market"])
    setups = [
        ("fixed", CFG_FIXED, pos(strategy_config_snapshot=gate_limit)),
        ("fixed_fee", CFG_FIXED, pos(entry_fees_quote=0.6,
                                     strategy_config_snapshot=gate_limit)),
        ("fixed_short", CFG_FIXED, pos(direction="short", short_total_sold_quote=100.0,
                                       short_total_sold_base=1.0, total_quote_spent=0.0,
                                       strategy_config_snapshot=gate_limit)),
        ("trailing", CFG_TRAILING, pos(strategy_config_snapshot=gate_market)),
        ("trailing_armed", CFG_TRAILING,
         pos(trailing_tp_active=True, highest_price_since_tp=110.0,
             strategy_config_snapshot=gate_market)),
        ("tsl", CFG_TSL, pos(highest_price_since_entry=120.0,
                             strategy_config_snapshot=gate_market)),
        ("stop", CFG_STOP, pos(strategy_config_snapshot=gate_market)),
        ("pattern", CFG_FIXED, pos(entry_stop_loss=95.0, entry_take_profit_target=110.0,
                                   strategy_config_snapshot=gate_market)),
        ("pattern_ttp", CFG_FIXED, pos(entry_stop_loss=95.0, entry_take_profit_target=110.0,
                                       trailing_tp_active=True, highest_price_since_tp=112.0,
                                       strategy_config_snapshot=gate_market)),
        ("null_base", CFG_FIXED, pos(total_base_acquired=None,
                                     strategy_config_snapshot=gate_limit)),
        ("null_spent", CFG_FIXED, pos(total_quote_spent=None,
                                      strategy_config_snapshot=gate_limit)),
        ("null_short_sold_base", CFG_FIXED,
         pos(direction="short", short_total_sold_quote=100.0,
             short_total_sold_base=None, total_quote_spent=0.0,
             strategy_config_snapshot=gate_limit)),
        ("null_short_sold_quote", CFG_FIXED,
         pos(direction="short", short_total_sold_quote=None,
             short_total_sold_base=1.0, total_quote_spent=0.0,
             strategy_config_snapshot=gate_limit)),
        ("pending_limit", CFG_FIXED, pos(closing_via_limit=True, limit_close_order_id=42,
                                         strategy_config_snapshot=gate_limit)),
    ]
    prices = (88.0, 95.0, 100.0, 103.0, 103.09, 103.1, 103.11, 110.0, 112.0, 120.0)
    for name, cfg, spec in setups:
        for price in prices:
            for tp_signal in (False, True):
                for force in (False, True):
                    strategy = IndicatorBasedStrategy(dict(cfg))
                    obj = build_pos(spec)
                    signal_data = {"take_profit_signal": tp_signal, "price": price}
                    if force:
                        signal_data["_webhook_force_sell"] = True
                        signal_data["exit_trigger_reason"] = "TradingView webhook sell"
                    case = {"config": cfg, "position": spec, "current_price": price,
                            "signal_data": dict(signal_data), "force_webhook": force,
                            "now_epoch": 1_700_000_000.0,
                            "ticker": {"best_bid": 103.6, "best_ask": 103.6},
                            "slippage_proceed": True, "slippage_reason": None}
                    with patch.object(SD, "_record_signal", _noop_record_signal), \
                            patch.object(SD, "check_sell_slippage",
                                         HoldGateRecorder(True, None)), \
                            patch.object(SD, "_previous_market_context", {}):
                        try:
                            mc = SD._prepare_market_context_with_previous(
                                SimpleNamespace(id=1), "BTC-USD", signal_data, [], None, price)
                            should, reason, force_out = asyncio.run(
                                SD._resolve_sell_decision(strategy, signal_data, obj,
                                                          price, mc))
                            is_protective = SD._is_protective_exit(reason, signal_data) or force_out
                            signal_data["exit_trigger_reason"] = reason
                            if is_protective and not signal_data.get("exit_kind"):
                                signal_data["exit_kind"] = (
                                    "protective" if not force_out else "webhook")
                            hold = asyncio.run(SD._check_sell_gates(
                                ctx_for(case["ticker"], price), obj, signal_data,
                                spec.get("strategy_config_snapshot") or {}, is_protective))
                            case["expected"] = {
                                "should_sell": bool(should), "sell_reason": reason,
                                "force_webhook": bool(force_out),
                                "is_protective": bool(is_protective),
                                "exit_kind": signal_data.get("exit_kind"),
                                "gate_hold": None if hold is None else hold["reason"],
                            }
                            case["signal_data_after"] = signal_data
                            case["position_after"] = snapshot_pos(obj)
                        except Exception as e:  # noqa: BLE001
                            case["error"] = type(e).__name__
                    cases.append(case)
    return cases


def build_market_context_cases(rng):
    cases = []
    short_candles = [{"close": 100.0 + i} for i in range(5)]
    long_candles = [{"close": 100.0 + (i % 7) * 0.5 + i * 0.1} for i in range(30)]
    up_candles = [{"close": 100.0 + i * 0.7} for i in range(40)]
    indicator_sets = [
        None, [],
        [["rsi_14", 61.5], ["macd_12_26_9", 1.25], ["macd_signal_12_26_9", 0.9],
         ["macd_histogram_12_26_9", 0.35]],
        [["rsi_14", 25.0]],
        [["rsi", 40.0], ["macd", 0.5]],
        [["FIVE_MINUTE_bb_percent", 71.0], ["FIVE_MINUTE_bb_upper_20_2", 110.0],
         ["FIVE_MINUTE_bb_lower_20_2", 90.0], ["FIVE_MINUTE_price", 100.0]],
        [["THREE_MINUTE_bb_percent", 30.0], ["FIVE_MINUTE_bb_percent", 71.0],
         ["FIVE_MINUTE_bb_upper_20_2", 110.0], ["FIVE_MINUTE_bb_lower_20_2", 90.0]],
        [["bb_percent", 5.0], ["price", 100.0]],
    ]
    tf_sets = [
        None,
        [["FIVE_MINUTE", short_candles]],
        [["FIVE_MINUTE", long_candles]],
        [["FIVE_MINUTE", long_candles], ["THREE_MINUTE", up_candles]],
        [["THREE_MINUTE", up_candles], ["FIVE_MINUTE", short_candles]],
    ]
    for indicators in indicator_sets:
        for tfs in tf_sets:
            for price in (95.0, 100.0, 104.0):
                signal_data = None if indicators is None else {
                    "indicators": {k: v for k, v in indicators}}
                cbt = None if tfs is None else {tf: list(c) for tf, c in tfs}
                case = {"signal_indicators": indicators, "candles": long_candles,
                        "candles_by_timeframe": tfs, "current_price": price}
                try:
                    case["expected"] = SD._build_market_context(
                        signal_data, list(long_candles), cbt, price)
                except Exception as e:  # noqa: BLE001
                    case["error"] = type(e).__name__
                cases.append(case)
    return cases


def prepare_market_context_cases(rng):
    cases = []
    candles = [{"close": 100.0 + i * 0.3} for i in range(25)]
    for product_id in ("BTC-USD", "ETH-USD"):
        for preload in ([], [["1_BTC-USD", {"price": 90.0}]]):
            case = {"product_id": product_id, "bot_id": 1, "preload": preload,
                    "signal_indicators": None, "candles": candles,
                    "candles_by_timeframe": None, "current_price": 101.0}
            cache = {k: dict(v) for k, v in preload}
            with patch.object(SD, "_previous_market_context", cache):
                case["expected"] = SD._prepare_market_context_with_previous(
                    SimpleNamespace(id=1), product_id, None, list(candles), None, 101.0)
                case["cache_after"] = [[k, v] for k, v in
                                       SD._previous_market_context.items()]
            cases.append(case)
    return cases


def collapse_gate_cases():
    cases = []
    outcomes = [
        ("ok_dict", {"block": False, "reason": None}),
        ("ok_none", None),
        ("ok_true", True),
        ("err", RuntimeError("store down")),
        ("err2", ValueError("bad payload")),
    ]
    for name, outcome in outcomes:
        for now in (1000.0, 1600.0, 1600.1):
            for last in (None, 1000.0, 1599.0):
                case = {"outcome": name, "now": now, "last_warn_before": last}
                warned = []

                async def _lookup(db, product, _outcome=outcome):
                    if isinstance(_outcome, Exception):
                        raise _outcome
                    return _outcome

                class _Logger:
                    def warning(self, *args, **kwargs):
                        warned.append(args)

                with patch.object(CG, "get_new_deal_block", _lookup), \
                        patch.object(CG, "_collapse_warn_last", last), \
                        patch.object(CG.time, "monotonic", lambda _now=now: _now), \
                        patch.object(CG, "logger", _Logger()):
                    result = asyncio.run(CG._safe_new_deal_block(
                        SimpleNamespace(db=None, product_id="AERO-USDC")))
                    case["expected"] = {
                        "result": result,
                        "last_warn_after": CG._collapse_warn_last,
                        "warned": bool(warned),
                    }
                cases.append(case)
    return cases


def min_sellable_quote_cases(rng):
    cases = []
    fixed = [
        (1.0, 0.5, 0.00000001, 0.01, 1.023),
        (1.0, 0.5, 0.00000001, 0.01, 1.023) + (0.012, 0.15),
        (5.0, 0.0, 0.001, 0.01, 10.0),
        (1.0, 1.0, 0.0, 0.0, 2.0),
        (1.0, 1.0, 0.000001, 0.00000001, 0.5),
        (0.0, 0.0, 0.001, 0.01, 10.0),
        (1.0, 0.5, 0.00000001, 0.01, 0.0),
        (1.0, 0.5, 0.00000001, 0.01, -1.0),
        (1.0, 0.5, 0.00000001, 0.01, 1.0) + (1.0, 0.15),
        (1.0, 0.5, 0.00000001, 0.01, 1.0) + (-0.1, 0.15),
        (1.0, 0.5, 0.00000001, 0.01, 1.0) + (0.012, 1.0),
        (1.0, 0.5, 0.00000001, 0.01, 1.0) + (0.012, -0.1),
        (1.0, 0.5, 0.00000001, 0.01, 1.0) + (0.0, 0.0),
        (100.0, 0.0001, 0.00000001, 0.01, 45000.0),
    ]
    for args in fixed:
        case = {"args": list(args)}
        case["expected"] = PAC.min_sellable_quote(*args)
        cases.append(case)
    for _ in range(40):
        args = (round(rng.uniform(0, 20), 6), round(rng.uniform(0, 5), 8),
                rng.choice([0.0, 1e-8, 1e-6, 1e-5, 0.001, 0.01]),
                rng.choice([0.0, 1e-8, 1e-6, 0.001, 0.01, 0.1]),
                round(rng.uniform(0.0001, 50000), 8),
                round(rng.uniform(0, 0.05), 6), round(rng.uniform(0, 0.5), 6))
        cases.append({"args": list(args), "expected": PAC.min_sellable_quote(*args)})
    return cases


MINS = {"quote_min_size": "1.0", "base_min_size": "0.5",
        "base_increment": "0.00000001", "quote_increment": "0.01"}


def apply_sellable_floor_cases():
    cases = []
    amounts = [None, 0.0, -1.0, 0.5, 0.9, 1.0, 1.2, 5.0]
    budgets = [0.0, 1.0, 2.0, 10.0]
    for amount in amounts:
        for budget in budgets:
            for outcome in ("mins", "err"):
                case = {"quote_amount": amount, "price": 1.023,
                        "budget_available": budget, "minimums": MINS if outcome == "mins" else None}

                async def _mins(exchange, product_id, _outcome=outcome):
                    if _outcome == "err":
                        raise RuntimeError("minimums unavailable")
                    return dict(MINS)

                with patch.object(PAC, "get_product_minimums", _mins):
                    amount_out, reason = asyncio.run(PAC.apply_sellable_floor(
                        None, "AERO-USDC", 1.023, amount, budget))
                    case["expected"] = [amount_out, reason]
                cases.append(case)
    return cases


def enforce_sellable_floor_cases():
    cases = []
    for amount in (0.5, 1.2, None):
        for budget in (1.0, 10.0):
            for direction, market_type in (("long", "spot"), ("short", "spot"),
                                           ("long", "perps"), ("short", "perps")):
                case = {"quote_amount": amount, "quote_balance": budget,
                        "direction": direction, "market_type": market_type,
                        "price": 1.023, "minimums": MINS}

                async def _mins(exchange, product_id):
                    return dict(MINS)

                ctx = SimpleNamespace(exchange=None, product_id="AERO-USDC",
                                      current_price=1.023,
                                      bot=SimpleNamespace(market_type=market_type))
                with patch.object(PAC, "get_product_minimums", _mins):
                    amount_out, hold = asyncio.run(PAC._enforce_sellable_floor(
                        ctx, amount, budget, {"direction": direction, "price": 1.023}))
                    case["expected"] = {
                        "amount": amount_out,
                        "hold": None if hold is None else hold["reason"],
                    }
                cases.append(case)
    return cases


def post_admission_cases():
    cases = []
    base_cfg = {"deal_cooldown_seconds": 0, "base_order_size": 25.0}
    setups = [
        ("cooldown_off", dict(base_cfg), None, False, None),
        ("cooldown_active", dict(base_cfg, deal_cooldown_seconds=300), 120.0, False, None),
        ("cooldown_zero", dict(base_cfg, deal_cooldown_seconds=300), 0.0, False, None),
        ("cooldown_neg_remaining", dict(base_cfg, deal_cooldown_seconds=300), -5.0, False, None),
        ("cooldown_str", dict(base_cfg, deal_cooldown_seconds="60"), 30.9, False, None),
        ("spec_allowed", dict(base_cfg, deal_cooldown_seconds=0,
                              base_order_size=10.0), None, True, (True, "ok")),
        ("spec_blocked", dict(base_cfg, deal_cooldown_seconds=0,
                              base_order_size=10.0), None, True,
         (False, "Speculative bucket full (10.00/10.00 USD)")),
        ("spec_blocked_zero_size", dict(base_cfg, deal_cooldown_seconds=0,
                                        base_order_size=None), None, True,
         (False, "Speculative bucket full")),
    ]
    for name, cfg, remaining, is_spec, validation in setups:
        bot_cfg = {"is_speculative": "true"} if is_spec else None
        case = {"config": cfg, "bot_strategy_config": bot_cfg,
                "cooldown_remaining": remaining, "spec_validation":
                None if validation is None else [validation[0], validation[1]],
                "product_id": "AERO-USDC", "open_positions_count": 3}
        released = []

        async def _cooldown(db, bot, product_id, seconds, _r=remaining):
            return _r if _r is not None else 0.0

        async def _validate(db, bot, intended_cost_basis_usd, aggregate_usd_value,
                            _v=validation):
            return _v

        with patch.object(PAC, "get_deal_cooldown_remaining", _cooldown), \
                patch.object(PAC, "_release_ceiling_reservation",
                             lambda: released.append(True)), \
                patch("app.services.speculative.speculative_bucket_service"
                      ".validate_speculative_entry", _validate):
            bot = SimpleNamespace(strategy_config=bot_cfg)
            strategy = SimpleNamespace(config=cfg)
            try:
                blocked, reason, count = asyncio.run(PAC._run_post_admission_checks(
                    SimpleNamespace(db=None, bot=bot), None, bot, strategy,
                    "AERO-USDC", 5.0, 3))
                case["expected"] = [bool(blocked), reason, count]
                case["released"] = bool(released)
            except Exception as e:  # noqa: BLE001
                case["error"] = type(e).__name__
        cases.append(case)
    return cases


# ---------------------------------------------------------------------------

class Pool:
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


def main():
    rng = random.Random(20261013)
    sections = {
        "execution_type": execution_type_cases(),
        "mid_price": mid_price_cases(),
        "is_protective_exit": is_protective_exit_cases(),
        "classify_protective_exit": classify_protective_exit_cases(),
        "resolve_sell_decision": resolve_sell_decision_cases(),
        "mark_profit_gate": mark_profit_gate_cases(),
        "check_sell_gates": check_sell_gates_cases(),
        "decide_sell": decide_sell_cases(rng),
        "build_market_context": build_market_context_cases(rng),
        "prepare_market_context": prepare_market_context_cases(rng),
        "collapse_gate": collapse_gate_cases(),
        "min_sellable_quote": min_sellable_quote_cases(rng),
        "apply_sellable_floor": apply_sellable_floor_cases(),
        "enforce_sellable_floor": enforce_sellable_floor_cases(),
        "post_admission": post_admission_cases(),
    }
    OUT.write_text(json.dumps(sections, allow_nan=False, sort_keys=True,
                              separators=(",", ":")) + "\n")
    counts = " / ".join(f"{len(v)} {k}" for k, v in sections.items())
    print(f"wrote {counts} to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
