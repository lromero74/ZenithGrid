"""Compact Redis checkpoints for closed candles in each public series.

Two complementary persistence shapes share one encoding:

- A single-candle checkpoint per series (the newest close) for close-boundary
  continuity and builder dedup across restarts.
- A bounded per-series history list so a restart can re-install the warmed
  lookback history instead of re-fetching it through the shared REST budget.
  History entries are merged atomically by candle start and trimmed to the
  series' registered capacity; restore keeps only the longest
  contiguous aligned suffix, so any hole fails closed into ordinary
  restart-gap repair.
"""

import asyncio
import functools
import json
from collections.abc import Iterable, Mapping
from decimal import Decimal
from decimal import InvalidOperation
from typing import Any

from app.market_stream.models import ClosedCandle, contiguous_candle_suffix, is_valid_product_id
from app.utils.candle_utils import TIMEFRAME_MAP


_CHECKPOINT_PREFIX = "zenith:market-stream:candle"
_HISTORY_PREFIX = "zenith:market-stream:candle-history"
_CHECKPOINT_BATCH_SIZE = 250


# Keep the existing list encoding while deduplicating before capacity trimming.
# Every registered series updates its latest checkpoint and history atomically.
# Steady-state writes are incremental: when the stored list is already a clean
# sorted window, the merged result is a surviving stored prefix plus a new tail,
# so only the dropped head is LTRIMmed, corrected positions are LSET, and new
# closes are RPUSHed -- O(changed) writes instead of a full DEL + RPUSH x
# window on every close. Anything else (malformed entries, duplicate or
# unordered starts, backfilled/inserted starts that shift positions) falls back
# to the exact full rewrite, so merge semantics never change.
_SAVE_HISTORY_LUA = """
local capacity = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
local incoming_latest = cjson.decode(ARGV[3])
local prior_raw = redis.call('GET', KEYS[1])
local prior = nil
if prior_raw then
    local ok, decoded = pcall(cjson.decode, prior_raw)
    if ok and type(decoded) == 'table' and type(decoded.s) == 'number' then prior = decoded end
end
local stale = prior and prior.s > incoming_latest.s
local stored = redis.call('LRANGE', KEYS[2], 0, -1)
local by_start = {}
local stored_starts = {}
local positional = true
for i, raw in ipairs(stored) do
    local ok, candle = pcall(cjson.decode, raw)
    local start = ok and type(candle) == 'table' and candle.s or nil
    if type(start) ~= 'number' or by_start[start] ~= nil then
        positional = false
    elseif positional and i > 1 and start <= stored_starts[i - 1] then
        positional = false
    end
    if type(start) == 'number' then by_start[start] = raw end
    stored_starts[i] = type(start) == 'number' and start or false
end
for i = 3, #ARGV do
    local candle = cjson.decode(ARGV[i])
    if not stale or not by_start[candle.s] then by_start[candle.s] = ARGV[i] end
end
if stale then by_start[prior.s] = prior_raw else by_start[incoming_latest.s] = ARGV[3] end
local starts = {}
for start, _ in pairs(by_start) do table.insert(starts, start) end
table.sort(starts)
local total = #starts
local first = math.max(1, total - capacity + 1)
local incremental = positional
local trim = 0
if incremental then
    while trim < #stored and stored_starts[trim + 1] < starts[first] do trim = trim + 1 end
    local j = first
    for i = trim + 1, #stored do
        if j > total or stored_starts[i] ~= starts[j] then incremental = false break end
        j = j + 1
    end
    if incremental and (j - first) ~= (#stored - trim) then incremental = false end
end
if incremental then
    local surviving = #stored - trim
    if trim > 0 then redis.call('LTRIM', KEYS[2], trim, -1) end
    for k = 1, surviving do
        local want = by_start[starts[first + k - 1]]
        if stored[trim + k] ~= want then redis.call('LSET', KEYS[2], k - 1, want) end
    end
    for k = first + surviving, total do redis.call('RPUSH', KEYS[2], by_start[starts[k]]) end
else
    redis.call('DEL', KEYS[2])
    for i = first, total do redis.call('RPUSH', KEYS[2], by_start[starts[i]]) end
end
redis.call('EXPIRE', KEYS[2], ttl)
if not stale then redis.call('SET', KEYS[1], ARGV[3], 'EX', ttl) end
return total
"""


class CheckpointError(ValueError):
    """A stored checkpoint is malformed or has an unsupported version."""


class CheckpointBatchError(RuntimeError):
    """A checkpoint pipeline failed after zero or more prior batches completed."""

    def __init__(self, message: str, *, failed_count: int) -> None:
        super().__init__(message)
        self.failed_count = failed_count


