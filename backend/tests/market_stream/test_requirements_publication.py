"""The trader publishes the stream series it warms, so an external quote
warmer (the Rust stream service, decision D) follows exactly the same
requirements without re-deriving strategy logic."""

import json
from unittest.mock import AsyncMock

import pytest

from app.market_stream.requirements_publication import (
    STREAM_REQUIREMENTS_KEY,
    publish_stream_requirements,
    requirements_document,
)


def test_document_is_sorted_versioned_and_deterministic():
    reqs = {("SOL-USD", "ONE_HOUR"): 100, ("BTC-USD", "ONE_MINUTE"): 200, ("BTC-USD", "FIVE_MINUTE"): 50}
    doc = requirements_document(reqs, updated_at="2026-09-26T00:00:00+00:00")
    assert doc["requirements"] == [["BTC-USD", "FIVE_MINUTE", 50], ["BTC-USD", "ONE_MINUTE", 200],
                                   ["SOL-USD", "ONE_HOUR", 100]]
    same = requirements_document(dict(reversed(list(reqs.items()))), updated_at="later")
    assert same["version"] == doc["version"]
    changed = requirements_document({**reqs, ("SOL-USD", "ONE_HOUR"): 101}, updated_at="x")
    assert changed["version"] != doc["version"]


def test_empty_requirements_publish_an_empty_set():
    doc = requirements_document({}, updated_at="t")
    assert doc["requirements"] == [] and doc["version"]


@pytest.mark.asyncio
async def test_publish_writes_the_document_without_expiry():
    redis = AsyncMock()
    await publish_stream_requirements(redis, {("ETH-USD", "ONE_MINUTE"): 99})
    key, raw = redis.set.await_args.args
    assert key == STREAM_REQUIREMENTS_KEY
    assert json.loads(raw)["requirements"] == [["ETH-USD", "ONE_MINUTE", 99]]
    assert "ex" not in redis.set.await_args.kwargs


@pytest.mark.asyncio
async def test_publish_failure_never_raises():
    redis = AsyncMock()
    redis.set.side_effect = ConnectionError("valkey down")
    await publish_stream_requirements(redis, {("ETH-USD", "ONE_MINUTE"): 99})  # advisory: no exception
