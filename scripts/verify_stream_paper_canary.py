#!/usr/bin/env python3
"""Verify that one exact paper canary owns every expected stream route."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import redis.asyncio as aioredis


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.database import async_session_maker  # noqa: E402
from app.market_stream.config import StreamMarketDataConfig  # noqa: E402
from app.market_stream.health import HEALTH_REDIS_KEY  # noqa: E402
from app.market_stream.paper_canary import (  # noqa: E402
    parse_paper_canary_route,
    validate_paper_canary_activation,
    validate_paper_canary_route,
    validate_paper_canary_subscription,
)
from app.market_stream.requirements import StreamRequirementLoader  # noqa: E402
from app.market_stream.route_ownership import OwnershipEngine, StreamOwnershipLease  # noqa: E402
from app.market_stream.route_rollback import load_stream_ownership_records  # noqa: E402
from app.market_stream.subscriptions import subscription_fingerprint  # noqa: E402


async def run(
    redis_url: str,
    route: tuple[int, int, int],
    *,
    expected_products: int,
    expected_fingerprint: str,
) -> dict[str, int | bool | str]:
    client = aioredis.from_url(redis_url, decode_responses=True)
    try:
        raw_health = await client.get(HEALTH_REDIS_KEY)
        if not raw_health:
            raise RuntimeError("stream health telemetry is missing")
        health = json.loads(raw_health)
        if not isinstance(health, dict):
            raise RuntimeError("stream health telemetry is malformed")
        products = health.get("products")
        if not isinstance(products, dict) or not products:
            raise RuntimeError("stream product coverage is unavailable")
        async with async_session_maker() as db:
            candidate = await validate_paper_canary_route(
                db,
                account_id=route[0],
                bot_id=route[1],
                category_user_id=route[2],
                require_flat=False,
            )
        index = await StreamRequirementLoader().load_subscription_index(products)
        subscription = index.subscription_for_bot(candidate.bot_id)
        filtered_products = validate_paper_canary_subscription(candidate, subscription)
        if len(filtered_products) != expected_products:
            raise RuntimeError("paper canary filtered product cohort changed during activation")
        if subscription_fingerprint(subscription) != expected_fingerprint:
            raise RuntimeError("paper canary subscription fingerprint changed during activation")
        records = await load_stream_ownership_records(client)
        stream_records = tuple(record for record in records if record.engine is not OwnershipEngine.REST)
        leased_scopes = set()
        for record in stream_records:
            if await client.exists(StreamOwnershipLease.lease_key(record.scope)) == 1:
                leased_scopes.add(record.scope)
        validate_paper_canary_activation(
            StreamMarketDataConfig.from_settings(settings),
            health.get("execution"),
            records,
            route=route,
            expected_products=expected_products,
            expected_subscription_fingerprint=expected_fingerprint,
            leased_scopes=leased_scopes,
        )
        return {
            "account_id": route[0],
            "bot_id": route[1],
            "category_user_id": route[2],
            "expected_products": expected_products,
            "subscription_fingerprint": expected_fingerprint,
            "active_routes": len(stream_records),
            "leased_routes": len(leased_scopes),
            "renewal_running": True,
        }
    finally:
        await client.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify one exact paper stream canary activation.")
    parser.add_argument("--route", required=True)
    parser.add_argument("--expected-products", required=True, type=int)
    parser.add_argument("--expected-fingerprint", required=True)
    parser.add_argument("--redis-url", default=settings.redis_url)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        route = parse_paper_canary_route(args.route)
        result = asyncio.run(
            run(
                args.redis_url,
                route,
                expected_products=args.expected_products,
                expected_fingerprint=args.expected_fingerprint,
            )
        )
    except Exception as exc:
        print(f"Paper stream canary verification failed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(
            "Paper stream canary verified: "
            f"route={result['account_id']}:{result['bot_id']}:{result['category_user_id']} "
            f"active={result['active_routes']} leased={result['leased_routes']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
