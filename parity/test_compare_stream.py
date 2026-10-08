"""The shadow-stream comparator's pure comparison logic
(deployment/rust/compare_stream.py)."""

import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "compare_stream", Path(__file__).resolve().parents[1] / "deployment" / "rust" / "compare_stream.py"
)
cs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cs)


def candle(start, **over):
    c = {"v": 2, "s": start, "o": "1", "h": "2", "l": "0.5", "c": "1.5", "q": "3", "n": 4, "x": False, "xn": 0,
         "xt": 0}
    c.update(over)
    return json.dumps(c)


def test_identical_histories_match_fully():
    entries = [candle(60), candle(120)]
    r = cs.compare_series(entries, list(entries))
    assert (r["overlap"], r["match"], r["mismatch"]) == (2, 2, {})


def test_only_the_overlap_is_compared_and_holes_inside_it_are_counted():
    py = [candle(0), candle(60), candle(180)]
    rs = [candle(60), candle(120), candle(180), candle(240)]
    r = cs.compare_series(py, rs)
    assert r["overlap"] == 2
    assert r["python_only_in_overlap"] == 0
    assert r["rust_only_in_overlap"] == 1  # 120 lies between the shared 60 and 180


def test_differences_are_classified_by_first_cause():
    py = [candle(0), candle(60), candle(120), candle(180), candle(240)]
    rs = [candle(0, x=True, n=0), candle(60, n=5), candle(120, q="3.0"), candle(180, c="1.6"),
          candle(240, xt=1)]
    r = cs.compare_series(py, rs)
    assert r["mismatch"] == {"synthetic_vs_real": 1, "trade_count": 1, "volume": 1, "price": 1, "metadata": 1}
    assert r["match"] == 0


def test_market_values_are_scored_separately_from_trade_metadata():
    # Canonical REST candles carry n=0; identical prices still agree on OHLCV.
    r = cs.compare_series([candle(0, n=0), candle(60, n=0, c="9")], [candle(0, n=7), candle(60, n=7)])
    assert (r["match"], r["ohlcv_match"]) == (0, 1)
    assert r["mismatch"] == {"trade_count": 2}


def test_decimal_formatting_differences_are_mismatches():
    # "3" vs "3.0" is value-equal but the encoded history must be identical.
    r = cs.compare_series([candle(0, q="3")], [candle(0, q="3.0")])
    assert r["mismatch"] == {"volume": 1}


def test_undecodable_entries_are_skipped():
    r = cs.compare_series(["garbage", candle(0)], [candle(0), "{}"])
    assert (r["python"], r["rust"], r["match"]) == (1, 1, 1)


def test_summary_aggregates_per_timeframe_with_bounded_examples():
    per = {
        ("ETH-USD", "ONE_MINUTE"): cs.compare_series([candle(0), candle(60)], [candle(0), candle(60, c="9")]),
        ("BTC-USD", "ONE_MINUTE"): cs.compare_series([candle(0)], [candle(0)]),
        ("ETH-USD", "FIVE_MINUTE"): cs.compare_series([], []),
    }
    s = cs.summarize(per, examples=1)
    one = s["ONE_MINUTE"]
    assert (one["series"], one["overlap"], one["match"], one["match_pct"]) == (2, 3, 2, 66.667)
    assert one["ohlcv_match_pct"] == 66.667
    assert one["mismatch"] == {"price": 1} and len(one["examples"]) == 1
    assert s["FIVE_MINUTE"]["match_pct"] is None


def test_canonical_only_keeps_rest_finalized_candles():
    # Canonical = synthetic=false AND n=0 (REST-finalized ONE_MINUTE).
    py = [candle(0, x=False, n=0), candle(60, x=False, n=5),
          candle(120, x=True, n=0), candle(180, x=False, n=0)]
    rs = [candle(0, x=False, n=0), candle(60, x=False, n=3),
          candle(120, x=True, n=0), candle(180, x=False, n=0)]
    r = cs.compare_series(py, rs, canonical_only=True)
    assert (r["python"], r["rust"], r["overlap"], r["match"]) == (2, 2, 2, 2)


def test_canonical_only_is_off_by_default():
    py = [candle(0, x=False, n=0), candle(60, x=False, n=5)]
    rs = [candle(0, x=False, n=0), candle(60, x=False, n=3)]
    assert cs.compare_series(py, rs)["overlap"] == 2
    assert cs.compare_series(py, rs, canonical_only=False)["overlap"] == 2


def test_canonical_only_with_no_canonical_overlap():
    r = cs.compare_series([candle(0, x=False, n=5)], [candle(0, x=False, n=0)],
                          canonical_only=True)
    assert (r["python"], r["rust"], r["overlap"]) == (0, 1, 0)
