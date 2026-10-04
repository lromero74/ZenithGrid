"""Per-message quarantine expiry must not rescan every quarantined bucket.

Prod symptom (2026-10-04): ``process_trades`` runs once per websocket message
and ``_expire_quarantined_buckets`` rebuilt the full quarantined-bucket set
twice per call (13% of a core, growing with message rate and set size).
These tests pin that the per-call work is independent of how many buckets are
quarantined and that expiry semantics are unchanged.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from app.market_stream.pipeline import StreamCandlePipeline

BASE = datetime(2026, 10, 4, 12, 0, tzinfo=timezone.utc)
BASE_START = int(BASE.timestamp())


def _pipeline() -> StreamCandlePipeline:
    return StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())


def _products(count: int) -> list[str]:
    return [f"P{i}-USD" for i in range(count)]


def _count_deadline_calls(pipeline: StreamCandlePipeline) -> list[int]:
    calls = [0]
    original = pipeline.builder.final_close_deadline

    def counting(bucket_start: int) -> float:
        calls[0] += 1
        return original(bucket_start)

    pipeline.builder.final_close_deadline = counting
    return calls


@pytest.mark.parametrize("product_count", [10, 400, 2000])
@pytest.mark.asyncio
async def test_expire_work_is_independent_of_quarantined_bucket_count(product_count):
    pipeline = _pipeline()
    products = _products(product_count)
    # Three live minutes quarantined for every product; none are expired yet.
    await pipeline.quarantine_buckets(
        {(p, BASE_START + 60 * minute) for p in products for minute in range(3)},
    )
    calls = _count_deadline_calls(pipeline)

    pipeline._expire_quarantined_buckets(products, BASE)

    assert calls[0] <= 10
    assert len(pipeline._quarantined_buckets) == product_count * 3


@pytest.mark.asyncio
async def test_expire_marks_gap_and_drops_only_expired_permitted_buckets():
    pipeline = _pipeline()
    pipeline.configure_requirements({("A-USD", "ONE_MINUTE"): 3, ("B-USD", "ONE_MINUTE"): 3})
    await pipeline.quarantine_buckets(
        {("A-USD", BASE_START), ("B-USD", BASE_START), ("A-USD", BASE_START + 600)},
        restart=True,
    )
    later = BASE + timedelta(minutes=2)

    pipeline._expire_quarantined_buckets(["A-USD"], later)

    # A's old bucket expired and was gap-marked; B (not permitted) and A's future bucket stay.
    assert ("A-USD", BASE_START) not in pipeline._quarantined_buckets
    assert ("B-USD", BASE_START) in pipeline._quarantined_buckets
    assert ("A-USD", BASE_START + 600) in pipeline._quarantined_buckets
    assert ("A-USD", BASE_START) not in pipeline._restart_quarantined_buckets
    assert ("B-USD", BASE_START) in pipeline._restart_quarantined_buckets
    assert pipeline.store.get_gap_bucket_starts("A-USD", "ONE_MINUTE") == frozenset({BASE_START})
    assert pipeline.store.get_gap_bucket_starts("B-USD", "ONE_MINUTE") is None
