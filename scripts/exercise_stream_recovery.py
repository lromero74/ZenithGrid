#!/usr/bin/env python3
"""Run one bounded shadow-stream shard recovery exercise."""

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import json
import secrets
import sys
import time
from pathlib import Path
from typing import Any

import redis.asyncio as aioredis


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.market_stream.acceptance import ACCEPTANCE_REDIS_KEY  # noqa: E402
from app.market_stream.health import HEALTH_REDIS_KEY  # noqa: E402
from app.market_stream.recovery_exercise import (  # noqa: E402
    RECOVERY_EXERCISE_COMMAND_MAX_AGE_SECONDS,
    RECOVERY_EXERCISE_VERSION,
    STREAM_RECOVERY_EXERCISE_CHANNEL,
    RecoveryExerciseCommand,
    is_safe_recovery_exercise_time,
    remove_recovery_exercise_authority,
    recovery_exercise_result_key,
    recovery_exercise_telemetry_rejection_reason,
    write_recovery_exercise_authority,
)


async def _load_recovery_exercise_snapshots(client: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    raw_health, raw_acceptance = await client.mget(HEALTH_REDIS_KEY, ACCEPTANCE_REDIS_KEY)
    if not raw_health or not raw_acceptance:
        raise RuntimeError("required stream recovery telemetry is missing")
    try:
        health = json.loads(raw_health)
        acceptance = json.loads(raw_acceptance)
    except (TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("stream recovery telemetry is malformed") from exc
    if not isinstance(health, dict) or not isinstance(acceptance, dict):
        raise RuntimeError("stream recovery telemetry is malformed")
    return health, acceptance


async def execute_recovery_exercise(
    client: Any,
    *,
    shard_id: int,
    timeout_seconds: float,
    token: str | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    authorize_command: Callable[[RecoveryExerciseCommand], None] | None = None,
) -> dict[str, Any]:
    if not isinstance(shard_id, int) or isinstance(shard_id, bool) or shard_id < 0:
        raise ValueError("recovery exercise shard must be a non-negative integer")
    if not 60 <= timeout_seconds <= 900:
        raise ValueError("recovery exercise timeout must be between 60 and 900 seconds")
    health, acceptance = await _load_recovery_exercise_snapshots(client)
    reason = recovery_exercise_telemetry_rejection_reason(health, acceptance, shard_id)
    if reason is not None:
        raise RuntimeError(f"stream recovery exercise preflight failed: {reason}")

    deadline = monotonic() + timeout_seconds
    while not is_safe_recovery_exercise_time(clock()):
        if monotonic() >= deadline:
            raise RuntimeError("timed out waiting for a safe one-minute recovery boundary")
        await sleep(0.5)

    command_token = token or secrets.token_hex(16)
    result_key = recovery_exercise_result_key(command_token)
    requested_at = clock()
    command = {
        "version": RECOVERY_EXERCISE_VERSION,
        "action": "reconnect_shard",
        "token": command_token,
        "shard_id": shard_id,
        "requested_at": requested_at.isoformat(),
    }
    command_contract = RecoveryExerciseCommand(command_token, shard_id, requested_at)
    if authorize_command is not None:
        authorize_command(command_contract)
    await client.delete(result_key)
    subscribers = await client.publish(
        STREAM_RECOVERY_EXERCISE_CHANNEL,
        json.dumps(command, separators=(",", ":")),
    )
    if subscribers != 1:
        raise RuntimeError("recovery exercise requires exactly one trader subscriber")

    result_deadline = monotonic() + RECOVERY_EXERCISE_COMMAND_MAX_AGE_SECONDS
    raw_result = None
    while raw_result is None and monotonic() < result_deadline:
        raw_result = await client.get(result_key)
        if raw_result is None:
            await sleep(0.1)
    if raw_result is None:
        raise RuntimeError("trader did not acknowledge the recovery exercise command")
    try:
        accepted = json.loads(raw_result)
    except (TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("trader returned malformed recovery exercise acknowledgement") from exc
    if not isinstance(accepted, dict) or accepted.get("status") not in {"accepted", "completed"}:
        reason = accepted.get("reason", "malformed_result") if isinstance(accepted, dict) else "malformed_result"
        raise RuntimeError(f"trader rejected the recovery exercise: {reason}")
    if accepted.get("token") != command_token or accepted.get("shard_id") != shard_id:
        raise RuntimeError("trader returned mismatched recovery exercise acknowledgement")

    baseline_reconnects = accepted.get("baseline_reconnects")
    baseline_shard_reconnects = accepted.get("baseline_shard_reconnects")
    baseline_repaired = accepted.get("baseline_repaired_gap_count")
    baseline_reconnect_recovery = accepted.get("baseline_reconnect_recovery_count")
    baselines = (baseline_reconnects, baseline_shard_reconnects, baseline_repaired, baseline_reconnect_recovery)
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in baselines):
        raise RuntimeError("trader returned malformed recovery exercise baselines")

    while monotonic() < deadline:
        health, acceptance = await _load_recovery_exercise_snapshots(client)
        if acceptance.get("repair_sla_breach_count", 0) > 0:
            raise RuntimeError("recovery exercise exceeded the candle repair SLA")
        raw_completion = await client.get(result_key)
        try:
            completion = json.loads(raw_completion) if raw_completion is not None else {}
        except (TypeError, json.JSONDecodeError):
            completion = {}
        shard_health = health.get("shards", {}).get(
            str(shard_id),
            health.get("shards", {}).get(shard_id, {}),
        )
        recovered = (
            completion.get("status") == "completed"
            and completion.get("token") == command_token
            and completion.get("shard_id") == shard_id
            and health.get("reconnects", 0) > baseline_reconnects
            and shard_health.get("reconnects", 0) > baseline_shard_reconnects
            and acceptance.get("repaired_gap_count", 0) > baseline_repaired
            and acceptance.get("reconnect_recovery_count", 0) > baseline_reconnect_recovery
            and recovery_exercise_telemetry_rejection_reason(health, acceptance, shard_id) is None
        )
        if recovered:
            return {
                "completed": True,
                "command": accepted,
                "health": health,
                "acceptance": acceptance,
            }
        await sleep(1)
    raise RuntimeError("stream recovery exercise did not complete before the bounded timeout")


async def run_recovery_exercise(redis_url: str, *, shard_id: int, timeout_seconds: float) -> dict[str, Any]:
    client = aioredis.from_url(redis_url, decode_responses=True)
    try:
        return await execute_recovery_exercise(
            client,
            shard_id=shard_id,
            timeout_seconds=timeout_seconds,
            authorize_command=write_recovery_exercise_authority,
        )
    finally:
        remove_recovery_exercise_authority()
        await client.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Exercise one shadow Coinbase stream shard reconnect and repair.")
    parser.add_argument("--redis-url", default=settings.redis_url)
    parser.add_argument("--shard", type=int, required=True)
    parser.add_argument("--timeout-seconds", type=float, default=600)
    parser.add_argument("--yes", action="store_true", help="Confirm the bounded production transport exercise.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not args.yes:
        parser.error("--yes is required")
    try:
        result = asyncio.run(
            run_recovery_exercise(
                args.redis_url,
                shard_id=args.shard,
                timeout_seconds=args.timeout_seconds,
            )
        )
    except Exception as exc:
        print(f"Stream recovery exercise failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(
            "Stream recovery exercise passed: "
            f"shard={args.shard} reconnects={result['health']['reconnects']} "
            f"repaired_gaps={result['acceptance']['repaired_gap_count']} "
            f"reconnect_recoveries={result['acceptance']['reconnect_recovery_count']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
    RecoveryExerciseCommand,
    remove_recovery_exercise_authority,
    write_recovery_exercise_authority,
