"""Tests for the offline-validated, insert-missing-only history restore.

Archive fixtures follow the zenithgrid.stream-candle-history v1 layout that
scripts/reconcile_stream_history.py writes. Payloads use the canonical v2
checkpoint JSON that app.market_stream.checkpoint._decode_candle accepts.

DB tests need RESTORE_TEST_DATABASE_URL (asyncpg URL to a throwaway database
with parity/schema.sql loaded). Without it they print SKIPPED and return.
"""

import asyncio
import base64
import hashlib
import importlib.util
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "restore_stream_history_archive.py"
_spec = importlib.util.spec_from_file_location("restore_stream_history_archive", SCRIPT)
restore = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = restore  # dataclasses resolves its module through sys.modules
_spec.loader.exec_module(restore)

BASE_START = 1_750_000_000 - (1_750_000_000 % 60)  # aligned to ONE_MINUTE


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _payload(start: int, *, o="100.5", h="101.0", low="99.0", c="100.25", q="3.5", n=7, synthetic=False):
    body = {
        "v": 2,
        "s": start,
        "n": n,
        "o": o,
        "h": h,
        "l": low,
        "c": c,
        "q": q,
        "x": synthetic,
        "xn": 0,
        "xt": 0,
    }
    return json.dumps(body, separators=(",", ":")).encode()


def _history_entry(index: int, raw: bytes, decoded_start: int, *, sha_override: str | None = None):
    return {
        "list_index": index,
        "raw_b64": base64.b64encode(raw).decode("ascii"),
        "sha256": sha_override or _digest(raw),
        "decoded_start": decoded_start,
        "valid": True,
        "validation_error": None,
    }


def make_archive(root: Path, series: list[dict], *, complete: bool = True) -> Path:
    """series: [{"exchange", "product_id", "timeframe", "raws": [(start, raw_bytes), ...]}]"""
    root.mkdir(parents=True, exist_ok=True)
    lines = []
    for spec in series:
        history = [
            _history_entry(i, raw, start) for i, (start, raw) in enumerate(spec["raws"])
        ]
        record = {
            "identity": {
                "exchange": spec["exchange"],
                "product_id": spec["product_id"],
                "timeframe": spec["timeframe"],
            },
            "metadata": {},
            "original_payloads": {"history": history, "latest_checkpoint": None},
        }
        lines.append(json.dumps(record, sort_keys=True))
    data = ("\n".join(lines) + "\n").encode()
    (root / "series.jsonl").write_bytes(data)
    manifest = {
        "format": "zenithgrid.stream-candle-history",
        "format_version": 1,
        "series_file": "series.jsonl",
        "series_file_sha256": _digest(data),
        "series_count": len(series),
        "complete": complete,
    }
    manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
    (root / "manifest.json").write_bytes(manifest_bytes)
    sums = (
        f"{_digest(manifest_bytes)}  manifest.json\n"
        f"{_digest(data)}  series.jsonl\n"
    )
    (root / "MANIFEST.sha256").write_text(sums, encoding="ascii")
    return root


def _coinbase_archive(root: Path, product: str = "BTC-USD") -> Path:
    raws = [(BASE_START, _payload(BASE_START)), (BASE_START + 60, _payload(BASE_START + 60, c="100.75", n=9))]
    return make_archive(root, [
        {"exchange": "coinbase", "product_id": product, "timeframe": "ONE_MINUTE", "raws": raws},
    ])


# ---------- pure, always run ----------

def test_plan_on_valid_archive_reports_candidates_without_db(tmp_path):
    archive = _coinbase_archive(tmp_path / "a")
    plan = restore.plan_restore(archive)
    assert plan.candidate_rows == 2
    assert plan.rejected_rows == 0
    assert plan.complete is True


def test_plan_refuses_checksum_corrupt_archive(tmp_path):
    archive = _coinbase_archive(tmp_path / "a")
    data = archive / "series.jsonl"
    data.write_bytes(data.read_bytes().replace(b"BTC-USD", b"BTC-XSD"))
    with pytest.raises(restore.ArchiveInvalidError):
        restore.plan_restore(archive)


