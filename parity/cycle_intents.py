"""Python side of the cycle-intent parity harness (T-cycle-parity-harness).

Runs the Python strategy evaluators on a recorded snapshot + market and
produces intent dicts in exactly the Rust `CycleIntent` JSON shape, so the
comparator can diff them field by field.

Dispatch mirrors Rust `evaluate_intent` exactly:
- no open position -> should_buy -> buy | none
- open position    -> should_buy (DCA) -> buy | should_sell -> sell | hold
plus the same mirrored guards (missing price/balance -> error intents).
"""

from __future__ import annotations

import json
import math
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_FIXTURES = _HERE / "fixtures" / "cycle_intents"

_EPS = 1e-9


def load_fixture(name: str) -> Tuple[List[dict], dict]:
    base = _FIXTURES / name
    snapshots = json.loads((base / "snapshots.json").read_text())
    market = json.loads((base / "market.json").read_text())
    return snapshots, market


def _strategy(bot_config: dict):
    """IndicatorBasedStrategy with network-touching evaluators stubbed out.

    Mirrors backend/tests/strategies/ convention: the decision path under
    test never reaches an indicator service with the recorded inputs.
    """
    from app.strategies.indicator_based import IndicatorBasedStrategy

    patches = [
        patch("app.strategies.indicator_based.IndicatorCalculator"),
        patch("app.strategies.indicator_based.PhaseConditionEvaluator"),
        patch("app.strategies.indicator_based.AISpotOpinionEvaluator"),
        patch("app.strategies.indicator_based.BullFlagIndicatorEvaluator"),
    ]
    for p in patches:
        p.start()
    try:
        return IndicatorBasedStrategy(bot_config or {})
    finally:
        for p in patches:
            p.stop()


def _position(row: Optional[dict]):
    """A real Position model built from a recorded row (no DB session).

    Attribute reads match what should_buy/should_sell touch; the strategy
    under test performs no lazy relationship loads on this path.
    """
    if row is None:
        return None
    from types import SimpleNamespace

    from app.models.trading_activity import Position

    fields: Dict[str, Any] = dict(row)
    for key in ("opened_at", "closed_at", "last_signal_check"):
        if isinstance(fields.get(key), str):
            fields[key] = datetime.fromisoformat(fields[key])
    trades = [SimpleNamespace(**t) for t in fields.pop("trades", []) or []]
    pos = Position(**{k: v for k, v in fields.items() if hasattr(Position, k)})
    # Trades ride along as plain namespaces (side/timestamp/price/
    # quote_amount/dca_levels). Assigned straight into __dict__ so the
    # relationship descriptor never fires a lazy load (no session here).
    pos.__dict__["trades"] = trades
    return pos


def with_price(market: dict, product_id: str) -> dict:
    """Copy of the market inputs with the product price injected.

    Mirrors live pair_processor.py:303, which always sets
    signal_data["price"] to the fetched quote before evaluating. Without
    this both engines silently evaluate at price 0 (Rust defaults missing
    to 0.0, Python uses signal.get defaults), which makes every dip-buy
    trigger fire. setdefault: an explicit fixture value always wins.
    """
    signal_inputs = dict(market.get("signal_inputs", {}))
    signal_inputs.setdefault("price", market["prices"][product_id])
    enriched = dict(market)
    enriched["signal_inputs"] = signal_inputs
    return enriched


def _frozen_utcnow(now_epoch: float):
    return datetime.fromtimestamp(now_epoch, tz=timezone.utc).replace(tzinfo=None)


