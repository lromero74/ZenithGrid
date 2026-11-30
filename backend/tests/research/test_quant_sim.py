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
ind = _load("indicators")
search = _load("search")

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


def test_sample_at_only_sees_closed_bars():
    import math

    bars = np.array([
        _bar(0, 1, 1, 1, 10.0),
        _bar(3600, 1, 1, 1, 20.0),
        _bar(7200, 1, 1, 1, 30.0),
    ])
    assert math.isnan(loader.sample_at(bars, 3600, 3599))
    assert loader.sample_at(bars, 3600, 3600) == 10.0
    assert loader.sample_at(bars, 3600, 7199) == 10.0
    assert loader.sample_at(bars, 3600, 7200) == 20.0
    # t=10000 is inside the [7200, 10800) bar: it has not closed, so the
    # last closed bar (20.0) still wins.
    assert loader.sample_at(bars, 3600, 10_000) == 20.0
    assert loader.sample_at(bars, 3600, 10_800) == 30.0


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
    pnl_again, _, _, _ = sim.run(a, RS, CFG, 0, 3, fee=FEE, slippage_bps=0.0)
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


def test_trailing_stop_exits_on_pullback():
    # No SO, TP far away. Bar 2 rallies (peak=110), bar 3 pulls back to 90:
    # trail = 110 * (1 - 0.05) = 104.5, low 90 breaches it -> exit at trail.
    a = np.array([
        _bar(0, 100.0, 100.0, 100.0, 100.0),
        _bar(DAY, 100.0, 101.0, 99.0, 100.0),
        _bar(2 * DAY, 100.0, 110.0, 110.0, 109.0),
        _bar(3 * DAY, 109.0, 109.0, 90.0, 95.0),
    ])
    rs = np.array([20.0, 50.0, 50.0, 50.0])
    cfg = (30.0, 0.50, 0, 0.05, 1.0, 1.0)
    pnl, alloc, trades, _ = sim.run(a, rs, cfg, 0, 4, slippage_bps=0.0, trail_pct=0.05)
    # buy 1.0 @100 (fee 0.005 -> cost 1.005, qty 0.01); exit 0.01*104.5*0.995
    assert trades == 1
    assert pnl == pytest.approx(0.01 * 104.5 * 0.995 - 1.005, abs=1e-9)
    assert alloc == pytest.approx(1.0)


def test_trailing_sits_behind_take_profit():
    # Same setup but the bar also reaches the TP level: the trailing stop
    # (adverse, checked first) wins over the target.
    a = np.array([
        _bar(0, 100.0, 100.0, 100.0, 100.0),
        _bar(DAY, 100.0, 101.0, 99.0, 100.0),
        _bar(2 * DAY, 100.0, 160.0, 90.0, 150.0),
    ])
    rs = np.array([20.0, 50.0, 50.0])
    cfg = (30.0, 0.50, 0, 0.05, 1.0, 1.0)
    pnl, _, trades, _ = sim.run(a, rs, cfg, 0, 3, slippage_bps=0.0, trail_pct=0.05)
    # Peak 160 -> trail 152; low 90 breaches -> exit at 152, not TP 150... but
    # trail(152) is ABOVE tpx(150) here, so the trail gives the better fill.
    assert trades == 1
    assert pnl == pytest.approx(0.01 * 152.0 * 0.995 - 1.005, abs=1e-9)


def test_no_trail_by_default():
    # Default run() has no trailing stop (M0 behavior preserved).
    a = np.array([
        _bar(0, 100.0, 100.0, 100.0, 100.0),
        _bar(DAY, 100.0, 101.0, 99.0, 100.0),
        _bar(2 * DAY, 100.0, 110.0, 110.0, 109.0),
        _bar(3 * DAY, 109.0, 109.0, 90.0, 95.0),
    ])
    rs = np.array([20.0, 50.0, 50.0, 50.0])
    cfg = (30.0, 0.50, 0, 0.05, 1.0, 1.0)
    pnl, _, trades, _ = sim.run(a, rs, cfg, 0, 4, slippage_bps=0.0)
    assert trades == 0  # TP at 150 never touched; no trail configured
    assert pnl == pytest.approx(0.01 * 95.0 * 0.995 - 1.005, abs=1e-9)


def test_slippage_defaults_to_10bps():
    a = _coin_three_bars()
    defaulted, _, _, _ = sim.run(a, RS, CFG, 0, 3, fee=FEE)
    explicit, _, _, _ = sim.run(a, RS, CFG, 0, 3, fee=FEE, slippage_bps=10.0)
    assert defaulted == explicit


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


def test_rsi_matches_quick_dca_bit_for_bit():
    # The M0 contract: identical recurrence AND identical 50.0 warmup fill.
    # (A NaN fill here once slipped in unnoticed; this pins the real one.)
    x = np.linspace(90.0, 110.0, 30)
    r = ind.rsi(x)
    assert list(r[:14]) == [50.0] * 14
    assert list(r) == list(sim.rsi(x))


