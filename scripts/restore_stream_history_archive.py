#!/usr/bin/env python3
"""Restore archived stream candle history into trading.stream_candle_history.

Insert-missing-only: rows use ON CONFLICT DO NOTHING on the primary key
(exchange, product_id, timeframe, start), so an existing PostgreSQL canonical
row is never overwritten. The whole archive is verified offline (checksums,
format, every retained payload decoded canonically) before any DB write; a
corrupt archive makes zero writes.

Default is a dry run. Pass --apply to write. DATABASE_URL is read from the
environment only and is never printed.

Each batch is one transaction. A failing batch rolls back completely and the
run stops, reporting ``incomplete`` with the failing batch number. Batches
already committed stay; re-running is idempotent.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy.dialects.postgresql import insert as pg_insert  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.market_stream.candle_history_store import (  # noqa: E402
    DEFAULT_HISTORY_EXCHANGE,
    _to_record,
)
from app.models.trading import StreamCandleHistory  # noqa: E402
from reconcile_stream_history import (  # noqa: E402
    iter_validated_history_payloads,
    validate_archive,
)

SUPPORTED_EXCHANGES = frozenset({DEFAULT_HISTORY_EXCHANGE})
DEFAULT_BATCH_SIZE = 500
CONFLICT_COLUMNS = ["exchange", "product_id", "timeframe", "start"]
ROW_FIELDS = (
    "exchange",
    "product_id",
    "timeframe",
    "start",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "trade_count",
    "is_synthetic",
    "synthetic_count",
    "synthetic_total",
)


class ArchiveInvalidError(ValueError):
    """The archive failed offline verification; nothing may be written."""


class IncompleteArchiveError(ValueError):
    """Apply refused: the manifest is not complete and --allow-incomplete was not given."""


@dataclass
class RestorePlan:
    candidate_rows: int = 0
    rejected_rows: int = 0
    invalid_payloads: int = 0
    complete: bool = False


@dataclass
class RestoreReport:
    applied: bool = False
    candidate_rows: int = 0
    inserted: int = 0
    existing: int = 0
    rejected: int = 0
    complete: bool = False
    incomplete: bool = False
    failed_batch: int | None = None
    error: str | None = None


def _verified_archive(archive_dir: Path) -> dict[str, Any]:
    result = validate_archive(archive_dir)
    if not result["valid"]:
        raise ArchiveInvalidError(result.get("error") or "archive failed validation")
    return result


def _archive_complete(archive_dir: Path) -> bool:
    manifest = json.loads((archive_dir / "manifest.json").read_bytes())
    return manifest.get("complete") is True


def iter_restore_rows(archive_dir: Path, counts: dict[str, int] | None = None):
    """Yield insertable row dicts for supported venues; count venue rejects.

    Mapping goes through the canonical ``_to_record`` so restored fields match
    the live store's own write path. Callers must verify the archive first.
    """
    tally = counts if counts is not None else {}
    tally.setdefault("rejected", 0)
    for identity, _raw, candle, _index in iter_validated_history_payloads(Path(archive_dir)):
        exchange = identity["exchange"]
        if exchange not in SUPPORTED_EXCHANGES:
            tally["rejected"] += 1
            continue
        record = _to_record(candle, exchange)
        yield {field: getattr(record, field) for field in ROW_FIELDS}


def plan_restore(archive_dir: Path) -> RestorePlan:
    """Offline dry run: verify the archive and count what an apply would insert."""
    verification = _verified_archive(Path(archive_dir))
    counts: dict[str, int] = {}
    candidates = sum(1 for _ in iter_restore_rows(Path(archive_dir), counts))
    return RestorePlan(
        candidate_rows=candidates,
        rejected_rows=counts["rejected"] + verification["invalid_payload_count"],
        invalid_payloads=verification["invalid_payload_count"],
        complete=_archive_complete(Path(archive_dir)),
    )


async def _insert_batch(conn: Any, rows: list[dict[str, Any]]) -> int:
    """Insert rows missing from PG; return how many were actually inserted."""
    table = StreamCandleHistory.__table__
    statement = (
        pg_insert(table)
        .values(rows)
        .on_conflict_do_nothing(index_elements=CONFLICT_COLUMNS)
        .returning(table.c.start)
    )
    result = await conn.execute(statement)
    return len(result.fetchall())


def _async_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://"):]
    return database_url


async def run_restore(
    archive_dir: Path,
    database_url: str,
    *,
    apply: bool,
    batch_size: int = DEFAULT_BATCH_SIZE,
    allow_incomplete: bool = False,
) -> RestoreReport:
    """Verify, then (only when apply) insert missing rows in bounded batches.

    An incomplete capture (manifest complete is not True) is refused for apply
    unless allow_incomplete is set. The refusal happens before any connection.
    With allow_incomplete the verified missing rows are inserted and the report
    stays incomplete: that is not a recovery proof.
    """
    archive_dir = Path(archive_dir)
    plan = plan_restore(archive_dir)
    if apply and not plan.complete and not allow_incomplete:
        raise IncompleteArchiveError("archive manifest is incomplete; pass --allow-incomplete to apply it")
    report = RestoreReport(
        applied=apply,
        candidate_rows=plan.candidate_rows,
        rejected=plan.rejected_rows,
        complete=plan.complete,
        incomplete=not plan.complete,
    )
    if not apply:
        return report

    engine = create_async_engine(_async_url(database_url))
    try:
        batch: list[dict[str, Any]] = []
        batch_number = 0
        for row in iter_restore_rows(archive_dir):
            batch.append(row)
            if len(batch) >= batch_size:
                batch_number += 1
                if not await _write_batch(engine, batch, batch_number, report):
                    return report
                batch = []
        if batch:
            batch_number += 1
            await _write_batch(engine, batch, batch_number, report)
    finally:
        await engine.dispose()
    return report


async def _write_batch(engine: Any, batch: list[dict[str, Any]], number: int, report: RestoreReport) -> bool:
    try:
        async with engine.begin() as conn:
            inserted = await _insert_batch(conn, batch)
    except Exception as exc:  # the batch rolled back; never echo the URL or driver text
        report.incomplete = True
        report.failed_batch = number
        report.error = type(exc).__name__
        return False
    report.inserted += inserted
    report.existing += len(batch) - inserted
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("archive_dir", type=Path)
    parser.add_argument("--apply", action="store_true", help="write rows (default is a dry run)")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="apply verified rows from an incomplete capture; the run still reports incomplete",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.batch_size < 1:
        print("error: --batch-size must be >= 1", file=sys.stderr)
        return 2
    database_url = os.environ.get("DATABASE_URL", "")
    if args.apply and not database_url:
        print("error: DATABASE_URL must be set for --apply", file=sys.stderr)
        return 2
    try:
        if args.apply:
            report = asyncio.run(
                run_restore(
                    args.archive_dir,
                    database_url,
                    apply=True,
                    batch_size=args.batch_size,
                    allow_incomplete=args.allow_incomplete,
                )
            )
        else:
            report = asyncio.run(run_restore(args.archive_dir, "", apply=False, batch_size=args.batch_size))
    except ArchiveInvalidError as exc:
        print(f"refused: archive failed verification ({exc})", file=sys.stderr)
        return 3
    except IncompleteArchiveError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 4
    print(json.dumps(asdict(report), sort_keys=True))
    return 1 if report.incomplete else 0


if __name__ == "__main__":
    raise SystemExit(main())
