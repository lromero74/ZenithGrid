#!/usr/bin/env python3
"""Generate the Rust strategy catalogs from the Python strategy sources.

Writes (repo root):
    backend-rs/src/routes/bot_strategy_data.json
    backend-rs/src/routes/template_strategy_defaults.json

Usage:
    backend/venv/bin/python scripts/gen_bot_strategy_data.py [--check]

Sources of truth:
  - "defaults": each registered strategy constructed with an empty config;
    TradingStrategy.__init__ runs validate_config(), whose setdefaults are
    the construction-time defaults the Rust templates route serves.
  - "parameters": each strategy's StrategyDefinition.parameters, reduced to
    the six fields the Rust bots route serves (display_name, max_value,
    min_value, name, options, type), in definition order.
  - "presets": app.indicators.risk_presets.RISK_PRESETS, verbatim.
  - template_strategy_defaults.json: the non-empty per-strategy defaults.

--check exits 1 without writing when either file is stale.
"""
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.indicators.risk_presets import RISK_PRESETS  # noqa: E402
from app.strategies import StrategyRegistry  # noqa: E402

BOTS_PATH = REPO_ROOT / "backend-rs" / "src" / "routes" / "bot_strategy_data.json"
TEMPLATE_PATH = REPO_ROOT / "backend-rs" / "src" / "routes" / "template_strategy_defaults.json"

PARAMETER_FIELDS = ("display_name", "max_value", "min_value", "name", "options", "type")


def build_payloads():
    """Return {path: file text} for both generated catalogs."""
    defaults, parameters = {}, {}
    for strategy_id, strategy_class in StrategyRegistry._strategies.items():
        instance = strategy_class({})
        defaults[strategy_id] = instance.config
        parameters[strategy_id] = [
            {field: getattr(param, field) for field in PARAMETER_FIELDS}
            for param in instance.get_definition().parameters
        ]
    bots = {"defaults": defaults, "parameters": parameters, "presets": RISK_PRESETS}
    template = {sid: cfg for sid, cfg in defaults.items() if cfg}
    return {
        BOTS_PATH: json.dumps(bots, indent=1, sort_keys=True) + "\n",
        TEMPLATE_PATH: json.dumps(template, sort_keys=True),
    }


def main() -> int:
    check = "--check" in sys.argv[1:]
    stale = []
    for path, text in build_payloads().items():
        if check:
            if not path.exists() or path.read_text() != text:
                stale.append(path.name)
        else:
            path.write_text(text)
            print(f"wrote {path.relative_to(REPO_ROOT)}")
    if stale:
        print(f"STALE (regenerate with scripts/gen_bot_strategy_data.py): {', '.join(stale)}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
