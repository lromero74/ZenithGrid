#!/usr/bin/env python3
"""Read-only reconciliation and forensic archive of Redis candle checkpoints.

The tool measures only Redis' retained per-series checkpoint lists against
``trading.stream_candle_history``. It does not see the trader process' volatile
queue or in-memory candle windows, and its Redis/PostgreSQL observations are
not one atomic cross-store snapshot. It never writes to either source.

Connection URLs are read only from ``ZENITH_RECONCILE_REDIS_URL`` and
``ZENITH_RECONCILE_DATABASE_URL``. They are never accepted as command-line
arguments or included in reports. With no ``--archive-dir`` the CLI prints a
reconciliation report only. Archiving requires an explicit destination.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.market_stream.candle_history_store import find_resume_holes  # noqa: E402
from app.market_stream.checkpoint import (  # noqa: E402
    CandleCheckpointStore,
    CheckpointError,
    _decode_candle,
)
from app.utils.candle_utils import TIMEFRAME_MAP  # noqa: E402


ARCHIVE_FORMAT = "zenithgrid.stream-candle-history"
DEFAULT_MAX_SERIES = 10_000
DEFAULT_MAX_CANDLES_PER_SERIES = 5_000
DEFAULT_MAX_POSTGRES_ROWS_PER_SERIES = 10_000
DEFAULT_SCAN_COUNT = 100
REPORT_SAMPLE_LIMIT = 100
PG_COMPARE_BATCH_SIZE = 500


def _utc_now_iso(epoch: float | None = None) -> str:
    moment = datetime.now(timezone.utc) if epoch is None else datetime.fromtimestamp(epoch, timezone.utc)
    return moment.isoformat().replace("+00:00", "Z")


def _raw_bytes(value: Any) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    raise TypeError("Redis returned a non-bytes payload")


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _history_prefix(store: CandleCheckpointStore) -> str:
    # Ask the canonical key builder for a known valid series instead of
    # repeating the checkpoint namespace/prefix contract here.
    sample = store.history_key("BTC-USD", "ONE_MINUTE")
    return sample.rsplit(":", 2)[0]


def _series_from_key(store: CandleCheckpointStore, key: str) -> tuple[str, str] | None:
    try:
        _, product_id, timeframe = key.rsplit(":", 2)
        if store.history_key(product_id, timeframe) != key:
            return None
        return product_id, timeframe
    except (ValueError, TypeError):
        return None


class _BoundedHistoryRedis:
    """Read-only proxy that caps the canonical store's otherwise unbounded LRANGE."""

    def __init__(self, redis: Any, max_items: int) -> None:
        self.redis = redis
        self.max_items = max_items
        self.lengths: dict[str, int] = {}
        self.entries: dict[str, list[bytes]] = {}
        self.list_calls: list[tuple[str, int, int]] = []

    async def llen(self, key: str | bytes) -> int:
        length = await self.redis.llen(key)
        self.lengths[key.decode() if isinstance(key, bytes) else key] = int(length)
        return int(length)

    async def lrange(self, key: str | bytes, start: int, end: int) -> list[bytes]:
        normalized = key.decode() if isinstance(key, bytes) else key
        if normalized in self.entries:
            return self.entries[normalized]
        if start == 0 and end == -1:
            # Read the newest bounded tail; a truncated capture is reported as
            # incomplete rather than pretending this is the entire key.
            bounded_start, bounded_end = -self.max_items, -1
        elif start >= 0 and end >= start and end - start + 1 <= self.max_items:
            bounded_start, bounded_end = start, end
        else:
            raise ValueError("unbounded or oversized Redis list read refused")
        self.list_calls.append((normalized, bounded_start, bounded_end))
        values = await self.redis.lrange(key, bounded_start, bounded_end)
        normalized_values = [_raw_bytes(value) for value in values]
        self.entries[normalized] = normalized_values
        return normalized_values