async def python_intents(snapshots: List[dict], market: dict) -> List[dict]:
    """Evaluate every (bot, product) with the Python strategy code.

    Candidate products mirror Rust `candidate_products`: the bot's single
    product, its product list, and its snapshot open positions, sorted.
    """
    from app.utils.timeutil import utcnow as _utcnow  # noqa: F401 (patch target)

    intents: List[dict] = []
    prices = market.get("prices", {})
    balances = {int(k): v for k, v in market.get("balances", {}).items()}
    now = _frozen_utcnow(market.get("now_epoch", 0.0))
    for snap in snapshots:
        account_id = snap["account_id"]
        if not snap.get("is_paper", False):
            raise AssertionError(f"refusing non-paper account {account_id}")
        for bot in snap.get("bots", []):
            bot_id = bot["id"]
            candidates = set()
            if bot.get("product_id"):
                candidates.add(bot["product_id"])
            for listed in bot.get("product_ids") or []:
                if listed:
                    candidates.add(listed)
            for position in snap.get("open_positions", []):
                if position.get("bot_id") == bot_id and position.get("product_id"):
                    candidates.add(position["product_id"])
            strategy = _strategy(bot.get("strategy_config") or {})
            for product_id in sorted(candidates):
                position_row = next(
                    (
                        p
                        for p in snap.get("open_positions", [])
                        if p.get("bot_id") == bot_id
                        and p.get("product_id") == product_id
                        and p.get("status") == "open"
                    ),
                    None,
                )
                position = _position(position_row)
                if product_id not in prices:
                    intents.append({
                        "action": "error", "account_id": account_id, "bot_id": bot_id,
                        "position_id": position_row["id"] if position_row else None,
                        "product_id": product_id, "side": None,
                        "params": {"kind": "scope", "detail": "no market price for product"},
                    })
                    continue
                if account_id not in balances:
                    intents.append({
                        "action": "error", "account_id": account_id, "bot_id": bot_id,
                        "position_id": position_row["id"] if position_row else None,
                        "product_id": product_id, "side": None,
                        "params": {"kind": "inputs", "detail": "no balance for account"},
                    })
                    continue
                balance = balances[account_id]
                price = prices[product_id]
                signal_data = with_price(market, product_id)["signal_inputs"]
                kwargs = {
                    k: signal_data[k]
                    for k in ("dca_rounding_tolerance", "quote_increment")
                    if k in signal_data
                }
                with patch("app.strategies.indicator_based.utcnow", return_value=now):
                    if position is None:
                        buy, amount, reason = await strategy.should_buy(
                            dict(signal_data), None, balance, **kwargs)
                        if buy:
                            intent = {"action": "buy", "side": "BUY",
                                      "params": {"amount": amount, "reason": reason}}
                        else:
                            intent = {"action": "none", "side": None,
                                      "params": {"reason": reason}}
                    else:
                        buy, amount, reason = await strategy.should_buy(
                            dict(signal_data), position, balance, **kwargs)
                        if buy:
                            intent = {"action": "buy", "side": "BUY",
                                      "params": {"amount": amount, "reason": reason}}
                        else:
                            sell, reason = await strategy.should_sell(
                                dict(signal_data), position, price)
                            if sell:
                                intent = {"action": "sell", "side": "SELL",
                                          "params": {"reason": reason}}
                            else:
                                intent = {"action": "hold", "side": None,
                                          "params": {"reason": reason}}
                intent.update({
                    "account_id": account_id, "bot_id": bot_id,
                    "position_id": position_row["id"] if position_row else None,
                    "product_id": product_id,
                })
                intents.append(intent)
    return intents


def rust_bin() -> Path:
    """Path to a freshly built cycle-intents binary.

    The build runs EVERY time (incremental, cheap): a build-if-missing
    shortcut once let the harness silently test a STALE binary after Rust
    edits (two spurious failures). Cargo stderr is surfaced on failure so
    a broken build cannot pass as an empty result downstream.
    """
    root = _HERE.parent
    # Honour CARGO_TARGET_DIR like conftest's rust_binary fixture does
    # (parallel agents/worktrees build into their own dirs).
    target = Path(os.environ.get("CARGO_TARGET_DIR") or root / "backend-rs" / "target")
    if not target.is_absolute():
        target = root / "backend-rs" / target
    binary = target / "debug" / "cycle_intents"
    proc = subprocess.run(
        ["cargo", "build", "--bin", "cycle_intents", "--quiet"],
        cwd=root / "backend-rs", capture_output=True, text=True,
    )
    if proc.returncode != 0 or not binary.exists():
        raise AssertionError(
            "cargo build --bin cycle_intents failed "
            f"(rc={proc.returncode}): {proc.stderr[-2000:]}")
    return binary


