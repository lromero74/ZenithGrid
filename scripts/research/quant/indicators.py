"""Vectorized technical indicators for the quant simulator (M1).

Wilder-style running computations over numpy arrays. RSI matches the
quick_dca.py family bit-for-bit (same recurrence AND the same 50.0
warmup fill — the sim's entry logic depends on it); the other
indicators use NaN warmup. Stdlib + numpy only.
"""

import numpy as np


def rsi(close, n=14):
    d = np.diff(close, prepend=close[0])
    up, dn = np.clip(d, 0, None), np.clip(-d, 0, None)
    out = np.full(len(close), 50.0)
    au = ad = 0.0
    for i in range(len(close)):
        if i < n:
            au += up[i] / n
            ad += dn[i] / n
            continue
        au = (au * (n - 1) + up[i]) / n
        ad = (ad * (n - 1) + dn[i]) / n
        out[i] = 100.0 if ad == 0 else 100 - 100 / (1 + au / ad)
    return out


def sma(values, n):
    """Simple moving average; first n-1 entries are NaN."""
    values = np.asarray(values, dtype=float)
    out = np.full(len(values), np.nan)
    if len(values) >= n:
        kernel = np.ones(n) / n
        out[n - 1:] = np.convolve(values, kernel, mode="valid")
    return out


def ema(values, n):
    """Exponential moving average (k = 2/(n+1)), seeded with the SMA of the
    first n values; first n-1 entries are NaN."""
    values = np.asarray(values, dtype=float)
    out = np.full(len(values), np.nan)
    if len(values) >= n:
        k = 2.0 / (n + 1.0)
        out[n - 1] = float(np.mean(values[:n]))
        for i in range(n, len(values)):
            out[i] = values[i] * k + out[i - 1] * (1.0 - k)
    return out


def macd(close, fast=12, slow=26, signal=9):
    """MACD line, signal line, histogram. Zeros until the slow leg warms up."""
    close = np.asarray(close, dtype=float)
    fast_e, slow_e = ema(close, fast), ema(close, slow)
    line = fast_e - slow_e
    valid = slow - 1
    sig = np.full(len(close), np.nan)
    if len(close) > valid:
        k = 2.0 / (signal + 1.0)
        seed = float(np.nanmean(line[valid:valid + signal]))
        sig[valid] = seed
        for i in range(valid + 1, len(close)):
            sig[i] = line[i] * k + sig[i - 1] * (1.0 - k)
    return line, sig, line - sig


def atr(high, low, close, n=14):
    """Wilder's ATR. First bar's TR is high-low (no previous close)."""
    high = np.asarray(high, dtype=float)
    low = np.asarray(low, dtype=float)
    close = np.asarray(close, dtype=float)
    prev = np.empty_like(close)
    prev[0] = close[0]
    prev[1:] = close[:-1]
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev), np.abs(low - prev)))
    out = np.full(len(close), np.nan)
    if len(close) >= n:
        out[n - 1] = float(np.mean(tr[:n]))
        for i in range(n, len(close)):
            out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out
