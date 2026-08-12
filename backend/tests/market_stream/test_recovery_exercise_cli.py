import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from app.market_stream.acceptance import ACCEPTANCE_SCHEMA_VERSION
from scripts.exercise_stream_recovery import execute_recovery_exercise


SAFE_TIME = datetime(2026, 7, 17, 12, 1, 5, tzinfo=timezone.utc)


def _health(*, reconnects, shard_reconnects=None):
    return {
        "reconnects": reconnects,
        "subscription": {"coverage_pct": 100.0, "redundant_coverage_pct": 100.0},
        "candle_builder": {"closed_dedup_capacity_evictions": 0},
        "shadow_evaluation": {"capture_pending": 0},
        "shards": {
            "0": {"connected": True, "reconnects": reconnects if shard_reconnects is None else shard_reconnects},
        },
    }


def _acceptance(*, repaired, reconnected):
    return {
        "version": ACCEPTANCE_SCHEMA_VERSION,
        "restart_recovery_pending": False,
        "repair_sla_breach_count": 0,
        "degraded_series_count": 0,
        "warming_series_count": 0,
        "repaired_gap_count": repaired,
        "reconnect_recovery_count": reconnected,
        "gates": {"history_ready_100": True},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_status", ["accepted", "completed"])
async def test_execute_recovery_exercise_waits_for_transport_gap_and_reconnect_proofs(initial_status):
    client = AsyncMock()
    initial_health = _health(reconnects=5)
    initial_acceptance = _acceptance(repaired=2, reconnected=3)
    recovered_health = _health(reconnects=6)
    recovered_acceptance = _acceptance(repaired=3, reconnected=4)
    client.mget.side_effect = [
        (json.dumps(initial_health), json.dumps(initial_acceptance)),
        (json.dumps(recovered_health), json.dumps(recovered_acceptance)),
    ]
    client.publish.return_value = 1
    accepted = json.dumps({
        "version": 1,
        "status": "accepted",
        "token": "a" * 32,
        "shard_id": 0,
        "accepted_at": SAFE_TIME.isoformat(),
        "baseline_reconnects": 5,
        "baseline_shard_reconnects": 5,
        "baseline_repaired_gap_count": 2,
        "baseline_reconnect_recovery_count": 3,
    })
    completed_payload = json.loads(accepted)
    completed_payload.update({"status": "completed", "completed_at": SAFE_TIME.isoformat()})
    completed = json.dumps(completed_payload)
    client.get.side_effect = [accepted if initial_status == "accepted" else completed, completed]

    result = await execute_recovery_exercise(
        client,
        shard_id=0,
        timeout_seconds=300,
        token="a" * 32,
        clock=lambda: SAFE_TIME,
        monotonic=lambda: 1.0,
        sleep=AsyncMock(),
    )

    assert result["completed"] is True
    assert result["health"]["reconnects"] == 6
    assert result["acceptance"]["repaired_gap_count"] == 3
    assert result["acceptance"]["reconnect_recovery_count"] == 4
    client.publish.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("subscriber_count", [0, 2])
async def test_execute_recovery_exercise_requires_exactly_one_trader_subscriber(subscriber_count):
    client = AsyncMock()
    client.mget.return_value = (
        json.dumps(_health(reconnects=0)),
        json.dumps(_acceptance(repaired=0, reconnected=0)),
    )
    client.publish.return_value = subscriber_count

    with pytest.raises(RuntimeError, match="exactly one trader subscriber"):
        await execute_recovery_exercise(
            client,
            shard_id=0,
            timeout_seconds=300,
            token="b" * 32,
            clock=lambda: SAFE_TIME,
            monotonic=lambda: 1.0,
            sleep=AsyncMock(),
        )


@pytest.mark.asyncio
async def test_execute_recovery_exercise_does_not_block_on_strategy_history_warmup():
    client = AsyncMock()
    not_ready = _acceptance(repaired=0, reconnected=0)
    not_ready["warming_series_count"] = 1
    not_ready["gates"]["history_ready_100"] = False
    client.mget.return_value = (json.dumps(_health(reconnects=0)), json.dumps(not_ready))

    with pytest.raises(RuntimeError, match="exactly one trader subscriber"):
        await execute_recovery_exercise(
            client,
            shard_id=0,
            timeout_seconds=300,
            token="c" * 32,
            clock=lambda: SAFE_TIME,
            monotonic=lambda: 1.0,
            sleep=AsyncMock(),
        )

    client.publish.assert_awaited_once()
