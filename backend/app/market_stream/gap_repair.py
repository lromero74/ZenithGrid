"""Coordinator-bounded public REST backfill for streaming candle repair."""

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Any, NamedTuple

from app.coinbase_api.public_endpoints import get_candles_strict
from app.coinbase_api.public_market_data import PublicRateLimitError
from app.coinbase_api.public_request_health import (
    CALLER_STREAM_CANONICAL,
    CALLER_STREAM_PARITY,
    CALLER_STREAM_REPAIR,
    caller_scope,
)
from app.market_stream.models import ClosedCandle, is_valid_product_id
from app.market_stream.candle_store import CandleStore
from app.market_stream.rollups import rollup_closed_candles
from app.utils.candle_utils import MAX_COINBASE_CANDLES_PER_REQUEST, SYNTHETIC_TIMEFRAMES, TIMEFRAME_MAP

# Budget owner -> caller label: every backfill fetch is attributed at the
# single permit choke point (_fetch_with_permit).
_BACKFILL_OWNER_CALLERS = {
    "repair": CALLER_STREAM_REPAIR,
    "canonical": CALLER_STREAM_CANONICAL,
    "parity": CALLER_STREAM_PARITY,
}

MAX_LEARNED_COARSE_SEEDS = 5_000


class BackfillError(ValueError):
    """A REST candle response cannot be safely loaded into stream history."""


class BackfillCoverageError(BackfillError):
    """Validated REST coverage could not be normalized into candle history."""

    def __init__(self, message: str, *, coverage_window: tuple[int, int]) -> None:
        super().__init__(message)
        self.coverage_window = coverage_window


@dataclass(frozen=True)
class BackfillBatchResult:
    completed: dict[str, tuple[ClosedCandle, ...]]
    deferred: tuple[str, ...]
    errors: dict[str, str]
    request_count: int


@dataclass(frozen=True)
class RequirementBackfillResult:
    completed: dict[tuple[str, str], tuple[ClosedCandle, ...]]
    deferred: tuple[tuple[str, str], ...]
    errors: dict[tuple[str, str], str]
    request_count: int
    coverage_windows: dict[tuple[str, str], tuple[int, int]] = field(default_factory=dict)
    authoritative_empty_starts: dict[tuple[str, str], frozenset[int]] = field(default_factory=dict)
    quiet_windows: dict[tuple[str, str], tuple[int, int]] = field(default_factory=dict)


class _BackfillPlan(NamedTuple):
    # NamedTuple: immutable like the former frozen dataclass, but ~4x cheaper to build (hot per-series path).
    product_id: str
    transport_product_id: str
    timeframe: str
    lookback: int
    source_timeframe: str
    source_start: int
    source_end: int
    fetch_start: int
    aggregation_factor: int
    request_count: int
    seed_request_window: tuple[str, int, int, str] | None = None


