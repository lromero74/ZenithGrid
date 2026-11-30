"""Archive loader for the quant candle replay simulator (M0: daily only).

Reads the resumable csv.gz archive
``<root>/<TIMEFRAME>/<PRODUCT>.csv.gz`` with header
``start,open,high,low,close,volume`` into per-product float64 arrays,
sorted by bar start. No network, no app imports: stdlib + numpy only.
"""

import gzip
from pathlib import Path

import numpy as np

COLUMNS = ("start", "open", "high", "low", "close", "volume")


def _parse_row(line):
    parts = line.strip().split(",")
    if len(parts) != 6:
        return None
    try:
        return tuple(float(x) for x in parts)
    except ValueError:
        return None


def load_archive(root, timeframe, min_bars=60):
    """Load one timeframe of the archive.

    Returns {product_id: float64 (n, 6) array} for files with at least
    ``min_bars`` valid rows, sorted by bar start. Unreadable files,
    malformed rows and short series are skipped (counted, never fatal).
    """
    root = Path(root) / timeframe
    coins = {}
    if not root.is_dir():
        return coins
    for path in sorted(root.glob("*.csv.gz")):
        product = path.name[:-7] if path.name.endswith(".csv.gz") else path.stem
        try:
            with gzip.open(path, "rt") as fh:
                header = fh.readline()
                if not header or header.strip().split(",") != list(COLUMNS):
                    continue
                rows = []
                for line in fh:
                    row = _parse_row(line)
                    if row is not None:
                        rows.append(row)
        except (OSError, EOFError):
            continue
        if len(rows) < min_bars:
            continue
        arr = np.array(rows, dtype=np.float64)
        arr = arr[arr[:, 0].argsort(kind="stable")]
        coins[product] = arr
    return coins


def higher_tf_usable(higher_start, higher_seconds, t):
    """A higher-timeframe bar is usable at lower-TF time ``t`` only after it
    closes: the bar covers [higher_start, higher_start + higher_seconds),
    so ``t`` must reach (not just touch the inside of) its end."""
    return t >= higher_start + higher_seconds


def sample_at(bars, higher_seconds, t):
    """Close of the latest fully-closed higher-TF bar at time ``t``.

    ``bars`` is a (n, 6) array as returned by load_archive. Returns NaN
    when no bar has closed yet — callers must not use NaN values.
    """
    best = float("nan")
    for row in bars:
        if row[0] + higher_seconds <= t:
            best = float(row[4])
        else:
            break
    return best
