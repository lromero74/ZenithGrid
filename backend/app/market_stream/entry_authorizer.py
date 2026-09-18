"""Atomic ownership and single-flight authorization for new-position entries."""

import asyncio
from dataclasses import dataclass
from enum import Enum
import logging
from typing import Any
from uuid import uuid4

from app.market_stream.execution_fence import (
    DEFAULT_EXECUTION_DECISION_TTL_SECONDS,
    ExecutionDecision,
)
from app.market_stream.route_ownership import (
    MAX_OWNERSHIP_EPOCH,
    MAX_STREAM_OWNERSHIP_LEASE_TTL_SECONDS,
    OwnershipEngine,
    RouteOwnershipScope,
    StreamOwnershipLease,
    _LUA_VALIDATE_LEASE,
    _LUA_VALIDATE_STATE,
    _is_valid_fencing_identity,
    _validated_fence_args,
)


logger = logging.getLogger(__name__)


_LUA_VALIDATE_DECISION = """
local function decode_decision(raw)
    local ok, decision = pcall(cjson.decode, raw)
    if not ok or type(decision) ~= 'table'
        or decision.account_id ~= tonumber(ARGV[1])
        or decision.bot_id ~= tonumber(ARGV[2])
        or decision.category_user_id ~= tonumber(ARGV[3])
        or decision.product_id ~= ARGV[4]
        or decision.timeframe ~= ARGV[5]
        or decision.phase ~= ARGV[6]
        or decision.candle_start ~= tonumber(ARGV[13])
        or type(decision.token) ~= 'string'
        or (decision.status ~= 'claimed' and decision.status ~= 'completed')
        or (decision.attempt_token ~= nil
            and decision.attempt_token ~= cjson.null
            and (type(decision.attempt_token) ~= 'string'
                or string.len(decision.attempt_token) < 1
                or string.len(decision.attempt_token) > 128
                or not string.match(decision.attempt_token, '^[A-Za-z0-9._:%-]+$'))) then
        return nil
    end
    return decision
end
"""


_LUA_VALIDATE_ATTEMPT = """
local function decode_attempt(raw)
    local ok, attempt = pcall(cjson.decode, raw)
    if not ok or type(attempt) ~= 'table'
        or attempt.account_id ~= tonumber(ARGV[1])
        or attempt.bot_id ~= tonumber(ARGV[2])
        or attempt.category_user_id ~= tonumber(ARGV[3])
        or attempt.product_id ~= ARGV[4]
        or attempt.timeframe ~= ARGV[5]
        or attempt.phase ~= ARGV[6]
        or type(attempt.candle_start) ~= 'number'
        or attempt.candle_start < 0 or attempt.candle_start % 1 ~= 0
        or (attempt.engine ~= 'rest' and attempt.engine ~= 'stream')
        or type(attempt.decision_token) ~= 'string'
        or string.len(attempt.decision_token) < 1
        or string.len(attempt.decision_token) > 128
        or not string.match(attempt.decision_token, '^[A-Za-z0-9._:%-]+$')
        or type(attempt.attempt_token) ~= 'string'
        or string.len(attempt.attempt_token) < 1
        or string.len(attempt.attempt_token) > 128
        or not string.match(attempt.attempt_token, '^[A-Za-z0-9._:%-]+$')
        or type(attempt.ownership_epoch) ~= 'number'
        or attempt.ownership_epoch < 1 or attempt.ownership_epoch % 1 ~= 0
        or attempt.ownership_epoch > 2147483647
        or type(attempt.route_lease_token) ~= 'string'
        or (attempt.engine == 'rest' and attempt.route_lease_token ~= '')
        or (attempt.engine == 'stream'
            and (string.len(attempt.route_lease_token) < 1
                or string.len(attempt.route_lease_token) > 128
                or not string.match(attempt.route_lease_token, '^[A-Za-z0-9._:%-]+$'))) then
        return nil
    end
    return attempt
end

local function attempt_matches_request(attempt)
    if attempt.candle_start ~= tonumber(ARGV[13])
        or attempt.engine ~= ARGV[12]
        or attempt.decision_token ~= ARGV[14]
        or attempt.attempt_token ~= ARGV[15] then
        return false
    end
    if ARGV[12] == 'stream' then
        return attempt.ownership_epoch == tonumber(ARGV[10])
            and attempt.route_lease_token == ARGV[11]
    end
    return true
end
"""


