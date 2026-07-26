"""Strictly bounded Redis state for account-scoped shadow evaluations."""

import json
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from app.market_stream.models import is_valid_product_id
from app.utils.candle_utils import TIMEFRAME_MAP


SHADOW_STATE_PREFIX = "zenith:market-stream:shadow"
DEFAULT_PENDING_LEASE_SECONDS = 30
DEFAULT_RESULT_TTL_SECONDS = 48 * 60 * 60
DEFAULT_ROUTE_RETENTION_SECONDS = 2 * max(TIMEFRAME_MAP.values())
DEFAULT_MAX_ROUTES = 5_000
MAX_INDICATOR_STATE_BYTES = 4_096
MAX_SHADOW_RESULT_REASON_LENGTH = 500
_COMPARISON_FINGERPRINT_KEYS = {"input", "config", "prior", "position", "decision"}


_CLAIM_SCRIPT = """
local redis_time = redis.call('TIME')
local now_ms = (tonumber(redis_time[1]) * 1000) + math.floor(tonumber(redis_time[2]) / 1000)
local expired = redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', now_ms, 'LIMIT', 0, 1000)
if #expired > 0 then
    redis.call('HDEL', KEYS[1], unpack(expired))
    redis.call('ZREM', KEYS[2], unpack(expired))
end

local raw = redis.call('HGET', KEYS[1], ARGV[1])
local state = {}
if raw then
    local ok, decoded = pcall(cjson.decode, raw)
    if not ok or type(decoded) ~= 'table' then
        return -2
    end
    state = decoded
end

local result_empty = state.result_payload == nil and state.result_expires_ms == nil
local result_full = type(state.result_payload) == 'string' and type(state.result_expires_ms) == 'number'
local indicator_valid = state.indicator_payload == nil or type(state.indicator_payload) == 'string'
local pending_empty = state.pending_start == nil and state.pending_token == nil and state.pending_deadline_ms == nil
local pending_full = type(state.pending_start) == 'number'
    and type(state.pending_token) == 'string'
    and type(state.pending_deadline_ms) == 'number'
if (state.watermark_start ~= nil and type(state.watermark_start) ~= 'number')
    or (state.route_expires_ms ~= nil and type(state.route_expires_ms) ~= 'number')
    or (not result_empty and not result_full)
    or not indicator_valid
    or (not pending_empty and not pending_full) then
    return -2
end

local candle_start = tonumber(ARGV[2])
if state.result_expires_ms and state.result_expires_ms <= now_ms then
    state.result_payload = nil
    state.result_expires_ms = nil
end
if state.watermark_start and state.watermark_start >= candle_start then
    return 0
end
if state.pending_deadline_ms and state.pending_deadline_ms <= now_ms then
    state.pending_start = nil
    state.pending_token = nil
    state.pending_deadline_ms = nil
end
if state.pending_start then
    if state.pending_start == candle_start and state.pending_token == ARGV[3] then
        state.pending_deadline_ms = now_ms + tonumber(ARGV[4])
        local expires_ms = state.pending_deadline_ms
        if state.route_expires_ms and state.route_expires_ms > expires_ms then
            expires_ms = state.route_expires_ms
        end
        redis.call('HSET', KEYS[1], ARGV[1], cjson.encode(state))
        redis.call('ZADD', KEYS[2], expires_ms, ARGV[1])
        local latest = redis.call('ZREVRANGE', KEYS[2], 0, 0, 'WITHSCORES')
        expires_ms = tonumber(latest[2])
        redis.call('PEXPIREAT', KEYS[1], expires_ms)
        redis.call('PEXPIREAT', KEYS[2], expires_ms)
        return 2
    end
    return {3, math.max(1, state.pending_deadline_ms - now_ms)}
end
if not raw and redis.call('HLEN', KEYS[1]) >= tonumber(ARGV[5]) then
    return -1
end

state.pending_start = candle_start
state.pending_token = ARGV[3]
state.pending_deadline_ms = now_ms + tonumber(ARGV[4])
local expires_ms = state.pending_deadline_ms
if state.route_expires_ms and state.route_expires_ms > expires_ms then
    expires_ms = state.route_expires_ms
end
redis.call('HSET', KEYS[1], ARGV[1], cjson.encode(state))
redis.call('ZADD', KEYS[2], expires_ms, ARGV[1])
local latest = redis.call('ZREVRANGE', KEYS[2], 0, 0, 'WITHSCORES')
expires_ms = tonumber(latest[2])
redis.call('PEXPIREAT', KEYS[1], expires_ms)
redis.call('PEXPIREAT', KEYS[2], expires_ms)
return 1
"""


