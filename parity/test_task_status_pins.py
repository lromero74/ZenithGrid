"""Certification: task-status polling routes stay Python (pin-task-status-routes).

Both GETs below poll an in-process task registry that only the Python
process fills:

- GET /api/positions/panic-sell-status/{task_id} polls the Python
  panic_sell_router._panic_tasks registry, created by POST
  /api/positions/panic-sell (pinned to Python).
- GET /api/account/conversion-status/{task_id} polls the Python
  portfolio_conversion_service registry, created by POST
  /api/account/sell-portfolio-to-base and by the panic-sell conversion phase
  (both Python).

Rust's copies read their own, always-empty task stores, so routing the polls
to Rust makes a real panic sell poll an id Rust never heard of and 404
(PanicSellModal polls it). Both must be exact Python pins until Rust owns
the creating POSTs AND the live task registry, together.

Static only (no servers): set membership in parity/ledger.py, flags in the
committed ledger, and the nginx map rendered from that ledger.
"""

import importlib.util
import json
import re
import sys
from pathlib import Path

import ledger

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    "nginx_rust_map", _HERE.parent / "deployment" / "rust" / "nginx_rust_map.py"
)
rust_map = importlib.util.module_from_spec(_spec)
sys.modules["nginx_rust_map"] = rust_map
_spec.loader.exec_module(rust_map)

TASK_STATUS_PINS = {
    "GET /api/positions/panic-sell-status/{task_id}",
    "GET /api/account/conversion-status/{task_id}",
}

# The Python POSTs that create the tasks the status routes poll.
TASK_CREATORS = {
    "POST /api/positions/panic-sell",
    "POST /api/account/sell-portfolio-to-base",
}


def _committed_rows():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    return {r["method"] + " " + r["path"]: r for r in committed["routes"]}, committed


def test_task_status_routes_are_python_routed():
    missing = sorted(k for k in TASK_STATUS_PINS if k not in ledger.PYTHON_ROUTED)
    assert not missing, f"task-status routes missing from PYTHON_ROUTED: {missing}"


def test_task_creating_posts_are_python_side():
    """The reason for the pins: the creating POSTs are Python-side, so the
    registry the status routes read exists only in Python. If a creator is
    ever released, revisit the pins together with it."""
    python_side = ledger.PYTHON_ROUTED | ledger.PYTHON_ONLY
    released = sorted(k for k in TASK_CREATORS if k not in python_side)
    assert not released, (
        f"task-creating POSTs left Python while the status routes are pinned: {released}"
    )


def test_committed_ledger_flags_task_status_pins():
    flags, _ = _committed_rows()
    missing = sorted(k for k in TASK_STATUS_PINS if k not in flags)
    assert not missing, f"task-status routes missing from committed ledger: {missing}"
    bad = sorted(
        k for k in TASK_STATUS_PINS if flags[k].get("rust") or not flags[k].get("pinned")
    )
    assert not bad, f"task-status routes not pinned-python in ledger: {bad}"


def test_nginx_map_never_sends_task_status_to_rust():
    _, committed = _committed_rows()
    rendered = rust_map.render(committed)
    rust_lines = [ln for ln in rendered.splitlines() if ln.rstrip().endswith("zg_rust;")]
    rust_regexes = [ln.split('"')[1][1:] for ln in rust_lines if ln.split('"')[1].startswith("~")]
    for key in sorted(TASK_STATUS_PINS):
        method, path = key.split(" ", 1)
        generated = f'"{rust_map.route_regex(method, path)}" zg_rust;'
        assert not any(generated in ln for ln in rust_lines), (
            f"nginx map still has the zg_rust entry generated for {key}"
        )
        for concrete_path in (
            ledger.probe_path(path),
            re.sub(r"\{[^}]+\}", "0b9f6c1e-52a4-4d57-9f7e-3c6f1a2d8e90", path),
        ):
            concrete = f"{method} {concrete_path}"
            hitting = [rx for rx in rust_regexes if re.match(rx, concrete)]
            assert not hitting, f"{key} reaches zg_rust via nginx: {concrete} matched {hitting}"
