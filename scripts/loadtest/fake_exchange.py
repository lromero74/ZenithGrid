"""Offline fake exchange for the load-test harness.

Serves deterministic replayed candles from piecewise-linear price paths and
counts every call. No sockets, no credentials. Candles are returned
oldest-first, like the real adapters.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Dict, List, Tuple

GRANULARITY_SECONDS = {
    "ONE_MINUTE": 60, "THREE_MINUTE": 180, "FIVE_MINUTE": 300, "FIFTEEN_MINUTE": 900,
    "THIRTY_MINUTE": 1800, "ONE_HOUR": 3600, "TWO_HOUR": 7200, "SIX_HOUR": 21600,
    "ONE_DAY": 86400,
}
HISTORY_S = 3600
SPIKE, PULLBACK, DROP = 1.15, 1.04, 0.95  # price multipliers vs. the entry level


def keys_for(mode: str, now: int) -> List[Tuple[int, float]]:
    """Price multiplier keyframes (absolute time, multiplier) for a market mode.

    flat: no move. down: steady decline into now (RSI low -> entry/DCA conditions).
    spike / pullback / drop: the take-profit and DCA burst shapes.

    The app computes every indicator from CLOSED candles (candles[:-1]); only the price comes
    from the newest candle. So each move completes one candle (180s) before `now`.
    """
    if mode == "down":
        return [(now - HISTORY_S - 180, 1.09), (now - 180, 1.0), (now, 1.0)]
    if mode == "spike":
        return [(now - HISTORY_S, 1.0), (now - 360, 1.0), (now - 180, SPIKE), (now, SPIKE)]
    if mode == "pullback":  # the cycle after "spike": one closed candle back off the high
        return [(now - HISTORY_S, 1.0), (now - 540, 1.0), (now - 360, SPIKE), (now - 180, PULLBACK),
                (now, PULLBACK)]
    if mode == "drop":
        return [(now - HISTORY_S, 1.0), (now - 360, 1.0), (now - 180, DROP), (now, DROP)]
    return [(now - HISTORY_S, 1.0), (now, 1.0)]


def interpolate(keys: List[Tuple[int, float]], t: float) -> float:
    if t <= keys[0][0]:
        return keys[0][1]
    for (t0, m0), (t1, m1) in zip(keys, keys[1:]):
        if t <= t1:
            return m0 + (m1 - m0) * (t - t0) / (t1 - t0)
    return keys[-1][1]


class FakeExchange:
    """Counts calls; never touches the network."""

    def __init__(self, products: List[str], latency_s: float = 0.0):
        self.latency_s = latency_s
        self.base = {p: 1.0 + (i % 97) * 3.7 for i, p in enumerate(products)}
        self.keys: Dict[str, List[Tuple[int, float]]] = {}
        self.now = 0
        self.t0 = 0
        self.calls: Counter = Counter()
        self.unexpected: Counter = Counter()

    def set_mode(self, product_id: str, mode: str) -> None:
        self.keys[product_id] = keys_for(mode, self.now)

    def price_at(self, product_id: str, t: float) -> float:
        keys = self.keys.get(product_id) or keys_for("flat", self.now)
        # No random noise: RSI is scale-invariant, so noise would trip entry conditions on
        # "flat" products. A tiny monotonic drift keeps RSI high and fully deterministic.
        drift = 1.0 + 1e-7 * (t - self.t0)
        return self.base.get(product_id, 1.0) * interpolate(keys, t) * drift

    async def _latency(self) -> None:
        if self.latency_s:
            await asyncio.sleep(self.latency_s)

    async def get_candles(self, product_id: str, start: int, end: int, granularity: str) -> List[dict]:
        self.calls[("get_candles", product_id, granularity)] += 1
        await self._latency()
        gran = GRANULARITY_SECONDS[granularity]
        first = (int(start) // gran) * gran
        out = []
        for s in range(first, int(end) + gran, gran):
            o, c = self.price_at(product_id, s), self.price_at(product_id, s + gran)
            out.append({
                "start": s, "time": s, "open": o, "close": c,
                "high": max(o, c) * 1.0002, "low": min(o, c) * 0.9998, "volume": 100.0,
            })
        return out

    async def get_current_price(self, product_id: str) -> float:
        self.calls[("get_current_price", product_id, "")] += 1
        await self._latency()
        return self.price_at(product_id, self.now)

    async def get_ticker(self, product_id: str) -> dict:
        self.calls[("get_ticker", product_id, "")] += 1
        await self._latency()
        p = self.price_at(product_id, self.now)
        return {"price": str(p), "bid": str(p * 0.9999), "ask": str(p * 1.0001),
                "best_bid": p * 0.9999, "best_ask": p * 1.0001}

    async def list_products(self, bypass_cache: bool = False) -> List[dict]:
        self.calls[("list_products", "", "")] += 1
        await self._latency()
        return [{"product_id": p, "status": "online", "price": str(self.price_at(p, self.now))}
                for p in self.base]

    async def get_product(self, product_id: str) -> dict:
        self.calls[("get_product", product_id, "")] += 1
        await self._latency()
        base, quote = product_id.split("-")
        return {"product_id": product_id, "status": "online", "base_currency_id": base,
                "quote_currency_id": quote, "quote_min_size": "1", "base_min_size": "0.00000001",
                "quote_increment": "0.01", "base_increment": "0.00000001",
                "price": str(self.price_at(product_id, self.now))}

    async def get_btc_usd_price(self) -> float:
        return await self.get_current_price("BTC-USD")

    async def get_eth_usd_price(self) -> float:
        return await self.get_current_price("ETH-USD")

    async def public_request(self, endpoint: str, params=None, **kwargs):
        """Stand-in for public_market_data._public_request: routes REST paths to the fake."""
        tail = endpoint.split("/market/", 1)[-1]
        if tail == "products":
            return {"products": await self.list_products()}
        if tail.startswith("products/") and tail.endswith("/ticker"):
            return await self.get_ticker(tail.split("/")[1])
        if tail.startswith("products/") and tail.count("/") == 1:
            return await self.get_product(tail.split("/")[1])
        self.unexpected[endpoint] += 1
        raise NotImplementedError(f"FakeExchange has no route for {endpoint}")

    def __getattr__(self, name: str):
        """Any other exchange method is recorded and refused (never silently faked)."""
        if name.startswith("__"):
            raise AttributeError(name)

        async def _unexpected(*args, **kwargs):
            self.unexpected[name] += 1
            raise NotImplementedError(f"FakeExchange does not implement {name}")

        return _unexpected
