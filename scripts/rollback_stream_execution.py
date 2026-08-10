#!/usr/bin/env python3
"""Inspect or explicitly hand all durable stream entry routes back to REST."""

import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import redis.asyncio as aioredis


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.market_stream.route_ownership import OwnershipEngine  # noqa: E402
from app.market_stream.route_rollback import (  # noqa: E402
    load_stream_ownership_records,
    rollback_all_stream_routes,
)


TRADING_UNITS = (
    "zenithgrid.service",
    "zenithgrid-trader.service",
    "user:zenithgrid-local.service",
    "user:zenithgrid-trader.service",
)
TRADING_LEADER_KEY = "zenith:trading-leader"


def require_trading_services_stopped() -> None:
    """Refuse rollback while any process can renew or create entry work."""
    try:
        for unit in TRADING_UNITS:
            command = ("systemctl", "is-active", "--quiet", unit)
            if unit.startswith("user:"):
                command = ("systemctl", "--user", "is-active", "--quiet", unit.removeprefix("user:"))
            result = subprocess.run(
                command,
                check=False,
            )
            if result.returncode == 0:
                raise RuntimeError(f"{unit} must be stopped before stream ownership rollback")
    except FileNotFoundError as exc:
        raise RuntimeError("systemctl is required for stream ownership rollback") from exc


async def run(redis_url: str, *, execute: bool) -> dict[str, int | bool]:
    client = aioredis.from_url(redis_url, decode_responses=True)
    try:
        if execute:
            require_trading_services_stopped()
            if await client.exists(TRADING_LEADER_KEY):
                raise RuntimeError("trading leader lease must be absent before stream ownership rollback")
            result = await rollback_all_stream_routes(client)
            return {
                "executed": True,
                "scanned": result.scanned,
                "stream_owned": result.stream_owned,
                "handed_back": result.handed_back,
                "already_rest": result.already_rest,
            }
        records = await load_stream_ownership_records(client)
        return {
            "executed": False,
            "scanned": len(records),
            "stream_owned": sum(record.engine is not OwnershipEngine.REST for record in records),
            "handed_back": 0,
            "already_rest": sum(record.engine is OwnershipEngine.REST for record in records),
        }
    finally:
        await client.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect or explicitly restore every durable stream entry route to REST.",
    )
    parser.add_argument("--redis-url", default=settings.redis_url)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Mutate ownership; combined/trader services must already be stopped.",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args.redis_url, execute=args.execute))
    except Exception as exc:
        print(f"Stream ownership rollback failed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        mode = "executed" if result["executed"] else "dry-run"
        print(
            f"Stream ownership rollback {mode}: scanned={result['scanned']} "
            f"stream_owned={result['stream_owned']} handed_back={result['handed_back']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
