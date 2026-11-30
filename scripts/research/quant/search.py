"""Walk-forward search over the DCA genome (M2).

Random search then tournament/mutation/crossover evolution over
(rsi_in, tp, n_so, so_step, so_scale, so_vol, trail, MTF gate),
scored by aggregate gain across ALL coins on unseen test windows.

Runnable: python search.py --archive ~/zenith-research/candles [--pop N
--gens G --seed S --jobs J] prints the honest report (best vs baselines
on unseen data + overfitting diagnostics). Stdlib + numpy only.
"""

import argparse
import multiprocessing as mp
import os

import numpy as np

import sim as _sim

SPACE = {
    "rsi_in": ("float", 15.0, 45.0),
    "tp": ("float", 0.01, 0.15),
    "n_so": ("int", 0, 5),
    "so_step": ("float", 0.02, 0.15),
    "so_scale": ("float", 1.0, 2.0),
    "so_vol": ("float", 1.0, 3.0),
    "trail": ("trail",),  # None (off) or fraction 0.01..0.10
    "mtf_on": ("bool",),
    "mtf_max": ("float", 20.0, 60.0),
}


def walk_forward_splits(n, n_splits=3, test_frac=0.15):
    """Expanding-train splits tiling the tail: [(tr_lo, tr_hi, te_lo, te_hi)]."""
    test_len = max(1, int(n * test_frac))
    tail = test_len * n_splits
    return [
        (0, n - tail + k * test_len, n - tail + k * test_len,
         min(n - tail + (k + 1) * test_len, n))
        for k in range(n_splits)
    ]


def random_genome(rng, space=SPACE):
    g = {}
    for k, spec in space.items():
        if spec[0] == "float":
            g[k] = float(rng.uniform(spec[1], spec[2]))
        elif spec[0] == "int":
            g[k] = int(rng.integers(spec[1], spec[2] + 1))
        elif spec[0] == "trail":
            g[k] = None if rng.random() < 0.5 else float(rng.uniform(0.01, 0.10))
        elif spec[0] == "bool":
            g[k] = bool(rng.random() < 0.5)
    return g


def random_population(n, seed, space=SPACE):
    rng = np.random.default_rng(seed)
    return [random_genome(rng, space) for _ in range(n)]


def _unpack(g):
    cfg = (g["rsi_in"], g["tp"], g["n_so"], g["so_step"], g["so_scale"], g["so_vol"])
    return cfg, g["trail"], g["slippage_bps"] if "slippage_bps" in g else 10.0


def evaluate_coins(coins, rsi_map, mtf_map, genome, lo, hi,
                   fee=0.005, slippage_bps=10.0):
    """Aggregate one genome over all coins on absolute bars [lo, hi).

    mtf_map: None (gate off for scoring) or {coin: higher-TF RSI array};
    the per-coin gate is armed only when genome["mtf_on"] is set, so the
    same map serves both halves of an ablation. NaN entries never enter
    (comparison is False) — the warm-up cost of the higher TF is real.
    Returns ret/trades/win_coins/maxdd/days + per_coin (coin, pnl, alloc).
    """
    cfg, trail, _dflt_slip = _unpack(genome)
    slip = genome.get("slippage_bps", slippage_bps)
    tot = cap = 0.0
    tr = prof = n = 0
    curves = []
    per_coin = []
    for p, a in coins.items():
        mtf = None
        if genome.get("mtf_on") and mtf_map is not None and p in mtf_map:
            mtf = (mtf_map[p], genome["mtf_max"])
        pnl, alloc, t, eq = _sim.run(a, rsi_map[p], cfg, lo, hi, fee=fee,
                                     slippage_bps=slip, trail_pct=trail, mtf=mtf)
        tot += pnl
        cap += alloc
        tr += t
        n += 1
        prof += pnl > 0
        curves.append(eq / alloc)
        per_coin.append((p, pnl, alloc, t))
    L2 = min(len(c) for c in curves)
    ew = np.mean([c[-L2:] for c in curves], axis=0)
    dd = float(np.max(np.maximum.accumulate(ew) - ew))
    return {"ret": tot / cap, "trades": tr, "win_coins": prof / n,
            "maxdd": dd, "days": L2, "per_coin": per_coin}


