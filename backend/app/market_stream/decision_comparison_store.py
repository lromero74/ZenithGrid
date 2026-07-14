"""Bounded account-scoped Redis pairing for REST/stream strategy observations."""

import asyncio
from collections.abc import Callable
import json
import logging
import math
from datetime import datetime, timezone
from typing import Any

from app.market_stream.decision_comparison import (
    DecisionComparisonResult,
    StrategyAnalysisObservation,
)
from app.market_stream.shadow_state import ShadowRoute
from app.market_stream.subscriptions import StreamSubscriptionIndex
from app.utils.candle_utils import TIMEFRAME_MAP


DECISION_COMPARISON_PREFIX = "zenith:market-stream:decision-comparison"
DEFAULT_MAX_COMPARISON_RECORDS_PER_ACCOUNT = 2_000
DEFAULT_COMPARISON_RETENTION_SECONDS = 48 * 60 * 60
_COMPARISON_METRIC_FIELDS = (
    "decision_comparisons",
    "decision_matches",
    "decision_divergences",
    "input_mismatches",
    "config_mismatches",
    "prior_mismatches",
    "position_mismatches",
)
logger = logging.getLogger(__name__)


_RECORD_SCRIPT = """
local redis_time = redis.call('TIME')
local now_ms = (tonumber(redis_time[1]) * 1000) + math.floor(tonumber(redis_time[2]) / 1000)
local expires_ms = now_ms + tonumber(ARGV[1])
local expired_pending = redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', now_ms)
for _, field in ipairs(expired_pending) do
    redis.call('HDEL', KEYS[1], field .. ':rest', field .. ':stream')
    redis.call('ZREM', KEYS[2], field)
    local route_field = string.gsub(field, ':start:%d+$', '')
    for _, source in ipairs({'rest', 'stream'}) do
        local latest_key = route_field .. ':' .. source
        if redis.call('HGET', KEYS[6], latest_key) == field then
            redis.call('HDEL', KEYS[6], latest_key)
        end
    end
end
local expired_results = redis.call('ZRANGEBYSCORE', KEYS[4], '-inf', now_ms)
for _, field in ipairs(expired_results) do
    redis.call('HDEL', KEYS[3], field)
    redis.call('ZREM', KEYS[4], field)
end
local result = redis.call('HGET', KEYS[3], ARGV[3])
if result then
    local decoded = cjson.decode(result)
    local fingerprint_field = ARGV[4] .. '_observation_fingerprint'
    if decoded[fingerprint_field] ~= ARGV[6] then
        return {-2}
    end
    return {3, result}
end
local source_field = ARGV[3] .. ':' .. ARGV[4]
local existing = redis.call('HGET', KEYS[1], source_field)
if existing then
    local decoded = cjson.decode(existing)
    if decoded['observation_fingerprint'] ~= ARGV[6] then
        return {-2}
    end
else
    local latest_key = ARGV[7] .. ':' .. ARGV[4]
    local latest_field = redis.call('HGET', KEYS[6], latest_key)
    if latest_field and latest_field ~= ARGV[3] then
        local latest_payload = redis.call('HGET', KEYS[1], latest_field .. ':' .. ARGV[4])
        if not latest_payload then
            redis.call('HDEL', KEYS[6], latest_key)
        else
            local latest_start = tonumber(string.match(latest_field, ':start:(%d+)$'))
            if latest_start and latest_start > tonumber(ARGV[8]) then
                return {4}
            end
            redis.call('HDEL', KEYS[1], latest_field .. ':' .. ARGV[4])
            if redis.call('HEXISTS', KEYS[1], latest_field .. ':rest') == 0
                    and redis.call('HEXISTS', KEYS[1], latest_field .. ':stream') == 0 then
                redis.call('ZREM', KEYS[2], latest_field)
            end
        end
    end
    local logical_exists = redis.call('ZSCORE', KEYS[2], ARGV[3])
    if not logical_exists then
        local total = redis.call('ZCARD', KEYS[2]) + redis.call('ZCARD', KEYS[4])
        if total >= tonumber(ARGV[2]) then
            local oldest = redis.call('ZRANGE', KEYS[4], 0, 0)
            if #oldest == 0 then
                return {-1}
            end
            redis.call('HDEL', KEYS[3], oldest[1])
            redis.call('ZREM', KEYS[4], oldest[1])
        end
    end
    redis.call('HSET', KEYS[1], source_field, ARGV[5])
    redis.call('HSET', KEYS[6], latest_key, ARGV[3])
end
redis.call('ZADD', KEYS[2], expires_ms, ARGV[3])
local peer_source = 'rest'
if ARGV[4] == 'rest' then peer_source = 'stream' end
local peer = redis.call('HGET', KEYS[1], ARGV[3] .. ':' .. peer_source)
for _, key in ipairs(KEYS) do redis.call('PEXPIRE', key, tonumber(ARGV[1])) end
if not peer then
    return {1}
end
local rest_payload = existing or ARGV[5]
local stream_payload = peer
if ARGV[4] == 'stream' then
    rest_payload = peer
    stream_payload = existing or ARGV[5]
end
local rest_ok, rest = pcall(cjson.decode, rest_payload)
local stream_ok, stream = pcall(cjson.decode, stream_payload)
if not rest_ok or not stream_ok or type(rest) ~= 'table' or type(stream) ~= 'table' then
    return {-3}
end
local scope_fields = {'account_id', 'bot_id', 'category_user_id', 'product_id', 'timeframe', 'candle_start'}
for _, field in ipairs(scope_fields) do
    if rest[field] ~= stream[field] then return {-3} end
end
if rest['source'] ~= 'rest' or stream['source'] ~= 'stream' then return {-3} end
local classification = 'decision_match'
local metric_field = 'decision_matches'
if rest['input_fingerprint'] ~= stream['input_fingerprint'] then
    classification = 'input_mismatch'; metric_field = 'input_mismatches'
elseif rest['config_fingerprint'] ~= stream['config_fingerprint'] then
    classification = 'config_mismatch'; metric_field = 'config_mismatches'
elseif rest['prior_fingerprint'] ~= stream['prior_fingerprint'] then
    classification = 'prior_mismatch'; metric_field = 'prior_mismatches'
elseif rest['position_fingerprint'] ~= stream['position_fingerprint'] then
    classification = 'position_mismatch'; metric_field = 'position_mismatches'
elseif rest['decision_fingerprint'] ~= stream['decision_fingerprint'] then
    classification = 'decision_divergence'; metric_field = 'decision_divergences'
end
local result_payload = cjson.encode({
    account_id = rest['account_id'], bot_id = rest['bot_id'],
    category_user_id = rest['category_user_id'], product_id = rest['product_id'],
    timeframe = rest['timeframe'], candle_start = rest['candle_start'],
    classification = classification,
    rest_observation_fingerprint = rest['observation_fingerprint'],
    stream_observation_fingerprint = stream['observation_fingerprint'],
    compared_at_ms = now_ms,
})
redis.call('HDEL', KEYS[1], ARGV[3] .. ':rest', ARGV[3] .. ':stream')
redis.call('ZREM', KEYS[2], ARGV[3])
for _, source in ipairs({'rest', 'stream'}) do
    local latest_key = ARGV[7] .. ':' .. source
    if redis.call('HGET', KEYS[6], latest_key) == ARGV[3] then
        redis.call('HDEL', KEYS[6], latest_key)
    end
end
redis.call('HSET', KEYS[3], ARGV[3], result_payload)
redis.call('ZADD', KEYS[4], expires_ms, ARGV[3])
redis.call('HINCRBY', KEYS[5], 'decision_comparisons', 1)
redis.call('HINCRBY', KEYS[5], metric_field, 1)
for _, key in ipairs(KEYS) do redis.call('PEXPIRE', key, tonumber(ARGV[1])) end
return {2, result_payload}
"""


