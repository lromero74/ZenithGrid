"""Golden fixture for the EXECUTION-PATH pure helpers, generated from the
authoritative Python implementation (CLAUDE.md rule 13 — Python is
authoritative, the Rust port must match exactly):

  app/trading_engine/sell_executor.py ::
      clamp_sell_base_amount, sell_fill_is_complete
  app/trading_engine/buy_executor.py ::
      _validate_stable_order_account, _resolve_buy_order_identity
  app/trading_engine/order_submit.py ::
      propguard_block_reason, extract_order_id, build_pending_order
  app/trading_engine/execution_mode.py ::
      strategy_needs_live_spread, passive_limit_price, mid_price,
      resolve_execution_type, ticker_spread_pct
  app/trading_engine/position_manager.py ::
      all_positions_exhausted_safety_orders, get_deal_cooldown_remaining
      (driven through a stub AsyncSession so its pure time math is
      authoritative, never re-derived here)
  app/trading_engine/sell_bookkeeping.py :: _accumulate_close_totals
  app/trading_engine/position_quote.py :: deployed_quote

The Rust port in backend-rs/src/engine/{execution,position_state}.rs must
reproduce these outputs bit-for-bit. Run:

  backend/venv/bin/python3 parity/golden/gen_exec_helpers.py

Non-finite floats cannot ride in JSON, so every float field (input echo and
expected value) is passed through `enc`, which turns `nan`/`inf`/`-inf` into
their Python `repr` strings. The Rust test decodes them back with `dec_f64`.
This is how the NaN paths that are reachable through exchange strings (a book
level of `"nan"`, a position field of `"nan"`) stay inside the golden.

Documented, deliberately-excluded edges (all unreachable from the real call
sites; each would need the Rust error-enum/`str()` machinery to grow):
  * `resolve_execution_type` with a NON-HASHABLE `execution_override` (a list or
    dict) raises `TypeError` in Python at `override in _VALID_OVERRIDES`
    (execution_mode.py:57). The Rust resolver
    (engine/signal/sell_decision.rs:46) has no `Result` and treats it as "not a
    valid override"; `positions.execution_override` is a text column the route
    validates to {"market", "post_only_limit", None} (routes/positions.rs:2573).
  * `propguard_block_reason` with a dict/list `error` value prints Python's repr
    (`{'a': 1}`) at order_submit.py:23; the shared `pyfmt::py_str` renders serde
    JSON. `error` is always the string returned by
    `prop_guard._preflight_check` (prop_guard.py:542).
  * `mid_price` / `ticker_spread_pct` with an absent ticker raise
    `AttributeError` in Python; the Rust ports take an already-extracted ticker
    mapping (execution_mode.py:78 is only ever called with
    `await exchange.get_ticker(...)`).

parity/test_golden_fixtures.py fails if the committed fixture drifts from
Python (and requires the output to be identical under two PYTHONHASHSEEDs).
Written with json sort_keys=True so it is byte-identical regardless of the
hash seed.

Crafted edges: clamp exactly at the balance and one precision increment over,
a haircut that floors to zero, fill exactly at (and just below) the 0.99
tolerance, spread with zero/None/negative bid/ask and an `"inf"` ask, cooldown
exactly elapsed / one microsecond short / one microsecond over, the
all-safety-orders-exhausted boundary with cascade `dca_levels`, shorts whose
entry trades are sells, and NaN reached through `"nan"` strings.
"""

import asyncio
import json
import logging
import math
import random
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

# Golden harness: fixed test-only JWT (silences the default-secret warning)
# and no log output — fixtures compare JSON only, so every run is stderr-quiet.
os.environ.setdefault("JWT_SECRET_KEY", "parity-golden-test-only-not-for-production")
logging.disable(logging.CRITICAL)
OUT = Path(__file__).with_name("exec_helpers.json")

from app.trading_engine import buy_executor as BE  # noqa: E402
from app.trading_engine import execution_mode as EM  # noqa: E402
from app.trading_engine import order_submit as OS  # noqa: E402
from app.trading_engine import position_manager as PM  # noqa: E402
from app.trading_engine import position_quote as PQ  # noqa: E402
from app.trading_engine import sell_bookkeeping as SB  # noqa: E402
from app.trading_engine import sell_executor as SE  # noqa: E402
from app.services.pnl_service import calculate_realized_spot_profit  # noqa: E402

# build_pending_order stamps created_at=utcnow(); pin it so the golden is
# deterministic and the Rust port can take the timestamp as injected data.
FIXED_NOW = datetime(2026, 10, 13, 12, 34, 56, 789012, tzinfo=timezone.utc)


def _fixed_now():
    return FIXED_NOW


OS.utcnow = _fixed_now

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def enc(v):
    """JSON-safe value: non-finite floats become their Python repr string and
    datetimes their ISO form."""
    if isinstance(v, bool):
        return v
    if isinstance(v, float) and not math.isfinite(v):
        return repr(v)
    if isinstance(v, datetime):
        return v.isoformat()
    return v


# ---------------------------------------------------------------------------
# sell_executor.clamp_sell_base_amount / sell_fill_is_complete
# ---------------------------------------------------------------------------