def rust_intents(snapshots: List[dict], market: dict, tmp_path: Path) -> List[dict]:
    """Run the exact Rust evaluation on the same recorded inputs.

    The market JSON goes through UNMODIFIED: run_cycle injects the
    product price into snapshot.signal_data itself (mirroring live
    pair_processor.py:303), per product inside the loop. Injecting here
    too would mask a lib regression, so this path deliberately does not
    touch the market (see NO-GO #17028).
    """
    snap_file = tmp_path / "snapshots.json"
    market_file = tmp_path / "market.json"
    snap_file.write_text(json.dumps(snapshots))
    market_file.write_text(json.dumps(market))
    proc = subprocess.run(
        [str(rust_bin()), "--snapshots", str(snap_file), "--market", str(market_file)],
        capture_output=True, text=True, timeout=120,
    )
    body = json.loads(proc.stdout or "{}")
    if proc.returncode != 0 or "reports" not in body:
        raise AssertionError(
            f"rust runner failed: rc={proc.returncode} out={proc.stdout[:500]!r}")
    out = []
    for report in body["reports"]:
        for intent in report["intents"]:
            out.append(intent)
    return out


def _norm(value: Any) -> Any:
    if isinstance(value, float):
        return value
    if isinstance(value, dict):
        return {key: _norm(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_norm(item) for item in value]
    return value


def _close_enough(left: Any, right: Any) -> bool:
    if isinstance(left, float) or isinstance(right, float):
        try:
            return math.isclose(float(left), float(right), rel_tol=_EPS, abs_tol=0.0)
        except (TypeError, ValueError):
            return False
    if isinstance(left, dict) and isinstance(right, dict):
        return (set(left) == set(right)
                and all(_close_enough(left[k], right[k]) for k in left))
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _close_enough(a, b) for a, b in zip(left, right))
    return left == right


def _key(intent: dict) -> tuple:
    return (intent["account_id"], intent["bot_id"], intent["product_id"])


def compare(python: List[dict], rust: List[dict]) -> List[str]:
    """Diff two intent lists. Empty means agreement.

    Scope fields (account/bot/product/position/side/action/kind) must match
    exactly: any drift there is a BLOCKER. Numeric params compare within
    epsilon; datetimes are truncated to seconds on both sides.
    """
    problems: List[str] = []
    py_map = {_key(i): i for i in python}
    rs_map = {_key(i): i for i in rust}
    if set(py_map) != set(rs_map):
        problems.append(
            f"SCOPE-SETS-DIFFER python={sorted(map(str, py_map))} rust={sorted(map(str, rs_map))}")
    for key in sorted(set(py_map) & set(rs_map)):
        left, right = py_map[key], rs_map[key]
        for field in ("action", "account_id", "bot_id", "product_id",
                      "position_id", "side"):
            if left.get(field) != right.get(field):
                problems.append(
                    f"BLOCKER scope/identity drift at {key}: field={field} "
                    f"python={left.get(field)!r} rust={right.get(field)!r}")
        lp, rp = _norm(dict(left.get("params", {}))), _norm(dict(right.get("params", {})))
        if set(lp) != set(rp):
            problems.append(
                f"PARAM-KEYS-DIFFER at {key}: python={sorted(lp)} rust={sorted(rp)}")
            continue
        for param in lp:
            if isinstance(lp[param], str) or isinstance(rp[param], str):
                if lp[param] != rp[param]:
                    problems.append(
                        f"REASON-DRIFT at {key}.{param}: python={lp[param]!r} rust={rp[param]!r}")
            elif not _close_enough(lp[param], rp[param]):
                problems.append(
                    f"MATH-DRIFT at {key}.{param}: python={lp[param]!r} rust={rp[param]!r}")
    return problems