class DecisionComparisonCapacityError(RuntimeError):
    """An account's comparison evidence allocation is full of unmatched work."""


class BoundedRestDecisionRecorder:
    """Keep comparison Redis latency off the authoritative REST trading path."""

    def __init__(
        self,
        store: Any,
        *,
        worker_count: int = 2,
        max_pending: int = 5_000,
        max_pending_per_account: int | None = None,
        write_timeout_seconds: float = 0.5,
        route_predicate: Callable[[ShadowRoute], bool] | None = None,
    ) -> None:
        if not callable(getattr(store, "record_observation", None)):
            raise ValueError("REST decision recorder requires a comparison store")
        if any(
            not isinstance(value, int) or isinstance(value, bool) or value <= 0
            for value in (worker_count, max_pending)
        ):
            raise ValueError("REST decision recorder limits must be positive integers")
        if max_pending_per_account is None:
            max_pending_per_account = min(100, max_pending)
        if (
            not isinstance(max_pending_per_account, int)
            or isinstance(max_pending_per_account, bool)
            or max_pending_per_account <= 0
        ):
            raise ValueError("REST decision recorder account limit must be a positive integer")
        if not math.isfinite(write_timeout_seconds) or write_timeout_seconds <= 0:
            raise ValueError("REST decision recorder timeout must be positive and finite")
        if route_predicate is not None and not callable(route_predicate):
            raise ValueError("REST decision recorder route predicate must be callable")
        self.store = store
        self.worker_count = worker_count
        self.max_pending_per_account = max_pending_per_account
        self.write_timeout_seconds = write_timeout_seconds
        self.route_predicate = route_predicate or (lambda _route: True)
        self._queue: asyncio.Queue[StrategyAnalysisObservation] = asyncio.Queue(maxsize=max_pending)
        self._tasks: tuple[asyncio.Task, ...] = ()
        self._accepting = False
        self._pending_by_account: dict[int, int] = {}
        self.accepted = 0
        self.completed = 0
        self.failed = 0
        self.overflowed = 0
        self.not_comparable = 0
        self.rejected = 0

    async def start(self) -> bool:
        if self._tasks:
            return False
        self._tasks = tuple(
            asyncio.create_task(self._worker(), name=f"rest-decision-recorder-{index}")
            for index in range(self.worker_count)
        )
        self._accepting = True
        return True

    def submit(self, observation: StrategyAnalysisObservation) -> bool:
        if not isinstance(observation, StrategyAnalysisObservation):
            raise ValueError("REST decision recorder requires a strategy observation")
        if observation.source != "rest":
            raise ValueError("REST decision recorder only accepts REST observations")
        if not self._tasks or not self._accepting:
            self.overflowed += 1
            return False
        if self.route_predicate(observation.route) is not True:
            self.rejected += 1
            return False
        account_id = observation.route.account_id
        if self._pending_by_account.get(account_id, 0) >= self.max_pending_per_account:
            self.overflowed += 1
            return False
        try:
            self._queue.put_nowait(observation)
        except asyncio.QueueFull:
            self.overflowed += 1
            return False
        self._pending_by_account[account_id] = self._pending_by_account.get(account_id, 0) + 1
        self.accepted += 1
        return True

    async def join(self) -> None:
        await self._queue.join()

    def close_admission(self) -> None:
        self._accepting = False

    def record_not_comparable(self) -> None:
        self.not_comparable += 1

    async def stop(self) -> tuple[StrategyAnalysisObservation, ...]:
        self._accepting = False
        tasks, self._tasks = self._tasks, ()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        remaining = []
        while True:
            try:
                observation = self._queue.get_nowait()
                remaining.append(observation)
                account_id = observation.route.account_id
                account_pending = self._pending_by_account.get(account_id, 0) - 1
                if account_pending > 0:
                    self._pending_by_account[account_id] = account_pending
                else:
                    self._pending_by_account.pop(account_id, None)
                self._queue.task_done()
            except asyncio.QueueEmpty:
                break
        return tuple(remaining)

    async def _worker(self) -> None:
        while True:
            observation = await self._queue.get()
            try:
                await asyncio.wait_for(
                    self.store.record_observation(observation),
                    timeout=self.write_timeout_seconds,
                )
                self.completed += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.failed += 1
                logger.warning(
                    "REST decision comparison write failed for account=%s bot=%s product=%s start=%s: %s",
                    observation.route.account_id,
                    observation.route.bot_id,
                    observation.route.product_id,
                    observation.candle_start,
                    exc,
                )
            finally:
                account_id = observation.route.account_id
                account_pending = self._pending_by_account.get(account_id, 0) - 1
                if account_pending > 0:
                    self._pending_by_account[account_id] = account_pending
                else:
                    self._pending_by_account.pop(account_id, None)
                self._queue.task_done()


