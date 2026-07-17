"""Bounded operator rollback from durable stream ownership to REST."""

import json
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from app.market_stream.route_ownership import (
    ROUTE_OWNERSHIP_PREFIX,
    OwnershipEngine,
    OwnershipHandbackOutcome,
    RouteOwnershipRecord,
    RouteOwnershipScope,
    RouteOwnershipStore,
    StreamOwnershipLease,
)


MAX_ROLLBACK_ROUTE_RECORDS = 25_000


@dataclass(frozen=True)
class StreamRouteRollbackResult:
    scanned: int
    stream_owned: int
    handed_back: int
    already_rest: int


async def load_stream_ownership_records(
    redis: Any,
    *,
    max_records: int = MAX_ROLLBACK_ROUTE_RECORDS,
) -> tuple[RouteOwnershipRecord, ...]:
    """Load every exact ownership record while rejecting malformed or excessive state."""
    if any(not callable(getattr(redis, name, None)) for name in ("scan_iter", "get", "eval", "exists")):
        raise ValueError("stream route rollback Redis client is invalid")
    if not isinstance(max_records, int) or isinstance(max_records, bool) or not 1 <= max_records <= 100_000:
        raise ValueError("stream route rollback record limit is invalid")

    keys: set[str] = set()
    async for raw_key in redis.scan_iter(match=f"{ROUTE_OWNERSHIP_PREFIX}:*"):
        key = raw_key.decode("utf-8") if isinstance(raw_key, bytes) else raw_key
        if not isinstance(key, str):
            raise RuntimeError("stream route ownership key is malformed")
        if key.endswith(":lease") or key.endswith(":entry-attempt"):
            continue
        keys.add(key)
        if len(keys) > max_records:
            raise RuntimeError("stream route rollback record limit exceeded")

    store = RouteOwnershipStore(redis)
    records = []
    for key in sorted(keys):
        raw = await redis.get(key)
        try:
            state = json.loads(raw)
            scope = RouteOwnershipScope(
                account_id=state["account_id"],
                bot_id=state["bot_id"],
                category_user_id=state["category_user_id"],
                product_id=state["product_id"],
                timeframe=state["timeframe"],
                phase=state["phase"],
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("stream route ownership state is malformed") from exc
        if scope.redis_key != key:
            raise RuntimeError("stream route ownership key is malformed")
        record = await store.load(scope)
        if record is None:
            raise RuntimeError("stream route ownership changed during rollback")
        records.append(record)
    return tuple(records)


async def rollback_all_stream_routes(redis: Any) -> StreamRouteRollbackResult:
    """Atomically hand each durable stream route to REST after a global preflight."""
    records = await load_stream_ownership_records(redis)
    stream_records = tuple(record for record in records if record.engine is not OwnershipEngine.REST)

    for record in stream_records:
        active_fences = await redis.exists(
            StreamOwnershipLease.lease_key(record.scope),
            record.scope.entry_attempt_key,
        )
        if active_fences:
            raise RuntimeError("stream route rollback is blocked by a live lease or entry attempt")

    store = RouteOwnershipStore(redis)
    handed_back = 0
    already_rest = 0
    for record in stream_records:
        outcome = await store.hand_back_to_rest(
            record.scope,
            epoch=record.epoch,
            subscription_fingerprint=record.subscription_fingerprint,
            leader_generation=record.leader_generation,
            transition_token=record.transition_token,
            lease_token=f"rollback-{uuid4()}",
        )
        if outcome is OwnershipHandbackOutcome.HANDED_BACK:
            handed_back += 1
        elif outcome is OwnershipHandbackOutcome.ALREADY_REST:
            already_rest += 1
        else:
            raise RuntimeError(f"stream route rollback failed closed: {outcome.value}")

    return StreamRouteRollbackResult(
        scanned=len(records),
        stream_owned=len(stream_records),
        handed_back=handed_back,
        already_rest=already_rest,
    )
