import asyncio
import logging
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.coinbase_api.public_market_data import PublicRateLimitError
from app.market_stream.gap_repair import MAX_LEARNED_COARSE_SEEDS, BackfillError, BoundedCandleBackfill
from app.market_stream.candle_store import CandleStore
from app.market_stream.models import ClosedCandle, ProductStreamState
from app.market_stream.repair_coordination import log_repair_result
from app.market_stream.rest_budget import StreamRestRequestBudget


@pytest.mark.asyncio
async def test_multi_page_repair_progresses_under_one_request_per_minute_owner_quota():
    now = 0.0
    emitted = []

    async def advance(delay):
        nonlocal now
        now += delay

    async def fetch(product, start, end, timeframe):
        emitted.append(now)
        return [_rest_candle(stamp) for stamp in range(start, end, 60)]

    budget = StreamRestRequestBudget(
        max_requests_per_minute=20, repair_requests_per_minute=1,
        canonical_requests_per_minute=18, parity_requests_per_minute=1,
        clock=lambda: now, sleep=advance,
    )
    backfill = BoundedCandleBackfill(
        fetch_candles=fetch, request_permit=budget.reserve_request,
        max_requests_per_run=20, max_requests_per_batch=8,
    )
    requirements = {("BTC-USD", "ONE_MINUTE"): 301, ("ETH-USD", "ONE_MINUTE"): 1}
    first = await backfill.backfill_requirements(requirements, end=60_000, batch_request_limit=1)

    assert len(first.completed[("BTC-USD", "ONE_MINUTE")]) == 301
    assert first.deferred == (("ETH-USD", "ONE_MINUTE"),)
    assert emitted == [0, 60]
    second = await backfill.backfill_requirements(requirements, end=60_000, batch_request_limit=1)
    assert ("ETH-USD", "ONE_MINUTE") in second.completed
    assert second.deferred == (("BTC-USD", "ONE_MINUTE"),)
    assert emitted == [0, 60, 120]


@pytest.mark.asyncio
@pytest.mark.parametrize("temporary_limit,expected", [(1, 1), (20, 8)])
async def test_temporary_batch_limit_cannot_enlarge_configured_soft_batch(temporary_limit, expected):
    backfill = BoundedCandleBackfill(
        fetch_candles=AsyncMock(return_value=[_rest_candle(59_940)]),
        max_requests_per_run=20, max_requests_per_batch=8,
    )
    result = await backfill.backfill_requirements(
        {(f"COIN{i}-USD", "ONE_MINUTE"): 1 for i in range(10)},
        end=60_000, batch_request_limit=temporary_limit,
    )
    assert len(result.completed) == expected
    assert result.request_count == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
async def test_backfill_rejects_invalid_temporary_soft_batch_limit(limit):
    backfill = BoundedCandleBackfill(fetch_candles=AsyncMock())
    with pytest.raises(ValueError, match="soft batch limit"):
        await backfill.backfill_requirements({}, end=60_000, batch_request_limit=limit)


@pytest.mark.asyncio
async def test_backfill_soft_batch_allows_learned_seed_overflow():
    backfill = BoundedCandleBackfill(
        fetch_candles=AsyncMock(return_value=[]), max_requests_per_run=20, max_requests_per_batch=8,
    )
    requirements = {("BTC-USD", "ONE_MINUTE"): 2101}
    first = await backfill.backfill_requirements(requirements, end=1_788_624_000)
    assert first.request_count == 8

    second = await backfill.backfill_requirements(requirements, end=1_788_624_000)

    assert 8 < second.request_count <= 20
    assert second.deferred == ()


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_backfill_rejects_invalid_soft_batch_limit(limit):
    with pytest.raises(ValueError, match="soft batch limit"):
        BoundedCandleBackfill(max_requests_per_batch=limit)


@pytest.mark.asyncio
async def test_backfill_soft_batch_preserves_priority_transport_sharing_and_hard_limit():
    fetch = AsyncMock(return_value=[])
    backfill = BoundedCandleBackfill(
        fetch_candles=fetch, max_requests_per_run=8, max_requests_per_batch=1,
    )
    backfill.configure_product_transports({"ETH-USDC": "ETH-USD"})
    priority = {("ETH-USD", "ONE_MINUTE"), ("ETH-USDC", "ONE_MINUTE")}
    oversized = ("BTC-USD", "ONE_MINUTE")

    result = await backfill.backfill_requirements(
        {**{key: 1 for key in priority}, oversized: 2401},
        end=1_788_624_000, priority_keys=priority,
    )

    assert result.request_count == 1
    assert "more requests than the per-run" in result.errors[oversized]
    assert priority <= result.errors.keys()
    fetch.assert_awaited_once()
    assert fetch.await_args.args[0] == "ETH-USD"


@pytest.mark.asyncio
@pytest.mark.parametrize("lookback,requests", [(1, 1), (2401, 9)])
async def test_backfill_soft_batch_limit_preserves_large_plan_progress(lookback, requests):
    fetch = AsyncMock(return_value=[])
    backfill = BoundedCandleBackfill(
        fetch_candles=fetch, max_requests_per_run=20, max_requests_per_batch=8,
    )
    requirements = {(f"COIN{i}-USD", "ONE_MINUTE"): lookback for i in range(10)}

    first = await backfill.backfill_requirements(requirements, end=1_788_624_000)
    assert first.request_count == (8 if lookback == 1 else requests)
    assert len(first.deferred) == (2 if lookback == 1 else 9)
    next_product = first.deferred[0][0]
    fetch.reset_mock()

    second = await backfill.backfill_requirements(requirements, end=1_788_624_000)
    assert fetch.await_args_list[0].args[0] == next_product
    assert second.request_count <= 20


def _rest_candle(start: int):
    return {
        "start": str(start),
        "open": "100",
        "high": "101",
        "low": "99",
        "close": "100.5",
        "volume": "2.5",
    }


def test_repair_error_log_includes_bounded_actionable_samples(caplog):
    result = SimpleNamespace(
        errors={
            ("SOL-USD", "ONE_HOUR"): "coverage unavailable",
            ("BTC-USD", "ONE_MINUTE"): "invalid response " + ("x" * 300),
            ("ETH-USD", "FIVE_MINUTE"): "empty candles",
            ("XRP-USD", "ONE_DAY"): "fourth error must not be logged",
        },
        deferred=(),
    )

    with caplog.at_level(logging.WARNING):
        log_repair_result(result, logger=logging.getLogger("repair-test"))

    assert "series=4" in caplog.text
    assert "BTC-USD/ONE_MINUTE: invalid response" in caplog.text
    assert "ETH-USD/FIVE_MINUTE: empty candles" in caplog.text
    assert "SOL-USD/ONE_HOUR: coverage unavailable" in caplog.text
    assert "XRP-USD" not in caplog.text
    assert ("x" * 161) not in caplog.text


