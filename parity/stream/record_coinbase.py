#!/usr/bin/env python3
"""Record raw public Coinbase Advanced Trade market-data frames (tooling, not a test).

Public market data only: no credentials, no account. Output is JSONL of
{"received_at": <ISO UTC>, "raw": <frame text>} used to build golden
fixtures for the Rust stream port (gen_candle_golden.py).

    backend/venv/bin/python3 parity/stream/record_coinbase.py --seconds 300 --out parity/stream/recording.jsonl
    gzip -9 parity/stream/recording.jsonl
"""

import argparse
import asyncio
import json
from datetime import datetime, timezone

import websockets

URL = "wss://advanced-trade-ws.coinbase.com"
PRODUCTS = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "DOGE-USD", "ADA-USD", "AVAX-USD", "LINK-USD",
            "LTC-USD", "DOT-USD", "ETH-BTC", "SOL-USDC", "BTC-USDC", "SHIB-USD", "PEPE-USD"]


async def record(seconds: float, out: str) -> int:
    count = 0
    async with websockets.connect(URL, max_size=16 * 1024 * 1024) as ws:
        for channel in ("market_trades", "ticker"):
            await ws.send(json.dumps({"type": "subscribe", "channel": channel, "product_ids": PRODUCTS}))
        await ws.send(json.dumps({"type": "subscribe", "channel": "heartbeats"}))
        deadline = asyncio.get_running_loop().time() + seconds
        with open(out, "w") as fh:
            while (remaining := deadline - asyncio.get_running_loop().time()) > 0:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                fh.write(json.dumps({"received_at": datetime.now(timezone.utc).isoformat(), "raw": raw}) + "\n")
                count += 1
    return count


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=300)
    ap.add_argument("--out", default="parity/stream/recording.jsonl")
    args = ap.parse_args()
    print(f"recorded {asyncio.run(record(args.seconds, args.out))} frames")
