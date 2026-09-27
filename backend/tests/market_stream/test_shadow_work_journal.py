import asyncio
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from redis.exceptions import ConnectionError

from app.market_stream.shadow_state import ShadowRoute
from app.market_stream.shadow_work_journal import (
    ShadowPendingWork,
    ShadowWorkJournal,
    ShadowWorkJournalCapacityError,
    shadow_work_journal_key,
)


FINGERPRINT = "a" * 64


def _work(*, account_id=10, bot_id=7, category_user_id=100, candle_start=60):
    return ShadowPendingWork(
        route=ShadowRoute(
            account_id=account_id,
            bot_id=bot_id,
            category_user_id=category_user_id,
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
        ),
        candle_start=candle_start,
        subscription_fingerprint=FINGERPRINT,
    )


def test_pending_work_rejects_unaligned_start_or_invalid_fingerprint():
    with pytest.raises(ValueError, match="aligned"):
        _work(candle_start=61)
    with pytest.raises(ValueError, match="fingerprint"):
        ShadowPendingWork(_work().route, 60, "not-sha256")


def test_journal_keys_require_exact_positive_account_scope():
    assert shadow_work_journal_key(10) == "zenith:market-stream:shadow-work:{account:10}:pending"
    for account_id in (None, 0, -1, True):
        with pytest.raises(ValueError, match="account"):
            shadow_work_journal_key(account_id)


@pytest.mark.asyncio
async def test_pending_account_catalog_accepts_canonical_byte_ids():
    redis = AsyncMock()
    redis.smembers.return_value = {b"10", b"20"}

    assert await ShadowWorkJournal(redis).pending_account_ids() == (10, 20)


@pytest.mark.asyncio
async def test_journal_rejects_malformed_or_cross_account_loaded_payload():
    redis = AsyncMock()
    work = _work(account_id=10)
    redis.eval.return_value = [
        work.work_field,
        work.serialized_payload().replace('"account_id":10', '"account_id":20'),
    ]
    journal = ShadowWorkJournal(redis)

    with pytest.raises(ValueError, match="scope"):
        await journal.load_account(10)