@pytest.mark.asyncio
async def test_backfill_converts_rest_candles_to_oldest_first_decimal_records():
    fetch = AsyncMock(return_value=[_rest_candle(120), _rest_candle(60)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=5)

    candles = await service.backfill("BTC-USD", lookback=2, end=180)

    assert [candle.start for candle in candles] == [60, 120]
    assert all(candle.timeframe == "ONE_MINUTE" for candle in candles)
    assert all(candle.trade_count == 0 for candle in candles)
    assert candles[0].close == Decimal("100.5")
    fetch.assert_awaited_once_with("BTC-USD", 60, 180, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_backfill_discards_coinbase_inclusive_end_candle():
    fetch = AsyncMock(return_value=[_rest_candle(60), _rest_candle(120), _rest_candle(180)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    candles = await service.backfill("BTC-USD", lookback=2, end=180)

    assert [candle.start for candle in candles] == [60, 120]


@pytest.mark.asyncio
async def test_backfill_rejects_candle_beyond_coinbase_inclusive_end():
    fetch = AsyncMock(return_value=[_rest_candle(60), _rest_candle(120), _rest_candle(240)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    with pytest.raises(BackfillError, match="outside"):
        await service.backfill("BTC-USD", lookback=2, end=180)


@pytest.mark.asyncio
async def test_backfill_reports_coinbase_rate_limit_to_shared_budget_before_propagating():
    observer = Mock()
    service = BoundedCandleBackfill(
        fetch_candles=AsyncMock(side_effect=PublicRateLimitError("throttled")),
        max_requests_per_run=1,
        rate_limit_observer=observer,
    )

    with pytest.raises(PublicRateLimitError, match="throttled"):
        await service.backfill("BTC-USD", lookback=1, end=180)

    observer.assert_called_once_with()


@pytest.mark.asyncio
async def test_backfill_does_not_report_non_rate_limit_failures_as_throttling():
    observer = Mock()
    service = BoundedCandleBackfill(
        fetch_candles=AsyncMock(side_effect=RuntimeError("transport failed")),
        max_requests_per_run=1,
        rate_limit_observer=observer,
    )

    with pytest.raises(RuntimeError, match="transport failed"):
        await service.backfill("BTC-USD", lookback=1, end=180)

    observer.assert_not_called()


@pytest.mark.asyncio
async def test_alias_requirements_share_one_physical_page_and_keep_logical_candles():
    fetch = AsyncMock(return_value=[
        _rest_candle(0),
        _rest_candle(60),
        _rest_candle(120),
        _rest_candle(180),
    ])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    service.configure_product_transports({
        "BTC-USD": "BTC-USD",
        "BTC-USDC": "BTC-USD",
    })

    result = await service.backfill_requirements(
        {
            ("BTC-USD", "ONE_MINUTE"): 2,
            ("BTC-USDC", "ONE_MINUTE"): 2,
        },
        end=180,
        request_limit=1,
    )

    assert result.request_count == 1
    assert result.deferred == ()
    assert result.errors == {}
    assert set(result.completed) == {
        ("BTC-USD", "ONE_MINUTE"),
        ("BTC-USDC", "ONE_MINUTE"),
    }
    assert {
        candle.product_id
        for candle in result.completed[("BTC-USD", "ONE_MINUTE")]
    } == {"BTC-USD"}
    assert {
        candle.product_id
        for candle in result.completed[("BTC-USDC", "ONE_MINUTE")]
    } == {"BTC-USDC"}
    fetch.assert_awaited_once_with("BTC-USD", 0, 180, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_direct_alias_backfill_fetches_transport_and_returns_logical_identity():
    fetch = AsyncMock(return_value=[_rest_candle(60)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    service.configure_product_transports({"BTC-USDC": "BTC-USD"})

    candles = await service.backfill("BTC-USDC", lookback=1, end=120)

    assert [candle.product_id for candle in candles] == ["BTC-USDC"]
    fetch.assert_awaited_once_with("BTC-USD", 60, 120, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_alias_gap_repair_replaces_logical_store_history_from_transport():
    fetch = AsyncMock(return_value=[_rest_candle(60)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    service.configure_product_transports({"BTC-USDC": "BTC-USD"})
    store = CandleStore()
    store.set_requirement("BTC-USDC", "ONE_MINUTE", 1)

    candles = await service.repair_gap(store, "BTC-USDC", lookback=1, end=120)

    assert [candle.product_id for candle in candles] == ["BTC-USDC"]
    assert store.get_history("BTC-USDC", "ONE_MINUTE") == candles
    assert store.get_history("BTC-USD", "ONE_MINUTE") == ()
    fetch.assert_awaited_once_with("BTC-USD", 60, 120, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_alias_requirements_charge_distinct_physical_windows_separately():
    async def fetch(product_id, _start, end, timeframe):
        assert product_id == "BTC-USD"
        assert timeframe == "ONE_MINUTE"
        return [_rest_candle(end - 120)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=2)
    service.configure_product_transports({
        "BTC-USD": "BTC-USD",
        "BTC-USDC": "BTC-USD",
    })

    result = await service.backfill_requirements(
        {
            ("BTC-USD", "ONE_MINUTE"): 10,
            ("BTC-USDC", "ONE_MINUTE"): 10,
        },
        end=600,
        gap_windows={
            ("BTC-USD", "ONE_MINUTE"): (120, 180),
            ("BTC-USDC", "ONE_MINUTE"): (180, 240),
        },
        request_limit=2,
    )

    assert result.request_count == 2
    assert result.errors == {}
    assert set(result.completed) == {
        ("BTC-USD", "ONE_MINUTE"),
        ("BTC-USDC", "ONE_MINUTE"),
    }


@pytest.mark.asyncio
async def test_alias_requirements_share_one_physical_failure_without_retry_fanout():
    fetch = AsyncMock(side_effect=RuntimeError("transport unavailable"))
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    service.configure_product_transports({
        "BTC-USD": "BTC-USD",
        "BTC-USDC": "BTC-USD",
    })

    result = await service.backfill_requirements(
        {
            ("BTC-USD", "ONE_MINUTE"): 2,
            ("BTC-USDC", "ONE_MINUTE"): 2,
        },
        end=180,
        request_limit=1,
    )

    assert result.request_count == 1
    assert set(result.errors) == {
        ("BTC-USD", "ONE_MINUTE"),
        ("BTC-USDC", "ONE_MINUTE"),
    }
    assert all("transport unavailable" in error for error in result.errors.values())
    fetch.assert_awaited_once_with("BTC-USD", 0, 180, "ONE_MINUTE")


@pytest.mark.parametrize(
    "mapping",
    [
        {"btc-usd": "BTC-USD"},
        {"BTC-USDC": "btc-usd"},
        {"BTC-USDC": "BTC-USD", "BTC-USD": "ETH-USD"},
    ],
)
def test_product_transport_mapping_rejects_invalid_or_non_final_targets(mapping):
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=1)

    with pytest.raises(ValueError, match="transport"):
        service.configure_product_transports(mapping)


@pytest.mark.asyncio
async def test_backfill_many_enforces_request_budget_and_concurrency():
    active = 0
    peak = 0

    async def fetch(product_id, start, end, granularity):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return [_rest_candle(end - 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=3)

    result = await service.backfill_many(
        ["ADA-USD", "BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"],
        lookback=1,
        end=180,
    )

    assert tuple(result.completed) == ("ADA-USD", "BTC-USD", "ETH-USD")
    assert result.deferred == ("SOL-USD", "XRP-USD")
    assert result.request_count == 3
    assert peak == 2


@pytest.mark.asyncio
async def test_backfill_many_rotates_past_deferred_products_on_later_runs():
    fetch = AsyncMock(side_effect=lambda _product, _start, end, _granularity: [_rest_candle(end - 60)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=1, max_requests_per_run=2)
    products = ["ADA-USD", "BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"]

    first = await service.backfill_many(products, lookback=1, end=180)
    second = await service.backfill_many(products, lookback=1, end=240)
    third = await service.backfill_many(products, lookback=1, end=300)

    assert tuple(first.completed) == ("ADA-USD", "BTC-USD")
    assert tuple(second.completed) == ("ETH-USD", "SOL-USD")
    assert tuple(third.completed) == ("XRP-USD", "ADA-USD")


@pytest.mark.asyncio
async def test_backfill_rejects_more_than_coinbase_single_request_limit():
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=1)

    with pytest.raises(ValueError, match="300"):
        await service.backfill("BTC-USD", lookback=301, end=18000)


@pytest.mark.asyncio
async def test_repair_gap_atomically_replaces_store_history():
    fetch = AsyncMock(return_value=[_rest_candle(60), _rest_candle(120)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    store = CandleStore()
    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)

    candles = await service.repair_gap(store, "BTC-USD", lookback=2, end=180)

    assert store.get_history("BTC-USD", "ONE_MINUTE") == candles
    assert store.get_health(
        "BTC-USD",
        "ONE_MINUTE",
        now=datetime.fromtimestamp(180, tz=timezone.utc),
        stale_after_seconds=10,
    ) is ProductStreamState.HEALTHY


@pytest.mark.asyncio
async def test_repair_gap_only_clears_bucket_specific_gap_when_rest_returns_that_bucket():
    fetch = AsyncMock(return_value=[_rest_candle(120)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    store = CandleStore()
    store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)

    await service.repair_gap(store, "BTC-USD", lookback=2, end=180)

    assert store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "candles",
    [
        [_rest_candle(60), _rest_candle(60)],
        [_rest_candle(61)],
    ],
)
async def test_backfill_rejects_duplicate_or_misaligned_rest_history(candles):
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(return_value=candles), max_requests_per_run=1)

    with pytest.raises(BackfillError):
        await service.backfill("BTC-USD", lookback=2, end=180)


@pytest.mark.asyncio
async def test_empty_backfill_is_reported_as_error_not_completed():
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(return_value=[]), max_requests_per_run=1)

    result = await service.backfill_many(["BTC-USD"], lookback=2, end=180)

    assert result.completed == {}
    assert "BTC-USD" in result.errors


@pytest.mark.asyncio
async def test_requirement_backfill_aggregates_synthetic_timeframe_from_shared_base():
    async def fetch(_product_id, start, end, granularity):
        assert granularity == "ONE_MINUTE"
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=2)

    result = await service.backfill_requirements(
        {("BTC-USD", "THREE_MINUTE"): 2},
        end=360,
    )

    candles = result.completed[("BTC-USD", "THREE_MINUTE")]
    assert len(candles) == 2
    assert all(candle.timeframe == "THREE_MINUTE" for candle in candles)
    assert result.request_count == 1


@pytest.mark.asyncio
async def test_requirement_backfill_budgets_complete_paginated_series_and_rotates_deferred():
    async def fetch(_product_id, start, end, granularity):
        interval = 3600 if granularity == "ONE_HOUR" else 60
        return [_rest_candle(value) for value in range(start, end, interval)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=2)
    requirements = {
        ("BTC-USD", "FOUR_HOUR"): 100,
        ("ETH-USD", "ONE_MINUTE"): 1,
    }

    first = await service.backfill_requirements(requirements, end=1_440_000)
    second = await service.backfill_requirements(requirements, end=1_440_060)

    assert tuple(first.completed) == (("BTC-USD", "FOUR_HOUR"),)
    assert first.deferred == (("ETH-USD", "ONE_MINUTE"),)
    assert first.request_count == 2
    assert len(first.completed[("BTC-USD", "FOUR_HOUR")]) == 100
    assert tuple(second.completed) == (("ETH-USD", "ONE_MINUTE"),)
    assert second.request_count == 1


@pytest.mark.asyncio
async def test_requirement_backfill_honors_temporary_request_limit():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=3)
    requirements = {
        (f"{product}-USD", "ONE_MINUTE"): 1
        for product in ("AAA", "BBB", "CCC")
    }

    result = await service.backfill_requirements(requirements, end=60_000, request_limit=1)

    assert tuple(result.completed) == (("AAA-USD", "ONE_MINUTE"),)
    assert result.deferred == (("BBB-USD", "ONE_MINUTE"), ("CCC-USD", "ONE_MINUTE"))
    assert result.errors == {}
    assert result.request_count == 1


@pytest.mark.asyncio
async def test_requirement_backfill_defers_series_larger_than_temporary_limit_without_error():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=3)
    requirements = {
        ("AAA-USD", "ONE_MINUTE"): 400,
        ("BBB-USD", "ONE_MINUTE"): 1,
    }

    result = await service.backfill_requirements(requirements, end=60_000, request_limit=1)

    assert tuple(result.completed) == (("BBB-USD", "ONE_MINUTE"),)
    assert result.deferred == (("AAA-USD", "ONE_MINUTE"),)
    assert result.errors == {}
    assert result.request_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("request_limit", [0, 4, True])
async def test_requirement_backfill_rejects_invalid_temporary_request_limit(request_limit):
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=3)

    with pytest.raises(ValueError, match="temporary request limit"):
        await service.backfill_requirements(
            {("BTC-USD", "ONE_MINUTE"): 1},
            end=60_000,
            request_limit=request_limit,
        )


@pytest.mark.asyncio
async def test_requirement_backfill_advances_past_the_whole_selected_fair_slice():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=2)
    requirements = {
        (f"{product}-USD", "ONE_MINUTE"): 1
        for product in ("AAA", "BBB", "CCC", "DDD", "EEE")
    }

    first = await service.backfill_requirements(requirements, end=60_000)
    second = await service.backfill_requirements(requirements, end=60_060)
    third = await service.backfill_requirements(requirements, end=60_120)

    assert tuple(first.completed) == (("AAA-USD", "ONE_MINUTE"), ("BBB-USD", "ONE_MINUTE"))
    assert tuple(second.completed) == (("CCC-USD", "ONE_MINUTE"), ("DDD-USD", "ONE_MINUTE"))
    assert tuple(third.completed) == (("EEE-USD", "ONE_MINUTE"), ("AAA-USD", "ONE_MINUTE"))
    assert first.request_count == second.request_count == third.request_count == 2


@pytest.mark.asyncio
async def test_requirement_backfill_prioritizes_gaps_then_uses_remaining_capacity_for_warming():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=3)
    requirements = {
        ("AAA-USD", "ONE_MINUTE"): 1,
        ("BBB-USD", "ONE_MINUTE"): 1,
        ("GAP1-USD", "ONE_MINUTE"): 1,
        ("GAP2-USD", "ONE_MINUTE"): 1,
        ("GAP3-USD", "ONE_MINUTE"): 1,
        ("GAP4-USD", "ONE_MINUTE"): 1,
    }
    priorities = {key for key in requirements if key[0].startswith("GAP")}

    first = await service.backfill_requirements(requirements, end=60_000, priority_keys=priorities)
    remaining = {key: value for key, value in requirements.items() if key not in first.completed}
    second_priorities = priorities & set(remaining)
    second = await service.backfill_requirements(remaining, end=60_060, priority_keys=second_priorities)

    assert tuple(first.completed) == (
        ("GAP1-USD", "ONE_MINUTE"),
        ("GAP2-USD", "ONE_MINUTE"),
        ("GAP3-USD", "ONE_MINUTE"),
    )
    assert tuple(second.completed) == (
        ("GAP4-USD", "ONE_MINUTE"),
        ("AAA-USD", "ONE_MINUTE"),
        ("BBB-USD", "ONE_MINUTE"),
    )


@pytest.mark.asyncio
async def test_requirement_backfill_prioritizes_live_then_restart_then_warming():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=1, max_requests_per_run=1)
    live = ("LIVE-USD", "ONE_MINUTE")
    restart = ("RESTART-USD", "ONE_MINUTE")
    warming = ("WARM-USD", "ONE_MINUTE")
    remaining = {live: 1, restart: 1, warming: 1}

    selected = []
    for _run in range(3):
        result = await service.backfill_requirements(
            remaining,
            end=60_000,
            priority_keys={live} & set(remaining),
            secondary_priority_keys={restart} & set(remaining),
        )
        selected.extend(result.completed)
        remaining = {key: value for key, value in remaining.items() if key not in result.completed}

    assert selected == [live, restart, warming]


@pytest.mark.asyncio
async def test_requirement_backfill_rotates_restart_priority_tier_fairly():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=1, max_requests_per_run=1)
    restart = {
        (f"RESTART-{suffix}", "ONE_MINUTE"): 1
        for suffix in ("AAA", "BBB", "CCC")
    }

    results = [
        await service.backfill_requirements(
            restart,
            end=60_000 + run * 60,
            secondary_priority_keys=set(restart),
        )
        for run in range(3)
    ]

    assert [next(iter(result.completed)) for result in results] == list(restart)
    assert all(result.request_count == 1 for result in results)


@pytest.mark.asyncio
async def test_requirement_backfill_uses_capacity_too_small_for_next_weighted_gap_for_warming():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=3)
    requirements = {
        ("GAP1-USD", "ONE_MINUTE"): 400,
        ("GAP2-USD", "ONE_MINUTE"): 400,
        ("WARM-USD", "ONE_MINUTE"): 1,
    }
    priorities = {("GAP1-USD", "ONE_MINUTE"), ("GAP2-USD", "ONE_MINUTE")}

    result = await service.backfill_requirements(requirements, end=120_000, priority_keys=priorities)

    assert tuple(result.completed) == (("GAP1-USD", "ONE_MINUTE"), ("WARM-USD", "ONE_MINUTE"))
    assert result.deferred == (("GAP2-USD", "ONE_MINUTE"),)
    assert result.request_count == 3


@pytest.mark.asyncio
async def test_requirement_backfill_rotates_production_sized_gap_cohort_with_bounded_warming_wait():
    async def fetch(_product_id, start, _end, _granularity):
        return [_rest_candle(start)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=15)
    gaps = {(f"GAP{index:03d}-USD", "ONE_MINUTE"): 700 for index in range(304)}
    gap_anchors = {key: 0 for key in gaps}
    warming = {(f"WARM{index:03d}-USD", "ONE_MINUTE"): 1 for index in range(100)}
    requirements = {**gaps, **warming}

    remaining = dict(requirements)
    repaired = set()
    batches = []
    runs = 0
    while remaining:
        result = await service.backfill_requirements(
            remaining,
            end=60_000 + runs * 60,
            gap_anchors={key: gap_anchors[key] for key in set(gaps) & set(remaining)},
            priority_keys=set(gaps) & set(remaining),
        )
        assert result.request_count <= 15
        assert repaired.isdisjoint(result.completed)
        batches.append(set(result.completed))
        repaired.update(result.completed)
        remaining = {key: value for key, value in remaining.items() if key not in result.completed}
        runs += 1

    assert runs == (len(requirements) + 14) // 15
    assert repaired == set(requirements)
    assert set().union(*batches[:4]) <= set(gaps)
    assert batches[4] <= set(warming)


@pytest.mark.asyncio
async def test_requirement_backfill_drains_aligned_multitimeframe_gap_cohort_by_physical_page():
    async def fetch(_product_id, start, _end, _granularity):
        return [_rest_candle(start)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=15)
    requirements = {
        (f"GAP{index:03d}-USD", timeframe): 700
        for index in range(304)
        for timeframe in ("ONE_MINUTE", "FIVE_MINUTE")
    }
    gap_anchors = {
        key: 30_240 if key[1] == "ONE_MINUTE" else 30_000
        for key in requirements
    }

    remaining = dict(requirements)
    repaired = set()
    request_counts = []
    while remaining:
        result = await service.backfill_requirements(
            remaining,
            end=60_000,
            gap_anchors={key: gap_anchors[key] for key in remaining},
            priority_keys=set(remaining),
        )
        assert repaired.isdisjoint(result.coverage_windows)
        repaired.update(result.coverage_windows)
        remaining = {key: value for key, value in remaining.items() if key not in result.coverage_windows}
        request_counts.append(result.request_count)

    assert len(request_counts) == 21
    assert max(request_counts) == 15
    assert sum(request_counts) == 304
    assert repaired == set(requirements)


@pytest.mark.asyncio
async def test_requirement_backfill_does_not_starve_heavier_plan_between_light_plans():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=2)
    requirements = {
        ("AAA-USD", "ONE_MINUTE"): 1,
        ("BBB-USD", "ONE_MINUTE"): 400,
        ("CCC-USD", "ONE_MINUTE"): 1,
    }

    first = await service.backfill_requirements(requirements, end=120_000)
    second = await service.backfill_requirements(requirements, end=120_060)

    assert tuple(first.completed) == (("AAA-USD", "ONE_MINUTE"), ("CCC-USD", "ONE_MINUTE"))
    assert first.deferred == (("BBB-USD", "ONE_MINUTE"),)
    assert tuple(second.completed) == (("BBB-USD", "ONE_MINUTE"),)
    assert first.request_count == second.request_count == 2


@pytest.mark.asyncio
async def test_requirement_backfill_resumes_at_earliest_weighted_budget_deferral():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=3, max_requests_per_run=3)
    requirements = {
        ("AAA-USD", "ONE_MINUTE"): 1,
        ("BBB-USD", "ONE_MINUTE"): 700,
        ("CCC-USD", "ONE_MINUTE"): 1,
        ("DDD-USD", "ONE_MINUTE"): 1,
    }

    first = await service.backfill_requirements(requirements, end=120_000)
    second = await service.backfill_requirements(requirements, end=120_060)

    assert tuple(first.completed) == (
        ("AAA-USD", "ONE_MINUTE"),
        ("CCC-USD", "ONE_MINUTE"),
        ("DDD-USD", "ONE_MINUTE"),
    )
    assert first.deferred == (("BBB-USD", "ONE_MINUTE"),)
    assert tuple(second.completed) == (("BBB-USD", "ONE_MINUTE"),)
    assert first.request_count == second.request_count == 3


@pytest.mark.asyncio
async def test_requirement_backfill_oversized_error_does_not_anchor_fair_cursor():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=2)
    requirements = {
        ("AAA-USD", "ONE_MINUTE"): 901,
        ("BBB-USD", "ONE_MINUTE"): 1,
        ("CCC-USD", "ONE_MINUTE"): 1,
        ("DDD-USD", "ONE_MINUTE"): 1,
    }

    first = await service.backfill_requirements(requirements, end=120_000)
    second = await service.backfill_requirements(requirements, end=120_060)

    assert ("AAA-USD", "ONE_MINUTE") in first.errors
    assert tuple(first.completed) == (("BBB-USD", "ONE_MINUTE"), ("CCC-USD", "ONE_MINUTE"))
    assert tuple(second.completed)[0] == ("DDD-USD", "ONE_MINUTE")
    assert first.request_count == second.request_count == 2


