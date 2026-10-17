"""Entry-gate conditions contract: conditions are never decoration.

Louis: every bot config key that should block NEW base orders must have a
live enforcement site. This suite fails if:

* T1 — a registered gate's enforcement symbol disappears or stops
  referencing its key (rename, relocation, silent gutting);
* T2 — a funnel-required gate is not referenced in the entry funnel
  (``signal_processor.buy_decision``, the choke point every spot/perps
  entry passes through);
* T3 — a gate-looking key is read in the funnel without registry triage
  (new conditions cannot sneak in undecorated... rather, undecorated).

Gates enforced at scan time (pair never reaches the funnel) register with
``funnel=False``. Entries with no enforcement site yet are strict-xfail:
implementing the gate flips the xfail to XPASS, which fails until the
entry is promoted to enforced.
"""

import ast
import importlib
import inspect
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
APP_ROOT = REPO_ROOT / "backend" / "app"
FUNNEL_MODULES = [
    "app.trading_engine.signal_processor.buy_decision",
    "app.trading_engine.signal_processor.post_admission_checks",
    "app.trading_engine.signal_processor",
]
FUNNEL_FILES = [
    APP_ROOT / "trading_engine" / "signal_processor" / "buy_decision.py",
    APP_ROOT / "trading_engine" / "signal_processor" / "post_admission_checks.py",
    APP_ROOT / "trading_engine" / "signal_processor" / "__init__.py",
]

# Keys read in the funnel that are inputs, not entry gates (triaged once,
# documented here so T3 stays green without weakening the contract).
NON_GATES = frozenset({
    "base_execution_type",
    "base_order_size",
    "base_order_type",
    "base_order_value",
    "default_sl_pct",
    "default_tp_pct",
    "is_speculative",  # enforced speculative-bucket gate, registered below
    "leverage",
    "margin_type",
    "min_profit_for_conditions",  # exit-side threshold, not an entry gate
    "slippage_guard",
    "take_profit_mode",
    "take_profit_percentage",
    "trailing_take_profit",
})

# Gate registry: key -> enforcement contract.
#  enforced_in: module dotted paths that must reference the key.
#  via: symbols that must exist in the first listed module.
#  funnel: the key must additionally appear in the entry funnel.
GATES = [
    {
        "key": "min_daily_volume",
        "enforced_in": [
            "app.trading_engine.signal_processor.buy_decision",
            "app.monitor.bull_flag_processor",
            "app.monitor.batch_analyzer",
        ],
        "via": ["_run_new_position_preflight"],
        "funnel": True,
        "note": "KAVA-USDC opened Sep 2026 at ~$100k/day against a 6M "
                "threshold: the batch-only filter never fires (no strategy "
                "defines analyze_multiple_pairs_batch). Enforced in the "
                "funnel preflight + bull-flag entry via shared entry_gates.",
    },
    {
        "key": "max_concurrent_deals",
        "enforced_in": ["app.trading_engine.signal_processor"],
        "via": ["calculate_soft_ceiling"],
        "funnel": True,
        "note": "Read in the funnel package __init__ (drives the ceiling "
                "the preflight enforces); the preflight itself takes it as "
                "the max_deals param.",
    },
    {
        "key": "deal_cooldown_seconds",
        "enforced_in": ["app.trading_engine.signal_processor.post_admission_checks"],
        "via": ["_run_post_admission_checks"],
        "funnel": True,
    },
    {
        "key": "skip_stable_pairs",
        "enforced_in": ["app.trading_engine.signal_processor.buy_decision"],
        "via": ["_run_new_position_preflight"],
        "funnel": True,
    },
    {
        "key": "allowed_categories",
        "enforced_in": ["app.monitor.scannable_pairs"],
        "via": [],
        "funnel": False,
        "note": "Scan-time eligibility gate: rejected pairs never reach "
                "the funnel, which is a legitimate enforcement point.",
    },
    {
        "key": "max_simultaneous_same_pair",
        "enforced_in": ["app.services.candle_requirements"],
        "via": [],
        "funnel": False,
        "note": "Per-pair entry cap evaluated with candle requirements "
                "before the funnel runs.",
    },
    {
        "key": "enable_soft_ceiling",
        "enforced_in": ["app.trading_engine.soft_ceiling_config"],
        "via": ["is_soft_ceiling_enabled"],
        "funnel": False,
        "note": "First-class bot column (config fallback kept). The funnel "
                "consults it via calculate_soft_ceiling, whose result the "
                "preflight enforces as max_deals.",
    },
    {
        "key": "is_speculative",
        "enforced_in": ["app.trading_engine.signal_processor.post_admission_checks"],
        "via": ["_run_post_admission_checks"],
        "funnel": True,
    },
]

