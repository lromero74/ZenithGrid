"""Durable exact-route ownership transitions for future stream execution."""

import json
import math
from dataclasses import dataclass
from enum import Enum
from typing import Any

from app.market_stream.models import is_valid_product_id
from app.utils.candle_utils import TIMEFRAME_MAP


ROUTE_OWNERSHIP_PREFIX = "zenith:market-stream:ownership"
OWNERSHIP_PHASES = frozenset({"base_order"})
MAX_JSON_INTEGER = 9_007_199_254_740_991
MAX_SCOPE_ID = 2_147_483_647
MAX_OWNERSHIP_EPOCH = 2_147_483_647
MAX_STREAM_OWNERSHIP_LEASE_TTL_SECONDS = 300
FENCING_IDENTITY_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-"
)


def _stored_integer(value: Any, name: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"invalid {name}")
    if isinstance(value, int):
        integer = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        integer = int(value)
    else:
        raise ValueError(f"invalid {name}")
    if not minimum <= integer <= maximum:
        raise ValueError(f"invalid {name}")
    return integer


def _is_valid_fencing_identity(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and all(character in FENCING_IDENTITY_CHARACTERS for character in value)
    )


_LUA_VALIDATE_STATE = """
local function decode_state(raw)
    local ok, state = pcall(cjson.decode, raw)
    if not ok or type(state) ~= 'table'
        or state.account_id ~= tonumber(ARGV[1])
        or state.bot_id ~= tonumber(ARGV[2])
        or state.category_user_id ~= tonumber(ARGV[3])
        or state.product_id ~= ARGV[4]
        or state.timeframe ~= ARGV[5]
        or state.phase ~= ARGV[6]
        or type(state.epoch) ~= 'number'
        or state.epoch < 1 or state.epoch % 1 ~= 0
        or state.epoch > 2147483647
        or type(state.updated_at_ms) ~= 'number'
        or state.updated_at_ms < 0 or state.updated_at_ms % 1 ~= 0
        or state.updated_at_ms > 9007199254740991 then
        return nil
    end
    if state.engine == 'rest' then
        if state.target_engine ~= 'rest'
            or state.subscription_fingerprint ~= ''
            or state.leader_generation ~= ''
            or state.transition_token ~= cjson.null then
            return nil
        end
    elseif state.engine == 'draining' or state.engine == 'stream' then
        if state.target_engine ~= 'stream'
            or type(state.subscription_fingerprint) ~= 'string'
            or string.len(state.subscription_fingerprint) ~= 64
            or not string.match(state.subscription_fingerprint, '^[0-9a-f]+$')
            or type(state.leader_generation) ~= 'string'
            or string.len(state.leader_generation) < 1
            or string.len(state.leader_generation) > 128
            or not string.match(state.leader_generation, '^[A-Za-z0-9._:%-]+$')
            or type(state.transition_token) ~= 'string'
            or string.len(state.transition_token) < 1
            or string.len(state.transition_token) > 128
            or not string.match(state.transition_token, '^[A-Za-z0-9._:%-]+$') then
            return nil
        end
    else
        return nil
    end
    return state
end
"""


_INITIALIZE_REST_SCRIPT = _LUA_VALIDATE_STATE + """
local raw = redis.call('GET', KEYS[1])
if raw then
    if not decode_state(raw) then
        return -1
    end
    return 0
end
local now = redis.call('TIME')
local state = {
    account_id = tonumber(ARGV[1]),
    bot_id = tonumber(ARGV[2]),
    category_user_id = tonumber(ARGV[3]),
    product_id = ARGV[4],
    timeframe = ARGV[5],
    phase = ARGV[6],
    engine = 'rest',
    target_engine = 'rest',
    epoch = 1,
    subscription_fingerprint = '',
    leader_generation = '',
    transition_token = cjson.null,
    updated_at_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
}
redis.call('SET', KEYS[1], cjson.encode(state))
return 1
"""


