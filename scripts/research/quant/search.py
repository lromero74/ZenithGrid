"""Walk-forward search over the DCA genome (M2, redone per NO-GO #15033).

Methodology (the NO-GO defects are fixed, not waived):
- Calendar-aligned panel: folds are UTC timestamp ranges, never absolute
  bar indices. A coin joins a window only with WARMUP_BARS bars before
  t_lo, bars through t_hi, and MIN_BARS total (listing noise excluded).
- Train-only selection: evolution maximizes fitness on each fold's TRAIN
  range. The champion is scored ONCE on the fold's unseen test range and
  that number is the reported result (test data never steers selection).
- Baselines on the SAME unseen fold: equal-weight buy-hold over the same
  test coins, best-of-N random configs chosen by the same train rule, and
  the fold's BTC return so the regime (bull/bear) is visible.

Runnable: python search.py --archive ~/zenith-research/candles [--pop N
--gens G --seed S --jobs J --folds K] prints per-fold results plus the
honest summary. Stdlib + numpy only.
"""

import argparse
import multiprocessing as mp
import os

import numpy as np

import sim as _sim

DAY = 86400
WARMUP_BARS = 30  # indicator warm-up a coin must have before a window's t_lo
MIN_BARS = 200  # per-coin minimum: 100-bar listing noise cannot dominate
TEST_DAYS = 180
TRAIN_DAYS = 720

SPACE = {
    "rsi_in": ("float", 10.0, 70.0),
    "tp": ("float", 0.01, 0.15),
    "n_so": ("int", 0, 5),
    "so_step": ("float", 0.02, 0.15),
    "so_scale": ("float", 1.0, 2.0),
    "so_vol": ("float", 1.0, 3.0),
    "trail": ("trail",),  # None (off) or fraction 0.01..0.10
    "mtf_on": ("bool",),
    "mtf_max": ("float", 20.0, 60.0),
}


def calendar_folds(t_end, n_folds=6, test_days=TEST_DAYS, train_days=TRAIN_DAYS):
    """Rolling folds ending at t_end: [(tr_lo, tr_hi, te_lo, te_hi)] stamps.

    Tests are contiguous test_days blocks; trains all start at one fixed
    anchor (train_days before the first test) and grow — expanding train.
    """
    test = test_days * DAY
    anchor = t_end - n_folds * test - train_days * DAY
    folds = []
    for k in range(n_folds):
        te_lo = t_end - (n_folds - k) * test
        folds.append((anchor, te_lo, te_lo, te_lo + test))
    return folds


def slices_for(coins, t_lo, t_hi, warmup=WARMUP_BARS, min_bars=MIN_BARS,
               step=DAY):
    """Per-coin [lo, hi) index slices covering exactly [t_lo, t_hi).

    A coin is eligible only with `warmup` bars before t_lo (indicator
    warm-up), an exact bar at t_lo (same calendar grid of `step`
    seconds), bars through t_hi, and `min_bars` total bars.
    Returns {coin: (lo, hi)}.
    """
    out = {}
    for p, a in coins.items():
        if len(a) < min_bars:
            continue
        starts = a[:, 0]
        lo = int(np.searchsorted(starts, t_lo))
        if lo < warmup or lo >= len(a) or starts[lo] != t_lo:
            continue
        hi = int(np.searchsorted(starts, t_hi))
        if hi - lo < 20 or starts[hi - 1] < t_hi - step:
            continue
        out[p] = (lo, hi)
    return out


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
    return cfg, g["trail"], g.get("slippage_bps", 10.0)


def evaluate_slices(coins, rsi_map, mtf_map, genome, slices,
                    fee=0.005, slippage_bps=10.0):
    """Aggregate one genome over explicit per-coin {coin: (lo, hi)} slices.

    mtf_map: None (gate off) or {coin: full-length higher-TF RSI array};
    the per-coin gate is armed only when genome["mtf_on"] is set. NaN
    entries never enter (comparison is False) — the warm-up cost of the
    higher TF is real. Raises on an empty slice set (never report zeros).
    """
    if not slices:
        raise ValueError("evaluate_slices: empty slice set")
    cfg, trail, slip = _unpack(genome)
    slip = genome.get("slippage_bps", slippage_bps)
    tot = cap = 0.0
    tr = prof = n = 0
    curves = []
    per_coin = []
    for p, (lo, hi) in slices.items():
        a = coins[p][lo:hi]  # window-sliced: run() indexes from 0, so the
        rs = rsi_map[p][lo:hi]  # prices AND signals must cover the same bars
        mtf = None
        if genome.get("mtf_on") and mtf_map is not None and p in mtf_map:
            mtf = (mtf_map[p][lo:hi], genome["mtf_max"])
        pnl, alloc, t, eq = _sim.run(a, rs, cfg, 0, hi - lo,
                                     fee=fee, slippage_bps=slip,
                                     trail_pct=trail, mtf=mtf)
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
            "maxdd": dd, "days": L2, "coins": n, "per_coin": per_coin}


