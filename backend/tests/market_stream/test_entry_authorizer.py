import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

from app.market_stream.entry_authorizer import (
    EntryAttemptCompleteOutcome,
    EntryAttemptReleaseOutcome,
    EntryAttemptRenewOutcome,
    EntryAuthorizationOutcome,
    EntryAuthorizationRequest,
    EntryAuthorizationSession,
    FinalEntryAuthorizer,
    build_stream_entry_authorization_session,
)
from app.market_stream.execution_fence import ExecutionDecision
from app.market_stream.route_ownership import (
    OwnershipActivationOutcome,
    OwnershipEngine,
    OwnershipTransitionOutcome,
    RouteOwnershipStore,
    StreamOwnershipLease,
)
from app.market_stream.route_ownership_controller import StreamRouteFence


def _decision(**overrides):
    values = {
        "account_id": 10,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "candle_start": 1_784_067_000,
        "phase": "base_order",
    }
    values.update(overrides)
    return ExecutionDecision(**values)


def _rest_request(**overrides):
    values = {
        "decision": _decision(),
        "engine": OwnershipEngine.REST,
        "decision_token": "decision-1",
        "attempt_token": "attempt-1",
    }
    values.update(overrides)
    return EntryAuthorizationRequest(**values)


async def _wait_until_missing(redis, key, *, timeout_seconds=3.0):
    """Poll until a Redis key expires; exits as soon as expiry is observed."""
    deadline = time.monotonic() + timeout_seconds
    while await redis.exists(key) != 0:
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {key} to expire")
        await asyncio.sleep(0.05)


def _stream_request(**overrides):
    values = {
        "decision": _decision(),
        "engine": OwnershipEngine.STREAM,
        "decision_token": "decision-1",
        "attempt_token": "attempt-1",
        "epoch": 2,
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
        "lease_token": "lease-1",
    }
    values.update(overrides)
    return EntryAuthorizationRequest(**values)


async def _activate_stream(redis, request=None):
    request = request or _stream_request()
    store = RouteOwnershipStore(redis)
    scope = request.route_scope
    transition = {
        "subscription_fingerprint": request.subscription_fingerprint,
        "leader_generation": request.leader_generation,
        "transition_token": request.transition_token,
    }
    await store.initialize_rest(scope)
    await store.begin_stream_transition(scope, **transition)
    await store.activate_stream(scope, epoch=request.epoch, **transition)
    await StreamOwnershipLease(redis, ttl_seconds=30).acquire(
        scope,
        epoch=request.epoch,
        subscription_fingerprint=request.subscription_fingerprint,
        leader_generation=request.leader_generation,
        transition_token=request.transition_token,
        lease_token=request.lease_token,
    )
    return store


@pytest.mark.parametrize(
    "request_factory",
    [
        lambda: _rest_request(engine=OwnershipEngine.DRAINING),
        lambda: _rest_request(engine="rest"),
        lambda: _rest_request(decision_token=""),
        lambda: _rest_request(attempt_token="contains space"),
        lambda: _rest_request(epoch=1),
        lambda: _stream_request(epoch=0),
        lambda: _stream_request(subscription_fingerprint="bad"),
        lambda: _stream_request(leader_generation=""),
        lambda: _stream_request(transition_token="🙂"),
        lambda: _stream_request(lease_token=""),
    ],
)
def test_entry_authorization_request_rejects_invalid_engine_tokens_or_fences(request_factory):
    with pytest.raises(ValueError):
        request_factory()


def test_entry_authorizer_keys_share_exact_account_cluster_slot():
    request = _rest_request()

    assert request.route_scope.account_id == request.decision.account_id
    assert request.attempt_key.endswith(":entry-attempt")
    assert all(
        "{account:10}" in key
        for key in (
            request.route_scope.redis_key,
            request.route_lease_key,
            request.decision.redis_key,
            request.attempt_key,
        )
    )


def test_stream_entry_session_copies_exact_live_route_fence():
    authorizer = FinalEntryAuthorizer(AsyncMock())
    decision = _decision()
    fence = StreamRouteFence(
        scope=_stream_request().route_scope,
        epoch=2,
        subscription_fingerprint="a" * 64,
        leader_generation="leader-1",
        transition_token="transition-1",
        lease_token="lease-1",
    )

    session = build_stream_entry_authorization_session(
        authorizer,
        type("StableExchange", (), {"supports_stable_order_identity": True})(),
        decision,
        fence,
    )

    assert isinstance(session, EntryAuthorizationSession)
    assert session.request.engine is OwnershipEngine.STREAM
    assert session.request.decision_token == decision.stable_order_identity
    assert session.request.epoch == fence.epoch
    assert session.request.subscription_fingerprint == fence.subscription_fingerprint
    assert session.request.leader_generation == fence.leader_generation
    assert session.request.transition_token == fence.transition_token
    assert session.request.lease_token == fence.lease_token