class ShadowCommittedDecisionObserver:
    """Record comparable stream analysis only after its fenced result commit."""

    def __init__(self, store: Any) -> None:
        if not callable(getattr(store, "record_observation", None)):
            raise ValueError("shadow decision observer requires a comparison store")
        self.store = store
        self.recorded = 0
        self.not_comparable = 0

    async def __call__(self, work: Any, result: Any) -> None:
        fingerprints = getattr(result, "comparison_fingerprints", None)
        if getattr(result, "status", None) != "evaluated" or fingerprints is None:
            self.not_comparable += 1
            return
        if result.route != work.shadow_route or result.candle_start != work.trigger_start:
            raise ValueError("committed shadow comparison scope does not match its work")
        await self.store.record_observation(StrategyAnalysisObservation(
            route=result.route,
            candle_start=result.candle_start,
            source="stream",
            input_fingerprint=fingerprints["input"],
            config_fingerprint=fingerprints["config"],
            prior_fingerprint=fingerprints["prior"],
            position_fingerprint=fingerprints["position"],
            decision_fingerprint=fingerprints["decision"],
            strategy_signals=result.strategy_signals,
            observed_at=result.evaluated_at,
        ))
        self.recorded += 1


class ShadowDecisionComparisonStore:
    def __init__(
        self,
        redis: Any,
        *,
        max_records_per_account: int = DEFAULT_MAX_COMPARISON_RECORDS_PER_ACCOUNT,
        retention_seconds: int = DEFAULT_COMPARISON_RETENTION_SECONDS,
    ) -> None:
        limits = (max_records_per_account, retention_seconds)
        if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in limits):
            raise ValueError("decision comparison store limits must be positive integers")
        self.redis = redis
        self.max_records_per_account = max_records_per_account
        self.retention_ms = retention_seconds * 1000
        self._account_capacities: dict[int, int] = {}
        self._capacities_configured = False
        self._active_routes: frozenset[ShadowRoute] | None = None

    def configure_route_capacities(self, subscription_index: StreamSubscriptionIndex) -> None:
        if not isinstance(subscription_index, StreamSubscriptionIndex):
            raise ValueError("decision comparison capacities require a subscription index")
        active_routes = set()
        for subscription in subscription_index.subscriptions:
            by_product: dict[str, list[str]] = {}
            for product_id, timeframe, _lookback in subscription.evaluation_requirements:
                by_product.setdefault(product_id, []).append(timeframe)
            for product_id, timeframes in by_product.items():
                active_routes.add(ShadowRoute(
                    subscription.account_id,
                    subscription.bot_id,
                    subscription.category_user_id,
                    product_id,
                    min(timeframes, key=TIMEFRAME_MAP.__getitem__),
                ))
        route_counts: dict[int, int] = {}
        for route in active_routes:
            route_counts[route.account_id] = route_counts.get(route.account_id, 0) + 1
        self._account_capacities = {
            account_id: min(self.max_records_per_account, route_count * 2)
            for account_id, route_count in route_counts.items()
        }
        self._capacities_configured = True
        self._active_routes = frozenset(active_routes)

    def accepts_route(self, route: ShadowRoute) -> bool:
        if not isinstance(route, ShadowRoute):
            raise ValueError("decision comparison route admission requires a shadow route")
        return self._active_routes is None or route in self._active_routes

    def comparison_capacity_for_account(self, account_id: int) -> int:
        if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
            raise ValueError("decision comparison capacity requires a positive integer account")
        if self._capacities_configured:
            return self._account_capacities.get(account_id, 0)
        return self.max_records_per_account

    async def record_observation(
        self,
        observation: StrategyAnalysisObservation,
    ) -> DecisionComparisonResult | None:
        if not isinstance(observation, StrategyAnalysisObservation):
            raise ValueError("decision comparison requires a strategy observation")
        if not self.accepts_route(observation.route):
            raise ValueError("decision comparison observation route is not active")
        keys = decision_comparison_keys(observation.route.account_id)
        response = await self.redis.eval(
            _RECORD_SCRIPT,
            6,
            *keys,
            decision_comparison_metrics_key(observation.route.account_id),
            decision_comparison_latest_key(observation.route.account_id),
            self.retention_ms,
            self.comparison_capacity_for_account(observation.route.account_id),
            observation.comparison_field,
            observation.source,
            observation.serialized_payload(),
            observation.observation_fingerprint,
            observation.route.route_field,
            observation.candle_start,
        )
        if not isinstance(response, (list, tuple)) or not response:
            raise ValueError("decision comparison record response is malformed")
        code = response[0]
        if code == -2:
            raise ValueError("decision comparison source conflicts with stored evidence")
        if code == -3:
            raise ValueError("decision comparison peer evidence is malformed or cross-scope")
        if code == -1:
            raise DecisionComparisonCapacityError("decision comparison capacity contains unmatched work")
        if code == 1 and len(response) == 1:
            return None
        if code == 4 and len(response) == 1:
            return None
        if code == 3 and len(response) == 2:
            return _parse_result(response[1], observation.route, observation.candle_start)
        if code != 2 or len(response) != 2:
            raise ValueError("decision comparison record response is malformed")
        return _parse_result(response[1], observation.route, observation.candle_start)

    async def load_result(
        self,
        route: ShadowRoute,
        candle_start: int,
    ) -> DecisionComparisonResult | None:
        if not isinstance(route, ShadowRoute):
            raise ValueError("decision comparison result route is invalid")
        field = f"{route.route_field}:start:{candle_start}"
        _pending, _pending_expiry, results_key, _results_expiry = decision_comparison_keys(route.account_id)
        raw = await self.redis.hget(results_key, field)
        return None if raw is None else _parse_result(raw, route, candle_start)

    async def comparison_telemetry(self, account_ids: tuple[int, ...]) -> dict[str, int]:
        if (
            not isinstance(account_ids, tuple)
            or len(account_ids) != len(set(account_ids))
            or any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in account_ids)
        ):
            raise ValueError("decision comparison telemetry requires unique account scopes")
        totals = {
            **{field: 0 for field in _COMPARISON_METRIC_FIELDS},
            "comparison_pending": 0,
            "comparison_results": 0,
            "comparison_capacity": sum(self.comparison_capacity_for_account(account_id) for account_id in account_ids),
        }
        if not account_ids:
            return totals
        pipeline = self.redis.pipeline(transaction=False)
        for account_id in account_ids:
            pipeline.hmget(decision_comparison_metrics_key(account_id), *_COMPARISON_METRIC_FIELDS)
            _pending, pending_expiry, _results, results_expiry = decision_comparison_keys(account_id)
            pipeline.zcard(pending_expiry)
            pipeline.zcard(results_expiry)
        responses = await pipeline.execute()
        if len(responses) != len(account_ids) * 3:
            raise ValueError("decision comparison telemetry response is malformed")
        for offset in range(0, len(responses), 3):
            values, pending, results = responses[offset:offset + 3]
            if not isinstance(values, (list, tuple)) or len(values) != len(_COMPARISON_METRIC_FIELDS):
                raise ValueError("decision comparison telemetry response is malformed")
            for field, value in zip(_COMPARISON_METRIC_FIELDS, values):
                totals[field] += int(value or 0)
            totals["comparison_pending"] += int(pending or 0)
            totals["comparison_results"] += int(results or 0)
        return totals