_COMMIT_SCRIPT = """
local raw = redis.call('HGET', KEYS[1], ARGV[1])
if not raw then
    return 0
end
local ok, state = pcall(cjson.decode, raw)
if not ok or type(state) ~= 'table' then
    return -1
end
local pending_empty = state.pending_start == nil and state.pending_token == nil and state.pending_deadline_ms == nil
local pending_full = type(state.pending_start) == 'number'
    and type(state.pending_token) == 'string'
    and type(state.pending_deadline_ms) == 'number'
local result_empty = state.result_payload == nil and state.result_expires_ms == nil
local result_full = type(state.result_payload) == 'string' and type(state.result_expires_ms) == 'number'
local indicator_valid = state.indicator_payload == nil or type(state.indicator_payload) == 'string'
if (not pending_empty and not pending_full)
    or (state.watermark_start ~= nil and type(state.watermark_start) ~= 'number')
    or (state.route_expires_ms ~= nil and type(state.route_expires_ms) ~= 'number')
    or (not result_empty and not result_full) then
    return -1
end
if not indicator_valid then
    return -1
end
if pending_empty then
    return 0
end
local redis_time = redis.call('TIME')
local now_ms = (tonumber(redis_time[1]) * 1000) + math.floor(tonumber(redis_time[2]) / 1000)
if state.pending_token ~= ARGV[2]
    or state.pending_start ~= tonumber(ARGV[3])
    or state.pending_deadline_ms <= now_ms then
    return 0
end
state.watermark_start = tonumber(ARGV[3])
local result_ok, result = pcall(cjson.decode, ARGV[4])
if not result_ok or type(result) ~= 'table' then
    return -1
end
if result.indicators ~= nil then
    state.indicator_payload = cjson.encode({
        account_id = result.account_id,
        bot_id = result.bot_id,
        category_user_id = result.category_user_id,
        product_id = result.product_id,
        timeframe = result.timeframe,
        indicators = result.indicators,
    })
    result.indicators = nil
end
state.result_payload = cjson.encode(result)
state.result_expires_ms = now_ms + tonumber(ARGV[5])
state.route_expires_ms = now_ms + tonumber(ARGV[6])
state.pending_start = nil
state.pending_token = nil
state.pending_deadline_ms = nil
redis.call('HSET', KEYS[1], ARGV[1], cjson.encode(state))
redis.call('ZADD', KEYS[2], state.route_expires_ms, ARGV[1])
local latest = redis.call('ZREVRANGE', KEYS[2], 0, 0, 'WITHSCORES')
local expires_ms = tonumber(latest[2])
redis.call('PEXPIREAT', KEYS[1], expires_ms)
redis.call('PEXPIREAT', KEYS[2], expires_ms)
return 1
"""


