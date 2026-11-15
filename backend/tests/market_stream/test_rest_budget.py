import asyncio
import time
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.asyncio import Redis

from app.market_stream.rest_budget import StreamRestRequestBudget


@pytest.mark.asyncio
async def test_shared_budget_spaces_background_requests_and_caps_combined_minute():
    now = 0.0
    reservations = []

    async def advance(delay):
        nonlocal now
        now += delay

    budget = StreamRestRequestBudget(
        max_requests_per_minute=3,
        min_interval_seconds=1,
        clock=lambda: now,
        sleep=advance,
    )

    for owner in ("repair", "parity", "repair", "parity"):
        await budget.reserve_request(owner)
        reservations.append((owner, now))

    assert reservations == [
        ("repair", 0.0),
        ("parity", 1.0),
        ("repair", 2.0),
        ("parity", 61.0),
    ]
    assert budget.snapshot()["total_requests"] == 4
    assert budget.snapshot()["requests_by_owner"] == {"canonical": 0, "parity": 2, "repair": 2, "replay": 0}


@pytest.mark.asyncio
async def test_budget_rejects_unknown_owner_without_consuming_capacity():
    sleep = AsyncMock()
    budget = StreamRestRequestBudget(sleep=sleep)

    with pytest.raises(ValueError, match="owner"):
        await budget.reserve_request("bot-17")

    assert budget.snapshot()["total_requests"] == 0
    sleep.assert_not_awaited()


def test_budget_allows_an_idle_owner_lane_to_preserve_authoritative_capacity():
    budget = StreamRestRequestBudget(
        max_requests_per_minute=5,
        repair_requests_per_minute=0,
        canonical_requests_per_minute=4,
        parity_requests_per_minute=1,
    )

    assert budget.snapshot()["owner_limits"] == {"repair": 0, "canonical": 4, "parity": 1, "replay": 0}


def test_default_stream_budget_leaves_headroom_below_prior_production_cap():
    budget = StreamRestRequestBudget()

    assert budget.max_requests_per_minute == 15
    assert budget.snapshot()["owner_limits"] == {"repair": 8, "canonical": 0, "parity": 7, "replay": 0}


@pytest.mark.asyncio
async def test_independent_stream_budgets_share_atomic_redis_cap_and_spacing(real_market_stream_redis):
    from app.market_stream.rest_budget import SharedRedisRestRequestCoordinator

    # The fixture uses a Unix socket, so create a separate client with the same socket settings.
    connection_kwargs = real_market_stream_redis.connection_pool.connection_kwargs
    second_connection = Redis(
        unix_socket_path=connection_kwargs["path"],
        decode_responses=True,
    )
    first = SharedRedisRestRequestCoordinator(
        real_market_stream_redis, max_requests_per_minute=2, min_interval_seconds=0.05,
        key_prefix="test:cross-process-rest-budget",
    )
    second = SharedRedisRestRequestCoordinator(
        second_connection, max_requests_per_minute=2, min_interval_seconds=0.05,
        key_prefix="test:cross-process-rest-budget",
    )
    first_budget = StreamRestRequestBudget(
        max_requests_per_minute=10,
        min_interval_seconds=0.001,
        repair_requests_per_minute=10,
        canonical_requests_per_minute=0,
        parity_requests_per_minute=0,
        shared_coordinator=first,
    )
    second_budget = StreamRestRequestBudget(
        max_requests_per_minute=10,
        min_interval_seconds=0.001,
        repair_requests_per_minute=10,
        canonical_requests_per_minute=0,
        parity_requests_per_minute=0,
        shared_coordinator=second,
    )

    try:
        await asyncio.gather(first_budget.reserve_request("repair"), second_budget.reserve_request("repair"))
        assert first_budget.snapshot()["owner_limits"]["repair"] == 10
        assert second_budget.snapshot()["owner_limits"]["repair"] == 10
        records = await real_market_stream_redis.zrange(
            "test:cross-process-rest-budget:requests", 0, -1, withscores=True
        )
        assert len(records) == 2
        assert records[1][1] - records[0][1] >= 50
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(first_budget.reserve_request("repair"), timeout=0.02)
        assert await real_market_stream_redis.zcard("test:cross-process-rest-budget:requests") == 2
    finally:
        await second_connection.aclose()


