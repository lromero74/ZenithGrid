"""Shadow-only runtime assembly for public streaming one-minute candles."""

import asyncio
import logging
import math
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from app.market_stream.candle_builder import (
    ONE_MINUTE_SECONDS,
    OneMinuteCandleBuilder,
)
from app.market_stream.candle_store import CandleStore
from app.market_stream.checkpoint import CandleCheckpointStore
from app.market_stream.pipeline_checkpoints import StreamCheckpointWriterMixin
from app.market_stream.models import (
    AsOfCandleSeries,
    AsOfCandleSnapshot,
    ClosedCandle,
    ProductStreamState,
    RestartGapBuckets,
    TickerEvent,
    TradeEvent,
    is_valid_product_id,
)
from app.market_stream.rollups import rollup_closed_candles
from app.utils.candle_utils import SYNTHETIC_TIMEFRAMES, TIMEFRAME_MAP


logger = logging.getLogger(__name__)

MAX_SHADOW_SNAPSHOT_CANDLES = 2_000
MAX_STREAM_CANDLE_SERIES = 5_000
MAX_SETTLED_RESTART_GAP_BUCKETS = 50_000
MAX_CONCURRENT_CHECKPOINT_BATCHES = 4
DEFAULT_CHECKPOINT_RETRY_DELAY_SECONDS = 1.0
DEFAULT_CHECKPOINT_SHUTDOWN_TIMEOUT_SECONDS = 10.0


class SnapshotCapacityError(RuntimeError):
    """An immutable shadow snapshot would exceed its candle-reference bound."""