_RELEASE_SCRIPT = """
local raw = redis.call('HGET', KEYS[1], ARGV[1])
if not raw then
    return 0
end
local ok, state = pcall(cjson.decode, raw)
if not ok or type(state) ~= 'table' then
    return -1
end
local pending_empty = state.pending_start == nil and state.pending_token == nil and state.pending_deadline_ms == nil
local pending_full = type(state.pending_start) == 'number'
    and type(state.pending_token) == 'string'
    and type(state.pending_deadline_ms) == 'number'
local result_empty = state.result_payload == nil and state.result_expires_ms == nil
local result_full = type(state.result_payload) == 'string' and type(state.result_expires_ms) == 'number'
local indicator_valid = state.indicator_payload == nil or type(state.indicator_payload) == 'string'
if (not pending_empty and not pending_full)
    or (state.watermark_start ~= nil and type(state.watermark_start) ~= 'number')
    or (state.route_expires_ms ~= nil and type(state.route_expires_ms) ~= 'number')
    or (not result_empty and not result_full) then
    return -1
end
if not indicator_valid then
    return -1
end
if pending_empty then
    return 0
end
if state.pending_token ~= ARGV[2] then
    return 0
end
state.pending_start = nil
state.pending_token = nil
state.pending_deadline_ms = nil
local redis_time = redis.call('TIME')
local now_ms = (tonumber(redis_time[1]) * 1000) + math.floor(tonumber(redis_time[2]) / 1000)
if state.watermark_start and state.route_expires_ms and state.route_expires_ms > now_ms then
    redis.call('HSET', KEYS[1], ARGV[1], cjson.encode(state))
    redis.call('ZADD', KEYS[2], state.route_expires_ms, ARGV[1])
else
    redis.call('HDEL', KEYS[1], ARGV[1])
    redis.call('ZREM', KEYS[2], ARGV[1])
end
local latest = redis.call('ZREVRANGE', KEYS[2], 0, 0, 'WITHSCORES')
if #latest == 0 then
    redis.call('DEL', KEYS[1], KEYS[2])
else
    local expires_ms = tonumber(latest[2])
    redis.call('PEXPIREAT', KEYS[1], expires_ms)
    redis.call('PEXPIREAT', KEYS[2], expires_ms)
end
return 1
"""


_LOAD_RESULT_SCRIPT = """
local raw = redis.call('HGET', KEYS[1], ARGV[1])
if not raw then return nil end
local ok, state = pcall(cjson.decode, raw)
if not ok or type(state) ~= 'table' then return {-1} end
if state.watermark_start ~= tonumber(ARGV[2]) then return nil end
local result_empty = state.result_payload == nil and state.result_expires_ms == nil
local result_full = type(state.result_payload) == 'string' and type(state.result_expires_ms) == 'number'
if not result_empty and not result_full then return {-1} end
if result_empty then return nil end
local redis_time = redis.call('TIME')
local now_ms = (tonumber(redis_time[1]) * 1000) + math.floor(tonumber(redis_time[2]) / 1000)
if state.result_expires_ms <= now_ms then
    state.result_payload = nil
    state.result_expires_ms = nil
    redis.call('HSET', KEYS[1], ARGV[1], cjson.encode(state))
    return nil
end
return state.result_payload
"""


class ShadowStateCapacityError(RuntimeError):
    """The bounded route state cannot safely accept another route."""


class ShadowStatePendingError(RuntimeError):
    """Another live fencing token temporarily owns this route."""

    def __init__(self, retry_after_seconds: float) -> None:
        if not isinstance(retry_after_seconds, (int, float)) or isinstance(retry_after_seconds, bool):
            raise ValueError("shadow pending retry delay must be numeric")
        if not math.isfinite(retry_after_seconds):
            raise ValueError("shadow pending retry delay must be finite")
        if retry_after_seconds <= 0:
            raise ValueError("shadow pending retry delay must be positive")
        self.retry_after_seconds = float(retry_after_seconds)
        super().__init__(f"shadow route is pending for {self.retry_after_seconds:.3f}s")


