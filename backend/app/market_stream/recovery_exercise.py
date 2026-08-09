"""Tenant-free operator contract for bounded stream recovery exercises."""

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import string
from typing import Any

from app.market_stream.acceptance import ACCEPTANCE_SCHEMA_VERSION


STREAM_RECOVERY_EXERCISE_CHANNEL = "zenith:market-stream:recovery-exercise"
STREAM_RECOVERY_EXERCISE_RESULT_PREFIX = "zenith:market-stream:recovery-exercise:result:"
STREAM_RECOVERY_EXERCISE_COOLDOWN_KEY = "zenith:market-stream:recovery-exercise:cooldown"
STREAM_RECOVERY_EXERCISE_AUTHORITY_PATH = Path("/run/zenithgrid/stream-recovery-authority.json")
RECOVERY_EXERCISE_VERSION = 1
RECOVERY_EXERCISE_COMMAND_MAX_AGE_SECONDS = 10
RECOVERY_EXERCISE_RESULT_TTL_SECONDS = 600
RECOVERY_EXERCISE_COOLDOWN_SECONDS = 600


@dataclass(frozen=True)
class RecoveryExerciseCommand:
    token: str
    shard_id: int
    requested_at: datetime


def _command_payload(command: RecoveryExerciseCommand) -> dict[str, Any]:
    return {
        "version": RECOVERY_EXERCISE_VERSION,
        "action": "reconnect_shard",
        "token": command.token,
        "shard_id": command.shard_id,
        "requested_at": command.requested_at.isoformat(),
    }


def recovery_exercise_result_key(token: str) -> str:
    if (
        not isinstance(token, str)
        or len(token) != 32
        or any(character not in string.hexdigits for character in token)
    ):
        raise ValueError("recovery exercise token must be 32 hexadecimal characters")
    return f"{STREAM_RECOVERY_EXERCISE_RESULT_PREFIX}{token.lower()}"


def parse_recovery_exercise_command(raw: Any) -> RecoveryExerciseCommand:
    try:
        if isinstance(raw, bytes):
            raw = raw.decode()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError
        token = payload.get("token")
        recovery_exercise_result_key(token)
        shard_id = payload.get("shard_id")
        requested_at = datetime.fromisoformat(payload.get("requested_at"))
        if (
            payload.get("version") != RECOVERY_EXERCISE_VERSION
            or payload.get("action") != "reconnect_shard"
            or not isinstance(shard_id, int)
            or isinstance(shard_id, bool)
            or shard_id < 0
            or requested_at.tzinfo is None
            or requested_at.utcoffset() is None
        ):
            raise ValueError
    except (TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("malformed recovery exercise command") from exc
    return RecoveryExerciseCommand(
        token=token.lower(),
        shard_id=shard_id,
        requested_at=requested_at,
    )


def write_recovery_exercise_authority(
    command: RecoveryExerciseCommand,
    *,
    path: Path = STREAM_RECOVERY_EXERCISE_AUTHORITY_PATH,
    owner_uid: int = 0,
) -> None:
    if os.geteuid() != owner_uid:
        raise PermissionError("stream recovery authority must be created by its required owner")
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    parent_stat = path.parent.stat()
    if parent_stat.st_uid != owner_uid or parent_stat.st_mode & 0o022:
        raise PermissionError("stream recovery authority directory is not owner-controlled")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o644)
    try:
        os.fchmod(fd, 0o644)
        os.write(fd, json.dumps(_command_payload(command), separators=(",", ":")).encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def remove_recovery_exercise_authority(
    *,
    path: Path = STREAM_RECOVERY_EXERCISE_AUTHORITY_PATH,
    owner_uid: int = 0,
) -> None:
    if os.geteuid() != owner_uid:
        raise PermissionError("stream recovery authority must be removed by its required owner")
    path.unlink(missing_ok=True)


def recovery_exercise_authority_matches(
    command: RecoveryExerciseCommand,
    *,
    path: Path = STREAM_RECOVERY_EXERCISE_AUTHORITY_PATH,
    owner_uid: int = 0,
) -> bool:
    try:
        file_stat = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_uid != owner_uid or file_stat.st_mode & 0o022:
            return False
        payload = json.loads(path.read_text())
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False
    return payload == _command_payload(command)


def is_safe_recovery_exercise_time(checked_at: datetime) -> bool:
    if checked_at.tzinfo is None or checked_at.utcoffset() is None or checked_at.second > 15:
        return False
    closing_minute = (int(checked_at.timestamp()) // 60) + 1
    return closing_minute % 3 != 0 and closing_minute % 5 != 0


def recovery_exercise_telemetry_rejection_reason(
    health: dict[str, Any],
    acceptance: dict[str, Any],
    shard_id: int,
) -> str | None:
    if acceptance.get("restart_recovery_pending") is not False:
        return "restart_recovery_pending"
    if (
        acceptance.get("version") != ACCEPTANCE_SCHEMA_VERSION
        or acceptance.get("gates", {}).get("history_ready_100") is not True
        or acceptance.get("warming_series_count") != 0
    ):
        return "history_not_ready"
    if acceptance.get("degraded_series_count") != 0:
        return "existing_gap"
    if acceptance.get("repair_sla_breach_count") != 0:
        return "repair_sla_breached"
    capture_pending = health.get("shadow_evaluation", {}).get("capture_pending")
    if not isinstance(capture_pending, int) or isinstance(capture_pending, bool) or capture_pending != 0:
        return "shadow_capture_pending"
    if health.get("subscription", {}).get("coverage_pct") != 100.0:
        return "subscription_coverage_incomplete"
    if health.get("subscription", {}).get("redundant_coverage_pct") != 100.0:
        return "subscription_redundancy_incomplete"
    dedup_evictions = health.get("candle_builder", {}).get("closed_dedup_capacity_evictions")
    if not isinstance(dedup_evictions, int) or isinstance(dedup_evictions, bool) or dedup_evictions != 0:
        return "dedup_capacity_exhausted"
    shards = health.get("shards", {})
    shard = shards.get(str(shard_id), shards.get(shard_id, {})) if isinstance(shards, dict) else {}
    if not isinstance(shard, dict) or shard.get("connected") is not True:
        return "shard_not_connected"
    return None
