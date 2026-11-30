"""Reproduce scratch/research/quick_dca.py on the csv.gz archive, side by side
with this package's simulator, and compare.

quick_dca.py reads a candles_export.csv (product_id,timeframe,start,open,
high,low,close) from its cwd and prints aggregate metrics. This driver
builds that file from the archive, runs quick_dca.py unmodified as a
subprocess, runs sim.evaluate() on the same data with the same grid and
windows, and asserts the printed numbers match within rounding.

Usage: python repro.py <archive_root> [--slippage-bps 0] [--fee 0.005]
Exit non-zero on any mismatch beyond tolerance.
"""

import csv
import gzip
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

import loader
import sim as sim_mod


def _quick_dca_path():
    return Path(
        os.environ.get(
            "QUICK_DCA_PY",
            Path(__file__).resolve().parents[3] / "scratch" / "research" / "quick_dca.py",
        )
    )


GRID = [
    (rsi, tp, n_so, step, scale, vol)
    for rsi in [20, 25, 30, 35, 40]
    for tp in [0.02, 0.03, 0.05, 0.08]
    for n_so in [0, 2, 4]
    for step in [0.03, 0.06, 0.10]
    for scale in [1.0, 1.5]
    for vol in [1.0, 1.5, 2.0]
]
GRID = [g for g in GRID if not (g[2] == 0 and (g[3] != 0.03 or g[4] != 1.0 or g[5] != 1.0))]
TR = (0.0, 0.6)
TE = (0.6, 1.0)
TOL = 1e-3


def write_quick_dca_csv(archive_root, out_path, timeframe="ONE_DAY"):
    """Flatten the archive into quick_dca.py's candles_export.csv shape."""
    n = 0
    with open(out_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["product_id", "timeframe", "start", "open", "high", "low", "close"])
        for product in sorted(Path(archive_root, timeframe).glob("*.csv.gz")):
            pid = product.name[:-7] if product.name.endswith(".csv.gz") else product.stem
            try:
                with gzip.open(product, "rt") as gh:
                    header = gh.readline()
                    if not header or header.strip().split(",") != [
                        "start", "open", "high", "low", "close", "volume",
                    ]:
                        continue
                    for line in gh:
                        parts = line.strip().split(",")
                        if len(parts) != 6:
                            continue
                        try:
                            vals = [float(x) for x in parts]
                        except ValueError:
                            continue
                        w.writerow([pid, timeframe, int(vals[0]), *vals[1:5]])
                        n += 1
            except (OSError, EOFError):
                continue
    return n


def run_quick_dca(workdir):
    out = subprocess.run(
        [sys.executable, str(_quick_dca_path())],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=600,
    )
    if out.returncode != 0:
        raise RuntimeError(f"quick_dca.py failed:\n{out.stderr[-2000:]}")
    return out.stdout


def parse_quick_dca(text):
    """Pull the comparable floats out of quick_dca.py's printed report.

    All numbers print as percentages (``+.1%``); store them as fractions.
    Patterns capture the digits without the sign, so always divide.
    """
    nums = {}

    def grab(pat, name, idx=0):
        m = re.findall(pat, text)
        if len(m) > idx:
            nums[name] = float(m[idx]) / 100.0

    grab(r"mean ([+-]?\d+\.\d+)%", "bh_mean")
    grab(r"median ([+-]?\d+\.\d+)%", "bh_median")
    m = re.search(r"grid train return: median ([+-]?\d+\.\d+)% best ([+-]?\d+\.\d+)%", text)
    if m:
        nums["grid_train_median"] = float(m.group(1)) / 100.0
        nums["grid_train_best"] = float(m.group(2)) / 100.0
    m = re.search(r"grid test return: median ([+-]?\d+\.\d+)% best ([+-]?\d+\.\d+)%", text)
    if m:
        nums["grid_test_median"] = float(m.group(1)) / 100.0
        nums["grid_test_best"] = float(m.group(2)) / 100.0
    m = re.search(r"rank correlation: ([+-]?\d+\.\d+)", text)
    if m:
        nums["rank_corr"] = float(m.group(1))
    tops = re.findall(
        r"rsi<(\d+) tp=(\d+)% SO=(\d+) step=(\d+)%"
        r" scale=([\d.]+) vol=([\d.]+)\s*\n\s*train ([+-]?\d+\.\d+)%"
        r" \((\d+) trades.*\| test ([+-]?\d+\.\d+)%",
        text,
    )
    nums["top5"] = [
        (int(t[0]), int(t[1]) / 100, int(t[2]), int(t[3]) / 100, float(t[4]), float(t[5]),
         float(t[6]) / 100, int(t[7]), float(t[8]) / 100)
        for t in tops[:5]
    ]
    m = re.search(r"share of ALL configs with positive test return: (\d+)%", text)
    if m:
        nums["frac_pos"] = float(m.group(1)) / 100.0
    return nums