@pytest.mark.asyncio
async def test_shared_redis_coordinator_fails_closed_when_redis_is_unavailable():
    from app.market_stream.rest_budget import SharedRedisRestRequestCoordinator

    class FailedRedis:
        async def eval(self, *_args, **_kwargs):
            raise RedisConnectionError("redis unavailable")

    coordinator = SharedRedisRestRequestCoordinator(
        FailedRedis(), max_requests_per_minute=48, min_interval_seconds=1.25,
    )
    budget = StreamRestRequestBudget(shared_coordinator=coordinator)

    with pytest.raises(RedisConnectionError, match="unavailable"):
        await budget.reserve_request("repair")


@pytest.mark.asyncio
async def test_shared_redis_429_cooldown_blocks_the_other_consumer(real_market_stream_redis):
    from app.market_stream.rest_budget import SharedRedisRestRequestCoordinator

    first = SharedRedisRestRequestCoordinator(
        real_market_stream_redis,
        max_requests_per_minute=48,
        min_interval_seconds=0.001,
        rate_limit_cooldown_seconds=0.2,
        key_prefix="test:shared-rest-cooldown",
    )
    second = SharedRedisRestRequestCoordinator(
        real_market_stream_redis,
        max_requests_per_minute=48,
        min_interval_seconds=0.001,
        rate_limit_cooldown_seconds=0.2,
        key_prefix="test:shared-rest-cooldown",
    )
    budget = StreamRestRequestBudget(shared_coordinator=first)

    budget.record_rate_limit()
    await asyncio.sleep(0.01)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(second.reserve_request(), timeout=0.03)
    assert await real_market_stream_redis.zcard("test:shared-rest-cooldown:requests") == 0


@pytest.mark.asyncio
async def test_coinbase_rate_limit_feedback_pauses_and_reduces_shared_capacity():
    now = 0.0
    waits = []

    async def advance(delay):
        nonlocal now
        waits.append(delay)
        now += delay

    budget = StreamRestRequestBudget(
        max_requests_per_minute=15,
        min_requests_per_minute=5,
        rate_limit_cooldown_seconds=30,
        recovery_interval_seconds=600,
        clock=lambda: now,
        sleep=advance,
    )

    budget.record_rate_limit()
    throttled = budget.snapshot()

    assert throttled["effective_max_requests_per_minute"] == 12
    assert throttled["rate_limit_events"] == 1
    assert throttled["cooldown_remaining_seconds"] == 30

    await budget.reserve_request("repair")

    assert waits == [1.0] * 30
    assert now == 30

    now = 630
    assert budget.snapshot()["effective_max_requests_per_minute"] == 13


def test_repeated_coinbase_rate_limits_reduce_capacity_but_keep_bounded_breadth():
    now = 0.0
    budget = StreamRestRequestBudget(
        max_requests_per_minute=15,
        min_requests_per_minute=5,
        clock=lambda: now,
    )

    for _ in range(10):
        budget.record_rate_limit()

    snapshot = budget.snapshot()

    assert snapshot["effective_max_requests_per_minute"] == 5
    assert snapshot["rate_limit_events"] == 10


def test_budget_rebalances_owner_limits_without_changing_global_cap():
    budget = StreamRestRequestBudget(max_requests_per_minute=20)

    budget.set_owner_limits(repair=20, parity=0)
    assert budget.snapshot()["owner_limits"] == {"repair": 20, "canonical": 0, "parity": 0, "replay": 0}
    assert budget.snapshot()["max_requests_per_minute"] == 20

    budget.set_owner_limits(repair=0, parity=20)
    assert budget.snapshot()["owner_limits"] == {"repair": 0, "canonical": 0, "parity": 20, "replay": 0}

    with pytest.raises(ValueError, match="owner limits"):
        budget.set_owner_limits(repair=20, parity=1)
    with pytest.raises(ValueError, match="owner limits"):
        budget.set_owner_limits(repair=0, parity=0)