class BoundedCandleBackfill:
    def __init__(
        self,
        *,
        fetch_candles: Callable[[str, int, int, str], Awaitable[list[dict[str, Any]]]] | None = None,
        max_concurrency: int = 2,
        max_requests_per_run: int = 20,
        max_requests_per_batch: int | None = None,
        request_permit: Callable[[str], Awaitable[None]] | None = None,
        request_owner: str = "repair",
        rate_limit_observer: Callable[[], None] | None = None,
        priority: bool = False,
        native_canonical_enabled: bool = False,
    ) -> None:
        if max_concurrency <= 0 or max_requests_per_run <= 0:
            raise ValueError("backfill concurrency and request budget must be positive")
        if not isinstance(native_canonical_enabled, bool):
            raise ValueError("backfill native-canonical flag must be boolean")
        self._native_canonical_enabled = native_canonical_enabled
        if max_requests_per_batch is not None and (
            not isinstance(max_requests_per_batch, int) or isinstance(max_requests_per_batch, bool)
            or max_requests_per_batch <= 0
        ):
            raise ValueError("backfill soft batch limit must be a positive integer")
        if request_owner not in {"repair", "canonical", "parity"}:
            raise ValueError("backfill request owner must be repair, canonical, or parity")
        if priority and request_permit is None:
            raise ValueError("priority backfill requires a request permit")
        self.fetch_candles = fetch_candles or partial(
            get_candles_strict,
            retry_on_failure=False,
            notify_rate_limit=False,
            priority=priority,
        )
        self.max_concurrency = max_concurrency
        # Wall time of the last backfill_requirements planning step (read by finalizer telemetry).
        self.last_plan_seconds = 0.0
        self.max_requests_per_run = max_requests_per_run
        self.max_requests_per_batch = max_requests_per_batch
        self.request_permit = request_permit
        self.request_owner = request_owner
        self.rate_limit_observer = rate_limit_observer
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._selection_cursor = 0
        self._priority_selection_cursor = 0
        self._secondary_priority_selection_cursor = 0
        self._deferred_tier_batches = [0, 0, 0]
        self._selection_next_keys: list[tuple[str, str] | None] = [None, None, None]
        self._coarse_seed_required: dict[tuple[str, str], None] = {}
        self._coarse_seed_cache: dict[tuple[str, int, int, str], ClosedCandle] = {}
        self._product_transports: dict[str, str] = {}

    def configure_product_transports(self, mapping: Mapping[str, str]) -> None:
        """Replace logical-to-final Coinbase REST transport mappings."""
        if not isinstance(mapping, Mapping):
            raise ValueError("product transport mapping must be a mapping")
        normalized = dict(mapping)
        if any(
            not is_valid_product_id(logical_product)
            or not is_valid_product_id(transport_product)
            for logical_product, transport_product in normalized.items()
        ):
            raise ValueError("product transport mapping contains an invalid product")
        if any(
            normalized.get(transport_product, transport_product) != transport_product
            for transport_product in normalized.values()
        ):
            raise ValueError("product transport mapping targets must be final")
        self._product_transports = normalized

    async def backfill(self, product_id: str, *, lookback: int, end: int) -> tuple[ClosedCandle, ...]:
        if not product_id or lookback <= 0:
            raise ValueError("product_id and positive lookback are required")
        if lookback > MAX_COINBASE_CANDLES_PER_REQUEST:
            raise ValueError("single backfill lookback cannot exceed Coinbase's 300-candle limit")
        if end <= 0 or end % 60 != 0:
            raise ValueError("backfill end must be a positive one-minute boundary")
        start = end - (lookback * 60)
        transport_product_id = self._product_transports.get(product_id, product_id)
        raw_candles = await self._fetch_with_permit(
            transport_product_id, start, end, "ONE_MINUTE",
        )
        try:
            candles = tuple(sorted(
                (self._convert_rest_candle(product_id, candle) for candle in raw_candles),
                key=lambda candle: candle.start,
            ))
        except (InvalidOperation, KeyError, TypeError, ValueError) as exc:
            raise BackfillError(f"invalid REST candle response for {product_id}: {exc}") from exc
        if any(candle.start < start or candle.start > end for candle in candles):
            raise BackfillError(f"REST candle response for {product_id} is outside the requested window")
        candles = tuple(candle for candle in candles if candle.start < end)
        starts = [candle.start for candle in candles]
        if len(starts) != len(set(starts)):
            raise BackfillError(f"REST candle response for {product_id} contains duplicate starts")
        if any(start_value < 0 or start_value % 60 != 0 for start_value in starts):
            raise BackfillError(f"REST candle response for {product_id} contains misaligned starts")
        return candles

    async def _fetch_with_permit(
        self,
        product_id: str,
        start: int,
        end: int,
        timeframe: str,
    ) -> list[dict[str, Any]]:
        async with self._semaphore:
            if self.request_permit is not None:
                await self.request_permit(self.request_owner)
            try:
                with caller_scope(
                    _BACKFILL_OWNER_CALLERS.get(
                        self.request_owner, CALLER_STREAM_REPAIR
                    )
                ):
                    return await self.fetch_candles(product_id, start, end, timeframe)
            except PublicRateLimitError:
                if self.rate_limit_observer is not None:
                    self.rate_limit_observer()
                raise

    async def backfill_many(
        self,
        product_ids: Iterable[str],
        *,
        lookback: int,
        end: int,
    ) -> BackfillBatchResult:
        products = tuple(sorted({product_id for product_id in product_ids if product_id}))
        if products:
            start = self._selection_cursor % len(products)
            ordered = products[start:] + products[:start]
            selected = ordered[:self.max_requests_per_run]
            deferred = ordered[self.max_requests_per_run:]
            self._selection_cursor = (start + len(selected)) % len(products)
        else:
            selected = ()
            deferred = ()

        async def fetch_one(product_id: str):
            try:
                candles = await self.backfill(product_id, lookback=lookback, end=end)
                if not candles:
                    raise BackfillError(f"REST backfill returned no candles for {product_id}")
                return product_id, candles, None
            except Exception as exc:
                return product_id, (), str(exc)

        results = await asyncio.gather(*(fetch_one(product_id) for product_id in selected))
        completed = {product_id: candles for product_id, candles, error in results if error is None}
        errors = {product_id: error for product_id, _candles, error in results if error is not None}
        return BackfillBatchResult(completed, deferred, errors, len(selected))

    async def backfill_requirements(
        self,
        requirements: dict[tuple[str, str], int],
        *,
        end: int,
        gap_anchors: dict[tuple[str, str], int] | None = None,
        gap_windows: dict[tuple[str, str], tuple[int, int]] | None = None,
        prior_candles: Mapping[tuple[str, str], ClosedCandle] | None = None,
        priority_keys: set[tuple[str, str]] | None = None,
        secondary_priority_keys: set[tuple[str, str]] | None = None,
        request_limit: int | None = None,
        batch_request_limit: int | None = None,
    ) -> RequirementBackfillResult:
        selection_limit = self.max_requests_per_run if request_limit is None else request_limit
        if (
            not isinstance(selection_limit, int)
            or isinstance(selection_limit, bool)
            or not 1 <= selection_limit <= self.max_requests_per_run
        ):
            raise ValueError("temporary request limit must be between 1 and the per-run backfill budget")
        if batch_request_limit is not None and (
            not isinstance(batch_request_limit, int) or isinstance(batch_request_limit, bool)
            or batch_request_limit <= 0
        ):
            raise ValueError("temporary soft batch limit must be a positive integer")
        batch_limits = [limit for limit in (self.max_requests_per_batch, batch_request_limit) if limit is not None]
        batch_limit = min(batch_limits) if batch_limits else None
        gap_anchors = gap_anchors or {}
        gap_windows = gap_windows or {}
        prior_candles = prior_candles or {}
        plan_started = time.perf_counter()
        plans = tuple(
            self._plan_source(
                product_id,
                timeframe,
                lookback,
                end,
                gap_anchor=gap_anchors.get((product_id, timeframe)),
                gap_window=gap_windows.get((product_id, timeframe)),
            )
            for (product_id, timeframe), lookback in sorted(requirements.items())
        )
        self.last_plan_seconds = time.perf_counter() - plan_started
        if not plans:
            return RequirementBackfillResult({}, (), {}, 0)
        selected, deferred, errors = self._select_backfill_plans(
            plans,
            priority_keys or set(),
            secondary_priority_keys or set(),
            request_limit=selection_limit,
            batch_limit=batch_limit,
        )
        page_cache: dict[tuple[str, int, int, str], asyncio.Task[list[dict[str, Any]]]] = {}

        async def fetch_one(plan: _BackfillPlan):
            key = (plan.product_id, plan.timeframe)
            try:
                candles = await self._fetch_source_history(
                    plan,
                    page_cache=page_cache,
                    prior_candle=prior_candles.get(key),
                )
                if not candles:
                    return (
                        key, (), frozenset(),
                        f"REST backfill returned no candles for {plan.product_id} {plan.timeframe}",
                        (plan.source_start, plan.source_end),
                    )
                return (
                    key,
                    candles,
                    frozenset(candle.start for candle in candles if candle._synthetic),
                    None,
                    (plan.source_start, plan.source_end),
                )
            except BackfillCoverageError as exc:
                return key, (), frozenset(), str(exc), exc.coverage_window
            except Exception as exc:
                return key, (), frozenset(), str(exc), None

        results = await asyncio.gather(*(fetch_one(plan) for plan in selected))
        for key, _candles, _empty_starts, error, _window in results:
            if error is None or not (
                "prior close" in error or error.startswith("REST backfill returned no candles")
            ):
                continue
            if key not in self._coarse_seed_required:
                if len(self._coarse_seed_required) >= MAX_LEARNED_COARSE_SEEDS:
                    del self._coarse_seed_required[next(iter(self._coarse_seed_required))]
                self._coarse_seed_required[key] = None
        completed = {key: candles for key, candles, _empty_starts, error, _window in results if error is None}
        errors.update({key: error for key, _candles, _empty_starts, error, _window in results if error is not None})
        request_count = len(page_cache)
        coverage_windows = {
            key: window for key, _candles, _empty_starts, _error, window in results if window is not None
        }
        authoritative_empty_starts = {
            key: empty_starts
            for key, _candles, empty_starts, error, _window in results
            if error is None and empty_starts
        }
        # A clean empty fetch (no transport/validation exception) proves the
        # series traded nothing in the requested window. Report it separately
        # so repair coordination can back the series off instead of retrying
        # the next quiet window at full live-gap cadence.
        quiet_windows = {
            key: window
            for key, _candles, _empty_starts, error, window in results
            if error is not None
            and error.startswith("REST backfill returned no candles")
            and window is not None
        }
        return RequirementBackfillResult(
            completed, tuple(deferred), errors, request_count, coverage_windows, authoritative_empty_starts,
            quiet_windows,
        )

    def _select_backfill_plans(
        self,
        plans: tuple[_BackfillPlan, ...],
        priority_keys: set[tuple[str, str]],
        secondary_priority_keys: set[tuple[str, str]],
        *,
        request_limit: int,
        batch_limit: int | None,
    ) -> tuple[list[_BackfillPlan], list[tuple[str, str]], dict[tuple[str, str], str]]:
        priority = tuple(plan for plan in plans if (plan.product_id, plan.timeframe) in priority_keys)
        secondary_keys = secondary_priority_keys - priority_keys
        secondary = tuple(plan for plan in plans if (plan.product_id, plan.timeframe) in secondary_keys)
        regular = tuple(
            plan for plan in plans
            if (plan.product_id, plan.timeframe) not in priority_keys | secondary_keys
        )
        groups = (priority, secondary, regular)
        cursors = (
            "_priority_selection_cursor", "_secondary_priority_selection_cursor", "_selection_cursor",
        )
        # Preserve gap priority normally, but a persistent gap must not prevent
        # other repair tiers from ever rebuilding the histories evaluations need.
        # Promote a tier after four constrained batches, oldest wait first.
        order = sorted(range(3), key=lambda tier: (
            -self._deferred_tier_batches[tier] if self._deferred_tier_batches[tier] >= 4 else 0,
            tier,
        ))
        selected_pages: set[tuple[str, int, int, str]] = set()
        selected, deferred, errors = [], [], {}
        remaining = request_limit
        for tier in order:
            earlier_tier_used_capacity = bool(selected_pages)
            group = groups[tier]
            next_key = self._selection_next_keys[tier]
            cursor = getattr(self, cursors[tier])
            if next_key is not None and group:
                # Backoff and completed repairs change the eligible list. Keep
                # the waiting series identity rather than its former index.
                cursor = next((
                    index for index, plan in enumerate(group)
                    if (plan.product_id, plan.timeframe) >= next_key
                ), 0)
            admitted, postponed, rejected, used, cursor = self._select_plan_group(
                group,
                cursor=cursor,
                request_limit=remaining,
                batch_limit=batch_limit,
                selected_pages=selected_pages,
            )
            setattr(self, cursors[tier], cursor)
            if group:
                next_plan = group[cursor]
                self._selection_next_keys[tier] = (next_plan.product_id, next_plan.timeframe)
            self._deferred_tier_batches[tier] = (
                self._deferred_tier_batches[tier] + 1 if postponed and earlier_tier_used_capacity else 0
            )
            selected.extend(admitted)
            deferred.extend(postponed)
            errors.update(rejected)
            remaining -= used
        return selected, deferred, errors

    def _select_plan_group(
        self,
        plans: tuple[_BackfillPlan, ...],
        *,
        cursor: int,
        request_limit: int,
        selected_pages: set[tuple[str, int, int, str]],
        batch_limit: int | None,
    ) -> tuple[
        list[_BackfillPlan],
        list[tuple[str, str]],
        dict[tuple[str, str], str],
        int,
        int,
    ]:
        if not plans:
            return [], [], {}, 0, cursor
        start = cursor % len(plans)
        ordered = plans[start:] + plans[:start]
        selected = []
        deferred = []
        errors = {}
        remaining = request_limit
        last_selected_offset = None
        first_deferred_offset = None
        for offset, plan in enumerate(ordered):
            key = (plan.product_id, plan.timeframe)
            plan_pages = set(self._plan_request_windows(plan))
            incremental_request_count = len(plan_pages - selected_pages)
            if len(plan_pages) > self.max_requests_per_run:
                errors[key] = "series requires more requests than the per-run backfill budget"
            elif incremental_request_count <= remaining and (
                batch_limit is None
                or not selected_pages
                or incremental_request_count == 0
                or len(selected_pages) + incremental_request_count <= batch_limit
            ):
                selected.append(plan)
                selected_pages.update(plan_pages)
                remaining -= incremental_request_count
                last_selected_offset = offset
            else:
                deferred.append(key)
                if first_deferred_offset is None:
                    first_deferred_offset = offset
        cursor_advance = (
            first_deferred_offset
            if first_deferred_offset is not None
            else last_selected_offset + 1 if last_selected_offset is not None else 1
        )
        return selected, deferred, errors, request_limit - remaining, (start + cursor_advance) % len(plans)

    def _plan_source(
        self,
        product_id: str,
        timeframe: str,
        lookback: int,
        end: int,
        *,
        gap_anchor: int | None = None,
        gap_window: tuple[int, int] | None = None,
    ) -> _BackfillPlan:
        if not product_id or timeframe not in TIMEFRAME_MAP or lookback <= 0 or end <= 0:
            raise ValueError("backfill plan requires a product, supported timeframe, lookback, and end")
        transport_product_id = self._product_transports.get(product_id, product_id)
        source_timeframe, factor = SYNTHETIC_TIMEFRAMES.get(timeframe, (timeframe, 1))
        target_interval = TIMEFRAME_MAP[timeframe]
        source_interval = TIMEFRAME_MAP[source_timeframe]
        aligned_end = (end // target_interval) * target_interval
        anchored_gap = False
        gap_window_end = None
        if gap_window is not None:
            if (
                not isinstance(gap_window, tuple)
                or len(gap_window) != 2
                or any(not isinstance(value, int) or isinstance(value, bool) for value in gap_window)
                or gap_window[0] < 0
                or gap_window[0] >= gap_window[1]
                or any(value % target_interval for value in gap_window)
            ):
                raise ValueError("backfill gap window must contain aligned target-timeframe boundaries")
            gap_anchor, gap_window_end = gap_window
        if gap_anchor is not None:
            if (
                not isinstance(gap_anchor, int)
                or isinstance(gap_anchor, bool)
                or gap_anchor < 0
                or gap_anchor % target_interval
            ):
                raise ValueError("backfill gap anchor must be a non-negative target-timeframe boundary")
            if gap_anchor + target_interval <= aligned_end:
                aligned_end = min(gap_window_end or gap_anchor + target_interval, aligned_end)
                anchored_gap = True
        if aligned_end <= 0:
            raise ValueError("backfill end does not contain a closed target timeframe")
        # T-cutover2: with native-canonical on, the 1m override is gone:
        # repair fetches the native granularity, synthetics their rollup base
        # (e.g. 10m from 5m). Flag off keeps the historical 1m override.
        if (
            anchored_gap
            and target_interval <= MAX_COINBASE_CANDLES_PER_REQUEST * TIMEFRAME_MAP["ONE_MINUTE"]
            and not self._native_canonical_enabled
        ):
            source_timeframe = "ONE_MINUTE"
            factor = target_interval // TIMEFRAME_MAP[source_timeframe]
            source_interval = TIMEFRAME_MAP[source_timeframe]
        source_count = (aligned_end - gap_anchor) // source_interval if anchored_gap else lookback * factor
        if anchored_gap and source_count > MAX_COINBASE_CANDLES_PER_REQUEST:
            # Keep proof anchored at the oldest gap, but consume the full page
            # in whole target candles so a growing gap cannot outrun repair.
            target_count = max(1, MAX_COINBASE_CANDLES_PER_REQUEST // factor)
            source_count = target_count * factor
            aligned_end = gap_anchor + target_count * target_interval
        needs_seed = self.request_owner == "repair" and not anchored_gap and source_count > 1
        planned_count = source_count + (1 if needs_seed else 0)
        request_count = (
            planned_count + MAX_COINBASE_CANDLES_PER_REQUEST - 1
        ) // MAX_COINBASE_CANDLES_PER_REQUEST
        fetch_count = (
            MAX_COINBASE_CANDLES_PER_REQUEST
            if anchored_gap
            else request_count * MAX_COINBASE_CANDLES_PER_REQUEST if needs_seed else source_count
        )
        source_start = aligned_end - (source_count * source_interval)
        fetch_start = max(0, aligned_end - (fetch_count * source_interval))
        seed_request_window = None
        if (
            (product_id, timeframe) in self._coarse_seed_required
            and fetch_start > 0
            and not (self.request_owner == "canonical" and source_count == 1)
        ):
            seed_timeframe = "ONE_HOUR" if source_interval < TIMEFRAME_MAP["ONE_HOUR"] else "ONE_DAY"
            seed_interval = TIMEFRAME_MAP[seed_timeframe]
            seed_end = ((fetch_start + seed_interval - 1) // seed_interval) * seed_interval
            if seed_end > source_start:
                seed_end = (fetch_start // seed_interval) * seed_interval
            if seed_end > 0:
                fetch_start = seed_end
                seed_request_window = (
                    transport_product_id,
                    max(0, seed_end - (MAX_COINBASE_CANDLES_PER_REQUEST * seed_interval)),
                    seed_end,
                    seed_timeframe,
                )
        request_count = (
            (aligned_end - fetch_start + (MAX_COINBASE_CANDLES_PER_REQUEST * source_interval) - 1)
            // (MAX_COINBASE_CANDLES_PER_REQUEST * source_interval)
        ) + (1 if seed_request_window is not None else 0)
        return _BackfillPlan(
            product_id=product_id,
            transport_product_id=transport_product_id,
            timeframe=timeframe,
            lookback=lookback,
            source_timeframe=source_timeframe,
            source_start=source_start,
            source_end=aligned_end,
            fetch_start=fetch_start,
            aggregation_factor=factor,
            request_count=request_count,
            seed_request_window=seed_request_window,
        )

    def _plan_request_windows(self, plan: _BackfillPlan) -> tuple[tuple[str, int, int, str], ...]:
        interval = TIMEFRAME_MAP[plan.source_timeframe]
        page_span = MAX_COINBASE_CANDLES_PER_REQUEST * interval
        source_windows = tuple(
            (
                plan.transport_product_id,
                start,
                min(start + page_span, plan.source_end),
                plan.source_timeframe,
            )
            for start in range(plan.fetch_start, plan.source_end, page_span)
        )
        if plan.seed_request_window is None:
            return source_windows
        if plan.seed_request_window in self._coarse_seed_cache:
            return source_windows
        return (*source_windows, plan.seed_request_window)

    async def _fetch_source_history(
        self,
        plan: _BackfillPlan,
        *,
        page_cache: dict[tuple[str, int, int, str], asyncio.Task[list[dict[str, Any]]]] | None = None,
        prior_candle: ClosedCandle | None = None,
    ) -> tuple[ClosedCandle, ...]:
        page_cache = page_cache if page_cache is not None else {}
        cached_seed = self._coarse_seed_cache.get(plan.seed_request_window) if plan.seed_request_window else None
        request_windows = self._plan_request_windows(plan)
        interval = TIMEFRAME_MAP[plan.source_timeframe]

        page_tasks = []
        for request_window in request_windows:
            task = page_cache.get(request_window)
            if task is None:
                task = asyncio.create_task(self._fetch_with_permit(*request_window))
                page_cache[request_window] = task
            page_tasks.append(task)

        pages = await asyncio.gather(*page_tasks)
        try:
            converted_pages = tuple(
                tuple(self._convert_rest_candle(plan.product_id, candle, request_window[3]) for candle in page)
                for request_window, page in zip(request_windows, pages)
            )
        except (InvalidOperation, KeyError, TypeError, ValueError) as exc:
            raise BackfillError(f"invalid REST candle response for {plan.product_id}: {exc}") from exc
        if any(
            candle.start < page_start or candle.start > page_end
            for (_product_id, page_start, page_end, _timeframe), page in zip(request_windows, converted_pages)
            for candle in page
        ):
            raise BackfillError(f"REST candle response for {plan.product_id} is outside the requested window")
        source_pages = tuple(
            (request_window, page)
            for request_window, page in zip(request_windows, converted_pages)
            if request_window != plan.seed_request_window
        )
        source = tuple(sorted(
            (
                candle
                for (_product_id, _page_start, page_end, _timeframe), page in source_pages
                for candle in page
                if candle.start < page_end
            ),
            key=lambda candle: candle.start,
        ))
        starts = [candle.start for candle in source]
        if len(starts) != len(set(starts)) or any(start % interval for start in starts):
            raise BackfillError(f"REST candle response for {plan.product_id} has duplicate or misaligned starts")
        prior = next((candle for candle in reversed(source) if candle.start < plan.source_start), None)
        if prior is None and prior_candle is not None:
            if (
                prior_candle.product_id != plan.product_id
                or prior_candle.timeframe != plan.source_timeframe
                or prior_candle.start + interval != plan.source_start
                or (prior_candle._synthetic and self.request_owner != "canonical")
            ):
                raise BackfillError("local prior candle does not immediately precede the repair window")
            prior = prior_candle
        if prior is None and plan.seed_request_window is not None:
            prior = cached_seed
            if prior is None:
                seed_page = converted_pages[request_windows.index(plan.seed_request_window)]
                seed_interval = TIMEFRAME_MAP[plan.seed_request_window[3]]
                seed_end = plan.seed_request_window[2]
                seed_starts = [candle.start for candle in seed_page if candle.start < seed_end]
                if len(seed_starts) != len(set(seed_starts)) or any(start % seed_interval for start in seed_starts):
                    raise BackfillError(
                        f"REST candle response for {plan.product_id} has duplicate or misaligned seed starts"
                    )
                prior = next(
                    (
                        candle for candle in reversed(sorted(seed_page, key=lambda candle: candle.start))
                        if candle.start + seed_interval <= seed_end
                    ),
                    None,
                )
                if prior is not None:
                    if plan.seed_request_window not in self._coarse_seed_cache:
                        if len(self._coarse_seed_cache) >= MAX_LEARNED_COARSE_SEEDS:
                            del self._coarse_seed_cache[next(iter(self._coarse_seed_cache))]
                        self._coarse_seed_cache[plan.seed_request_window] = prior
        source = tuple(candle for candle in source if candle.start >= plan.source_start)
        try:
            return rollup_closed_candles(
                source,
                plan.timeframe,
                source_start=plan.source_start,
                source_end=plan.source_end,
                prior_close=prior.close if prior is not None else None,
                product_id=plan.product_id,
                source_timeframe=plan.source_timeframe,
            )
        except ValueError as exc:
            raise BackfillCoverageError(
                str(exc),
                coverage_window=(plan.source_start, plan.source_end),
            ) from exc

    async def repair_gap(
        self,
        store: CandleStore,
        product_id: str,
        *,
        lookback: int,
        end: int,
    ) -> tuple[ClosedCandle, ...]:
        candles = await self.backfill(product_id, lookback=lookback, end=end)
        if not candles:
            raise BackfillError(f"REST gap repair returned no candles for {product_id}")
        store.replace_history(
            candles,
            recorded_at=datetime.fromtimestamp(end, tz=timezone.utc),
            repaired_starts={candle.start for candle in candles},
        )
        return candles

    @staticmethod
    def _convert_rest_candle(
        product_id: str,
        candle: dict[str, Any],
        timeframe: str = "ONE_MINUTE",
    ) -> ClosedCandle:
        return ClosedCandle(
            product_id=product_id,
            timeframe=timeframe,
            start=int(candle["start"]),
            open=Decimal(candle["open"]),
            high=Decimal(candle["high"]),
            low=Decimal(candle["low"]),
            close=Decimal(candle["close"]),
            volume=Decimal(candle["volume"]),
            trade_count=0,
        )