_LUA_VALIDATE_OWNER = """
local function owner_epoch(allow_initialize)
    local ownership_raw = redis.call('GET', KEYS[1])
    if not ownership_raw then
        if ARGV[12] ~= 'rest' or not allow_initialize then
            return nil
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
    end
    local state = decode_state(ownership_raw)
    if not state then
        return -1
    end
    if ARGV[12] == 'rest' then
        if state.engine ~= 'rest' then
            return nil
        end
        return state.epoch
    end
    if ARGV[12] ~= 'stream' or not owns_stream(state) then
        return nil
    end
    local lease_raw = redis.call('GET', KEYS[2])
    if not lease_raw then
        return nil
    end
    local lease = decode_lease(lease_raw)
    if not lease then
        return -1
    end
    if not lease_matches(lease) then
        return nil
    end
    return state.epoch
end
"""


_AUTHORIZE_SCRIPT = (
    _LUA_VALIDATE_STATE
    + _LUA_VALIDATE_LEASE
    + _LUA_VALIDATE_DECISION
    + _LUA_VALIDATE_ATTEMPT
    + _LUA_VALIDATE_OWNER
    + """
local epoch = owner_epoch(true)
if epoch == -1 then
    return -1
end
if not epoch then
    return -2
end

local decision_raw = redis.call('GET', KEYS[3])
local decision = nil
local is_new = false
if not decision_raw then
    decision = {
        account_id = tonumber(ARGV[1]),
        bot_id = tonumber(ARGV[2]),
        category_user_id = tonumber(ARGV[3]),
        product_id = ARGV[4],
        timeframe = ARGV[5],
        phase = ARGV[6],
        candle_start = tonumber(ARGV[13]),
        token = ARGV[14],
        attempt_token = ARGV[15],
        status = 'claimed'
    }
    is_new = true
else
    decision = decode_decision(decision_raw)
    if not decision then
        return -1
    end
    if decision.status == 'completed' then
        return 4
    end
    if decision.token ~= ARGV[14] then
        return 0
    end
end

local attempt_raw = redis.call('GET', KEYS[4])
if attempt_raw then
    local attempt = decode_attempt(attempt_raw)
    if not attempt then
        return -1
    end
    if not attempt_matches_request(attempt)
        or decision.attempt_token ~= ARGV[15]
        or attempt.ownership_epoch ~= epoch
        or attempt.route_lease_token ~= ARGV[11] then
        return 0
    end
    redis.call('EXPIRE', KEYS[3], tonumber(ARGV[16]))
    redis.call('EXPIRE', KEYS[4], tonumber(ARGV[17]))
    return 3
end

decision.attempt_token = ARGV[15]
redis.call('SET', KEYS[3], cjson.encode(decision), 'EX', tonumber(ARGV[16]))
local attempt = {
    account_id = tonumber(ARGV[1]),
    bot_id = tonumber(ARGV[2]),
    category_user_id = tonumber(ARGV[3]),
    product_id = ARGV[4],
    timeframe = ARGV[5],
    phase = ARGV[6],
    candle_start = tonumber(ARGV[13]),
    engine = ARGV[12],
    decision_token = ARGV[14],
    attempt_token = ARGV[15],
    ownership_epoch = epoch,
    route_lease_token = ARGV[11]
}
redis.call('SET', KEYS[4], cjson.encode(attempt), 'EX', tonumber(ARGV[17]))
if is_new then
    return 1
end
return 2
"""
)


_RENEW_SCRIPT = (
    _LUA_VALIDATE_STATE
    + _LUA_VALIDATE_LEASE
    + _LUA_VALIDATE_DECISION
    + _LUA_VALIDATE_ATTEMPT
    + _LUA_VALIDATE_OWNER
    + """
local epoch = owner_epoch(false)
if epoch == -1 then return -1 end
if not epoch then return -2 end
local decision_raw = redis.call('GET', KEYS[3])
local attempt_raw = redis.call('GET', KEYS[4])
if not decision_raw or not attempt_raw then return -3 end
local decision = decode_decision(decision_raw)
local attempt = decode_attempt(attempt_raw)
if not decision or not attempt then return -1 end
if decision.status == 'completed' then return -3 end
if decision.token ~= ARGV[14]
    or decision.attempt_token ~= ARGV[15]
    or not attempt_matches_request(attempt)
    or attempt.ownership_epoch ~= epoch
    or attempt.route_lease_token ~= ARGV[11] then
    return 0
end
redis.call('EXPIRE', KEYS[3], tonumber(ARGV[16]))
redis.call('EXPIRE', KEYS[4], tonumber(ARGV[17]))
return 1
"""
)


