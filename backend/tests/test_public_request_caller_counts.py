"""Per-caller public-request minute counts (T-incr0-caller-counters).

Tests-first: the minute health line must attribute requests by CALLER
(pair_processor, gap_repair, ...) as well as by class, with no behaviour
change to pacing or retries.
"""

import asyncio
import logging

import pytest

from app.coinbase_api import public_request_health


@pytest.fixture(autouse=True)
def _reset_buckets():
    public_request_health._snapshot_endpoint_minute()
    public_request_health._snapshot_caller_minute()
    yield
    public_request_health._snapshot_endpoint_minute()
    public_request_health._snapshot_caller_minute()


def _candles():
    return "/api/v3/brokerage/market/products/ETH-USD/candles"


def test_unlabelled_request_defaults_to_other():
    """No caller scope => ('other', class) bucket."""
    public_request_health._record_endpoint_request(_candles())
    snapshot = public_request_health._snapshot_caller_minute()
    assert snapshot == {("other", "candles"): 1}


def test_every_enum_label_has_an_assignment_point():
    """No dead labels: every enum member must be assignable somewhere.

    stream_warmup was declared but never assigned (warmup.py is pure
    telemetry/math with no fetch entry point), so a zero could be misread
    as 'no warmup traffic'. Removed; warmup traffic flows through the
    backfills and counts as stream_repair.
    """
    assert "stream_warmup" not in public_request_health.CALLER_LABELS


def test_unknown_and_oversized_labels_fold_to_other():
    """Unknown or oversized labels never create new buckets (rule 12)."""
    with public_request_health.caller_scope("not-a-caller"):
        public_request_health._record_endpoint_request(_candles())
    with public_request_health.caller_scope("x" * 500):
        public_request_health._record_endpoint_request(_candles())
    snapshot = public_request_health._snapshot_caller_minute()
    assert snapshot == {("other", "candles"): 2}


@pytest.mark.asyncio
async def test_concurrent_tasks_do_not_bleed_callers():
    """Two concurrent tasks with different callers stay isolated."""

    async def fetch_as(caller, n):
        with public_request_health.caller_scope(caller):
            for _ in range(n):
                public_request_health._record_endpoint_request(_candles())
                await asyncio.sleep(0)

    await asyncio.gather(
        fetch_as("pair_processor", 5),
        fetch_as("gap_repair", 3),
    )
    snapshot = public_request_health._snapshot_caller_minute()
    assert snapshot == {
        ("pair_processor", "candles"): 5,
        ("gap_repair", "candles"): 3,
    }


def test_counts_aggregate_per_caller_and_class_and_reset():
    """Buckets key (caller, class) and reset on snapshot."""
    with public_request_health.caller_scope("pair_processor"):
        public_request_health._record_endpoint_request(_candles())
        public_request_health._record_endpoint_request(
            "/api/v3/brokerage/market/products/ETH-USD/ticker"
        )
    first = public_request_health._snapshot_caller_minute()
    assert first == {
        ("pair_processor", "candles"): 1,
        ("pair_processor", "ticker"): 1,
    }
    second = public_request_health._snapshot_caller_minute()
    assert second == {}


def test_decorated_fastapi_route_serves_200_and_counts_label():
    """A @with_caller route through TestClient serves 200 and attributes.

    The mocked transport calls the real _record_endpoint_request (what
    _public_request does on the real path), so this proves the decorator
    preserves the FastAPI route AND the label flows to the minute bucket.
    """
    from unittest.mock import MagicMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers import market_data_router

    async def fake_price(product_id: str) -> float:
        public_request_health._record_endpoint_request(
            f"/api/v3/brokerage/market/products/{product_id}/ticker"
        )
        return 50000.0

    mock_coinbase = MagicMock()
    mock_coinbase.get_current_price.side_effect = fake_price

    app = FastAPI()
    app.include_router(market_data_router.router)
    app.dependency_overrides[market_data_router.get_coinbase] = (
        lambda: mock_coinbase
    )
    response = TestClient(app).get("/api/ticker/BTC-USD")
    assert response.status_code == 200
    assert response.json()["price"] == 50000.0
    snapshot = public_request_health._snapshot_caller_minute()
    assert snapshot == {("router", "ticker"): 1}


@pytest.mark.asyncio
async def test_concurrent_same_key_fetch_counts_once_with_leader_label():
    """Single-flight followers and cache hits are NOT counted.

    N concurrent same-key list_products collapse in get_or_fetch before
    _public_request: one physical fetch, one count, the leader's label.
    """
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch

    import httpx

    from app.cache import api_cache
    from app.coinbase_api import public_market_data

    await api_cache.delete("public_all_products")
    try:
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"products": []}
        with (
            public_request_health.caller_scope("pair_processor"),
            patch.object(
                httpx.AsyncClient, "get", new=AsyncMock(return_value=response)
            ),
        ):
            results = await asyncio.gather(
                *[
                    public_market_data.list_products()
                    for _ in range(5)
                ]
            )
        assert results == [[], [], [], [], []]
        snapshot = public_request_health._snapshot_caller_minute()
        assert snapshot == {("pair_processor", "products"): 1}
    finally:
        await api_cache.delete("public_all_products")


@pytest.mark.asyncio
async def test_minute_line_carries_caller_breakdown_at_warning(caplog):
    """The minute line contains the per-caller breakdown at WARNING."""
    with public_request_health.caller_scope("pair_processor"):
        public_request_health._record_endpoint_request(_candles())
        public_request_health._record_endpoint_request(_candles())
    with caplog.at_level(
        logging.WARNING, logger="app.coinbase_api.public_request_health"
    ):
        line = await public_request_health.log_public_request_health(
            sample_delay=0.0
        )
    assert "callers=pair_processor:2" in line
    assert isinstance(line, str)
    assert line.callers == {("pair_processor", "candles"): 2}