@pytest_asyncio.fixture
async def real_work_redis():
    executable = shutil.which("redis-server")
    if executable is None:
        pytest.skip("redis-server is required for shadow work journal integration tests")
    socket_path = Path("/tmp") / f"zg-shadow-work-{uuid4().hex}.sock"
    process = subprocess.Popen(
        [
            executable,
            "--port", "0",
            "--save", "",
            "--appendonly", "no",
            "--unixsocket", str(socket_path),
            "--unixsocketperm", "700",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    client = Redis(unix_socket_path=str(socket_path), decode_responses=True)
    try:
        for _ in range(100):
            if process.poll() is not None:
                error = process.stdout.read().decode() if process.stdout else ""
                if "Operation not permitted" in error:
                    pytest.skip("sandbox does not permit a local Redis listener")
                raise RuntimeError(f"test Redis server exited during startup: {error}")
            if socket_path.exists():
                try:
                    await client.ping()
                    break
                except ConnectionError:
                    pass
            await asyncio.sleep(0.01)
        else:
            raise RuntimeError("test Redis server did not start")
        yield client
    finally:
        await client.aclose()
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()
        socket_path.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_real_redis_journal_is_idempotent_account_scoped_and_capacity_bounded(real_work_redis):
    journal = ShadowWorkJournal(real_work_redis, max_pending_per_account=1)
    first = _work(account_id=10, bot_id=7)
    # The route field deliberately matches `first`; only the account hash key differs.
    same_user_second_account = _work(account_id=20, bot_id=7)
    different_user_account = _work(account_id=30, bot_id=9, category_user_id=200)

    assert await journal.reserve(first) is True
    assert await journal.reserve(first) is False
    with pytest.raises(ShadowWorkJournalCapacityError):
        await journal.reserve(_work(account_id=10, bot_id=10, candle_start=120))
    assert await journal.reserve(same_user_second_account) is True
    assert await journal.reserve(different_user_account) is True
    assert await journal.load_account(10) == (first,)
    assert await journal.load_account(20) == (same_user_second_account,)
    assert await journal.load_account(30) == (different_user_account,)
    assert await journal.pending_account_ids() == (10, 20, 30)

    assert await journal.acknowledge(same_user_second_account) is True
    assert await journal.acknowledge(same_user_second_account) is False
    assert await journal.load_account(10) == (first,)
    assert await journal.load_account(20) == ()
    assert await journal.load_account(30) == (different_user_account,)
    assert await journal.pending_account_ids() == (10, 30)


@pytest.mark.asyncio
async def test_real_redis_batch_reservation_is_atomic_at_account_capacity(real_work_redis):
    journal = ShadowWorkJournal(real_work_redis, max_pending_per_account=2)
    first = _work(account_id=10, bot_id=7, candle_start=60)
    second = _work(account_id=10, bot_id=8, candle_start=60)
    overflow = _work(account_id=10, bot_id=9, candle_start=60)

    assert (await journal.reserve_many((first, second))).reserved == 2
    assert (await journal.reserve_many((first, second))).reserved == 0
    with pytest.raises(ShadowWorkJournalCapacityError):
        await journal.reserve_many((first, overflow))

    assert await journal.load_account(10) == (first, second)


@pytest.mark.asyncio
async def test_real_redis_reserve_many_skips_conflicting_item_without_poisoning_batch(real_work_redis):
    journal = ShadowWorkJournal(real_work_redis)
    stored = _work(account_id=10, bot_id=7, candle_start=60)
    assert await journal.reserve(stored) is True

    # Same route+candle, different subscription fingerprint -> conflict.
    conflicting = ShadowPendingWork(stored.route, stored.candle_start, "b" * 64)
    other = _work(account_id=10, bot_id=8, candle_start=60)

    result = await journal.reserve_many((conflicting, other))

    assert result.reserved == 1
    assert result.conflicts == (conflicting,)
    # The stored entry for the conflicting field is left untouched.
    assert await journal.load_account(10) == (stored, other)
    assert journal.reserve_conflicts == 1


@pytest.mark.asyncio
async def test_real_redis_all_conflicting_reserve_many_batch_reserves_nothing_without_raising(real_work_redis):
    journal = ShadowWorkJournal(real_work_redis)
    stored_a = _work(account_id=10, bot_id=7, candle_start=60)
    stored_b = _work(account_id=10, bot_id=8, candle_start=60)
    assert await journal.reserve(stored_a) is True
    assert await journal.reserve(stored_b) is True

    conflicting_a = ShadowPendingWork(stored_a.route, 60, "b" * 64)
    conflicting_b = ShadowPendingWork(stored_b.route, 60, "c" * 64)

    result = await journal.reserve_many((conflicting_a, conflicting_b))

    assert result.reserved == 0
    assert set(result.conflicts) == {conflicting_a, conflicting_b}
    assert await journal.load_account(10) == (stored_a, stored_b)


@pytest.mark.asyncio
async def test_real_redis_acknowledge_conflict_is_non_fatal_and_counted(real_work_redis):
    journal = ShadowWorkJournal(real_work_redis)
    stored = _work(account_id=10, bot_id=7, candle_start=60)
    assert await journal.reserve(stored) is True

    conflicting = ShadowPendingWork(stored.route, stored.candle_start, "b" * 64)

    assert await journal.acknowledge(conflicting) is False
    assert journal.acknowledge_conflicts == 1
    # The stored entry is left untouched, not deleted.
    assert await journal.load_account(10) == (stored,)


@pytest.mark.asyncio
async def test_real_redis_empty_account_load_atomically_prunes_stale_catalog_entry(real_work_redis):
    journal = ShadowWorkJournal(real_work_redis)
    work = _work(account_id=10)
    assert await journal.reserve(work) is True
    assert await journal.pending_account_ids() == (10,)

    # Simulate the per-account retention TTL expiring without an acknowledgement.
    await real_work_redis.delete(shadow_work_journal_key(10))

    assert await journal.load_account(10) == ()
    assert await journal.pending_account_ids() == ()


@pytest.mark.asyncio
async def test_real_redis_usage_aggregates_accounts_pending_work_and_memory_without_scope_details(real_work_redis):
    journal = ShadowWorkJournal(real_work_redis)
    await journal.reserve(_work(account_id=10, bot_id=7))
    await journal.reserve(_work(account_id=20, bot_id=7))

    usage = await journal.usage(max_accounts=10)

    assert usage.account_count == 2
    assert usage.pending_work == 2
    assert usage.memory_bytes > 0
    assert not hasattr(usage, "account_ids")


@pytest.mark.asyncio
async def test_usage_fails_closed_before_unbounded_account_sampling():
    redis = AsyncMock()
    redis.smembers.return_value = {"10", "20"}

    with pytest.raises(RuntimeError, match="account sampling capacity"):
        await ShadowWorkJournal(redis).usage(max_accounts=1)

    redis.pipeline.assert_not_called()