@pytest.mark.asyncio
async def test_rebalancing_does_not_reset_consumed_global_capacity():
    now = 0.0

    async def advance(delay):
        nonlocal now
        now += delay

    budget = StreamRestRequestBudget(
        max_requests_per_minute=3,
        min_interval_seconds=0.001,
        clock=lambda: now,
        sleep=advance,
    )
    budget.set_owner_limits(repair=3, parity=0)
    await budget.reserve_request("repair")
    await budget.reserve_request("repair")
    budget.set_owner_limits(repair=0, parity=3)

    await budget.reserve_request("parity")
    assert now < 60
    await budget.reserve_request("parity")
    assert now == 60


@pytest.mark.asyncio
async def test_budget_enforces_cap_across_fixed_minute_boundary():
    now = 58.0
    reservations = []

    async def advance(delay):
        nonlocal now
        now += delay

    budget = StreamRestRequestBudget(
        max_requests_per_minute=3,
        min_interval_seconds=1,
        clock=lambda: now,
        sleep=advance,
    )
    budget.set_owner_limits(repair=3, parity=0)

    for _ in range(4):
        await budget.reserve_request("repair")
        reservations.append(now)

    assert reservations == [58.0, 59.0, 60.0, 118.0]


@pytest.mark.asyncio
async def test_owner_reallocation_rechecks_waiters_within_spacing_interval():
    now = 0.0
    waits = []

    async def advance(delay):
        nonlocal now
        waits.append(delay)
        now += delay
        budget.set_owner_limits(repair=0, parity=2)

    budget = StreamRestRequestBudget(
        max_requests_per_minute=2,
        min_interval_seconds=1,
        clock=lambda: now,
        sleep=advance,
    )
    await budget.reserve_request("parity")
    await budget.reserve_request("parity")

    assert waits == [1]
    assert budget.snapshot()["requests_by_owner"]["parity"] == 2


@pytest.mark.asyncio
async def test_queued_repair_overflow_releases_lock_for_reserved_parity_capacity():
    now = 0.0
    repair_waiting = asyncio.Event()
    release_repair = asyncio.Event()

    async def advance_or_block(delay):
        nonlocal now
        if delay >= 1:
            repair_waiting.set()
            await release_repair.wait()
            now = 60.0
        else:
            now += delay

    budget = StreamRestRequestBudget(
        max_requests_per_minute=20,
        repair_requests_per_minute=10,
        parity_requests_per_minute=10,
        min_interval_seconds=0.001,
        clock=lambda: now,
        sleep=advance_or_block,
    )
    for _ in range(10):
        await budget.reserve_request("repair")
    overflow = asyncio.create_task(budget.reserve_request("repair"))
    await repair_waiting.wait()

    parity = asyncio.create_task(budget.reserve_request("parity"))
    await asyncio.wait_for(parity, timeout=0.1)

    assert budget.snapshot()["requests_by_owner"]["parity"] == 1
    assert not overflow.done()
    release_repair.set()
    await overflow


@pytest.mark.asyncio
async def test_replay_reservations_use_the_same_global_stream_budget():
    now = 0.0

    async def advance(delay):
        nonlocal now
        now += delay

    budget = StreamRestRequestBudget(
        max_requests_per_minute=3,
        repair_requests_per_minute=1,
        parity_requests_per_minute=1,
        replay_requests_per_minute=1,
        min_interval_seconds=1,
        clock=lambda: now,
        sleep=advance,
    )

    for owner in ("repair", "parity", "replay"):
        await budget.reserve_request(owner)

    assert budget.snapshot()["window_requests"] == 3
    assert budget.snapshot()["requests_by_owner"] == {"repair": 1, "canonical": 0, "parity": 1, "replay": 1}