class _ArchiveWriter:
    """Write bounded source observations into an atomic private archive directory."""

    def __init__(self, destination: Path) -> None:
        self.destination = destination.expanduser().absolute()
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        if self.destination.exists():
            raise FileExistsError("archive destination already exists")
        self.staging = Path(tempfile.mkdtemp(prefix=f".{self.destination.name}.staging-", dir=self.destination.parent))
        os.chmod(self.staging, 0o700)
        self._series_path = self.staging / "series.jsonl"
        self._series_fd = os.open(self._series_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self._series_file = os.fdopen(self._series_fd, "wb")
        self._series_hash = hashlib.sha256()
        self._finalized = False

    @staticmethod
    def _payload_record(raw: bytes, index: int, decoded_start: int | None, error: str | None) -> dict[str, Any]:
        return {
            "list_index": index,
            "raw_b64": base64.b64encode(raw).decode("ascii"),
            "sha256": _digest(raw),
            "decoded_start": decoded_start,
            "valid": error is None,
            "validation_error": error,
        }

    def write_series(
        self,
        series_record: dict[str, Any],
        history_raw: list[bytes],
        checkpoint_raw: bytes | None,
    ) -> None:
        identity = series_record["identity"]
        product_id = identity["product_id"]
        timeframe = identity["timeframe"]
        payload_records = []
        for index, raw in enumerate(history_raw):
            try:
                candle = _decode_candle(product_id, timeframe, raw)
                error = None
                start = candle.start
            except CheckpointError as exc:
                error = type(exc).__name__
                start = None
            payload_records.append(self._payload_record(raw, index, start, error))
        checkpoint_record = None
        if checkpoint_raw is not None:
            try:
                checkpoint_candle = _decode_candle(product_id, timeframe, checkpoint_raw)
                checkpoint_error = None
                checkpoint_start = checkpoint_candle.start
            except CheckpointError as exc:
                checkpoint_error = type(exc).__name__
                checkpoint_start = None
            checkpoint_record = self._payload_record(checkpoint_raw, -1, checkpoint_start, checkpoint_error)
        line = _canonical_json({
            "identity": identity,
            "metadata": series_record,
            "original_payloads": {
                "history": payload_records,
                "latest_checkpoint": checkpoint_record,
            },
        }) + b"\n"
        self._series_file.write(line)
        self._series_hash.update(line)

    def finalize(self, manifest: dict[str, Any]) -> Path:
        if self._finalized:
            raise RuntimeError("archive already finalized")
        self._series_file.flush()
        os.fsync(self._series_file.fileno())
        self._series_file.close()
        manifest = {
            **{key: value for key, value in manifest.items() if key != "series"},
            "series_count": len(manifest.get("series", [])),
            "format": ARCHIVE_FORMAT,
            "format_version": 1,
            "series_file": "series.jsonl",
            "series_file_sha256": self._series_hash.hexdigest(),
        }
        manifest_bytes = _canonical_json(manifest) + b"\n"
        manifest_path = self.staging / "manifest.json"
        _write_private_file(manifest_path, manifest_bytes)
        manifest_hash = _digest(manifest_bytes)
        sums = f"{manifest_hash}  manifest.json\n{self._series_hash.hexdigest()}  series.jsonl\n".encode()
        _write_private_file(self.staging / "MANIFEST.sha256", sums)
        _fsync_directory(self.staging)
        if self.destination.exists():
            raise FileExistsError("archive destination already exists")
        os.rename(self.staging, self.destination)
        _fsync_directory(self.destination.parent)
        self._finalized = True
        return self.destination

    def abort(self) -> None:
        if self._finalized:
            return
        try:
            self._series_file.close()
        except Exception:
            pass
        shutil.rmtree(self.staging, ignore_errors=True)


def _write_private_file(path: Path, payload: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(path, 0o600)


def _fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _query_table(engine: Any) -> str:
    dialect = engine.dialect.name
    if dialect == "postgresql":
        return "trading.stream_candle_history"
    if dialect == "sqlite":
        return "stream_candle_history"
    raise ValueError("database dialect must be PostgreSQL or SQLite")


async def _postgres_snapshot(engine: Any):
    """Yield a read-only, stable database connection for supported dialects."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def connection():
        async with engine.connect() as conn:
            if engine.dialect.name == "sqlite":
                await conn.exec_driver_sql("PRAGMA query_only = ON")
                await conn.commit()
            async with conn.begin():
                if engine.dialect.name == "postgresql":
                    await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                yield conn

    return connection()


async def _read_db_series(conn: Any, table: str, identity: dict[str, Any], row_limit: int) -> dict[str, Any]:
    where = "exchange = :exchange AND product_id = :product_id AND timeframe = :timeframe"
    params = {
        "exchange": identity["exchange"],
        "product_id": identity["product_id"],
        "timeframe": identity["timeframe"],
    }
    summary = (await conn.execute(text(
        f"SELECT COUNT(*) AS row_count, MIN(start) AS min_start, MAX(start) AS max_start, "
        f"MAX(updated_at) AS latest_updated_at FROM {table} WHERE {where}"
    ), params)).mappings().one()
    starts = (await conn.execute(text(
        f"SELECT start FROM {table} WHERE {where} ORDER BY start LIMIT :row_limit"
    ), {**params, "row_limit": row_limit + 1})).scalars().all()
    return {
        "row_count": int(summary["row_count"]),
        "min_start": summary["min_start"],
        "max_start": summary["max_start"],
        "latest_updated_at": summary["latest_updated_at"],
        "starts": [int(start) for start in starts[:row_limit]],
        "starts_truncated": len(starts) > row_limit,
    }


async def _read_db_identities(
    conn: Any, table: str, exchange: str, row_limit: int
) -> tuple[list[tuple[str, str]], bool]:
    rows = (await conn.execute(text(
        f"SELECT DISTINCT product_id, timeframe FROM {table} WHERE exchange = :exchange "
        "ORDER BY product_id, timeframe LIMIT :row_limit"
    ), {"exchange": exchange, "row_limit": row_limit + 1})).all()
    identities = [(str(row[0]), str(row[1])) for row in rows[:row_limit]]
    return identities, len(rows) > row_limit


async def _postgres_starts_for_redis(
    conn: Any,
    table: str,
    identity: dict[str, Any],
    redis_starts: list[int],
) -> set[int]:
    found: set[int] = set()
    base = {
        "exchange": identity["exchange"],
        "product_id": identity["product_id"],
        "timeframe": identity["timeframe"],
    }
    for offset in range(0, len(redis_starts), PG_COMPARE_BATCH_SIZE):
        batch = redis_starts[offset:offset + PG_COMPARE_BATCH_SIZE]
        bind_names = [f"start_{index}" for index in range(len(batch))]
        placeholders = ", ".join(f":{name}" for name in bind_names)
        params = {**base, **dict(zip(bind_names, batch))}
        rows = await conn.execute(text(
            f"SELECT start FROM {table} WHERE exchange = :exchange AND product_id = :product_id "
            f"AND timeframe = :timeframe AND start IN ({placeholders})"
        ), params)
        found.update(int(row[0]) for row in rows)
    return found


def _summarize_difference(starts: set[int], limit: int = REPORT_SAMPLE_LIMIT) -> dict[str, Any]:
    ordered = sorted(starts)
    return {
        "count": len(ordered),
        "sample_starts": ordered[:limit],
        "sample_truncated": len(ordered) > limit,
    }


def _sanitize_raw_payloads(
    product_id: str, timeframe: str, raw_entries: list[bytes]
) -> tuple[dict[int, Any], list[dict[str, Any]]]:
    by_start = {}
    invalid = []
    for index, raw in enumerate(raw_entries):
        try:
            candle = _decode_candle(product_id, timeframe, raw)
            by_start[candle.start] = candle
        except CheckpointError as exc:
            invalid.append({"list_index": index, "error": type(exc).__name__})
    return by_start, invalid


def _format_db_timestamp(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


async def reconcile_stream_history(
    redis: Any,
    engine: Any,
    *,
    exchange: str = "coinbase",
    namespace: str | None = None,
    scan_count: int = DEFAULT_SCAN_COUNT,
    max_series: int = DEFAULT_MAX_SERIES,
    max_candles_per_series: int = DEFAULT_MAX_CANDLES_PER_SERIES,
    max_postgres_rows_per_series: int = DEFAULT_MAX_POSTGRES_ROWS_PER_SERIES,
    stale_after_seconds: int | None = None,
    now_epoch: float | None = None,
    archive_dir: Path | None = None,
) -> dict[str, Any]:
    """Reconcile a bounded Redis key scan against a read-only PG snapshot."""
    for name, value in (
        ("scan_count", scan_count),
        ("max_series", max_series),
        ("max_candles_per_series", max_candles_per_series),
        ("max_postgres_rows_per_series", max_postgres_rows_per_series),
    ):
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    if stale_after_seconds is not None and (
        not isinstance(stale_after_seconds, int) or isinstance(stale_after_seconds, bool) or stale_after_seconds <= 0
    ):
        raise ValueError("stale_after_seconds must be a positive integer")
    if not isinstance(exchange, str) or not exchange.strip():
        raise ValueError("exchange must be non-empty")

    captured_start = _utc_now_iso()
    now = datetime.now(timezone.utc).timestamp() if now_epoch is None else float(now_epoch)
    bounded_redis = _BoundedHistoryRedis(redis, max_candles_per_series)
    store = CandleCheckpointStore(bounded_redis, namespace=namespace, read_only=True)
    prefix = _history_prefix(store)
    pattern = f"{prefix}:*"
    table = _query_table(engine)
    writer = _ArchiveWriter(Path(archive_dir)) if archive_dir is not None else None
    report: dict[str, Any] = {
        "tool": ARCHIVE_FORMAT,
        "captured_at": captured_start,
        "complete": True,
        "limits": {
            "scan_count": scan_count,
            "max_series": max_series,
            "max_candles_per_series": max_candles_per_series,
            "max_postgres_rows_per_series": max_postgres_rows_per_series,
            "stale_after_seconds": stale_after_seconds,
        },
        "series": [],
        "coverage": {
            "scope": "Redis retained candle-history lists only",
            "redis_exchange_identity": (
                f"caller-supplied exchange={exchange}; Redis key and payload do not encode venue"
            ),
            "excluded": [
                "volatile process buffer (the live in-memory candle window)",
                "uncheckpointed queue rows and writes after each key was read",
                "Redis keys that expired or changed before this bounded scan read them",
            ],
            "unknowns": [
                "whether evicted PostgreSQL-queue rows overlap retained Redis windows",
                "ranges lost before the latest Redis checkpoint or after its TTL expired",
            ],
        },
        "snapshot": {
            "atomic": False,
            "redis_pattern": pattern,
            "postgres_isolation": (
                "repeatable-read read-only transaction"
                if engine.dialect.name == "postgresql"
                else "SQLite query_only read-only transaction"
            ),
            "note": (
                "Redis SCAN/LRANGE/TTL/GET and PostgreSQL snapshot are not coordinated; "
                "source writes may occur during capture."
            ),
        },
    }
    keys: list[str] = []
    seen: set[str] = set()
    companion_keys_skipped = 0
    scan_truncated = False
    try:
        async for raw_key in redis.scan_iter(match=pattern, count=scan_count):
            key = raw_key.decode("utf-8") if isinstance(raw_key, bytes) else str(raw_key)
            if key in seen:
                continue
            seen.add(key)
            if key.endswith(":h"):
                candidate_history_key = key[:-2]
                if (
                    _series_from_key(store, candidate_history_key) is not None
                    and store._side_key(candidate_history_key) == key
                ):
                    companion_keys_skipped += 1
                    continue
            if len(keys) >= max_series:
                scan_truncated = True
                break
            keys.append(key)
        if scan_truncated:
            report["complete"] = False
        report["scan"] = {
            "keys_seen": len(keys),
            "companion_keys_skipped": companion_keys_skipped,
            "truncated": scan_truncated,
        }
        pg_started = _utc_now_iso()
        async with await _postgres_snapshot(engine) as conn:
            redis_identities: dict[tuple[str, str], str] = {}
            for key in keys:
                parsed = _series_from_key(store, key)
                if parsed is None:
                    report["complete"] = False
                    report.setdefault("invalid_keys", []).append({"key": key, "reason": "not a canonical series key"})
                    continue
                redis_identities[parsed] = key
            database_identities, database_series_truncated = await _read_db_identities(
                conn, table, exchange, max_series
            )
            if database_series_truncated:
                report["complete"] = False
            valid_database_identities = []
            for product_id, timeframe in database_identities:
                try:
                    store.history_key(product_id, timeframe)
                    valid_database_identities.append((product_id, timeframe))
                except (CheckpointError, TypeError, ValueError):
                    report["complete"] = False
                    report.setdefault("invalid_database_identities", []).append({
                        "product_id": product_id,
                        "timeframe": timeframe,
                    })
            all_identities = sorted(set(redis_identities) | set(valid_database_identities))
            if len(all_identities) > max_series:
                all_identities = all_identities[:max_series]
                report["complete"] = False
            report["scan"]["database_series_seen"] = len(database_identities)
            report["scan"]["database_series_truncated"] = database_series_truncated
            report["scan"]["combined_series_truncated"] = (
                len(set(redis_identities) | set(valid_database_identities)) > max_series
            )
            for product_id, timeframe in all_identities:
                identity = {"exchange": exchange, "product_id": product_id, "timeframe": timeframe}
                history_key = store.history_key(product_id, timeframe)
                checkpoint_key = store.checkpoint_key(product_id, timeframe)
                series_read_started = _utc_now_iso()
                has_redis_key = (product_id, timeframe) in redis_identities
                total_list_length = await bounded_redis.llen(history_key) if has_redis_key else 0
                history_ttl = int(await redis.ttl(history_key)) if has_redis_key else -2
                checkpoint_ttl = int(await redis.ttl(checkpoint_key)) if has_redis_key else -2
                checkpoint_raw_value = await redis.get(checkpoint_key) if has_redis_key else None
                checkpoint_raw = None if checkpoint_raw_value is None else _raw_bytes(checkpoint_raw_value)
                raw_entries = await bounded_redis.lrange(history_key, 0, -1) if has_redis_key else []
                final_list_length = await bounded_redis.llen(history_key) if has_redis_key else 0
                redis_series_read_finished = _utc_now_iso()
                if has_redis_key:
                    try:
                        canonical_window = await store.load_history(
                            product_id,
                            timeframe,
                            capacity=max_candles_per_series,
                        )
                        canonical_error = None
                    except (CheckpointError, ValueError) as exc:
                        canonical_window = ()
                        canonical_error = type(exc).__name__
                else:
                    canonical_window = ()
                    canonical_error = None
                decoded_by_start, invalid = _sanitize_raw_payloads(product_id, timeframe, raw_entries)
                if invalid:
                    report["complete"] = False
                    canonical_window = ()
                    canonical_error = "CheckpointError"
                ordered_decoded = [decoded_by_start[start] for start in sorted(decoded_by_start)]
                holes = find_resume_holes(
                    ordered_decoded,
                    timeframe,
                    max_span=max_candles_per_series + 1,
                )
                list_truncated = max(total_list_length, final_list_length) > len(raw_entries)
                list_changed = total_list_length != final_list_length
                if list_truncated or list_changed:
                    report["complete"] = False
                pg = await _read_db_series(conn, table, identity, max_postgres_rows_per_series)
                pg_matching_starts = await _postgres_starts_for_redis(
                    conn, table, identity, sorted(decoded_by_start)
                )
                redis_only = set(decoded_by_start) - pg_matching_starts
                pg_start_set = set(pg["starts"])
                pg_only = pg_start_set - set(decoded_by_start)
                pg_summary_truncated = pg["starts_truncated"]
                interval = TIMEFRAME_MAP[timeframe]
                tail_start = canonical_window[-1].start if canonical_window else None
                age_seconds = None if tail_start is None else max(0, now - tail_start)
                max_age = stale_after_seconds if stale_after_seconds is not None else interval * 2
                stale_reasons = []
                if history_ttl == -2:
                    stale_reasons.append("history_key_disappeared_during_capture")
                if tail_start is None:
                    stale_reasons.append("no_trustworthy_contiguous_tail")
                elif age_seconds is not None and age_seconds > max_age:
                    stale_reasons.append("latest_contiguous_candle_exceeds_age_limit")
                checkpoint_decoded_start = None
                checkpoint_valid = False
                if checkpoint_raw is not None:
                    try:
                        checkpoint_decoded_start = _decode_candle(product_id, timeframe, checkpoint_raw).start
                        checkpoint_valid = True
                    except CheckpointError:
                        report["complete"] = False
                record = {
                    "identity": identity,
                    "redis": {
                        "read_started_at": series_read_started,
                        "read_finished_at": redis_series_read_finished,
                        "history_key": history_key,
                        "history_ttl_seconds": history_ttl,
                        "history_length": total_list_length,
                        "history_length_after_read": final_list_length,
                        "history_payloads_read": len(raw_entries),
                        "history_payloads_sha256": _digest(b"\n".join(raw_entries)),
                        "checkpoint_key": checkpoint_key,
                        "checkpoint_ttl_seconds": checkpoint_ttl,
                        "checkpoint_payload_sha256": None if checkpoint_raw is None else _digest(checkpoint_raw),
                    },
                    "redis_window": {
                        "first_decoded_start": min(decoded_by_start) if decoded_by_start else None,
                        "last_decoded_start": max(decoded_by_start) if decoded_by_start else None,
                        "contiguous_suffix_first_start": canonical_window[0].start if canonical_window else None,
                        "contiguous_suffix_last_start": tail_start,
                        "retained_count": len(canonical_window),
                        "invalid_payload_count": len(invalid),
                        "invalid_payloads": invalid,
                        "duplicate_start_count": len(raw_entries) - len(decoded_by_start) - len(invalid),
                        "hole_starts": [] if holes is None else sorted(holes),
                        "hole_analysis_incomplete": holes is None,
                        "truncated": list_truncated,
                        "list_changed_during_capture": list_changed,
                        "valid_for_restore": bool(canonical_window) and not list_truncated and not invalid,
                        "validation_error": canonical_error,
                        "latest_candle_age_seconds": age_seconds,
                        "stale_after_seconds": max_age,
                        "stale": bool(stale_reasons),
                        "stale_reasons": stale_reasons,
                        "latest_checkpoint_valid": checkpoint_valid,
                        "latest_checkpoint_start": checkpoint_decoded_start,
                    },
                    "postgres": {
                        "read_at": _utc_now_iso(),
                        "row_count": pg["row_count"],
                        "min_start": pg["min_start"],
                        "max_start": pg["max_start"],
                        "latest_updated_at": _format_db_timestamp(pg["latest_updated_at"]),
                        "starts_truncated": pg_summary_truncated,
                    },
                    "redis_only": _summarize_difference(redis_only),
                    "postgres_only": {
                        **_summarize_difference(pg_only),
                        "count_is_lower_bound": pg_summary_truncated,
                    },
                }
                if list_truncated or pg_summary_truncated:
                    report["complete"] = False
                report["series"].append(record)
                if writer is not None:
                    writer.write_series(record, raw_entries, checkpoint_raw)
                bounded_redis.entries.pop(history_key, None)
        report["snapshot"]["postgres_started_at"] = pg_started
        report["snapshot"]["postgres_finished_at"] = _utc_now_iso()
        report["captured_finished_at"] = _utc_now_iso()
        report["summary"] = {
            "series_count": len(report["series"]),
            "invalid_series_count": sum(bool(x["redis_window"]["invalid_payload_count"]) for x in report["series"]),
            "holey_series_count": sum(bool(x["redis_window"]["hole_starts"]) for x in report["series"]),
            "stale_series_count": sum(bool(x["redis_window"]["stale"]) for x in report["series"]),
            "redis_only_rows": sum(x["redis_only"]["count"] for x in report["series"]),
            "postgres_only_rows_reported": sum(x["postgres_only"]["count"] for x in report["series"]),
        }
        if writer is not None:
            destination = writer.finalize(report)
            report["archive"] = {"path": str(destination)}
        return report
    except Exception:
        if writer is not None:
            writer.abort()
        raise


def validate_archive(path: Path) -> dict[str, Any]:
    """Validate archive checksums and decode every original retained payload offline."""
    archive_dir = Path(path)
    manifest_path = archive_dir / "manifest.json"
    data_path = archive_dir / "series.jsonl"
    sums_path = archive_dir / "MANIFEST.sha256"
    result = {
        "valid": False,
        "archive_integrity_valid": False,
        "payload_validation_valid": False,
        "series_count": 0,
        "payload_count": 0,
        "invalid_payload_count": 0,
        "error": None,
    }
    try:
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        sums = sums_path.read_text(encoding="ascii").splitlines()
        expected_manifest = _digest(manifest_bytes)
        if manifest.get("series_file") != "series.jsonl":
            raise ValueError("unsupported series filename")
        expected_data = manifest["series_file_sha256"]
        if not any(line.split()[:2] == [expected_manifest, "manifest.json"] for line in sums):
            raise ValueError("manifest checksum mismatch")
        if _file_digest(data_path) != expected_data:
            raise ValueError("series data checksum mismatch")
        if not any(line.split()[:2] == [expected_data, "series.jsonl"] for line in sums):
            raise ValueError("series checksum list mismatch")
        if manifest.get("format") != ARCHIVE_FORMAT or manifest.get("format_version") != 1:
            raise ValueError("unsupported archive format")
        result["archive_integrity_valid"] = True
        payload_validation_valid = True
        with data_path.open("r", encoding="utf-8") as lines:
            for line in lines:
                record = json.loads(line)
                identity = record["identity"]
                result["series_count"] += 1
                for payload in record["original_payloads"]["history"]:
                    raw = base64.b64decode(payload["raw_b64"], validate=True)
                    result["payload_count"] += 1
                    if _digest(raw) != payload["sha256"]:
                        result["invalid_payload_count"] += 1
                        payload_validation_valid = False
                        continue
                    try:
                        candle = _decode_candle(identity["product_id"], identity["timeframe"], raw)
                        if candle.start != payload["decoded_start"]:
                            raise ValueError("decoded start does not match manifest entry")
                    except Exception:
                        result["invalid_payload_count"] += 1
                        payload_validation_valid = False
                checkpoint = record["original_payloads"]["latest_checkpoint"]
                if checkpoint is not None:
                    raw = base64.b64decode(checkpoint["raw_b64"], validate=True)
                    result["payload_count"] += 1
                    if _digest(raw) != checkpoint["sha256"]:
                        result["invalid_payload_count"] += 1
                        payload_validation_valid = False
                    else:
                        try:
                            candle = _decode_candle(identity["product_id"], identity["timeframe"], raw)
                            if candle.start != checkpoint["decoded_start"]:
                                raise ValueError("decoded checkpoint start mismatch")
                        except Exception:
                            result["invalid_payload_count"] += 1
                            payload_validation_valid = False
        if result["series_count"] != manifest.get("series_count"):
            raise ValueError("series count does not match manifest")
        result["payload_validation_valid"] = payload_validation_valid
        result["valid"] = result["archive_integrity_valid"] and payload_validation_valid
        if not result["valid"]:
            result["error"] = "one or more original candle payloads failed validation"
    except Exception as exc:
        result["error"] = type(exc).__name__
    return result


def iter_validated_history_payloads(path: Path):
    """Yield checksum-verified, canonically decoded retained history payloads.

    The complete JSONL checksum is checked in a bounded-memory pass before any
    row is yielded. Invalid candle payloads are skipped; archive-level damage
    raises ValueError. Each value is ``(identity, raw, candle, list_index)``.
    """
    archive_dir = Path(path)
    manifest_bytes = (archive_dir / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    sums = (archive_dir / "MANIFEST.sha256").read_text(encoding="ascii").splitlines()
    data_path = archive_dir / manifest["series_file"]
    data_sha = manifest["series_file_sha256"]
    if manifest.get("format") != ARCHIVE_FORMAT or manifest.get("format_version") != 1:
        raise ValueError("unsupported archive format")
    if manifest.get("series_file") != "series.jsonl" or _file_digest(data_path) != data_sha:
        raise ValueError("archive series checksum mismatch")
    if not any(line.split()[:2] == [_digest(manifest_bytes), "manifest.json"] for line in sums):
        raise ValueError("archive manifest checksum mismatch")
    if not any(line.split()[:2] == [data_sha, "series.jsonl"] for line in sums):
        raise ValueError("archive checksum list mismatch")
    with data_path.open("rb") as stream:
        series_count = sum(1 for _ in stream)
    if series_count != manifest.get("series_count"):
        raise ValueError("archive series count mismatch")
    with data_path.open("r", encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            identity = record["identity"]
            for payload in record["original_payloads"]["history"]:
                try:
                    raw = base64.b64decode(payload["raw_b64"], validate=True)
                    if _digest(raw) != payload["sha256"]:
                        continue
                    candle = _decode_candle(identity["product_id"], identity["timeframe"], raw)
                    if candle.start != payload["decoded_start"]:
                        continue
                except Exception:
                    continue
                yield identity, raw, candle, payload["list_index"]


def _database_url(value: str) -> str:
    if value.startswith("postgresql://"):
        return "postgresql+asyncpg://" + value[len("postgresql://"):]
    if value.startswith("sqlite:///") and not value.startswith("sqlite+aiosqlite:///"):
        return "sqlite+aiosqlite:///" + value[len("sqlite:///"):]
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--validate-archive",
        type=Path,
        help="validate a completed local archive without connecting to stores",
    )
    parser.add_argument("--archive-dir", type=Path, help="explicit new directory for private archive output")
    parser.add_argument("--namespace", help="optional CandleCheckpointStore namespace")
    parser.add_argument("--exchange", default="coinbase", help="PostgreSQL identity column (default: coinbase)")
    parser.add_argument("--scan-count", type=int, default=DEFAULT_SCAN_COUNT)
    parser.add_argument("--max-series", type=int, default=DEFAULT_MAX_SERIES)
    parser.add_argument("--max-candles-per-series", type=int, default=DEFAULT_MAX_CANDLES_PER_SERIES)
    parser.add_argument("--max-postgres-rows-per-series", type=int, default=DEFAULT_MAX_POSTGRES_ROWS_PER_SERIES)
    parser.add_argument("--stale-after-seconds", type=int)
    parser.add_argument("--redis-url-env", default="ZENITH_RECONCILE_REDIS_URL")
    parser.add_argument("--database-url-env", default="ZENITH_RECONCILE_DATABASE_URL")
    return parser


async def _run_cli(args: argparse.Namespace) -> int:
    if args.validate_archive is not None:
        result = validate_archive(args.validate_archive)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["valid"] else 2
    redis_url = os.environ.get(args.redis_url_env)
    database_url = os.environ.get(args.database_url_env)
    if not redis_url or not database_url:
        print("required connection URL environment variable is unset", file=sys.stderr)
        return 2
    from redis.asyncio import Redis

    redis = None
    engine = None
    try:
        redis = Redis.from_url(redis_url, decode_responses=False, socket_connect_timeout=5, socket_timeout=10)
        engine = create_async_engine(_database_url(database_url), pool_pre_ping=True)
        report = await reconcile_stream_history(
            redis,
            engine,
            exchange=args.exchange,
            namespace=args.namespace,
            scan_count=args.scan_count,
            max_series=args.max_series,
            max_candles_per_series=args.max_candles_per_series,
            max_postgres_rows_per_series=args.max_postgres_rows_per_series,
            stale_after_seconds=args.stale_after_seconds,
            archive_dir=args.archive_dir,
        )
        print(json.dumps(report, sort_keys=True, default=str))
        return 0 if report["complete"] else 1
    except Exception as exc:
        # Database/Redis exceptions often embed the URL, including passwords.
        print(f"reconciliation failed ({type(exc).__name__}); source details suppressed", file=sys.stderr)
        return 2
    finally:
        if redis is not None:
            await redis.aclose()
        if engine is not None:
            await engine.dispose()


def main() -> int:
    args = build_parser().parse_args()
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    raise SystemExit(main())