# Gates not yet HARD-enforced (warn-only telemetry at most). Strict-xfail:
# flipping ENTRY_GATE_ENFORCE to True (Phase 2) makes these pass, which
# fails until the entry is promoted to enforced with a blocking path.
PENDING_GATES = [
    {"key": "min_confluence_score", "reason": "Phase 1 warn-only; no blocking path"},
    {"key": "require_trend_alignment", "reason": "Phase 1 warn-only; no blocking path"},
    {"key": "ai_min_confluence_score", "reason": "folded into confluence; Phase 1 warn-only"},
]


def _module_source(dotted: str) -> str:
    module = importlib.import_module(dotted)
    return inspect.getsource(module)


def _check_gate(entry) -> None:
    key = entry["key"]
    modules = [importlib.import_module(dotted) for dotted in entry["enforced_in"]]
    for symbol in entry.get("via", []):
        assert any(hasattr(module, symbol) for module in modules), (
            f"gate {key!r}: enforcement symbol {symbol!r} missing from all of "
            + ", ".join(entry["enforced_in"])
        )
    for dotted, module in zip(entry["enforced_in"], modules):
        assert f'"{key}"' in _module_source(dotted) or f"'{key}'" in _module_source(dotted), (
            f"gate {key!r}: {dotted} no longer references its key"
        )
    if entry.get("funnel"):
        funnel_hit = any(
            f'"{key}"' in path.read_text() or f"'{key}'" in path.read_text()
            for path in FUNNEL_FILES
        )
        assert funnel_hit, (
            f"gate {key!r}: missing from the entry funnel "
            "(signal_processor buy_decision/post_admission/__init__)"
        )


def test_registered_gates_enforced():
    for entry in GATES:
        _check_gate(entry)


class _ConfigKeyVisitor(ast.NodeVisitor):
    """Collect string literals read via <config>.get("key")."""

    def __init__(self):
        self.keys = set()

    def visit_Call(self, node):
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            recv = func.value
            name = ""
            if isinstance(recv, ast.Name):
                name = recv.id
            elif isinstance(recv, ast.Attribute):
                name = recv.attr
            if name in {"strategy_config", "config"} or "config" in name:
                self.keys.add(node.args[0].value)
        self.generic_visit(node)


def _funnel_config_keys() -> set:
    keys = set()
    for path in FUNNEL_FILES:
        tree = ast.parse(path.read_text())
        visitor = _ConfigKeyVisitor()
        visitor.visit(tree)
        keys |= visitor.keys
    return keys


def test_funnel_reads_triaged():
    registered = {entry["key"] for entry in GATES} | NON_GATES | {entry["key"] for entry in PENDING_GATES}
    untriaged = sorted(k for k in _funnel_config_keys() if k not in registered)
    assert not untriaged, (
        "funnel reads unregistered config keys (triage into GATES or NON_GATES): "
        + ", ".join(untriaged)
    )


@pytest.mark.parametrize("entry", PENDING_GATES, ids=[e["key"] for e in PENDING_GATES])
@pytest.mark.xfail(strict=True, reason="Phase 2 hard block not yet flipped on")
def test_pending_gate_now_enforced(entry):
    from app.utils.entry_gates import ENTRY_GATE_ENFORCE
    assert ENTRY_GATE_ENFORCE is True, f"gate {entry['key']!r} still warn-only ({entry['reason']})"
