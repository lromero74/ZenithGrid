#!/usr/bin/env python3
"""Read production shadow-stream telemetry and evaluate the Phase 3 gate."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import redis.asyncio as aioredis


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.market_stream.acceptance import ACCEPTANCE_REDIS_KEY  # noqa: E402
from app.market_stream.acceptance_gate import assess_acceptance  # noqa: E402
from app.market_stream.health import HEALTH_REDIS_KEY  # noqa: E402
from app.market_stream.parity import PARITY_REDIS_KEY  # noqa: E402


async def load_stream_snapshots(redis_url: str) -> tuple[dict, dict, dict]:
    client = aioredis.from_url(redis_url, decode_responses=True)
    try:
        raw_values = await client.mget(HEALTH_REDIS_KEY, ACCEPTANCE_REDIS_KEY, PARITY_REDIS_KEY)
    finally:
        await client.aclose()
    snapshots = []
    for key, raw in zip((HEALTH_REDIS_KEY, ACCEPTANCE_REDIS_KEY, PARITY_REDIS_KEY), raw_values):
        if not raw:
            raise RuntimeError(f"required stream telemetry is missing: {key}")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise RuntimeError(f"stream telemetry is malformed: {key}")
        snapshots.append(value)
    return tuple(snapshots)


async def run_check(redis_url: str, *, resource_budget_reviewed: bool) -> dict:
    health, acceptance, parity = await load_stream_snapshots(redis_url)
    return assess_acceptance(
        health,
        acceptance,
        parity,
        resource_budget_approved=resource_budget_reviewed,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the Coinbase shadow-stream Phase 3 acceptance gate.")
    parser.add_argument("--redis-url", default=settings.redis_url)
    parser.add_argument(
        "--resource-budget-reviewed",
        action="store_true",
        help="Confirm CPU, memory, socket bandwidth, and Redis usage were reviewed separately.",
    )
    parser.add_argument("--json", action="store_true", help="Print the full machine-readable assessment.")
    args = parser.parse_args()
    try:
        result = asyncio.run(
            run_check(
                args.redis_url,
                resource_budget_reviewed=args.resource_budget_reviewed,
            )
        )
    except Exception as exc:
        print(f"Stream acceptance check failed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        status = "PASS" if result["ready_for_phase_4"] else "FAIL"
        print(f"Phase 3 stream acceptance: {status}")
        print(f"Parity match: {result['parity_match_pct']}%")
        if result["blocking_failed_checks"]:
            print("Blocking failures: " + ", ".join(result["blocking_failed_checks"]))
        if result["observational_failed_checks"]:
            print("Observational diagnostics: " + ", ".join(result["observational_failed_checks"]))
        for name, passed in result["checks"].items():
            print(f"  {'PASS' if passed else 'FAIL'} {name}")
    return 0 if result["ready_for_phase_4"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
