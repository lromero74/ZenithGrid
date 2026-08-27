#!/usr/bin/env python3
"""Validate one exact paper route before changing stream execution flags."""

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
from app.market_stream.acceptance import ACCEPTANCE_REDIS_KEY  # noqa: E402
from app.market_stream.acceptance_gate import assess_acceptance  # noqa: E402
from app.market_stream.config import StreamMarketDataConfig  # noqa: E402
from app.market_stream.health import HEALTH_REDIS_KEY  # noqa: E402
from app.market_stream.paper_canary import (  # noqa: E402
    parse_paper_canary_route,
    validate_paper_canary_admission,
    validate_paper_canary_route,
    validate_paper_canary_subscription,
)
from app.market_stream.parity import PARITY_REDIS_KEY  # noqa: E402
from app.market_stream.requirements import StreamRequirementLoader  # noqa: E402
from app.market_stream.route_ownership import OwnershipEngine  # noqa: E402
from app.market_stream.route_rollback import load_stream_ownership_records  # noqa: E402
from app.market_stream.subscriptions import subscription_fingerprint  # noqa: E402


async def run(
    redis_url: str,
    route: tuple[int, int, int],
    *,
    resource_budget_reviewed: bool,
    accept_incomplete_quantitative_evidence: bool = False,
    allow_real: bool = False,
    require_flat: bool = True,
    require_active: bool = True,
) -> dict[str, int | bool | str]:
    client = aioredis.from_url(redis_url, decode_responses=True)
    try:
        raw_health, raw_acceptance, raw_parity = await client.mget(
            HEALTH_REDIS_KEY,
            ACCEPTANCE_REDIS_KEY,
            PARITY_REDIS_KEY,
        )
        if not all((raw_health, raw_acceptance, raw_parity)):
            raise RuntimeError("required stream acceptance telemetry is missing")
        health, acceptance, parity = (
            json.loads(raw_health),
            json.loads(raw_acceptance),
            json.loads(raw_parity),
        )
        if any(not isinstance(snapshot, dict) for snapshot in (health, acceptance, parity)):
            raise RuntimeError("required stream acceptance telemetry is malformed")
        gate = assess_acceptance(
            health,
            acceptance,
            parity,
            resource_budget_approved=resource_budget_reviewed,
        )
        ownership = await load_stream_ownership_records(client)
        stream_owned = sum(record.engine is not OwnershipEngine.REST for record in ownership)
        validate_paper_canary_admission(
            StreamMarketDataConfig.from_settings(settings),
            gate,
            resource_budget_reviewed=resource_budget_reviewed,
            stream_owned=stream_owned,
            accept_incomplete_quantitative_evidence=accept_incomplete_quantitative_evidence,
        )
        async with async_session_maker() as db:
            candidate = await validate_paper_canary_route(
                db,
                account_id=route[0],
                bot_id=route[1],
                category_user_id=route[2],
                allow_real=allow_real,
                require_flat=require_flat,
                require_active=require_active,
            )
        products = health.get("products")
        if not isinstance(products, dict) or not products:
            raise RuntimeError("stream product coverage is unavailable")
        index = await StreamRequirementLoader().load_subscription_index(products)
        subscription = index.subscription_for_bot(candidate.bot_id)
        if subscription is None:
            if require_active:
                raise RuntimeError("stream canary subscription is unavailable")
            return {
                "account_id": candidate.account_id,
                "bot_id": candidate.bot_id,
                "category_user_id": candidate.category_user_id,
                "product_count": 0,
                "subscription_fingerprint": "0" * 64,
                "phase_3_ready": True,
                "resource_budget_reviewed": True,
                "stream_owned_before": stream_owned,
                "allowlisted_inactive": True,
            }
        filtered_products = validate_paper_canary_subscription(
            candidate,
            subscription,
        )
        return {
            "account_id": candidate.account_id,
            "bot_id": candidate.bot_id,
            "category_user_id": candidate.category_user_id,
            "product_count": len(filtered_products),
            "subscription_fingerprint": subscription_fingerprint(subscription),
            "phase_3_ready": True,
            "resource_budget_reviewed": True,
            "stream_owned_before": stream_owned,
        }
    finally:
        await client.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Fail-closed preflight for one exact paper stream canary.")
    parser.add_argument("--route", required=True)
    parser.add_argument("--redis-url", default=settings.redis_url)
    parser.add_argument("--resource-budget-reviewed", action="store_true")
    parser.add_argument("--accept-incomplete-quantitative-evidence", action="store_true")
    parser.add_argument("--allow-real", action="store_true")
    parser.add_argument("--allow-open-positions", action="store_true")
    parser.add_argument("--allow-inactive", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        route = parse_paper_canary_route(args.route)
        result = asyncio.run(
            run(
                args.redis_url,
                route,
                resource_budget_reviewed=args.resource_budget_reviewed,
                accept_incomplete_quantitative_evidence=args.accept_incomplete_quantitative_evidence,
                allow_real=args.allow_real,
                require_flat=not args.allow_open_positions,
                require_active=not args.allow_inactive,
            )
        )
    except Exception as exc:
        print(f"Paper stream canary preflight failed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(
            "Paper stream canary preflight passed: "
            f"route={result['account_id']}:{result['bot_id']}:{result['category_user_id']} "
            f"products={result['product_count']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
