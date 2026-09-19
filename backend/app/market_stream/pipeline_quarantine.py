"""Bucket-quarantine bookkeeping for the streaming candle pipeline."""

from collections.abc import Iterable
from datetime import datetime

from app.market_stream.candle_builder import ONE_MINUTE_SECONDS
from app.utils.candle_utils import TIMEFRAME_MAP


class StreamQuarantineMixin:
    """Track quarantined candle buckets without coupling that lifecycle to candle assembly."""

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
