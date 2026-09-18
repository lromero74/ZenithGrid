"""Account-scoped idempotency claims for stream-owned trade decisions."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any
from uuid import UUID, uuid5

from app.market_stream.models import is_valid_product_id
from app.utils.candle_utils import TIMEFRAME_MAP


EXECUTION_DECISION_PREFIX = "zenith:market-stream:execution"
DEFAULT_EXECUTION_DECISION_TTL_SECONDS = 48 * 60 * 60
EXECUTION_PHASES = frozenset({"base_order", "safety_order", "take_profit"})
STABLE_ORDER_IDENTITY_NAMESPACE = UUID("b960c019-d197-4c8a-a18d-7d9452c6bf40")


_CLAIM_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then
    local state = {
        account_id = tonumber(ARGV[3]),
        bot_id = tonumber(ARGV[4]),
        category_user_id = tonumber(ARGV[5]),
        product_id = ARGV[6],
        timeframe = ARGV[7],
        candle_start = tonumber(ARGV[8]),
        phase = ARGV[9],
        token = ARGV[1],
        status = 'claimed'
    }
    redis.call('SET', KEYS[1], cjson.encode(state), 'EX', tonumber(ARGV[2]))
    return 1
end
local ok, state = pcall(cjson.decode, raw)
if not ok or type(state) ~= 'table'
    or state.account_id ~= tonumber(ARGV[3])
    or state.bot_id ~= tonumber(ARGV[4])
    or state.category_user_id ~= tonumber(ARGV[5])
    or state.product_id ~= ARGV[6]
    or state.timeframe ~= ARGV[7]
    or state.candle_start ~= tonumber(ARGV[8])
    or state.phase ~= ARGV[9]
    or type(state.token) ~= 'string'
    or (state.status ~= 'claimed' and state.status ~= 'completed') then
    return -1
end
if state.status == 'completed' then
    return 3
end
if state.token ~= ARGV[1] then
    return 0
end
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
return 2
"""


_COMPLETE_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then
    return 0
end
local ok, state = pcall(cjson.decode, raw)
if not ok or type(state) ~= 'table'
    or state.account_id ~= tonumber(ARGV[3])
    or state.bot_id ~= tonumber(ARGV[4])
    or state.category_user_id ~= tonumber(ARGV[5])
    or state.product_id ~= ARGV[6]
    or state.timeframe ~= ARGV[7]
    or state.candle_start ~= tonumber(ARGV[8])
    or state.phase ~= ARGV[9]
    or type(state.token) ~= 'string'
    or (state.status ~= 'claimed' and state.status ~= 'completed') then
    return -1
end
if state.token ~= ARGV[1] then
    return 3
end
if state.status == 'completed' then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
    return 2
