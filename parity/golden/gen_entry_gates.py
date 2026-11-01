"""Generate Rust entry-gate parity vectors from the Python source of truth."""

import asyncio
import json
import logging
import os
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("JWT_SECRET_KEY", "parity-golden-test-only-not-for-production")
logging.disable(logging.CRITICAL)

from app.utils import entry_gates  # noqa: E402

OUT = Path(__file__).with_name("entry_gates.json")
RANDOM_OUT = Path(__file__).with_name("entry_gates_random.json")
RANDOM_SEED = 7319
RANDOM_CASES = 300
NOW = 1_800_000_000
MIDNIGHT = NOW - (NOW % 86400)


def fixed_utcnow():
    return datetime(2027, 1, 15, 12, 0, tzinfo=timezone.utc)


def fixed_utcnow_epoch():
    return NOW


entry_gates.utcnow = fixed_utcnow
entry_gates.utcnow_epoch = fixed_utcnow_epoch


def candle(start, volume, high=10.0, low=10.0, close=10.0):
    return {"start": start, "volume": volume, "high": high, "low": low, "close": close}


class StubExchange:
    def __init__(self, vector):
        self.vector = vector

    async def get_product_stats(self, _product_id):
        stats = self.vector.get("stats", {"quote_volume_24h": 250.0})
        if "error" in stats:
            raise RuntimeError(stats["error"])
        return stats

    async def get_candles(self, _product_id, _start, _end, _granularity):
        candles = self.vector.get("daily_candles", [])
        if isinstance(candles, dict) and "error" in candles:
            raise RuntimeError(candles["error"])
        return candles

    async def get_product_book(self, _product_id, limit=5):
        del limit
        book = self.vector.get("book", {"bids": [{"price": 99.5}], "asks": [{"price": 100.5}]})
        if "error" in book:
            raise RuntimeError(book["error"])
        return book