def score_windows(coins, rsi_map, mtf_map, genome, windows,
                  fee=0.005, slippage_bps=10.0):
    """Score a genome on (tr_lo, tr_hi, te_lo, te_hi) windows.

    Returns {"test_ret", "train_ret", "tests": [...], "trains": [...]};
    test_ret (mean test-window ret) is the selection fitness — train
    numbers exist only for the train-vs-test gap diagnostic.
    """
    tests = [evaluate_coins(coins, rsi_map, mtf_map, genome, w[2], w[3],
                            fee, slippage_bps) for w in windows]
    trains = [evaluate_coins(coins, rsi_map, mtf_map, genome, w[0], w[1],
                             fee, slippage_bps) for w in windows]
    return {"test_ret": float(np.mean([t["ret"] for t in tests])),
            "train_ret": float(np.mean([t["ret"] for t in trains])),
            "tests": tests, "trains": trains}


# Fork-inherited scoring state (fork context: workers see the parent's
# globals; nothing large is pickled per task — genomes only). Research
# tooling on the Mac; the serial path (jobs=1) is always available.
_G = {}


def _score_task(genome):
    return score_windows(_G["coins"], _G["rsi"], _G["mtf"], genome,
                         _G["windows"], _G["fee"], _G["slip"])["test_ret"]


def score_population(coins, rsi_map, mtf_map, pop, windows, fee=0.005,
                     slippage_bps=10.0, jobs=1):
    """Fitness (mean test-window ret) per genome. jobs=1: serial; else
    fork Pool with os.nice(10) workers (polite on the shared Mac)."""
    if jobs == 1:
        return [score_windows(coins, rsi_map, mtf_map, g, windows,
                              fee, slippage_bps)["test_ret"] for g in pop]
    _G.update(coins=coins, rsi=rsi_map, mtf=mtf_map, windows=windows,
              fee=fee, slip=slippage_bps)
    ctx = mp.get_context("fork")
    with ctx.Pool(jobs, initializer=_nice) as pool:
        return pool.map(_score_task, pop)


def _nice():
    try:
        os.nice(10)
    except OSError:
        pass


def _tournament(scored, rng, k=3):
    idx = rng.integers(0, len(scored), size=k)
    return max((scored[i] for i in idx), key=lambda s: s[0])[1]


def _crossover(a, b, rng):
    return {k: (a[k] if rng.random() < 0.5 else b[k]) for k in a}


def _mutate(g, rng, space=SPACE, rate=0.3):
    g = dict(g)
    for k, spec in space.items():
        if rng.random() >= rate:
            continue
        if spec[0] == "float":
            g[k] = float(np.clip(rng.normal(g[k], 0.1 * (spec[2] - spec[1])),
                                 spec[1], spec[2]))
        elif spec[0] == "int":
            g[k] = int(np.clip(g[k] + int(rng.integers(-1, 2)), spec[1], spec[2]))
        elif spec[0] == "trail":
            g[k] = None if g[k] is not None and rng.random() < 0.5 else \
                float(rng.uniform(0.01, 0.10))
        elif spec[0] == "bool":
            g[k] = not g[k]
    return g


def rank(fit, pop):
    """Best-first [(fitness, genome)]; key-only sort so tied fitnesses
    never compare genome dicts."""
    return sorted(zip(fit, pop), key=lambda t: t[0], reverse=True)


def evolve(scored, pop_size, rng, space=SPACE):
    """Next generation from best-first [(fitness, genome)]. Elitism: the
    champion is kept verbatim at index 0, so best fitness never regresses."""
    nxt = [scored[0][1]]
    while len(nxt) < pop_size:
        child = _crossover(_tournament(scored, rng), _tournament(scored, rng), rng)
        nxt.append(_mutate(child, rng, space))
    return nxt


def align_mtf(daily, hourly, h_rsi):
    """Sample hourly RSI onto daily bars: value of the latest hourly bar
    fully closed at each daily bar's start, NaN where none exists yet."""
    starts = hourly[:, 0]
    out = np.full(len(daily), np.nan)
    for i, t in enumerate(daily[:, 0]):
        j = int(np.searchsorted(starts, t - 3600.0, side="right")) - 1
        if j >= 0:
            out[i] = h_rsi[j]
    return out