def test_plan_refuses_payload_with_bad_checksum(tmp_path):
    raw = _payload(BASE_START)
    archive = make_archive(tmp_path / "a", [
        {"exchange": "coinbase", "product_id": "BTC-USD", "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START, raw)]},
    ])
    # Rebuild the single payload with a wrong sha while keeping archive checksums valid.
    lines = [json.loads(line) for line in (archive / "series.jsonl").read_text().splitlines()]
    lines[0]["original_payloads"]["history"][0]["sha256"] = "0" * 64
    data = ("\n".join(json.dumps(line, sort_keys=True) for line in lines) + "\n").encode()
    (archive / "series.jsonl").write_bytes(data)
    manifest = json.loads((archive / "manifest.json").read_bytes())
    manifest["series_file_sha256"] = _digest(data)
    manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
    (archive / "manifest.json").write_bytes(manifest_bytes)
    (archive / "MANIFEST.sha256").write_text(
        f"{_digest(manifest_bytes)}  manifest.json\n{_digest(data)}  series.jsonl\n", encoding="ascii"
    )
    with pytest.raises(restore.ArchiveInvalidError):
        restore.plan_restore(archive)


def test_plan_rejects_unsupported_venue_rows_but_keeps_coinbase(tmp_path):
    archive = make_archive(tmp_path / "a", [
        {"exchange": "coinbase", "product_id": "BTC-USD", "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START, _payload(BASE_START))]},
        {"exchange": "kraken", "product_id": "BTC-USD", "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START, _payload(BASE_START))]},
    ])
    plan = restore.plan_restore(archive)
    assert plan.candidate_rows == 1
    assert plan.rejected_rows == 1


def test_incomplete_archive_is_reported_incomplete(tmp_path):
    archive = make_archive(tmp_path / "a", [
        {"exchange": "coinbase", "product_id": "BTC-USD", "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START, _payload(BASE_START))]},
    ], complete=False)
    assert restore.plan_restore(archive).complete is False


def test_restored_fields_match_original_canonical_candle(tmp_path):
    raw = _payload(BASE_START, o="100.5", h="101.0", low="99.0", c="100.25", q="3.5", n=7)
    archive = make_archive(tmp_path / "a", [
        {"exchange": "coinbase", "product_id": "BTC-USD", "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START, raw)]},
    ])
    rows = list(restore.iter_restore_rows(archive))
    assert len(rows) == 1
    row = rows[0]
    assert row["exchange"] == "coinbase"
    assert row["product_id"] == "BTC-USD"
    assert row["timeframe"] == "ONE_MINUTE"
    assert row["start"] == BASE_START
    assert row["open"] == Decimal("100.5")
    assert row["high"] == Decimal("101.0")
    assert row["low"] == Decimal("99.0")
    assert row["close"] == Decimal("100.25")
    assert row["volume"] == Decimal("3.5")
    assert row["trade_count"] == 7
    assert row["is_synthetic"] is False


# ---------- DB behaviour (needs RESTORE_TEST_DATABASE_URL) ----------

DB_URL = os.environ.get("RESTORE_TEST_DATABASE_URL")


def _db_or_skip(name: str):
    if not DB_URL:
        print(f"SKIPPED {name}: RESTORE_TEST_DATABASE_URL not set")
        return None
    return DB_URL


async def _count(url: str, product_id: str) -> int:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT count(*) FROM trading.stream_candle_history WHERE product_id = :p"),
                {"p": product_id},
            )
            return result.scalar_one()
    finally:
        await engine.dispose()


async def _clear(url: str, product_id: str) -> None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM trading.stream_candle_history WHERE product_id = :p"), {"p": product_id}
            )
    finally:
        await engine.dispose()


def test_dry_run_makes_zero_writes(tmp_path):
    url = _db_or_skip("dry_run_makes_zero_writes")
    if url is None:
        return
    product = "RSTDRY-USD"
    asyncio.run(_clear(url, product))
    archive = make_archive(tmp_path / "a", [
        {"exchange": "coinbase", "product_id": product, "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START, _payload(BASE_START))]},
    ])
    report = asyncio.run(restore.run_restore(archive, url, apply=False))
    assert report.applied is False
    assert report.inserted == 0
    assert asyncio.run(_count(url, product)) == 0


def test_corrupt_archive_makes_zero_writes(tmp_path):
    url = _db_or_skip("corrupt_archive_makes_zero_writes")
    if url is None:
        return
    product = "RSTCOR-USD"
    asyncio.run(_clear(url, product))
    archive = make_archive(tmp_path / "a", [
        {"exchange": "coinbase", "product_id": product, "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START, _payload(BASE_START))]},
    ])
    data = archive / "series.jsonl"
    data.write_bytes(data.read_bytes().replace(product.encode(), b"RSTCOX-USD"))
    with pytest.raises(restore.ArchiveInvalidError):
        asyncio.run(restore.run_restore(archive, url, apply=True))
    assert asyncio.run(_count(url, product)) == 0


def test_apply_inserts_missing_rows_and_matches_canonical_fields(tmp_path):
    url = _db_or_skip("apply_inserts_missing_rows")
    if url is None:
        return
    product = "RSTFLD-USD"
    asyncio.run(_clear(url, product))
    archive = _coinbase_archive(tmp_path / "a", product=product)
    report = asyncio.run(restore.run_restore(archive, url, apply=True))
    assert report.inserted == 2
    assert report.existing == 0
    assert asyncio.run(_count(url, product)) == 2
    fields = asyncio.run(_fetch_fields(url, product, BASE_START))
    assert fields["open"] == Decimal("100.5")
    assert fields["close"] == Decimal("100.25")
    assert fields["volume"] == Decimal("3.5")
    assert fields["trade_count"] == 7
    assert fields["is_synthetic"] is False
    asyncio.run(_clear(url, product))


async def _fetch_fields(url: str, product: str, start: int) -> dict:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            row = (await conn.execute(
                text(
                    "SELECT open, high, low, close, volume, trade_count, is_synthetic "
                    "FROM trading.stream_candle_history WHERE product_id = :p AND start = :s"
                ),
                {"p": product, "s": start},
            )).one()
            return {
                "open": Decimal(row.open),
                "high": Decimal(row.high),
                "low": Decimal(row.low),
                "close": Decimal(row.close),
                "volume": Decimal(row.volume),
                "trade_count": row.trade_count,
                "is_synthetic": row.is_synthetic,
            }
    finally:
        await engine.dispose()


async def _insert_existing(url: str, product: str, start: int, close: str) -> None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO trading.stream_candle_history (exchange, product_id, timeframe, start, open, high, "
                    "low, close, volume, trade_count, is_synthetic, synthetic_count, synthetic_total) "
                    "VALUES ('coinbase', :p, 'ONE_MINUTE', :s, 1, 2, 0.5, :c, 1, 1, false, 0, 0)"
                ),
                {"p": product, "s": start, "c": close},
            )
    finally:
        await engine.dispose()


def test_existing_canonical_row_is_never_overwritten(tmp_path):
    url = _db_or_skip("existing_row_preserved")
    if url is None:
        return
    product = "RSTEXI-USD"
    asyncio.run(_clear(url, product))
    asyncio.run(_insert_existing(url, product, BASE_START, close="77.00"))
    archive = _coinbase_archive(tmp_path / "a", product=product)
    report = asyncio.run(restore.run_restore(archive, url, apply=True))
    assert report.inserted == 1
    assert report.existing == 1
    fields = asyncio.run(_fetch_fields(url, product, BASE_START))
    assert fields["close"] == Decimal("77.00"), "canonical PG row must not be overwritten"
    asyncio.run(_clear(url, product))


def test_repeated_apply_is_idempotent(tmp_path):
    url = _db_or_skip("idempotent_apply")
    if url is None:
        return
    product = "RSTIDM-USD"
    asyncio.run(_clear(url, product))
    archive = _coinbase_archive(tmp_path / "a", product=product)
    first = asyncio.run(restore.run_restore(archive, url, apply=True))
    second = asyncio.run(restore.run_restore(archive, url, apply=True))
    assert first.inserted == 2
    assert second.inserted == 0
    assert second.existing == 2
    assert asyncio.run(_count(url, product)) == 2
    asyncio.run(_clear(url, product))


def test_failure_before_second_batch_stops_run_and_rerun_completes(tmp_path, monkeypatch):
    url = _db_or_skip("mid_batch_rollback")
    if url is None:
        return
    product = "RSTRBK-USD"
    asyncio.run(_clear(url, product))
    raws = [(BASE_START + 60 * i, _payload(BASE_START + 60 * i)) for i in range(4)]
    archive = make_archive(tmp_path / "a", [
        {"exchange": "coinbase", "product_id": product, "timeframe": "ONE_MINUTE", "raws": raws},
    ])
    real_insert = restore._insert_batch
    calls = {"n": 0}

    async def failing_second(conn, rows):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("injected batch failure")
        return await real_insert(conn, rows)

    monkeypatch.setattr(restore, "_insert_batch", failing_second)
    report = asyncio.run(restore.run_restore(archive, url, apply=True, batch_size=2))
    assert report.incomplete is True
    assert report.failed_batch == 2
    # Batch 1 (2 rows) committed; batch 2 rolled back completely; nothing from batch 2 remains.
    assert asyncio.run(_count(url, product)) == 2
    monkeypatch.setattr(restore, "_insert_batch", real_insert)
    rerun = asyncio.run(restore.run_restore(archive, url, apply=True, batch_size=2))
    assert rerun.incomplete is False
    assert rerun.inserted == 2
    assert rerun.existing == 2
    assert asyncio.run(_count(url, product)) == 4
    asyncio.run(_clear(url, product))


def test_unsupported_venue_rows_are_never_written(tmp_path):
    url = _db_or_skip("venue_isolation")
    if url is None:
        return
    product = "RSTVEN-USD"
    asyncio.run(_clear(url, product))
    archive = make_archive(tmp_path / "a", [
        {"exchange": "coinbase", "product_id": product, "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START, _payload(BASE_START))]},
        {"exchange": "kraken", "product_id": product, "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START + 60, _payload(BASE_START + 60))]},
    ])
    report = asyncio.run(restore.run_restore(archive, url, apply=True))
    assert report.inserted == 1
    assert report.rejected == 1
    assert asyncio.run(_count(url, product)) == 1
    asyncio.run(_clear(url, product))


def _incomplete_archive(root: Path, product: str = "BTC-USD") -> Path:
    return make_archive(root, [
        {"exchange": "coinbase", "product_id": product, "timeframe": "ONE_MINUTE",
         "raws": [(BASE_START, _payload(BASE_START))]},
    ], complete=False)


UNREACHABLE_URL = "postgresql+asyncpg://nobody@127.0.0.1:1/none"


def test_apply_refuses_incomplete_archive_without_allow_incomplete_before_any_connect(tmp_path):
    archive = _incomplete_archive(tmp_path / "a")
    # Unreachable URL: the guard must refuse before any connection attempt.
    with pytest.raises(restore.IncompleteArchiveError):
        asyncio.run(restore.run_restore(archive, UNREACHABLE_URL, apply=True))


def test_dry_run_on_incomplete_archive_still_reports_without_allow_incomplete(tmp_path):
    archive = _incomplete_archive(tmp_path / "a")
    report = asyncio.run(restore.run_restore(archive, UNREACHABLE_URL, apply=False))
    assert report.applied is False
    assert report.incomplete is True
    assert report.candidate_rows == 1


def test_cli_apply_incomplete_refused_without_flag(tmp_path, monkeypatch, capsys):
    archive = _incomplete_archive(tmp_path / "a")
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_URL)
    rc = restore.main([str(archive), "--apply"])
    assert rc == 4
    assert "--allow-incomplete" in capsys.readouterr().err


def test_apply_incomplete_with_allow_incomplete_inserts_and_reports_incomplete(tmp_path):
    url = _db_or_skip("incomplete_allowed_apply")
    if url is None:
        return
    product = "RSTINC-USD"
    asyncio.run(_clear(url, product))
    archive = _incomplete_archive(tmp_path / "a", product=product)
    report = asyncio.run(restore.run_restore(archive, url, apply=True, allow_incomplete=True))
    assert report.inserted == 1
    assert report.incomplete is True
    assert report.complete is False
    assert asyncio.run(_count(url, product)) == 1
    asyncio.run(_clear(url, product))


def test_mid_batch_fault_after_real_second_execute_rolls_back_second_batch(tmp_path, monkeypatch):
    url = _db_or_skip("post_execute_rollback")
    if url is None:
        return
    product = "RSTPOST-USD"
    asyncio.run(_clear(url, product))
    raws = [(BASE_START + 60 * i, _payload(BASE_START + 60 * i)) for i in range(4)]
    archive = make_archive(tmp_path / "a", [
        {"exchange": "coinbase", "product_id": product, "timeframe": "ONE_MINUTE", "raws": raws},
    ])
    real_insert = restore._insert_batch
    calls = {"n": 0}

    async def fault_after_second_execute(conn, rows):
        calls["n"] += 1
        inserted = await real_insert(conn, rows)  # real INSERT runs inside the batch transaction
        if calls["n"] == 2:
            raise RuntimeError("injected fault after the real second-batch execute")
        return inserted

    monkeypatch.setattr(restore, "_insert_batch", fault_after_second_execute)
    report = asyncio.run(restore.run_restore(archive, url, apply=True, batch_size=2))
    assert report.incomplete is True
    assert report.failed_batch == 2
    # First batch committed (2 rows); the second batch's executed rows rolled back with the transaction.
    assert asyncio.run(_count(url, product)) == 2
    asyncio.run(_clear(url, product))
