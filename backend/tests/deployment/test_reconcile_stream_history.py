"""Offline safety tests for scripts/reconcile_stream_history.py."""

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import create_async_engine


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "reconcile_stream_history.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("reconcile_stream_history", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _candle(start, *, close="2"):
    payload = {
        "v": 2,
        "s": start,
        "o": "1",
        "h": "3",
        "l": "0.5",
        "c": close,
        "q": "10",
        "n": 1,
        "x": False,
        "xn": 0,
        "xt": 0,
    }
    return json.dumps(payload, separators=(",", ":")).encode()


class FakeRedis:
    def __init__(self, lists, checkpoints=None):
        self.lists = lists
        self.checkpoints = checkpoints or {}
        self.scan_calls = []
        self.list_calls = []
        self.read_calls = []
        self.write_calls = []

    def scan_iter(self, *, match, count):
        self.scan_calls.append((match, count))

        async def iterate():
            for key in self.lists:
                if key.startswith(match.removesuffix("*")):
                    yield key.encode()

        return iterate()

    async def lrange(self, key, start, end):
        self.list_calls.append((key, start, end))
        rows = self.lists[key.decode() if isinstance(key, bytes) else key]
        if start < 0:
            start = max(len(rows) + start, 0)
        if end < 0:
            end = len(rows) + end
        return rows[start:end + 1]

    async def llen(self, key):
        self.read_calls.append(("llen", key))
        return len(self.lists[key.decode() if isinstance(key, bytes) else key])

    async def get(self, key):
        normalized = key.decode() if isinstance(key, bytes) else key
        self.read_calls.append(("get", normalized))
        return self.checkpoints.get(normalized)

    async def ttl(self, key):
        normalized = key.decode() if isinstance(key, bytes) else key
        self.read_calls.append(("ttl", normalized))
        return 80_000

    async def set(self, *args, **kwargs):
        self.write_calls.append(("set", args, kwargs))
        raise AssertionError("reconciliation must not write Redis")

    async def eval(self, *args, **kwargs):
        self.write_calls.append(("eval", args, kwargs))
        raise AssertionError("reconciliation must not execute Redis scripts")

    async def delete(self, *args, **kwargs):
        self.write_calls.append(("delete", args, kwargs))
        raise AssertionError("reconciliation must not delete Redis keys")


async def _sqlite_history(tmp_path, rows, extra_series=()):
    db_path = tmp_path / "history.sqlite"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.execute(text(
            "CREATE TABLE stream_candle_history ("
            "exchange TEXT NOT NULL, product_id TEXT NOT NULL, timeframe TEXT NOT NULL, "
            "start INTEGER NOT NULL, updated_at TEXT, PRIMARY KEY(exchange, product_id, timeframe, start))"
        ))
        for start in rows:
            await conn.execute(
                text(
                    "INSERT INTO stream_candle_history "
                    "(exchange, product_id, timeframe, start, updated_at) "
                    "VALUES (:exchange, :product, :timeframe, :start, :updated_at)"
                ),
                {
                    "exchange": "coinbase",
                    "product": "BTC-USD",
                    "timeframe": "ONE_MINUTE",
                    "start": start,
                    "updated_at": "2026-10-25T00:00:00+00:00",
                },
            )
        for exchange, product, timeframe, start in extra_series:
            await conn.execute(
                text(
                    "INSERT INTO stream_candle_history "
                    "(exchange, product_id, timeframe, start, updated_at) "
                    "VALUES (:exchange, :product, :timeframe, :start, :updated_at)"
                ),
                {
                    "exchange": exchange,
                    "product": product,
                    "timeframe": timeframe,
                    "start": start,
                    "updated_at": "2026-10-25T00:00:00+00:00",
                },
            )
    return engine


@pytest.mark.asyncio
async def test_reconcile_reports_identity_differences_holes_and_staleness_read_only(tmp_path):
    tool = _load_tool()
    history_key = "zenith:market-stream:candle-history:BTC-USD:ONE_MINUTE"
    checkpoint_key = "zenith:market-stream:candle:BTC-USD:ONE_MINUTE"
    rows = [_candle(60), _candle(120), _candle(240)]
    redis = FakeRedis({history_key: rows}, {checkpoint_key: _candle(240)})
    engine = await _sqlite_history(tmp_path, [60, 120, 180, 300])
    statements = []
    event.listen(
        engine.sync_engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, params, context, executemany: statements.append(statement),
    )
    try:
        report = await tool.reconcile_stream_history(
            redis,
            engine,
            exchange="coinbase",
            now_epoch=100_000,
            stale_after_seconds=120,
        )
    finally:
        await engine.dispose()

    series = report["series"][0]
    assert series["redis_only"]["count"] == 1
    assert series["redis_only"]["sample_starts"] == [240]
    assert series["postgres_only"]["count"] == 2
    assert series["postgres_only"]["sample_starts"] == [180, 300]
    assert series["redis_window"]["hole_starts"] == [180]
    assert series["redis_window"]["stale"] is True
    assert series["redis_window"]["invalid_payload_count"] == 0
    assert report["snapshot"]["atomic"] is False
    assert any("volatile process buffer" in item for item in report["coverage"]["excluded"])
    assert redis.write_calls == []
    assert all(start.strip().upper().startswith(("SELECT", "PRAGMA")) for start in statements)


