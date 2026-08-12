from datetime import datetime, timezone
import json
import os
import stat

import pytest

from app.market_stream.recovery_exercise import parse_recovery_exercise_command
from app.market_stream.acceptance import ACCEPTANCE_SCHEMA_VERSION
from app.market_stream.recovery_exercise import (
    RecoveryExerciseCommand,
    is_safe_recovery_exercise_time,
    recovery_exercise_telemetry_rejection_reason,
    recovery_exercise_authority_matches,
    remove_recovery_exercise_authority,
    write_recovery_exercise_authority,
)


def test_parse_recovery_exercise_command_accepts_typed_bytes_payload():
    requested_at = datetime(2026, 7, 17, 12, 1, 5, tzinfo=timezone.utc)
    raw = json.dumps({
        "version": 1,
        "action": "reconnect_shard",
        "token": "a" * 32,
        "shard_id": 2,
        "requested_at": requested_at.isoformat(),
    }).encode()

    command = parse_recovery_exercise_command(raw)

    assert command.token == "a" * 32
    assert command.shard_id == 2
    assert command.requested_at == requested_at


@pytest.mark.parametrize(
    "payload",
    [
        {"version": 1, "action": "reconnect_shard", "token": "x", "shard_id": 0,
         "requested_at": "2026-07-17T12:01:05+00:00"},
        {"version": 1, "action": "reconnect_shard", "token": "a" * 32, "shard_id": True,
         "requested_at": "2026-07-17T12:01:05+00:00"},
        {"version": 1, "action": "reconnect_shard", "token": "a" * 32, "shard_id": -1,
         "requested_at": "2026-07-17T12:01:05+00:00"},
        {"version": 1, "action": "reconnect_shard", "token": "a" * 32, "shard_id": 0,
         "requested_at": "2026-07-17T12:01:05"},
        {"version": 2, "action": "reconnect_shard", "token": "a" * 32, "shard_id": 0,
         "requested_at": "2026-07-17T12:01:05+00:00"},
    ],
)
def test_parse_recovery_exercise_command_rejects_malformed_contract(payload):
    with pytest.raises(ValueError, match="recovery exercise command"):
        parse_recovery_exercise_command(json.dumps(payload))


@pytest.mark.parametrize(
    ("checked_at", "expected"),
    [
        (datetime(2026, 7, 17, 12, 1, 5, tzinfo=timezone.utc), True),
        (datetime(2026, 7, 17, 12, 1, 16, tzinfo=timezone.utc), False),
        (datetime(2026, 7, 17, 12, 2, 5, tzinfo=timezone.utc), False),
        (datetime(2026, 7, 17, 12, 4, 5, tzinfo=timezone.utc), False),
    ],
)
def test_safe_recovery_exercise_time_avoids_late_three_and_five_minute_boundaries(checked_at, expected):
    assert is_safe_recovery_exercise_time(checked_at) is expected


def test_recovery_exercise_telemetry_preflight_is_fail_closed():
    health = {
        "subscription": {"coverage_pct": 100.0, "redundant_coverage_pct": 100.0},
        "candle_builder": {"closed_dedup_capacity_evictions": 0},
        "shadow_evaluation": {"capture_pending": 0},
        "shards": {"0": {"connected": True}},
    }
    acceptance = {
        "version": ACCEPTANCE_SCHEMA_VERSION,
        "restart_recovery_pending": False,
        "repair_sla_breach_count": 0,
        "degraded_series_count": 0,
        "warming_series_count": 0,
        "gates": {"history_ready_100": True},
    }

    assert recovery_exercise_telemetry_rejection_reason(health, acceptance, 0) is None

    acceptance["gates"]["history_ready_100"] = False
    acceptance["warming_series_count"] = 42
    assert recovery_exercise_telemetry_rejection_reason(health, acceptance, 0) is None
    acceptance["gates"]["history_ready_100"] = True
    acceptance["warming_series_count"] = 0

    acceptance["restart_recovery_pending"] = True
    assert recovery_exercise_telemetry_rejection_reason(health, acceptance, 0) == "restart_recovery_pending"
    acceptance["restart_recovery_pending"] = False
    health["shadow_evaluation"]["capture_pending"] = 1
    assert recovery_exercise_telemetry_rejection_reason(health, acceptance, 0) == "shadow_capture_pending"
    health["shadow_evaluation"]["capture_pending"] = 0
    health["subscription"]["coverage_pct"] = 99.0
    assert recovery_exercise_telemetry_rejection_reason(health, acceptance, 0) == "subscription_coverage_incomplete"
    health["subscription"]["coverage_pct"] = 100.0
    health["subscription"]["redundant_coverage_pct"] = 99.0
    assert recovery_exercise_telemetry_rejection_reason(
        health, acceptance, 0,
    ) == "subscription_redundancy_incomplete"
    health["subscription"]["redundant_coverage_pct"] = 100.0
    health["candle_builder"]["closed_dedup_capacity_evictions"] = 1
    assert recovery_exercise_telemetry_rejection_reason(
        health, acceptance, 0,
    ) == "dedup_capacity_exhausted"
    health["candle_builder"]["closed_dedup_capacity_evictions"] = 0
    health["shards"]["0"]["connected"] = False
    assert recovery_exercise_telemetry_rejection_reason(health, acceptance, 0) == "shard_not_connected"


def test_recovery_exercise_authority_requires_exact_owner_controlled_contract(tmp_path):
    path = tmp_path / "authority.json"
    command = RecoveryExerciseCommand(
        token="f" * 32,
        shard_id=2,
        requested_at=datetime(2026, 7, 17, 12, 1, 5, tzinfo=timezone.utc),
    )

    previous_umask = os.umask(0o077)
    try:
        write_recovery_exercise_authority(command, path=path, owner_uid=os.geteuid())
    finally:
        os.umask(previous_umask)

    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert recovery_exercise_authority_matches(command, path=path, owner_uid=os.geteuid()) is True
    assert recovery_exercise_authority_matches(
        RecoveryExerciseCommand(command.token, 1, command.requested_at),
        path=path,
        owner_uid=os.geteuid(),
    ) is False
    path.chmod(0o666)
    assert recovery_exercise_authority_matches(command, path=path, owner_uid=os.geteuid()) is False
    remove_recovery_exercise_authority(path=path, owner_uid=os.geteuid())
    assert path.exists() is False