_RELEASE_SCRIPT = _LUA_VALIDATE_DECISION + _LUA_VALIDATE_ATTEMPT + """
local decision_raw = redis.call('GET', KEYS[1])
if not decision_raw then return -3 end
local decision = decode_decision(decision_raw)
if not decision then return -1 end
if decision.status == 'completed' then return -3 end
if decision.token ~= ARGV[14] or decision.attempt_token ~= ARGV[15] then return 0 end
local attempt_raw = redis.call('GET', KEYS[2])
if attempt_raw then
    local attempt = decode_attempt(attempt_raw)
    if not attempt then return -1 end
    if not attempt_matches_request(attempt) then return 0 end
end
decision.attempt_token = cjson.null
redis.call('SET', KEYS[1], cjson.encode(decision), 'EX', tonumber(ARGV[16]))
redis.call('DEL', KEYS[2])
return 1
"""


_COMPLETE_SCRIPT = _LUA_VALIDATE_DECISION + _LUA_VALIDATE_ATTEMPT + """
local decision_raw = redis.call('GET', KEYS[1])
if not decision_raw then return -3 end
local decision = decode_decision(decision_raw)
if not decision then return -1 end
if decision.token ~= ARGV[14] then return 0 end
if decision.status == 'completed' then return 2 end
if decision.attempt_token ~= ARGV[15] then return 0 end
local attempt_raw = redis.call('GET', KEYS[2])
if attempt_raw then
    local attempt = decode_attempt(attempt_raw)
    if not attempt then return -1 end
    if not attempt_matches_request(attempt) then return 0 end
end
decision.status = 'completed'
redis.call('SET', KEYS[1], cjson.encode(decision), 'EX', tonumber(ARGV[16]))
redis.call('DEL', KEYS[2])
return 1
"""


class EntryAuthorizationOutcome(str, Enum):
    ACQUIRED = "acquired"
    RESUMED = "resumed"
    REENTERED = "reentered"
    BUSY = "busy"
    COMPLETED = "completed"
    NOT_OWNER = "not_owner"


class EntryAttemptRenewOutcome(str, Enum):
    RENEWED = "renewed"
    BUSY = "busy"
    MISSING = "missing"
    NOT_OWNER = "not_owner"


class EntryAttemptReleaseOutcome(str, Enum):
    RELEASED = "released"
    BUSY = "busy"
    MISSING = "missing"


class EntryAttemptCompleteOutcome(str, Enum):
    COMPLETED = "completed"
    ALREADY_COMPLETED = "already_completed"
    BUSY = "busy"
    MISSING = "missing"


@dataclass(frozen=True)
class EntryAuthorizationRequest:
    decision: ExecutionDecision
    engine: OwnershipEngine
    decision_token: str
    attempt_token: str
    epoch: int = 0
    subscription_fingerprint: str = ""
    leader_generation: str = ""
    transition_token: str = ""
    lease_token: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.decision, ExecutionDecision):
            raise ValueError("entry authorization decision is invalid")
        if not isinstance(self.engine, OwnershipEngine) or self.engine not in (
            OwnershipEngine.REST,
            OwnershipEngine.STREAM,
        ):
            raise ValueError("entry authorization engine is invalid")
        for value, name in (
            (self.decision_token, "decision token"),
            (self.attempt_token, "attempt token"),
        ):
            if not _is_valid_fencing_identity(value):
                raise ValueError(f"entry authorization {name} is invalid")
        if self.engine is OwnershipEngine.REST:
            if any((self.epoch, self.subscription_fingerprint, self.leader_generation,
                    self.transition_token, self.lease_token)):
                raise ValueError("REST entry authorization cannot include stream fences")
            return
        if (
            not isinstance(self.epoch, int)
            or isinstance(self.epoch, bool)
            or not 1 <= self.epoch <= MAX_OWNERSHIP_EPOCH
            or not _is_valid_fencing_identity(self.lease_token)
        ):
            raise ValueError("stream entry authorization lease fence is invalid")
        _validated_fence_args(
            self.route_scope,
            self.subscription_fingerprint,
            self.leader_generation,
            self.transition_token,
        )

    @property
    def route_scope(self) -> RouteOwnershipScope:
        return RouteOwnershipScope(
            account_id=self.decision.account_id,
            bot_id=self.decision.bot_id,
            category_user_id=self.decision.category_user_id,
            product_id=self.decision.product_id,
            timeframe=self.decision.timeframe,
            phase=self.decision.phase,
        )

    @property
    def route_lease_key(self) -> str:
        return StreamOwnershipLease.lease_key(self.route_scope)

    @property
    def attempt_key(self) -> str:
        return self.route_scope.entry_attempt_key