_BEGIN_STREAM_SCRIPT = _LUA_VALIDATE_STATE + """
local raw = redis.call('GET', KEYS[1])
if not raw then
    return -2
end
local state = decode_state(raw)
if not state then
    return -1
end
if state.engine == 'stream' then
    if state.subscription_fingerprint == ARGV[7]
        and state.leader_generation == ARGV[8]
        and state.transition_token == ARGV[9] then
        return 3
    end
    return 0
end
if state.engine == 'draining' then
    if state.subscription_fingerprint == ARGV[7]
        and state.leader_generation == ARGV[8]
        and state.transition_token == ARGV[9] then
        return 2
    end
    return 0
end
if redis.call('EXISTS', KEYS[2]) == 1 then
    return -4
end
if state.epoch >= 2147483647 then
    return -3
end
local now = redis.call('TIME')
state.engine = 'draining'
state.target_engine = 'stream'
state.epoch = state.epoch + 1
state.subscription_fingerprint = ARGV[7]
state.leader_generation = ARGV[8]
state.transition_token = ARGV[9]
state.updated_at_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
redis.call('SET', KEYS[1], cjson.encode(state))
return 1
"""


_ACTIVATE_STREAM_SCRIPT = _LUA_VALIDATE_STATE + """
local raw = redis.call('GET', KEYS[1])
if not raw then
    return -2
end
local state = decode_state(raw)
if not state then
    return -1
end
local matches = state.epoch == tonumber(ARGV[10])
    and state.subscription_fingerprint == ARGV[7]
    and state.leader_generation == ARGV[8]
    and state.transition_token == ARGV[9]
if state.engine == 'stream' and matches then
    return 2
end
if state.engine ~= 'draining' or not matches then
    return 0
end
if redis.call('EXISTS', KEYS[2]) == 1 then
    return -4
end
local now = redis.call('TIME')
state.engine = 'stream'
state.updated_at_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
redis.call('SET', KEYS[1], cjson.encode(state))
return 1
"""


_LUA_VALIDATE_LEASE = """
local function decode_lease(raw)
    local ok, lease = pcall(cjson.decode, raw)
    if not ok or type(lease) ~= 'table'
        or lease.account_id ~= tonumber(ARGV[1])
        or lease.bot_id ~= tonumber(ARGV[2])
        or lease.category_user_id ~= tonumber(ARGV[3])
        or lease.product_id ~= ARGV[4]
        or lease.timeframe ~= ARGV[5]
        or lease.phase ~= ARGV[6]
        or type(lease.epoch) ~= 'number'
        or lease.epoch < 1 or lease.epoch % 1 ~= 0
        or lease.epoch > 2147483647
        or type(lease.subscription_fingerprint) ~= 'string'
        or string.len(lease.subscription_fingerprint) ~= 64
        or not string.match(lease.subscription_fingerprint, '^[0-9a-f]+$')
        or type(lease.leader_generation) ~= 'string'
        or string.len(lease.leader_generation) < 1
        or string.len(lease.leader_generation) > 128
        or not string.match(lease.leader_generation, '^[A-Za-z0-9._:%-]+$')
        or type(lease.transition_token) ~= 'string'
        or string.len(lease.transition_token) < 1
        or string.len(lease.transition_token) > 128
        or not string.match(lease.transition_token, '^[A-Za-z0-9._:%-]+$')
        or type(lease.lease_token) ~= 'string'
        or string.len(lease.lease_token) < 1
        or string.len(lease.lease_token) > 128
        or not string.match(lease.lease_token, '^[A-Za-z0-9._:%-]+$') then
        return nil
    end
    return lease
end

local function owns_stream(state)
    return state.engine == 'stream'
        and state.epoch == tonumber(ARGV[10])
        and state.subscription_fingerprint == ARGV[7]
        and state.leader_generation == ARGV[8]
        and state.transition_token == ARGV[9]
end

local function lease_matches(lease)
    return lease.epoch == tonumber(ARGV[10])
        and lease.subscription_fingerprint == ARGV[7]
        and lease.leader_generation == ARGV[8]
        and lease.transition_token == ARGV[9]
        and lease.lease_token == ARGV[11]
end
"""