def test_indicators_match_reference_values():
    # SMA/EMA hand-computed; MACD/ATR checked structurally (flat => zero,
    # bounded/range properties); RSI shared with the sim (single source).
    assert list(ind.sma(np.array([1.0, 2.0, 3.0, 4.0, 5.0]), 3)[2:]) == pytest.approx([2.0, 3.0, 4.0])
    assert np.isnan(ind.sma(np.array([1.0, 2.0]), 3)).all()
    assert list(ind.ema(np.array([1.0, 2.0, 3.0, 4.0]), 2)[1:]) == pytest.approx([1.5, 2.5, 3.5])
    flat = np.full(40, 100.0)
    line, sig, hist = ind.macd(flat)
    assert (line[25:] == 0.0).all() and (sig[25:] == 0.0).all() and (hist[25:] == 0.0).all()
    assert ((sim.rsi(flat) >= 0.0) & (sim.rsi(flat) <= 100.0)).all()
    # indicators.rsi and sim.rsi must agree bit-for-bit (shared formula).
    assert list(ind.rsi(flat)) == list(sim.rsi(flat))
    c = np.full(10, 100.0)
    assert list(ind.atr(c + 2, c - 2, c, n=2)[1:]) == [4.0] * 9
    assert list(ind.atr(c, c, c, n=2)[1:]) == [0.0] * 9


def _two_coins():
    # Rising bars: an RSI-cold entry exits via the 50% TP on bar 2.
    a = np.array([
        _bar(0, 100.0, 105.0, 95.0, 104.0),
        _bar(DAY, 104.0, 115.0, 100.0, 114.0),
        _bar(2 * DAY, 114.0, 160.0, 110.0, 150.0),
        _bar(3 * DAY, 150.0, 170.0, 140.0, 165.0),
    ])
    return {"A-USD": a.copy(), "B-USD": a.copy()}


def _flat_genome():
    return {"rsi_in": 30.0, "tp": 0.50, "n_so": 0, "so_step": 0.05,
            "so_scale": 1.0, "so_vol": 1.0, "trail": None,
            "slippage_bps": 0.0, "mtf_on": False, "mtf_max": 40.0}


def test_walk_forward_splits_tile_tail():
    splits = search.walk_forward_splits(100, n_splits=3, test_frac=0.15)
    assert splits == [(0, 55, 55, 70), (0, 70, 70, 85), (0, 85, 85, 100)]
    # Train starts at 0 and grows; test blocks are contiguous and ordered.
    assert [s[0] for s in splits] == [0, 0, 0]
    assert [s[2] for s in splits] == [55, 70, 85]


def test_mtf_gate_blocks_and_admits():
    coins = _two_coins()
    rs = {c: np.full(4, 20.0) for c in coins}
    cfg = _flat_genome()
    cfg["mtf_on"] = True
    blocked = {c: np.full(4, 80.0) for c in coins}  # hot higher TF: no entry
    assert search.evaluate_coins(coins, rs, blocked, cfg, 0, 4)["trades"] == 0
    admitted = {c: np.full(4, 20.0) for c in coins}  # cool higher TF: entries fire
    assert search.evaluate_coins(coins, rs, admitted, cfg, 0, 4)["trades"] > 0
    assert search.evaluate_coins(coins, rs, None, cfg, 0, 4)["trades"] > 0  # gate off


def test_mtf_nan_bars_never_enter():
    coins = _two_coins()
    rs = {c: np.full(4, 20.0) for c in coins}
    cfg = _flat_genome()
    cfg["mtf_on"] = True
    nan_map = {c: np.full(4, np.nan) for c in coins}
    assert search.evaluate_coins(coins, rs, nan_map, cfg, 0, 4)["trades"] == 0


def test_random_population_is_seeded_deterministic():
    a = search.random_population(8, 1)
    b = search.random_population(8, 1)
    assert [g["tp"] for g in a] == [g["tp"] for g in b]
    assert [g["n_so"] for g in a] == [g["n_so"] for g in b]
    c = search.random_population(8, 2)
    assert [g["tp"] for g in a] != [g["tp"] for g in c]


def test_evolution_never_regresses_best():
    rng = np.random.default_rng(0)
    pop = search.random_population(6, 0)
    scored = sorted(((float(i), g) for i, g in enumerate(pop)), reverse=True)
    best = scored[0][1]
    nxt = search.evolve(scored, 6, rng)
    assert len(nxt) == 6
    assert nxt[0] == best  # elitism keeps the champion first


def test_parallel_matches_serial():
    coins = _two_coins()
    rs = {c: np.full(4, 20.0) for c in coins}
    pop = search.random_population(4, 7)
    windows = [(0, 2, 2, 4)]
    serial = [search.score_windows(coins, rs, None, g, windows)["test_ret"] for g in pop]
    parallel = search.score_population(coins, rs, None, pop, windows, jobs=2)
    assert parallel == serial


def test_align_mtf_uses_only_closed_hourly_bars():
    daily = np.array([_bar(7200, 1, 1, 1, 1.0), _bar(90000, 1, 1, 1, 1.0)])
    hourly = np.array([_bar(0, 1, 1, 1, 1.0), _bar(3600, 1, 1, 1, 1.0)])
    h_rsi = np.array([10.0, 20.0])
    out = search.align_mtf(daily, hourly, h_rsi)
    # At t=7200 the bar starting at 3600 just closed -> rsi 20.
    assert out[0] == 20.0
    assert out[1] == 20.0  # no later hourly bars in this toy


def test_align_mtf_nan_before_first_close():
    daily = np.array([_bar(100, 1, 1, 1, 1.0)])
    hourly = np.array([_bar(0, 1, 1, 1, 1.0)])
    assert np.isnan(search.align_mtf(daily, hourly, np.array([10.0]))[0])


def test_genome_distance_bounds():
    a = search.random_population(2, 0)
    assert search.genome_distance(a[0], a[0]) == 0.0
    assert 0.0 < search.genome_distance(a[0], a[1]) <= 1.0


def test_rank_handles_tied_fitness():
    pop = search.random_population(4, 3)
    ranked = search.rank([0.1, 0.1, 0.1, 0.1], pop)
    assert len(ranked) == 4
    assert [f for f, _ in ranked] == [0.1] * 4