def _validate_indicator_state(indicators: dict[str, Any] | None) -> dict[str, Any] | None:
    if indicators is None:
        return None
    if not isinstance(indicators, dict) or any(not isinstance(key, str) or not key for key in indicators):
        raise ValueError("shadow indicator state must be a string-keyed object")
    try:
        encoded = json.dumps(indicators, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("shadow indicator state must be finite JSON") from exc
    if len(encoded.encode("utf-8")) > MAX_INDICATOR_STATE_BYTES:
        raise ValueError("shadow indicator state exceeds its memory bound")
    return json.loads(encoded)


@dataclass(frozen=True)
class ShadowRoute:
    account_id: int
    bot_id: int
    category_user_id: int
    product_id: str
    timeframe: str

    def __post_init__(self) -> None:
        identities = (self.account_id, self.bot_id, self.category_user_id)
        if any(not isinstance(value, int) or isinstance(value, bool) for value in identities):
            raise ValueError("shadow route account and bot identities must be integers")
        if self.account_id <= 0 or self.bot_id <= 0 or self.category_user_id <= 0:
            raise ValueError("shadow route requires positive account, bot, and category-user identities")
        if not is_valid_product_id(self.product_id):
            raise ValueError("shadow route product is invalid")
        if self.timeframe not in TIMEFRAME_MAP:
            raise ValueError("shadow route timeframe is invalid")

    @property
    def route_field(self) -> str:
        return (
            f"bot:{self.bot_id}:user:{self.category_user_id}:"
            f"product:{self.product_id}:timeframe:{self.timeframe}"
        )


@dataclass(frozen=True)
class ShadowClaim:
    route: ShadowRoute
    candle_start: int
    token: str

    def __post_init__(self) -> None:
        if not isinstance(self.route, ShadowRoute):
            raise ValueError("shadow claim route is invalid")
        if not isinstance(self.candle_start, int) or isinstance(self.candle_start, bool):
            raise ValueError("shadow claim candle start must be an integer")
        if self.candle_start < 0 or self.candle_start % TIMEFRAME_MAP[self.route.timeframe]:
            raise ValueError("shadow claim candle start must be non-negative and aligned")
        if not isinstance(self.token, str) or not self.token or len(self.token) > 128:
            raise ValueError("shadow claim token is invalid")


@dataclass(frozen=True)
class ShadowEvaluationResult:
    route: ShadowRoute
    candle_start: int
    status: str
    action: str
    reason: str
    evaluated_at: datetime
    indicators: dict[str, Any] | None = None
    strategy_signals: tuple[str, ...] = ()
    comparison_fingerprints: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.candle_start, int) or isinstance(self.candle_start, bool):
            raise ValueError("shadow result candle start must be an integer")
        if self.candle_start < 0 or self.candle_start % TIMEFRAME_MAP[self.route.timeframe]:
            raise ValueError("shadow result candle start must be non-negative and aligned")
        if self.status not in {"evaluated", "suppressed", "error"}:
            raise ValueError("shadow result status is invalid")
        if self.action not in {"buy", "sell", "hold", "skip"}:
            raise ValueError("shadow result action is invalid")
        if (
            not isinstance(self.reason, str)
            or not self.reason
            or len(self.reason) > MAX_SHADOW_RESULT_REASON_LENGTH
        ):
            raise ValueError("shadow result reason is invalid")
        if self.evaluated_at.tzinfo is None or self.evaluated_at.utcoffset() is None:
            raise ValueError("shadow result timestamp must be timezone-aware")
        object.__setattr__(self, "indicators", _validate_indicator_state(self.indicators))
        allowed_signals = {"base_order", "safety_order", "take_profit"}
        if (
            not isinstance(self.strategy_signals, tuple)
            or len(set(self.strategy_signals)) != len(self.strategy_signals)
            or any(signal not in allowed_signals for signal in self.strategy_signals)
        ):
            raise ValueError("shadow strategy signals are invalid")
        if self.comparison_fingerprints is not None:
            fingerprints = self.comparison_fingerprints
            if (
                self.status != "evaluated"
                or not isinstance(fingerprints, dict)
                or set(fingerprints) != _COMPARISON_FINGERPRINT_KEYS
                or any(
                    not isinstance(value, str)
                    or len(value) != 64
                    or any(character not in "0123456789abcdef" for character in value)
                    for value in fingerprints.values()
                )
            ):
                raise ValueError("shadow comparison fingerprint state is invalid")
            object.__setattr__(self, "comparison_fingerprints", dict(fingerprints))

    def payload(self) -> str:
        payload = {
            "account_id": self.route.account_id,
            "bot_id": self.route.bot_id,
            "category_user_id": self.route.category_user_id,
            "product_id": self.route.product_id,
            "timeframe": self.route.timeframe,
            "candle_start": self.candle_start,
            "status": self.status,
            "action": self.action,
            "reason": self.reason,
            "evaluated_at": self.evaluated_at.isoformat(),
        }
        if self.indicators is not None:
            payload["indicators"] = self.indicators
        if self.strategy_signals:
            payload["strategy_signals"] = self.strategy_signals
        if self.comparison_fingerprints is not None:
            payload["comparison_fingerprints"] = self.comparison_fingerprints
        return json.dumps(payload, separators=(",", ":"), allow_nan=False)