_ACQUIRE_LEASE_SCRIPT = _LUA_VALIDATE_STATE + _LUA_VALIDATE_LEASE + """
local ownership_raw = redis.call('GET', KEYS[1])
if not ownership_raw then
    return -2
end
local state = decode_state(ownership_raw)
if not state then
    return -1
end
if not owns_stream(state) then
    return -2
end
local raw = redis.call('GET', KEYS[2])
if not raw then
    local lease = {
        account_id = tonumber(ARGV[1]),
        bot_id = tonumber(ARGV[2]),
        category_user_id = tonumber(ARGV[3]),
        product_id = ARGV[4],
        timeframe = ARGV[5],
        phase = ARGV[6],
        subscription_fingerprint = ARGV[7],
        leader_generation = ARGV[8],
        transition_token = ARGV[9],
        epoch = tonumber(ARGV[10]),
        lease_token = ARGV[11]
    }
    redis.call('SET', KEYS[2], cjson.encode(lease), 'EX', tonumber(ARGV[12]))
    return 1
end
local lease = decode_lease(raw)
if not lease then
    return -1
end
if not lease_matches(lease) then
    return 0
end
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[12]))
return 2
"""


_ACTIVATE_AND_ACQUIRE_LEASE_SCRIPT = _LUA_VALIDATE_STATE + _LUA_VALIDATE_LEASE + """
local ownership_raw = redis.call('GET', KEYS[1])
if not ownership_raw then return -2 end
local state = decode_state(ownership_raw)
if not state then return -1 end
local matches = state.epoch == tonumber(ARGV[10])
    and state.subscription_fingerprint == ARGV[7]
    and state.leader_generation == ARGV[8]
    and state.transition_token == ARGV[9]
if not matches or (state.engine ~= 'draining' and state.engine ~= 'stream') then return -2 end
local raw = redis.call('GET', KEYS[2])
if raw then
    local existing = decode_lease(raw)
    if not existing then return -1 end
    if not lease_matches(existing) or state.engine ~= 'stream' then return 0 end
    redis.call('EXPIRE', KEYS[2], tonumber(ARGV[12]))
    return 2
end
if state.engine == 'draining' and redis.call('EXISTS', KEYS[3]) == 1 then return 0 end
local lease = {
    account_id = tonumber(ARGV[1]), bot_id = tonumber(ARGV[2]),
    category_user_id = tonumber(ARGV[3]), product_id = ARGV[4],
    timeframe = ARGV[5], phase = ARGV[6], subscription_fingerprint = ARGV[7],
    leader_generation = ARGV[8], transition_token = ARGV[9],
    epoch = tonumber(ARGV[10]), lease_token = ARGV[11]
}
if state.engine == 'draining' then
    local now = redis.call('TIME')
    state.engine = 'stream'
    state.updated_at_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
    redis.call('SET', KEYS[1], cjson.encode(state))
end
redis.call('SET', KEYS[2], cjson.encode(lease), 'EX', tonumber(ARGV[12]))
return 1
"""


_HAND_BACK_TO_REST_SCRIPT = _LUA_VALIDATE_STATE + _LUA_VALIDATE_LEASE + """
local raw = redis.call('GET', KEYS[1])
if not raw then return -2 end
local state = decode_state(raw)
if not state then return -1 end
if state.engine == 'rest' then return 2 end
local matches = state.epoch == tonumber(ARGV[10])
    and state.subscription_fingerprint == ARGV[7]
    and state.leader_generation == ARGV[8]
    and state.transition_token == ARGV[9]
if not matches then return -2 end
if redis.call('EXISTS', KEYS[3]) == 1 then return -4 end
local lease_raw = redis.call('GET', KEYS[2])
if lease_raw then
    local existing = decode_lease(lease_raw)
    if not existing then return -1 end
    if not lease_matches(existing) then return 0 end
end
if state.epoch >= 2147483647 then return -3 end
local now = redis.call('TIME')
state.engine = 'rest'
state.target_engine = 'rest'
state.epoch = state.epoch + 1
state.subscription_fingerprint = ''
state.leader_generation = ''
state.transition_token = cjson.null
state.updated_at_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
redis.call('SET', KEYS[1], cjson.encode(state))
redis.call('DEL', KEYS[2])
return 1
"""


