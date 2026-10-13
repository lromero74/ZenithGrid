"""Golden fixture for indicator math, generated from the authoritative Python
IndicatorCalculator (rule 13: Python is authoritative; the Rust port in
backend-rs/src/engine/indicators.rs must reproduce these outputs bit-for-bit).

Run: backend/venv/bin/python3 parity/golden/gen_indicators.py  (rewrites indicators.json)
parity/test_golden_fixtures.py fails if the committed fixture drifts from Python.
Python's sum() is compensated (Neumaier) from 3.12; the fixture is generated on
the interpreter running this script (3.12+ expected, same as prod).
"""

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
OUT = Path(__file__).with_name("indicators.json")

STANDARD = ["rsi_14", "macd_12_26_9", "sma_20", "ema_20", "bb_upper_20_2", "stoch_k_14_3", "volume_rsi_14", "atr_14",
            "vwap", "gap_fill_pct", "price", "volume"]
VARIANTS = ["rsi_2", "rsi_7", "macd_5_35_5", "macd_26_12_9", "sma_5", "sma_50", "ema_9", "ema_200",
            "bb_lower_10_1.5", "bb_middle_20_2.0", "bb_upper_5_3", "stoch_d_5_5", "stoch_k_14_1", "volume_rsi_5",
            "atr_1", "atr_7", "atr_0", "atr_-3", "unknown", "macd_12_26", "bb_upper_20", "stoch_k_14", "vwap_x"]
ERRORS = ["rsi_x", "rsi_", "rsi_0", "sma_0", "ema_0", "macd_signal_12_26_9", "macd_12_26_0", "bb_upper_x_2",
          "bb_upper_20_abc", "stoch_k_a_3", "stoch_k_14_0", "volume_rsi_", "atr_x"]
LENGTHS = [0, 1, 2, 3, 4, 5, 10, 14, 15, 16, 20, 21, 22, 26, 27, 34, 35, 36, 40, 80]


def walk(rng, n, start=100.0, vol=0.02, volume_scale=1000.0, synthetic=False):
    candles, price = [], start
    for _ in range(n):
        o = price
        c = max(1e-9, o * (1 + rng.gauss(0, vol)))
        h = max(o, c) * (1 + abs(rng.gauss(0, vol / 2)))
        low = min(o, c) * (1 - abs(rng.gauss(0, vol / 2)))
        candle = {"open": o, "high": h, "low": low, "close": c, "volume": rng.random() * volume_scale}
        if synthetic and rng.random() < 0.3:
            candle["_synthetic"] = True
        if synthetic and rng.random() < 0.3:
            candle["_synthetic_total"] = rng.choice([1, 3, 5])
            candle["_synthetic_count"] = rng.choice([0, 1, 2, 5])
        candles.append(candle)
        price = c
    return candles


def flat(n, p=100.0, v=10.0):
    return [{"open": p, "high": p, "low": p, "close": p, "volume": v} for _ in range(n)]


def crafted(rng):
    out = {}
    for n in (5, 30, 60):
        out[f"flat{n}"] = flat(n)
        out[f"flat_zero_vol{n}"] = flat(n, v=0.0)
        up = [{"open": 1 + i, "high": 2 + i, "low": 0.5 + i, "close": 1.5 + i, "volume": float(i)} for i in range(n)]
        out[f"up{n}"] = up
        out[f"down{n}"] = [dict(c, close=1000 - c["close"], high=1001 - c["low"], low=999 - c["high"]) for c in up]
        gaps = walk(rng, n)
        for i in range(0, n, 7):
            gaps[i]["close"] *= 3.0
            gaps[i]["high"] = max(gaps[i]["high"], gaps[i]["close"])
        out[f"gaps{n}"] = gaps
        out[f"big{n}"] = [{"open": 1e150, "high": 2e150, "low": 5e149, "close": 1e150 * (1 + 0.01 * (i % 5)),
                           "volume": 1e100} for i in range(n)]
        out[f"tiny{n}"] = [{"open": 1e-150, "high": 2e-150, "low": 5e-151, "close": 1e-150 * (1 + 0.01 * (i % 5)),
                            "volume": 1e-100} for i in range(n)]
        out[f"ints{n}"] = [{"open": 10, "high": 12 + i % 3, "low": 9, "close": 10 + (i * 7) % 5, "volume": 1 + i % 4}
                           for i in range(n)]
        out[f"synthetic{n}"] = walk(rng, n, synthetic=True)
        out[f"one_sided_rsi{n}"] = [dict(c, close=100.0 + (i % 2) * 0.0) for i, c in enumerate(flat(n))]
    return out


def calc_cases(rng):
    from app.indicators.indicator_calculator import IndicatorCalculator

    calc = IndicatorCalculator()
    series = []
    for n in LENGTHS:
        for vol in (0.005, 0.03):
            series.append(walk(rng, n, start=rng.choice([0.0001, 1.0, 100.0, 65000.0]), vol=vol))
    series += list(crafted(rng).values())
    cases = []

    def add(candles, required, prev):
        case = {"candles": candles, "required": sorted(required), "calculate_previous": prev}
        try:
            case["expected"] = calc.calculate_all_indicators(candles, set(required), calculate_previous=prev)
        except Exception as e:  # Python raises -> Rust must return Err
            case["error"] = type(e).__name__
        cases.append(case)

    for candles in series:
        for prev in (False, True):
            add(candles, STANDARD, prev)
        add(candles, rng.sample(VARIANTS, 8), rng.random() < 0.5)
    for key in ERRORS:
        for n in (1, 2, 30):
            add(walk(rng, n), [key, "rsi_14"], False)
    for key in VARIANTS:
        add(walk(rng, 40), [key], True)
    return cases