def run_sim(archive_root, fee=0.005, slippage_bps=0.0, grid=GRID):
    coins = loader.load_archive(archive_root, "ONE_DAY")
    rsi_map = {p: sim_mod.rsi(a[:, 4]) for p, a in coins.items()}
    out = []
    for cfg in grid:
        tr = sim_mod.evaluate(coins, rsi_map, cfg, *TR, fee=fee, slippage_bps=slippage_bps)
        te = sim_mod.evaluate(coins, rsi_map, cfg, *TE, fee=fee, slippage_bps=slippage_bps)
        out.append((cfg, tr, te))
    out.sort(key=lambda x: x[1]["ret"], reverse=True)
    rets_tr = np.array([r[1]["ret"] for r in out])
    rets_te = np.array([r[2]["ret"] for r in out])
    bh_mean, bh_median = sim_mod.buy_and_hold(coins, *TR, fee=fee)
    return {
        "bh_mean": bh_mean,
        "bh_median": bh_median,
        "grid_train_median": float(np.median(rets_tr)),
        "grid_train_best": float(rets_tr.max()),
        "grid_test_median": float(np.median(rets_te)),
        "grid_test_best": float(rets_te.max()),
        "rank_corr": float(np.corrcoef(np.argsort(np.argsort(rets_tr)), np.argsort(np.argsort(rets_te)))[0, 1]),
        "top5": [
            (cfg[0], cfg[1], cfg[2], cfg[3], cfg[4], cfg[5], tr["ret"], tr["trades"], te["ret"])
            for cfg, tr, te in out[:5]
        ],
        "frac_pos": float(np.mean(rets_te > 0)),
    }


def compare(archive_root, fee=0.005, slippage_bps=0.0):
    """Run both implementations; return (ok, report_lines)."""
    with tempfile.TemporaryDirectory() as tmp:
        n = write_quick_dca_csv(archive_root, Path(tmp) / "candles_export.csv")
        ref = parse_quick_dca(run_quick_dca(tmp))
    got = run_sim(archive_root, fee=fee, slippage_bps=slippage_bps)
    lines = [f"rows adapted: {n}"]
    ok = True
    # Per-metric tolerances account for quick_dca.py's print rounding:
    # aggregates print at 0.1% (TOL covers float dust), rank_corr at 2dp
    # and frac_pos as whole percents, so those two need print-precision tol.
    tols = {"rank_corr": 0.01, "frac_pos": 0.01}
    for key in ("bh_mean", "bh_median", "grid_train_median", "grid_train_best",
                "grid_test_median", "grid_test_best", "rank_corr", "frac_pos"):
        a, b = ref.get(key), got.get(key)
        tol = tols.get(key, TOL)
        match = a is not None and abs(a - b) <= tol
        ok = ok and match
        lines.append(f"{key}: quick_dca={a} sim={b} {'OK' if match else 'DIFF'}")
    rt, gt = ref.get("top5", []), got["top5"]
    match = (
        len(rt) == len(gt) == 5
        and all(r[:6] == g[:6] for r, g in zip(rt, gt))
        and all(abs(r[6] - g[6]) <= TOL and abs(r[8] - g[8]) <= TOL for r, g in zip(rt, gt))
    )
    ok = ok and match
    lines.append(f"top5 cfgs+returns match: {'OK' if match else 'DIFF'}")
    return ok, lines


def main(argv):
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("archive", help="archive root containing ONE_DAY/")
    ap.add_argument("--fee", type=float, default=0.005)
    ap.add_argument("--slippage-bps", type=float, default=0.0)
    args = ap.parse_args(argv)
    ok, lines = compare(args.archive, fee=args.fee, slippage_bps=args.slippage_bps)
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