def test_stream_entry_session_rejects_mismatched_fence_and_unstable_exchange():
    authorizer = FinalEntryAuthorizer(AsyncMock())
    decision = _decision()
    mismatched = StreamRouteFence(
        scope=_stream_request(decision=_decision(account_id=11)).route_scope,
        epoch=2,
        subscription_fingerprint="a" * 64,
        leader_generation="leader-1",
        transition_token="transition-1",
        lease_token="lease-1",
    )

    with pytest.raises(ValueError, match="scope"):
        build_stream_entry_authorization_session(
            authorizer,
            type("StableExchange", (), {"supports_stable_order_identity": True})(),
            decision,
            mismatched,
        )
    assert build_stream_entry_authorization_session(authorizer, object(), decision, mismatched) is None


@pytest.mark.parametrize("ttl", [0, -1, True, 1.5, 301])
def test_entry_authorizer_rejects_invalid_attempt_ttl(ttl):
    with pytest.raises(ValueError, match="attempt TTL"):
        FinalEntryAuthorizer(AsyncMock(), attempt_ttl_seconds=ttl)


@pytest.mark.asyncio
async def test_entry_authorizer_maps_explicit_script_outcomes():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 2, 3, 0, 4, -2, 1, 0, -3, -2, 1, 0, -3, 1, 2, 0, -3]
    authorizer = FinalEntryAuthorizer(redis)
    request = _rest_request()

    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.ACQUIRED
    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.RESUMED
    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.REENTERED
    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.BUSY
    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.COMPLETED
    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.NOT_OWNER
    assert await authorizer.renew(request) is EntryAttemptRenewOutcome.RENEWED
    assert await authorizer.renew(request) is EntryAttemptRenewOutcome.BUSY
    assert await authorizer.renew(request) is EntryAttemptRenewOutcome.MISSING
    assert await authorizer.renew(request) is EntryAttemptRenewOutcome.NOT_OWNER
    assert await authorizer.release(request) is EntryAttemptReleaseOutcome.RELEASED
    assert await authorizer.release(request) is EntryAttemptReleaseOutcome.BUSY
    assert await authorizer.release(request) is EntryAttemptReleaseOutcome.MISSING
    assert await authorizer.complete(request) is EntryAttemptCompleteOutcome.COMPLETED
    assert await authorizer.complete(request) is EntryAttemptCompleteOutcome.ALREADY_COMPLETED
    assert await authorizer.complete(request) is EntryAttemptCompleteOutcome.BUSY
    assert await authorizer.complete(request) is EntryAttemptCompleteOutcome.MISSING


@pytest.mark.asyncio
async def test_real_redis_rest_authorization_initializes_owner_and_is_single_flight(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis, attempt_ttl_seconds=30)
    first = _rest_request(attempt_token="attempt-1")
    second = _rest_request(attempt_token="attempt-2")

    first_outcome, second_outcome = await asyncio.gather(
        authorizer.authorize(first), authorizer.authorize(second),
    )

    assert {first_outcome, second_outcome} == {
        EntryAuthorizationOutcome.ACQUIRED,
        EntryAuthorizationOutcome.BUSY,
    }
    record = await RouteOwnershipStore(real_market_stream_redis).load(first.route_scope)
    assert record.engine is OwnershipEngine.REST


@pytest.mark.asyncio
async def test_real_redis_same_attempt_reenters_without_allowing_contender(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis, attempt_ttl_seconds=30)
    request = _rest_request()
    contender = _rest_request(attempt_token="attempt-2")

    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.ACQUIRED
    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.REENTERED
    ttl_before = await real_market_stream_redis.pttl(request.attempt_key)
    assert await authorizer.authorize(contender) is EntryAuthorizationOutcome.BUSY
    assert await real_market_stream_redis.pttl(request.attempt_key) <= ttl_before