@pytest.mark.asyncio
async def test_paginated_backfill_discards_each_inclusive_page_end_without_duplicates():
    async def fetch(_product_id, start, end, granularity):
        assert granularity == "ONE_MINUTE"
        return [_rest_candle(value) for value in range(start, end + 60, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=2)

    result = await service.backfill_requirements({("BTC-USD", "ONE_MINUTE"): 400}, end=60_000)

    candles = result.completed[("BTC-USD", "ONE_MINUTE")]
    assert len(candles) == 400
    assert len({candle.start for candle in candles}) == 400
    assert candles[-1].start == 59_940
    assert result.errors == {}
    assert result.request_count == 2


@pytest.mark.asyncio
async def test_paginated_backfill_rejects_candle_beyond_individual_page_end():
    async def fetch(_product_id, start, end, _granularity):
        candles = [_rest_candle(value) for value in range(start, end + 60, 60)]
        if start == 24_000:
            candles.append(_rest_candle(end + 60))
        return candles

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=2)

    result = await service.backfill_requirements({("BTC-USD", "ONE_MINUTE"): 400}, end=60_000)

    assert result.completed == {}
    assert "outside" in result.errors[("BTC-USD", "ONE_MINUTE")]
    assert result.coverage_windows == {}


@pytest.mark.asyncio
async def test_paginated_backfill_rejects_candle_before_individual_page_start():
    async def fetch(_product_id, start, end, _granularity):
        candles = [_rest_candle(start), _rest_candle(end)]
        if start == 42_000:
            candles.append(_rest_candle(start - 60))
        return candles

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=2)

    result = await service.backfill_requirements({("BTC-USD", "ONE_MINUTE"): 400}, end=60_000)

    assert result.completed == {}
    assert "outside" in result.errors[("BTC-USD", "ONE_MINUTE")]
    assert result.coverage_windows == {}