@pytest.mark.asyncio
async def test_redis_lists_are_read_with_explicit_bound_and_truncation_is_reported(tmp_path):
    tool = _load_tool()
    history_key = "zenith:market-stream:candle-history:BTC-USD:ONE_MINUTE"
    redis = FakeRedis({history_key: [_candle(60), _candle(120), _candle(180)]})
    engine = await _sqlite_history(tmp_path, [60, 120, 180])
    try:
        report = await tool.reconcile_stream_history(
            redis, engine, max_candles_per_series=2, now_epoch=1_000
        )
    finally:
        await engine.dispose()
    assert redis.list_calls == [(history_key, -2, -1)]
    assert report["series"][0]["redis_window"]["retained_count"] == 2
    assert report["series"][0]["redis_window"]["truncated"] is True
    assert report["complete"] is False


@pytest.mark.asyncio
async def test_postgres_only_series_without_redis_key_are_reported(tmp_path):
    tool = _load_tool()
    redis = FakeRedis({})
    engine = await _sqlite_history(
        tmp_path,
        [],
        extra_series=[("coinbase", "ETH-USD", "ONE_MINUTE", 60)],
    )
    try:
        report = await tool.reconcile_stream_history(redis, engine, now_epoch=1000)
    finally:
        await engine.dispose()
    assert report["scan"]["database_series_seen"] == 1
    assert report["series"][0]["identity"] == {
        "exchange": "coinbase",
        "product_id": "ETH-USD",
        "timeframe": "ONE_MINUTE",
    }
    assert report["series"][0]["postgres_only"]["sample_starts"] == [60]
    assert report["series"][0]["redis_window"]["retained_count"] == 0


@pytest.mark.asyncio
async def test_history_companion_hash_is_ignored_without_using_series_quota(tmp_path):
    tool = _load_tool()
    history_key = "zenith:market-stream:candle-history:BTC-USD:ONE_MINUTE"
    checkpoint_key = "zenith:market-stream:candle:BTC-USD:ONE_MINUTE"
    companion_key = history_key + ":h"
    redis = FakeRedis({companion_key: [], history_key: [_candle(60)]}, {checkpoint_key: _candle(60)})
    engine = await _sqlite_history(tmp_path, [60])
    try:
        report = await tool.reconcile_stream_history(redis, engine, max_series=1, now_epoch=100)
    finally:
        await engine.dispose()
    assert report["complete"] is True
    assert report["scan"]["companion_keys_skipped"] == 1
    assert report["scan"]["keys_seen"] == 1
    assert report["scan"]["truncated"] is False
    assert report["series"][0]["identity"]["product_id"] == "BTC-USD"


@pytest.mark.asyncio
async def test_noncanonical_redis_key_still_marks_scan_incomplete(tmp_path):
    tool = _load_tool()
    invalid_key = "zenith:market-stream:candle-history:bad-key"
    redis = FakeRedis({invalid_key: []})
    engine = await _sqlite_history(tmp_path, [])
    try:
        report = await tool.reconcile_stream_history(redis, engine, now_epoch=100)
    finally:
        await engine.dispose()
    assert report["complete"] is False
    assert report["invalid_keys"] == [{"key": invalid_key, "reason": "not a canonical series key"}]