class FinalEntryAuthorizer:
    def __init__(
        self,
        redis: Any,
        *,
        decision_ttl_seconds: int = DEFAULT_EXECUTION_DECISION_TTL_SECONDS,
        attempt_ttl_seconds: int = 120,
    ) -> None:
        if not callable(getattr(redis, "eval", None)):
            raise ValueError("entry authorizer Redis client is invalid")
        if (
            not isinstance(decision_ttl_seconds, int)
            or isinstance(decision_ttl_seconds, bool)
            or decision_ttl_seconds <= 0
        ):
            raise ValueError("entry authorizer decision TTL is invalid")
        if (
            not isinstance(attempt_ttl_seconds, int)
            or isinstance(attempt_ttl_seconds, bool)
            or not 1 <= attempt_ttl_seconds <= MAX_STREAM_OWNERSHIP_LEASE_TTL_SECONDS
        ):
            raise ValueError("entry authorizer attempt TTL must be an integer from 1 to 300 seconds")
        self.redis = redis
        self.decision_ttl_seconds = decision_ttl_seconds
        self.attempt_ttl_seconds = attempt_ttl_seconds

    async def authorize(self, request: EntryAuthorizationRequest) -> EntryAuthorizationOutcome:
        keys, args = self._keys_and_args(request)
        result = await self.redis.eval(_AUTHORIZE_SCRIPT, 4, *keys, *args)
        if result == -1:
            raise RuntimeError("entry authorization state is malformed")
        outcomes = {
            -2: EntryAuthorizationOutcome.NOT_OWNER,
            0: EntryAuthorizationOutcome.BUSY,
            1: EntryAuthorizationOutcome.ACQUIRED,
            2: EntryAuthorizationOutcome.RESUMED,
            3: EntryAuthorizationOutcome.REENTERED,
            4: EntryAuthorizationOutcome.COMPLETED,
        }
        if result not in outcomes:
            raise RuntimeError("entry authorization failed")
        return outcomes[result]

    async def renew(self, request: EntryAuthorizationRequest) -> EntryAttemptRenewOutcome:
        keys, args = self._keys_and_args(request)
        result = await self.redis.eval(_RENEW_SCRIPT, 4, *keys, *args)
        if result == -1:
            raise RuntimeError("entry authorization state is malformed")
        outcomes = {
            -3: EntryAttemptRenewOutcome.MISSING,
            -2: EntryAttemptRenewOutcome.NOT_OWNER,
            0: EntryAttemptRenewOutcome.BUSY,
            1: EntryAttemptRenewOutcome.RENEWED,
        }
        if result not in outcomes:
            raise RuntimeError("entry authorization renewal failed")
        return outcomes[result]

    async def release(self, request: EntryAuthorizationRequest) -> EntryAttemptReleaseOutcome:
        _, args = self._keys_and_args(request)
        result = await self.redis.eval(
            _RELEASE_SCRIPT, 2, request.decision.redis_key, request.attempt_key, *args,
        )
        if result == -1:
            raise RuntimeError("entry authorization state is malformed")
        outcomes = {
            -3: EntryAttemptReleaseOutcome.MISSING,
            0: EntryAttemptReleaseOutcome.BUSY,
            1: EntryAttemptReleaseOutcome.RELEASED,
        }
        if result not in outcomes:
            raise RuntimeError("entry authorization release failed")
        return outcomes[result]

    async def complete(self, request: EntryAuthorizationRequest) -> EntryAttemptCompleteOutcome:
        _, args = self._keys_and_args(request)
        result = await self.redis.eval(
            _COMPLETE_SCRIPT, 2, request.decision.redis_key, request.attempt_key, *args,
        )
        if result == -1:
            raise RuntimeError("entry authorization state is malformed")
        outcomes = {
            -3: EntryAttemptCompleteOutcome.MISSING,
            0: EntryAttemptCompleteOutcome.BUSY,
            1: EntryAttemptCompleteOutcome.COMPLETED,
            2: EntryAttemptCompleteOutcome.ALREADY_COMPLETED,
        }
        if result not in outcomes:
            raise RuntimeError("entry authorization completion failed")
        return outcomes[result]

    def _keys_and_args(
        self, request: EntryAuthorizationRequest,
    ) -> tuple[tuple[str, ...], tuple[Any, ...]]:
        if not isinstance(request, EntryAuthorizationRequest):
            raise ValueError("entry authorization request is invalid")
        if request.engine is OwnershipEngine.STREAM:
            stream_args = (
                request.subscription_fingerprint,
                request.leader_generation,
                request.transition_token,
                request.epoch,
                request.lease_token,
            )
        else:
            stream_args = ("", "", "", 0, "")
        keys = (
            request.route_scope.redis_key,
            request.route_lease_key,
            request.decision.redis_key,
            request.attempt_key,
        )
        args = (
            request.decision.account_id,
            request.decision.bot_id,
            request.decision.category_user_id,
            request.decision.product_id,
            request.decision.timeframe,
            request.decision.phase,
            *stream_args,
            request.engine.value,
            request.decision.candle_start,
            request.decision_token,
            request.attempt_token,
            self.decision_ttl_seconds,
            self.attempt_ttl_seconds,
        )
        return keys, args