def run_clamp(recorded, available, precision):
    case = {"recorded": enc(recorded), "available": enc(available), "precision": precision}
    try:
        base, clamped = SE.clamp_sell_base_amount(recorded, available, precision)
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
        return case
    case["expected"] = {"base_amount": enc(base), "clamped": clamped}
    return case


def run_fill(reconciled, actual_base_sold, quote_received, requested_base):
    case = {
        "reconciled": reconciled,
        "actual_base_sold": enc(actual_base_sold),
        "quote_received": enc(quote_received),
        "requested_base": enc(requested_base),
    }
    try:
        case["expected"] = SE.sell_fill_is_complete(
            reconciled, actual_base_sold, quote_received, requested_base,
        )
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


# ---------------------------------------------------------------------------
# buy_executor identity gate
# ---------------------------------------------------------------------------

def _bot_ident(obj):
    """A `Bot` as data: `getattr(bot, "account_id", None)` / `bot.id`."""
    return SimpleNamespace(account_id=obj.get("account_id"), id=obj.get("bot_id"))


def _pos_ident(obj):
    """A `Position` as data: `position.account_id` / `position.bot_id`."""
    return SimpleNamespace(account_id=obj.get("account_id"), bot_id=obj.get("bot_id"))


def run_stable_account(bot, position):
    case = {"bot": bot, "position": position}
    try:
        case["expected"] = BE._validate_stable_order_account(
            _bot_ident(bot), _pos_ident(position),
        )
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


def _entry_auth(value):
    if value is None:
        return None
    if "stable_order_identity" in value:
        return SimpleNamespace(stable_order_identity=value["stable_order_identity"])
    return SimpleNamespace()  # attribute absent -> AttributeError


def run_buy_identity(bot, position, client_order_id, entry_authorization):
    case = {
        "bot": bot,
        "position": position,
        "client_order_id": client_order_id,
        "entry_authorization": entry_authorization,
    }
    try:
        case["expected"] = BE._resolve_buy_order_identity(
            _bot_ident(bot), _pos_ident(position), client_order_id,
            _entry_auth(entry_authorization),
        )
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


# ---------------------------------------------------------------------------
# order_submit
# ---------------------------------------------------------------------------

def run_propguard(response):
    case = {"response": response}
    try:
        case["expected"] = OS.propguard_block_reason(response)
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


def run_extract(response):
    case = {"response": response}
    try:
        case["expected"] = OS.extract_order_id(response)
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


PENDING_FIELDS = (
    "position_id", "bot_id", "order_id", "product_id", "side", "order_type",
    "limit_price", "quote_amount", "base_amount", "trade_type", "status",
    "created_at", "is_post_only",
)


def run_pending(order_id, product_id, side, limit_price, quote_amount,
                base_amount, trade_type, is_post_only, position_id, bot_id):
    case = {
        "position_id": position_id, "bot_id": bot_id, "order_id": order_id,
        "product_id": product_id, "side": side, "limit_price": enc(limit_price),
        "quote_amount": enc(quote_amount), "base_amount": enc(base_amount),
        "trade_type": trade_type, "is_post_only": is_post_only,
        "now_iso": FIXED_NOW.isoformat(),
    }
    try:
        row = OS.build_pending_order(
            position=SimpleNamespace(id=position_id), bot=SimpleNamespace(id=bot_id),
            order_id=order_id, product_id=product_id, side=side,
            limit_price=limit_price, quote_amount=quote_amount,
            base_amount=base_amount, trade_type=trade_type, is_post_only=is_post_only,
        )
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
        return case
    case["expected"] = {f: enc(getattr(row, f, None)) for f in PENDING_FIELDS}
    return case


# ---------------------------------------------------------------------------
# execution_mode
# ---------------------------------------------------------------------------

def run_live_spread(strategy_type, config):
    case = {"strategy_type": strategy_type, "config": config}
    try:
        case["expected"] = EM.strategy_needs_live_spread(strategy_type, config)
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


def run_resolve_exec(execution_override, config, leg):
    case = {"execution_override": execution_override, "config": config, "leg": leg}
    try:
        case["expected"] = EM.resolve_execution_type(
            SimpleNamespace(execution_override=execution_override), config, leg,
        )
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


def run_passive(side, ticker):
    case = {"side": side, "ticker": ticker}
    try:
        case["expected"] = enc(EM.passive_limit_price(side, ticker))
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


def run_mid(ticker):
    case = {"ticker": ticker}
    try:
        case["expected"] = enc(EM.mid_price(ticker))
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


def run_spread(ticker):
    case = {"ticker": ticker}
    try:
        case["expected"] = enc(EM.ticker_spread_pct(ticker))
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


# ---------------------------------------------------------------------------
# position_state: SO exhaustion / cooldown / close totals / deployed quote
# ---------------------------------------------------------------------------

def _pos(direction=None, trades=None, has_trades=True):
    kw = {}
    if direction is not None:
        kw["direction"] = direction
    if has_trades:
        kw["trades"] = [
            SimpleNamespace(side=t["side"], dca_levels=t.get("dca_levels"))
            if "dca_levels" in t else SimpleNamespace(side=t["side"])
            for t in (trades or [])
        ]
    return SimpleNamespace(**kw)


