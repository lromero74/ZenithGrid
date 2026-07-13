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
        ("parity", 60.0),
    ]
    assert budget.snapshot()["total_requests"] == 4
    assert budget.snapshot()["requests_by_owner"] == {"parity": 2, "repair": 2}


@pytest.mark.asyncio
async def test_budget_rejects_unknown_owner_without_consuming_capacity():
    sleep = AsyncMock()
    budget = StreamRestRequestBudget(sleep=sleep)

    with pytest.raises(ValueError, match="owner"):
        await budget.reserve_request("bot-17")

    assert budget.snapshot()["total_requests"] == 0
    sleep.assert_not_awaited()


def test_budget_rejects_explicit_zero_owner_sublimit():
    with pytest.raises(ValueError, match="sub-budgets"):
        StreamRestRequestBudget(repair_requests_per_minute=0)


@pytest.mark.asyncio
async def test_queued_repair_overflow_releases_lock_for_reserved_parity_capacity():
    now = 0.0
    repair_waiting = asyncio.Event()
    release_repair = asyncio.Event()

    async def advance_or_block(delay):
        nonlocal now
        if delay > 1:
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