@pytest.mark.asyncio
async def test_archive_is_atomic_private_preserves_raw_payloads_and_validates_offline(tmp_path):
    tool = _load_tool()
    history_key = "zenith:market-stream:candle-history:BTC-USD:ONE_MINUTE"
    checkpoint_key = "zenith:market-stream:candle:BTC-USD:ONE_MINUTE"
    raw = _candle(60)
    redis = FakeRedis({history_key: [raw]}, {checkpoint_key: raw})
    engine = await _sqlite_history(tmp_path, [60])
    destination = tmp_path / "archive"
    try:
        report = await tool.reconcile_stream_history(
            redis, engine, archive_dir=destination, now_epoch=100
        )
    finally:
        await engine.dispose()

    assert report["archive"]["path"] == str(destination)
    assert os.stat(destination).st_mode & 0o777 == 0o700
    for name in ("manifest.json", "series.jsonl", "MANIFEST.sha256"):
        assert os.stat(destination / name).st_mode & 0o777 == 0o600
    manifest_bytes = (destination / "manifest.json").read_bytes()
    expected_manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
    assert expected_manifest_hash in (destination / "MANIFEST.sha256").read_text()
    archive_series = json.loads((destination / "series.jsonl").read_text().splitlines()[0])
    payload = archive_series["original_payloads"]["history"][0]
    assert base64.b64decode(payload["raw_b64"]) == raw
    assert payload["sha256"] == hashlib.sha256(raw).hexdigest()
    assert tool.validate_archive(destination)["valid"] is True
    validated = list(tool.iter_validated_history_payloads(destination))
    assert len(validated) == 1
    assert validated[0][0] == {"exchange": "coinbase", "product_id": "BTC-USD", "timeframe": "ONE_MINUTE"}
    assert validated[0][1] == raw
    assert validated[0][2].start == 60
    assert validated[0][3] == 0


def test_offline_archive_validation_rejects_payload_or_manifest_tampering(tmp_path):
    tool = _load_tool()
    archive = tmp_path / "archive"
    archive.mkdir()
    data = b""
    (archive / "series.jsonl").write_bytes(data)
    manifest = {
        "format": tool.ARCHIVE_FORMAT,
        "format_version": 1,
        "series_count": 0,
        "series_file": "series.jsonl",
        "series_file_sha256": hashlib.sha256(data).hexdigest(),
    }
    manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    (archive / "manifest.json").write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    data_sha = hashlib.sha256(data).hexdigest()
    (archive / "MANIFEST.sha256").write_text(
        f"{manifest_sha}  manifest.json\n{data_sha}  series.jsonl\n"
    )
    assert tool.validate_archive(archive)["valid"] is True
    (archive / "series.jsonl").write_bytes(b"{}\nchanged\n")
    assert tool.validate_archive(archive)["valid"] is False


@pytest.mark.asyncio
async def test_archive_preserves_invalid_raw_candle_and_stream_reader_skips_it(tmp_path):
    tool = _load_tool()
    history_key = "zenith:market-stream:candle-history:BTC-USD:ONE_MINUTE"
    redis = FakeRedis({history_key: [b"{bad json"]})
    engine = await _sqlite_history(tmp_path, [])
    destination = tmp_path / "corrupt-archive"
    try:
        report = await tool.reconcile_stream_history(redis, engine, archive_dir=destination, now_epoch=100)
    finally:
        await engine.dispose()
    payload = json.loads((destination / "series.jsonl").read_text().splitlines()[0])
    assert base64.b64decode(payload["original_payloads"]["history"][0]["raw_b64"]) == b"{bad json"
    assert report["series"][0]["redis_window"]["invalid_payload_count"] == 1
    assert tool.validate_archive(destination)["valid"] is False
    assert list(tool.iter_validated_history_payloads(destination)) == []


@pytest.mark.asyncio
async def test_checkpoint_store_is_constructed_read_only_with_incremental_path_on(
    tmp_path, monkeypatch
):
    """Pin the read-only guard the whole suite depends on.

    ``CandleCheckpointStore.load_history`` primes side keys with ``redis.set``
    whenever the incremental fast path is on and the store is not read-only.
    Forcing the flag on here reproduces the production condition: if the
    ``read_only=True`` construction arg is ever dropped, ``FakeRedis.set``
    raises and this test fails instead of silently covering a writer.
    """
    tool = _load_tool()
    history_key = "zenith:market-stream:candle-history:BTC-USD:ONE_MINUTE"
    redis = FakeRedis({history_key: [_candle(60)]})
    engine = await _sqlite_history(tmp_path, [60])
    checkpoint_module = importlib.import_module("app.market_stream.checkpoint")
    monkeypatch.setattr(checkpoint_module, "incremental_enabled", lambda: True)
    seen = {}
    real_store = tool.CandleCheckpointStore

    def recording_store(wrapped_redis, *, namespace, read_only):
        seen["read_only"] = read_only
        return real_store(wrapped_redis, namespace=namespace, read_only=read_only)

    monkeypatch.setattr(tool, "CandleCheckpointStore", recording_store)
    try:
        await tool.reconcile_stream_history(redis, engine, now_epoch=1_000)
    finally:
        await engine.dispose()
    assert seen.get("read_only") is True
    assert redis.write_calls == []