class EntryAuthorizationSession:
    """Stateful execution adapter that keeps one authorized attempt alive."""

    _AUTHORIZED_OUTCOMES = frozenset({
        EntryAuthorizationOutcome.ACQUIRED,
        EntryAuthorizationOutcome.RESUMED,
        EntryAuthorizationOutcome.REENTERED,
    })

    def __init__(
        self,
        authorizer: Any,
        request: EntryAuthorizationRequest,
        *,
        renewal_interval_seconds: float | None = None,
    ) -> None:
        required = ("authorize", "renew", "release", "complete")
        if any(not callable(getattr(authorizer, name, None)) for name in required):
            raise ValueError("entry authorization session authorizer is invalid")
        if not isinstance(request, EntryAuthorizationRequest):
            raise ValueError("entry authorization session request is invalid")
        interval = renewal_interval_seconds
        authorizer_ttl = getattr(authorizer, "attempt_ttl_seconds", 120)
        max_interval = (
            float(authorizer_ttl) / 3.0
            if isinstance(authorizer_ttl, int)
            and not isinstance(authorizer_ttl, bool)
            and authorizer_ttl > 0
            else 40.0
        )
        if interval is None:
            interval = max(1.0, max_interval)
        if (
            not isinstance(interval, (int, float))
            or isinstance(interval, bool)
            or not 0 < float(interval) <= max_interval
        ):
            raise ValueError("entry authorization renewal interval is invalid")
        self.authorizer = authorizer
        self.request = request
        self.renewal_interval_seconds = float(interval)
        self.authorized = False
        self.submission_started = False
        self.renewal_lost = False
        self._renewal_task: asyncio.Task | None = None

    @property
    def stable_order_identity(self) -> str:
        return self.request.decision.stable_order_identity

    def matches_scope(
        self,
        account_id: int,
        bot_id: int,
        category_user_id: int,
        product_id: str,
        phase: str | None = None,
    ) -> bool:
        decision = self.request.decision
        phase_match = decision.phase == phase if phase is not None else True
        return (
            decision.account_id == account_id
            and decision.bot_id == bot_id
            and decision.category_user_id == category_user_id
            and decision.product_id == product_id
            and phase_match
        )

    async def authorize(self) -> EntryAuthorizationOutcome:
        outcome = await self.authorizer.authorize(self.request)
        self.authorized = outcome in self._AUTHORIZED_OUTCOMES
        return outcome

    def start_renewal(self) -> None:
        if not self.authorized or self._renewal_task is not None:
            raise RuntimeError("entry authorization renewal cannot start")
        self._renewal_task = asyncio.create_task(
            self._renew_loop(),
            name=f"entry-attempt-renew-{self.request.decision.bot_id}",
        )

    async def ensure_active(self) -> bool:
        if not self.authorized or self.renewal_lost:
            return False
        try:
            outcome = await self.authorizer.renew(self.request)
        except Exception:
            self.renewal_lost = True
            logger.error("Entry authorization renewal failed", exc_info=True)
            return False
        if outcome is not EntryAttemptRenewOutcome.RENEWED:
            self.renewal_lost = True
            return False
        return True

    def mark_submission_started(self) -> None:
        if not self.authorized or self.renewal_lost or self.submission_started:
            raise RuntimeError("entry authorization is not active for submission")
        self.submission_started = True

    async def begin_submission(self) -> None:
        if not await self.ensure_active():
            raise RuntimeError("entry authorization was lost before exchange submission")
        self.mark_submission_started()

    async def release_pre_submit(self) -> EntryAttemptReleaseOutcome | None:
        if not self.authorized or self.submission_started:
            return None
        outcome = await asyncio.shield(self.authorizer.release(self.request))
        self.authorized = False
        return outcome

    async def complete_booked(self) -> EntryAttemptCompleteOutcome:
        if not self.submission_started:
            raise RuntimeError("entry authorization cannot complete before submission")
        outcome = await self.authorizer.complete(self.request)
        if outcome in (
            EntryAttemptCompleteOutcome.COMPLETED,
            EntryAttemptCompleteOutcome.ALREADY_COMPLETED,
        ):
            self.authorized = False
        return outcome

    async def finish_booked(self) -> EntryAttemptCompleteOutcome | None:
        """Stop renewal and terminally complete without invalidating a booked order."""
        await self.stop_renewal()
        try:
            outcome = await self.complete_booked()
        except Exception:
            logger.critical("Booked entry authorization completion failed", exc_info=True)
            return None
        if outcome not in (
            EntryAttemptCompleteOutcome.COMPLETED,
            EntryAttemptCompleteOutcome.ALREADY_COMPLETED,
        ):
            logger.critical("Booked entry could not complete its authorization: %s", outcome.value)
        return outcome

    async def stop_renewal(self) -> None:
        task = self._renewal_task
        self._renewal_task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _renew_loop(self) -> None:
        while True:
            if not await self.ensure_active():
                logger.error(
                    "Entry authorization renewal was lost for account=%s bot=%s product=%s",
                    self.request.decision.account_id,
                    self.request.decision.bot_id,
                    self.request.decision.product_id,
                )
                return
            await asyncio.sleep(self.renewal_interval_seconds)


