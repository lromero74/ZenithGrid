"""Trade-ID continuity, gap replay, and first-minute quarantine for the stream supervisor."""

import asyncio
import logging
from datetime import datetime

from app.market_stream.candle_builder import ONE_MINUTE_SECONDS
from app.market_stream.coinbase_protocol import ParsedProtocolMessage
from app.market_stream.exchange_trade_replay import ExchangeTradeReplayUnavailable


logger = logging.getLogger(__name__)


class StreamTradeGapMixin:
    """Supervisor state helpers for source trade observations and gap replays."""

    def update_source_trade_observations(
        self,
        message: ParsedProtocolMessage,
        source_key: tuple[int, int],
    ) -> tuple[str, ...]:
        """Return products whose observed Exchange ID range needs authoritative replay proof."""
        if not message.trade_id_continuity_proven:
            return ()
        last_trade_ids = self._source_last_trade_ids[source_key]
        gap_targets = self._source_trade_gap_targets[source_key]
        new_gap_products = set()
        for trade in message.trades:
            if trade.snapshot:
                continue
            try:
                trade_id = int(trade.trade_id)
            except (TypeError, ValueError):
                continue
            observed_trade_id = last_trade_ids.get(trade.product_id)
            if observed_trade_id is None:
                last_trade_ids[trade.product_id] = trade_id
            elif trade_id > observed_trade_id + 1:
                previous_target = gap_targets.get(trade.product_id)
                if previous_target is None or trade_id > previous_target:
                    gap_targets[trade.product_id] = trade_id
                    new_gap_products.add(trade.product_id)
            elif trade_id > observed_trade_id:
                last_trade_ids[trade.product_id] = trade_id

        for product_id, heartbeat_trade_id in message.heartbeat_trade_ids:
            observed_trade_id = last_trade_ids.get(product_id)
            if observed_trade_id is None:
                last_trade_ids[product_id] = heartbeat_trade_id
            elif heartbeat_trade_id > observed_trade_id:
                previous_target = gap_targets.get(product_id)
                if previous_target is None or heartbeat_trade_id > previous_target:
                    gap_targets[product_id] = heartbeat_trade_id
                    new_gap_products.add(product_id)
        return tuple(sorted(new_gap_products))

    async def quarantine_uncovered_snapshot_buckets(
        self,
        message: ParsedProtocolMessage,
        *,
        source_key: tuple[int, int],
        observed_at: datetime,
    ) -> None:
        """Exclude a first-source snapshot's partial minute from raw candle construction."""
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("snapshot observation time must be timezone-aware")
        observed_bucket_start = int(observed_at.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
        snapshots_by_bucket: dict[int, set[str]] = {}
        for trade in message.trades:
            if not trade.snapshot:
                continue
            bucket_start = int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
            if bucket_start != observed_bucket_start:
                continue
            snapshot_key = (source_key, trade.product_id, bucket_start)
            if snapshot_key in self._snapshot_quarantine_buckets:
                continue
            if self._has_confirmed_alternate_source(trade.product_id, source_key, bucket_start):
                continue
            self._snapshot_quarantine_buckets.add(snapshot_key)
            snapshots_by_bucket.setdefault(bucket_start, set()).add(trade.product_id)
        for bucket_start, product_ids in sorted(snapshots_by_bucket.items()):
            await self.candle_pipeline.quarantine_buckets(
                {(product_id, bucket_start) for product_id in product_ids},
            )

    async def quarantine_startup_first_live_buckets(
        self,
        message: ParsedProtocolMessage,
        *,
        source_key: tuple[int, int],
        observed_at: datetime,
    ) -> set[tuple[str, int]]:
        """Exclude a startup source's first partial live minute from raw candle evidence."""
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("startup live observation time must be timezone-aware")
        first_live_buckets = self._source_first_live_trade_buckets[source_key]
        first_live_products = {
            trade.product_id
            for trade in message.trades
            if (
                not trade.snapshot
                and trade.product_id in self._startup_first_live_products
                and trade.product_id not in first_live_buckets
            )
        }
        buckets = {
            (trade.product_id, int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS)
            for trade in message.trades
            if (
                not trade.snapshot
                and trade.product_id in first_live_products
                and not self._has_confirmed_alternate_source(
                    trade.product_id,
                    source_key,
                    int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS,
                )
            )
        }
        self._startup_first_live_products.difference_update(first_live_products)
        if not buckets:
            return set()
        self._startup_quarantined_acceptance_buckets.update(buckets)
        await self.candle_pipeline.quarantine_buckets(
            buckets,
            restart=True,
        )
        if self.acceptance_tracker is not None:
            self.acceptance_tracker.record_initial_restart_buckets(
                tuple(
                    (product_id, "ONE_MINUTE", bucket_start)
                    for product_id, bucket_start in buckets
                )
            )
        return buckets

    def _has_confirmed_alternate_source(
        self,
        product_id: str,
        source_key: tuple[int, int],
        bucket_start: int,
    ) -> bool:
        for candidate_key, products in self._source_logical_products.items():
            is_active_alternate = candidate_key != source_key and candidate_key in self._active_websockets
            if not is_active_alternate or product_id not in products:
                continue
            first_live_bucket = self._source_first_live_trade_buckets[candidate_key].get(product_id)
            if first_live_bucket is not None and first_live_bucket < bucket_start:
                return True
        return False

    def record_live_trade_observations(
        self,
        message: ParsedProtocolMessage,
        source_key: tuple[int, int],
    ) -> None:
        """Record products proven by a source's non-snapshot trade delivery."""
        self._source_live_trade_products[source_key].update(
            trade.product_id for trade in message.trades if not trade.snapshot
        )
        first_live_buckets = self._source_first_live_trade_buckets[source_key]
        for trade in message.trades:
            if trade.snapshot:
                continue
            bucket_start = int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
            first_live_buckets.setdefault(trade.product_id, bucket_start)

    async def recover_source_trade_gaps(
        self,
        *,
        source_key: tuple[int, int],
        product_ids: tuple[str, ...],
        received_at: datetime,
        source_published_at: datetime | None,
        subscribed_products: tuple[str, ...],
    ) -> None:
        """Schedule heartbeat/raw-ID gap replays as background tasks.

        The replay does bounded REST fetches behind a budget wait that can
        stall for many seconds. Awaiting it here would hold the websocket
        receive loop past the ping timeout and drop every shard, so this
        method only deduplicates and schedules; the loop never waits.
        """
        gap_targets = self._source_trade_gap_targets[source_key]
        for product_id in product_ids:
            observed_trade_id = self._source_last_trade_ids[source_key].get(product_id)
            target_trade_id = gap_targets.get(product_id)
            recovery_key = (source_key, product_id)
            if (
                observed_trade_id is None
                or target_trade_id is None
                or recovery_key in self._source_trade_recoveries
                or recovery_key in self._failed_source_trade_gaps
            ):
                continue
            self._source_trade_recoveries.add(recovery_key)
            self._trade_replay_telemetry["started"] += 1
            self._trade_replay_telemetry["in_flight"] = len(self._source_trade_recoveries)
            self.health.record_trade_replay(self._trade_replay_telemetry)
            task = asyncio.create_task(self._run_trade_replay(
                recovery_key=recovery_key,
                product_id=product_id,
                observed_trade_id=observed_trade_id,
                target_trade_id=target_trade_id,
                received_at=received_at,
                source_published_at=source_published_at,
                subscribed_products=subscribed_products,
            ))
            self._replay_tasks.add(task)
            task.add_done_callback(self._replay_tasks.discard)

    async def drain_trade_replays(self) -> None:
        """Wait for all scheduled gap replays (tests and orderly shutdown)."""
        tasks = tuple(self._replay_tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_trade_replay(
        self,
        *,
        recovery_key: tuple[tuple[int, int], str],
        product_id: str,
        observed_trade_id: int,
        target_trade_id: int,
        received_at: datetime,
        source_published_at: datetime | None,
        subscribed_products: tuple[str, ...],
    ) -> None:
        """Replay a heartbeat or raw-ID candidate only after Exchange proves full coverage."""
        source_key = recovery_key[0]
        gap_targets = self._source_trade_gap_targets[source_key]
        outcome = None
        async with self._replay_semaphore:
            try:
                if self.trade_replay is None:
                    raise ExchangeTradeReplayUnavailable("Exchange trade replay is unavailable")
                recovered = await self.trade_replay.replay_missing_exchange_trades(
                    product_id=product_id,
                    observed_trade_id=observed_trade_id,
                    heartbeat_trade_id=target_trade_id,
                )
                published = await self.candle_pipeline.process_trades(
                    recovered,
                    received_at=received_at,
                    source_published_at=source_published_at or received_at,
                    source_key=source_key,
                    product_ids=subscribed_products,
                    sweep_rollups=False,
                )
                acceptance_active = self.requirement_loader is None or bool(self._requirements)
                if self.acceptance_tracker is not None and acceptance_active:
                    self.acceptance_tracker.record_trades(recovered)
                await self.handle_published_candles(
                    published,
                    published_at=received_at,
                    provisional=await self._drain_pipeline_provisional_closes(),
                )
                self._source_last_trade_ids[source_key][product_id] = target_trade_id
                gap_targets.pop(product_id, None)
                outcome = "completed"
                logger.info(
                    "Recovered %s Coinbase Exchange trades for %s on shard %s source %s",
                    len(recovered), product_id, source_key[0], source_key[1],
                )
            except Exception as exc:
                outcome = "failed"
                self._failed_source_trade_gaps.add(recovery_key)
                logger.warning(
                    "Coinbase stream heartbeat replay failed for %s on shard %s source %s: %s",
                    product_id, source_key[0], source_key[1], exc,
                )
                await self.candle_pipeline.quarantine_products((product_id,), observed_at=received_at)
            finally:
                self._source_trade_recoveries.discard(recovery_key)
                self._trade_replay_telemetry["in_flight"] = len(self._source_trade_recoveries)
                if outcome is not None:
                    self._trade_replay_telemetry[outcome] += 1
                self.health.record_trade_replay(self._trade_replay_telemetry)
