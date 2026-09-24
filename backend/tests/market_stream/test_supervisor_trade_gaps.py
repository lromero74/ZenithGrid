"""Guard for the trade-gap mixin extracted from market_stream/supervisor.py.

The move must be byte-identical and fully wired: each method defined exactly
once (in the mixin), and CoinbaseStreamSupervisor resolves it through the MRO.
Behavior itself stays covered by tests/market_stream/test_supervisor.py.
"""

import ast
from pathlib import Path

from app.market_stream.supervisor import CoinbaseStreamSupervisor
from app.market_stream.supervisor_trade_gaps import StreamTradeGapMixin

_MOVED = (
    "update_source_trade_observations",
    "quarantine_uncovered_snapshot_buckets",
    "quarantine_startup_first_live_buckets",
    "_has_confirmed_alternate_source",
    "record_live_trade_observations",
    "recover_source_trade_gaps",
    "drain_trade_replays",
    "_run_trade_replay",
)
_PKG = Path(__file__).resolve().parents[2] / "app" / "market_stream"


def _defs(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    return {
        n.name for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def test_trade_gap_methods_live_only_in_mixin():
    assert set(_MOVED) <= _defs(_PKG / "supervisor_trade_gaps.py")
    assert not set(_MOVED) & _defs(_PKG / "supervisor.py")


def test_supervisor_resolves_moved_methods_through_mixin():
    assert StreamTradeGapMixin in CoinbaseStreamSupervisor.__mro__
    for name in _MOVED:
        assert getattr(CoinbaseStreamSupervisor, name) is getattr(StreamTradeGapMixin, name), name