end
state.status = 'completed'
redis.call('SET', KEYS[1], cjson.encode(state), 'EX', tonumber(ARGV[2]))
return 1
"""


class ExecutionClaimOutcome(str, Enum):
    CLAIMED = "claimed"
    RESUMED = "resumed"
    BUSY = "busy"
    COMPLETED = "completed"


class ExecutionCompleteOutcome(str, Enum):
    COMPLETED = "completed"
    ALREADY_COMPLETED = "already_completed"
    MISSING = "missing"
    BUSY = "busy"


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

    @property
    def stable_order_identity(self) -> str:
        canonical = (
            f"zenithgrid-order-v1|account={self.account_id}|bot={self.bot_id}|"
            f"category_user={self.category_user_id}|product={self.product_id}|"
            f"timeframe={self.timeframe}|start={self.candle_start}|phase={self.phase}"
        )
        return str(uuid5(STABLE_ORDER_IDENTITY_NAMESPACE, canonical))


def execution_decision_from_candles(
    *,
    account_id: int,
    bot_id: int,
    category_user_id: int,
    product_id: str,
    candles_by_timeframe: Mapping[str, Sequence[Any]],
    as_of_timestamp: int,
    phase: str = "base_order",
    allow_trailing_open: bool = False,
) -> ExecutionDecision:
    """Build the exact entry identity from the fastest analyzed closed candle."""
    if not isinstance(candles_by_timeframe, Mapping):
        raise ValueError("execution decision candle series are invalid")
    if (
        not isinstance(as_of_timestamp, int)
        or isinstance(as_of_timestamp, bool)
        or as_of_timestamp < 0
    ):
        raise ValueError("execution decision as-of timestamp is invalid")
    if not isinstance(allow_trailing_open, bool):
        raise ValueError("execution decision trailing-open policy is invalid")
    timeframes = tuple(
        timeframe
        for timeframe, candles in candles_by_timeframe.items()
        if timeframe in TIMEFRAME_MAP
        and isinstance(candles, Sequence)
        and not isinstance(candles, (str, bytes))
        and candles
    )
    if not timeframes:
        raise ValueError("execution decision has no supported candle series")
    timeframe = min(timeframes, key=TIMEFRAME_MAP.__getitem__)
    candles = candles_by_timeframe[timeframe]
    candidates = reversed(candles) if allow_trailing_open else (candles[-1],)
    for candidate in candidates:
        raw_start = (
            candidate.get("start")
            if isinstance(candidate, Mapping)
            else getattr(candidate, "start", None)
        )
        if isinstance(raw_start, bool):
            raise ValueError("execution decision latest candle start is invalid")
        try:
            candle_start = int(raw_start)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("execution decision latest candle start is invalid") from exc
        if isinstance(raw_start, float) and raw_start != candle_start:
            raise ValueError("execution decision latest candle start is invalid")
        decision = ExecutionDecision(
            account_id=account_id,
            bot_id=bot_id,
            category_user_id=category_user_id,
            product_id=product_id,
            timeframe=timeframe,
            candle_start=candle_start,
            phase=phase,
        )
        if candle_start + TIMEFRAME_MAP[timeframe] <= as_of_timestamp:
            return decision
        if not allow_trailing_open:
            raise ValueError("execution decision latest candle is not closed")
    raise ValueError("execution decision has no closed candle")


class ExecutionDecisionFence:
    def __init__(
        self,
        redis: Any,
        *,
        ttl_seconds: int = DEFAULT_EXECUTION_DECISION_TTL_SECONDS,
    ) -> None:
        if not callable(getattr(redis, "eval", None)):
            raise ValueError("execution decision Redis client is invalid")
        if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
            raise ValueError("execution decision TTL must be a positive integer")
        self.redis = redis
        self.ttl_seconds = ttl_seconds

    async def claim(self, decision: ExecutionDecision, *, token: str) -> ExecutionClaimOutcome:
        """Claim or resume one decision without confusing an ambiguous retry for contention."""
        args = self._validated_args(decision, token)
        result = await self.redis.eval(_CLAIM_SCRIPT, 1, decision.redis_key, *args)
        outcomes = {
            0: ExecutionClaimOutcome.BUSY,
            1: ExecutionClaimOutcome.CLAIMED,
            2: ExecutionClaimOutcome.RESUMED,
            3: ExecutionClaimOutcome.COMPLETED,
        }
        if result not in outcomes:
            raise RuntimeError("execution decision claim state is malformed")
        return outcomes[result]

    async def complete(self, decision: ExecutionDecision, *, token: str) -> ExecutionCompleteOutcome:
        """Mark a claimed decision completed, idempotently for the same stable token."""
        args = self._validated_args(decision, token)
        result = await self.redis.eval(_COMPLETE_SCRIPT, 1, decision.redis_key, *args)
        outcomes = {
            0: ExecutionCompleteOutcome.MISSING,
            1: ExecutionCompleteOutcome.COMPLETED,
            2: ExecutionCompleteOutcome.ALREADY_COMPLETED,
            3: ExecutionCompleteOutcome.BUSY,
        }
        if result not in outcomes:
            raise RuntimeError("execution decision completion state is malformed")
        return outcomes[result]

    def _validated_args(self, decision: ExecutionDecision, token: str) -> tuple[Any, ...]:
        if not isinstance(decision, ExecutionDecision):
            raise ValueError("execution decision is invalid")
        if not isinstance(token, str) or not token or len(token) > 128:
            raise ValueError("execution decision token is invalid")
        return (
            token,
            self.ttl_seconds,
            decision.account_id,
            decision.bot_id,
            decision.category_user_id,
            decision.product_id,
            decision.timeframe,
            decision.candle_start,
            decision.phase,
        )
