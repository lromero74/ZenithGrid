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
    module_name = name if name.startswith("quant_") else f"quant_{name}"
    _spec = importlib.util.spec_from_file_location(
        module_name, ROOT / "scripts" / "research" / "quant" / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(_spec)
    sys.modules[module_name] = mod
    _spec.loader.exec_module(mod)
    return mod


loader = _load("loader")
sim = _load("sim")
ind = _load("quant_indicators")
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
    # Same bar rips to 160 (TP 150 reached) and dumps to 90: the PRIOR-peak
    # stop (100*0.95=95, low 90 breaches) wins -> exit at 95, not TP 150.
    # The same bar's high must never raise the stop its own low hits.
    a = np.array([
        _bar(0, 100.0, 100.0, 100.0, 100.0),
        _bar(DAY, 100.0, 101.0, 99.0, 100.0),
        _bar(2 * DAY, 100.0, 160.0, 90.0, 150.0),
    ])
    rs = np.array([20.0, 50.0, 50.0])
    cfg = (30.0, 0.50, 0, 0.05, 1.0, 1.0)
    pnl, _, trades, _ = sim.run(a, rs, cfg, 0, 3, slippage_bps=0.0, trail_pct=0.05)
    assert trades == 1
    assert pnl == pytest.approx(0.01 * 95.0 * 0.995 - 1.005, abs=1e-9)


def test_trailing_uses_prior_peak_not_same_bar_high():
    # Rip-then-dump bar (open 100, high 110, low 95), trail 2% from entry
    # at 100: exit at the prior-peak stop 98, NOT 107.8 (same-bar peak).
    # RSI goes hot after the exit so the (established) same-bar re-entry
    # does not fire; fee-aware expectation pins the exact fill.
    a = np.array([
        _bar(0, 100.0, 100.0, 100.0, 100.0),
        _bar(DAY, 100.0, 100.0, 100.0, 100.0),
        _bar(2 * DAY, 100.0, 110.0, 95.0, 100.0),
    ])
    rs = np.array([20.0, 50.0, 50.0])
    cfg = (30.0, 0.50, 0, 0.05, 1.0, 1.0)
    pnl, _, trades, _ = sim.run(a, rs, cfg, 0, 3, slippage_bps=0.0, trail_pct=0.02)
    assert trades == 1
    assert pnl == pytest.approx(0.01 * 98.0 * 0.995 - 1.005, abs=1e-9)


def test_trailing_gap_down_fills_at_open():
    # Stop 98, bar opens at 90 (below the stop): exit at the open, not 98.
    a = np.array([
        _bar(0, 100.0, 100.0, 100.0, 100.0),
        _bar(DAY, 100.0, 100.0, 100.0, 100.0),
        _bar(2 * DAY, 90.0, 92.0, 85.0, 88.0),
    ])
    rs = np.array([20.0, 50.0, 50.0])
    cfg = (30.0, 0.50, 0, 0.05, 1.0, 1.0)
    pnl, _, trades, _ = sim.run(a, rs, cfg, 0, 3, slippage_bps=0.0, trail_pct=0.02)
    assert trades == 1
    assert pnl == pytest.approx(0.01 * 90.0 * 0.995 - 1.005, abs=1e-9)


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
    # The scratch file is untracked, so it lives in the MAIN checkout, which is the
    # parent of the shared git dir (also correct when this test runs in a worktree).
    import subprocess
    common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=Path(__file__).parent,
                            capture_output=True, text=True).stdout.strip()
    main_root = (Path(__file__).parent / common).resolve().parent
    quick_dca = main_root / "scratch" / "research" / "quick_dca.py"
    if not quick_dca.is_file():
        pytest.skip("reference script scratch/research/quick_dca.py is untracked; "
                    "cross-check runs only where it exists")
    monkeypatch.setenv("QUICK_DCA_PY", str(quick_dca))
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