def evaluate_coins(coins, rsi_map, mtf_map, genome, lo, hi,
                   fee=0.005, slippage_bps=10.0):
    """Same-index [lo, hi) convenience wrapper (tests, synthetic coins)."""
    return evaluate_slices(coins, rsi_map, mtf_map, genome,
                           {p: (lo, hi) for p in coins}, fee, slippage_bps)


# Fork-inherited scoring state (fork context: workers see the parent's
# globals; nothing large is pickled per task — genomes only). Research
# tooling on the Mac; the serial path (jobs=1) is always available.
_G = {}


def _score_task(genome):
    return evaluate_slices(_G["coins"], _G["rsi"], _G["mtf"], genome,
                           _G["slices"], _G["fee"], _G["slip"])["ret"]


def score_population(coins, rsi_map, mtf_map, pop, slices, fee=0.005,
                     slippage_bps=10.0, jobs=1):
    """Fitness per genome on the GIVEN slices (train slices in the fold
    loop — test data never enters selection). jobs=1: serial; else fork
    Pool with os.nice(10) workers (polite on the shared Mac)."""
    if jobs == 1:
        return [evaluate_slices(coins, rsi_map, mtf_map, g, slices,
                                fee, slippage_bps)["ret"] for g in pop]
    _G.update(coins=coins, rsi=rsi_map, mtf=mtf_map, slices=slices,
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


def select_champion(coins, rsi_map, mtf_map, train_slices, pop_size, gens,
                    seed, jobs=1, fee=0.005, slippage_bps=10.0):
    """Evolve on TRAIN slices only. Pure function of (train data, seed):
    scrambling test-range bars cannot change the returned champion."""
    rng = np.random.default_rng(seed)
    pop = random_population(pop_size, seed)
    fit = score_population(coins, rsi_map, mtf_map, pop, train_slices,
                           fee, slippage_bps, jobs)
    scored = rank(fit, pop)
    for _ in range(gens):
        pop = evolve(scored, pop_size, rng)
        fit = score_population(coins, rsi_map, mtf_map, pop, train_slices,
                               fee, slippage_bps, jobs)
        scored = rank(fit, pop)
    return scored[0][1], scored[0][0], scored


def null_panel(n_coins=40, n_bars=400, t_lo=1_600_000_000, seed=12345,
               sigma=0.02, step=DAY):
    """Seeded driftless random-walk OHLC panel for the leak null test.

    Log-returns ~ N(-sigma^2/2, sigma): exactly driftless in PRICE
    (E[price] is flat — a zero-mean log walk drifts UP by Jensen,
    exp(+sigma^2*T/2), which reads as a false leak). No edge exists, so
    any genome must score <= ~0 net of fees+slippage. Opens chain from
    prior closes; highs/lows are symmetric intrabar excursions.
    Returns {coin: array}.
    """
    rng = np.random.default_rng(seed)
    coins = {}
    for w in range(n_coins):
        r = rng.normal(-0.5 * sigma ** 2, sigma, n_bars)
        c = 100.0 * np.exp(np.cumsum(r))
        o = np.empty(n_bars)
        o[0] = 100.0
        o[1:] = c[:-1]
        # Realistic daily ranges (excursion scale ~= daily sigma): small
        # excursions hide the same-bar-peak leak the null test must catch.
        exc = np.abs(rng.normal(0.0, sigma, n_bars))
        hi = np.maximum(o, c) * (1 + exc)
        lo = np.minimum(o, c) * (1 - exc)
        t = t_lo + np.arange(n_bars) * step
        coins[f"NULL-{w:02d}"] = np.column_stack(
            [t, o, hi, lo, c, np.full(n_bars, 1000.0)])
    return coins


def buy_hold_slices(coins, slices, fee=0.005):
    """Equal-weight buy-hold mean/median over explicit slices (same coins
    as the genome under test). Returns (mean, median, per_coin)."""
    rets = []
    for p, (lo, hi) in slices.items():
        a = coins[p]
        rets.append((p, a[hi - 1, 4] / a[lo, 1] * (1 - fee) ** 2 - 1))
    xs = [r for _, r in rets]
    return float(np.mean(xs)), float(np.median(xs)), rets


def score_fold(coins, rsi_map, mtf_map, genome, train_slices, test_slices,
               btc="BTC-USD", fee=0.005, slippage_bps=10.0):
    """Score one champion: train diagnostic + exactly ONE unseen test
    evaluation + same-coin baselines. The reported test number comes
    straight from evaluate_slices (no transform to drift)."""
    train = evaluate_slices(coins, rsi_map, mtf_map, genome, train_slices,
                            fee, slippage_bps)
    test = evaluate_slices(coins, rsi_map, mtf_map, genome, test_slices,
                           fee, slippage_bps)
    bh_mean, bh_med, _ = buy_hold_slices(coins, test_slices, fee)
    btc_ret = None
    if btc in coins and btc in test_slices:
        lo, hi = test_slices[btc]
        a = coins[btc]
        btc_ret = a[hi - 1, 4] / a[lo, 1] * (1 - fee) ** 2 - 1
    return {"train": train, "test": test, "bh_mean": bh_mean,
            "bh_med": bh_med, "btc": btc_ret,
            "coins": sorted(test_slices)}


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


def run_fold(fold_idx, fold, coins, rsi_map, mtf_map, args):
    import quant_indicators as indicators

    tr_lo, tr_hi, te_lo, te_hi = fold
    tr = slices_for(coins, tr_lo, tr_hi, step=args.step)
    te = slices_for(coins, te_lo, te_hi, step=args.step)
    if not tr or not te:
        print(f"[fold {fold_idx}] SKIP: train_coins={len(tr)} test_coins={len(te)}")
        return None
    champ, train_fit, scored = select_champion(
        coins, rsi_map, mtf_map, tr, args.pop, args.gens, args.seed + fold_idx,
        args.jobs)
    # Null control: the champion on a driftless panel of the same shape.
    # No MTF map exists for synthetic walks, so the gate runs open — the
    # conservative direction for a leak test (more trades, more exposure).
    null_bars = int((te_hi - te_lo) // args.step)
    null_coins = null_panel(n_coins=len(te), n_bars=null_bars,
                            t_lo=te_lo, seed=12345 + fold_idx,
                            sigma=null_sigma_for_step(args.step),
                            step=args.step)
    null_rsi = {c: indicators.rsi(a[:, 4]) for c, a in null_coins.items()}
    null_slices = {c: (0, null_bars) for c in null_coins}
    null_test = evaluate_slices(null_coins, null_rsi, None, champ,
                                null_slices)["ret"]
    res = score_fold(coins, rsi_map, mtf_map, champ, tr, te)
    n_rand = args.random or args.pop
    rpop = random_population(n_rand, args.seed + 1000 + fold_idx)
    rfit = score_population(coins, rsi_map, mtf_map, rpop, tr, jobs=args.jobs)
    rbest = rpop[int(np.argmax(rfit))]
    rand_test = evaluate_slices(coins, rsi_map, mtf_map, rbest, te)["ret"]
    top10 = [g for _, g in scored[:10]]
    stab = float(np.mean([genome_distance(top10[i], top10[j])
                          for i in range(len(top10)) for j in range(i + 1, len(top10))]))
    t, te_r = res["train"], res["test"]
    conc = sorted(te_r["per_coin"], key=lambda x: x[1], reverse=True)
    tot = sum(x[1] for x in conc)
    gm = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in champ.items()}
    btc_s = "n/a" if res['btc'] is None else f"{res['btc']:.4f}"
    print(f"[fold {fold_idx}] coins={len(te)} train_fit={train_fit:.4f} "
          f"test={te_r['ret']:.4f} gap={te_r['ret'] - t['ret']:+.4f} "
          f"bh={res['bh_mean']:.4f} rand={rand_test:.4f} btc={btc_s} "
          f"null={null_test:+.4f} "
          f"trades={te_r['trades']} tpc={te_r['trades'] / len(te):.1f} "
          f"win={te_r['win_coins']:.2f} "
          f"top1={conc[0][1] / tot:.2f}({conc[0][0]}) stab={stab:.3f}")
    print(f"[fold {fold_idx}] genome={gm}")
    return {"test": te_r["ret"], "train": t["ret"], "bh": res["bh_mean"],
            "rand": rand_test, "btc": res["btc"], "coins": len(te),
            "null": null_test, "genome": champ,
            "trades": te_r["trades"], "win": te_r["win_coins"],
            "fold": [tr_lo, tr_hi, te_lo, te_hi]}


def null_sigma_for_step(step):
    """Driftless-walk sigma scaled to the bar size (sigma ~ sqrt(time)).

    0.02 is the daily scale; hourly bars get 0.02*sqrt(1/24) ~= 0.004 —
    realistic hourly vol. An unscaled null at hourly scale (≈5x real vol)
    lets SO ladders harvest noise (+0.036) and misreads as a sim leak.
    """
    return 0.02 * (step / 86400) ** 0.5


def regime_of(btc_ret, flat_band=0.03):
    if btc_ret is None:
        return "n/a"
    if btc_ret > flat_band:
        return "up"
    if btc_ret < -flat_band:
        return "down"
    return "flat"


def cluster_families(champs, thresh=0.25):
    """Greedy genome-distance clustering of [(test, genome, seed, fold)].

    Best-first: each champion joins the first family whose representative
    is within `thresh`, else it founds a new family. Returns families
    sorted by best member test, each with ranges + robustness (min test).
    """
    fams = []
    for test, genome, seed, fold in sorted(champs, key=lambda t: t[0],
                                           reverse=True):
        for fam in fams:
            if genome_distance(genome, fam["rep"]) < thresh:
                fam["members"].append((test, genome, seed, fold))
                break
        else:
            fams.append({"rep": genome, "members": [(test, genome, seed, fold)]})
    out = []
    for fam in fams:
        tests = [m[0] for m in fam["members"]]
        ranges = {}
        for k in SPACE:
            vs = [m[1][k] for m in fam["members"]]
            if isinstance(vs[0], bool) or vs[0] is None or any(v is None for v in vs):
                ranges[k] = sorted(set(vs), key=str)[:4]
            else:
                ranges[k] = (round(min(vs), 4), round(max(vs), 4))
        out.append({"n": len(fam["members"]), "best": max(tests),
                    "min": min(tests), "mean": float(np.mean(tests)),
                    "rep": fam["rep"], "ranges": ranges,
                    "seeds": sorted(set(m[2] for m in fam["members"])),
                    "folds": sorted(set(m[3] for m in fam["members"]))})
    return sorted(out, key=lambda f: f["best"], reverse=True)


def run_experiment(args):
    import loader
    import quant_indicators as indicators

    args.step = {"ONE_DAY": 86400, "ONE_HOUR": 3600}[args.timeframe]
    coins = loader.load_archive(args.archive, args.timeframe)
    rsi_map = {p: indicators.rsi(a[:, 4]) for p, a in coins.items()}
    t_end = max(a[-1, 0] for a in coins.values())
    folds = calendar_folds(t_end, args.folds, args.test_days, args.train_days)
    print(f"coins={len(coins)} t_end={int(t_end)} folds={len(folds)} "
          f"tf={args.timeframe}")

    mtf_map = None
    if args.mtf == "hourly":
        hourly = loader.load_archive(args.archive, "ONE_HOUR")
        h_rsi = {p: indicators.rsi(a[:, 4]) for p, a in hourly.items()}
        mtf_map = {p: align_mtf(a, hourly[p], h_rsi[p])
                   for p, a in coins.items() if p in hourly}
        print(f"mtf_coverage={len(mtf_map)}/{len(coins)}")

    seeds = [int(s) for s in args.seeds.split(",")] if args.seeds else [args.seed]
    by_seed = {}
    for sd in seeds:
        args.seed = sd
        results = []
        for i, f in enumerate(folds):
            r = run_fold(i, f, coins, rsi_map, mtf_map, args)
            if r is not None:
                r["seed"] = sd
                results.append(r)
        by_seed[sd] = results
        tests = [r["test"] for r in results]
        print(f"[seed {sd}] folds={len(results)} "
              f"test_mean={np.mean(tests):.4f} min={min(tests):+.4f} "
              f"null_mean={np.mean([r['null'] for r in results]):+.4f}")

    allres = [r for rs in by_seed.values() for r in rs]
    tests = [r["test"] for r in allres]
    print(f"SUMMARY seeds={len(seeds)} folds={len(folds)} "
          f"test_mean={np.mean(tests):.4f} spread=({min(tests):+.4f},{max(tests):+.4f}) "
          f"bh_mean={np.mean([r['bh'] for r in allres]):.4f} "
          f"rand_mean={np.mean([r['rand'] for r in allres]):.4f} "
          f"null_mean={np.mean([r['null'] for r in allres]):+.4f} "
          f"coins_mean={np.mean([r['coins'] for r in allres]):.0f} "
          f"tpc_mean={np.mean([r['trades'] / r['coins'] for r in allres]):.1f}")

    # Per-regime (BTC up/down/flat folds).
    for reg in ("up", "down", "flat"):
        rr = [r for r in allres if regime_of(r["btc"]) == reg]
        if rr:
            print(f"REGIME {reg}: n={len(rr)} test_mean={np.mean([r['test'] for r in rr]):+.4f} "
                  f"bh_mean={np.mean([r['bh'] for r in rr]):+.4f} "
                  f"tpc={np.mean([r['trades'] / r['coins'] for r in rr]):.1f}")

    # Families across folds+seeds; robustness = min test over members.
    # Representatives are re-scored on every fold's test slices so the
    # min is over a common fold set, not just the folds they won.
    champs = [(r["test"], r["genome"], r["seed"], i)
              for sd, rs in by_seed.items() for i, r in enumerate(rs)]
    fams = cluster_families(champs)[:5]
    null_bars = int((folds[0][3] - folds[0][2]) // args.step)
    null_coins = null_panel(n_coins=int(np.mean([r["coins"] for r in allres])),
                            n_bars=null_bars, t_lo=folds[0][2], seed=999,
                            sigma=null_sigma_for_step(args.step),
                            step=args.step)
    null_rsi = {c: indicators.rsi(a[:, 4]) for c, a in null_coins.items()}
    null_sl = {c: (0, null_bars) for c in null_coins}
    for j, fam in enumerate(fams):
        scored = []
        for f in folds:
            te = slices_for(coins, f[2], f[3], step=args.step)
            if te:
                scored.append(evaluate_slices(coins, rsi_map, mtf_map,
                                              fam["rep"], te)["ret"])
        fam["robustness_min"] = min(scored) if scored else None
        fam["robustness_tests"] = [round(s, 4) for s in scored]
        fam["null"] = evaluate_slices(null_coins, null_rsi, None,
                                      fam["rep"], null_sl)["ret"]
        print(f"FAMILY {j}: n={fam['n']} best={fam['best']:+.4f} "
              f"robust_min={fam['robustness_min']:+.4f} "
              f"null={fam['null']:+.4f} "
              f"seeds={fam['seeds']} folds={fam['folds']} ranges={fam['ranges']}")

    if args.out:
        import json
        seeds_pub = {}
        for sd, rs in by_seed.items():
            rows = []
            for r in rs:
                rows.append({k: v for k, v in r.items() if k != "genome"})
            seeds_pub[str(sd)] = rows
        fams_pub = [{k: v for k, v in f.items() if k != "rep"} for f in fams]
        dump = {"args": vars(args), "t_end": t_end,
                "seeds": seeds_pub, "families": fams_pub}
        with open(args.out, "w") as fh:
            json.dump(dump, fh, default=str)
        print(f"wrote {args.out}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", required=True)
    ap.add_argument("--pop", type=int, default=24)
    ap.add_argument("--gens", type=int, default=6)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--folds", type=int, default=6)
    ap.add_argument("--test-days", type=int, default=TEST_DAYS)
    ap.add_argument("--train-days", type=int, default=TRAIN_DAYS)
    ap.add_argument("--random", type=int, default=None)
    ap.add_argument("--mtf", choices=["off", "hourly"], default="off")
    ap.add_argument("--timeframe", choices=["ONE_DAY", "ONE_HOUR"],
                    default="ONE_DAY")
    ap.add_argument("--seeds", default=None,
                    help="comma-separated seeds; overrides --seed")
    ap.add_argument("--out", default=None, help="JSON dump path for results")
    args = ap.parse_args()
    run_experiment(args)


if __name__ == "__main__":
    main()