@pytest.mark.asyncio
async def test_real_redis_next_candle_is_busy_while_prior_route_attempt_is_active(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    first = _rest_request()
    next_candle = _rest_request(
        decision=_decision(candle_start=1_784_067_060),
        decision_token="decision-2",
        attempt_token="attempt-2",
    )

    assert await authorizer.authorize(first) is EntryAuthorizationOutcome.ACQUIRED
    assert await authorizer.authorize(next_candle) is EntryAuthorizationOutcome.BUSY


@pytest.mark.asyncio
async def test_real_redis_release_allows_new_attempt_to_resume_decision(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    first = _rest_request()
    second = _rest_request(attempt_token="attempt-2")

    assert await authorizer.authorize(first) is EntryAuthorizationOutcome.ACQUIRED
    assert await authorizer.release(first) is EntryAttemptReleaseOutcome.RELEASED
    assert await authorizer.authorize(second) is EntryAuthorizationOutcome.RESUMED


@pytest.mark.asyncio
async def test_real_redis_expired_attempt_allows_resume_and_fences_old_completion(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis, attempt_ttl_seconds=1)
    first = _rest_request()
    second = _rest_request(attempt_token="attempt-2")
    await authorizer.authorize(first)

    initial_ttl = await real_market_stream_redis.pttl(first.attempt_key)
    assert 0 < initial_ttl <= 1000  # authorize arms the real server-side TTL
    assert await real_market_stream_redis.pexpire(first.attempt_key, 200) == 1
    await _wait_until_missing(real_market_stream_redis, first.attempt_key)

    assert await authorizer.authorize(second) is EntryAuthorizationOutcome.RESUMED
    assert await authorizer.complete(first) is EntryAttemptCompleteOutcome.BUSY
    assert await authorizer.complete(second) is EntryAttemptCompleteOutcome.COMPLETED
    assert await authorizer.authorize(second) is EntryAuthorizationOutcome.COMPLETED


@pytest.mark.asyncio
async def test_real_redis_renew_requires_exact_attempt_and_live_owner(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis, attempt_ttl_seconds=2)
    request = _rest_request()
    await authorizer.authorize(request)

    assert await authorizer.renew(
        _rest_request(attempt_token="attempt-2"),
    ) is EntryAttemptRenewOutcome.BUSY
    # Shorten the server-side deadline so the renewal must actually extend it;
    # a renew that failed to refresh the TTL would leave pttl <= 300.
    assert await real_market_stream_redis.pexpire(request.attempt_key, 300) == 1
    assert await authorizer.renew(request) is EntryAttemptRenewOutcome.RENEWED
    assert await real_market_stream_redis.pttl(request.attempt_key) > 1000
    assert await real_market_stream_redis.exists(request.attempt_key) == 1


@pytest.mark.asyncio
async def test_real_redis_renew_does_not_initialize_missing_rest_owner(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    request = _rest_request()

    assert await authorizer.renew(request) is EntryAttemptRenewOutcome.NOT_OWNER
    assert await real_market_stream_redis.exists(request.route_scope.redis_key) == 0


@pytest.mark.asyncio
async def test_real_redis_stream_authorization_requires_exact_owner_and_live_route_lease(
    real_market_stream_redis,
):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    request = _stream_request()

    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.NOT_OWNER
    await _activate_stream(real_market_stream_redis, request)
    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.ACQUIRED
    await authorizer.release(request)
    assert await authorizer.authorize(
        _stream_request(lease_token="lease-2"),
    ) is EntryAuthorizationOutcome.NOT_OWNER
    await real_market_stream_redis.delete(request.route_lease_key)
    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.NOT_OWNER


@pytest.mark.asyncio
async def test_real_redis_stream_finalize_requires_captured_attempt_fences(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    request = _stream_request()
    await _activate_stream(real_market_stream_redis, request)
    assert await authorizer.authorize(request) is EntryAuthorizationOutcome.ACQUIRED

    wrong_epoch = _stream_request(epoch=3)
    wrong_lease = _stream_request(lease_token="lease-2")
    assert await authorizer.release(wrong_epoch) is EntryAttemptReleaseOutcome.BUSY
    assert await authorizer.complete(wrong_lease) is EntryAttemptCompleteOutcome.BUSY
    assert await authorizer.complete(request) is EntryAttemptCompleteOutcome.COMPLETED


@pytest.mark.asyncio
async def test_real_redis_active_rest_attempt_blocks_transition_and_can_renew(real_market_stream_redis):
    request = _rest_request()
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    store = RouteOwnershipStore(real_market_stream_redis)
    await authorizer.authorize(request)
    transition = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }

    assert await store.begin_stream_transition(
        request.route_scope, **transition,
    ) is OwnershipTransitionOutcome.IN_FLIGHT
    assert (await store.load(request.route_scope)).engine is OwnershipEngine.REST
    assert await authorizer.renew(request) is EntryAttemptRenewOutcome.RENEWED
    await authorizer.release(request)
    assert await store.begin_stream_transition(
        request.route_scope, **transition,
    ) is OwnershipTransitionOutcome.STARTED
    assert await store.activate_stream(
        request.route_scope, epoch=2, **transition,
    ) is OwnershipActivationOutcome.ACTIVATED


@pytest.mark.asyncio
async def test_real_redis_malformed_attempt_fails_closed_without_overwrite(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    request = _rest_request()
    await authorizer.authorize(request)
    raw = '{"attempt_token":"attempt-1"}'
    await real_market_stream_redis.set(request.attempt_key, raw, ex=30)

    with pytest.raises(RuntimeError, match="malformed"):
        await authorizer.authorize(request)
    with pytest.raises(RuntimeError, match="malformed"):
        await authorizer.renew(request)

    assert await real_market_stream_redis.get(request.attempt_key) == raw


@pytest.mark.asyncio
async def test_real_redis_authorizer_isolates_same_user_and_different_user_accounts(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    requests = (
        _rest_request(),
        _rest_request(decision=_decision(account_id=11)),
        _rest_request(decision=_decision(account_id=12, category_user_id=8)),
    )

    outcomes = [await authorizer.authorize(request) for request in requests]

    assert outcomes == [EntryAuthorizationOutcome.ACQUIRED] * 3
    assert len({request.attempt_key for request in requests}) == 3

    assert await authorizer.renew(requests[0]) is EntryAttemptRenewOutcome.RENEWED
    assert await authorizer.release(requests[0]) is EntryAttemptReleaseOutcome.RELEASED
    assert await authorizer.complete(requests[1]) is EntryAttemptCompleteOutcome.COMPLETED
    assert await real_market_stream_redis.exists(requests[2].attempt_key) == 1


@pytest.mark.asyncio
async def test_real_redis_cross_scope_decision_or_attempt_fails_closed(real_market_stream_redis):
    authorizer = FinalEntryAuthorizer(real_market_stream_redis)
    request = _rest_request()
    await authorizer.authorize(request)
    decision_raw = await real_market_stream_redis.get(request.decision.redis_key)
    payload = json.loads(decision_raw)
    payload["account_id"] = 11
    cross_scope = json.dumps(payload, separators=(",", ":"))
    await real_market_stream_redis.set(request.decision.redis_key, cross_scope, ex=60)

    with pytest.raises(RuntimeError, match="malformed"):
        await authorizer.authorize(request)

    assert await real_market_stream_redis.get(request.decision.redis_key) == cross_scope


@pytest.mark.asyncio
async def test_entry_authorization_session_renews_and_stops_without_task_leak():
    authorizer = AsyncMock()
    authorizer.authorize.return_value = EntryAuthorizationOutcome.ACQUIRED
    authorizer.renew.return_value = EntryAttemptRenewOutcome.RENEWED
    session = EntryAuthorizationSession(
        authorizer, _rest_request(), renewal_interval_seconds=0.01,
    )

    assert await session.authorize() is EntryAuthorizationOutcome.ACQUIRED
    session.start_renewal()
    await asyncio.sleep(0.025)
    await session.stop_renewal()

    assert authorizer.renew.await_count >= 2
    assert session._renewal_task is None


@pytest.mark.asyncio
async def test_entry_authorization_session_lost_renewal_fails_closed_before_submission():
    authorizer = AsyncMock()
    authorizer.authorize.return_value = EntryAuthorizationOutcome.ACQUIRED
    authorizer.renew.return_value = EntryAttemptRenewOutcome.NOT_OWNER
    session = EntryAuthorizationSession(authorizer, _rest_request(), renewal_interval_seconds=0.01)

    await session.authorize()
    session.start_renewal()
    await asyncio.sleep(0.015)

    assert await session.ensure_active() is False
    with pytest.raises(RuntimeError, match="not active"):
        session.mark_submission_started()
    await session.stop_renewal()


@pytest.mark.asyncio
async def test_entry_authorization_session_never_releases_after_submission_starts():
    authorizer = AsyncMock()
    authorizer.authorize.return_value = EntryAuthorizationOutcome.ACQUIRED
    authorizer.renew.return_value = EntryAttemptRenewOutcome.RENEWED
    session = EntryAuthorizationSession(authorizer, _rest_request(), renewal_interval_seconds=0.01)

    await session.authorize()
    assert await session.ensure_active() is True
    session.mark_submission_started()

    assert await session.release_pre_submit() is None
    authorizer.release.assert_not_awaited()