class StreamCandlePipeline(StreamCheckpointWriterMixin):
    def __init__(
        self,
        *,
        redis: Any,
        allowed_lateness_seconds: float = 1,
        close_settle_delay_seconds: float = 0,
        checkpoint_store: CandleCheckpointStore | None = None,
        checkpoint_timeout_seconds: float = 1,
        checkpoint_retry_delay_seconds: float = DEFAULT_CHECKPOINT_RETRY_DELAY_SECONDS,
        checkpoint_shutdown_timeout_seconds: float = DEFAULT_CHECKPOINT_SHUTDOWN_TIMEOUT_SECONDS,
        restore_concurrency: int = 20,
    ) -> None:
        checkpoint_timings = (
            checkpoint_timeout_seconds,
            checkpoint_retry_delay_seconds,
            checkpoint_shutdown_timeout_seconds,
        )
        if (
            any(
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
                or value < 0
                for value in checkpoint_timings
            )
            or checkpoint_timeout_seconds == 0
            or checkpoint_shutdown_timeout_seconds == 0
            or restore_concurrency <= 0
        ):
            raise ValueError("checkpoint timeout and restore concurrency must be positive")
        self.builder = OneMinuteCandleBuilder(
            allowed_lateness_seconds=allowed_lateness_seconds,
            close_settle_delay_seconds=close_settle_delay_seconds,
        )
        self.store = CandleStore()
        self.checkpoints = checkpoint_store or CandleCheckpointStore(redis)
        self.checkpoint_timeout_seconds = float(checkpoint_timeout_seconds)
        self.checkpoint_retry_delay_seconds = float(checkpoint_retry_delay_seconds)
        self.checkpoint_shutdown_timeout_seconds = float(checkpoint_shutdown_timeout_seconds)
        self.restore_failures = 0
        self.checkpoint_failures = 0
        self.checkpoint_retries = 0
        self.quarantined_trade_count = 0
        self.repair_event_count = 0
        self._mutation_lock = asyncio.Lock()
        self._restore_semaphore = asyncio.Semaphore(restore_concurrency)
        self._checkpoint_write_semaphore = asyncio.Semaphore(MAX_CONCURRENT_CHECKPOINT_BATCHES)
        self._pending_live_checkpoints: dict[tuple[str, str], ClosedCandle] = {}
        self._inflight_live_checkpoints: dict[tuple[str, str], ClosedCandle] = {}
        self._checkpoint_flush_task: asyncio.Task | None = None
        self._quarantined_buckets: set[tuple[str, int]] = set()
        self._restart_quarantined_buckets: set[tuple[str, int]] = set()
        self._reconnect_inherited_gap_buckets: dict[tuple[str, str], set[int]] = {}
        self._reconnect_live_gap_buckets: dict[tuple[str, str], set[int]] = {}
        self._reconnect_quarantined_buckets: set[tuple[str, int]] = set()
        self._restart_gap_buckets: dict[tuple[str, str], set[int]] = {}
        self._settled_restart_gap_buckets: set[tuple[str, str, int]] = set()
        self._restart_gap_capacity_exhausted = False
        self._parity_invalidations: set[tuple[str, str, int]] = set()
        self._restart_observed_at: dict[str, float] = {}
        self._required_timeframes: dict[str, set[str]] = {}
        self._requirements: dict[tuple[str, str], int] = {}
        self._rollup_targets: dict[str, dict[str, set[str]]] = {}
        self._requirements_configured = False
        self._close_source_watermarks: dict[tuple[int, int], datetime | None] = {}
        self._latest_tickers: dict[str, TickerEvent] = {}
        self._product_close_watermarks: dict[str, datetime | None] = {}
        self._product_close_shards: dict[str, int] = {}
        self._last_published_rollup_start: dict[tuple[str, str], int] = {}
        self._provisional_closes: dict[tuple[str, str, int], ClosedCandle] = {}
        self._product_transports: dict[str, str] = {}

    async def set_close_source_active(
        self,
        source_key: tuple[int, int],
        *,
        active: bool,
    ) -> None:
        if (
            not isinstance(source_key, tuple)
            or len(source_key) != 2
            or any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in source_key)
        ):
            raise ValueError("close source key must contain non-negative shard and source integers")
        if not isinstance(active, bool):
            raise ValueError("close source active flag must be boolean")
        async with self._mutation_lock:
            if active:
                if source_key not in self._close_source_watermarks:
                    for product_id, shard_id in self._product_close_shards.items():
                        if shard_id == source_key[0]:
                            self._product_close_watermarks[product_id] = None
                self._close_source_watermarks.setdefault(source_key, None)
            else:
                self._close_source_watermarks.pop(source_key, None)

    async def drain_provisional_closes(self) -> tuple[ClosedCandle, ...]:
        """Return each SLA-timely close preview once without finalizing its raw bucket."""
        async with self._mutation_lock:
            provisional = tuple(
                self._provisional_closes[key]
                for key in sorted(self._provisional_closes)
            )
            self._provisional_closes.clear()
            return provisional

    def configure_requirements(
        self,
        requirements: dict[tuple[str, str], int],
    ) -> dict[tuple[str, str], int]:
        health_requirements = dict(requirements)
        retention: dict[tuple[str, str], int] = {}
        rollup_targets: dict[str, dict[str, set[str]]] = {}
        for (product_id, timeframe), lookback in requirements.items():
            if timeframe not in TIMEFRAME_MAP:
                raise ValueError(f"unsupported candle timeframe: {timeframe}")
            if not product_id or lookback <= 0:
                raise ValueError("candle requirements need a product and positive lookback")
            pending = [timeframe]
            visited = set()
            while pending:
                target = pending.pop()
                if target == "ONE_MINUTE" or target in visited:
                    continue
                visited.add(target)
                source = SYNTHETIC_TIMEFRAMES.get(target, ("ONE_MINUTE", 1))[0]
                factor = TIMEFRAME_MAP[target] // TIMEFRAME_MAP[source]
                source_key = (product_id, source)
                health_requirements.setdefault(source_key, 1)
                retention[source_key] = max(retention.get(source_key, 0), factor)
                rollup_targets.setdefault(product_id, {}).setdefault(source, set()).add(target)
                pending.append(source)
        if len(health_requirements) > MAX_STREAM_CANDLE_SERIES:
            raise ValueError("stream candle series capacity exceeded")
        previous_products = set(self._required_timeframes)
        self.store.replace_configuration(health_requirements, retention)
        if isinstance(self.checkpoints, CandleCheckpointStore):
            self.checkpoints.set_history_capacities({
                key: self.store.capacity(*key)
                for key in set(health_requirements) | set(retention)
            })
        self._required_timeframes = {}
        for product_id, timeframe in health_requirements:
            self._required_timeframes.setdefault(product_id, set()).add(timeframe)
        self._requirements = dict(requirements)
        for key, candle_count in retention.items():
            self._requirements[key] = max(self._requirements.get(key, 1), candle_count)
        self._rollup_targets = rollup_targets
        self._requirements_configured = True
        removed_products = previous_products - set(self._required_timeframes)
        self.builder.remove_products(removed_products)
        self._quarantined_buckets = {
            key for key in self._quarantined_buckets if key[0] not in removed_products
        }
        self._restart_quarantined_buckets = {
            key for key in self._restart_quarantined_buckets if key[0] not in removed_products
        }
        self._restart_gap_buckets = {
            key: buckets for key, buckets in self._restart_gap_buckets.items()
            if key in self._requirements
        }
        self._reconnect_inherited_gap_buckets = {
            key: buckets for key, buckets in self._reconnect_inherited_gap_buckets.items()
            if key in self._requirements
        }
        self._reconnect_live_gap_buckets = {
            key: buckets for key, buckets in self._reconnect_live_gap_buckets.items()
            if key in self._requirements
        }
        self._reconnect_quarantined_buckets = {
            key for key in self._reconnect_quarantined_buckets if key[0] not in removed_products
        }
        self._settled_restart_gap_buckets = {
            bucket for bucket in self._settled_restart_gap_buckets
            if bucket[:2] in self._requirements
        }
        self._last_published_rollup_start = {
            key: start for key, start in self._last_published_rollup_start.items()
            if key in self._requirements
        }
        for product_id in removed_products:
            self._product_close_watermarks.pop(product_id, None)
            self._product_close_shards.pop(product_id, None)
            self._restart_observed_at.pop(product_id, None)
        self._seed_alias_history_from_transports()
        return dict(self._requirements)

    def configure_product_transports(self, mapping: Mapping[str, str]) -> None:
        """Pin logical products to their Coinbase REST/stream transport identity."""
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
        self._seed_alias_history_from_transports()

    def _seed_alias_history_from_transports(self) -> None:
        recorded_at = datetime.now(timezone.utc)
        for logical_product, transport_product in self._product_transports.items():
            if logical_product == transport_product:
                continue
            for timeframe in self._required_timeframes.get(logical_product, ()):
                transport_history = self.store.get_history(transport_product, timeframe)
                if not transport_history:
                    continue
                logical_history = self.store.get_history(logical_product, timeframe)
                if len(logical_history) >= len(transport_history):
                    continue
                copied = tuple(replace(candle, product_id=logical_product) for candle in transport_history)
                self.store.replace_history(copied, recorded_at=recorded_at)

    async def replace_requirements(
        self,
        requirements: dict[tuple[str, str], int],
    ) -> dict[tuple[str, str], int]:
        async with self._mutation_lock:
            return self.configure_requirements(requirements)

    def get_repair_fences(
        self,
        requirements: dict[tuple[str, str], int],
    ) -> dict[tuple[str, str], int | None]:
        return {
            key: history[-1].start if (history := self.store.get_history(*key)) else None
            for key in requirements
        }

    def get_repair_gap_anchors(self, requirements: dict[tuple[str, str], int]) -> dict[tuple[str, str], int]:
        return {
            key: min(buckets) for key in requirements if (buckets := self._repair_gap_buckets(key))
        }

    def get_repair_gap_windows(
        self, requirements: dict[tuple[str, str], int],
    ) -> dict[tuple[str, str], tuple[int, int]]:
        return {
            key: (min(buckets), max(buckets) + TIMEFRAME_MAP[key[1]])
            for key in requirements if (buckets := self._repair_gap_buckets(key))
        }

    def _repair_gap_buckets(self, key: tuple[str, str]) -> frozenset[int] | None:
        if not (gap_buckets := self.store.get_gap_bucket_starts(*key)):
            return None
        return gap_buckets - self._reconnect_inherited_gap_buckets.get(key, set()) or gap_buckets

    def get_restart_repair_prior_candles(
        self,
        requirements: Iterable[tuple[str, str]],
    ) -> dict[tuple[str, str], ClosedCandle]:
        """Return contiguous local seeds for exact one-minute restart repairs only."""
        restart_gaps = self.get_gap_requirements(restart_only=True)
        prior_candles = {}
        for key in set(requirements) & set(restart_gaps):
            if key[1] != "ONE_MINUTE":
                continue
            gap_window = self.store.get_gap_bucket_window(*key)
            if gap_window is None:
                continue
            gap_start, _gap_end = gap_window
            prior = next(
                (
                    candle
                    for candle in reversed(self.store.get_history(*key))
                    if candle.start + ONE_MINUTE_SECONDS == gap_start and not candle._synthetic
                ),
                None,
            )
            if prior is not None:
                prior_candles[key] = prior
        return prior_candles

    async def apply_parity_quarantine(
        self,
        transitions: Iterable[tuple[str, str, bool]],
    ) -> None:
        async with self._mutation_lock:
            for product_id, timeframe, quarantined in transitions:
                if (product_id, timeframe) not in self._requirements:
                    continue
                self.store.set_parity_quarantine(product_id, timeframe, quarantined)

    async def mark_products_gap(self, product_ids: Iterable[str]) -> int:
        products = set(product_ids)
        marked = 0
        async with self._mutation_lock:
            for product_id, timeframe in self._requirements:
                if product_id not in products:
                    continue
                self.store.mark_gap(product_id, timeframe)
                marked += 1
        return marked

    def get_repair_requirements(
        self,
        *,
        now: datetime | None = None,
    ) -> dict[tuple[str, str], int]:
        degraded = {
            ProductStreamState.WARMING,
            ProductStreamState.GAP,
        }
        return {
            key: lookback
            for key, lookback in self._requirements.items()
            if len(self.store.get_history(*key)) < lookback
            or self.store.get_health(
                    *key,
                    now=now,
                    stale_after_seconds=max(
                        300,
                        (TIMEFRAME_MAP[key[1]] * 2) + self.builder.allowed_lateness_seconds,
                    ),
                    include_parity_quarantine=False,
                ) in degraded
        }

    def get_gap_requirements(self, *, restart_only: bool = False) -> dict[tuple[str, str], int]:
        if restart_only:
            if self._restart_gap_capacity_exhausted:
                return {}
            return {
                key: self._requirements.get(key, 1)
                for key, restart_buckets in self._restart_gap_buckets.items()
                if (
                    (gap_buckets := self.store.get_gap_bucket_starts(*key)) is not None
                    and gap_buckets.issubset(restart_buckets)
                )
            }
        gaps = {
            key: lookback
            for key, lookback in self._requirements.items()
            if self.store.get_health(*key, include_parity_quarantine=False) is ProductStreamState.GAP
        }
        return gaps

    def get_warming_requirements(self) -> dict[tuple[str, str], int]:
        return {
            key: lookback
            for key, lookback in self._requirements.items()
            if self.store.get_health(*key, include_parity_quarantine=False) is ProductStreamState.WARMING
        }

    async def get_acceptance_state(self) -> tuple[
        set[tuple[str, str]],
        set[tuple[str, str]],
        tuple[RestartGapBuckets, bool],
    ]:
        async with self._mutation_lock:
            current_gaps = {
                key for key in self.get_gap_requirements()
                if (gap_buckets := self.store.get_gap_bucket_starts(*key)) is None
                or not gap_buckets.issubset(self._reconnect_inherited_gap_buckets.get(key, set()))
            }
            warming = set(self.get_warming_requirements())
            exact_restart_gaps = self.get_gap_requirements(restart_only=True)
            restart_buckets = {
                key: gap_buckets
                for key in exact_restart_gaps
                if (gap_buckets := self.store.get_gap_bucket_starts(*key)) is not None
            }
            restart_recovery = restart_buckets, bool(self._restart_quarantined_buckets)
            return current_gaps, warming, restart_recovery

    async def get_acceptance_state_for(
        self,
        requirements: Mapping[tuple[str, str], int],
    ) -> tuple[
        set[tuple[str, str]],
        set[tuple[str, str]],
        tuple[RestartGapBuckets, bool],
    ]:
        """Return gap and warm-up state for one explicit evidence cohort."""
        required = dict(requirements)
        if any(
            key not in self._requirements
            or not isinstance(lookback, int)
            or isinstance(lookback, bool)
            or lookback <= 0
            for key, lookback in required.items()
        ):
            raise ValueError("acceptance requirements must be subscribed positive lookbacks")
        async with self._mutation_lock:
            required_product_ids = {product_id for product_id, _timeframe in required}
            current_gaps = {
                key for key in required
                if self.store.get_health(*key, include_parity_quarantine=False) is ProductStreamState.GAP
                and (
                    (gap_buckets := self.store.get_gap_bucket_starts(*key)) is None
                    or not gap_buckets.issubset(self._reconnect_inherited_gap_buckets.get(key, set()))
                )
            }
            warming = {
                key for key, lookback in required.items()
                if key not in current_gaps and len(self.store.get_history(*key)) < lookback
            }
            exact_restart_gaps = self.get_gap_requirements(restart_only=True)
            restart_buckets = {
                key: gap_buckets
                for key in exact_restart_gaps
                if key in required and (gap_buckets := self.store.get_gap_bucket_starts(*key)) is not None
            }
            restart_quarantine_pending = any(
                product_id in required_product_ids
                for product_id, _bucket_start in self._restart_quarantined_buckets
            )
            restart_recovery = restart_buckets, restart_quarantine_pending
            return current_gaps, warming, restart_recovery

    async def get_restart_quarantine_state_for(
        self,
        requirements: Mapping[tuple[str, str], int],
    ) -> tuple[RestartGapBuckets, bool]:
        """Return exact startup restart buckets before or after gap materialization."""
        required = dict(requirements)
        if any(
            key not in self._requirements
            or not isinstance(lookback, int)
            or isinstance(lookback, bool)
            or lookback <= 0
            for key, lookback in required.items()
        ):
            raise ValueError("acceptance requirements must be subscribed positive lookbacks")
        required_product_ids = {product_id for product_id, _timeframe in required}
        async with self._mutation_lock:
            restart_bucket_sets: dict[tuple[str, str], set[int]] = {
                key: set(self._restart_gap_buckets.get(key, ()))
                for key in required
            }
            for product_id, timeframe in required:
                interval = TIMEFRAME_MAP[timeframe]
                restart_bucket_sets[(product_id, timeframe)].update(
                    (bucket_start // interval) * interval
                    for quarantined_product_id, bucket_start in self._restart_quarantined_buckets
                    if quarantined_product_id == product_id
                    and (
                        timeframe == "ONE_MINUTE"
                        or (bucket_start + ONE_MINUTE_SECONDS) % interval == 0
                    )
                )
            restart_buckets = {
                key: frozenset(bucket_starts)
                for key, bucket_starts in restart_bucket_sets.items()
                if bucket_starts
            }
            restart_quarantine_pending = any(
                product_id in required_product_ids
                for product_id, _bucket_start in self._restart_quarantined_buckets
            )
            return restart_buckets, restart_quarantine_pending

    async def get_initial_evidence_gap_baseline_for(
        self,
        requirements: Mapping[tuple[str, str], int],
    ) -> set[tuple[str, str]]:
        """Return gaps already present before fresh evidence sockets are ready."""
        required = dict(requirements)
        if any(
            key not in self._requirements
            or not isinstance(lookback, int)
            or isinstance(lookback, bool)
            or lookback <= 0
            for key, lookback in required.items()
        ):
            raise ValueError("acceptance requirements must be subscribed positive lookbacks")
        async with self._mutation_lock:
            return {
                key for key in required
                if self.store.get_health(*key, include_parity_quarantine=False) is ProductStreamState.GAP
            }

    async def snapshot_as_of(
        self,
        product_id: str,
        requirements: dict[str, int],
        *,
        as_of_end: int,
    ) -> AsOfCandleSnapshot:
        if not is_valid_product_id(product_id) or not requirements:
            raise ValueError("as-of snapshot requires a product and candle requirements")
        if not isinstance(as_of_end, int) or isinstance(as_of_end, bool) or as_of_end <= 0:
            raise ValueError("as-of snapshot boundary must be a positive integer")
        checked_requirements = {}
        for timeframe, lookback in requirements.items():
            if (
                timeframe not in TIMEFRAME_MAP
                or not isinstance(lookback, int)
                or isinstance(lookback, bool)
                or lookback <= 0
            ):
                raise ValueError("as-of snapshot requirements are invalid")
            if (product_id, timeframe) not in self._requirements:
                raise ValueError("as-of snapshot series is not configured")
            checked_requirements[timeframe] = lookback
        if sum(checked_requirements.values()) > MAX_SHADOW_SNAPSHOT_CANDLES:
            raise SnapshotCapacityError("as-of snapshot candle capacity exceeded")

        series = []
        blocked_reasons = []
        async with self._mutation_lock:
            for timeframe, lookback in sorted(checked_requirements.items(), key=lambda item: TIMEFRAME_MAP[item[0]]):
                interval = TIMEFRAME_MAP[timeframe]
                history = tuple(
                    candle
                    for candle in self.store.get_history(product_id, timeframe)
                    if candle.start + interval <= as_of_end
                )
                candles = history[-lookback:]
                health = self.store.get_health(product_id, timeframe)
                if health is ProductStreamState.WARMING and len(candles) >= lookback:
                    health = ProductStreamState.HEALTHY
                if health is not ProductStreamState.HEALTHY:
                    blocked_reasons.append(f"{timeframe}:{health.value}")
                if len(candles) < lookback:
                    blocked_reasons.append(f"{timeframe}:insufficient_history")
                expected_start = ((as_of_end // interval) * interval) - interval
                if expected_start < 0 or not candles or candles[-1].start != expected_start:
                    blocked_reasons.append(f"{timeframe}:latest_closed_bucket_missing")
                series.append(AsOfCandleSeries(timeframe, lookback, health, candles))
            ticker = self._latest_tickers.get(product_id)
            if ticker is None or ticker.best_bid is None or ticker.best_ask is None:
                transport_product = self._product_transports.get(product_id, product_id)
                if transport_product != product_id:
                    transport_ticker = self._latest_tickers.get(transport_product)
                    if (
                        transport_ticker is not None
                        and transport_ticker.best_bid is not None
                        and transport_ticker.best_ask is not None
                    ):
                        ticker = transport_ticker
        return AsOfCandleSnapshot(
            product_id=product_id,
            as_of_end=as_of_end,
            series=tuple(series),
            blocked_reasons=tuple(dict.fromkeys(blocked_reasons)),
            best_bid=None if ticker is None else ticker.best_bid,
            best_ask=None if ticker is None else ticker.best_ask,
        )

    async def apply_backfill(
        self,
        completed: dict[tuple[str, str], tuple[ClosedCandle, ...]],
        *,
        recorded_at: datetime,
        repair_fences: dict[tuple[str, str], int | None],
        repair_windows: dict[tuple[str, str], tuple[int, int]] | None = None,
        authoritative_empty_starts: dict[tuple[str, str], frozenset[int]] | None = None,
    ) -> dict[tuple[str, str], int]:
        checkpoint_candles = []
        repair_windows = repair_windows or {}
        authoritative_empty_starts = authoritative_empty_starts or {}
        async with self._mutation_lock:
            for key, candles in completed.items():
                if key not in self._requirements:
                    continue
                existing = self.store.get_history(*key)
                merged = {candle.start: candle for candle in existing}
                merged.update({candle.start: candle for candle in candles})
                fence = repair_fences.get(key)
                for candle in existing:
                    if fence is None or candle.start > fence:
                        merged[candle.start] = candle
                history = tuple(merged[start] for start in sorted(merged))
                self.store.replace_history(
                    history,
                    recorded_at=recorded_at,
                    repaired_starts={candle.start for candle in candles},
                    repaired_window=repair_windows.get(key),
                    authoritative_empty_starts=authoritative_empty_starts.get(key),
                )
                unresolved_gap_buckets = set(self.store.get_gap_bucket_starts(*key) or ())
                for attributed_buckets in (
                    self._reconnect_inherited_gap_buckets,
                    self._reconnect_live_gap_buckets,
                ):
                    remaining = attributed_buckets.get(key, set()) & unresolved_gap_buckets
                    if remaining:
                        attributed_buckets[key] = remaining
                    else:
                        attributed_buckets.pop(key, None)
                if key[1] == "ONE_MINUTE":
                    watermark_known = bool(self._close_source_watermarks) or key[0] in self._product_close_watermarks
                    close_watermark = self._product_close_watermarks.get(key[0])
                    close_safe = next(
                        (
                            candle
                            for candle in reversed(history)
                            if (
                                not watermark_known
                                or (
                                    close_watermark is not None
                                    and self.builder.final_close_deadline(candle.start) <= close_watermark.timestamp()
                                )
                            )
                        ),
                        None,
                    )
                    if close_safe is not None:
                        self.builder.restore_closed(close_safe)
                checkpoint_candles.append(history[-1])
            for key, repaired_window in repair_windows.items():
                if key in completed or key not in self._requirements:
                    continue
                self.store.record_repair_window(*key, repaired_window)
            self._settle_repaired_restart_gaps(set(completed) | set(repair_windows))
            degraded_after_apply = self.get_repair_requirements(now=recorded_at)
        self._queue_checkpoints(checkpoint_candles)
        return degraded_after_apply

    async def apply_canonical_backfill(
        self,
        completed: dict[tuple[str, str], tuple[ClosedCandle, ...]],
        *,
        recorded_at: datetime,
    ) -> tuple[ClosedCandle, ...]:
        """Apply canonical one-minute candles and republish their canonical rollups."""
        if any(timeframe != "ONE_MINUTE" for _product_id, timeframe in completed):
            raise ValueError("canonical backfill must contain only one-minute candles")
        await self.apply_backfill(
            completed,
            recorded_at=recorded_at,
            repair_fences={
                key: max(candle.start for candle in candles) for key, candles in completed.items() if candles
            },
            authoritative_empty_starts={
                key: frozenset(candle.start for candle in candles if candle._synthetic)
                for key, candles in completed.items()
            },
        )
        canonical = tuple(
            candle
            for _key, candles in sorted(completed.items())
            for candle in candles
        )
        if not canonical:
            return ()
        async with self._mutation_lock:
            rollups = self._rollup_ready_candles(
                canonical,
                recorded_at=recorded_at,
                close_observed_at=recorded_at,
                canonical_source=True,
            )
        self._queue_checkpoints(tuple(
            self.store.get_history(product_id, timeframe)[-1]
            for product_id, timeframe in sorted({(candle.product_id, candle.timeframe) for candle in rollups})
        ))
        if rollups:
            await asyncio.sleep(0)
        return canonical + rollups

    async def restore(self, product_ids: Iterable[str], *, started_at: datetime) -> int:
        if started_at.tzinfo is None or started_at.utcoffset() is None:
            raise ValueError("checkpoint restore started_at must be timezone-aware")
        products = tuple(product_ids)
        await self.begin_observation(products, observed_at=started_at, restart=True)
        checkpoint_keys = tuple(
            (product_id, timeframe)
            for product_id in products
            for timeframe in sorted(self._required_timeframes.get(product_id, {"ONE_MINUTE"}))
        )
        checkpoints = await asyncio.gather(*(
            self._load_checkpoint(product_id, timeframe)
            for product_id, timeframe in checkpoint_keys
        ))
        histories = await asyncio.gather(*(
            self._load_history(product_id, timeframe)
            for product_id, timeframe in checkpoint_keys
        ))
        restored = 0
        for (product_id, timeframe), candle, history in zip(checkpoint_keys, checkpoints, histories):
            newest = candle if candle is not None else (history[-1] if history else None)
            if newest is None:
                continue
            try:
                for stored in history:
                    # The single checkpoint stays authoritative at its own start;
                    # persisted history only fills the earlier lookback.
                    if candle is not None and stored.start >= candle.start:
                        continue
                    self.store.append(
                        stored,
                        recorded_at=datetime.fromtimestamp(
                            stored.start + TIMEFRAME_MAP[timeframe],
                            tz=timezone.utc,
                        ),
                    )
                if candle is not None:
                    self.store.append(
                        candle,
                        recorded_at=datetime.fromtimestamp(
                            candle.start + TIMEFRAME_MAP[timeframe],
                            tz=timezone.utc,
                        ),
                    )
            except Exception as exc:
                self.restore_failures += 1
                logger.warning(
                    "Streaming candle history restore failed for %s %s: %s",
                    product_id, timeframe, exc,
                )
                continue
            if timeframe == "ONE_MINUTE":
                self.builder.restore_closed(newest)
            restored += 1
        self._seed_alias_history_from_transports()
        return restored

    async def _load_history(self, product_id: str, timeframe: str) -> tuple[ClosedCandle, ...]:
        capacity = self.store.capacity(product_id, timeframe)
        try:
            async with self._restore_semaphore:
                loaded = await asyncio.wait_for(
                    self.checkpoints.load_history(product_id, timeframe, capacity=capacity),
                    timeout=self.checkpoint_timeout_seconds,
                )
        except Exception as exc:
            self.restore_failures += 1
            logger.warning("Streaming candle history restore failed for %s: %s", product_id, exc)
            return ()
        if not isinstance(loaded, (tuple, list)) or not all(
            isinstance(candle, ClosedCandle) for candle in loaded
        ):
            return ()
        return tuple(loaded)

    async def _load_checkpoint(self, product_id: str, timeframe: str) -> ClosedCandle | None:
        try:
            async with self._restore_semaphore:
                return await asyncio.wait_for(
                    self.checkpoints.load_checkpoint(product_id, timeframe),
                    timeout=self.checkpoint_timeout_seconds,
                )
        except Exception as exc:
            self.restore_failures += 1
            logger.warning("Streaming candle checkpoint restore failed for %s: %s", product_id, exc)
            return None

    async def process_tickers(self, tickers: Iterable[TickerEvent]) -> None:
        """Keep the latest bid/ask quote per product for live spread evaluation."""
        async with self._mutation_lock:
            for ticker in tickers:
                previous = self._latest_tickers.get(ticker.product_id)
                if previous is None or ticker.event_time >= previous.event_time:
                    self._latest_tickers[ticker.product_id] = ticker

    async def process_trades(
        self,
        trades: Iterable[TradeEvent],
        *,
        received_at: datetime,
        source_published_at: datetime | None = None,
        source_key: tuple[int, int] | None = None,
        product_ids: Iterable[str],
        sweep_rollups: bool = True,
    ) -> tuple[ClosedCandle, ...]:
        if source_published_at is not None and (
            source_published_at.tzinfo is None or source_published_at.utcoffset() is None
        ):
            raise ValueError("source_published_at must be timezone-aware")
        if source_key is not None and source_published_at is None:
            raise ValueError("source_key requires source_published_at")
        products = tuple(product_ids)
        permitted = set(products)
        filtered_trades = []
        for trade in trades:
            if trade.product_id not in permitted:
                raise ValueError("stream trade does not belong to the calling shard")
            if trade.snapshot:
                continue
            filtered_trades.append(trade)
        async with self._mutation_lock:
            if source_key is not None and source_key not in self._close_source_watermarks:
                raise ValueError("close source is not active")
            required_products = set(self._required_timeframes) if self._requirements_configured else permitted
            close_products = permitted & required_products
            for trade in filtered_trades:
                if trade.product_id not in required_products:
                    continue
                restart_observed_at = self._restart_observed_at.get(trade.product_id)
                if restart_observed_at is not None and trade.event_time.timestamp() < restart_observed_at:
                    continue
                bucket_start = int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
                if (trade.product_id, bucket_start) in self._quarantined_buckets:
                    self.quarantined_trade_count += 1
                    continue
                self.builder.ingest_trade(
                    trade,
                    received_at=received_at,
                    source_published_at=source_published_at,
                )
            repair_events = self.builder.drain_repair_events()
            self.repair_event_count += len(repair_events)
            for event in repair_events:
                if event.reason != "late_after_close":
                    continue
                for timeframe in self._required_timeframes.get(event.product_id, {"ONE_MINUTE"}):
                    interval = TIMEFRAME_MAP[timeframe]
                    affected_start = (event.bucket_start // interval) * interval
                    publication_deadline = affected_start + interval + self.builder.allowed_lateness_seconds
                    if received_at.timestamp() < publication_deadline:
                        continue
                    self.store.mark_gap(
                        event.product_id,
                        timeframe,
                        bucket_start=affected_start,
                        require_change=True,
                    )
                    self._parity_invalidations.add((event.product_id, timeframe, affected_start))
                    restart_observed_at = self._restart_observed_at.get(event.product_id)
                    if restart_observed_at is not None and event.event_time.timestamp() < restart_observed_at:
                        self._record_restart_gap_bucket(
                            (event.product_id, timeframe),
                            affected_start,
                        )
            close_observed_at = min(received_at, source_published_at) if source_published_at else received_at
            if source_key is not None:
                previous_watermark = self._close_source_watermarks[source_key]
                self._close_source_watermarks[source_key] = (
                    close_observed_at
                    if previous_watermark is None
                    else max(previous_watermark, close_observed_at)
                )
                shard_watermarks = tuple(
                    watermark
                    for (shard_id, _source_id), watermark in self._close_source_watermarks.items()
                    if shard_id == source_key[0]
                )
                close_observed_at = (
                    min(shard_watermarks)
                    if shard_watermarks and all(watermark is not None for watermark in shard_watermarks)
                    else None
                )
                for product_id in close_products:
                    self._product_close_shards[product_id] = source_key[0]
                    self._product_close_watermarks[product_id] = close_observed_at
            if close_observed_at is not None:
                for candle in self.builder.preview_ready(now=close_observed_at, product_ids=close_products):
                    self._provisional_closes.setdefault(
                        (candle.product_id, candle.timeframe, candle.start),
                        candle,
                    )
            closed = (
                self.builder.close_ready(now=close_observed_at, product_ids=close_products)
                if close_observed_at is not None
                else ()
            )
            reconciled_closed = []
            for candle in closed:
                existing = next(
                    (
                        stored
                        for stored in reversed(self.store.get_history(candle.product_id, candle.timeframe))
                        if stored.start == candle.start
                    ),
                    None,
                )
                if existing is not None and existing._synthetic:
                    history = tuple(
                        candle if stored.start == candle.start else stored
                        for stored in self.store.get_history(candle.product_id, candle.timeframe)
                    )
                    self.store.replace_history(history, recorded_at=received_at, repaired_starts=set())
                    authoritative = candle
                else:
                    authoritative = existing or candle
                self.store.append(authoritative, recorded_at=received_at)
                reconciled_closed.append(authoritative)
            closed = tuple(reconciled_closed)
            rollups = self._rollup_ready_candles(
                closed,
                recorded_at=received_at,
                close_observed_at=close_observed_at,
                product_ids=products if sweep_rollups and close_observed_at is not None else (),
            )
            self._expire_quarantined_buckets(products, received_at)
        published = closed + rollups
        self._queue_checkpoints(published)
        if published:
            await asyncio.sleep(0)
        return published

    async def drain_parity_invalidations(self) -> tuple[tuple[str, str, int], ...]:
        """Return repaired-candle parity candidates that must not be compared provisionally."""
        invalidations = tuple(sorted(self._parity_invalidations))
        self._parity_invalidations.clear()
        return invalidations

    def _rollup_ready_candles(
        self,
        one_minute_candles: tuple[ClosedCandle, ...],
        *,
        recorded_at: datetime,
        close_observed_at: datetime | None = None,
        product_ids: Iterable[str] = (),
        canonical_source: bool = False,
    ) -> tuple[ClosedCandle, ...]:
        close_clock = close_observed_at or recorded_at
        published = []
        pending = list(one_minute_candles)
        pending_keys = {
            (candle.product_id, candle.timeframe, candle.start) for candle in pending
        }
        for product_id in product_ids:
            for source_timeframe in self._rollup_targets.get(product_id, {}):
                history = self.store.get_history(product_id, source_timeframe)
                if not history:
                    continue
                latest = history[-1]
                key = (latest.product_id, latest.timeframe, latest.start)
                if key not in pending_keys:
                    pending.append(latest)
                    pending_keys.add(key)
        refreshed_canonical_windows: set[tuple[str, str, int]] = set()
        while pending:
            source_candle = pending.pop(0)
            product_id = source_candle.product_id
            source_timeframe = source_candle.timeframe
            source_health = self.store.get_health(product_id, source_timeframe)
            if source_health is ProductStreamState.GAP:
                continue
            for timeframe in sorted(
                self._rollup_targets.get(product_id, {}).get(source_timeframe, set()),
                key=TIMEFRAME_MAP.__getitem__,
            ):
                interval = TIMEFRAME_MAP[timeframe]
                current_target_end = int(
                    (
                        close_clock.timestamp()
                        - self.builder.allowed_lateness_seconds
                        - self.builder.close_settle_delay_seconds
                    ) // interval
                ) * interval
                current_target_start = current_target_end - interval
                if current_target_start < 0:
                    continue
                source_history = self.store.get_history(product_id, source_timeframe)
                if not source_history:
                    continue
                aligned = (source_history[0].start // interval) * interval
                first_window = aligned if aligned == source_history[0].start else aligned + interval
                required = self._requirements.get((product_id, timeframe), 1)
                earliest_needed = current_target_start - (required - 1) * interval
                target_key = (product_id, timeframe)
                target_history = self.store.get_history(product_id, timeframe)
                # Catch up the unpublished tail only. Older missing buckets belong
                # to backfill; appending behind an existing close is a conflict.
                target_start = max(
                    first_window,
                    earliest_needed,
                    target_history[-1].start if target_history else 0,
                    self._last_published_rollup_start.get(target_key, -interval) + interval,
                )
                if canonical_source:
                    target_start = max(first_window, earliest_needed, (source_candle.start // interval) * interval)
                while target_start <= current_target_start:
                    target_end = target_start + interval
                    refresh_key = (product_id, timeframe, target_start)
                    if canonical_source and refresh_key in refreshed_canonical_windows:
                        target_start += interval
                        continue
                    target_history = self.store.get_history(product_id, timeframe)
                    existing = next(
                        (candle for candle in reversed(target_history) if candle.start == target_start),
                        None,
                    ) if target_history else None
                    if (
                        canonical_source and existing is None and target_history
                        and target_start < target_history[-1].start
                    ):
                        target_start += interval
                        continue
                    if existing is not None:
                        if not existing._synthetic and not canonical_source:
                            self._last_published_rollup_start[target_key] = target_start
                            published.append(existing)
                            pending.append(existing)
                            target_start += interval
                            continue
                    source_history = self.store.get_history(product_id, source_timeframe)
                    history = tuple(
                        candle for candle in source_history
                        if target_start <= candle.start < target_end
                    )
                    prior_close = next(
                        (candle.close for candle in reversed(source_history) if candle.start < target_start),
                        None,
                    )
                    if history and history[0].start > target_start and prior_close is None:
                        target_start += interval
                        continue
                    rolled = rollup_closed_candles(
                        history,
                        timeframe,
                        source_start=target_start,
                        source_end=target_end,
                        prior_close=prior_close,
                    )
                    if not rolled:
                        target_start += interval
                        continue
                    candidate = rolled[-1]
                    if candidate.start != target_start:
                        target_start += interval
                        continue
                    if existing is not None and (existing._synthetic or canonical_source) and not candidate._synthetic:
                        replacement = tuple(
                            candidate if stored.start == candidate.start else stored
                            for stored in target_history
                        )
                        self.store.replace_history(replacement, recorded_at=recorded_at, repaired_starts=set())
                        stored = True
                    elif existing is not None:
                        candidate = existing
                        stored = True
                    else:
                        stored = self.store.append(candidate, recorded_at=recorded_at)
                    if stored:
                        self._last_published_rollup_start[(product_id, timeframe)] = max(
                            candidate.start, self._last_published_rollup_start.get((product_id, timeframe), -interval),
                        )
                        if canonical_source:
                            refreshed_canonical_windows.add(refresh_key)
                        published.append(candidate)
                        pending.append(candidate)
                    target_start += interval
        return tuple(published)

    async def begin_observation(
        self,
        product_ids: Iterable[str],
        *,
        observed_at: datetime,
        restart: bool = False,
        planned_restart: bool = False,
    ) -> None:
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("stream observation timestamp must be timezone-aware")
        if restart and planned_restart:
            raise ValueError("stream observation cannot reset and extend restart state together")
        products = tuple(product_ids)
        bucket_start = int(observed_at.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
        async with self._mutation_lock:
            buckets = {(product_id, bucket_start) for product_id in products}
            self._quarantined_buckets.update(buckets)
            if restart:
                self._restart_quarantined_buckets.clear()
                self._restart_gap_buckets.clear()
                self._settled_restart_gap_buckets.clear()
                self._restart_gap_capacity_exhausted = False
                self._restart_observed_at.clear()
                self._restart_quarantined_buckets.update(buckets)
                self._restart_observed_at.update({product_id: observed_at.timestamp() for product_id in products})
            elif planned_restart:
                planned_restart_buckets = {
                    (product_id, restart_bucket_start)
                    for product_id in products
                    if product_id in self._restart_observed_at
                    for restart_bucket_start in range(
                        int(self._restart_observed_at[product_id] // ONE_MINUTE_SECONDS)
                        * ONE_MINUTE_SECONDS,
                        bucket_start + ONE_MINUTE_SECONDS,
                        ONE_MINUTE_SECONDS,
                    )
                }
                self._quarantined_buckets.update(planned_restart_buckets)
                self._restart_quarantined_buckets.update(planned_restart_buckets)

    async def quarantine_products(
        self,
        product_ids: Iterable[str],
        *,
        observed_at: datetime,
        reconnect_recovery: bool = False,
    ) -> int:
        products = tuple(product_ids)
        inherited_gap_buckets = {
            key: set(self.store.get_gap_bucket_starts(*key) or ())
            - self._reconnect_live_gap_buckets.get(key, set())
            for key in self._requirements
            if reconnect_recovery and key[0] in products
        }
        await self.begin_observation(products, observed_at=observed_at)
        async with self._mutation_lock:
            for key, bucket_starts in inherited_gap_buckets.items():
                if bucket_starts:
                    self._reconnect_inherited_gap_buckets.setdefault(key, set()).update(bucket_starts)
            if reconnect_recovery:
                bucket_start = int(observed_at.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
                self._reconnect_quarantined_buckets.update((product_id, bucket_start) for product_id in products)
            dropped = self.builder.quarantine_open(products)
            self._quarantined_buckets.update(dropped)
            return len(dropped)

    async def quarantine_buckets(
        self,
        buckets: Iterable[tuple[str, int]],
        *,
        restart: bool = False,
    ) -> int:
        """Quarantine exact candle buckets and discard only matching open raw candles."""
        requested = frozenset(buckets)
        for product_id, bucket_start in requested:
            if not product_id or bucket_start < 0 or bucket_start % ONE_MINUTE_SECONDS:
                raise ValueError("quarantined bucket must have a product and minute-aligned start")
        async with self._mutation_lock:
            self._quarantined_buckets.update(requested)
            if restart:
                self._restart_quarantined_buckets.update(requested)
            return len(self.builder.quarantine_buckets(requested))

    def _expire_quarantined_buckets(self, product_ids: Iterable[str], now: datetime) -> None:
        permitted = set(product_ids)
        expired = {
            key for key in self._quarantined_buckets
            if key[0] in permitted and self.builder.final_close_deadline(key[1]) <= now.timestamp()
        }
        for product_id, bucket_start in expired:
            restart_bucket = (product_id, bucket_start) in self._restart_quarantined_buckets
            reconnect_bucket = (product_id, bucket_start) in self._reconnect_quarantined_buckets
            for timeframe in self._required_timeframes.get(product_id, {"ONE_MINUTE"}):
                interval = TIMEFRAME_MAP[timeframe]
                if timeframe == "ONE_MINUTE" or (bucket_start + ONE_MINUTE_SECONDS) % interval == 0:
                    affected_start = (bucket_start // interval) * interval
                    self.store.mark_gap(product_id, timeframe, bucket_start=affected_start)
                    if reconnect_bucket:
                        self._reconnect_live_gap_buckets.setdefault((product_id, timeframe), set()).add(affected_start)
                    if restart_bucket:
                        self._record_restart_gap_bucket(
                            (product_id, timeframe),
                            affected_start,
                        )
        self._quarantined_buckets = {
            key for key in self._quarantined_buckets
            if key[0] not in permitted or self.builder.final_close_deadline(key[1]) > now.timestamp()
        }
        self._restart_quarantined_buckets &= self._quarantined_buckets
        self._reconnect_quarantined_buckets &= self._quarantined_buckets

    def _record_restart_gap_bucket(
        self,
        key: tuple[str, str],
        bucket_start: int,
    ) -> None:
        if self._restart_gap_capacity_exhausted:
            return
        bucket_id = (*key, bucket_start)
        if bucket_id not in self._settled_restart_gap_buckets:
            self._restart_gap_buckets.setdefault(key, set()).add(bucket_start)

    def _settle_repaired_restart_gaps(
        self,
        keys: set[tuple[str, str]],
    ) -> None:
        for key in keys:
            attributed = self._restart_gap_buckets.get(key)
            if not attributed:
                continue
            unresolved = set(self.store.get_gap_bucket_starts(*key) or ())
            settled = attributed - unresolved
            new_settled = {
                (*key, bucket_start) for bucket_start in settled
            } - self._settled_restart_gap_buckets
            if (
                len(self._settled_restart_gap_buckets) + len(new_settled)
                > MAX_SETTLED_RESTART_GAP_BUCKETS
            ):
                self._restart_gap_capacity_exhausted = True
                self._restart_gap_buckets.clear()
                self._settled_restart_gap_buckets.clear()
                logger.warning(
                    "Restart gap identity capacity exhausted; treating all gaps as live "
                    "until the next process generation"
                )
                return
            self._settled_restart_gap_buckets.update(
                new_settled
            )
            remaining = attributed & unresolved
            if remaining:
                self._restart_gap_buckets[key] = remaining
            else:
                self._restart_gap_buckets.pop(key, None)