def classify_decision_observations(
    rest: StrategyAnalysisObservation,
    stream: StrategyAnalysisObservation,
) -> DecisionComparisonResult:
    if rest.source != "rest" or stream.source != "stream":
        raise ValueError("decision comparison sources are invalid")
    if rest.route != stream.route or rest.candle_start != stream.candle_start:
        raise ValueError("decision comparison observation scope does not match")
    classification = "decision_match"
    for field, mismatch in (
        ("input_fingerprint", "input_mismatch"),
        ("config_fingerprint", "config_mismatch"),
        ("prior_fingerprint", "prior_mismatch"),
        ("position_fingerprint", "position_mismatch"),
        ("decision_fingerprint", "decision_divergence"),
    ):
        if getattr(rest, field) != getattr(stream, field):
            classification = mismatch
            break
    return DecisionComparisonResult(
        route=rest.route,
        candle_start=rest.candle_start,
        classification=classification,
        rest_observation_fingerprint=rest.observation_fingerprint,
        stream_observation_fingerprint=stream.observation_fingerprint,
        compared_at=datetime.now(timezone.utc),
    )


def decision_comparison_keys(account_id: int) -> tuple[str, str, str, str]:
    if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
        raise ValueError("decision comparison keys require a positive integer account")
    prefix = f"{DECISION_COMPARISON_PREFIX}:{{account:{account_id}}}"
    return (
        f"{prefix}:pending",
        f"{prefix}:pending-expiry",
        f"{prefix}:results",
        f"{prefix}:result-expiry",
    )