@pytest.mark.asyncio
async def test_canonical_reservations_share_the_global_stream_cap():
    now = 0.0

    async def advance(delay):
        nonlocal now
        now += delay

    budget = StreamRestRequestBudget(
        max_requests_per_minute=4,
        repair_requests_per_minute=1,
        canonical_requests_per_minute=2,
        parity_requests_per_minute=0,
        replay_requests_per_minute=1,
        min_interval_seconds=1,
        clock=lambda: now,
        sleep=advance,
    )

    for owner in ("canonical", "canonical", "repair", "replay"):
        await budget.reserve_request(owner)

    snapshot = budget.snapshot()
    assert snapshot["window_requests"] == 4
    assert snapshot["requests_by_owner"] == {"repair": 1, "canonical": 2, "parity": 0, "replay": 1}


class TestProportionalRecovery:
    """After a 429 the cut (x0.8) heals additively: step = max(1, cap // 30) per interval (60s)."""

    @staticmethod
    def _budget(clock, **kwargs):
        kwargs.setdefault("max_requests_per_minute", 300)
        return StreamRestRequestBudget(clock=clock, **kwargs)

    @staticmethod
    def _effective(budget):
        return budget.snapshot()["effective_max_requests_per_minute"]

    def test_one_429_at_300_is_fully_recovered_after_six_minutes(self):
        now = [0.0]
        budget = self._budget(lambda: now[0])
        budget.record_rate_limit()
        assert self._effective(budget) == 240
        now[0] = 360
        assert self._effective(budget) == 300

    def test_mid_recovery_adds_ten_per_minute(self):
        now = [0.0]
        budget = self._budget(lambda: now[0])
        budget.record_rate_limit()
        now[0] = 120
        assert self._effective(budget) == 260
        now[0] = 119
        assert self._effective(budget) == 250

    def test_small_cap_steps_by_one(self):
        now = [0.0]
        budget = self._budget(lambda: now[0], max_requests_per_minute=48)
        assert budget.recovery_step == 1
        budget.record_rate_limit()
        assert self._effective(budget) == 38
        now[0] = 180
        assert self._effective(budget) == 41

    def test_default_step_is_proportional_to_the_cap(self):
        assert self._budget(time.monotonic).recovery_step == 10
        assert self._budget(time.monotonic, max_requests_per_minute=59).recovery_step == 1
        assert self._budget(time.monotonic, max_requests_per_minute=60).recovery_step == 2
        assert self._budget(time.monotonic).recovery_interval_seconds == 60

    def test_repeated_429s_compound_from_the_current_limit_and_respect_the_floor(self):
        now = [0.0]
        budget = self._budget(lambda: now[0], min_requests_per_minute=90)
        seen = []
        for _ in range(8):
            budget.record_rate_limit()
            seen.append(self._effective(budget))
        assert seen[:4] == [240, 192, 153, 122]
        assert min(seen) == 90
        assert seen[-1] == 90
        # a hit mid-recovery cuts the recovered value, not the original throttle
        now[0] = 600
        budget2 = self._budget(lambda: now[0])
        budget2.record_rate_limit()
        now[0] = 720
        assert self._effective(budget2) == 260
        budget2.record_rate_limit()
        assert self._effective(budget2) == 208

    def test_recovery_never_exceeds_the_cap(self):
        now = [0.0]
        budget = self._budget(lambda: now[0])
        budget.record_rate_limit()
        now[0] = 1_000_000
        assert self._effective(budget) == 300

    def test_custom_recovery_step_and_interval(self):
        now = [0.0]
        budget = self._budget(lambda: now[0], recovery_step=25, recovery_interval_seconds=30)
        budget.record_rate_limit()
        now[0] = 60
        assert self._effective(budget) == 290

    @pytest.mark.parametrize("bad", [0, -1, True, 2.5])
    def test_invalid_recovery_step_is_rejected(self, bad):
        with pytest.raises(ValueError):
            StreamRestRequestBudget(max_requests_per_minute=300, recovery_step=bad)