def run_so_exhausted(positions, max_safety_orders):
    case = {"positions": positions, "max_safety_orders": max_safety_orders}
    objs = [
        _pos(direction=p.get("direction"), trades=p.get("trades"),
             has_trades=p.get("has_trades", True))
        for p in positions
    ]
    try:
        case["expected"] = PM.all_positions_exhausted_safety_orders(objs, max_safety_orders)
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


class _StubScalars:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _StubSession:
    """The DB boundary of get_deal_cooldown_remaining, stubbed to the row the
    query would return, so its pure time math is exercised authoritatively."""

    def __init__(self, closed_at):
        self._closed_at = closed_at

    async def execute(self, _query):
        return _StubScalars(self._closed_at)


BOT = SimpleNamespace(id=7, account_id=7)


def run_cooldown(cooldown_seconds, closed_at_micros):
    checked_at = T0
    closed_at = (
        None if closed_at_micros is None else T0 + timedelta(microseconds=closed_at_micros)
    )
    case = {
        "cooldown_seconds": enc(cooldown_seconds),
        "checked_at_micros": int(checked_at.timestamp() * 1_000_000),
        "closed_at_micros": (
            None if closed_at is None else int(closed_at.timestamp() * 1_000_000)
        ),
    }
    try:
        value = asyncio.run(PM.get_deal_cooldown_remaining(
            _StubSession(closed_at), BOT, "X-USD", cooldown_seconds, now=checked_at,
        ))
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
        return case
    case["expected"] = enc(value)
    return case


def run_close_totals(position, quote_received, profit_quote, profit_percentage=None):
    case = {
        "position": position, "quote_received": enc(quote_received),
        "profit_quote": enc(profit_quote),
    }
    if profit_percentage is not None:
        case["profit_percentage"] = enc(profit_percentage)
    pos = SimpleNamespace(
        total_quote_received=position["total_quote_received"],
        profit_quote=position["profit_quote"],
        exit_fees_quote=position["exit_fees_quote"],
    )
    returned = SB._accumulate_close_totals(
        pos, quote_received, profit_quote, profit_percentage=profit_percentage,
    )
    case["expected"] = {
        "total_quote_received": enc(pos.total_quote_received),
        "profit_quote": enc(pos.profit_quote),
        "profit_percentage": enc(pos.profit_percentage),
        "returned_total_profit": enc(returned),
    }
    return case


def run_deployed(position):
    case = {"position": position}
    pos = SimpleNamespace(**{k: v for k, v in position.items() if k != "direction"})
    if "direction" in position:
        pos.direction = position["direction"]
    try:
        case["expected"] = enc(PQ.deployed_quote(pos))
    except Exception as exc:  # noqa: BLE001
        case["error"] = type(exc).__name__
    return case


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------

VALID_BOT = {"account_id": 5, "bot_id": 9}
VALID_POS = {"account_id": 5, "bot_id": 9}