def decision_comparison_metrics_key(account_id: int) -> str:
    if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
        raise ValueError("decision comparison metrics require a positive integer account")
    return f"{DECISION_COMPARISON_PREFIX}:{{account:{account_id}}}:metrics"


def decision_comparison_latest_key(account_id: int) -> str:
    if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
        raise ValueError("decision comparison latest key requires a positive integer account")
    return f"{DECISION_COMPARISON_PREFIX}:{{account:{account_id}}}:latest"


def _parse_result(raw: Any, expected_route: ShadowRoute, expected_start: int) -> DecisionComparisonResult:
    data = _load_json_object(raw, "decision comparison result")
    expected_keys = {
        "account_id", "bot_id", "category_user_id", "product_id", "timeframe", "candle_start",
        "classification", "rest_observation_fingerprint", "stream_observation_fingerprint", "compared_at_ms",
    }
    if set(data) != expected_keys:
        raise ValueError("stored decision comparison result is malformed")
    try:
        result = DecisionComparisonResult(
            route=ShadowRoute(
                data["account_id"], data["bot_id"], data["category_user_id"],
                data["product_id"], data["timeframe"],
            ),
            candle_start=data["candle_start"],
            classification=data["classification"],
            rest_observation_fingerprint=data["rest_observation_fingerprint"],
            stream_observation_fingerprint=data["stream_observation_fingerprint"],
            compared_at=datetime.fromtimestamp(data["compared_at_ms"] / 1000, timezone.utc),
        )
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError("stored decision comparison result is malformed") from exc
    if result.route != expected_route or result.candle_start != expected_start:
        raise ValueError("stored decision comparison result violates its scope")
    return result


def _load_json_object(raw: Any, label: str) -> dict[str, Any]:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"stored {label} is malformed") from exc
    if not isinstance(data, dict):
        raise ValueError(f"stored {label} is malformed")
    return data
