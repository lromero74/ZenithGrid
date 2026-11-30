"""Daily DCA/safety-order simulator in the scratch/research/quick_dca.py family.

Same adverse-first intrabar semantics (safety-order fills on the low, then
take-profit on the high; entry signal on the prior close, filled at the
open), plus configurable fee and slippage. Slippage is adverse by
definition: buys fill higher, sells fill lower. Stdlib + numpy only.
"""

import numpy as np

from quant_indicators import rsi  # noqa: F401  (re-exported: single implementation lives in quant_indicators.py)


def run(a, rs, cfg, lo, hi, fee=0.005, slippage_bps=10.0, trail_pct=None, mtf=None):
    """One coin, bars [lo, hi). Returns (pnl, allocated_capital, trades, equity_by_day).

    cfg = (rsi_in, tp, n_so, so_step, so_scale, so_vol).
    slip is a fraction (10 bps -> 0.001): buys fill at price*(1+slip),
    sells at price*(1-slip). With slip 0 this is exactly quick_dca.run.
    trail_pct (None = off): trailing take-profit, ADVERSE-first. The stop
    is tested against the PRIOR bar's peak only: a low at/below
    prior_peak*(1-trail_pct) exits at min(open, stop) (gap-downs fill at
    the open). The peak ratchets with the bar's high only AFTER the stop
    check, for the next bar — the same bar's high can never raise a stop
    its own low then hits (that favorable high-before-low ordering is a
    leak: it locks in the rip). Checked after SO fills and before the
    fixed TP; if the stop triggers, the TP is skipped (the worse fill).
    mtf (None = off): (mtf_rsi, mtf_max) multi-timeframe entry filter.
    The entry also requires mtf_rsi[i-1] < mtf_max (same prior-close
    timing as the RSI signal). NaN compares False, so bars with no
    closed higher-TF bar yet never enter.
    """
    slip = slippage_bps / 10000.0
    rsi_in, tp, n_so, so_step, so_scale, so_vol = cfg
    alloc = 1.0 + sum(so_vol ** (k + 1) for k in range(n_so))
    pos = None  # dict(cost, qty, filled_so k, peak)
    pnl = 0.0
    trades = 0
    eq = np.zeros(hi - lo)
    for i in range(lo, hi):
        o, h, l, c = a[i, 1], a[i, 2], a[i, 3], a[i, 4]
        if pos is not None:
            # adverse-first: safety orders on the low, then trailing stop,
            # then take-profit on the high
            while pos["k"] < n_so:
                lvl = pos["entry"] * (1 - so_step * sum(so_scale**j for j in range(pos["k"] + 1)))
                fill = lvl * (1 + slip)
                if l <= lvl:
                    size = so_vol ** (pos["k"] + 1)
                    pos["cost"] += size * (1 + fee)
                    pos["qty"] += size / fill
                    pos["k"] += 1
                else:
                    break
            if trail_pct is not None:
                stop = pos["peak"] * (1 - trail_pct)  # PRIOR peak only
                if l <= stop:
                    fill = min(o, stop) * (1 - slip)  # gap-down fills at open
                    pnl += pos["qty"] * fill * (1 - fee) - pos["cost"]
                    trades += 1
                    pos = None
            if pos is not None:
                pos["peak"] = max(pos["peak"], h)  # ratchet for NEXT bar only
        if pos is not None:
            avg = pos["cost"] / (1 + fee) / pos["qty"]
            tpx = avg * (1 + tp)
            if h >= tpx:
                pnl += pos["qty"] * tpx * (1 - slip) * (1 - fee) - pos["cost"]
                trades += 1
                pos = None
        mtf_ok = mtf is None or mtf[0][i - 1] < mtf[1]
        if pos is None and i > lo and rs[i - 1] < rsi_in and mtf_ok:
            # signal on prior close, enter at today's open
            fill = o * (1 + slip)
            pos = {"entry": o, "cost": 1 * (1 + fee), "qty": 1 / fill, "k": 0, "peak": o}
        mtm = pnl + (pos["qty"] * c * (1 - fee) - pos["cost"] if pos else 0.0)
        eq[i - lo] = mtm
    return pnl + (pos["qty"] * a[hi - 1, 4] * (1 - fee) - pos["cost"] if pos else 0.0), alloc, trades, eq


def evaluate(coins, rsi_map, cfg, lo_frac, hi_frac, fee=0.005, slippage_bps=10.0):
    """Aggregate one config over all coins on the [lo_frac, hi_frac) window."""
    tot = 0.0
    cap = 0.0
    tr = 0
    prof = 0
    n = 0
    curves = []
    for p, a in coins.items():
        L = len(a)
        lo = int(L * lo_frac)
        hi = int(L * hi_frac)
        if hi - lo < 20:
            continue
        pnl, alloc, t, eq = run(a, rsi_map[p], cfg, lo, hi, fee=fee, slippage_bps=slippage_bps)
        tot += pnl
        cap += alloc
        tr += t
        n += 1
        prof += pnl > 0
        curves.append(eq / alloc)
    L2 = min(len(c) for c in curves)
    ew = np.mean([c[-L2:] for c in curves], axis=0)
    dd = float(np.max(np.maximum.accumulate(ew) - ew))
    return {"ret": tot / cap, "trades": tr, "win_coins": prof / n, "maxdd": dd, "days": L2}


def buy_and_hold(coins, lo_frac, hi_frac, fee=0.005):
    rets = []
    for _p, a in coins.items():
        L = len(a)
        lo = int(L * lo_frac)
        hi = int(L * hi_frac)
        rets.append(a[hi - 1, 4] / a[lo, 1] * (1 - fee) ** 2 - 1)
    return float(np.mean(rets)), float(np.median(rets))