@pytest.mark.asyncio
async def test_paginated_backfill_transport_failure_carries_no_partial_coverage():
    async def fetch(_product_id, start, end, _granularity):
        if start == 24_000:
            return [_rest_candle(start), _rest_candle(end)]
        raise RuntimeError("transport unavailable")

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=2)

    result = await service.backfill_requirements({("BTC-USD", "ONE_MINUTE"): 400}, end=60_000)

    assert result.completed == {}
    assert "transport unavailable" in result.errors[("BTC-USD", "ONE_MINUTE")]
    assert result.coverage_windows == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "candles",
    [
        [_rest_candle(60), _rest_candle(60)],
        [_rest_candle(61)],
        [dict(_rest_candle(60), close="invalid")],
    ],
)
async def test_requirement_backfill_invalid_pages_carry_no_coverage(candles):
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(return_value=candles), max_requests_per_run=1)

    result = await service.backfill_requirements({("BTC-USD", "ONE_MINUTE"): 2}, end=180)

    assert result.completed == {}
    assert ("BTC-USD", "ONE_MINUTE") in result.errors
    assert result.coverage_windows == {}


@pytest.mark.asyncio
async def test_paginated_backfill_fills_sparse_authoritative_pages_to_exact_lookback():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(start), _rest_candle(end)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=2)

    result = await service.backfill_requirements({("BTC-USD", "ONE_MINUTE"): 400}, end=60_000)

    candles = result.completed[("BTC-USD", "ONE_MINUTE")]
    assert len(candles) == 400
    assert candles[0].start == 36_000
    assert candles[-1].start == 59_940
    assert sum(candle.volume for candle in candles) == Decimal("2.5")
    assert result.errors == {}
    assert result.request_count == 2


