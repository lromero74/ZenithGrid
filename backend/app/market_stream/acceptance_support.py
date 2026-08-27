"""Shared serialization and time helpers for stream-acceptance accounting."""

import math
from datetime import datetime
from typing import Any

from app.market_stream.acceptance_targets import ONE_MINUTE_SECONDS


ACCEPTANCE_REDIS_KEY = "zenith:market-stream:acceptance"
ACCEPTANCE_SCHEMA_VERSION = 22
ACCEPTANCE_TTL_SECONDS = 15 * 24 * 60 * 60
STARTUP_ACCEPTANCE_RESET_REASONS = frozenset({
    "snapshot_missing",
    "snapshot_incompatible",
    "snapshot_stale",
    "snapshot_restore_failed",
})


def next_full_bucket(started_at: datetime) -> int:
    return math.ceil(started_at.timestamp() / ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS


def serialize_series(key: tuple[str, str]) -> str:
    return f"{key[0]}|{key[1]}"


def serialize_bucket(key: tuple[str, int]) -> str:
    return f"{key[0]}|{key[1]}"


def deserialize_bucket(value: Any) -> tuple[str, int]:
    if not isinstance(value, str):
        raise ValueError("acceptance bucket key is invalid")
    product_id, separator, raw_start = value.rpartition("|")
    if not separator or not product_id:
        raise ValueError("acceptance bucket key is invalid")
    try:
        start = int(raw_start)
    except ValueError as exc:
        raise ValueError("acceptance bucket key is invalid") from exc
    if start < 0 or start % ONE_MINUTE_SECONDS:
        raise ValueError("acceptance bucket key is invalid")
    return product_id, start


def deserialize_series(value: Any) -> tuple[str, str]:
    if not isinstance(value, str):
        raise ValueError("acceptance series key is invalid")
    product_id, separator, timeframe = value.partition("|")
    if not separator or not product_id or not timeframe:
        raise ValueError("acceptance series key is invalid")
    return product_id, timeframe


def parse_aware(value: Any, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"acceptance {field} is invalid")
    return require_aware(datetime.fromisoformat(value), f"acceptance {field}")


def require_aware(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value


def ratio_pct(numerator: int, denominator: int) -> float | None:
    return (numerator / denominator) * 100 if denominator else None
