"""Account-scoped idempotency claims for stream-owned trade decisions."""

from dataclasses import dataclass
from typing import Any

from app.market_stream.models import is_valid_product_id
from app.utils.candle_utils import TIMEFRAME_MAP


EXECUTION_DECISION_PREFIX = "zenith:market-stream:execution"
DEFAULT_EXECUTION_DECISION_TTL_SECONDS = 48 * 60 * 60
EXECUTION_PHASES = frozenset({"base_order", "safety_order", "take_profit"})


@dataclass(frozen=True)
class ExecutionDecision:
    account_id: int
    bot_id: int
    category_user_id: int
    product_id: str
    timeframe: str
    candle_start: int
    phase: str

    def __post_init__(self) -> None:
        scoped_ids = (self.account_id, self.bot_id, self.category_user_id)
        if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in scoped_ids):
            raise ValueError("execution decision scope ids must be positive integers")
        if not is_valid_product_id(self.product_id):
            raise ValueError("execution decision product is invalid")
        if self.timeframe not in TIMEFRAME_MAP:
            raise ValueError("execution decision timeframe is invalid")
        if (
            not isinstance(self.candle_start, int)
            or isinstance(self.candle_start, bool)
            or self.candle_start < 0
            or self.candle_start % TIMEFRAME_MAP[self.timeframe]
        ):
            raise ValueError("execution decision candle start is invalid")
        if self.phase not in EXECUTION_PHASES:
            raise ValueError("execution decision phase is invalid")

    @property
    def redis_key(self) -> str:
        return (
            f"{EXECUTION_DECISION_PREFIX}:{{account:{self.account_id}}}:"
            f"user:{self.category_user_id}:bot:{self.bot_id}:product:{self.product_id}:"
            f"timeframe:{self.timeframe}:start:{self.candle_start}:phase:{self.phase}"
        )


class ExecutionDecisionFence:
    def __init__(
        self,
        redis: Any,
        *,
        ttl_seconds: int = DEFAULT_EXECUTION_DECISION_TTL_SECONDS,
    ) -> None:
        if not callable(getattr(redis, "set", None)):
            raise ValueError("execution decision Redis client is invalid")
        if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
            raise ValueError("execution decision TTL must be a positive integer")
        self.redis = redis
        self.ttl_seconds = ttl_seconds

    async def claim(self, decision: ExecutionDecision, *, token: str) -> bool:
        if not isinstance(decision, ExecutionDecision):
            raise ValueError("execution decision is invalid")
        if not isinstance(token, str) or not token or len(token) > 128:
            raise ValueError("execution decision token is invalid")
        claimed = await self.redis.set(
            decision.redis_key,
            token,
            nx=True,
            ex=self.ttl_seconds,
        )
        return claimed is True