def genome_distance(a, b):
    """Normalized per-key distance in [0, 1] (mean over keys)."""
    ds = []
    for k, spec in SPACE.items():
        x, y = a[k], b[k]
        if spec[0] == "float":
            ds.append(abs(x - y) / (spec[2] - spec[1]))
        elif spec[0] == "int":
            ds.append(abs(x - y) / (spec[2] - spec[1]))
        elif spec[0] == "trail":
            ds.append(0.0 if x == y else (
                abs((x or 0.055) - (y or 0.055)) / 0.09 if x is not None and y is not None else 1.0))
        elif spec[0] == "bool":
            ds.append(0.0 if x == y else 1.0)
    return float(np.mean(ds))


def run_search(coins, rsi_map, mtf_map, label, args):
    n = min(len(a) for a in coins.values())
    windows = walk_forward_splits(n, 3, 0.15)
    rng = np.random.default_rng(args.seed)
    pop = random_population(args.pop, args.seed)
    fit = score_population(coins, rsi_map, mtf_map, pop, windows, jobs=args.jobs)
    scored = rank(fit, pop)
    print(f"[{label}] random best={scored[0][0]:.4f} median={np.median(fit):.4f}")
    for _ in range(args.gens):
        pop = evolve(scored, args.pop, rng)
        fit = score_population(coins, rsi_map, mtf_map, pop, windows, jobs=args.jobs)
        scored = rank(fit, pop)
    best_fit, best = scored[0]
    s = score_windows(coins, rsi_map, mtf_map, best, windows)
    print(f"[{label}] evolved best test={best_fit:.4f} train={s['train_ret']:.4f} "
          f"gap={best_fit - s['train_ret']:+.4f}")
    gm = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in best.items()}
    print(f"[{label}] genome={gm}")
    conc = sorted(s["tests"][-1]["per_coin"], key=lambda t: t[1], reverse=True)
    tot = sum(t[1] for t in conc)
    top10 = [g for _, g in scored[:10]]
    stab = float(np.mean([genome_distance(top10[i], top10[j])
                          for i in range(10) for j in range(i + 1, 10)]))
    print(f"[{label}] top_coin_share={conc[0][1] / tot:.2f} ({conc[0][0]}) "
          f"win_coins={s['tests'][-1]['win_coins']:.2f} "
          f"trades={s['tests'][-1]['trades']} maxdd={s['tests'][-1]['maxdd']:.4f} "
          f"stability={stab:.3f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", required=True)
    ap.add_argument("--pop", type=int, default=24)
    ap.add_argument("--gens", type=int, default=6)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--mtf", choices=["off", "hourly"], default="off")
    args = ap.parse_args()

    import loader
    import indicators

    coins = loader.load_archive(args.archive, "ONE_DAY")
    rsi_map = {p: indicators.rsi(a[:, 4]) for p, a in coins.items()}
    n = min(len(a) for a in coins.values())
    windows = walk_forward_splits(n, 3, 0.15)
    print(f"coins={len(coins)} bars~{n} splits={windows}")

    bh = [sim_bh(coins, w[2] / n, w[3] / n) for w in windows]
    print(f"buy_and_hold mean={np.mean([b[0] for b in bh]):.4f} "
          f"median={np.mean([b[1] for b in bh]):.4f}")

    mtf_map = None
    if args.mtf == "hourly":
        hourly = loader.load_archive(args.archive, "ONE_HOUR")
        h_rsi = {p: indicators.rsi(a[:, 4]) for p, a in hourly.items()}
        mtf_map = {p: align_mtf(a, hourly[p], h_rsi[p])
                   for p, a in coins.items() if p in hourly}
        print(f"mtf_coverage={len(mtf_map)}/{len(coins)} hourly_coins={len(hourly)}")
    run_search(coins, rsi_map, mtf_map, f"mtf={args.mtf}", args)


def sim_bh(coins, lo_frac, hi_frac, fee=0.005):
    return _sim.buy_and_hold(coins, lo_frac, hi_frac, fee)


if __name__ == "__main__":
    main()
