"""Compact Redis checkpoints for the latest closed candle in each public series."""

import json
import re
from decimal import Decimal
from decimal import InvalidOperation
from typing import Any

from app.market_stream.models import ClosedCandle
from app.utils.candle_utils import TIMEFRAME_MAP


_PRODUCT_ID_PATTERN = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)+$")
_CHECKPOINT_PREFIX = "zenith:market-stream:candle"


class CheckpointError(ValueError):
    """A stored checkpoint is malformed or has an unsupported version."""


class CandleCheckpointStore:
    def __init__(self, redis: Any, *, ttl_seconds: int = 86_400) -> None:
        if ttl_seconds <= 0:
            raise ValueError("checkpoint ttl_seconds must be positive")
        self.redis = redis
        self.ttl_seconds = ttl_seconds

    def checkpoint_key(self, product_id: str, timeframe: str) -> str:
        if not _PRODUCT_ID_PATTERN.fullmatch(product_id):
            raise ValueError("checkpoint product_id is invalid")
        if timeframe not in TIMEFRAME_MAP:
            raise ValueError("checkpoint timeframe is unsupported")
        return f"{_CHECKPOINT_PREFIX}:{product_id}:{timeframe}"

    async def save_checkpoint(self, candle: ClosedCandle) -> None:
        interval = TIMEFRAME_MAP.get(candle.timeframe)
        if interval is None:
            raise ValueError("checkpoint timeframe is unsupported")
        if candle.start < 0 or candle.start % interval != 0:
            raise ValueError("checkpoint candle start is not timeframe-aligned")
        payload = {
            "v": 1,
            "s": candle.start,
            "o": str(candle.open),
            "h": str(candle.high),
            "l": str(candle.low),
            "c": str(candle.close),
            "q": str(candle.volume),
            "n": candle.trade_count,
        }
        await self.redis.set(
            self.checkpoint_key(candle.product_id, candle.timeframe),
            json.dumps(payload, separators=(",", ":")),
            ex=max(self.ttl_seconds, (TIMEFRAME_MAP[candle.timeframe] * 2)),
        )

    async def load_checkpoint(self, product_id: str, timeframe: str) -> ClosedCandle | None:
        raw = await self.redis.get(self.checkpoint_key(product_id, timeframe))
        if raw is None:
            return None
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or payload.get("v") != 1 or isinstance(payload.get("v"), bool):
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
            )
        except (InvalidOperation, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise CheckpointError(f"invalid candle checkpoint for {product_id} {timeframe}: {exc}") from exc