def fn_cases(rng):
    from app.indicators.indicator_calculator import IndicatorCalculator

    calc = IndicatorCalculator()
    cases = []

    def add(name, args, fn):
        case = {"fn": name, "args": args}
        try:
            r = fn(**args)
            case["expected"] = list(r) if isinstance(r, tuple) else r
        except Exception as e:
            case["error"] = type(e).__name__
        cases.append(case)

    for n in (0, 1, 2, 3, 5, 14, 15, 16, 30, 40, 80):
        for scale in (1.0, 1e-8, 1e6):
            closes = [c["close"] * scale for c in walk(rng, n)]
            highs = [c["high"] * scale for c in walk(rng, n)]
            lows = [min(h, c) * 0.99 for h, c in zip(highs, closes)]
            vols = [c["volume"] for c in walk(rng, n)]
            for p in (0, 1, 2, 3, 5, 14, 20, 26):
                add("rsi", {"prices": closes, "period": p}, calc.calculate_rsi)
                add("sma", {"prices": closes, "period": p}, calc.calculate_sma)
                add("ema", {"prices": closes, "period": p}, calc.calculate_ema)
                add("atr", {"highs": highs, "lows": lows, "closes": closes, "period": p}, calc.calculate_atr)
                if p > 0:
                    add("bb", {"prices": closes, "period": p, "std_dev": 2.0}, calc.calculate_bollinger_bands)
            for f, s, g in ((12, 26, 9), (5, 35, 5), (26, 12, 9), (3, 3, 3), (1, 2, 1), (12, 26, 0)):
                add("macd", {"prices": closes, "fast_period": f, "slow_period": s, "signal_period": g},
                    calc.calculate_macd)
            for k, d in ((14, 3), (5, 5), (14, 1), (3, 10), (1, 1), (14, 0)):
                add("stoch", {"highs": highs, "lows": lows, "closes": closes, "k_period": k, "d_period": d},
                    calc.calculate_stochastic)
            add("vwap", {"highs": highs, "lows": lows, "closes": closes, "volumes": vols}, calc.calculate_vwap)
            add("vwap", {"highs": highs, "lows": lows, "closes": closes, "volumes": [0.0] * n}, calc.calculate_vwap)
            add("vwap", {"highs": highs, "lows": lows, "closes": closes, "volumes": vols[:-1]}, calc.calculate_vwap)
    # RSI with zero losses / zero gains and flat series
    for series in ([1.0 + i for i in range(20)], [100.0 - i for i in range(20)], [5.0] * 20):
        add("rsi", {"prices": series, "period": 14}, calc.calculate_rsi)
    return cases


def extract_cases():
    from app.indicators.indicator_calculator import IndicatorCalculator

    calc = IndicatorCalculator()

    def cond(ind, params=None, **kw):
        c = {"indicator": ind}
        if params is not None:
            c["indicator_params"] = params
        c.update(kw)
        return c

    groups = [
        {"conditions": [cond("rsi", {"period": 14}), cond("price"), cond("volume")]},
        {"conditions": [cond("rsi"), cond("macd"), cond("macd_signal", {"fast_period": 5}), cond("sma"),
                        cond("ema", {"period": 9})]},
        {"conditions": [cond("bollinger_upper"), cond("bollinger_lower", {"period": 10, "std_dev": 1.5}),
                        cond("bollinger_middle", {"std_dev": 2.0})]},
        {"conditions": [cond("stochastic_k"), cond("stochastic_d", {"k_period": 5, "d_period": 5}),
                        cond("volume_rsi", {"period": 7}), cond("atr", {"period": 14}), cond("nope")]},
        {"conditions": [cond("price", value_type="indicator", compare_indicator="sma",
                             compare_indicator_params={"period": 50}),
                        cond("rsi", value_type="indicator", compare_indicator="ema"),
                        cond("rsi", value_type="indicator"),
                        cond("rsi", value_type="value", compare_indicator="sma")]},
        {"conditions": [cond("sma", {"period": "20"}), cond("sma", {"period": 20.0}), cond("sma", {"period": 1e16}),
                        cond("sma", {"period": 1e-5}), cond("sma", {"period": 0.5}), cond("sma", {"period": True}),
                        cond("sma", {"period": None}), cond("ema", {"period": -3})]},
        {"conditions": [cond("rsi", {"period": 2})],
         "sub_groups": [{"conditions": [cond("rsi", {"period": 3})], "sub_groups": [{"conditions": [cond("sma")]}]},
                        {"conditions": []}]},
        {},
    ]
    cases = []
    for i, g in enumerate(groups):
        other = groups[(i + 1) % len(groups)]
        for cfg in ({"buy_conditions": g}, {"sell_conditions": g}, {"buy_conditions": g, "sell_conditions": other}):
            case = {"config": cfg}
            try:
                case["expected"] = sorted(calc.extract_required_indicators(cfg))
            except Exception as e:
                case["error"] = type(e).__name__
            cases.append(case)
    cases.append({"config": {}, "expected": []})
    cases.append({"config": {"other": 1}, "expected": []})
    cases.append({"config": {"buy_conditions": {"conditions": [cond("rsi", {"period": 14})]}, "sell_conditions": {}},
                  "expected": ["rsi_14"]})
    return cases


def main():
    rng = random.Random(20261012)
    data = {"calc": calc_cases(rng), "fn": fn_cases(rng), "extract": extract_cases()}
    # sort_keys: IndicatorCalculator populates its result dict by iterating the
    # required_indicators set, so key order varies with PYTHONHASHSEED. Dump in
    # sorted order so the fixture is byte-identical regardless of hash seed.
    OUT.write_text(json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n")
    print(f"wrote {len(data['calc'])} calc / {len(data['fn'])} fn / {len(data['extract'])} extract cases "
          f"to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