def _encode_candle(candle: ClosedCandle) -> str:
    """Deterministic candle encoding: a pure function of the candle's fields
    AS FORMATTED. The cache below is keyed on the formatted strings, never on
    the candle: value-equal Decimals ("100.50" == "100.5") hash alike, and a
    candle-keyed cache returned whichever formatting was encoded first.
    """
    interval = TIMEFRAME_MAP.get(candle.timeframe)
    if interval is None:
        raise ValueError("checkpoint timeframe is unsupported")
    if candle.start < 0 or candle.start % interval != 0:
        raise ValueError("checkpoint candle start is not timeframe-aligned")
    return _encode_fields(
        candle.start, str(candle.open), str(candle.high), str(candle.low), str(candle.close),
        str(candle.volume), candle.trade_count, candle._synthetic, candle._synthetic_count,
        candle._synthetic_total,
    )


@functools.lru_cache(maxsize=16384)
def _encode_fields(
    start: int, open_: str, high: str, low: str, close: str, volume: str,
    trade_count: int, synthetic: bool, synthetic_count: int, synthetic_total: int,
) -> str:
    """JSON for already-formatted fields; retry-heavy paths re-encode the same
    retained candles on every flush, so repeats are cached."""
    payload = {
        "v": 2,
        "s": start,
        "o": open_,
        "h": high,
        "l": low,
        "c": close,
        "q": volume,
        "n": trade_count,
        "x": synthetic,
        "xn": synthetic_count,
        "xt": synthetic_total,
    }
    return json.dumps(payload, separators=(",", ":"))


