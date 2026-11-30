"""Seeded synthetic cycle-state generator (T-cycle-parity-real-state).

Prod paper-account recording is not approved, so this module produces
randomized-but-valid (snapshots, market) pairs deterministically from a
seed. The vocabulary is deliberately restricted to keys and paths the
recorded fixtures already prove both engines agree on:

- bot config: enable_bidirectional, max_safety_orders, price_deviation,
  safety_order_step_scale (= 1.0, linear), take_profit_percentage/mode,
  trailing_stop_loss/trailing_stop_deviation
- signal_inputs: entry_signals {long, short} only (plus the injected price)
- positions: long only, consistent spent/acq/avg economics
- paper accounts only (the harness refuses non-paper)

Prices are sampled AROUND trigger levels (SO triggers, TSL trigger, TP
region, exact trigger +- epsilon) so the corpus stresses the boundaries
where Python-vs-Rust divergence would hide, instead of deep inactionable
territory. The corpus is generated at test time and never committed.
"""

from __future__ import annotations

import random
from typing import Any, Dict, List, Tuple

PRODUCTS = ("ETH-USD", "BTC-USD")
NOW_EPOCH = 1760000000.0
OPENED_AT = "2026-09-04T10:00:00"
_EPSILONS = (0.0, -1e-9, 1e-9, -1e-3, 1e-3, -0.02, 0.02, -0.08, 0.08, -0.25, 0.25)


def _sample_config(rng: random.Random) -> Dict[str, Any]:
    """Bot config drawn only from the fixture-proven key set."""
    cfg: Dict[str, Any] = {"enable_bidirectional": True}
    cfg["max_safety_orders"] = rng.randint(0, 5)
    cfg["price_deviation"] = round(rng.uniform(1.0, 5.0), 2)
    cfg["safety_order_step_scale"] = 1.0
    if rng.random() < 0.4:
        cfg["trailing_stop_loss"] = True
        cfg["trailing_stop_deviation"] = round(rng.uniform(3.0, 10.0), 2)
    if rng.random() < 0.5:
        cfg["take_profit_percentage"] = rng.choice([3, 5, 10, 15, 20])
        cfg["take_profit_mode"] = "fixed"
    return cfg


def _thresholds(avg: float, peak: float, cfg: Dict[str, Any]) -> List[float]:
    """Trigger-level prices for one long position (linear SO spacing)."""
    levels = [avg]
    dev = float(cfg.get("price_deviation", 2.0))
    for n in range(1, max(1, int(cfg.get("max_safety_orders", 0))) + 1):
        levels.append(avg * (1.0 - dev * n / 100.0))
    if cfg.get("trailing_stop_loss"):
        tsl_dev = float(cfg.get("trailing_stop_deviation", 5.0))
        levels.append(peak * (1.0 - tsl_dev / 100.0))
    tp_pct = cfg.get("take_profit_percentage", 15)
    levels.append(avg * (1.0 + float(tp_pct) / 100.0))
    return levels


def _position(rng: random.Random, bot_id: int, account_id: int,
              product_id: str, avg: float) -> Dict[str, Any]:
    acq = round(rng.uniform(0.1, 10.0), 4)
    spent = round(avg * acq, 2)
    pos = {
        # Unique per bot (account_id * 100 collided for 2-bot accounts).
        "id": bot_id * 10, "bot_id": bot_id, "account_id": account_id,
        "user_id": 1, "product_id": product_id, "status": "open",
        "direction": "long", "exchange_type": "coinbase",
        "opened_at": OPENED_AT, "entry_price": None,
        "average_buy_price": avg, "short_average_sell_price": None,
        "short_total_sold_quote": None, "short_total_sold_base": None,
        "total_quote_spent": spent, "total_base_acquired": acq,
        "total_quote_received": None, "profit_quote": None,
        "max_quote_allowed": None, "entry_stop_loss": None,
        "entry_take_profit_target": None, "trailing_stop_loss_price": None,
        "trailing_tp_active": None, "highest_price_since_entry": None,
        "highest_price_since_tp": None, "tp_condition_armed": None,
        "previous_indicators": None, "product_type": None, "leverage": None,
        "strategy_config_snapshot": None, "safety_order_plan": None,
        "trades": [],
    }
    if rng.random() < 0.5:
        pos["trades"] = [{
            "side": "buy", "timestamp": NOW_EPOCH, "price": avg,
            "quote_amount": spent, "dca_levels": 1,
        }]
    return pos


def generate_case(rng: random.Random, index: int) -> Tuple[List[dict], dict]:
    """One deterministic (snapshots, market) pair. Fresh dicts every call."""
    n_accounts = rng.choice([1, 1, 2])
    snapshots: List[dict] = []
    balances: Dict[str, float] = {}
    prices: Dict[str, float] = {}
    focus: Tuple[float, Dict[str, Any], str] | None = None

    for a in range(n_accounts):
        account_id = 7 + a
        balances[str(account_id)] = round(10 ** rng.uniform(0.7, 6.3), 2)
        bots = []
        positions = []
        for b in range(rng.choice([1, 1, 2])):
            bot_id = account_id * 10 + b
            product_id = rng.choice(PRODUCTS)
            cfg = _sample_config(rng)
            bots.append({
                "id": bot_id, "user_id": 1, "account_id": account_id,
                "name": "paper-a-bot", "exchange_type": "coinbase",
                "market_type": None, "strategy_type": "indicator_based",
                "strategy_config": cfg, "product_id": product_id,
                "product_ids": None, "check_interval_seconds": None,
                "last_signal_check": None, "is_active": True,
            })
            if rng.random() < 0.7:
                avg = round(10 ** rng.uniform(1.0, 4.0), 2)
                peak = (round(avg * (1.0 + rng.uniform(0.02, 0.3)), 2)
                        if cfg.get("trailing_stop_loss") else None)
                pos = _position(rng, bot_id, account_id, product_id, avg)
                pos["highest_price_since_entry"] = peak
                positions.append(pos)
                if focus is None or rng.random() < 0.5:
                    focus = (avg, peak or avg, cfg, product_id)
        snapshots.append({
            "account_id": account_id, "is_paper": True,
            "bots": bots, "open_positions": positions,
            "unscoped_open_positions": [],
        })

    # One market price per product, anchored near the focus bot's trigger.
    used = {b["product_id"] for s in snapshots for b in s["bots"]}
    if focus is not None:
        avg, peak, cfg, product_id = focus
        base = rng.choice(_thresholds(avg, peak, cfg))
        prices[product_id] = round(base * (1.0 + rng.choice(_EPSILONS)), 8)
    for product_id in sorted(used):
        if product_id not in prices:
            prices[product_id] = round(100.0 * (1.0 + rng.uniform(-0.3, 0.3)), 2)
    market = {
        "prices": prices, "balances": balances, "now_epoch": NOW_EPOCH,
        "signal_inputs": {"entry_signals": {
            "long": rng.random() < 0.5, "short": rng.random() < 0.3}},
    }
    return snapshots, market


def generate_suite(seed: int, n: int) -> List[Tuple[List[dict], dict]]:
    """n deterministic cases from one seed."""
    rng = random.Random(seed)
    return [generate_case(rng, i) for i in range(n)]
