"""Tests for scripts/research/quant/{loader,sim}.py (M0 daily simulator).

Test-first: no-look-ahead alignment, adverse-first intrabar fills with
configurable slippage, and archive loading. Stdlib + numpy only.
"""
import gzip
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load(name):
    quant_dir = str(ROOT / "scripts" / "research" / "quant")
    if quant_dir not in sys.path:
        sys.path.insert(0, quant_dir)
    _spec = importlib.util.spec_from_file_location(
        f"quant_{name}", ROOT / "scripts" / "research" / "quant" / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(_spec)
    sys.modules[f"quant_{name}"] = mod
    _spec.loader.exec_module(mod)
    return mod


loader = _load("loader")
sim = _load("sim")

DAY = 86400
FEE = 0.005


def _bar(start, o, h, lo, c, v=1000.0):
    return (float(start), float(o), float(h), float(lo), float(c), float(v))


def test_higher_tf_bar_usable_only_after_close():
    t0 = 1_700_000_000
    assert loader.higher_tf_usable(t0, DAY, t0 + DAY - 1) is False
    assert loader.higher_tf_usable(t0, DAY, t0 + DAY) is True
    assert loader.higher_tf_usable(t0, DAY, t0 + DAY + 3600) is True
    assert loader.higher_tf_usable(t0, 3600, t0 + 3599) is False
    assert loader.higher_tf_usable(t0, 3600, t0 + 3600) is True


def test_loader_sorts_drops_short_and_skips_garbage(tmp_path):
    arc = tmp_path / "candles" / "ONE_DAY"
    arc.mkdir(parents=True)
    rows_a = [_bar(3 * DAY, 1, 2, 1, 2), _bar(1 * DAY, 1, 2, 1, 2), _bar(2 * DAY, 1, 2, 1, 2)]
    with gzip.open(arc / "AAA-USD.csv.gz", "wt") as fh:
        fh.write("start,open,high,low,close,volume\n")
        for r in rows_a:
            fh.write(",".join(map(str, r)) + "\n")
        fh.write("bad,row\n")
        fh.write("4,1,2,1\n")
    with gzip.open(arc / "BBB-USD.csv.gz", "wt") as fh:
        fh.write("start,open,high,low,close,volume\n")
        fh.write("1,1,2,1,2,10\n")
    coins = loader.load_archive(tmp_path / "candles", "ONE_DAY", min_bars=3)
    assert set(coins) == {"AAA-USD"}
    starts = coins["AAA-USD"][:, 0]
    assert list(starts) == sorted(starts) == [1 * DAY, 2 * DAY, 3 * DAY]
    assert coins["AAA-USD"].shape == (3, 6)


def _coin_three_bars():
    # Bar 0: flat history. Bar 1: quiet (entry happens at its open, since
    # rs[0] < rsi_in). Bar 2: action bar — low touches the SO level at 95,
    # high reaches the TP.
    a = np.array(
        [
            _bar(0, 100.0, 100.0, 100.0, 100.0),
            _bar(DAY, 100.0, 101.0, 99.0, 100.0),
            _bar(2 * DAY, 100.0, 110.0, 90.0, 105.0),
        ]
    )
    return a


RS = np.array([20.0, 50.0, 50.0])  # rs[0] < rsi_in -> enter at bar 1 open
CFG = (30.0, 0.03, 1, 0.05, 1.0, 1.0)  # rsi_in, tp, n_so, step, scale, vol


def test_adverse_first_fills_so_before_tp():
    # Long entered at 100. SO level at 95 (touched by the low), TP above
    # entry (touched by the high). Adverse-first: the SO fills first, then
    # TP is evaluated on the enlarged position — one exit, k == 1 leg.
    # TP-first would exit the pre-SO position instead (smaller pnl, k == 0).
    a = _coin_three_bars()
    pnl, alloc, trades, _eq = sim.run(a, RS, CFG, 0, 3, fee=FEE, slippage_bps=0.0)
    # Hand-computed adverse-first outcome: SO fills at 95, TP at ~100.36.
    assert trades == 1
    assert pnl == pytest.approx(0.0396995, abs=1e-6)
    assert alloc == pytest.approx(2.0)


def test_slippage_is_adverse_and_configurable():
    a = _coin_three_bars()
    pnl_plain, _, _, _ = sim.run(a, RS, CFG, 0, 3, fee=FEE, slippage_bps=0.0)
    pnl_slip, _, _, _ = sim.run(a, RS, CFG, 0, 3, fee=FEE, slippage_bps=10.0)
    assert pnl_plain > 0
    assert pnl_slip < pnl_plain  # buys fill higher, sells fill lower
    # Zero slippage reproduces the no-slippage family exactly.
    pnl_again, _, _, _ = sim.run(a, RS, CFG, 0, 3, fee=FEE)
    assert pnl_again == pnl_plain


repro = _load("repro")


def _synthetic_archive(root):
    rng = np.random.default_rng(7)
    t0 = 1_700_000_000
    for ci in range(5):
        price = 100.0
        rows = []
        for d in range(80):
            o = price
            drift = 0.001 if ci < 3 else -0.001
            rets = rng.normal(drift, 0.02, 4)
            h = o * (1 + max(0.0, rets[0], rets[1]))
            lo = o * (1 + min(0.0, rets[2], rets[3]))
            c = o * (1 + rets[0])
            rows.append((t0 + d * 86400, o, h, lo, c, 1000.0))
            price = c
        path = root / "ONE_DAY"
        path.mkdir(parents=True, exist_ok=True)
        with gzip.open(path / f"C{ci:02}-USD.csv.gz", "wt") as fh:
            fh.write("start,open,high,low,close,volume\n")
            for r in rows:
                fh.write(f"{int(r[0])},{r[1]:.8f},{r[2]:.8f},{r[3]:.8f},{r[4]:.8f},{r[5]:.1f}\n")
    return root


def test_repro_matches_quick_dca_family(tmp_path, monkeypatch):
    # End-to-end: the simulator and the unmodified quick_dca.py agree on
    # identical inputs (same grid, same windows, slippage off). The scratch
    # file lives outside worktrees, so point at the main checkout copy.
    monkeypatch.setenv(
        "QUICK_DCA_PY",
        "/Users/louis/New/01_Projects/GetRidOf3CommasBecauseTheyGoDownTooOften/scratch/research/quick_dca.py",
    )
    archive = _synthetic_archive(tmp_path / "candles")
    ok, lines = repro.compare(archive, fee=0.005, slippage_bps=0.0)
    assert ok, "\n".join(lines)