def _decode_candle(product_id: str, timeframe: str, raw: Any) -> ClosedCandle:
    try:
        payload = json.loads(raw)
        version = payload.get("v") if isinstance(payload, dict) else None
        if not isinstance(version, int) or isinstance(version, bool) or version not in (1, 2):
            raise ValueError("unsupported checkpoint version")
        start = payload["s"]
        trade_count = payload["n"]
        if not isinstance(start, int) or isinstance(start, bool):
            raise ValueError("checkpoint start must be an integer")
        if start < 0 or start % TIMEFRAME_MAP[timeframe] != 0:
            raise ValueError("checkpoint start is not timeframe-aligned")
        if not isinstance(trade_count, int) or isinstance(trade_count, bool):
            raise ValueError("checkpoint trade count must be an integer")
        for field in ("o", "h", "l", "c", "q"):
            if not isinstance(payload[field], str):
                raise ValueError("checkpoint Decimal fields must be strings")
        synthetic = False
        synthetic_count = 0
        synthetic_total = 0
        if version == 2:
            synthetic = payload["x"]
            synthetic_count = payload["xn"]
            synthetic_total = payload["xt"]
            if not isinstance(synthetic, bool):
                raise ValueError("checkpoint synthetic flag must be boolean")
            if any(
                not isinstance(value, int) or isinstance(value, bool) or value < 0
                for value in (synthetic_count, synthetic_total)
            ):
                raise ValueError("checkpoint synthetic counts must be non-negative integers")
        return ClosedCandle(
            product_id=product_id,
            timeframe=timeframe,
            start=start,
            open=Decimal(payload["o"]),
            high=Decimal(payload["h"]),
            low=Decimal(payload["l"]),
            close=Decimal(payload["c"]),
            volume=Decimal(payload["q"]),
            trade_count=trade_count,
            _synthetic=synthetic,
            _synthetic_count=synthetic_count,
            _synthetic_total=synthetic_total,
        )
    except (InvalidOperation, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise CheckpointError(f"invalid candle checkpoint for {product_id} {timeframe}: {exc}") from exc


class CandleCheckpointStore:
    def __init__(self, redis: Any, *, ttl_seconds: int = 86_400) -> None:
        if ttl_seconds <= 0:
            raise ValueError("checkpoint ttl_seconds must be positive")
        self.redis = redis
        self.ttl_seconds = ttl_seconds
        self._history_capacities: dict[tuple[str, str], int] = {}

    def checkpoint_key(self, product_id: str, timeframe: str) -> str:
        if not is_valid_product_id(product_id):
            raise ValueError("checkpoint product_id is invalid")
        if timeframe not in TIMEFRAME_MAP:
            raise ValueError("checkpoint timeframe is unsupported")
        return f"{_CHECKPOINT_PREFIX}:{product_id}:{timeframe}"

    def history_key(self, product_id: str, timeframe: str) -> str:
        if not is_valid_product_id(product_id):
            raise ValueError("checkpoint product_id is invalid")
        if timeframe not in TIMEFRAME_MAP:
            raise ValueError("checkpoint timeframe is unsupported")
        return f"{_HISTORY_PREFIX}:{product_id}:{timeframe}"

    def set_history_capacities(self, capacities: Mapping[tuple[str, str], int]) -> None:
        validated: dict[tuple[str, str], int] = {}
        for (product_id, timeframe), capacity in capacities.items():
            if not is_valid_product_id(product_id) or timeframe not in TIMEFRAME_MAP:
                raise ValueError("history capacity requires a valid product and supported timeframe")
            if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity <= 0:
                raise ValueError("history capacity must be a positive integer")
            validated[(product_id, timeframe)] = capacity
        self._history_capacities = validated

    def history_capacities(self) -> dict[tuple[str, str], int]:
        return dict(self._history_capacities)

    async def save_checkpoint(self, candle: ClosedCandle) -> None:
        await self.save_checkpoints((candle,))

    async def save_checkpoints(
        self,
        candles: Iterable[ClosedCandle],
        *,
        timeout_seconds: float | None = None,
        histories: Mapping[tuple[str, str], tuple[ClosedCandle, ...]] | None = None,
    ) -> None:
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ValueError("checkpoint timeout_seconds must be positive")
        deadline = (
            asyncio.get_running_loop().time() + timeout_seconds
            if timeout_seconds is not None
            else None
        )
        encoded = []
        histories = histories or {}
        for candle in candles:
            interval = TIMEFRAME_MAP.get(candle.timeframe)
            if interval is None:
                raise ValueError("checkpoint timeframe is unsupported")
            payload = _encode_candle(candle)
            series = (candle.product_id, candle.timeframe)
            capacity = self._history_capacities.get(series)
            history = tuple(histories.get(series, ()))
            if history and (capacity is None or len(history) > capacity):
                raise ValueError("checkpoint history exceeds registered capacity")
            if any((item.product_id, item.timeframe) != series or item.start > candle.start for item in history):
                raise ValueError("checkpoint history does not match its latest candle")
            encoded_history = tuple(_encode_candle(item) for item in history)
            encoded.append((
                self.checkpoint_key(candle.product_id, candle.timeframe),
                payload,
                max(self.ttl_seconds, interval * 2),
                self._history_capacities.get(series),
                self.history_key(candle.product_id, candle.timeframe)
                if series in self._history_capacities
                else None,
                encoded_history,
            ))

        for offset in range(0, len(encoded), _CHECKPOINT_BATCH_SIZE):
            pipeline = self.redis.pipeline(transaction=False)
            for key, payload, ttl, capacity, history_key, history in encoded[offset:offset + _CHECKPOINT_BATCH_SIZE]:
                if history_key is None:
                    pipeline.set(key, payload, ex=ttl)
                else:
                    pipeline.eval(_SAVE_HISTORY_LUA, 2, key, history_key, capacity, ttl, payload, *history)
            try:
                remaining = deadline - asyncio.get_running_loop().time() if deadline is not None else None
                if remaining is not None and remaining <= 0:
                    raise TimeoutError("checkpoint batch deadline expired")
                operation = pipeline.execute()
                if remaining is None:
                    await operation
                else:
                    await asyncio.wait_for(operation, timeout=remaining)
            except Exception as exc:
                failed_count = len(encoded) - offset
                raise CheckpointBatchError(
                    f"checkpoint pipeline failed with {failed_count} candles remaining",
                    failed_count=failed_count,
                ) from exc

    async def load_checkpoint(self, product_id: str, timeframe: str) -> ClosedCandle | None:
        raw = await self.redis.get(self.checkpoint_key(product_id, timeframe))
        if raw is None:
            return None
        return _decode_candle(product_id, timeframe, raw)

    async def load_history(
        self,
        product_id: str,
        timeframe: str,
        *,
        capacity: int,
    ) -> tuple[ClosedCandle, ...]:
        """Load the persisted history list, fail-closed to the trustworthy part.

        Any malformed entry discards the whole list. Duplicate starts keep the
        last occurrence (a retried or replaced write is authoritative). Only the
        longest contiguous timeframe-aligned suffix is returned, capped to the
        newest ``capacity`` entries — holes upstream of the suffix fail closed
        into ordinary restart-gap repair rather than being papered over.
        """
        if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity <= 0:
            raise ValueError("history capacity must be a positive integer")
        entries = await self.redis.lrange(self.history_key(product_id, timeframe), 0, -1)
        if not entries:
            return ()
        try:
            decoded = [_decode_candle(product_id, timeframe, raw) for raw in entries]
        except CheckpointError:
            return ()
        by_start: dict[int, ClosedCandle] = {}
        for candle in decoded:
            by_start[candle.start] = candle
        ordered = [by_start[start] for start in sorted(by_start)]
        return contiguous_candle_suffix(ordered[-capacity:])
