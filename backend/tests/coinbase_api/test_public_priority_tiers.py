"""Held-position tier for the public Coinbase pacer: exits never wait behind backfill."""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.coinbase_api import public_market_data as pmd

INTERVAL = 0.02


@pytest.fixture(autouse=True)
def fast_pacer(monkeypatch):
    monkeypatch.setattr(pmd, "PUBLIC_REQUEST_MIN_INTERVAL_SECONDS", INTERVAL)
    pmd._last_request_time = 0.0
    pmd._last_physical_request_time = time.monotonic()  # force everything to queue first
    pmd._next_physical_ticket = 0
    pmd._pending_physical_requests.clear()
    pmd._active_physical_tickets.clear()
    pmd._consecutive_priority_requests = 0
    pmd._consecutive_held_requests = 0
    pmd._public_rate_limit_cooldown_until = 0.0
    pmd._priority_request_waiters = 0
    yield
    pmd._consecutive_held_requests = 0


class _Recorder:
    def __init__(self):
        self.order = []
        self.times = {}

    def install(self, monkeypatch):
        rec = self

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url, params=None):
                name = url.rsplit("/", 1)[-1]
                rec.order.append(name)
                rec.times[name] = time.monotonic()
                resp = MagicMock()
                resp.status_code = 200
                resp.raise_for_status.return_value = None
                resp.json.return_value = {"ok": name}
                return resp

        monkeypatch.setattr(pmd.httpx, "AsyncClient", _Client)


@pytest.fixture
def rec(monkeypatch):
    r = _Recorder()
    r.install(monkeypatch)
    return r


def _req(name, **kw):
    return asyncio.ensure_future(pmd._public_request(f"/{name}", **kw))


def _held(name):
    with pmd.held_position_requests():
        return _req(name)


@pytest.mark.asyncio
async def test_held_emits_before_queued_priority_and_ordinary(rec):
    tasks = [_req("P1", priority=True), _req("O1"), _held("H1")]
    await asyncio.sleep(0.005)
    await asyncio.gather(*tasks)
    assert rec.order == ["H1", "P1", "O1"]


@pytest.mark.asyncio
async def test_held_skips_legacy_pre_reservation_tail(rec):
    pmd._last_request_time = time.monotonic() + 5.0  # ordinary callers would sleep ~5s
    started = time.monotonic()
    await asyncio.wait_for(_held("H1"), timeout=0.5)
    assert rec.order == ["H1"]
    assert time.monotonic() - started < 0.5


@pytest.mark.asyncio
async def test_held_still_obeys_rate_limit_cooldown(rec):
    deadline = time.monotonic() + 0.15
    pmd._public_rate_limit_cooldown_until = deadline
    await _held("H1")
    assert rec.times["H1"] >= deadline - 0.001


@pytest.mark.asyncio
async def test_ordinary_keeps_one_in_five_slot_against_priority_without_held(rec):
    tasks = [_req(f"P{i}", priority=True) for i in range(6)] + [_req("O1")]
    await asyncio.sleep(0.005)
    await asyncio.gather(*tasks)
    assert rec.order == ["P0", "P1", "P2", "P3", "O1", "P4", "P5"]


@pytest.mark.asyncio
async def test_held_burst_cap_lets_one_other_request_through(rec, monkeypatch):
    monkeypatch.setattr(pmd, "PUBLIC_REQUEST_MAX_HELD_BURST", 2)
    tasks = [_req("P1", priority=True)] + [_held(f"H{i}") for i in range(4)]
    await asyncio.sleep(0.005)
    await asyncio.gather(*tasks)
    assert rec.order == ["H0", "H1", "P1", "H2", "H3"]


@pytest.mark.asyncio
async def test_held_does_not_consume_priority_burst_budget(rec):
    # 3 priority, then held, then 1 more priority + ordinary: held must not
    # reset or advance the priority burst counter.
    pmd._consecutive_priority_requests = 3
    tasks = [_req("P1", priority=True), _req("O1"), _held("H1")]
    await asyncio.sleep(0.005)
    await asyncio.gather(*tasks)
    assert rec.order == ["H1", "P1", "O1"]


def test_tier_default_is_ordinary_and_resets_after_context_manager():
    assert pmd.public_request_tier.get() == pmd.TIER_ORDINARY
    with pmd.held_position_requests():
        assert pmd.public_request_tier.get() == pmd.TIER_HELD
    assert pmd.public_request_tier.get() == pmd.TIER_ORDINARY


def test_tier_resets_when_body_raises():
    with pytest.raises(RuntimeError):
        with pmd.held_position_requests():
            raise RuntimeError("boom")
    assert pmd.public_request_tier.get() == pmd.TIER_ORDINARY


@pytest.mark.asyncio
async def test_tier_propagates_into_gathered_tasks():
    async def probe():
        return pmd.public_request_tier.get()

    with pmd.held_position_requests():
        got = await asyncio.gather(probe(), probe())
        waited = await asyncio.wait_for(probe(), timeout=1)
    assert got == [pmd.TIER_HELD, pmd.TIER_HELD]
    assert waited == pmd.TIER_HELD


# --- pair-processing site -------------------------------------------------

async def _run_pair(positions):
    from app.monitor import pair_processor as pp

    seen = {}

    async def fake_fetch(*a, **k):
        seen["tier"] = pmd.public_request_tier.get()
        return 0.0, [], {}

    bot = MagicMock(account_id=1, id=2)
    existing = positions[0] if positions else None
    with (
        patch.object(pp, "_resolve_strategy", AsyncMock(return_value=(MagicMock(), positions, existing, {}))),
        patch.object(pp, "_note_stranded_positions"),
        patch.object(pp, "_settle_pair_session", AsyncMock()),
        patch.object(pp, "_fetch_market_data", fake_fetch),
    ):
        result = await pp.process_bot_pair(MagicMock(), AsyncMock(), bot, "ETH-BTC")
    return seen["tier"], result


@pytest.mark.asyncio
async def test_pair_with_open_position_fetches_under_held_tier():
    tier, _ = await _run_pair([MagicMock()])
    assert tier == pmd.TIER_HELD
    assert pmd.public_request_tier.get() == pmd.TIER_ORDINARY


@pytest.mark.asyncio
async def test_entry_only_pair_fetches_under_ordinary_tier():
    tier, _ = await _run_pair([])
    assert tier == pmd.TIER_ORDINARY