def test_calendar_folds_expanding_train():
    t_end = 1_700_000_000
    folds = search.calendar_folds(t_end, n_folds=4)
    assert len(folds) == 4
    for tr_lo, tr_hi, te_lo, te_hi in folds:
        assert te_hi - te_lo == 180 * DAY  # 180d unseen tests
        assert tr_hi == te_lo  # train ends where the test starts
    # Expanding train from one fixed anchor; contiguous ordered tests.
    assert [f[0] for f in folds] == [folds[0][0]] * 4
    assert [f[1] for f in folds] == sorted(f[1] for f in folds)
    assert [f[2] for f in folds] == [
        t_end - 720 * DAY, t_end - 540 * DAY,
        t_end - 360 * DAY, t_end - 180 * DAY]
    assert folds[-1][3] == t_end


def _dated_coins(n_a=400, start_b=100, n_b=300):
    # A listed at t=0, B 100 days later; both daily, steadily rising.
    def mk(n, t0):
        t = np.arange(n) * DAY + t0
        c = 100.0 + np.arange(n) * 0.5
        return np.column_stack([t, c - 1, c + 5, c - 5, c, np.full(n, 1000.0)])
    return {"A-USD": mk(n_a, 0), "B-USD": mk(n_b, start_b * DAY)}


def test_window_covers_same_dates_despite_listing():
    coins = _dated_coins()
    sl = search.slices_for(coins, 200 * DAY, 300 * DAY)
    assert set(sl) == {"A-USD", "B-USD"}
    (lo_a, _), (lo_b, _) = sl["A-USD"], sl["B-USD"]
    assert lo_a == 200 and lo_b == 100  # different indices ...
    assert coins["A-USD"][lo_a, 0] == coins["B-USD"][lo_b, 0] == 200 * DAY  # ... same date


def test_warmup_and_min_bars_exclude():
    coins = _dated_coins()
    sl = search.slices_for(coins, 200 * DAY, 300 * DAY)
    assert "B-USD" in sl
    sl2 = search.slices_for(coins, 110 * DAY, 200 * DAY)  # B listed 100d: no warm-up
    assert set(sl2) == {"A-USD"}
    assert search.slices_for({"C-USD": _dated_coins()["A-USD"][:150]},  # under 200 bars
                             200 * DAY, 300 * DAY) == {}


def test_selection_never_reads_test_bars():
    coins = _dated_coins()
    rs = {c: np.full(len(a), 20.0) for c, a in coins.items()}
    tr = search.slices_for(coins, 150 * DAY, 250 * DAY)
    te = search.slices_for(coins, 250 * DAY, 350 * DAY)
    champ, _, _ = search.select_champion(coins, rs, None, tr, 4, 2, seed=5, jobs=1)
    scrambled = {c: a.copy() for c, a in coins.items()}
    for c, (lo, hi) in te.items():  # reverse ONLY each coin's own test bars
        scrambled[c][lo:hi] = scrambled[c][lo:hi][::-1]
    champ2, _, _ = search.select_champion(scrambled, rs, None, tr, 4, 2, seed=5, jobs=1)
    assert champ2 == champ


def test_reported_test_return_matches_standalone():
    coins = _dated_coins()
    rs = {c: np.full(len(a), 20.0) for c, a in coins.items()}
    tr = search.slices_for(coins, 150 * DAY, 250 * DAY)
    te = search.slices_for(coins, 250 * DAY, 350 * DAY)
    champ, _, _ = search.select_champion(coins, rs, None, tr, 4, 2, seed=5, jobs=1)
    fold = search.score_fold(coins, rs, None, champ, tr, te, "BTC-USD")
    assert fold["test"]["ret"] == search.evaluate_slices(
        coins, rs, None, champ, te)["ret"]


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
    slices = {c: (0, 4) for c in coins}
    serial = [search.evaluate_slices(coins, rs, None, g, slices)["ret"] for g in pop]
    parallel = search.score_population(coins, rs, None, pop, slices, jobs=2)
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


def _fixed_genome(**over):
    g = {"rsi_in": 30.0, "tp": 0.50, "n_so": 1, "so_step": 0.05,
         "so_scale": 1.5, "so_vol": 1.0, "trail": None,
         "slippage_bps": 0.0, "mtf_on": False, "mtf_max": 40.0}
    g.update(over)
    return g


def _cfg_tuple(g):
    return (g["rsi_in"], g["tp"], g["n_so"], g["so_step"], g["so_scale"], g["so_vol"])


