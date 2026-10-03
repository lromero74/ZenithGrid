"""Consume an external producer's close feed instead of running our own ingest.

Contract (fixed with the Rust producer): Redis Stream ``{namespace}:closes``;
entry fields ``v``="1", ``kind`` in {close, amend}, ``product``, ``timeframe``,
``candle`` (checkpoint encoding), ``gen`` (producer process id) and ``seq``
(per-gen integer from 1, contiguous). Histories for restore live in
``{namespace}:candle-history:{product}:{timeframe}``.

Owner of: restore-then-follow, seq/gen gap handling, feed health and the
fail-closed block. Store mutations stay in ``pipeline_external``.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.market_stream.checkpoint import CheckpointError, _decode_candle
from app.market_stream.models import ClosedCandle, is_valid_product_id
from app.utils.candle_utils import TIMEFRAME_MAP

logger = logging.getLogger(__name__)

SOURCE_ENV = "ZENITH_MARKET_STREAM_SOURCE"
DEFAULT_NAMESPACE = "zenith:market-stream-rs"
DEFAULT_STALE_AFTER_SECONDS = 180.0
FEED_VERSION = "1"
FEED_KINDS = ("close", "amend")
READ_BATCH = 500
READ_BLOCK_MS = 1000
READ_ERROR_BACKOFF_SECONDS = 1.0


@dataclass(frozen=True)
class ExternalSourceConfig:
    namespace: str = DEFAULT_NAMESPACE
    stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS

    @classmethod
    def from_settings(cls, settings: Any) -> "ExternalSourceConfig | None":
        """None unless the source setting is ``external`` (default internal).

        Read through Settings (not os.environ): pydantic loads .env into
        settings only.
        """
        source = getattr(settings, "stream_market_source", "internal")
        if not isinstance(source, str) or source.strip().lower() == "internal":
            return None  # Settings types the field as a Literal; non-strings are test doubles
        source = source.strip().lower()
        if source != "external":
            raise ValueError(f"{SOURCE_ENV} must be 'internal' or 'external'")
        namespace = str(getattr(settings, "stream_external_namespace", DEFAULT_NAMESPACE)).strip()
        stale = float(getattr(settings, "stream_external_stale_seconds", DEFAULT_STALE_AFTER_SECONDS))
        if not namespace or stale <= 0:
            raise ValueError("external stream namespace and stale threshold must be valid")
        return cls(namespace=namespace, stale_after_seconds=stale)

    @property
    def stream_key(self) -> str:
        return f"{self.namespace}:closes"

    @property
    def health_key(self) -> str:
        return f"{self.namespace}:health"


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, (bytes, bytearray)) else str(value)


class ExternalSourceConsumer:
    def __init__(
        self,
        config: ExternalSourceConfig,
        *,
        redis: Any,
        pipeline: Any,
        on_candles: Callable[[tuple[ClosedCandle, ...]], Any],
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        block_ms: int = READ_BLOCK_MS,
    ) -> None:
        self.config = config
        self.redis = redis
        self.pipeline = pipeline
        self.on_candles = on_candles
        self._now = now
        self._sleep = sleep
        self._block_ms = block_ms
        self._last_id = "0-0"
        self._gen: str | None = None
        self._last_seq = 0
        self._started_at = now()
        self._last_applied_at: datetime | None = None
        self._last_candle_close: datetime | None = None
        self._blocked = False
        self._blocked_since: datetime | None = None
        self._producer_fresh: bool | None = None
        self.counts = {
            "applied": 0, "replaced": 0, "duplicates": 0, "ignored": 0, "malformed": 0,
            "gaps": 0, "gen_changes": 0, "re_restores": 0, "restore_failures": 0,
            "read_errors": 0, "blocks": 0,
        }

    @property
    def blocked(self) -> bool:
        return self._blocked

    def _series(self) -> list[tuple[str, str]]:
        return sorted(self.pipeline._requirements)

    async def start(self, products: Iterable[str], *, started_at: datetime) -> int:
        """Record the feed tail BEFORE restoring so nothing between them is lost."""
        tail = await self.redis.xrevrange(self.config.stream_key, count=1)
        self._last_id = _text(tail[0][0]) if tail else "0-0"
        self._started_at = self._now()
        return await self.pipeline.restore(tuple(products), started_at=started_at)

    async def run(self) -> None:
        while True:
            try:
                response = await self.redis.xread(
                    {self.config.stream_key: self._last_id}, count=READ_BATCH, block=self._block_ms,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.counts["read_errors"] += 1
                logger.warning("External stream feed read failed: %s", exc)
                await self._sleep(READ_ERROR_BACKOFF_SECONDS)
                await self.check_stale()
                continue
            for _key, entries in response or ():
                for entry_id, fields in entries:
                    await self.handle_entry(_text(entry_id), fields)
                    self._last_id = _text(entry_id)
            await self.check_stale()

    async def handle_entry(self, entry_id: str, fields: dict[Any, Any]) -> None:
        data = {_text(k): _text(v) for k, v in dict(fields).items()}
        try:
            gen, seq = data["gen"], int(data["seq"])
            if not gen or seq < 1:
                raise ValueError("gen/seq invalid")
        except (KeyError, ValueError):
            self._malformed(entry_id, "gen/seq")
            return
        if self._gen is None:
            self._gen, self._last_seq = gen, seq - 1  # first entry: baseline, no gap
        if gen != self._gen:
            self.counts["gen_changes"] += 1
            logger.warning("External stream producer changed (%s -> %s); re-restoring", self._gen, gen)
            self._gen, self._last_seq = gen, seq - 1
            await self.restore_all()
        elif seq <= self._last_seq:
            self.counts["duplicates"] += 1
            return
        elif seq != self._last_seq + 1:
            self.counts["gaps"] += 1
            logger.warning("External stream seq gap (%s -> %s); re-restoring", self._last_seq, seq)
            await self.restore_all()
        self._last_seq = seq
        candle = self._parse_candle(entry_id, data)
        if candle is None:
            return
        if self._blocked:
            await self.restore_all()  # feed resumed: rebuild every blocked series
        outcome = await self.pipeline.apply_external_candle(candle, recorded_at=self._now())
        if outcome == "duplicate":
            self.counts["duplicates"] += 1
            return
        if outcome == "ignored":
            self.counts["ignored"] += 1
            return
        self.counts[outcome] += 1
        self._last_applied_at = self._now()
        self._last_candle_close = datetime.fromtimestamp(
            candle.start + TIMEFRAME_MAP[candle.timeframe], tz=timezone.utc,
        )
        result = self.on_candles((candle,))
        if asyncio.iscoroutine(result):
            await result

    def _parse_candle(self, entry_id: str, data: dict[str, str]) -> ClosedCandle | None:
        product, timeframe = data.get("product", ""), data.get("timeframe", "")
        if (
            data.get("v") != FEED_VERSION
            or data.get("kind") not in FEED_KINDS
            or not is_valid_product_id(product)
            or timeframe not in TIMEFRAME_MAP
        ):
            self._malformed(entry_id, "fields")
            return None
        try:
            return _decode_candle(product, timeframe, data.get("candle", ""))
        except CheckpointError:
            self._malformed(entry_id, "candle")
            return None

    def _malformed(self, entry_id: str, why: str) -> None:
        self.counts["malformed"] += 1
        logger.warning("External stream entry %s malformed (%s); skipped", entry_id, why)

    async def restore_all(self) -> None:
        """Re-restore every required series from the producer histories."""
        self.counts["re_restores"] += 1
        recorded_at = self._now()
        for product_id, timeframe in self._series():
            if not await self.pipeline.restore_series(product_id, timeframe, recorded_at=recorded_at):
                self.counts["restore_failures"] += 1
                self.pipeline.store.mark_gap(product_id, timeframe)
        self._unblock()

    def _unblock(self) -> None:
        self._blocked, self._blocked_since = False, None

    async def _producer_health_fresh(self, now: datetime) -> bool:
        try:
            raw = await self.redis.get(self.config.health_key)
            if raw is None:
                return False
            doc = json.loads(_text(raw))
            # The Rust producer stamps `updated_at` (RFC3339, nanoseconds; fromisoformat
            # truncates); `checked_at` is accepted for Python-shaped docs. No timestamp
            # means liveness cannot be proven: treat as stale (fail closed).
            stamp = doc.get("updated_at") or doc.get("checked_at")
            if not stamp:
                return False
            age = (now - datetime.fromisoformat(stamp)).total_seconds()
            return age <= self.config.stale_after_seconds
        except Exception:
            return False

    async def check_stale(self) -> None:
        """Fail closed: no applied entry past the threshold AND producer health stale.

        Uses the existing stale-data guard: every required series is marked
        gap, which snapshot_as_of reports as a blocked reason (evaluation is
        suppressed as "snapshot blocked"). Recovery rebuilds from histories.
        """
        now = self._now()
        reference = self._last_applied_at or self._started_at
        if (now - reference).total_seconds() <= self.config.stale_after_seconds:
            return
        self._producer_fresh = await self._producer_health_fresh(now)
        if self._producer_fresh or self._blocked:
            return
        self._blocked, self._blocked_since = True, now
        self.counts["blocks"] += 1
        logger.error("External stream feed stale; blocking evaluation for all series")
        await self.pipeline.mark_products_gap({product for product, _tf in self._series()})

    def telemetry(self, *, now: datetime | None = None) -> dict[str, Any]:
        checked_at = now or self._now()
        lag = (
            None if self._last_candle_close is None
            else round(max(0.0, (checked_at - self._last_candle_close).total_seconds()), 3)
        )
        return {
            "namespace": self.config.namespace,
            "last_id": self._last_id,
            "gen": self._gen,
            "last_seq": self._last_seq,
            "feed_lag_seconds": lag,
            "last_applied_at": self._last_applied_at.isoformat() if self._last_applied_at else None,
            "blocked": self._blocked,
            "blocked_since": self._blocked_since.isoformat() if self._blocked_since else None,
            "producer_health_fresh": self._producer_fresh,
            **self.counts,
        }
