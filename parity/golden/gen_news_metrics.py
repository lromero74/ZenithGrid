"""Golden fixture for the market-metric upstream fetchers, generated from the
authoritative Python implementation (backend/app/services/market_metrics_service.py).

Each case replays recorded upstream responses (crafted from each API's
documented response shape; no network) through Python's real fetch_*
function with the HTTP session mocked and the clock frozen, and records the
cache JSON Python would save, the metric_snapshots rows it would record, the
URLs it requested, or that it raised. backend-rs/tests/golden_news_metrics.rs
replays the same recordings through the Rust port and must match exactly.

Run: backend/venv/bin/python3 parity/golden/gen_news_metrics.py  (rewrites news_metrics.json)
"""

import asyncio
import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

# Python's fear/greed timestamp and RSI window use host-local time; pin UTC so
# the fixture is host-independent (the Rust test pins UTC too).
os.environ["TZ"] = "UTC"
time.tzset()

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

# Golden harness: fixed test-only JWT (silences the default-secret warning)
# and no log output — fixtures compare JSON only, so every run is stderr-quiet.
os.environ.setdefault("JWT_SECRET_KEY", "parity-golden-test-only-not-for-production")
logging.disable(logging.CRITICAL)
OUT = Path(__file__).with_name("news_metrics.json")

from app.services import market_metrics_service as mod  # noqa: E402

NOW = datetime(2026, 10, 12, 12, 0, 0, 123456)

FUNCS = {
    "fear_greed": mod.fetch_fear_greed_index,
    "block_height": mod.fetch_btc_block_height,
    "us_debt": mod.fetch_us_debt,
    "btc_dominance": mod.fetch_btc_dominance,
    "altseason": mod.fetch_altseason_index,
    "stablecoin_mcap": mod.fetch_stablecoin_mcap,
    "mempool": mod.fetch_mempool_stats,
    "hash_rate": mod.fetch_hash_rate,
    "lightning": mod.fetch_lightning_stats,
    "ath": mod.fetch_ath_data,
    "btc_rsi": mod.fetch_btc_rsi,
}
SAVERS = {
    "fear_greed": "save_fear_greed_cache", "block_height": "save_block_height_cache",
    "us_debt": "save_us_debt_cache", "btc_dominance": "save_btc_dominance_cache",
    "altseason": "save_altseason_cache", "stablecoin_mcap": "save_stablecoin_mcap_cache",
    "mempool": "save_mempool_cache", "hash_rate": "save_hash_rate_cache",
    "lightning": "save_lightning_cache", "ath": "save_ath_cache", "btc_rsi": "save_btc_rsi_cache",
}


class FrozenDT(datetime):
    @classmethod
    def now(cls, tz=None):
        if tz is not None:
            return NOW.replace(tzinfo=timezone.utc).astimezone(tz)
        return NOW


class FakeResponse:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def text(self):
        return self._body

    async def json(self):
        return json.loads(self._body)


class FakeSession:
    def __init__(self, responses, seen):
        self.responses, self.seen = responses, seen

    def get(self, url, timeout=None):
        self.seen.append(url)
        if url not in self.responses:
            raise OSError("no recording for " + url)
        status, body = self.responses[url]
        return FakeResponse(status, body)


def run_case(metric, responses):
    seen, saved, coros = [], [], []

    async def get_session():
        return FakeSession(responses, seen)

    def snap(name, value):
        async def rec():
            coros.append((name, value))
        return rec()

    async def go():
        patches = [
            patch.object(mod, "get_shared_session", get_session),
            patch.object(mod, "utcnow", lambda: NOW),
            patch.object(mod, "utcnow_epoch", lambda: int(NOW.timestamp())),
            patch.object(mod, "datetime", FrozenDT),
            patch.object(mod, SAVERS[metric], lambda d: saved.append(d)),
            patch.object(mod, "record_metric_snapshot", snap),
            patch.object(mod, "_fire_and_forget_metric", lambda c: pending.append(c)),
        ]
        pending = []
        for p in patches:
            p.start()
        try:
            result = await FUNCS[metric]()
            for c in pending:
                await c
            return result
        finally:
            for p in patches:
                p.stop()

    case = {"metric": metric, "responses": {u: list(r) for u, r in responses.items()}}
    try:
        result = asyncio.run(go())
        assert saved and saved[0] == result
        case["expected"] = {"cache": result, "snapshots": [list(c) for c in coros]}
    except Exception as e:  # ExchangeUnavailableError
        case["expected"] = {"error": type(e).__name__}
        assert not saved
    case["urls"] = seen
    return case


