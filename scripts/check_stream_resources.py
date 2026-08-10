#!/usr/bin/env python3
"""Sample Fedora/Distrobox stream resource usage over a comparable time window."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import redis.asyncio as aioredis


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.market_stream.resource_budget import assess_resource_window  # noqa: E402
from app.market_stream.resource_sampler import sample_resource_window  # noqa: E402


async def run_check(redis_url: str, *, duration_seconds: float, interval_seconds: float) -> dict:
    client = aioredis.from_url(redis_url, decode_responses=True)
    try:
        before, after = await sample_resource_window(
            client,
            duration_seconds=duration_seconds,
            interval_seconds=interval_seconds,
        )
    finally:
        await client.aclose()
    return assess_resource_window(before, after)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect paired systemd/Redis/API evidence for the stream resource gate.",
    )
    parser.add_argument("--redis-url", default=settings.redis_url)
    parser.add_argument("--duration-seconds", type=float, default=900)
    parser.add_argument("--interval-seconds", type=float, default=30)
    parser.add_argument("--json", action="store_true", help="Print the full machine-readable assessment.")
    args = parser.parse_args()
    try:
        result = asyncio.run(
            run_check(
                args.redis_url,
                duration_seconds=args.duration_seconds,
                interval_seconds=args.interval_seconds,
            )
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("Stream resource sampling cancelled; no acceptance evidence was produced.", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Stream resource sampling failed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        status = "PASS" if result["ready_for_resource_review"] else "FAIL"
        print(f"Stream resource window: {status}")
        for name, passed in result["checks"].items():
            print(f"  {'PASS' if passed else 'FAIL'} {name}")
        for name, value in result["metrics"].items():
            print(f"  {name}: {value}")
    return 0 if result["ready_for_resource_review"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
