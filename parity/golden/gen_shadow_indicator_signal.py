"""Regenerate the single-pair indicator/signal oracle using the Python path."""

import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

import app.constants  # noqa: E402,F401

# Load the calculator modules without importing the application's optional
# database/model stack; these are the production modules used by the strategy.
package = types.ModuleType("app.indicators")
package.__path__ = [str(BACKEND / "app" / "indicators")]
sys.modules["app.indicators"] = package
modules = {}
for name in ("indicator_calculator", "phase_conditions"):
    path = BACKEND / "app" / "indicators" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"app.indicators.{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    modules[name] = module

source_path = ROOT / "parity" / "golden" / "strategy_helpers.json"
source = json.loads(source_path.read_text())
candles = source["traditional"][14]["candles_by_timeframe"]["FIFTEEN_MINUTE"]
condition = {
    "type": "rsi",
    "period": 14,
    "timeframe": "FIFTEEN_MINUTE",
    "operator": "greater_than",
    "value": 50,
}
raw = modules["indicator_calculator"].IndicatorCalculator().calculate_all_indicators(
    candles, {"rsi_14"}, calculate_previous=True
)
indicators = {}
for key, value in raw.items():
    name = key[5:] if key.startswith("prev_") else key
    prefix = "prev_" if key.startswith("prev_") else ""
    indicators[f"{prefix}FIFTEEN_MINUTE_{name}"] = value
evaluator = modules["phase_conditions"].PhaseConditionEvaluator(
    modules["indicator_calculator"].IndicatorCalculator()
)
signal, details = evaluator.evaluate_expression(
    [condition],
    indicators,
    previous_indicators=None,
    legacy_logic="and",
    capture_details=True,
)
fixture = {
    "source": {
        "python": (
            "backend/app/indicators/indicator_calculator.py:IndicatorCalculator.calculate_all_indicators; "
            "backend/app/indicators/phase_conditions.py:PhaseConditionEvaluator.evaluate_expression"
        ),
        "candles": (
            "parity/golden/strategy_helpers.json traditional[14].candles_by_timeframe."
            "FIFTEEN_MINUTE (unchanged)"
        ),
        "cutoff": "Python treats the last supplied row as in-progress; the frame must retain that one-bar lag",
    },
    "config": {"take_profit_conditions": [condition]},
    "expected": {
        "indicators": indicators,
        "take_profit_signal": signal,
        "take_profit_details": details,
        "input_candle_count": len(candles),
        "indicator_cutoff_start_index": len(candles) - 2,
        "live_price": candles[-1]["close"],
    },
}
output = ROOT / "parity" / "golden" / "shadow_indicator_signal.json"
rendered = (json.dumps(fixture, indent=2, sort_keys=True) + "\n").encode()
if "--check" in sys.argv:
    if not output.exists() or output.read_bytes() != rendered:
        raise SystemExit("shadow_indicator_signal.json is stale; run the generator")
else:
    output.write_bytes(rendered)