def vectors():
    starts = [MIDNIGHT - (k + 1) * 86400 for k in range(7)]
    seven_days_with_zeroes = [candle(start, 0.0 if i < 4 else 20.0) for i, start in enumerate(starts)]
    five_usable_days = [candle(start, 20.0) for start in starts[:4]] + [
        candle(starts[4], -1.0), candle(starts[5], -1.0), candle(starts[6], -1.0)
    ]
    exactly_five_usable_days = [candle(start, 20.0) for start in starts[:5]] + [
        candle(starts[5], -1.0), candle(starts[6], -1.0)
    ]
    return [
        {"name": "volume_above_threshold", "config": {"min_daily_volume": 100}, "is_paper": True},
        {"name": "volume_at_threshold_passes", "config": {"min_daily_volume": 250}, "is_paper": True},
        {"name": "volume_below_threshold", "config": {"min_daily_volume": 300}, "is_paper": True},
        {"name": "padded_threshold_string_parses", "config": {"min_daily_volume": " 250 "}, "is_paper": True},
        {"name": "underscore_threshold_string_parses", "config": {"min_daily_volume": "1_0"}, "is_paper": True},
        {"name": "unicode_digit_threshold_parses", "config": {"min_daily_volume": "٢٥٠"}, "is_paper": True},
        {"name": "fullwidth_digit_threshold_parses", "config": {"min_daily_volume": "２５０"}, "is_paper": True},
        {"name": "mathematical_digit_threshold_parses", "config": {"min_daily_volume": "𝟚𝟝𝟘"}, "is_paper": True},
        {"name": "non_ascii_whitespace_threshold_parses", "config": {"min_daily_volume": " 250　"}, "is_paper": True},
        {
            "name": "padded_stat_string_parses",
            "config": {"min_daily_volume": 100}, "is_paper": True,
            "stats": {"quote_volume_24h": " 250 "},
        },
        {
            "name": "underscore_stat_string_parses",
            "config": {"min_daily_volume": 1}, "is_paper": True,
            "stats": {"quote_volume_24h": "1_0"},
        },
        {
            "name": "null_stat_is_missing",
            "config": {"min_daily_volume": 1}, "is_paper": True,
            "stats": {"quote_volume_24h": None},
        },
        {"name": "stats_failure_fails_closed", "config": {"min_daily_volume": 100}, "stats": {"error": "offline"}},
        {"name": "invalid_volume_threshold_fails_closed", "config": {"min_daily_volume": "NaN"}, "is_paper": True},
        {"name": "infinity_threshold_repr", "config": {"min_daily_volume": "Infinity"}, "is_paper": True},
        {
            "name": "repr_string_quotes_and_escapes",
            "config": {"min_daily_volume": "can't\\say\n"}, "is_paper": True,
        },
        {"name": "repr_list", "config": {"min_daily_volume": [1, "x"]}, "is_paper": True},
        {"name": "repr_dict", "config": {"min_daily_volume": {"key": "value", "n": 2}}, "is_paper": True},
        {
            "name": "invalid_spread_threshold_fails_closed",
            "config": {"min_daily_volume": 100, "max_entry_spread_pct": "bad"},
            "is_paper": True,
        },
        {
            "name": "real_account_blocked_without_threshold",
            "config": {"allow_unrestricted_volume": False},
            "is_paper": False,
        },
        {"name": "paper_account_unrestricted_counterpart", "config": {}, "is_paper": True},
        {"name": "unknown_paper_flag_skips_safeguard", "config": {}},
        {
            "name": "real_account_allow_unrestricted_counterpart",
            "config": {"allow_unrestricted_volume": True},
            "is_paper": False,
        },
        {
            "name": "seven_day_median_counts_zero_volume_days",
            "config": {"min_daily_volume": 1, "volume_gate_use_7d_median": True},
            "is_paper": True, "daily_candles": seven_days_with_zeroes,
        },
        {
            "name": "median_requires_five_usable_days",
            "config": {"min_daily_volume": 1, "volume_gate_use_7d_median": True},
            "is_paper": True, "daily_candles": five_usable_days,
        },
        {
            "name": "median_history_failure_fails_closed",
            "config": {"min_daily_volume": 1, "volume_gate_use_7d_median": True},
            "is_paper": True, "daily_candles": {"error": "offline"},
        },
        {
            "name": "median_accepts_five_usable_days",
            "config": {"min_daily_volume": 1, "volume_gate_use_7d_median": True},
            "is_paper": True, "daily_candles": exactly_five_usable_days,
        },
        {
            "name": "spread_above_maximum_blocks",
            "config": {"max_entry_spread_pct": 2.0}, "is_paper": True,
            "book": {"bids": [{"price": 98.9}], "asks": [{"price": 101.1}]},
        },
        {
            "name": "spread_at_maximum_passes",
            "config": {"max_entry_spread_pct": 2.0}, "is_paper": True,
            "book": {"bids": [{"price": 99.0}], "asks": [{"price": 101.0}]},
        },
        {
            "name": "padded_spread_string_parses",
            "config": {"max_entry_spread_pct": " 2.0 "}, "is_paper": True,
            "book": {"bids": [{"price": 99.0}], "asks": [{"price": 101.0}]},
        },
        {
            "name": "underscore_spread_string_parses",
            "config": {"max_entry_spread_pct": "2_0"}, "is_paper": True,
            "book": {"bids": [{"price": 99.0}], "asks": [{"price": 101.0}]},
        },
        {
            "name": "padded_candle_volume_parses",
            "config": {"min_daily_volume": 100, "volume_gate_use_7d_median": True},
            "is_paper": True,
            "daily_candles": [
                candle(start, " 2_0 " if index == 0 else "20")
                for index, start in enumerate(starts)
            ],
        },
        {
            "name": "spread_book_failure_fails_closed",
            "config": {"max_entry_spread_pct": 2.0}, "is_paper": True,
            "book": {"error": "unavailable"},
        },
    ]


