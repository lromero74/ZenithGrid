"""Golden fixture for deal-sizing math, generated from the authoritative
Python implementation (rule 13: backend Python is authoritative; the Rust copy
must reproduce these outputs exactly).

Run: backend/venv/bin/python3 parity/golden/gen_sizing.py  (rewrites sizing.json)
test_golden_sizing.py fails if the committed fixture drifts from Python.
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
OUT = Path(__file__).with_name("sizing.json")


def configs():
    rng = random.Random(20260925)
    base = [
        {},
        {"auto_calculate_order_sizes": True, "max_safety_orders": 3},
        {"base_order_type": "fixed", "base_order_fixed": 10.0, "max_safety_orders": 3,
         "safety_order_type": "percentage_of_base", "safety_order_percentage": 100, "safety_order_volume_scale": 1.62},
        {"base_order_type": "fixed_btc", "base_order_btc": 0.00012, "max_safety_orders": 2},
        {"base_order_type": "fixed_usd", "base_order_fixed": 25, "max_safety_orders": 4,
         "safety_order_type": "fixed", "safety_order_btc": 0.0002, "safety_order_volume_scale": 2},
        {"use_manual_sizing": True, "base_order_type": "fixed", "base_order_value": 50,
         "dca_order_type": "fixed", "dca_order_value": 20, "dca_order_multiplier": 1.5, "manual_max_dca_orders": 3},
        {"use_manual_sizing": True, "dca_order_type": "percentage", "dca_order_value": 40,
         "dca_order_multiplier": 2, "max_safety_orders": 2},
        {"base_order_type": "percentage", "max_safety_orders": 5},
        {"base_order_type": "fixed", "max_safety_orders": 0, "base_order_fixed": 5},
        {"base_order_btc": 0.00005, "base_order_fixed": 0.001, "base_order_type": "fixed", "max_safety_orders": 1},
        {"max_safety_orders": 3, "safety_order_type": "other", "safety_order_fixed": 7.5,
         "safety_order_volume_scale": 1.1},
        {"max_safety_orders": 2, "safety_order_type": "fixed", "auto_calculate_order_sizes": False},
        {"base_order_type": "fixed", "max_safety_orders": 3, "safety_order_type": "fixed",
         "auto_calculate_order_sizes": False, "safety_order_btc": 0.003},
        # Invalid shapes Python raises on (null arithmetic, float range): Rust must error too.
        {"base_order_type": "fixed", "max_safety_orders": None},
        {"base_order_type": "fixed", "max_safety_orders": 2.0, "base_order_fixed": 3},
        {"base_order_type": "fixed", "max_safety_orders": 2, "safety_order_volume_scale": None},
        # Strict numeric_config_value keys (base_order_btc / base_order_fixed /
        # safety_order_btc): a present bool, null, string (incl. non-finite
        # spellings) or non-finite number raises ValueError. A non-finite f64
        # cannot ride in a serde_json number, so the non-finite shapes are the
        # string spellings here; the Rust unit test covers the f64 path directly.
        {"base_order_type": "fixed_btc", "base_order_btc": True, "max_safety_orders": 2},
        {"base_order_type": "fixed_btc", "base_order_btc": False, "max_safety_orders": 2},
        {"base_order_type": "fixed_btc", "base_order_btc": None, "max_safety_orders": 2},
        {"base_order_type": "fixed_btc", "base_order_btc": "0.001", "max_safety_orders": 2},
        {"base_order_type": "fixed_btc", "base_order_btc": "NaN", "max_safety_orders": 2},
        {"base_order_type": "fixed_btc", "base_order_btc": "Infinity", "max_safety_orders": 2},
        {"base_order_type": "fixed", "base_order_fixed": True, "max_safety_orders": 2},
        {"base_order_type": "fixed", "base_order_fixed": None, "max_safety_orders": 2},
        {"base_order_type": "fixed", "base_order_fixed": "5", "max_safety_orders": 2},
        {"base_order_type": "fixed", "base_order_fixed": "-Infinity", "max_safety_orders": 2},
        {"base_order_type": "fixed", "base_order_fixed": 5, "max_safety_orders": 2,
         "safety_order_type": "fixed", "safety_order_btc": True},
        {"base_order_type": "fixed", "base_order_fixed": 5, "max_safety_orders": 2,
         "safety_order_type": "fixed", "safety_order_btc": False},
        {"base_order_type": "fixed", "base_order_fixed": 5, "max_safety_orders": 2,
         "safety_order_type": "fixed_btc", "safety_order_btc": None},
        {"base_order_type": "fixed", "base_order_fixed": 5, "max_safety_orders": 2,
         "safety_order_type": "fixed", "safety_order_btc": "0.0002"},
        {"base_order_type": "fixed", "base_order_fixed": 5, "max_safety_orders": 2,
         "safety_order_type": "fixed", "safety_order_btc": "NaN"},
        {"base_order_type": "fixed", "base_order_fixed": 5, "max_safety_orders": 2,
         "safety_order_type": "fixed", "safety_order_btc": "Infinity"},
    ]
    types = ["percentage", "fixed", "fixed_btc", "fixed_usd"]
    so_types = ["percentage_of_base", "fixed", "fixed_btc", "other"]
    for _ in range(300):
        c = {
            "base_order_type": rng.choice(types),
            "max_safety_orders": rng.choice([0, 1, 2, 3, 5, 8]),
            "safety_order_type": rng.choice(so_types),
            "safety_order_percentage": rng.choice([25, 50, 100, 150.5]),
            "safety_order_volume_scale": rng.choice([1, 1.0, 1.2, 1.62, 2]),
        }
        for key, values in (
            ("base_order_fixed", [1, 10.0, 0.001, 250.75]),
            ("base_order_btc", [0.0001, 0.00005, 0.002]),
            ("safety_order_btc", [0.0001, 0.0003]),
            ("safety_order_fixed", [0.0005, 12]),
            ("auto_calculate_order_sizes", [True, False]),
            ("use_manual_sizing", [True, False, False]),
            ("dca_order_type", ["percentage", "fixed"]),
            ("dca_order_value", [0, 10, 33.3]),
            ("dca_order_multiplier", [1, 1.5, 2.0]),
            ("manual_max_dca_orders", [0, 2, 4]),
            ("base_order_value", [5, 20.5]),
        ):
            if rng.random() < 0.6:
                c[key] = rng.choice(values)
        base.append(c)
    return base


def main():
    from app.models import Position
    from app.position_routers.helpers import compute_resize_budget
    from app.trading_engine.position_manager import calculate_expected_position_budget

    cases = []
    for config in configs():
        for aggregate in (0.0, 1000.0):
            for first_buy in (None, 0.0, 12.5, 0.00031):
                case = {"config": config, "aggregate_value": aggregate, "first_buy_quote_amount": first_buy}
                try:
                    expected = calculate_expected_position_budget(config, aggregate)
                    case["expected_position_budget"] = expected
                    if aggregate == 0.0:
                        # The real list-view call: transient position, trades not loaded.
                        position = Position(strategy_config_snapshot=config, status="open")
                        case["resize_budget"] = compute_resize_budget(position, None, base_order_size=first_buy)
                except Exception as e:  # Python raises -> Rust must too (500)
                    case["error"] = type(e).__name__
                cases.append(case)
    OUT.write_text(json.dumps(cases, sort_keys=True, indent=1) + "\n")
    print(f"wrote {len(cases)} cases to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