def test_evaluate_slices_matches_standalone_run():
    coins = _dated_coins()
    rs = {c: np.full(len(a), 20.0) for c, a in coins.items()}
    sl = search.slices_for(coins, 250 * DAY, 350 * DAY)
    # Non-vacuous: window prices differ from the coin's first bars.
    assert not np.array_equal(coins["A-USD"][:100, 4], coins["A-USD"][250:350, 4])
    g = _fixed_genome()
    got = search.evaluate_slices(coins, rs, None, g, sl)
    for p, (lo, hi) in sl.items():
        pnl, alloc, t, _ = sim.run(coins[p], rs[p], _cfg_tuple(g), lo, hi,
                                   fee=0.005, slippage_bps=0.0)
        assert got["ret"] == pnl / alloc if len(sl) == 1 else True
    tot = sum(sim.run(coins[p], rs[p], _cfg_tuple(g), lo, hi,
                      fee=0.005, slippage_bps=0.0)[0] for p, (lo, hi) in sl.items())
    cap = sum(1.0 + sum(1.0 ** (k + 1) for k in range(g["n_so"])) for _ in sl)
    assert got["ret"] == tot / cap
    assert got["trades"] == sum(
        sim.run(coins[p], rs[p], _cfg_tuple(g), lo, hi,
                fee=0.005, slippage_bps=0.0)[2] for p, (lo, hi) in sl.items())


def test_evaluate_slices_matches_standalone_run_with_mtf():
    coins = _dated_coins()
    rs = {c: np.full(len(a), 20.0) for c, a in coins.items()}
    sl = search.slices_for(coins, 250 * DAY, 350 * DAY)
    mtf_map = {c: np.arange(len(a), dtype=float) for c, a in coins.items()}
    g = _fixed_genome(mtf_on=True, mtf_max=1000.0)  # gate admits everywhere
    got = search.evaluate_slices(coins, rs, mtf_map, g, sl)
    tot, tr = 0.0, 0
    for p, (lo, hi) in sl.items():
        pnl, alloc, t, _ = sim.run(
            coins[p], rs[p], _cfg_tuple(g), lo, hi, fee=0.005, slippage_bps=0.0,
            mtf=(mtf_map[p], g["mtf_max"]))
        tot += pnl
        tr += t
    n_so_alloc = 1.0 + sum(1.0 ** (k + 1) for k in range(g["n_so"]))
    assert got["ret"] == tot / (n_so_alloc * len(sl))
    assert got["trades"] == tr


def test_buy_hold_slices_cross_check():
    coins = _dated_coins()
    sl = search.slices_for(coins, 250 * DAY, 350 * DAY)
    mean, med, per = search.buy_hold_slices(coins, sl)
    assert set(p for p, _ in per) == set(sl)
    for p, (lo, hi) in sl.items():
        a = coins[p]
        assert dict(per)[p] == a[hi - 1, 4] / a[lo, 1] * (1 - 0.005) ** 2 - 1
    assert mean == sum(r for _, r in per) / len(per)


def test_null_panel_driftless_no_edge_leaks():
    # The sim must not hand out free money: on a seeded driftless panel
    # (40 walks x 400 bars, default 0.5%/side + 10bps) a seeded sample of
    # 30 genomes incl. tp 1% + trail 0.5-2% must average <= 0.05 with
    # max <= 0.25. Guards the trailing-stop leak (NO-GO #16652: old
    # same-bar-peak code scored +2.66 here).
    coins = search.null_panel()
    rsi_map = {c: ind.rsi(a[:, 4]) for c, a in coins.items()}
    slices = {c: (0, 400) for c in coins}
    pop = search.random_population(30, 777)
    # The exact exploit shape (high RSI entry, 1% TP, tight trail).
    for i, tr in enumerate([0.005, 0.01, 0.02]):
        pop[i] = {**pop[i], "rsi_in": 70.0, "tp": 0.01, "n_so": 0, "trail": tr}
    fit = search.score_population(coins, rsi_map, None, pop, slices, jobs=1)
    assert float(np.mean(fit)) <= 0.05
    assert float(np.max(fit)) <= 0.25


