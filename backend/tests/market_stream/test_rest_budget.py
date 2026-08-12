import asyncio
from unittest.mock import AsyncMock

import pytest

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