_RENEW_LEASE_SCRIPT = _LUA_VALIDATE_STATE + _LUA_VALIDATE_LEASE + """
local ownership_raw = redis.call('GET', KEYS[1])
if not ownership_raw then
    return -2
end
local state = decode_state(ownership_raw)
if not state then
    return -1
end
if not owns_stream(state) then
    return -2
end
local raw = redis.call('GET', KEYS[2])
if not raw then
    return -3
end
local lease = decode_lease(raw)
if not lease then
    return -1
end
if not lease_matches(lease) then
    return 0
end
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[12]))
return 1
"""


_RELEASE_LEASE_SCRIPT = _LUA_VALIDATE_LEASE + """
local raw = redis.call('GET', KEYS[1])
if not raw then
    return -3
end
local lease = decode_lease(raw)
if not lease then
    return -1
end
if not lease_matches(lease) then
    return 0
end
redis.call('DEL', KEYS[1])
return 1
"""


class OwnershipEngine(str, Enum):
    REST = "rest"
    DRAINING = "draining"
    STREAM = "stream"


class OwnershipInitializeOutcome(str, Enum):
    CREATED = "created"
    EXISTS = "exists"


class OwnershipTransitionOutcome(str, Enum):
    STARTED = "started"
    RESUMED = "resumed"
    BUSY = "busy"
    ALREADY_STREAM = "already_stream"
    IN_FLIGHT = "in_flight"


class OwnershipActivationOutcome(str, Enum):
    ACTIVATED = "activated"
    ALREADY_ACTIVE = "already_active"
    STALE = "stale"
    IN_FLIGHT = "in_flight"


class OwnershipHandbackOutcome(str, Enum):
    HANDED_BACK = "handed_back"
    ALREADY_REST = "already_rest"
    BUSY = "busy"
    STALE = "stale"
    IN_FLIGHT = "in_flight"


class OwnershipLeaseAcquireOutcome(str, Enum):
    ACQUIRED = "acquired"
    RESUMED = "resumed"
    BUSY = "busy"
    NOT_OWNER = "not_owner"


class OwnershipLeaseRenewOutcome(str, Enum):
    RENEWED = "renewed"
    BUSY = "busy"
    NOT_OWNER = "not_owner"
    MISSING = "missing"


class OwnershipLeaseReleaseOutcome(str, Enum):
    RELEASED = "released"
    BUSY = "busy"
    MISSING = "missing"


@dataclass(frozen=True)
class RouteOwnershipScope:
    account_id: int
    bot_id: int
    category_user_id: int
    product_id: str
    timeframe: str
    phase: str

    def __post_init__(self) -> None:
        identities = (self.account_id, self.bot_id, self.category_user_id)
        if any(
            not isinstance(value, int)
            or isinstance(value, bool)
            or not 1 <= value <= MAX_SCOPE_ID
            for value in identities
        ):
            raise ValueError("route ownership scope ids must be positive integers")
        if not is_valid_product_id(self.product_id):
            raise ValueError("route ownership product is invalid")
        if self.timeframe not in TIMEFRAME_MAP:
            raise ValueError("route ownership timeframe is invalid")
        if self.phase not in OWNERSHIP_PHASES:
            raise ValueError("route ownership phase is invalid")

    @property
    def redis_key(self) -> str:
        return (
            f"{ROUTE_OWNERSHIP_PREFIX}:{{account:{self.account_id}}}:"
            f"user:{self.category_user_id}:bot:{self.bot_id}:product:{self.product_id}:"
            f"timeframe:{self.timeframe}:phase:{self.phase}"
        )

    @property
    def entry_attempt_key(self) -> str:
        return f"{self.redis_key}:entry-attempt"


@dataclass(frozen=True)
class RouteOwnershipRecord:
    scope: RouteOwnershipScope
    engine: OwnershipEngine
    target_engine: OwnershipEngine
    epoch: int
    subscription_fingerprint: str
    leader_generation: str
    transition_token: str | None
    updated_at_ms: int