def _hourly_coins(n=500, step=3600, t0=1_700_000_000):
    t = np.arange(n) * step + t0
    c = 100.0 + np.arange(n) * 0.05
    return {"H-USD": np.column_stack(
        [t, c - 1, c + 2, c - 2, c, np.full(n, 500.0)])}


def test_slices_for_hourly_grid():
    coins = _hourly_coins()
    sl = search.slices_for(coins, 1_700_000_000 + 100 * 3600,
                           1_700_000_000 + 200 * 3600, step=3600)
    assert sl == {"H-USD": (100, 200)}
    # A daily-grid timestamp is not on the hourly grid of this coin.
    assert search.slices_for(coins, 1_700_000_001,
                             1_700_000_001 + 100 * 3600, step=3600) == {}
    # Coverage: last bar must reach t_hi - step.
    assert search.slices_for({"H-USD": coins["H-USD"][:150]},
                             1_700_000_000 + 100 * 3600,
                             1_700_000_000 + 200 * 3600, step=3600) == {}


def test_regime_of_bands():
    assert search.regime_of(0.10) == "up"
    assert search.regime_of(-0.10) == "down"
    assert search.regime_of(0.01) == "flat"
    assert search.regime_of(-0.029) == "flat"
    assert search.regime_of(None) == "n/a"


def test_cluster_families_groups_and_ranks():
    g0 = {"rsi_in": 30.0, "tp": 0.05, "n_so": 1, "so_step": 0.05,
          "so_scale": 1.5, "so_vol": 1.0, "trail": None,
          "slippage_bps": 0.0, "mtf_on": False, "mtf_max": 40.0}
    g1 = dict(g0, tp=0.051)  # near-twin of g0
    g2 = dict(g0, rsi_in=65.0, tp=0.15, n_so=5, so_step=0.15, so_scale=2.0,
              trail=0.10, mtf_on=True, mtf_max=60.0)  # far on 8/9 keys
    champs = [(0.5, g0, 0, 0), (0.4, g1, 1, 1), (0.3, g2, 0, 2)]
    fams = search.cluster_families(champs, thresh=0.25)
    assert len(fams) == 2
    assert fams[0]["n"] == 2 and fams[0]["best"] == 0.5
    assert fams[0]["min"] == 0.4  # robustness = min over members
    assert fams[1]["n"] == 1 and fams[1]["best"] == 0.3
    assert fams[0]["ranges"]["tp"] == (0.05, 0.051)
    assert fams[0]["seeds"] == [0, 1]


def test_null_sigma_scales_with_bar_size():
    assert search.null_sigma_for_step(86400) == pytest.approx(0.02)
    assert search.null_sigma_for_step(3600) == pytest.approx(0.02 * (1 / 24) ** 0.5)
    assert search.null_sigma_for_step(900) < search.null_sigma_for_step(3600)


def test_null_panel_driftless_in_price():
    # E[terminal price] == start price: log-mean is -sigma^2/2, not 0
    # (a zero-mean log walk drifts UP by exp(+sigma^2*T/2) ~= +8% here,
    # which reads as a false leak). 500 walks pin the sample mean.
    coins = search.null_panel(n_coins=500, n_bars=400, seed=11)
    terminals = np.array([a[-1, 4] for a in coins.values()])
    assert abs(float(np.mean(terminals)) - 100.0) < 5.0
    # Opens chain from prior closes (no look-ahead in construction).
    for c in list(coins.values())[:5]:
        assert (c[1:, 1] == c[:-1, 4]).all()


def test_quant_sim_imports_with_test_packages_first_on_path():
    """Regression (T-quant-import-collision): a test package named like a quant
    module must not shadow it. The subprocess puts backend/tests FIRST on
    sys.path, the way a full pytest collection does, then imports the quant
    simulator. Before the fix, sim's bare `indicators` import resolved to the
    test package backend/tests/indicators and failed.
    """
    import os
    import subprocess

    quant_dir = ROOT / "scripts" / "research" / "quant"
    tests_dir = ROOT / "backend" / "tests"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tests_dir), str(quant_dir)]))
    proc = subprocess.run(
        [sys.executable, "-c", "import sim; print('IMPORT_OK')"],
        cwd=str(ROOT / "backend"), env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    assert "IMPORT_OK" in proc.stdout
