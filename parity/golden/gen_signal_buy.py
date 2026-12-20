"""Golden fixture for the signal-processor BUY decision PURE logic, generated
from the authoritative Python implementation (CLAUDE.md rule 13 — Python is
authoritative, the Rust port must match exactly, not approximately):

  app/trading_engine/signal_processor/buy_decision.py ::
      _decide_buy (new-position branch), _run_new_position_preflight
      (stable-pair skip, ceiling admission, slot claim), _evaluate_blacklist_category,
      _apply_quote_amount_override, _decide_buy_bot_stopped, and the inline
      reasons/predicates of _prevalidate_buy_order / _verify_buy_balance_toctou /
      _dispatch_buy_order / _log_budget_blocker_if_applicable
  app/trading_engine/signal_processor/buy_ceiling_reservation.py ::
      _CeilingReservation, _bot_ceiling_reservations, _release_ceiling_reservation
  app/trading_engine/signal_processor/_shared.py :: _calculate_budget (pure core)
  app/trading_engine/soft_ceiling_config.py ::
      is_soft_ceiling_enabled, get_configured_max_concurrent_deals,
      largest_quote_minimum, soft_ceiling_max, and _shared.calculate_soft_ceiling
  app/trading_engine/position_quote.py :: deployed_quote
  app/trading_engine/position_manager.py :: compute_grace_expanded_budget
  app/services/monitors/delisted_pair_monitor.py :: is_stable_pair
  app/trading_engine/cancel_safe.py :: buy_budget_exhausted

The Rust port in backend-rs/src/engine/signal/ must reproduce these outputs
bit-for-bit. Run:

  backend/venv/bin/python3 parity/golden/gen_signal_buy.py

parity/test_golden_fixtures.py fails if the committed fixture drifts from Python.

IO the Python code needs is injected here as plain inputs / stub objects, exactly
as the Rust port documents: the DB session (`get_open_positions_count`, the
blacklist query, the deployed-quote SUM, `db.commit`), the exchange
(`get_product_minimums`, `calculate_market_budget`), the trading client
(`get_quote_balance`), the collapse-risk read, the deal-cooldown read and the
speculative-bucket validation are stubbed; logging, `_record_signal` and the
order-history writes are no-ops. No production DB is touched. `utcnow()` is never
reached by the pure surface ported here.

A few small sections replicate a two/three-line inline snippet verbatim from the
source (the ceiling reason f-string, the DCA rounding tolerance, the
budget-blocker predicate, the TOCTOU comparison, the dispatch guard predicates,
`deals_for_split`) because the authoritative code has no standalone function for
them; every reason string they produce also appears in the end-to-end
``decide_buy`` section, which drives the real ``_decide_buy``.

Written with json sort_keys=True so the fixture is byte-identical regardless of
PYTHONHASHSEED. Order-sensitive inputs (the blacklist entry rows, the
`allowed_categories` list, the `signal_data` quoted-override) are stored as
arrays/objects whose ordering the Python code walks.

Crafted edge cases requested for this port: budget exactly exhausted, one cent
short, soft-ceiling boundary (exact floor / one cent under), reservation
contention (two claims on one bot, double release), SO grace-cap boundary
(deployed == configured, one below, one above), min-order/max-deals boundary,
missing fields; plus seeded-random sweeps of soft_ceiling_max, the quote override
and the deal-budget allocation.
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
OUT = Path(__file__).with_name("signal_buy.json")

from app.services.monitors.delisted_pair_monitor import is_stable_pair  # noqa: E402
from app.trading_engine import soft_ceiling_config as SC  # noqa: E402
from app.trading_engine.position_manager import compute_grace_expanded_budget  # noqa: E402
from app.trading_engine.position_quote import deployed_quote  # noqa: E402
from app.trading_engine.signal_processor import _shared as SH  # noqa: E402
from app.trading_engine.signal_processor import buy_ceiling_reservation as BCR  # noqa: E402
from app.trading_engine.signal_processor import buy_decision as BD  # noqa: E402
from app.trading_engine.signal_processor import buy_gate_helpers as BGH  # noqa: E402


# ---------------------------------------------------------------------------
# stub IO
# ---------------------------------------------------------------------------

class StubResult:
    def __init__(self, rows=None, scalar=None):
        self._rows = rows or []
        self._scalar = scalar

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)

    def scalar(self):
        return self._scalar

    def first(self):
        # No soft-block config row: the account simply has none configured.
        return None


class StubDB:
    """Minimal AsyncSession stand-in for the two DB reads the port needs."""

    def __init__(self, rows=None, scalar=None):
        self.rows = rows or []
        self.scalar_value = scalar
        self.commits = 0

    async def execute(self, _query):
        return StubResult(self.rows, self.scalar_value)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        pass


def _async(value):
    async def _coro(*args, **kwargs):
        return value
    return _coro


class StubExchange:
    def __init__(self, aggregate=None, minimums=None):
        self._aggregate = aggregate
        self._minimums = minimums or {}

    def is_paper_trading(self):
        # These decision vectors describe simulated fills, not real accounts.
        # Keep v3's real-account volume safeguard outside this Python/Rust
        # golden contract; its Rust parity is tracked separately.
        return True

    async def calculate_market_budget(self, quote_currency, bypass_cache=False):
        return self._aggregate

    async def get_minimums(self, product_id):
        return dict(self._minimums)


class StubStrategy:
    """``should_buy`` returns the crafted result; the calls are recorded."""

    def __init__(self, config, result=(False, 0, ""), error=None):
        self.config = config
        self._result = result
        self._error = error
        self.calls = []

    async def should_buy(self, signal_data, position, balance, **kwargs):
        self.calls.append({"balance": balance, **kwargs})
        if self._error is not None:
            raise self._error
        return self._result


class StubBot:
    def __init__(self, reserved=0.0, cfg=None, is_active=True, budget_percentage=0.0,
                 split=False, **extra):
        self.id = 1
        self.user_id = 1
        self.account_id = 1
        self.product_id = "AERO-USDC"
        self.product_ids = None
        self.is_active = is_active
        self.strategy_config = cfg
        self.budget_percentage = budget_percentage
        self.split_budget_across_pairs = split
        self.market_type = "spot"
        self.soft_ceiling_effective_max = None
        self._reserved = reserved
        for k, v in extra.items():
            setattr(self, k, v)

    def get_reserved_balance(self, aggregate_value=None):
        if self.budget_percentage > 0 and aggregate_value is not None:
            return aggregate_value * (self.budget_percentage / 100.0)
        return self._reserved


def ctx_for(bot, strategy, product_id="AERO-USDC", current_price=100.0,
            exchange=None, db=None, trading_client=None):
    return SimpleNamespace(
        db=db, exchange=exchange, trading_client=trading_client, bot=bot,
        product_id=product_id, current_price=current_price, strategy=strategy,
        entry_authorization=None, budget_note=None,
        # Mirrors TradeContext.sizing_max_deals (Step 1c): None until
        # calculate_soft_ceiling records the pre-exchange sizing max.
        sizing_max_deals=None,
    )


async def _noop(*args, **kwargs):
    return None


def _entry(side, ts, quote, levels):
    return SimpleNamespace(side=side, timestamp=ts, price=None, quote_amount=quote,
                           dca_levels=levels)


def _trade_spec(t):
    return {"side": t.side, "timestamp": t.timestamp, "quote_amount": t.quote_amount,
            "dca_levels": t.dca_levels}


# ---------------------------------------------------------------------------
# 1. stable / pegged pairs
# ---------------------------------------------------------------------------

def stable_pair_cases():
    cases = []
    products = [
        "BTC-USD", "AERO-USDC", "USDC-USD", "DAI-USDC", "USDT-USDC", "WBTC-BTC",
        "WETH-ETH", "MSOL-SOL", "ETH-BTC", "DAI-BTC", "BTCUSDT", "USD-USDC",
        "EURC-USDC", "PAX-USD", "SOL-JITOSOL",
    ]
    for pid in products:
        cases.append({"kind": "is_stable", "product_id": pid,
                      "expected": bool(is_stable_pair(pid))})
    configs = [None, {}, {"skip_stable_pairs": False}, {"skip_stable_pairs": True},
               {"skip_stable_pairs": 0}, {"skip_stable_pairs": None},
               {"skip_stable_pairs": "yes"}, {"other": 1}]
    for cfg in configs:
        # lifted from _run_new_position_preflight:
        #   skip_stable = bot.strategy_config.get("skip_stable_pairs", True) if bot.strategy_config else True
        skip = cfg.get("skip_stable_pairs", True) if cfg else True
        cases.append({"kind": "skip_stable", "config": cfg, "expected": bool(skip)})
    return cases


def ceiling_reason_cases():
    """The ceiling test + reason string, lifted from _run_new_position_preflight:
        projected_open = open_positions_count + in_flight
        if projected_open >= max_deals:
            reason = f"{ceiling_type} reached ({projected_open}/{max_deals})"
    `max_deals` is the raw calculate_soft_ceiling value, so a non-numeric one
    raises TypeError at the comparison (captured here as expected.error).
    """
    cases = []
    for open_count in (0, 1, 4, 5, 6):
        for in_flight in (0, 1, 2):
            for max_deals in (1, 5, 2.5, 0.5, 6, "5", None, True):
                for soft in (False, True):
                    projected = open_count + in_flight
                    case = {
                        "open": open_count, "in_flight": in_flight,
                        "max_deals": max_deals, "soft_ceiling": soft,
                    }
                    try:
                        blocked = projected >= max_deals
                        ceiling_type = ("Soft ceiling" if soft
                                        else "Max concurrent deals")
                        reason = (f"{ceiling_type} reached ({projected}/{max_deals})"
                                  if blocked else "")
                        case["expected"] = {"projected_open": projected,
                                            "blocked": bool(blocked), "reason": reason}
                    except TypeError:
                        case["expected"] = {"error": "TypeError"}
                    cases.append(case)
    return cases


def soft_ceiling_deals_cases():
    """The first numeric use of a raw ceiling value (the comparison):
        if projected_open >= max_deals:
    """
    cases = []
    for value in (1, 5, 0, -2, 2.5, 0.5, True, False, "5", None, 1000000000):
        case = {"value": value}
        try:
            _ = 5 >= value  # the Python comparison that coerces, or raises
            case["expected"] = {"deals": float(value)}
        except TypeError:
            case["expected"] = {"error": "TypeError"}
        cases.append(case)
    return cases


# ---------------------------------------------------------------------------
# 2. blacklist categories
# ---------------------------------------------------------------------------

def blacklist_cases():
    cases = []
    entry_sets = [
        [],
        [{"user_id": None, "reason": "[APPROVED] solid project"}],
        [{"user_id": None, "reason": "[BORDERLINE] meh"}],
        [{"user_id": None, "reason": "[QUESTIONABLE] hmm"}],
        [{"user_id": None, "reason": "[MEME] dog"}],
        [{"user_id": None, "reason": "no tag at all"}],
        [{"user_id": None, "reason": ""}],
        [{"user_id": None, "reason": None}],
        [{"user_id": 9, "reason": "[MEME] user override"},
         {"user_id": None, "reason": "[APPROVED] global"}],
        [{"user_id": None, "reason": "[APPROVED] global"},
         {"user_id": 9, "reason": "[MEME] user override"}],
        [{"user_id": None, "reason": "[MEME] [MEME] tagged twice"}],
        [{"user_id": 9, "reason": None}],
    ]
    configs = [None, {}, {"allowed_categories": ["APPROVED"]},
               {"allowed_categories": ["APPROVED", "MEME", "BORDERLINE"]},
               {"allowed_categories": []}, {"allowed_categories": "APPROVED,MEME"},
               {"allowed_categories": None}]
    for entries in entry_sets:
        for cfg in configs:
            # Stub BlacklistedCoin rows carry the columns the authoritative
            # resolver reads (6c61f78af): symbol for the per-symbol lookup,
            # exchange=None for global (applies to every exchange view), and
            # distinct ids so newest-breaks-ties is deterministic. The
            # serialized `entries` dicts below stay unchanged.
            rows = [SimpleNamespace(symbol="XYZ", exchange=None, id=i + 1,
                                    user_id=e["user_id"], reason=e["reason"])
                    for i, e in enumerate(entries)]
            db = StubDB(rows=rows)
            bot = SimpleNamespace(user_id=1, strategy_config=cfg)
            ctx = SimpleNamespace(db=db, bot=bot, product_id="XYZ-USDC")
            allowed, category, block_reason = asyncio.run(
                BD._evaluate_blacklist_category(ctx))
            selected = None
            for e in entries:
                if e["user_id"] is not None:
                    selected = e
                    break
            if selected is None and entries:
                selected = entries[0]
            cases.append({
                "base_symbol": "XYZ",
                "entries": entries,
                "config": cfg,
                "expected": {
                    "allowed": bool(allowed),
                    "category": category,
                    "block_reason": block_reason,
                    "selected_user_id": None if selected is None else selected["user_id"],
                    "selected_reason": None if selected is None else selected["reason"],
                },
            })
    return cases


# ---------------------------------------------------------------------------
# 3. soft ceiling
# ---------------------------------------------------------------------------

def soft_ceiling_enabled_cases():
    cases = []
    for column in (None, True, False, 1, 0):
        for cfg in (None, {}, {"enable_soft_ceiling": False},
                    {"enable_soft_ceiling": True}, {"enable_soft_ceiling": 0},
                    {"enable_soft_ceiling": "yes"}):
            bot = SimpleNamespace(strategy_config=cfg)
            if column is not None:
                bot.enable_soft_ceiling = column
            cases.append({
                "column": column, "config": cfg,
                "expected": bool(SC.is_soft_ceiling_enabled(bot)),
            })
    return cases


def configured_max_cases():
    cases = []
    cfgs = [
        {}, {"max_concurrent_deals": 4},
        {"max_concurrent_deals": 0, "max_concurrent_positions": 3},
        {"max_concurrent_positions": 2},
        {"max_concurrent_deals": None, "max_concurrent_positions": 7},
        {"max_concurrent_deals": 2.9}, {"max_concurrent_deals": "6"},
        {"max_concurrent_deals": True},
    ]
    for cfg in cfgs:
        try:
            cases.append({"config": cfg,
                          "expected": SC.get_configured_max_concurrent_deals(cfg)})
        except Exception as e:  # noqa: BLE001
            cases.append({"config": cfg, "error": type(e).__name__})
    return cases


def largest_quote_minimum_cases():
    cases = []
    product_sets = [
        ["AERO-USDC"], ["AERO-USDC", "BTC-USD"], ["BTC-USD", "ETH-BTC"],
        ["AAA-USD", "BBB-USD", "CCC-USDC"], [],
        ["BTC-USDT", "ETH-USDT", "SOL-USDC"],
    ]
    min_maps = [
        {"AERO-USDC": 1.0, "BTC-USD": 1.0, "ETH-BTC": 0.00005, "AAA-USD": 1.0,
         "BBB-USD": 5.0, "CCC-USDC": 2.0, "BTC-USDT": 0.5, "ETH-USDT": 0.9,
         "SOL-USDC": 3.0},
        {},
        {"AERO-USDC": None},
        {"BTC-USD": "2.5"},
    ]
    for products in product_sets:
        for mins in min_maps:
            # representative grouping (one lookup per quote, first pair wins).
            reps = []
            for pid in products:
                quote = pid.split("-")[1] if "-" in pid else "BTC"
                if all(q != quote for q, _ in reps):
                    reps.append((quote, pid))

            async def _minimums(_exchange, pid, _mins=mins):
                if pid not in _mins:
                    return {}
                return {"quote_min_size": _mins[pid]}

            with patch("app.services.order_validation.get_product_minimums", _minimums):
                largest = asyncio.run(SC.largest_quote_minimum(StubExchange(), products))
            cases.append({
                "product_ids": products, "minimums": mins,
                "expected": {"representatives": [[q, p] for q, p in reps],
                             "largest": largest},
            })
    return cases


def needs_aggregate_cases():
    """process_signal's aggregate-before-ceiling gate (lifted verbatim):
        if bot.budget_percentage > 0 and is_soft_ceiling_enabled(bot): ...
    """
    cases = []
    for budget_percentage in (-10.0, 0.0, 0.0001, 10.0, 100.0):
        for enabled in (False, True):
            expected = budget_percentage > 0 and enabled
            cases.append({"budget_percentage": budget_percentage,
                          "soft_ceiling_enabled": enabled,
                          "expected": bool(expected)})
    return cases


def soft_ceiling_max_cases(rng):
    cases = []
    for total in (0.0, 1.0, 9.99, 10.0, 10.01, 49.999, 50.0, 100.0, -5.0):
        for required in (0.0, 1.0, 2.0, 2.5, 10.0, 100.0):
            for user_max in (1, 3, 10):
                cases.append({
                    "total_budget": total, "required_per_deal": required,
                    "user_max": user_max,
                    "expected": SC.soft_ceiling_max(total, required, user_max),
                })
    for _ in range(60):
        total = round(rng.uniform(-10, 500), 6)
        required = round(rng.choice([0.0, 0.5, 1.0, rng.uniform(0.01, 50)]), 6)
        user_max = rng.randint(1, 20)
        cases.append({
            "total_budget": total, "required_per_deal": required, "user_max": user_max,
            "expected": SC.soft_ceiling_max(total, required, user_max),
        })
    return cases


def calculate_soft_ceiling_cases():
    cases = []
    setups = [
        (False, {"max_concurrent_deals": 3}, 50.0, 1.0, "keep", "disabled_raw"),
        (False, {}, 50.0, 1.0, "keep", "disabled_default"),
        (False, {"max_concurrent_deals": "5"}, 50.0, 1.0, "keep", "disabled_str"),
        (False, {"max_concurrent_deals": None}, 50.0, 1.0, "keep", "disabled_null"),
        (False, {"max_concurrent_deals": 2.5}, 50.0, 1.0, "keep", "disabled_float"),
        (False, {"max_concurrent_deals": True}, 50.0, 1.0, "keep", "disabled_bool"),
        (True, {"max_concurrent_deals": 5, "max_safety_orders": 0}, 0.0, 1.0, "keep",
         "zero_budget"),
        (True, {"max_concurrent_deals": 5, "max_safety_orders": 0}, -1.0, 1.0, "keep",
         "negative_budget"),
        (True, {"max_concurrent_deals": 5, "max_safety_orders": 5}, 10.0, 0.0, "keep",
         "unknown_min_fallback"),
        (True, {"max_concurrent_deals": 5, "max_safety_orders": 5}, 10.0, 1.0, "keep",
         "exact_floor_two"),
        (True, {"max_concurrent_deals": 5, "max_safety_orders": 5}, 9.99, 1.0, "keep",
         "one_cent_short"),
        (True, {"max_concurrent_deals": 5, "max_safety_orders": 5}, 10.01, 1.0, "keep",
         "one_cent_over"),
        (True, {"max_concurrent_deals": 2, "max_safety_orders": 5}, 100.0, 1.0, "keep",
         "clamped_to_user_max"),
        (True, {"max_concurrent_deals": 10, "max_safety_orders": 2}, 100.0, 1.0, "keep",
         "budget_caps_below_user_max"),
        (True, {"max_concurrent_deals": 10, "max_safety_orders": 5}, 100.0, 1.0,
         ("ok", 3), "dynamic_lowers"),
        (True, {"max_concurrent_deals": 10, "max_safety_orders": 5}, 100.0, 1.0,
         ("ok", 0), "dynamic_zero_floor"),
        (True, {"max_concurrent_deals": 10, "max_safety_orders": 5}, 100.0, 1.0,
         ("err", None), "dynamic_error_keeps"),
        (True, {"max_concurrent_deals": 10, "max_safety_orders": 5}, 100.0, 1.0,
         ("ok", None), "dynamic_none_keeps"),
        (True, {"max_concurrent_positions": 4, "max_safety_orders": 1}, 50.0, 2.0,
         "keep", "legacy_positions_key"),
    ]
    for enabled, cfg, total, max_min, dynamic, note in setups:
        bot = StubBot(reserved=total, cfg=cfg)
        if isinstance(dynamic, tuple):
            # The dynamic cases simulate an enabled dynamic ceiling: the
            # counting path reads the toggle via apply_stored_dynamic_cap.
            bot.dynamic_soft_ceiling = True
        strategy = SimpleNamespace(config=cfg)
        ctx = ctx_for(bot, strategy, exchange=StubExchange())

        async def _dyn(_db, _bot, effective, _user_max, _d=dynamic):
            # the real apply_dynamic_ceiling: an error is caught by the caller;
            # a None dynamic cap (toggle off / short history) keeps effective_max.
            # It also PERSISTS the cap on bot.soft_ceiling_dynamic_max, and
            # Step 1c's counting path applies that stored cap read-side, so
            # the stub must persist too or counting would see no cap.
            if _d == "keep":
                return effective
            kind, value = _d
            if kind == "err":
                raise RuntimeError("dynamic boom")
            if value is None:
                return effective
            _bot.soft_ceiling_dynamic_max = value
            return min(int(effective), max(1, value))

        # `_shared` binds these names at import; the real
        # `get_configured_max_concurrent_deals` / `soft_ceiling_max` are used.
        with patch.object(SH, "is_soft_ceiling_enabled", lambda _bot: enabled), \
                patch.object(SH, "largest_quote_minimum", _async(max_min)), \
                patch.object(SH, "apply_dynamic_ceiling", _dyn):
            got = asyncio.run(SH.calculate_soft_ceiling(ctx, total))
        cases.append({
            "enabled": enabled, "config": cfg, "total_budget": total,
            "max_min_quote": max_min, "dynamic": dynamic, "aggregate": total,
            "expected": got, "note": note,
        })
    return cases


# ---------------------------------------------------------------------------
# 4. deal budget
# ---------------------------------------------------------------------------

def deployed_quote_cases():
    cases = []
    for direction in ("long", "short"):
        for spent, sold in ((100.0, None), (0.0, 250.0), (None, None), (100.0, 250.0)):
            pos = SimpleNamespace(direction=direction, total_quote_spent=spent,
                                  short_total_sold_quote=sold)
            cases.append({"direction": direction, "total_quote_spent": spent,
                          "short_total_sold_quote": sold,
                          "expected": deployed_quote(pos)})
    return cases


def deals_for_split_cases():
    cases = []
    for cfg, effective in (
        ({}, 5), ({"max_concurrent_deals": 4}, 5), ({"max_concurrent_deals": 4}, None),
        ({"max_concurrent_deals": 0}, None), ({"max_concurrent_deals": "3"}, None),
        ({"max_concurrent_deals": 2.5}, None), ({}, None),
        ({"max_concurrent_deals": -2}, None),
    ):
        # lifted from _calculate_budget:
        #   effective_max_deals if effective_max_deals is not None
        #   else max(bot.strategy_config.get("max_concurrent_deals", 1), 1)
        case = {"config": cfg, "effective_max_deals": effective}
        try:
            case["expected"] = (effective if effective is not None
                                else max(cfg.get("max_concurrent_deals", 1), 1))
        except Exception as e:  # noqa: BLE001
            case["error"] = type(e).__name__
        cases.append(case)
    return cases


SNAPSHOT_FULL = {
    "max_safety_orders": 5, "grace_safety_orders": 0,
    "auto_calculate_order_sizes": False, "base_order_type": "fixed",
    "base_order_fixed": 10.0, "safety_order_type": "percentage_of_base",
    "safety_order_percentage": 50.0,
}
SNAPSHOT_GRACE = dict(SNAPSHOT_FULL, grace_safety_orders=3)
SNAPSHOT_FIXED_SO = {
    "max_safety_orders": 2, "grace_safety_orders": 1,
    "auto_calculate_order_sizes": False, "base_order_type": "fixed",
    "base_order_fixed": 10.0, "safety_order_type": "fixed", "safety_order_btc": 5.0,
}


def _position_spec(snapshot, max_quote_allowed, trades, spent=30.0):
    return {
        "product_id": "AERO-USDC", "direction": "long", "total_quote_spent": spent,
        "short_total_sold_quote": None, "max_quote_allowed": max_quote_allowed,
        "strategy_config_snapshot": snapshot,
        "trades": [_trade_spec(t) for t in trades],
    }


def _position_obj(spec):
    return SimpleNamespace(
        id=1, direction=spec["direction"], total_quote_spent=spec["total_quote_spent"],
        short_total_sold_quote=spec["short_total_sold_quote"],
        max_quote_allowed=spec["max_quote_allowed"],
        strategy_config_snapshot=spec["strategy_config_snapshot"],
        trades=[_entry(t["side"], t["timestamp"], t["quote_amount"], t["dca_levels"])
                for t in spec["trades"]],
    )


def budget_cases(rng):
    """Drive the real _calculate_budget with stubbed IO."""
    cases = []
    setups = [
        # name, reserved, split, deals, position_spec/present, total, mqa, snapshot
        ("new_split_own_share", 100.0, True, 5.0, False, 999.0, None, SNAPSHOT_FULL),
        ("new_full_exact_exhausted", 100.0, False, 5.0, False, 100.0, None, SNAPSHOT_FULL),
        ("new_full_one_cent_short", 100.0, False, 5.0, False, 99.99, None, SNAPSHOT_FULL),
        ("new_full_pool_exhausted", 100.0, False, 5.0, False, 120.0, None, SNAPSHOT_FULL),
        ("new_full_zero_deployed", 100.0, False, 5.0, False, 0.0, None, SNAPSHOT_FULL),
        ("dca_pair_remainder", 100.0, True, 5.0, True, 100.0, 60.0, SNAPSHOT_FULL),
        ("dca_own_budget", 100.0, True, 5.0, True, 999.0, 60.0, SNAPSHOT_FULL),
        ("dca_grace_expands", 100.0, True, 5.0, True, 999.0, 20.0, SNAPSHOT_GRACE),
        ("dca_grace_fixed_so", 100.0, True, 5.0, True, 999.0, 20.0, SNAPSHOT_FIXED_SO),
    ]
    trades = [_entry("buy", 1.0, 10.0, 1)]
    for name, reserved, split, deals, has_pos, total, mqa, snapshot in setups:
        # the fixed-SO snapshot has grace=1 with configured=2 -> deploy 2 to cross
        trade_list = [_entry("buy", 1.0, 10.0, 1)]
        if mqa is not None and snapshot is SNAPSHOT_FIXED_SO:
            trade_list = [_entry("buy", 1.0, 10.0, 1), _entry("buy", 2.0, 5.0, 2)]
        if mqa is not None and snapshot is SNAPSHOT_GRACE:
            trade_list = [_entry("buy", 1.0, 10.0, 1), _entry("buy", 2.0, 5.0, 1),
                          _entry("buy", 3.0, 5.0, 1), _entry("buy", 4.0, 5.0, 1),
                          _entry("buy", 5.0, 5.0, 1), _entry("buy", 6.0, 5.0, 1)]
        spec = (_position_spec(snapshot, mqa, trade_list) if has_pos else None)
        position = _position_obj(spec) if spec else None
        before_mqa = None if position is None else position.max_quote_allowed
        cfg = {"max_concurrent_deals": 4}
        bot = StubBot(reserved=reserved, cfg=cfg, split=split)
        db = StubDB(scalar=total)
        exchange = StubExchange(aggregate=0.0)
        ctx = ctx_for(bot, SimpleNamespace(config=cfg), exchange=exchange,
                      trading_client=SimpleNamespace(get_quote_balance=_async(0.0)),
                      db=db)
        quote_balance, _agg = asyncio.run(SH._calculate_budget(
            ctx, position, "USD", 0.0, effective_max_deals=int(deals)))
        after_mqa = None if position is None else position.max_quote_allowed
        cases.append({
            "kind": "allocate", "name": name,
            "reserved_balance": reserved, "split": split,
            "deals_for_split": float(deals), "total_in_positions": total,
            "aggregate_value": 0.0, "product_id": "AERO-USDC", "quote_currency": "USD",
            "position": spec,
            "expected": {
                "quote_balance": quote_balance,
                "budget_note": ctx.budget_note,
                "expanded_max_quote_allowed": (None if after_mqa == before_mqa
                                               else after_mqa),
            },
        })

    # grace entry sort: Python `sorted(entries, key=lambda t: t.timestamp)`
    # compares keys pairwise, so >= 2 entry trades with any None timestamp raise
    # TypeError; one entry (or only a filtered-out opposite side) never raises.
    for name, trade_list, snapshot, expect_error in (
        ("grace_none_ts_two_entries",
         [_entry("buy", 1.0, 10.0, 1), _entry("buy", None, 5.0, 1)],
         SNAPSHOT_GRACE, True),
        ("grace_none_ts_both_none",
         [_entry("buy", None, 10.0, 1), _entry("buy", None, 5.0, 1)],
         SNAPSHOT_GRACE, True),
        ("grace_none_ts_single_entry",
         [_entry("buy", None, 10.0, 1)], SNAPSHOT_GRACE, False),
        ("grace_none_ts_sell_excluded",
         [_entry("buy", 1.0, 10.0, 1), _entry("sell", None, 5.0, 1)],
         SNAPSHOT_GRACE, False),
        ("grace_none_ts_grace_off",
         [_entry("buy", None, 10.0, 1), _entry("buy", None, 5.0, 1)],
         SNAPSHOT_FULL, False),
    ):
        spec = _position_spec(snapshot, 20.0, trade_list)
        position = _position_obj(spec)
        cfg = {"max_concurrent_deals": 4}
        bot = StubBot(reserved=100.0, cfg=cfg, split=True)
        ctx = ctx_for(bot, SimpleNamespace(config=cfg), exchange=StubExchange(aggregate=0.0),
                      trading_client=SimpleNamespace(get_quote_balance=_async(0.0)),
                      db=StubDB(scalar=999.0))
        case = {
            "kind": "allocate", "name": name, "reserved_balance": 100.0,
            "split": True, "deals_for_split": 5.0, "total_in_positions": 999.0,
            "aggregate_value": 0.0, "product_id": "AERO-USDC", "quote_currency": "USD",
            "position": spec,
        }
        try:
            quote_balance, _agg = asyncio.run(SH._calculate_budget(
                ctx, position, "USD", 0.0, effective_max_deals=5))
            case["expected"] = {
                "quote_balance": quote_balance,
                "budget_note": ctx.budget_note,
                "expanded_max_quote_allowed": (
                    None if position.max_quote_allowed == 20.0
                    else position.max_quote_allowed),
            }
        except TypeError:
            case["expected"] = {"error": "TypeError"}
        assert ("error" in case["expected"]) == expect_error, name
        cases.append(case)

    # seeded-random allocations (same-shape inputs, random magnitudes)
    for _ in range(30):
        split = rng.random() < 0.5
        reserved = round(rng.uniform(1, 500), 4)
        deals = float(rng.randint(1, 10))
        total = round(rng.uniform(0, reserved), 4)
        has_pos = rng.random() < 0.5
        mqa = round(rng.uniform(0, 200), 4) if has_pos else None
        snapshot = SNAPSHOT_FULL
        spec = _position_spec(snapshot, mqa, trades) if has_pos else None
        position = _position_obj(spec) if spec else None
        cfg = {"max_concurrent_deals": 4}
        bot = StubBot(reserved=reserved, cfg=cfg, split=split)
        ctx = ctx_for(bot, SimpleNamespace(config=cfg), exchange=StubExchange(aggregate=0.0),
                      trading_client=SimpleNamespace(get_quote_balance=_async(0.0)),
                      db=StubDB(scalar=total))
        before_mqa = None if position is None else position.max_quote_allowed
        quote_balance, _agg = asyncio.run(SH._calculate_budget(
            ctx, position, "USD", 0.0, effective_max_deals=int(deals)))
        after_mqa = None if position is None else position.max_quote_allowed
        cases.append({
            "kind": "allocate", "name": "random",
            "reserved_balance": reserved, "split": split,
            "deals_for_split": deals, "total_in_positions": total,
            "aggregate_value": 0.0, "product_id": "AERO-USDC", "quote_currency": "USD",
            "position": spec,
            "expected": {
                "quote_balance": quote_balance,
                "budget_note": ctx.budget_note,
                "expanded_max_quote_allowed": (None if after_mqa == before_mqa
                                               else after_mqa),
            },
        })

    # grace expansion boundary around `configured`
    for snapshot, deployed, base_sz, agg in (
        (SNAPSHOT_GRACE, 5, 10.0, 0.0),   # at configured -> grace applies
        (SNAPSHOT_GRACE, 4, 10.0, 0.0),   # one below -> no grace
        (SNAPSHOT_GRACE, 6, 10.0, 0.0),   # one above -> grace applies
        (SNAPSHOT_GRACE, 0, 10.0, 0.0),
        (SNAPSHOT_FULL, 5, 10.0, 0.0),    # no grace configured
        (SNAPSHOT_GRACE, 5, 0.0, 0.0),    # base size 0 -> fallback path
        (SNAPSHOT_GRACE, 5, 10.0, 100.0),
    ):
        cases.append({
            "kind": "grace",
            "config": snapshot, "deployed_safety_orders": deployed,
            "base_order_size": base_sz, "aggregate_value": agg,
            "expected": compute_grace_expanded_budget(snapshot, deployed, base_sz, agg),
        })
    return cases


# ---------------------------------------------------------------------------
# 5. ceiling reservations
# ---------------------------------------------------------------------------

def reservation_cases():
    cases = []
    sequences = [
        [("claim", 1)],
        [("claim", 1), ("claim", 1)],
        [("claim", 1), ("claim", 1), ("release", 0)],
        [("claim", 1), ("release", 0), ("release", 0)],
        [("claim", 1), ("claim", 2), ("release", 0), ("release", 1)],
        [("claim", 1), ("claim", 1), ("claim", 1), ("release", 2), ("release", 1)],
    ]
    for ops in sequences:
        BCR._bot_ceiling_reservations.clear()
        BCR._ceiling_reservation_ctx.set(None)
        held = []
        for kind, arg in ops:
            if kind == "claim":
                BCR._bot_ceiling_reservations[arg] = (
                    BCR._bot_ceiling_reservations.get(arg, 0) + 1)
                res = BCR._CeilingReservation(arg)
                BCR._ceiling_reservation_ctx.set(res)
                held.append((arg, res))
            else:
                BCR._ceiling_reservation_ctx.set(held[arg][1])
                BCR._release_ceiling_reservation()
        cases.append({
            "ops": [list(o) for o in ops],
            "expected": {
                "in_flight": {str(k): v for k, v in BCR._bot_ceiling_reservations.items()},
                "released": [bool(r.released) for _b, r in held],
            },
        })
        BCR._ceiling_reservation_ctx.set(None)
        BCR._bot_ceiling_reservations.clear()
    return cases


# ---------------------------------------------------------------------------
# 6. small buy helpers
# ---------------------------------------------------------------------------

def buy_helper_cases(rng):
    cases = []

    for base_inc, price, quote_inc in (
        (0.00000001, 100.0, 0.01), (0.001, 100.0, 0.01), (0.0, 100.0, 0.01),
        (0.00000001, 0.0, 0.01), (0.00000001, 100.0, 0.0), (0.0001, 45000.0, 0.01),
    ):
        cases.append({"kind": "dca_rounding_tolerance", "base_increment": base_inc,
                      "current_price": price, "quote_increment": quote_inc,
                      "expected": max(base_inc * price, quote_inc)})

    overrides = [None, 10.0, 0.0, -1.0, 0.5, "2.5", "junk", True, "nan"]
    for raw in overrides:
        for amount in (None, 0.0, 1.0, 5.0):
            for balance in (None, 0.0, 3.0):
                signal_data = None if raw is None else {"_quote_amount_override": raw}
                cases.append({"kind": "quote_override", "raw": raw,
                              "quote_amount": amount, "quote_balance": balance,
                              "expected": BD._apply_quote_amount_override(
                                  signal_data, amount, balance)})

    for reason in (None, "", "Insufficient balance for base order",
                   "BUDGET: pool exhausted", "Price not low enough for SO #1",
                   "insufficient", "budget"):
        lower = (reason or "").lower()
        cases.append({"kind": "budget_blocker", "reason": reason,
                      "expected": bool("insufficient" in lower or "budget" in lower)})

    for result in (False, True):
        for reason in ("Price not low enough for SO #1 (need ≤99.00000000)",
                       "Safety order #1", "Insufficient balance for safety order #2"):
            strategy = StubStrategy({}, result=(result, 4.2 if result else 0, reason))
            bot = StubBot(reserved=0.0)
            ctx = ctx_for(bot, strategy, db=StubDB())
            with patch.object(BD, "log_indicator_evaluation", _noop), \
                    patch.object(BGH, "log_indicator_evaluation", _noop), \
                    patch.object(BGH, "_is_duplicate_failed_order", _noop), \
                    patch.object(BGH, "log_order_to_history", _noop), \
                    patch.object(BGH, "OrderLogEntry",
                                 lambda **kw: SimpleNamespace(**kw)):
                got = asyncio.run(BD._decide_buy_bot_stopped(
                    ctx, {}, SimpleNamespace(id=1), 0.0, 0.0))
            expected_reason = reason if result else f"Bot stopped, DCA check: {reason}"
            cases.append({"kind": "bot_stopped_dca", "strategy_should_buy": result,
                          "strategy_reason": reason,
                          "expected": [bool(got[0]), got[1], expected_reason]})

    for err in ("minimum $1.00", "Order too small"):
        cases.append({"kind": "order_below_minimum", "validation_error": err,
                      "expected": f"Order size below exchange minimum: {err}"})

    for qc, fresh, amount in (("USD", 1.0, 2.0), ("USD", 2.0, 2.0), ("BTC", 0.5, 0.4)):
        hold = (f"Insufficient {qc} balance at execution time "
                f"({fresh:.8f} < {amount:.8f})") if fresh < amount else None
        cases.append({"kind": "toctou", "quote_currency": qc, "fresh": fresh,
                      "quote_amount": amount, "expected": hold})
    cases.append({"kind": "toctou_verify_failed", "quote_currency": "USD",
                  "error": "timeout", "expected": "Balance verification failed for USD: timeout"})

    for market_type, is_short in (("spot", False), ("spot", True), ("perps", False),
                                  ("perps", True)):
        route = "perps" if market_type == "perps" else ("short" if is_short else "long")
        cases.append({"kind": "dispatch_route", "market_type": market_type,
                      "is_short": is_short, "expected": route})

    for cfg in (None, {}, {"base_execution_type": "market", "slippage_guard": True},
                {"base_execution_type": "market", "slippage_guard": False},
                {"base_execution_type": "limit", "slippage_guard": True},
                {"slippage_guard": True},
                {"base_execution_type": None, "slippage_guard": True}):
        c = cfg or {}
        cases.append({"kind": "new_entry_slippage_guard", "config": cfg,
                      "expected": bool(c.get("base_execution_type", "market") == "market"
                                       and c.get("slippage_guard", False))})

    for is_new, is_short, market_type, cfg in (
        (True, False, "spot", {"base_execution_type": "market"}),
        (True, True, "spot", {"base_execution_type": "market"}),
        (True, False, "perps", {"base_execution_type": "market"}),
        (False, False, "spot", {"base_execution_type": "market"}),
        (True, False, "spot", {"base_execution_type": "limit"}),
        (True, False, "spot", None),
    ):
        c = cfg or {}
        cases.append({"kind": "restricted_pair_guard", "is_new_position": is_new,
                      "is_short": is_short, "market_type": market_type, "config": cfg,
                      "expected": bool(is_new and not is_short and market_type != "perps"
                                       and c.get("base_execution_type", "market") == "market")})

    for is_new, market_type, cfg in (
        (False, "spot", {"dca_execution_type": "market"}),
        (True, "spot", {"dca_execution_type": "market"}),
        (False, "perps", {"dca_execution_type": "market"}),
        (False, "spot", {"dca_execution_type": "limit"}),
        (False, "spot", None),
    ):
        c = cfg or {}
        cases.append({"kind": "dca_restricted_pair_guard", "is_new_position": is_new,
                      "market_type": market_type, "config": cfg,
                      "expected": bool(not is_new and market_type != "perps"
                                       and c.get("dca_execution_type", "market") == "market")})

    for is_new, cfg in (
        (False, {"dca_execution_type": "market", "slippage_guard": True}),
        (True, {"dca_execution_type": "market", "slippage_guard": True}),
        (False, {"dca_execution_type": "market", "slippage_guard": False}),
        (False, {"dca_execution_type": "limit", "slippage_guard": True}),
        (False, None),
    ):
        c = cfg or {}
        cases.append({"kind": "dca_slippage_guard", "is_new_position": is_new,
                      "config": cfg,
                      "expected": bool(not is_new
                                       and c.get("dca_execution_type", "market") == "market"
                                       and c.get("slippage_guard", False))})

    for remaining in (None, 44.999, 45.0, 45.001, 0.0, 120.0):
        cases.append({"kind": "buy_budget_exhausted", "remaining": remaining,
                      "expected": bool(remaining is not None and remaining < 45)})

    for _ in range(25):
        raw = round(rng.uniform(-5, 50), 6)
        amount = round(rng.uniform(-1, 30), 6)
        balance = round(rng.uniform(-1, 40), 6)
        cases.append({"kind": "quote_override", "raw": raw, "quote_amount": amount,
                      "quote_balance": balance,
                      "expected": BD._apply_quote_amount_override(
                          {"_quote_amount_override": raw}, amount, balance)})
    return cases


# ---------------------------------------------------------------------------
# 7. composed _decide_buy (new-position branch)
# ---------------------------------------------------------------------------

def decide_buy_cases():
    """Drive the real _decide_buy with stubbed IO and a stub strategy.

    The reservations map and ContextVar are cleared per case, and the expected
    in-flight count after the call pins the slot hold/release contract.
    """
    cases = []
    base_cfg = {"deal_cooldown_seconds": 0, "base_order_size": 10.0,
                "enable_soft_ceiling": False}

    def run_case(name, *, product_id="AERO-USDC", open_count=0, max_deals=5,
                 quote_balance=100.0, soft_ceiling=False, bot_cfg=None,
                 pre_in_flight=0, cooldown_remaining=None, bot_is_speculative=False,
                 spec_allowed=True, spec_reason="Speculative bucket full",
                 blacklist=(True, "", ""), collapse_block=None,
                 strategy_result=(False, 0, ""), strategy_error=None, signal_data=None):
        BCR._bot_ceiling_reservations.clear()
        BCR._ceiling_reservation_ctx.set(None)
        cfg = dict(base_cfg, enable_soft_ceiling=soft_ceiling)
        bot_config = bot_cfg if bot_cfg is not None else cfg
        if bot_is_speculative:
            bot_config = dict(bot_config, is_speculative="true")
        bot = StubBot(reserved=quote_balance, cfg=bot_config)
        for _ in range(pre_in_flight):
            BCR._bot_ceiling_reservations[bot.id] = \
                BCR._bot_ceiling_reservations.get(bot.id, 0) + 1
        strategy = StubStrategy(cfg, result=tuple(strategy_result), error=strategy_error)
        exchange = StubExchange(minimums={"base_increment": "0.00000001",
                                          "quote_increment": "0.01"})
        db = StubDB()
        ctx = ctx_for(bot, strategy, product_id=product_id, exchange=exchange, db=db)
        sd = {"indicators": {}} if signal_data is None else signal_data

        async def _count(_db, _bot):
            return open_count

        async def _blacklist(_ctx):
            return blacklist

        async def _no_block(_ctx):
            # the real _safe_new_deal_block returns None or a block whose
            # `.describe()` is read by _decide_buy.
            if collapse_block is None:
                return None
            return SimpleNamespace(describe=lambda: collapse_block)

        async def _minimums(_exchange, _product_id):
            return {"base_increment": "0.00000001", "quote_increment": "0.01"}

        async def _cooldown(_db, _bot, _product_id, _seconds):
            return 0.0 if cooldown_remaining is None else cooldown_remaining

        async def _spec(_db, _bot, intended_cost_basis_usd, aggregate_usd_value):
            return (spec_allowed, spec_reason)

        with patch.object(BD, "get_open_positions_count", _count), \
                patch.object(BD, "_evaluate_blacklist_category", _blacklist), \
                patch.object(BD, "_safe_new_deal_block", _no_block), \
                patch.object(BD, "get_product_minimums", _minimums), \
                patch.object(BD, "log_indicator_evaluation", _noop), \
                patch.object(BGH, "log_indicator_evaluation", _noop), \
                patch.object(BGH, "_is_duplicate_failed_order", _noop), \
                patch.object(BGH, "log_order_to_history", _noop), \
                patch.object(BGH, "OrderLogEntry", lambda **kw: SimpleNamespace(**kw)), \
                patch("app.trading_engine.signal_processor.post_admission_checks"
                      ".get_deal_cooldown_remaining", _cooldown), \
                patch("app.services.speculative.speculative_bucket_service"
                      ".validate_speculative_entry", _spec):
            try:
                should, amount, reason = asyncio.run(BD._decide_buy(
                    ctx, sd, None, quote_balance, 0.0,
                    open_positions_count=open_count, max_deals=max_deals))
                error = None
            except Exception as e:  # noqa: BLE001
                should, amount, reason, error = None, None, None, type(e).__name__
        in_flight = BCR._bot_ceiling_reservations.get(bot.id, 0)
        BCR._ceiling_reservation_ctx.set(None)
        BCR._bot_ceiling_reservations.clear()
        cases.append({
            "name": name, "bot_id": bot.id, "product_id": product_id,
            "bot_strategy_config": bot_config, "strategy_config": cfg,
            "open_positions_count": open_count, "max_deals": max_deals,
            "soft_ceiling_enabled": soft_ceiling, "pre_in_flight": pre_in_flight,
            "cooldown_remaining": cooldown_remaining,
            "spec_validation": None if not bot_is_speculative else [spec_allowed, spec_reason],
            "blacklist": [bool(blacklist[0]), blacklist[2]],
            "collapse_block": collapse_block,
            "strategy": {"should_buy": bool(strategy_result[0]),
                         "quote_amount": strategy_result[1],
                         "reason": strategy_result[2]},
            "strategy_error": strategy_error is not None,
            "signal_data": sd, "quote_balance": quote_balance,
            # the raw decision tuple: _decide_buy returns the int 0 on blocked
            # paths and the strategy's own amount otherwise (never normalized).
            "expected": {
                "should_buy": should, "quote_amount": amount,
                "reason": reason, "in_flight_after": in_flight, "error": error,
            },
        })

    run_case("stable_skip", product_id="USDC-USD")
    run_case("stable_skip_disabled", product_id="USDC-USD",
             bot_cfg=dict(base_cfg, skip_stable_pairs=False),
             strategy_result=(True, 12.5, "Base order (conditions met): 12.50000000"))
    run_case("ceiling_at_max", open_count=5, max_deals=5)
    run_case("ceiling_in_flight", open_count=4, max_deals=5, pre_in_flight=1)
    run_case("ceiling_one_below", open_count=4, max_deals=5,
             strategy_result=(True, 12.5, "Base order (conditions met): 12.50000000"))
    run_case("ceiling_soft_name", open_count=5, max_deals=5, soft_ceiling=True)
    run_case("ceiling_over", open_count=6, max_deals=5)
    run_case("cooldown_block", cooldown_remaining=120.0)
    run_case("cooldown_zero", cooldown_remaining=0.0,
             strategy_result=(True, 9.0, "Base order (conditions met): 9.00000000"))
    run_case("spec_block", bot_is_speculative=True, spec_allowed=False,
             spec_reason="Speculative bucket full (10.00/10.00 USD)")
    run_case("spec_allowed", bot_is_speculative=True, spec_allowed=True,
             strategy_result=(True, 9.0, "Base order (conditions met): 9.00000000"))
    run_case("blacklist_block", blacklist=(False, "MEME", "DOGE is MEME: dog coin"))
    run_case("collapse_block", collapse_block="3 correlated deals collapsing")
    run_case("strategy_block",
             strategy_result=(False, 1.5,
                              "Insufficient balance for base order (need 10, have 1.5)"))
    run_case("strategy_success",
             strategy_result=(True, 12.5, "Base order (conditions met): 12.50000000"))
    run_case("strategy_success_override", signal_data={"_quote_amount_override": 5.0},
             strategy_result=(True, 12.5, "Base order (conditions met): 12.50000000"))
    run_case("override_capped_by_balance", quote_balance=3.0,
             signal_data={"_quote_amount_override": 5.0},
             strategy_result=(True, 12.5, "Base order (conditions met): 12.50000000"))
    run_case("strategy_raises", strategy_error=RuntimeError("boom"))
    # raw (disabled-ceiling) non-numeric max_deals: Python raises TypeError at the
    # ceiling comparison, so Rust must refuse there too.
    run_case("ceiling_str_max_deals", max_deals="5")
    run_case("ceiling_float_max_deals", max_deals=2.5,
             strategy_result=(True, 12.5, "Base order (conditions met): 12.50000000"))
    return cases


# ---------------------------------------------------------------------------

def main():
    rng = random.Random(20261013)
    sections = {
        "stable_pair": stable_pair_cases(),
        "ceiling_reason": ceiling_reason_cases(),
        "blacklist": blacklist_cases(),
        "soft_ceiling_enabled": soft_ceiling_enabled_cases(),
        "configured_max": configured_max_cases(),
        "largest_quote_minimum": largest_quote_minimum_cases(),
        "soft_ceiling_max": soft_ceiling_max_cases(rng),
        "needs_aggregate": needs_aggregate_cases(),
        "soft_ceiling_deals": soft_ceiling_deals_cases(),
        "calculate_soft_ceiling": calculate_soft_ceiling_cases(),
        "deployed_quote": deployed_quote_cases(),
        "deals_for_split": deals_for_split_cases(),
        "budget": budget_cases(rng),
        "reservation": reservation_cases(),
        "buy_helpers": buy_helper_cases(rng),
        "decide_buy": decide_buy_cases(),
    }
    OUT.write_text(json.dumps(sections, allow_nan=False, sort_keys=True,
                              separators=(",", ":")) + "\n")
    counts = " / ".join(f"{len(v)} {k}" for k, v in sections.items())
    print(f"wrote {counts} to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