def build():  # noqa: C901 - one long fixture builder
    clamp, fill, stable, identity, propguard, extract, pending = [], [], [], [], [], [], []
    live_spread, resolve_exec, passive, mid, spread = [], [], [], [], []
    exhausted, cooldown, close_totals, deployed = [], [], [], []

    # ---- clamp_sell_base_amount -------------------------------------------
    clamp.append(run_clamp(1.5, 1.5, 8))          # exactly at the balance
    clamp.append(run_clamp(1.5, 1.49999999, 8))   # one precision increment over
    clamp.append(run_clamp(1.00000001, 1.0, 8))
    clamp.append(run_clamp(1.0, 2.0, 8))          # wallet long -> full recorded
    clamp.append(run_clamp(1.0, 0.0, 8))
    clamp.append(run_clamp(0.0, 0.0, 8))
    clamp.append(run_clamp(0.0, 5.0, 8))
    clamp.append(run_clamp(-1.0, -2.0, 4))        # both negative
    clamp.append(run_clamp(-1.0, 5.0, 4))         # recorded negative, wallet long
    clamp.append(run_clamp(5.7, 5.7, 0))          # precision 0
    clamp.append(run_clamp(0.32099999999999995, 0.32099999999999995, 2))
    clamp.append(run_clamp(1.0, 0.0004, 2))       # haircut floors to zero
    clamp.append(run_clamp(123.456789, 100.0, 6))
    clamp.append(run_clamp(0.00000049, 0.00000049, 8))
    clamp.append(run_clamp(float("nan"), 1.0, 8))   # ValueError (math.floor)
    clamp.append(run_clamp(1.0, float("nan"), 8))
    clamp.append(run_clamp(float("inf"), float("inf"), 8))  # OverflowError
    clamp.append(run_clamp(float("inf"), 1.0, 8))

    # ---- sell_fill_is_complete --------------------------------------------
    fill.append(run_fill(False, 1.0, 1.0, 1.0))     # unreconciled
    fill.append(run_fill(True, 1.0, 1.0, 1.0))
    fill.append(run_fill(True, 0.0, 1.0, 1.0))      # zero base
    fill.append(run_fill(True, 1.0, 0.0, 1.0))      # zero quote
    fill.append(run_fill(True, 1.0, 1.0, 0.0))      # nothing requested
    fill.append(run_fill(True, 1.0, 1.0, -1.0))
    fill.append(run_fill(True, 100.0, 1.0, 100.0))  # exact full fill
    fill.append(run_fill(True, 99.0, 1.0, 100.0))   # exactly at 0.99 tolerance
    fill.append(run_fill(True, 98.999999999, 1.0, 100.0))  # just below
    fill.append(run_fill(True, 101.0, 1.0, 100.0))  # over-filled
    fill.append(run_fill(True, 0.32, 1.0, 0.321))   # NMR #1182 crumb shape
    fill.append(run_fill(True, 0.321, 1.0, 0.321))
    fill.append(run_fill(True, 0.0099, 1.0, 0.01))
    fill.append(run_fill(True, 1e-8, 1e-8, 1e-8))
    fill.append(run_fill(True, float("nan"), 1.0, 1.0))   # NaN actual never passes >=
    fill.append(run_fill(True, 1.0, 1.0, float("nan")))   # NaN requested never passes
    fill.append(run_fill(True, 1.0, float("nan"), 1.0))   # NaN quote slips past `<= 0`
    fill.append(run_fill(True, float("inf"), 1.0, 1.0))
    fill.append(run_fill(True, 1.0, float("inf"), 1.0))

    # ---- _validate_stable_order_account -----------------------------------
    stable.append(run_stable_account(VALID_BOT, VALID_POS))
    stable.append(run_stable_account({"account_id": 1, "bot_id": 1},
                                     {"account_id": 1, "bot_id": 1}))
    stable.append(run_stable_account({"account_id": None, "bot_id": 9}, VALID_POS))
    stable.append(run_stable_account({"account_id": 0, "bot_id": 9}, {"account_id": 0, "bot_id": 9}))
    stable.append(run_stable_account({"account_id": -3, "bot_id": 9}, {"account_id": -3, "bot_id": 9}))
    stable.append(run_stable_account({"account_id": True, "bot_id": 9}, {"account_id": True, "bot_id": 9}))
    stable.append(run_stable_account({"account_id": False, "bot_id": 9}, {"account_id": False, "bot_id": 9}))
    stable.append(run_stable_account({"account_id": 5.0, "bot_id": 9}, {"account_id": 5.0, "bot_id": 9}))
    stable.append(run_stable_account({"account_id": "5", "bot_id": 9}, {"account_id": "5", "bot_id": 9}))
    stable.append(run_stable_account(VALID_BOT, {"account_id": 6, "bot_id": 9}))   # account mismatch
    stable.append(run_stable_account({"account_id": 5, "bot_id": 9}, {"account_id": 5.0, "bot_id": 9}))
    stable.append(run_stable_account({"account_id": 1, "bot_id": 1}, {"account_id": True, "bot_id": 1}))
    stable.append(run_stable_account({"account_id": 5, "bot_id": 9}, {"account_id": 5, "bot_id": 10}))
    stable.append(run_stable_account({"account_id": 5, "bot_id": None}, {"account_id": 5, "bot_id": None}))
    stable.append(run_stable_account({"account_id": 5, "bot_id": True}, {"account_id": 5, "bot_id": True}))
    stable.append(run_stable_account({"account_id": 5, "bot_id": 9}, {"account_id": 5, "bot_id": "9"}))

    # ---- _resolve_buy_order_identity --------------------------------------
    identity.append(run_buy_identity(VALID_BOT, VALID_POS, None, None))
    identity.append(run_buy_identity(VALID_BOT, VALID_POS, "cid-1", None))
    identity.append(run_buy_identity({"account_id": 5, "bot_id": 9},
                                     {"account_id": 6, "bot_id": 9}, "cid-1", None))
    identity.append(run_buy_identity(VALID_BOT, VALID_POS, "", None))
    identity.append(run_buy_identity(VALID_BOT, VALID_POS, None,
                                     {"stable_order_identity": "auth-9"}))
    identity.append(run_buy_identity(VALID_BOT, VALID_POS, None,
                                     {"stable_order_identity": None}))
    identity.append(run_buy_identity({"account_id": 5, "bot_id": 9},
                                     {"account_id": 5, "bot_id": 9}, None,
                                     {"stable_order_identity": "auth-9"}))
    identity.append(run_buy_identity(VALID_BOT, VALID_POS, "cid-1",
                                     {"stable_order_identity": "auth-9"}))
    identity.append(run_buy_identity(VALID_BOT, VALID_POS, "",
                                     {"stable_order_identity": "auth-9"}))
    identity.append(run_buy_identity({"account_id": None, "bot_id": 9},
                                     {"account_id": None, "bot_id": 9}, None,
                                     {"stable_order_identity": "auth-9"}))
    identity.append(run_buy_identity(VALID_BOT, VALID_POS, None, {}))

    # ---- propguard_block_reason -------------------------------------------
    propguard.append(run_propguard({}))
    propguard.append(run_propguard({"blocked_by": None}))
    propguard.append(run_propguard({"blocked_by": "riskguard"}))
    propguard.append(run_propguard({"blocked_by": True}))
    propguard.append(run_propguard({"blocked_by": "propguard"}))
    propguard.append(run_propguard({"blocked_by": "propguard", "error": "Daily loss cap hit"}))
    propguard.append(run_propguard({"blocked_by": "propguard", "error": None}))
    propguard.append(run_propguard({"blocked_by": "propguard", "error": 5}))
    propguard.append(run_propguard({"blocked_by": "propguard", "error": 1.5}))
    propguard.append(run_propguard({"blocked_by": "propguard", "error": 0}))
    propguard.append(run_propguard({"blocked_by": "propguard", "error": True}))
    propguard.append(run_propguard({"blocked_by": "propguard", "error": False}))
    propguard.append(run_propguard({"blocked_by": "propguard", "error": ""}))
    propguard.append(run_propguard({"blocked_by": "propguard", "error": 0.001}))

    # ---- extract_order_id -------------------------------------------------
    extract.append(run_extract({}))
    extract.append(run_extract({"order_id": "top-1"}))
    extract.append(run_extract({"order_id": ""}))
    extract.append(run_extract({"success_response": {"order_id": "nest-1"}}))
    extract.append(run_extract({"success_response": {"order_id": ""}, "order_id": "top-2"}))
    extract.append(run_extract({"success_response": {"order_id": None}, "order_id": "top-3"}))
    extract.append(run_extract({"success_response": {"order_id": None}, "order_id": None}))
    extract.append(run_extract({"success_response": None, "order_id": "top-4"}))
    extract.append(run_extract({"success_response": {}, "order_id": "top-5"}))
    extract.append(run_extract({"success_response": "nope", "order_id": "top-6"}))
    extract.append(run_extract({"success_response": ["x"], "order_id": "top-7"}))
    extract.append(run_extract({"success_response": {"order_id": 123}}))
    extract.append(run_extract({"success_response": {"order_id": 0}, "order_id": "top-8"}))
    extract.append(run_extract({"success_response": {"order_id": "0"}}))
    extract.append(run_extract({"success_response": {"order_id": True}}))
    extract.append(run_extract({"success_response": {"order_id": False}, "order_id": "top-9"}))
    extract.append(run_extract({"success_response": {"order_id": "n"}, "order_id": "top-10"}))
    extract.append(run_extract(["not", "a", "dict"]))
    extract.append(run_extract("a string"))
    extract.append(run_extract(None))
    extract.append(run_extract(7))

    # ---- build_pending_order ----------------------------------------------
    pending.append(run_pending("oid-1", "ETH-USD", "BUY", 2500.0, 100.0,
                               0.04, "initial", False, 11, 22))
    pending.append(run_pending("oid-2", "BTC-USD", "BUY", 50000.0, 250.0,
                               0.005, "safety_order_1", True, 11, 22))
    pending.append(run_pending("oid-3", "ETH-BTC", "SELL", 0.05123, 0.5,
                               9.7599, "sell", False, None, None))
    pending.append(run_pending("", "X-USD", "BUY", 1.0, 0.0, 0.0, "dca", False, 1, 2))

    # ---- strategy_needs_live_spread ---------------------------------------
    live_spread.append(run_live_spread("market_making", None))
    live_spread.append(run_live_spread("spatial_arbitrage", {}))
    live_spread.append(run_live_spread("Market_Making", None))   # case-sensitive
    live_spread.append(run_live_spread(None, None))
    live_spread.append(run_live_spread("macd", {}))
    live_spread.append(run_live_spread("x", None))
    live_spread.append(run_live_spread("x", {"spread_pct": 0}))
    live_spread.append(run_live_spread("x", {"spread_pct": None}))
    live_spread.append(run_live_spread("x", {"a": {"type": "spread_pct"}}))
    live_spread.append(run_live_spread("x", {"a": {"type": "other"}}))
    live_spread.append(run_live_spread("x", {"a": [{"b": {"spread_pct": 1}}]}))
    live_spread.append(run_live_spread("x", {"a": [1, 2, "spread_pct"]}))
    live_spread.append(run_live_spread("x", {"a": [[{"type": "spread_pct"}]]}))
    live_spread.append(run_live_spread("x", {"conditions": [{"indicator": "spread_pct"}]}))
    live_spread.append(run_live_spread("x", {"a": {"b": {"c": {"type": "spread_pct"}}}}))

    # ---- resolve_execution_type -------------------------------------------
    resolve_exec.append(run_resolve_exec("market", None, "take_profit_order_type"))
    resolve_exec.append(run_resolve_exec("post_only_limit", None, "base_execution_type"))
    resolve_exec.append(run_resolve_exec("limit", {"take_profit_order_type": "limit"},
                                         "take_profit_order_type"))
    resolve_exec.append(run_resolve_exec(None, {"take_profit_order_type": "limit"},
                                         "take_profit_order_type"))
    resolve_exec.append(run_resolve_exec("junk", {"base_execution_type": "limit"},
                                         "base_execution_type"))
    resolve_exec.append(run_resolve_exec(None, None, "dca_execution_type"))
    resolve_exec.append(run_resolve_exec(None, {}, "dca_execution_type"))
    resolve_exec.append(run_resolve_exec(None, {"dca_execution_type": None}, "dca_execution_type"))
    resolve_exec.append(run_resolve_exec(None, {"dca_execution_type": 5}, "dca_execution_type"))
    resolve_exec.append(run_resolve_exec("post_only_limit",
                                         {"base_execution_type": "market"}, "base_execution_type"))
    resolve_exec.append(run_resolve_exec(True, {"base_execution_type": "limit"},
                                         "base_execution_type"))

    # ---- passive_limit_price ----------------------------------------------
    passive.append(run_passive("BUY", {"best_bid": 100.5, "best_ask": 101.0}))
    passive.append(run_passive("buy", {"best_bid": 100.5, "best_ask": 101.0}))
    passive.append(run_passive("Buy", {"best_bid": 100.5, "best_ask": 101.0}))
    passive.append(run_passive("SELL", {"best_bid": 100.5, "best_ask": 101.0}))
    passive.append(run_passive("sell", {"best_bid": 100.5, "best_ask": 101.0}))
    passive.append(run_passive("BUY", {"bid": 99.25}))          # falls back to `bid`
    passive.append(run_passive("SELL", {"ask": 101.75}))        # falls back to `ask`
    passive.append(run_passive("BUY", {"best_bid": None, "bid": 99.25}))
    passive.append(run_passive("BUY", {"best_bid": 0, "bid": 0}))
    passive.append(run_passive("BUY", {}))
    passive.append(run_passive("BUY", None))
    passive.append(run_passive("SELL", {}))
    passive.append(run_passive("SELL", None))
    passive.append(run_passive("BUY", {"best_ask": 5}))         # wrong side only
    passive.append(run_passive("SELL", {"best_bid": 5}))
    passive.append(run_passive("SELL", {"ask": -3}))
    passive.append(run_passive("SELL", {"ask": 0.0, "best_ask": 0.0}))
    passive.append(run_passive("BUY", {"best_bid": "nan"}))
    passive.append(run_passive("BUY", {"best_bid": "inf"}))
    passive.append(run_passive("SELL", {"ask": "12.5"}))
    passive.append(run_passive("BUY", {"best_bid": "abc"}))

    # ---- mid_price --------------------------------------------------------
    mid.append(run_mid({"best_bid": 100.0, "best_ask": 102.0}))
    mid.append(run_mid({"best_bid": 1, "best_ask": 3}))
    mid.append(run_mid({"best_bid": 0, "best_ask": 0}))
    mid.append(run_mid({"best_bid": -1, "best_ask": 2}))
    mid.append(run_mid({"best_bid": 2, "best_ask": 0}))
    mid.append(run_mid({"bid": 10, "ask": 20}))
    mid.append(run_mid({"best_bid": None, "bid": 10, "best_ask": None, "ask": 20}))
    mid.append(run_mid({}))
    mid.append(run_mid({"best_bid": "nan", "best_ask": 2}))
    mid.append(run_mid({"best_bid": "inf", "best_ask": "inf"}))
    mid.append(run_mid({"best_bid": "10.5", "best_ask": "11.5"}))
    mid.append(run_mid({"best_bid": "abc", "best_ask": 2}))

    # ---- ticker_spread_pct ------------------------------------------------
    spread.append(run_spread({"best_bid": 100.0, "best_ask": 101.0}))
    spread.append(run_spread({"best_bid": 101.0, "best_ask": 100.0}))
    spread.append(run_spread({"best_bid": 1, "best_ask": 1}))
    spread.append(run_spread({"best_bid": 0, "best_ask": 101}))
    spread.append(run_spread({"best_bid": 1, "best_ask": 0}))
    spread.append(run_spread({"best_bid": -1, "best_ask": 2}))
    spread.append(run_spread({"bid": 100.0, "ask": 101.0}))
    spread.append(run_spread({"best_bid": None, "bid": 100.0, "best_ask": None, "ask": 102.0}))
    spread.append(run_spread({}))
    spread.append(run_spread({"best_bid": "nan", "best_ask": 2}))
    spread.append(run_spread({"best_bid": 1, "best_ask": "inf"}))
    spread.append(run_spread({"best_bid": "abc", "best_ask": 2}))
    spread.append(run_spread({"best_bid": 0.00000001, "best_ask": 0.00000002}))

    # ---- all_positions_exhausted_safety_orders ----------------------------
    exhausted.append(run_so_exhausted([], 3))
    exhausted.append(run_so_exhausted([], 0))
    exhausted.append(run_so_exhausted([{"trades": []}], 1))
    exhausted.append(run_so_exhausted([{"trades": []}], 0))
    exhausted.append(run_so_exhausted(
        [{"trades": [{"side": "buy"}, {"side": "buy"}]}], 1))
    exhausted.append(run_so_exhausted(
        [{"trades": [{"side": "buy"}]}], 1))
    exhausted.append(run_so_exhausted(
        [{"trades": [{"side": "buy"}, {"side": "buy"}]}], 2))
    # cascade: one trade deploying 3 levels counts as 3
    exhausted.append(run_so_exhausted(
        [{"trades": [{"side": "buy"}, {"side": "buy", "dca_levels": 3}]}], 3))
    exhausted.append(run_so_exhausted(
        [{"trades": [{"side": "buy"}, {"side": "buy", "dca_levels": 3}]}], 4))
    # dca_levels=0 is falsy -> counts as one level
    exhausted.append(run_so_exhausted(
        [{"trades": [{"side": "buy"}, {"side": "buy", "dca_levels": 0}]}], 1))
    # short: entry trades are sells; the closing buys are excluded
    exhausted.append(run_so_exhausted(
        [{"direction": "short", "trades": [
            {"side": "sell"}, {"side": "sell"}, {"side": "buy"}]}], 1))
    exhausted.append(run_so_exhausted(
        [{"direction": "short", "trades": [{"side": "buy"}]}], 1))
    exhausted.append(run_so_exhausted(
        [{"direction": "SHORT", "trades": [{"side": "sell"}]}], 1))
    # every position must be exhausted, not just one
    exhausted.append(run_so_exhausted([
        {"trades": [{"side": "buy"}, {"side": "buy"}]},
        {"trades": [{"side": "buy"}]},
    ], 1))
    exhausted.append(run_so_exhausted([
        {"trades": [{"side": "buy"}, {"side": "buy"}]},
        {"trades": [{"side": "buy"}, {"side": "buy"}]},
    ], 1))
    exhausted.append(run_so_exhausted([{"has_trades": False}], 1))
    exhausted.append(run_so_exhausted(
        [{"trades": [{"side": "buy"}, {"side": "buy", "dca_levels": "abc"}]}], 1))

    # ---- get_deal_cooldown_remaining --------------------------------------
    cooldown.append(run_cooldown(0, 0))
    cooldown.append(run_cooldown(-5, 0))
    cooldown.append(run_cooldown(60, None))
    cooldown.append(run_cooldown(60, 30_000_000))
    cooldown.append(run_cooldown(60, 60_000_000))       # exactly elapsed
    cooldown.append(run_cooldown(60, 61_000_000))
    cooldown.append(run_cooldown(60, 59_999_999))
    cooldown.append(run_cooldown(60, 1))
    cooldown.append(run_cooldown(3600, 3_599_000_000))
    cooldown.append(run_cooldown(0.5, 250_000))
    cooldown.append(run_cooldown(60.000001, 1))
    cooldown.append(run_cooldown(float("nan"), 0))
    cooldown.append(run_cooldown(float("inf"), 0))

    # ---- _accumulate_close_totals -----------------------------------------
    def prev(a=None, b=None, c=None):
        return {"total_quote_received": a, "profit_quote": b, "exit_fees_quote": c}

    close_totals.append(run_close_totals(prev(), 110.0, 10.0))
    close_totals.append(run_close_totals(prev(100.0, 5.0, 1.0), 20.0, 2.0))
    close_totals.append(run_close_totals(prev(0.0, 0.0, 0.0), 50.0, 25.0))
    close_totals.append(run_close_totals(prev(-0.0, -0.0, -0.0), 50.0, 25.0))
    close_totals.append(run_close_totals(prev(None, None, 3.0), 50.0, 25.0))
    close_totals.append(run_close_totals(prev(10.0, -5.0, 0.0), 10.0, -5.0))
    close_totals.append(run_close_totals(prev(200.0, 50.0, 150.0), 0.0, 0.0))  # pct 0
    close_totals.append(run_close_totals(prev(200.0, 50.0, 100.0), 0.0, 0.0))  # cost 50
    close_totals.append(run_close_totals(prev(200.0, 50.0, 300.0), 0.0, 0.0))  # cost < 0
    close_totals.append(run_close_totals(prev(200.0, 49.999, 149.999), 0.0, 0.0))
    close_totals.append(run_close_totals(prev(1e12, 1e11, 1.0), 1e5, 1e4))
    close_totals.append(run_close_totals(prev(0.02, 0.01, 0.005), 0.01, 0.005))
    close_totals.append(run_close_totals(prev(0.0, 0.0, 1.0), 0.5, 0.25))

    # ---- canonical lifetime close percentage (T-canonical-pnl-both-backends)
    # No-prior plain full closes carry the step percentage the sell path
    # already computed; the reconstructed basis cancels at these magnitudes.
    for spent, received in ((1.0, 1e22), (3.0, 1e16)):
        step_profit, step_pct = calculate_realized_spot_profit(spent, received, 0.0, 0.01)
        close_totals.append(run_close_totals(
            prev(0.0, 0.0, 0.01), received, step_profit, profit_percentage=step_pct,
        ))
    # Non-finite step percentages fall back to the reconstruction.
    for bad_pct in (float("nan"), float("inf"), float("-inf")):
        close_totals.append(run_close_totals(
            prev(0.0, 0.0, 1.0), 50.0, 25.0, profit_percentage=bad_pct,
        ))
    # A close with prior steps ignores the step percentage (lifetime rules).
    _prior_profit, prior_step_pct = calculate_realized_spot_profit(100.0, 115.0, 3.0, 0.5)
    close_totals.append(run_close_totals(
        prev(110.0, 6.5, 1.0), 115.0, 11.5, profit_percentage=prior_step_pct,
    ))

    # ---- deployed_quote ---------------------------------------------------
    deployed.append(run_deployed({"direction": "long", "total_quote_spent": 100.0}))
    deployed.append(run_deployed({"total_quote_spent": 100.0}))          # default long
    deployed.append(run_deployed({"direction": "short", "total_quote_spent": 100.0,
                                  "short_total_sold_quote": 42.0}))
    deployed.append(run_deployed({"direction": "short"}))
    deployed.append(run_deployed({"direction": "short", "short_total_sold_quote": None}))
    deployed.append(run_deployed({"direction": "SHORT", "short_total_sold_quote": 7.0}))
    deployed.append(run_deployed({"direction": None, "total_quote_spent": 3.0}))
    deployed.append(run_deployed({"direction": "long"}))
    deployed.append(run_deployed({"direction": "long", "total_quote_spent": 5}))
    deployed.append(run_deployed({"direction": "long", "total_quote_spent": 0.0}))
    deployed.append(run_deployed({"direction": "short", "short_total_sold_quote": 0.0}))
    deployed.append(run_deployed({"direction": "long", "total_quote_spent": -4.5}))
    deployed.append(run_deployed({"direction": "long", "total_quote_spent": -0.0}))
    deployed.append(run_deployed({"direction": "short", "short_total_sold_quote": -0.0}))

    # ---- seeded random coverage -------------------------------------------
    rng = random.Random(20261013)
    for _ in range(40):
        recorded = rng.choice([0.0, 0.5, 1.0, 12.3456789, 1e-6])
        available = recorded * rng.uniform(0.0, 1.5)
        precision = rng.choice([0, 1, 2, 4, 6, 8])
        clamp.append(run_clamp(recorded, available, precision))

        requested = rng.choice([0.0, 0.5, 1.0, 100.0])
        actual = requested * rng.uniform(0.9, 1.05) if requested else rng.uniform(0, 1)
        fill.append(run_fill(rng.random() < 0.8, actual, rng.uniform(0, 2), requested))

        acct = rng.randint(1, 4)
        stable.append(run_stable_account(
            {"account_id": acct, "bot_id": acct},
            {"account_id": acct, "bot_id": rng.randint(1, 4)}))

        bid = rng.choice([None, 0, 1.0, 100.5, "nan", -2.0])
        ask = rng.choice([None, 0, 1.0, 101.5, "inf", -3.0])
        ticker = {"best_bid": bid, "best_ask": ask} if rng.random() < 0.5 else \
            {"bid": bid, "ask": ask}
        passive.append(run_passive(rng.choice(["BUY", "SELL", "buy", "sell"]), ticker))
        mid.append(run_mid(ticker))
        spread.append(run_spread(ticker))

        cooldown.append(run_cooldown(
            rng.choice([0.0, 1.0, 60.0, 3600.0]),
            rng.choice([None, 0, 1, 500_000, 30_000_000, 60_000_000, 90_000_000]),
        ))

        n_trades = rng.randint(0, 4)
        trades = [{"side": rng.choice(["buy", "sell"]),
                   "dca_levels": rng.choice([None, 1, 2, 3])} for _ in range(n_trades)]
        exhausted.append(run_so_exhausted(
            [{"direction": rng.choice(["long", "short"]), "trades": trades}],
            rng.randint(0, 3)))

        deployed.append(run_deployed({
            "direction": rng.choice(["long", "short"]),
            "total_quote_spent": rng.uniform(0, 500),
            "short_total_sold_quote": rng.uniform(0, 500),
        }))

        close_totals.append(run_close_totals(
            prev(rng.choice([None, 0.0, 100.0]), rng.choice([None, 0.0, 5.0]),
                 rng.choice([None, 0.0, 1.0])),
            rng.uniform(0, 200), rng.uniform(-10, 10)))

    return {
        "clamp_sell": clamp,
        "fill_complete": fill,
        "stable_account": stable,
        "buy_identity": identity,
        "propguard": propguard,
        "extract_order_id": extract,
        "pending_order": pending,
        "live_spread": live_spread,
        "resolve_execution": resolve_exec,
        "passive_limit": passive,
        "mid_price": mid,
        "spread_pct": spread,
        "so_exhausted": exhausted,
        "cooldown": cooldown,
        "close_totals": close_totals,
        "deployed_quote": deployed,
    }


def main():
    groups = build()
    OUT.write_text(json.dumps(groups, sort_keys=True, indent=1) + "\n")
    total = sum(len(v) for v in groups.values())
    print(f"wrote {total} cases to {OUT.relative_to(ROOT)}")
    for name, cases in sorted(groups.items()):
        errors = sum(1 for c in cases if "error" in c)
        print(f"  {name}: {len(cases)} ({errors} error-path)")


if __name__ == "__main__":
    main()