class ShadowStateStore:
    def __init__(
        self,
        redis: Any,
        *,
        pending_lease_seconds: int = DEFAULT_PENDING_LEASE_SECONDS,
        result_ttl_seconds: int = DEFAULT_RESULT_TTL_SECONDS,
        route_retention_seconds: int = DEFAULT_ROUTE_RETENTION_SECONDS,
        max_routes: int = DEFAULT_MAX_ROUTES,
    ) -> None:
        limits = (pending_lease_seconds, result_ttl_seconds, route_retention_seconds, max_routes)
        if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in limits):
            raise ValueError("shadow state limits must be positive integers")
        self.redis = redis
        self.pending_lease_ms = pending_lease_seconds * 1000
        self.result_ttl_ms = result_ttl_seconds * 1000
        self.route_retention_ms = route_retention_seconds * 1000
        self.max_routes = max_routes

    async def claim_route(
        self,
        route: ShadowRoute,
        candle_start: int,
        *,
        token: str | None = None,
    ) -> ShadowClaim | None:
        if not isinstance(candle_start, int) or isinstance(candle_start, bool):
            raise ValueError("shadow claim candle start must be an integer")
        if candle_start < 0 or candle_start % TIMEFRAME_MAP[route.timeframe]:
            raise ValueError("shadow claim candle start must be non-negative and aligned")
        checked_token = str(uuid4()) if token is None else token
        ShadowClaim(route=route, candle_start=candle_start, token=checked_token)
        state_key, expiry_key = shadow_state_keys(route.account_id)
        claimed = await self.redis.eval(
            _CLAIM_SCRIPT,
            2,
            state_key,
            expiry_key,
            route.route_field,
            candle_start,
            checked_token,
            self.pending_lease_ms,
            self.max_routes,
        )
        if claimed == -2:
            raise ValueError("stored shadow route state is malformed")
        if claimed == -1:
            raise ShadowStateCapacityError("shadow route state reached its configured capacity")
        if isinstance(claimed, (list, tuple)) and len(claimed) == 2 and claimed[0] == 3:
            if not isinstance(claimed[1], (int, float)) or isinstance(claimed[1], bool):
                raise ValueError("shadow claim response is malformed")
            raise ShadowStatePendingError(max(1, claimed[1]) / 1000)
        if not isinstance(claimed, int) or isinstance(claimed, bool):
            raise ValueError("shadow claim response is malformed")
        if claimed not in {1, 2}:
            return None
        return ShadowClaim(route=route, candle_start=candle_start, token=checked_token)

    async def commit_result(
        self,
        claim: ShadowClaim,
        result: ShadowEvaluationResult,
    ) -> bool:
        if claim.route != result.route or claim.candle_start != result.candle_start:
            raise ValueError("shadow result does not match its claim scope")
        state_key, expiry_key = shadow_state_keys(claim.route.account_id)
        committed = await self.redis.eval(
            _COMMIT_SCRIPT,
            2,
            state_key,
            expiry_key,
            claim.route.route_field,
            claim.token,
            claim.candle_start,
            result.payload(),
            self.result_ttl_ms,
            max(
                self.route_retention_ms,
                self.result_ttl_ms,
            ),
        )
        if committed == -1:
            raise ValueError("stored shadow route state is malformed")
        return committed == 1

    async def load_previous_indicators(self, route: ShadowRoute) -> dict[str, Any] | None:
        if not isinstance(route, ShadowRoute):
            raise ValueError("shadow prior route is invalid")
        state_key, _expiry_key = shadow_state_keys(route.account_id)
        raw = await self.redis.hget(state_key, route.route_field)
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            state = json.loads(raw)
            if not isinstance(state, dict):
                raise ValueError("shadow route state must be an object")
            payload = json.loads(state["indicator_payload"]) if "indicator_payload" in state else None
        except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
            raise ValueError("stored shadow route state is malformed") from exc
        if payload is None:
            return None
        expected_scope = {
            "account_id": route.account_id,
            "bot_id": route.bot_id,
            "category_user_id": route.category_user_id,
            "product_id": route.product_id,
            "timeframe": route.timeframe,
        }
        if not isinstance(payload, dict) or any(payload.get(key) != value for key, value in expected_scope.items()):
            raise ValueError("stored shadow indicator scope does not match its route")
        return _validate_indicator_state(payload.get("indicators"))

    async def load_committed_result(
        self,
        route: ShadowRoute,
        candle_start: int,
    ) -> ShadowEvaluationResult | None:
        if not isinstance(route, ShadowRoute):
            raise ValueError("committed shadow result route is invalid")
        if (
            not isinstance(candle_start, int)
            or isinstance(candle_start, bool)
            or candle_start < 0
            or candle_start % TIMEFRAME_MAP[route.timeframe]
        ):
            raise ValueError("committed shadow result start is invalid")
        state_key, _expiry_key = shadow_state_keys(route.account_id)
        raw = await self.redis.eval(_LOAD_RESULT_SCRIPT, 1, state_key, route.route_field, candle_start)
        if raw is None:
            return None
        if isinstance(raw, (list, tuple)) and raw == [-1]:
            raise ValueError("stored shadow route state is malformed")
        return _parse_shadow_evaluation_result(raw, route, candle_start)

    async def release_claim(self, claim: ShadowClaim) -> bool:
        state_key, expiry_key = shadow_state_keys(claim.route.account_id)
        released = await self.redis.eval(
            _RELEASE_SCRIPT,
            2,
            state_key,
            expiry_key,
            claim.route.route_field,
            claim.token,
        )
        if released == -1:
            raise ValueError("stored shadow route state is malformed")
        return released == 1


