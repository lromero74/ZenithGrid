"""Per-pair REST timing regression tests (blocker-2).

Desired contract (RED-first TDD — these FAIL against the serialized lane):

(1) N concurrent public-REST fetchers proceed in parallel through a bounded
    pool: wall time tracks a single latency, not N x latency.
(2) A stalled per-pair market-data fetch is capped by the pair fetch budget
    and fails OPEN (hold, never an ``error`` result).

Fakes cover HTTP only (httpx.AsyncClient / monitor exchange). The timing
behavior itself — real asyncio.sleep pacing, the real stall, the real
wait_for budget — is never mocked. The pair budget is shrunk via
``create=True`` patching so the test stays fast; the wait itself is real.
"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.cache import api_cache
from app.coinbase_api import public_market_data as pmd


@pytest.fixture(autouse=True)
def _reset_public_rest_lane():
    """Reset module-level REST pacing between tests (pre- and post-fix names)."""
    pmd._last_request_time = 0.0
    pmd._last_physical_request_time = 0.0
    pmd._next_physical_ticket = 0
    pmd._pending_physical_requests.clear()
    if getattr(pmd, "_active_physical_tickets", None) is not None:
        pmd._active_physical_tickets.clear()
    else:  # pre-fix single-lane field
        pmd._active_physical_ticket = None
    pmd._consecutive_priority_requests = 0
    pmd._public_rate_limit_cooldown_until = 0.0
    pmd._priority_request_waiters = 0
    yield
    pmd._pending_physical_requests.clear()
    if getattr(pmd, "_active_physical_tickets", None) is not None:
        pmd._active_physical_tickets.clear()
    else:  # pre-fix single-lane field
        pmd._active_physical_ticket = None


@pytest.fixture(autouse=True)
async def _clear_api_cache():
    await api_cache.clear()
    yield
    await api_cache.clear()


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200
        self.text = "{}"

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class _FakeAsyncClient:
    """Fake HTTP transport: each GET burns a real `latency` of event-loop time."""

    def __init__(self, latency):
        self._latency = latency

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, params=None):
        await asyncio.sleep(self._latency)
        return _FakeResponse({"ok": True, "url": url})


@pytest.mark.asyncio
async def test_concurrent_public_requests_share_bounded_pool():
    """N concurrent fetchers must overlap in flight (wall ~ 1 latency, not N)."""
    count = 4
    latency = 0.5
    # Serialized lane costs count * (latency + 0.2 pacing) ~= 2.8s; a 4-wide
    # pool finishes in ~1.1s (0.2s emission stagger + one latency).
    with patch.object(pmd.httpx, "AsyncClient", new=lambda *a, **k: _FakeAsyncClient(latency)):
        start = time.monotonic()
        results = await asyncio.gather(*[
            pmd._public_request(f"/api/v3/brokerage/market/products/POOL-{i}/ticker")
            for i in range(count)
        ])
        wall = time.monotonic() - start
    assert all(r["ok"] is True for r in results)
    assert wall < 2.0, (
        f"serialized REST lane: {count}x{latency}s fetchers took {wall:.2f}s wall "
        f"(>> single latency {latency}s) — no bounded pool"
    )


@pytest.mark.asyncio
async def test_stalled_pair_fetch_fails_open_within_budget(db_session):
    """A 10s-stalled fetch must not consume the pair task; hold, don't error."""
    from app.monitor import pair_processor

    stall = 10.0
    calls = {"n": 0}

    async def stalled_first_fetch(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            await asyncio.sleep(stall)
        return []

    monitor = MagicMock()
    monitor.get_candles_cached = stalled_first_fetch
    monitor.exchange.get_current_price = AsyncMock(return_value=100.0)
    monitor._previous_indicators_cache = {}

    bot = MagicMock()
    bot.name = "TimingBot"
    bot.strategy_type = "macd_dca"
    bot.strategy_config = {"timeframe": "FIVE_MINUTE"}
    bot.account_id = 10
    bot.id = 1
    bot.user_id = 1

    strategy = MagicMock()
    resolve = AsyncMock(return_value=(strategy, [], None, {"timeframe": "FIVE_MINUTE"}))

    with patch.object(pair_processor, "_resolve_strategy", new=resolve), \
         patch.object(pair_processor, "PAIR_FETCH_BUDGET_SECONDS", 0.5, create=True):
        start = time.monotonic()
        result = await pair_processor.process_bot_pair(monitor, db_session, bot, "ETH-BTC")
        wall = time.monotonic() - start

    assert wall < 5.0 and "error" not in result, (
        f"stalled fetch consumed {wall:.2f}s of pair budget (stall={stall}s) "
        f"and went fail-closed: {result}"
    )
    assert result.get("action") in ("none", "hold"), f"expected fail-open hold, got: {result}"