def _validated_fence_args(
    scope: RouteOwnershipScope,
    subscription_fingerprint: str,
    leader_generation: str,
    transition_token: str,
) -> tuple[Any, ...]:
    args = RouteOwnershipStore._scope_args(scope)
    if (
        not isinstance(subscription_fingerprint, str)
        or len(subscription_fingerprint) != 64
        or any(character not in "0123456789abcdef" for character in subscription_fingerprint)
    ):
        raise ValueError("route ownership subscription fingerprint is invalid")
    for value, name in ((leader_generation, "leader generation"), (transition_token, "transition token")):
        if not _is_valid_fencing_identity(value):
            raise ValueError(f"route ownership {name} is invalid")
    return args + (subscription_fingerprint, leader_generation, transition_token)


class RouteOwnershipStore:
    def __init__(self, redis: Any) -> None:
        if not callable(getattr(redis, "eval", None)) or not callable(getattr(redis, "get", None)):
            raise ValueError("route ownership Redis client is invalid")
        self.redis = redis

    async def initialize_rest(self, scope: RouteOwnershipScope) -> OwnershipInitializeOutcome:
        args = self._scope_args(scope)
        result = await self.redis.eval(_INITIALIZE_REST_SCRIPT, 1, scope.redis_key, *args)
        if result == -1:
            raise RuntimeError("route ownership state is malformed")
        outcomes = {0: OwnershipInitializeOutcome.EXISTS, 1: OwnershipInitializeOutcome.CREATED}
        if result not in outcomes:
            raise RuntimeError("route ownership initialization failed")
        return outcomes[result]

    async def begin_stream_transition(
        self,
        scope: RouteOwnershipScope,
        *,
        subscription_fingerprint: str,
        leader_generation: str,
        transition_token: str,
    ) -> OwnershipTransitionOutcome:
        args = self._validated_transition_args(
            scope, subscription_fingerprint, leader_generation, transition_token,
        )
        result = await self.redis.eval(
            _BEGIN_STREAM_SCRIPT, 2, scope.redis_key, scope.entry_attempt_key, *args,
        )
        if result == -2:
            raise RuntimeError("route ownership state is missing")
        if result == -1:
            raise RuntimeError("route ownership state is malformed")
        if result == -3:
            raise RuntimeError("route ownership epoch is exhausted")
        outcomes = {
            -4: OwnershipTransitionOutcome.IN_FLIGHT,
            0: OwnershipTransitionOutcome.BUSY,
            1: OwnershipTransitionOutcome.STARTED,
            2: OwnershipTransitionOutcome.RESUMED,
            3: OwnershipTransitionOutcome.ALREADY_STREAM,
        }
        if result not in outcomes:
            raise RuntimeError("route ownership transition failed")
        return outcomes[result]

    async def activate_stream(
        self,
        scope: RouteOwnershipScope,
        *,
        epoch: int,
        subscription_fingerprint: str,
        leader_generation: str,
        transition_token: str,
    ) -> OwnershipActivationOutcome:
        if not isinstance(epoch, int) or isinstance(epoch, bool) or not 1 <= epoch <= MAX_OWNERSHIP_EPOCH:
            raise ValueError("route ownership epoch is invalid")
        args = self._validated_transition_args(
            scope, subscription_fingerprint, leader_generation, transition_token,
        ) + (epoch,)
        result = await self.redis.eval(
            _ACTIVATE_STREAM_SCRIPT, 2, scope.redis_key, scope.entry_attempt_key, *args,
        )
        if result == -2:
            raise RuntimeError("route ownership state is missing")
        if result == -1:
            raise RuntimeError("route ownership state is malformed")
        outcomes = {
            -4: OwnershipActivationOutcome.IN_FLIGHT,
            0: OwnershipActivationOutcome.STALE,
            1: OwnershipActivationOutcome.ACTIVATED,
            2: OwnershipActivationOutcome.ALREADY_ACTIVE,
        }
        if result not in outcomes:
            raise RuntimeError("route ownership activation failed")
        return outcomes[result]

    async def load(self, scope: RouteOwnershipScope) -> RouteOwnershipRecord | None:
        self._scope_args(scope)
        raw = await self.redis.get(scope.redis_key)
        if raw is None:
            return None
        return self._decode_record(scope, raw)

    async def hand_back_to_rest(
        self,
        scope: RouteOwnershipScope,
        *,
        epoch: int,
        subscription_fingerprint: str,
        leader_generation: str,
        transition_token: str,
        lease_token: str,
    ) -> OwnershipHandbackOutcome:
        if not isinstance(epoch, int) or isinstance(epoch, bool) or not 1 <= epoch <= MAX_OWNERSHIP_EPOCH:
            raise ValueError("route ownership handback epoch is invalid")
        if not _is_valid_fencing_identity(lease_token):
            raise ValueError("route ownership handback lease token is invalid")
        args = self._validated_transition_args(
            scope, subscription_fingerprint, leader_generation, transition_token,
        ) + (epoch, lease_token)
        result = await self.redis.eval(
            _HAND_BACK_TO_REST_SCRIPT,
            3,
            scope.redis_key,
            StreamOwnershipLease.lease_key(scope),
            scope.entry_attempt_key,
            *args,
        )
        if result == -1:
            raise RuntimeError("route ownership state is malformed")
        if result == -3:
            raise RuntimeError("route ownership epoch is exhausted")
        outcomes = {
            -4: OwnershipHandbackOutcome.IN_FLIGHT,
            -2: OwnershipHandbackOutcome.STALE,
            0: OwnershipHandbackOutcome.BUSY,
            1: OwnershipHandbackOutcome.HANDED_BACK,
            2: OwnershipHandbackOutcome.ALREADY_REST,
        }
        if result not in outcomes:
            raise RuntimeError("route ownership handback failed")
        return outcomes[result]

    @staticmethod
    def _scope_args(scope: RouteOwnershipScope) -> tuple[Any, ...]:
        if not isinstance(scope, RouteOwnershipScope):
            raise ValueError("route ownership scope is invalid")
        return (
            scope.account_id,
            scope.bot_id,
            scope.category_user_id,
            scope.product_id,
            scope.timeframe,
            scope.phase,
        )

    def _validated_transition_args(
        self,
        scope: RouteOwnershipScope,
        subscription_fingerprint: str,
        leader_generation: str,
        transition_token: str,
    ) -> tuple[Any, ...]:
        return _validated_fence_args(
            scope, subscription_fingerprint, leader_generation, transition_token,
        )

    @staticmethod
    def _decode_record(scope: RouteOwnershipScope, raw: Any) -> RouteOwnershipRecord:
        try:
            state = json.loads(raw)
            engine = OwnershipEngine(state["engine"])
            target_engine = OwnershipEngine(state["target_engine"])
            account_id = _stored_integer(
                state["account_id"], "account id", minimum=1, maximum=MAX_SCOPE_ID,
            )
            bot_id = _stored_integer(state["bot_id"], "bot id", minimum=1, maximum=MAX_SCOPE_ID)
            category_user_id = _stored_integer(
                state["category_user_id"], "category user id", minimum=1, maximum=MAX_SCOPE_ID,
            )
            stored_scope = RouteOwnershipScope(
                account_id=account_id,
                bot_id=bot_id,
                category_user_id=category_user_id,
                product_id=state["product_id"],
                timeframe=state["timeframe"],
                phase=state["phase"],
            )
            epoch = _stored_integer(
                state["epoch"], "epoch", minimum=1, maximum=MAX_OWNERSHIP_EPOCH,
            )
            updated_at_ms = _stored_integer(
                state["updated_at_ms"], "timestamp", minimum=0, maximum=MAX_JSON_INTEGER,
            )
            fingerprint = state["subscription_fingerprint"]
            leader_generation = state["leader_generation"]
            transition_token = state["transition_token"]
            if stored_scope != scope:
                raise ValueError("scope mismatch")
            if engine is OwnershipEngine.REST:
                if (target_engine, fingerprint, leader_generation, transition_token) != (
                    OwnershipEngine.REST, "", "", None,
                ):
                    raise ValueError("invalid REST state")
            elif (
                target_engine is not OwnershipEngine.STREAM
                or not isinstance(fingerprint, str)
                or len(fingerprint) != 64
                or any(character not in "0123456789abcdef" for character in fingerprint)
                or not _is_valid_fencing_identity(leader_generation)
                or not _is_valid_fencing_identity(transition_token)
            ):
                raise ValueError("invalid stream transition state")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("route ownership state is malformed") from exc
        return RouteOwnershipRecord(
            scope=scope,
            engine=engine,
            target_engine=target_engine,
            epoch=epoch,
            subscription_fingerprint=fingerprint,
            leader_generation=leader_generation,
            transition_token=transition_token,
            updated_at_ms=updated_at_ms,
        )