@pytest.mark.asyncio
async def test_requirement_backfill_reports_exact_authoritative_target_window():
    fetch = AsyncMock(return_value=[_rest_candle(0), _rest_candle(120), _rest_candle(180)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements({("THIN-USD", "ONE_MINUTE"): 2}, end=180)

    assert result.coverage_windows == {("THIN-USD", "ONE_MINUTE"): (60, 180)}


@pytest.mark.asyncio
async def test_requirement_backfill_fills_sparse_direct_timeframe_to_exact_lookback():
    prior = dict(_rest_candle(29_940), open="90", high="90", low="90", close="90")
    fetch = AsyncMock(return_value=[prior, _rest_candle(30_060), _rest_candle(30_180)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements({("THIN-USD", "ONE_MINUTE"): 5}, end=30_300)

    candles = result.completed[("THIN-USD", "ONE_MINUTE")]
    assert [candle.start for candle in candles] == [30_000, 30_060, 30_120, 30_180, 30_240]
    assert candles[0].close == Decimal("90")
    assert candles[0]._synthetic is True
    assert [candle.volume for candle in candles] == [
        Decimal("0"), Decimal("2.5"), Decimal("0"), Decimal("2.5"), Decimal("0"),
    ]
    fetch.assert_awaited_once_with("THIN-USD", 12_300, 30_300, "ONE_MINUTE")
    assert result.coverage_windows == {("THIN-USD", "ONE_MINUTE"): (30_000, 30_300)}


@pytest.mark.asyncio
async def test_requirement_backfill_fails_closed_without_causal_leading_seed():
    fetch = AsyncMock(return_value=[_rest_candle(30_060), _rest_candle(30_180)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements({("THIN-USD", "ONE_MINUTE"): 5}, end=30_300)

    assert result.completed == {}
    assert "prior close" in result.errors[("THIN-USD", "ONE_MINUTE")]
    assert result.coverage_windows == {("THIN-USD", "ONE_MINUTE"): (30_000, 30_300)}


@pytest.mark.asyncio
async def test_requirement_backfill_retries_missing_leading_seed_with_bounded_coarse_context():
    permit = AsyncMock()

    async def fetch(_product_id, start, end, granularity):
        if granularity == "ONE_HOUR":
            assert (start, end) == (0, 14_400)
            return [_rest_candle(10_800)]
        assert granularity == "ONE_MINUTE"
        return [_rest_candle(30_060), _rest_candle(30_180)]

    service = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_requests_per_run=2,
        request_permit=permit,
    )
    requirements = {("THIN-USD", "ONE_MINUTE"): 5}

    first = await service.backfill_requirements(requirements, end=30_300)
    second = await service.backfill_requirements(requirements, end=30_300)
    third = await service.backfill_requirements(requirements, end=30_300)

    assert first.completed == {}
    assert "prior close" in first.errors[("THIN-USD", "ONE_MINUTE")]
    assert second.errors == {}
    candles = second.completed[("THIN-USD", "ONE_MINUTE")]
    assert [candle.start for candle in candles] == [30_000, 30_060, 30_120, 30_180, 30_240]
    assert candles[0].close == Decimal("100.5")
    assert candles[0]._synthetic is True
    assert second.request_count == 2
    assert third.completed == second.completed
    assert third.request_count == 1
    assert permit.await_count == 4


@pytest.mark.asyncio
async def test_coarse_seed_retry_is_charged_before_selecting_another_series():
    async def fetch(_product_id, start, _end, granularity):
        if granularity == "ONE_HOUR":
            return [_rest_candle(start)]
        return [_rest_candle(30_060), _rest_candle(30_180)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=2)
    requirements = {
        ("AAA-USD", "ONE_MINUTE"): 5,
        ("BBB-USD", "ONE_MINUTE"): 5,
    }

    first = await service.backfill_requirements(requirements, end=30_300)
    second = await service.backfill_requirements(requirements, end=30_300)

    assert len(first.errors) == 2
    assert len(second.completed) == 1
    assert len(second.deferred) == 1
    assert second.request_count == 2


@pytest.mark.asyncio
async def test_coarse_seed_learning_survives_calls_where_backed_off_series_is_absent():
    async def fetch(product_id, start, end, granularity):
        if granularity == "ONE_HOUR":
            return [_rest_candle(end - 3_600)]
        if product_id == "OTHER-USD":
            return [_rest_candle(start), _rest_candle(30_180)]
        return [_rest_candle(30_060), _rest_candle(30_180)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=2)
    thin = {("THIN-USD", "ONE_MINUTE"): 5}

    first = await service.backfill_requirements(thin, end=30_300)
    unrelated = await service.backfill_requirements({("OTHER-USD", "ONE_MINUTE"): 5}, end=30_300)
    retried = await service.backfill_requirements(thin, end=30_300)

    assert first.completed == {}
    assert unrelated.errors == {}
    assert ("THIN-USD", "ONE_MINUTE") in retried.completed
    assert retried.request_count == 2


@pytest.mark.asyncio
async def test_coarse_seed_learning_evicts_oldest_public_series_at_capacity():
    service = BoundedCandleBackfill(
        fetch_candles=AsyncMock(return_value=[_rest_candle(30_060)]),
        max_requests_per_run=1,
    )
    oldest = ("P0-USD", "ONE_MINUTE")
    service._coarse_seed_required = {
        (f"P{index}-USD", "ONE_MINUTE"): None
        for index in range(MAX_LEARNED_COARSE_SEEDS)
    }

    await service.backfill_requirements({("NEW-USD", "ONE_MINUTE"): 5}, end=30_300)

    assert len(service._coarse_seed_required) == MAX_LEARNED_COARSE_SEEDS
    assert oldest not in service._coarse_seed_required
    assert ("NEW-USD", "ONE_MINUTE") in service._coarse_seed_required


@pytest.mark.asyncio
async def test_validated_coarse_seed_cache_is_exact_window_scoped_and_fifo_bounded():
    async def fetch(_product_id, _start, end, granularity):
        if granularity == "ONE_HOUR":
            return [_rest_candle(end - 3_600)]
        return [_rest_candle(end - 240), _rest_candle(end - 120)]

    cached = ClosedCandle(
        product_id="P0-USD", timeframe="ONE_HOUR", start=0,
        open=Decimal("100"), high=Decimal("101"), low=Decimal("99"),
        close=Decimal("100.5"), volume=Decimal("2.5"), trade_count=0,
    )
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=2)
    oldest = ("P0-USD", 0, 3_600, "ONE_HOUR")
    service._coarse_seed_cache = {
        (f"P{index}-USD", 0, 3_600, "ONE_HOUR"): cached
        for index in range(MAX_LEARNED_COARSE_SEEDS)
    }
    service._coarse_seed_required[("NEW-USD", "ONE_MINUTE")] = None

    first_window = await service.backfill_requirements({("NEW-USD", "ONE_MINUTE"): 5}, end=30_300)
    shifted_window = await service.backfill_requirements({("NEW-USD", "ONE_MINUTE"): 5}, end=60_300)

    assert first_window.request_count == shifted_window.request_count == 2
    assert len(service._coarse_seed_cache) == MAX_LEARNED_COARSE_SEEDS
    assert oldest not in service._coarse_seed_cache
    assert ("NEW-USD", 0, 14_400, "ONE_HOUR") in service._coarse_seed_cache
    assert ("NEW-USD", 0, 43_200, "ONE_HOUR") in service._coarse_seed_cache


@pytest.mark.asyncio
async def test_empty_fine_history_retry_uses_coarse_seed_for_fully_quiet_window():
    async def fetch(_product_id, _start, end, granularity):
        if granularity == "ONE_HOUR":
            return [_rest_candle(end - 3_600)]
        return []

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=2)
    requirements = {("QUIET-USD", "ONE_MINUTE"): 5}

    first = await service.backfill_requirements(requirements, end=30_300)
    second = await service.backfill_requirements(requirements, end=30_300)

    assert first.completed == {}
    candles = second.completed[("QUIET-USD", "ONE_MINUTE")]
    assert [candle.start for candle in candles] == [30_000, 30_060, 30_120, 30_180, 30_240]
    assert all(candle.close == Decimal("100.5") for candle in candles)
    assert all(candle._synthetic is True and candle.volume == 0 for candle in candles)
    assert second.request_count == 2


@pytest.mark.asyncio
async def test_exact_gap_retry_can_use_coarse_seed_without_expanding_target_window():
    async def fetch(_product_id, _start, end, granularity):
        if granularity == "ONE_HOUR":
            return [_rest_candle(end - 3_600)]
        return [_rest_candle(30_120)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=2)
    requirements = {("THIN-USD", "THREE_MINUTE"): 700}
    gap_windows = {("THIN-USD", "THREE_MINUTE"): (30_060, 30_240)}

    first = await service.backfill_requirements(requirements, end=60_000, gap_windows=gap_windows)
    second = await service.backfill_requirements(requirements, end=60_000, gap_windows=gap_windows)

    assert first.completed == {}
    candles = second.completed[("THIN-USD", "THREE_MINUTE")]
    assert [candle.start for candle in candles] == [30_060]
    assert second.coverage_windows == gap_windows
    assert second.request_count == 2


@pytest.mark.asyncio
async def test_coarse_seed_retry_rejects_misaligned_seed_candle():
    calls = 0

    async def fetch(_product_id, _start, end, granularity):
        nonlocal calls
        calls += 1
        if granularity == "ONE_HOUR":
            return [_rest_candle(end - 3_599)]
        return [_rest_candle(30_060), _rest_candle(30_180)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=2)
    requirements = {("THIN-USD", "ONE_MINUTE"): 5}

    await service.backfill_requirements(requirements, end=30_300)
    result = await service.backfill_requirements(requirements, end=30_300)
    repeated = await service.backfill_requirements(requirements, end=30_300)

    assert result.completed == {}
    assert "misaligned seed" in result.errors[("THIN-USD", "ONE_MINUTE")]
    assert result.coverage_windows == {}
    assert repeated.completed == {}
    assert "misaligned seed" in repeated.errors[("THIN-USD", "ONE_MINUTE")]
    assert service._coarse_seed_cache == {}
    assert calls == 5


@pytest.mark.asyncio
async def test_empty_requirement_response_still_reports_authoritative_window():
    fetch = AsyncMock(return_value=[])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements({("QUIET-USD", "ONE_MINUTE"): 2}, end=180)

    assert result.completed == {}
    assert ("QUIET-USD", "ONE_MINUTE") in result.errors
    assert result.coverage_windows == {("QUIET-USD", "ONE_MINUTE"): (60, 180)}


@pytest.mark.asyncio
async def test_empty_requirement_response_marks_series_quiet_without_changing_errors():
    fetch = AsyncMock(return_value=[])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements({("QUIET-USD", "ONE_MINUTE"): 2}, end=180)

    assert result.quiet_windows == {("QUIET-USD", "ONE_MINUTE"): (60, 180)}
    assert ("QUIET-USD", "ONE_MINUTE") in result.errors
    assert result.completed == {}


@pytest.mark.asyncio
async def test_nonempty_requirement_response_marks_no_quiet_series():
    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(stamp) for stamp in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements({("ACTIVE-USD", "ONE_MINUTE"): 2}, end=180)

    assert result.quiet_windows == {}
    assert ("ACTIVE-USD", "ONE_MINUTE") in result.completed


@pytest.mark.asyncio
async def test_fully_quiet_requirement_uses_prior_context_to_build_authoritative_history():
    fetch = AsyncMock(return_value=[_rest_candle(0)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements({("QUIET-USD", "ONE_MINUTE"): 2}, end=180)

    candles = result.completed[("QUIET-USD", "ONE_MINUTE")]
    assert [candle.start for candle in candles] == [60, 120]
    assert all(candle.close == Decimal("100.5") for candle in candles)
    assert all(candle.volume == 0 and candle._synthetic is True for candle in candles)
    assert result.errors == {}
    assert result.coverage_windows == {("QUIET-USD", "ONE_MINUTE"): (60, 180)}


@pytest.mark.asyncio
async def test_fully_quiet_gap_uses_prior_context_to_build_exact_missing_bucket():
    fetch = AsyncMock(return_value=[_rest_candle(60)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements(
        {("QUIET-USD", "ONE_MINUTE"): 700},
        end=600,
        gap_windows={("QUIET-USD", "ONE_MINUTE"): (120, 180)},
    )

    candles = result.completed[("QUIET-USD", "ONE_MINUTE")]
    assert [candle.start for candle in candles] == [120]
    assert candles[0].close == Decimal("100.5")
    assert candles[0].volume == 0
    assert candles[0]._synthetic is True
    assert result.errors == {}
    assert result.coverage_windows == {("QUIET-USD", "ONE_MINUTE"): (120, 180)}
    assert result.authoritative_empty_starts == {
        ("QUIET-USD", "ONE_MINUTE"): frozenset({120}),
    }


@pytest.mark.asyncio
async def test_exact_gap_uses_restored_prior_candle_when_rest_window_is_empty():
    fetch = AsyncMock(return_value=[])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    key = ("QUIET-USD", "ONE_MINUTE")
    restored_prior = ClosedCandle(
        product_id="QUIET-USD",
        timeframe="ONE_MINUTE",
        start=60,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
        volume=Decimal("2.5"),
        trade_count=0,
    )

    result = await service.backfill_requirements(
        {key: 700},
        end=600,
        gap_windows={key: (120, 180)},
        prior_candles={key: restored_prior},
    )

    candles = result.completed[key]
    assert [candle.start for candle in candles] == [120]
    assert candles[0].close == Decimal("100.5")
    assert candles[0]._synthetic is True
    assert result.errors == {}
    assert result.authoritative_empty_starts == {key: frozenset({120})}
    fetch.assert_awaited_once_with("QUIET-USD", 0, 180, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_exact_gap_rejects_synthetic_local_prior_candle():
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(return_value=[]), max_requests_per_run=1)
    key = ("QUIET-USD", "ONE_MINUTE")
    synthetic_prior = ClosedCandle(
        product_id="QUIET-USD",
        timeframe="ONE_MINUTE",
        start=60,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
        volume=Decimal("0"),
        trade_count=0,
        _synthetic=True,
    )

    result = await service.backfill_requirements(
        {key: 700},
        end=600,
        gap_windows={key: (120, 180)},
        prior_candles={key: synthetic_prior},
    )

    assert result.completed == {}
    assert "local prior candle" in result.errors[key]


@pytest.mark.asyncio
async def test_fully_quiet_native_target_cannot_prove_content_change_gap():
    fetch = AsyncMock(return_value=[_rest_candle(0)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    result = await service.backfill_requirements(
        {("QUIET-USD", "FIVE_MINUTE"): 10},
        end=900,
        gap_windows={("QUIET-USD", "FIVE_MINUTE"): (300, 600)},
    )
    synthetic = result.completed[("QUIET-USD", "FIVE_MINUTE")]
    original = ClosedCandle(
        product_id="QUIET-USD",
        timeframe="FIVE_MINUTE",
        start=300,
        open=Decimal("90"),
        high=Decimal("91"),
        low=Decimal("89"),
        close=Decimal("90"),
        volume=Decimal("1"),
        trade_count=1,
    )
    store = CandleStore()
    store.append(original)
    store.mark_gap("QUIET-USD", "FIVE_MINUTE", bucket_start=300, require_change=True)

    store.replace_history(
        synthetic,
        repaired_starts={candle.start for candle in synthetic},
        repaired_window=result.coverage_windows[("QUIET-USD", "FIVE_MINUTE")],
    )

    assert synthetic[0]._synthetic is True
    assert result.authoritative_empty_starts == {
        ("QUIET-USD", "FIVE_MINUTE"): frozenset({300}),
    }
    assert store.get_history("QUIET-USD", "FIVE_MINUTE") == (original,)
    assert store.get_gap_bucket_window("QUIET-USD", "FIVE_MINUTE") == (300, 600)


@pytest.mark.asyncio
async def test_requirement_backfill_anchors_existing_request_to_oldest_closed_gap():
    fetch = AsyncMock(return_value=[_rest_candle(12_060)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements(
        {("QUIET-USD", "ONE_MINUTE"): 700},
        end=60_000,
        gap_anchors={("QUIET-USD", "ONE_MINUTE"): 30_000},
    )

    fetch.assert_awaited_once_with("QUIET-USD", 12_060, 30_060, "ONE_MINUTE")
    assert result.coverage_windows == {("QUIET-USD", "ONE_MINUTE"): (30_000, 30_060)}
    assert result.request_count == 1


@pytest.mark.asyncio
async def test_requirement_backfill_proves_a_bounded_gap_span_from_one_context_page():
    fetch = AsyncMock(return_value=[_rest_candle(12_120)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements(
        {("QUIET-USD", "ONE_MINUTE"): 700},
        end=60_000,
        gap_windows={("QUIET-USD", "ONE_MINUTE"): (30_000, 30_120)},
    )

    fetch.assert_awaited_once_with("QUIET-USD", 12_120, 30_120, "ONE_MINUTE")
    assert result.coverage_windows == {("QUIET-USD", "ONE_MINUTE"): (30_000, 30_120)}
    assert result.request_count == 1


@pytest.mark.asyncio
async def test_requirement_backfill_proves_oldest_full_page_when_gap_span_exceeds_one_page():
    fetch = AsyncMock(return_value=[])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements(
        {("QUIET-USD", "ONE_MINUTE"): 700},
        end=60_000,
        gap_windows={("QUIET-USD", "ONE_MINUTE"): (60, 30_120)},
    )

    fetch.assert_awaited_once_with("QUIET-USD", 60, 18_060, "ONE_MINUTE")
    assert result.coverage_windows == {("QUIET-USD", "ONE_MINUTE"): (60, 18_060)}
    assert result.request_count == 1


@pytest.mark.asyncio
async def test_synthetic_gap_anchor_fetches_only_exact_target_bucket_in_one_request():
    fetch = AsyncMock(return_value=[_rest_candle(12_240)])
    permit = AsyncMock()
    service = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_requests_per_run=1,
        request_permit=permit,
    )

    result = await service.backfill_requirements(
        {("QUIET-USD", "THREE_MINUTE"): 700},
        end=60_000,
        gap_anchors={("QUIET-USD", "THREE_MINUTE"): 30_060},
    )

    fetch.assert_awaited_once_with("QUIET-USD", 12_240, 30_240, "ONE_MINUTE")
    permit.assert_awaited_once_with("repair")
    assert result.coverage_windows == {("QUIET-USD", "THREE_MINUTE"): (30_060, 30_240)}
    assert result.request_count == 1


@pytest.mark.asyncio
async def test_aligned_direct_gap_anchors_share_one_exact_proof_page():
    fetch = AsyncMock(return_value=[_rest_candle(12_300)])
    permit = AsyncMock()
    service = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_requests_per_run=1,
        request_permit=permit,
    )
    requirements = {
        ("QUIET-USD", "ONE_MINUTE"): 700,
        ("QUIET-USD", "FIVE_MINUTE"): 700,
    }

    result = await service.backfill_requirements(
        requirements,
        end=60_000,
        gap_anchors={
            ("QUIET-USD", "ONE_MINUTE"): 30_240,
            ("QUIET-USD", "FIVE_MINUTE"): 30_000,
        },
        priority_keys=set(requirements),
    )

    fetch.assert_awaited_once_with("QUIET-USD", 12_300, 30_300, "ONE_MINUTE")
    permit.assert_awaited_once_with("repair")
    assert result.deferred == ()
    assert result.request_count == 1
    assert result.coverage_windows == {
        ("QUIET-USD", "ONE_MINUTE"): (30_240, 30_300),
        ("QUIET-USD", "FIVE_MINUTE"): (30_000, 30_300),
    }


@pytest.mark.asyncio
async def test_shared_exact_proof_page_crosses_priority_tiers_without_extra_request():
    fetch = AsyncMock(return_value=[_rest_candle(12_300)])
    permit = AsyncMock()
    service = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_requests_per_run=1,
        request_permit=permit,
    )
    live = ("QUIET-USD", "ONE_MINUTE")
    restart = ("QUIET-USD", "FIVE_MINUTE")
    requirements = {live: 700, restart: 700}

    result = await service.backfill_requirements(
        requirements,
        end=60_000,
        gap_anchors={live: 30_240, restart: 30_000},
        priority_keys={live},
        secondary_priority_keys={restart},
    )

    fetch.assert_awaited_once_with("QUIET-USD", 12_300, 30_300, "ONE_MINUTE")
    permit.assert_awaited_once_with("repair")
    assert result.deferred == ()
    assert result.request_count == 1
    assert set(result.coverage_windows) == set(requirements)


@pytest.mark.asyncio
async def test_shared_exact_proof_page_failure_remains_fail_closed_for_every_timeframe():
    fetch = AsyncMock(side_effect=RuntimeError("transport failed"))
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    requirements = {
        ("QUIET-USD", "ONE_MINUTE"): 700,
        ("QUIET-USD", "FIVE_MINUTE"): 700,
    }

    result = await service.backfill_requirements(
        requirements,
        end=60_000,
        gap_anchors={
            ("QUIET-USD", "ONE_MINUTE"): 30_240,
            ("QUIET-USD", "FIVE_MINUTE"): 30_000,
        },
        priority_keys=set(requirements),
    )

    assert fetch.await_count == 1
    assert set(result.errors) == set(requirements)
    assert result.coverage_windows == {}
    assert result.request_count == 1


@pytest.mark.asyncio
async def test_exact_proof_pages_for_different_products_remain_separately_budgeted():
    fetch = AsyncMock(return_value=[])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    requirements = {
        ("AAA-USD", "ONE_MINUTE"): 700,
        ("BBB-USD", "FIVE_MINUTE"): 700,
    }

    result = await service.backfill_requirements(
        requirements,
        end=60_000,
        gap_anchors={
            ("AAA-USD", "ONE_MINUTE"): 30_240,
            ("BBB-USD", "FIVE_MINUTE"): 30_000,
        },
        priority_keys=set(requirements),
    )

    assert fetch.await_count == 1
    assert len(result.deferred) == 1
    assert len(result.coverage_windows) == 1
    assert result.request_count == 1


@pytest.mark.asyncio
async def test_requirement_backfill_does_not_anchor_to_unclosed_gap():
    fetch = AsyncMock(return_value=[_rest_candle(0), _rest_candle(5_940)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)

    result = await service.backfill_requirements(
        {("QUIET-USD", "ONE_MINUTE"): 2},
        end=6_000,
        gap_anchors={("QUIET-USD", "ONE_MINUTE"): 6_000},
    )

    fetch.assert_awaited_once_with("QUIET-USD", 0, 6_000, "ONE_MINUTE")
    assert [candle.start for candle in result.completed[("QUIET-USD", "ONE_MINUTE")]] == [5_880, 5_940]
    assert result.coverage_windows == {("QUIET-USD", "ONE_MINUTE"): (5_880, 6_000)}


@pytest.mark.asyncio
async def test_paginated_backfill_reserves_shared_budget_for_every_public_request():
    permit = AsyncMock()

    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(value) for value in range(start, end, 3600)]

    service = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_concurrency=2,
        max_requests_per_run=2,
        request_permit=permit,
        request_owner="repair",
    )

    result = await service.backfill_requirements({("BTC-USD", "FOUR_HOUR"): 100}, end=1_440_000)

    assert result.request_count == 2
    assert permit.await_count == 2


@pytest.mark.asyncio
async def test_causal_seed_page_for_exact_multiple_is_predeclared_and_permitted():
    permit = AsyncMock()

    async def fetch(_product_id, start, end, _granularity):
        return [_rest_candle(start), _rest_candle(end)]

    service = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_concurrency=2,
        max_requests_per_run=2,
        request_permit=permit,
        request_owner="repair",
    )

    result = await service.backfill_requirements({("BTC-USD", "ONE_MINUTE"): 300}, end=60_000)

    assert result.request_count == 2
    assert permit.await_count == 2
    assert len(result.completed[("BTC-USD", "ONE_MINUTE")]) == 300
    assert all(call.args == ("repair",) for call in permit.await_args_list)


@pytest.mark.asyncio
async def test_hierarchical_weekly_requirements_fit_one_global_repair_budget():
    intervals = {"ONE_MINUTE": 60, "ONE_DAY": 86_400}

    async def fetch(_product_id, start, end, granularity):
        return [_rest_candle(value) for value in range(start, end, intervals[granularity])]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=20)

    result = await service.backfill_requirements(
        {
            ("BTC-USD", "ONE_WEEK"): 100,
            ("BTC-USD", "ONE_DAY"): 7,
            ("BTC-USD", "ONE_MINUTE"): 1440,
        },
        end=60_480_000,
    )

    assert set(result.completed) == {
        ("BTC-USD", "ONE_WEEK"),
        ("BTC-USD", "ONE_DAY"),
        ("BTC-USD", "ONE_MINUTE"),
    }
    assert result.deferred == ()
    assert result.errors == {}
    assert result.request_count == 9


@pytest.mark.asyncio
async def test_persistent_restart_gaps_cannot_starve_live_gaps_or_warming():
    async def fetch(_product, start, end, _timeframe):
        return [_rest_candle(stamp) for stamp in range(start, end, 60)]

    service = BoundedCandleBackfill(
        fetch_candles=fetch, max_requests_per_run=20, max_requests_per_batch=1,
    )
    restart = ("RESTART-USD", "ONE_MINUTE")
    live = ("LIVE-USD", "ONE_MINUTE")
    warming = ("WARM-USD", "ONE_MINUTE")
    requirements = {restart: 1, live: 1, warming: 301}
    completed = []
    for _ in range(12):
        result = await service.backfill_requirements(
            requirements, end=120_000, priority_keys={restart}, secondary_priority_keys={live},
        )
        completed.append(set(result.completed))
        assert result.request_count <= 2

    assert completed[0] == {restart}
    for offset in (0, 6):
        assert set().union(*completed[offset:offset + 6]) == set(requirements)


@pytest.mark.asyncio
async def test_shared_alias_admission_does_not_hide_starved_independent_repair():
    async def fetch(_product, start, end, _timeframe):
        return [_rest_candle(stamp) for stamp in range(start, end, 60)]

    service = BoundedCandleBackfill(
        fetch_candles=fetch, max_requests_per_run=20, max_requests_per_batch=1,
    )
    service.configure_product_transports({"BTC-USDC": "BTC-USD"})
    priority = ("BTC-USD", "ONE_MINUTE")
    alias = ("BTC-USDC", "ONE_MINUTE")
    independent = ("ETH-USD", "ONE_MINUTE")
    completed = set()
    for _ in range(6):
        result = await service.backfill_requirements(
            {priority: 1, alias: 1, independent: 301}, end=120_000,
            priority_keys={priority}, secondary_priority_keys={alias, independent},
        )
        completed.update(result.completed)
        assert result.request_count <= 2
    assert completed == {priority, alias, independent}


@pytest.mark.asyncio
@pytest.mark.parametrize('timeframe,interval,expected_count', [
    ('ONE_MINUTE', 60, 300), ('THREE_MINUTE', 180, 100), ('ONE_HOUR', 3600, 5),
])
async def test_wide_gap_recovers_maximum_whole_target_buckets_per_rest_page(timeframe, interval, expected_count):
    # Keep the oldest missing bucket while making useful progress across a
    # long reconnect gap; one page can prove far more than one target candle.
    start = 3600
    end = start + 36_000
    fetch = AsyncMock(return_value=[_rest_candle(start)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    key = ('THIN-BTC', timeframe)
    result = await service.backfill_requirements(
        {key: 100}, end=end, gap_windows={key: (start, end)},
    )
    assert result.errors == {}
    assert result.request_count == 1
    assert len(result.completed[key]) == expected_count
    assert result.coverage_windows[key] == (start, start + expected_count * interval)
    assert result.completed[key][0].start == start
    assert result.completed[key][-1].start == start + (expected_count - 1) * interval
    assert all(candle.close == Decimal('100.5') for candle in result.completed[key])
    fetch.assert_awaited_once_with('THIN-BTC', start, start + 18_000, 'ONE_MINUTE')


@pytest.mark.asyncio
async def test_sparse_three_minute_reconnect_catches_up_while_new_gap_arrives_and_keeps_quarantine():
    key = ('ETH-BTC', 'THREE_MINUTE')
    interval = 180
    first_start = 3600
    end = first_start + 200 * interval
    store = CandleStore()
    store.set_requirement(*key, 99)
    store.set_parity_quarantine(*key, True)
    for stamp in range(first_start, end, interval):
        store.mark_gap(*key, bucket_start=stamp)

    async def fetch(_product, start, _end, _timeframe):
        return [_rest_candle(start)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    counts = []
    for batch in range(3):
        window = store.get_gap_bucket_window(*key)
        assert window is not None
        result = await service.backfill_requirements({key: 99}, end=end, gap_windows={key: window})
        assert result.errors == {}
        counts.append(len(result.completed[key]))
        merged = {candle.start: candle for candle in store.get_history(*key)}
        merged.update({candle.start: candle for candle in result.completed[key]})
        store.replace_history(
            merged.values(), repaired_starts={candle.start for candle in result.completed[key]},
            repaired_window=result.coverage_windows[key],
            authoritative_empty_starts=result.authoritative_empty_starts.get(key),
        )
        if batch == 0:
            store.mark_gap(*key, bucket_start=end)
            end += interval
    assert counts == [100, 100, 1]
    assert store.get_gap_bucket_window(*key) is None
    assert store.get_health(*key, include_parity_quarantine=False) is ProductStreamState.HEALTHY
    assert store.get_health(*key) is ProductStreamState.GAP


@pytest.mark.asyncio
async def test_repair_cursor_keeps_waiting_series_when_backoff_changes_eligible_cohort():
    async def fetch(_product, start, end, _timeframe):
        return [_rest_candle(stamp) for stamp in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=20, max_requests_per_batch=1)
    waiting = ("ETH-BTC", "THREE_MINUTE")
    first = await service.backfill_requirements(
        {("AAA-BTC", "ONE_MINUTE"): 299, waiting: 99}, end=120_000,
    )
    assert waiting in first.deferred
    second = await service.backfill_requirements(
        {waiting: 99, ("ZZZ-BTC", "ONE_MINUTE"): 299}, end=120_060,
    )
    assert waiting in second.completed
    assert first.request_count == second.request_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["priority", "secondary", "regular"])
async def test_repair_cursor_uses_successor_when_waiting_key_leaves_cohort(tier):
    async def fetch(_product, start, end, _timeframe):
        return [_rest_candle(stamp) for stamp in range(start, end, 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=20, max_requests_per_batch=1)
    first_requirements = {(f"{name}-BTC", "ONE_MINUTE"): 1 for name in ("AAA", "BBB", "CCC")}
    second_requirements = {(f"{name}-BTC", "ONE_MINUTE"): 1 for name in ("000", "AAA", "CCC")}
    for requirements in (first_requirements, second_requirements):
        result = await service.backfill_requirements(
            requirements, end=120_000,
            priority_keys=set(requirements) if tier == "priority" else set(),
            secondary_priority_keys=set(requirements) if tier == "secondary" else set(),
        )
    assert tuple(result.completed) == (("CCC-BTC", "ONE_MINUTE"),)
    assert result.request_count == 1