def shadow_state_keys(account_id: int) -> tuple[str, str]:
    if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
        raise ValueError("shadow state keys require a positive integer account")
    prefix = f"{SHADOW_STATE_PREFIX}:{{account:{account_id}}}"
    return f"{prefix}:state", f"{prefix}:expiry"


def _parse_shadow_evaluation_result(
    raw: Any,
    expected_route: ShadowRoute,
    expected_start: int,
) -> ShadowEvaluationResult:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("result payload must be an object")
        required = {
            "account_id", "bot_id", "category_user_id", "product_id", "timeframe",
            "candle_start", "status", "action", "reason", "evaluated_at",
        }
        optional = {"strategy_signals", "comparison_fingerprints"}
        if not required.issubset(payload) or set(payload) - required - optional:
            raise ValueError("result payload fields are invalid")
        result = ShadowEvaluationResult(
            route=ShadowRoute(
                payload["account_id"], payload["bot_id"], payload["category_user_id"],
                payload["product_id"], payload["timeframe"],
            ),
            candle_start=payload["candle_start"],
            status=payload["status"],
            action=payload["action"],
            reason=payload["reason"],
            evaluated_at=datetime.fromisoformat(payload["evaluated_at"]),
            strategy_signals=tuple(payload.get("strategy_signals", ())),
            comparison_fingerprints=payload.get("comparison_fingerprints"),
        )
    except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
        raise ValueError("stored shadow result payload is malformed") from exc
    if result.route != expected_route or result.candle_start != expected_start:
        raise ValueError("stored shadow result scope does not match its route")
    return result