def ok(obj):
    return [200, json.dumps(obj)]


def build_cases():
    cases = []

    def add(metric, responses, name):
        c = run_case(metric, responses)
        c["name"] = name
        cases.append(c)

    # --- fear & greed
    fg = "https://api.alternative.me/fng/"
    base = {"value": "25", "value_classification": "Extreme Fear", "timestamp": "1760227200",
            "time_until_update": "43200"}
    add("fear_greed", {fg: ok({"data": [base]})}, "fg happy")
    add("fear_greed", {fg: ok({"data": [{"value": 61, "timestamp": 1760000000}]})}, "fg defaults int fields")
    add("fear_greed", {fg: ok({})}, "fg missing data defaults")
    add("fear_greed", {fg: ok({"data": []})}, "fg empty list")
    add("fear_greed", {fg: [500, "{}"]}, "fg upstream 500")
    add("fear_greed", {fg: [200, "not json"]}, "fg malformed body")
    add("fear_greed", {fg: ok({"data": [{"value": "abc", "timestamp": "1"}]})}, "fg bad value")

    # --- block height
    bh = "https://blockchain.info/q/getblockcount"
    add("block_height", {bh: [200, "850123\n"]}, "bh happy")
    add("block_height", {bh: [500, ""]}, "bh 500")
    add("block_height", {bh: [200, "<html>"]}, "bh malformed")

    # --- us debt
    td = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/debt_to_penny"
          "?sort=-record_date&page[size]=8")
    fred = ("https://api.stlouisfed.org/fred/series/observations"
            "?series_id=GDP&api_key=DEMO_KEY&file_type=json&sort_order=desc&limit=1")
    recs = [{"record_date": f"2026-10-{10 - i:02d}",
             "tot_pub_debt_out_amt": str(38_500_000_000_000.5 - i * 1.0e9 * (1 + i % 3))}
            for i in range(8)]
    gdp = {"observations": [{"date": "2026-04-01", "value": "30485.729"}]}
    add("us_debt", {td: ok({"data": recs}), fred: ok(gdp)}, "debt happy")
    add("us_debt", {td: ok({"data": recs}), fred: [500, "{}"]}, "debt fred 500 fallback")
    add("us_debt", {td: ok({"data": recs}), fred: ok({"observations": [{"value": "."}]})}, "debt fred dot fallback")
    add("us_debt", {td: ok({"data": recs})}, "debt fred unreachable fallback")
    add("us_debt", {td: ok({"data": recs[:1]}), fred: ok(gdp)}, "debt single record default rate")
    flat = [{"record_date": f"2026-10-{10 - i:02d}", "tot_pub_debt_out_amt": "100"} for i in range(4)]
    add("us_debt", {td: ok({"data": flat}), fred: ok(gdp)}, "debt non-positive rates default")
    gap = [{"record_date": "2026-10-10", "tot_pub_debt_out_amt": "200"},
           {"record_date": "2026-10-03", "tot_pub_debt_out_amt": "100"},
           {"record_date": "", "tot_pub_debt_out_amt": "50"}]
    add("us_debt", {td: ok({"data": gap}), fred: ok(gdp)}, "debt gap and blank date")
    add("us_debt", {td: ok({"data": []})}, "debt empty data")
    add("us_debt", {td: [503, ""]}, "debt treasury 503")
    add("us_debt", {td: ok({"data": [{"tot_pub_debt_out_amt": "oops"}]}), fred: ok(gdp)}, "debt malformed amount")

    # --- btc dominance
    g = "https://api.coingecko.com/api/v3/global"
    add("btc_dominance", {g: ok({"data": {"market_cap_percentage": {"btc": 58.123456, "eth": 12.3456},
                                          "total_market_cap": {"usd": 3.9e12}}})}, "dom happy floats")
    add("btc_dominance", {g: ok({"data": {"market_cap_percentage": {"btc": 58, "eth": 12},
                                          "total_market_cap": {"usd": 3900000000000}}})}, "dom ints")
    add("btc_dominance", {g: ok({"data": {}})}, "dom empty data defaults")
    add("btc_dominance", {g: ok({"data": None})}, "dom null data")
    add("btc_dominance", {g: [429, ""]}, "dom 429")

    # --- altseason
    mk = ("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=51"
          "&sparkline=false&price_change_percentage=30d")
    rng = random.Random(7)
    coins = [{"id": "bitcoin", "price_change_percentage_30d_in_currency": 4.567}]
    coins.append({"id": "tether", "price_change_percentage_30d_in_currency": 0.01})
    for i in range(49):
        coins.append({"id": f"alt{i}", "price_change_percentage_30d_in_currency":
                      None if i % 9 == 0 else round(rng.uniform(-10, 20), 3)})
    add("altseason", {mk: ok(coins)}, "alt mixed")
    key30 = "price_change_percentage_30d_in_currency"
    fifty = [{"id": f"a{i}", key30: 5} for i in range(50)]
    add("altseason", {mk: ok([{"id": "bitcoin", key30: -50}] + fifty)}, "alt season")
    add("altseason", {mk: ok([{"id": "bitcoin", key30: 50}] + fifty)}, "alt bitcoin season")
    add("altseason", {mk: ok([{"id": "bitcoin", "price_change_percentage_30d_in_currency": 1}])}, "alt no altcoins")
    eight = [{"id": f"a{i}", key30: 1} for i in range(8)]
    add("altseason", {mk: ok([{"id": "bitcoin"}] + eight)}, "alt btc change missing")
    add("altseason", {mk: ok({"error": "rate"})}, "alt not a list")
    add("altseason", {mk: [429, ""]}, "alt 429")

    # --- stablecoins
    sc = ("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&category=stablecoins"
          "&order=market_cap_desc&per_page=20&sparkline=false")
    add("stablecoin_mcap", {sc: ok([{"id": "tether", "market_cap": 180000000000},
                                    {"id": "usd-coin", "market_cap": 75000000000},
                                    {"id": "dai", "market_cap": 5.5e9},
                                    {"id": "usde", "market_cap": 6000000000},
                                    {"id": "fdusd", "market_cap": None}, {"id": "x"}])}, "stable mixed")
    add("stablecoin_mcap", {sc: ok([])}, "stable empty")
    add("stablecoin_mcap", {sc: ok([{"id": "tether", "market_cap": 1}, {"id": "tether", "market_cap": 2}])},
        "stable duplicate tether last wins")
    add("stablecoin_mcap", {sc: [500, ""]}, "stable 500")
    add("stablecoin_mcap", {sc: ok([{"id": "tether", "market_cap": "big"}])}, "stable malformed cap")

    # --- mempool
    mp = "https://mempool.space/api/mempool"
    fe = "https://mempool.space/api/v1/fees/recommended"
    fees = {"fastestFee": 12, "halfHourFee": 10, "hourFee": 8, "economyFee": 3, "minimumFee": 1}
    for cnt, label in [(60000, "high"), (30000, "medium"), (500, "low"), (50000, "boundary 50000")]:
        add("mempool", {mp: ok({"count": cnt, "vsize": 1234567, "total_fee": 987654, "extra": 1}),
                        fe: ok(fees)}, f"mempool {label}")
    add("mempool", {mp: ok({"count": 100}), fe: [500, ""]}, "mempool fees 500 zeros")
    add("mempool", {mp: ok({"count": 100})}, "mempool fees unreachable")
    add("mempool", {mp: ok({}), fe: ok(fees)}, "mempool empty body defaults")
    add("mempool", {mp: [500, ""]}, "mempool 500")
    add("mempool", {mp: ok({"count": "many"}), fe: ok(fees)}, "mempool malformed count")

    # --- hash rate
    hr = "https://mempool.space/api/v1/mining/hashrate/3d"
    da = "https://mempool.space/api/v1/difficulty-adjustment"
    add("hash_rate", {hr: ok({"hashrates": [{"avgHashrate": 8.1e20}, {"avgHashrate": 9.123456e20}]}),
                      da: ok({"difficultyChange": 2.3456789})}, "hash happy")
    add("hash_rate", {hr: ok({"hashrates": []}), da: ok({})}, "hash empty list and no change")
    add("hash_rate", {hr: ok({"hashrates": [{"avgHashrate": 5}]}), da: [500, ""]}, "hash difficulty 500")
    add("hash_rate", {hr: ok({"hashrates": [{"avgHashrate": 5}]})}, "hash difficulty unreachable")
    add("hash_rate", {hr: [500, ""]}, "hash 500")
    add("hash_rate", {hr: ok({"hashrates": [1]}), da: ok({})}, "hash malformed entry")

    # --- lightning
    ln = "https://mempool.space/api/v1/lightning/statistics/latest"
    st = {"channel_count": 48000, "node_count": 12000, "total_capacity": 478912345678,
          "avg_capacity": 9500000, "avg_fee_rate": 321}
    add("lightning", {ln: ok({"latest": st, "previous": {}})}, "ln latest wrapper")
    add("lightning", {ln: ok(st)}, "ln flat")
    add("lightning", {ln: ok({"latest": {}})}, "ln empty latest")
    add("lightning", {ln: [404, ""]}, "ln 404")
    add("lightning", {ln: ok([1, 2])}, "ln malformed list")

    # --- ath
    at = ("https://api.coingecko.com/api/v3/coins/bitcoin?localization=false&tickers=false&market_data=true"
          "&community_data=false&developer_data=false")

    def md(price, ath, date, chg):
        data = {"current_price": {"usd": price}, "ath": {"usd": ath},
                "ath_date": {"usd": date}, "ath_change_percentage": {"usd": chg}}
        return ok({"market_data": data})

    add("ath", {at: md(104321.987, 126080, "2025-10-06T18:57:42.558Z", -17.2345)}, "ath happy")
    add("ath", {at: md(130000, 126080, "2026-10-11T12:00:00.000Z", 3.1)}, "ath above ath recovery 100")
    add("ath", {at: md(100000, 100000, "2026-10-11T12:00:00.123456Z", 0)}, "ath exactly zero change")
    add("ath", {at: md(100000, 126080, "", -20.5)}, "ath no date")
    add("ath", {at: md(100000, 126080, "garbage", -20.5)}, "ath bad date")
    add("ath", {at: md(100000, 126080, "2025-10-06T18:57:42", -20.5)}, "ath naive date")
    add("ath", {at: md(100000, 126080, "2025-10-06", -20.5)}, "ath date only")
    add("ath", {at: md(100000, 126080, "2026-10-12T12:00:01.000Z", -1)}, "ath future date negative days")
    add("ath", {at: md(100000, 126080, "2025-10-06T18:57:42.558Z", -20)}, "ath int change")
    add("ath", {at: ok({})}, "ath empty defaults")
    add("ath", {at: md(None, 126080, "2025-10-06T18:57:42.558Z", -1)}, "ath null price")
    add("ath", {at: [429, ""]}, "ath 429")

    # --- btc rsi
    now = int(NOW.timestamp())
    start = now - 25 * 24 * 60 * 60
    cu = (f"https://api.coinbase.com/api/v3/brokerage/market/products/BTC-USD/candles"
          f"?start={start}&end={now}&granularity=ONE_DAY")
    rng = random.Random(11)
    price = 100000.0
    cs = []
    for i in range(24):
        price *= 1 + rng.uniform(-0.03, 0.03)
        cs.append({"start": str(1760000000 + i * 86400), "close": f"{price:.2f}", "low": "1", "high": "2"})
    shuffled = cs[:]
    rng.shuffle(shuffled)
    add("btc_rsi", {cu: ok({"candles": shuffled})}, "rsi shuffled candles")
    up = [{"start": str(1760000000 + i * 86400), "close": str(100 + i)} for i in range(20)]
    add("btc_rsi", {cu: ok({"candles": up})}, "rsi all up -> 100")
    down = [{"start": str(1760000000 + i * 86400), "close": str(200 - i)} for i in range(20)]
    add("btc_rsi", {cu: ok({"candles": down})}, "rsi all down -> oversold")
    add("btc_rsi", {cu: ok({"candles": cs[:14]})}, "rsi 14 candles too few")
    add("btc_rsi", {cu: ok({"candles": cs[:15]})}, "rsi exactly 15 candles")
    add("btc_rsi", {cu: ok({})}, "rsi no candles key")
    add("btc_rsi", {cu: [500, ""]}, "rsi 500")
    add("btc_rsi", {cu: ok({"candles": [{"start": "x", "close": "1"}] * 20})}, "rsi malformed start")
    return cases


def main():
    cases = build_cases()
    OUT.write_text(json.dumps(cases, indent=1) + "\n")
    errs = sum(1 for c in cases if "error" in c["expected"])
    print(f"wrote {len(cases)} cases ({errs} error cases) to {OUT}")


if __name__ == "__main__":
    main()