def repr_vectors():
    values = [
        None, True, False, 0, -12, 1.0, 1e-9, 1e-5, 1e-4, 1e15, 1e16,
        "plain", "can't", 'a"b', "both'\"quotes", "slash\\line\n\t\r\x01",
        [], {}, [None, True, "x"], {"a": 1, "b": "it's"},
    ]
    cases = [{"value": value, "expected": repr(value)} for value in values]
    for text in ("inf", "-inf", "nan", "-nan"):
        cases.append({"float_text": text, "expected": repr(float(text))})
    return cases


def random_vectors():
    rng = random.Random(RANDOM_SEED)
    numeric = [None, 0, 0.0, -1, 1, 10, 250.0, 1e-9, 1e16, True, False]
    strings = ["", "abc", " 250 ", "1_0", "+5", "-Infinity", "nan", "1e1_0", "٢٥٠"]
    invalid = ["not 'numeric'\\text\n", [], {}, [1, "x"], {"key": "value"}]
    values = numeric + strings + invalid

    def choice():
        return rng.choice(values)

    results = []
    for index in range(RANDOM_CASES):
        config = {}
        if rng.random() < 0.75:
            config["min_daily_volume"] = choice()
        if rng.random() < 0.55:
            config["max_entry_spread_pct"] = choice()
        if rng.random() < 0.5:
            config["volume_gate_use_7d_median"] = rng.choice([True, False, None, "yes", 0, 1])
        if rng.random() < 0.5:
            config["allow_unrestricted_volume"] = rng.choice([True, False, None, "yes", 0, 1])
        vector = {
            "name": f"random_{index:03d}",
            "product_id": f"RANDOM{index}-USD",
            "config": config,
            "now_epoch": NOW,
            "evaluated_at_utc": "2027-01-15T12:00:00+00:00",
        }
        if rng.random() < 0.8:
            vector["is_paper"] = rng.choice([True, False])
        if rng.random() < 0.85:
            quote = choice()
            vector["stats"] = {"quote_volume_24h": quote}
        if rng.random() < 0.8:
            vector["daily_candles"] = [
                candle(MIDNIGHT - day * 86400, choice(), rng.choice([10, "bad", None]), 10, 10)
                for day in range(1, rng.randint(1, 9))
            ]
        if rng.random() < 0.8:
            vector["book"] = {
                "bids": [{"price": rng.choice([99.5, 100, 0, -1, " 99 ", "bad"])}],
                "asks": [{"price": rng.choice([100.5, 101, 0, -1, "1_01", "bad"])}],
            }
        results.append(vector)
    return results


async def evaluate(vector):
    exchange = StubExchange(vector)
    blocked, reason, audit = await entry_gates.evaluate_entry_volume_gate(
        exchange,
        vector["product_id"],
        vector["config"],
        is_paper=vector.get("is_paper"),
    )
    return {"blocked": blocked, "reason": reason, "audit": audit}


def main():
    results = []
    for vector in vectors():
        vector["product_id"] = f"{vector['name'].upper().replace('_', '')}-USD"
        vector["now_epoch"] = NOW
        vector["evaluated_at_utc"] = "2027-01-15T12:00:00+00:00"
        expected = asyncio.run(evaluate(vector))
        if vector["name"] == "spread_at_maximum_passes":
            # Exactly 2% requires bid=99 and ask=101; keep the boundary explicit.
            vector["book"] = {"bids": [{"price": 99.0}], "asks": [{"price": 101.0}]}
            expected = asyncio.run(evaluate(vector))
        results.append({"input": vector, "expected": expected})
    OUT.write_text(
        json.dumps({"cases": results, "repr_cases": repr_vectors()}, indent=2, sort_keys=True) + "\n"
    )
    random_results = []
    for vector in random_vectors():
        try:
            expected = asyncio.run(evaluate(vector))
            json.dumps(expected, allow_nan=False)
        except Exception as exc:
            random_results.append({"input": vector, "oracle_exception": f"{type(exc).__name__}: {exc}"[:160]})
        else:
            random_results.append({"input": vector, "expected": expected})
    RANDOM_OUT.write_text(
        json.dumps({"seed": RANDOM_SEED, "cases": random_results}, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    main()