class StreamOwnershipLease:
    def __init__(self, redis: Any, *, ttl_seconds: int = 30) -> None:
        if not callable(getattr(redis, "eval", None)):
            raise ValueError("stream ownership lease Redis client is invalid")
        if (
            not isinstance(ttl_seconds, int)
            or isinstance(ttl_seconds, bool)
            or not 1 <= ttl_seconds <= MAX_STREAM_OWNERSHIP_LEASE_TTL_SECONDS
        ):
            raise ValueError("stream ownership lease TTL must be an integer from 1 to 300 seconds")
        self.redis = redis
        self.ttl_seconds = ttl_seconds

    @staticmethod
    def lease_key(scope: RouteOwnershipScope) -> str:
        RouteOwnershipStore._scope_args(scope)
        return f"{scope.redis_key}:lease"

    async def acquire(
        self,
        scope: RouteOwnershipScope,
        *,
        epoch: int,
        subscription_fingerprint: str,
        leader_generation: str,
        transition_token: str,
        lease_token: str,
    ) -> OwnershipLeaseAcquireOutcome:
        args = self._validated_lease_args(
            scope, epoch, subscription_fingerprint, leader_generation, transition_token, lease_token,
        )
        result = await self.redis.eval(
            _ACQUIRE_LEASE_SCRIPT, 2, scope.redis_key, self.lease_key(scope), *args,
        )
        if result == -1:
            raise RuntimeError("stream ownership lease state is malformed")
        outcomes = {
            -2: OwnershipLeaseAcquireOutcome.NOT_OWNER,
            0: OwnershipLeaseAcquireOutcome.BUSY,
            1: OwnershipLeaseAcquireOutcome.ACQUIRED,
            2: OwnershipLeaseAcquireOutcome.RESUMED,
        }
        if result not in outcomes:
            raise RuntimeError("stream ownership lease acquisition failed")
        return outcomes[result]

    async def activate_and_acquire(
        self,
        scope: RouteOwnershipScope,
        *,
        epoch: int,
        subscription_fingerprint: str,
        leader_generation: str,
        transition_token: str,
        lease_token: str,
    ) -> OwnershipLeaseAcquireOutcome:
        args = self._validated_lease_args(
            scope, epoch, subscription_fingerprint, leader_generation, transition_token, lease_token,
        )
        result = await self.redis.eval(
            _ACTIVATE_AND_ACQUIRE_LEASE_SCRIPT,
            3,
            scope.redis_key,
            self.lease_key(scope),
            scope.entry_attempt_key,
            *args,
        )
        if result == -1:
            raise RuntimeError("stream ownership lease state is malformed")
        outcomes = {
            -2: OwnershipLeaseAcquireOutcome.NOT_OWNER,
            0: OwnershipLeaseAcquireOutcome.BUSY,
            1: OwnershipLeaseAcquireOutcome.ACQUIRED,
            2: OwnershipLeaseAcquireOutcome.RESUMED,
        }
        if result not in outcomes:
            raise RuntimeError("stream ownership activation and lease acquisition failed")
        return outcomes[result]

    async def renew(
        self,
        scope: RouteOwnershipScope,
        *,
        epoch: int,
        subscription_fingerprint: str,
        leader_generation: str,
        transition_token: str,
        lease_token: str,
    ) -> OwnershipLeaseRenewOutcome:
        args = self._validated_lease_args(
            scope, epoch, subscription_fingerprint, leader_generation, transition_token, lease_token,
        )
        result = await self.redis.eval(
            _RENEW_LEASE_SCRIPT, 2, scope.redis_key, self.lease_key(scope), *args,
        )
        if result == -1:
            raise RuntimeError("stream ownership lease state is malformed")
        outcomes = {
            -3: OwnershipLeaseRenewOutcome.MISSING,
            -2: OwnershipLeaseRenewOutcome.NOT_OWNER,
            0: OwnershipLeaseRenewOutcome.BUSY,
            1: OwnershipLeaseRenewOutcome.RENEWED,
        }
        if result not in outcomes:
            raise RuntimeError("stream ownership lease renewal failed")
        return outcomes[result]

    async def renew_batch(
        self,
        renewals: tuple[tuple[RouteOwnershipScope, dict[str, int | str]], ...],
    ) -> list[OwnershipLeaseRenewOutcome | Exception]:
        """Renew a bounded group with independent, non-transactional Lua fences."""
        if not renewals:
            return []
        pipeline = self.redis.pipeline(transaction=False)
        for scope, fence in renewals:
            args = self._validated_lease_args(
                scope,
                fence.get("epoch"),
                fence.get("subscription_fingerprint"),
                fence.get("leader_generation"),
                fence.get("transition_token"),
                fence.get("lease_token"),
            )
            pipeline.eval(_RENEW_LEASE_SCRIPT, 2, scope.redis_key, self.lease_key(scope), *args)
        results = await pipeline.execute(raise_on_error=False)
        outcomes = {
            -3: OwnershipLeaseRenewOutcome.MISSING,
            -2: OwnershipLeaseRenewOutcome.NOT_OWNER,
            0: OwnershipLeaseRenewOutcome.BUSY,
            1: OwnershipLeaseRenewOutcome.RENEWED,
        }
        mapped: list[OwnershipLeaseRenewOutcome | Exception] = []
        for result in results:
            if isinstance(result, Exception):
                mapped.append(result)
            elif result == -1:
                mapped.append(RuntimeError("stream ownership lease state is malformed"))
            elif result not in outcomes:
                mapped.append(RuntimeError("stream ownership lease renewal failed"))
            else:
                mapped.append(outcomes[result])
        return mapped

    async def release(
        self,
        scope: RouteOwnershipScope,
        *,
        epoch: int,
        subscription_fingerprint: str,
        leader_generation: str,
        transition_token: str,
        lease_token: str,
    ) -> OwnershipLeaseReleaseOutcome:
        args = self._validated_lease_args(
            scope, epoch, subscription_fingerprint, leader_generation, transition_token, lease_token,
        )
        result = await self.redis.eval(_RELEASE_LEASE_SCRIPT, 1, self.lease_key(scope), *args)
        if result == -1:
            raise RuntimeError("stream ownership lease state is malformed")
        outcomes = {
            -3: OwnershipLeaseReleaseOutcome.MISSING,
            0: OwnershipLeaseReleaseOutcome.BUSY,
            1: OwnershipLeaseReleaseOutcome.RELEASED,
        }
        if result not in outcomes:
            raise RuntimeError("stream ownership lease release failed")
        return outcomes[result]

    def _validated_lease_args(
        self,
        scope: RouteOwnershipScope,
        epoch: int,
        subscription_fingerprint: str,
        leader_generation: str,
        transition_token: str,
        lease_token: str,
    ) -> tuple[Any, ...]:
        if not isinstance(epoch, int) or isinstance(epoch, bool) or not 1 <= epoch <= MAX_OWNERSHIP_EPOCH:
            raise ValueError("stream ownership lease epoch is invalid")
        if not _is_valid_fencing_identity(lease_token):
            raise ValueError("stream ownership lease token is invalid")
        return _validated_fence_args(
            scope, subscription_fingerprint, leader_generation, transition_token,
        ) + (epoch, lease_token, self.ttl_seconds)