def build_rest_entry_authorization_session(
    authorizer: Any,
    exchange: Any,
    decision: ExecutionDecision,
) -> EntryAuthorizationSession | None:
    """Build the process-shared REST attempt session for stable-order exchanges."""
    if not bool(getattr(exchange, "supports_stable_order_identity", False)):
        return None
    if not isinstance(authorizer, FinalEntryAuthorizer):
        raise RuntimeError("stable-order exchange is missing the process-owned entry authorizer")
    if not isinstance(decision, ExecutionDecision):
        raise ValueError("REST entry authorization decision is invalid")
    return EntryAuthorizationSession(
        authorizer,
        EntryAuthorizationRequest(
            decision=decision,
            engine=OwnershipEngine.REST,
            decision_token=decision.stable_order_identity,
            attempt_token=str(uuid4()),
        ),
    )


def build_stream_phase_authorization_session(
    authorizer: Any,
    exchange: Any,
    decision: ExecutionDecision,
    fence: Any,
) -> EntryAuthorizationSession | None:
    """Build a stream attempt session for an existing-position phase (DCA/TP).

    This is a thin, explicit wrapper around the generic stream authorization
    builder. It exists so call sites for safety/take-profit phases are
    self-documenting and can be distinguished from base-order entry attempts.
    """
    if decision.phase not in ("safety_order", "take_profit"):
        raise ValueError("stream phase authorization only supports safety_order and take_profit")
    return build_stream_entry_authorization_session(authorizer, exchange, decision, fence)


def build_stream_entry_authorization_session(
    authorizer: Any,
    exchange: Any,
    decision: ExecutionDecision,
    fence: Any,
) -> EntryAuthorizationSession | None:
    """Build a stream attempt session from the controller's exact live route fence."""
    if not bool(getattr(exchange, "supports_stable_order_identity", False)):
        return None
    if not isinstance(authorizer, FinalEntryAuthorizer):
        raise RuntimeError("stable-order exchange is missing the process-owned entry authorizer")
    if not isinstance(decision, ExecutionDecision):
        raise ValueError("stream entry authorization decision is invalid")
    from app.market_stream.route_ownership_controller import StreamRouteFence

    if not isinstance(fence, StreamRouteFence):
        raise ValueError("stream entry authorization fence is invalid")
    request = EntryAuthorizationRequest(
        decision=decision,
        engine=OwnershipEngine.STREAM,
        decision_token=decision.stable_order_identity,
        attempt_token=str(uuid4()),
        epoch=fence.epoch,
        subscription_fingerprint=fence.subscription_fingerprint,
        leader_generation=fence.leader_generation,
        transition_token=fence.transition_token,
        lease_token=fence.lease_token,
    )
    if request.route_scope != fence.scope:
        raise ValueError("stream entry authorization scope does not match its live fence")
    return EntryAuthorizationSession(authorizer, request)
