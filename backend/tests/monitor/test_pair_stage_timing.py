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
    latency = 0.15
    # Serialized lane costs count * (latency + 0.2 pacing) ~= 1.4s; a 4-wide
    # pool finishes in ~0.35s (0.2s emission stagger + one latency).
    with patch.object(pmd.httpx, "AsyncClient", new=lambda *a, **k: _FakeAsyncClient(latency)):
        start = time.monotonic()
        results = await asyncio.gather(*[
            pmd._public_request(f"/api/v3/brokerage/market/products/POOL-{i}/ticker")
            for i in range(count)
        ])
        wall = time.monotonic() - start
    assert all(r["ok"] is True for r in results)
    assert wall < 1.0, (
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
    assert result.get("action") == "hold", f"expected fail-open hold, got: {result}"


@pytest.mark.asyncio
async def test_stalled_spread_ticker_bounded_by_small_sub_budget(db_session):
    """A stalled spread ticker must not stack a second full budget behind the
    market-data budget: enrichment-only spread gets its own small sub-budget
    (RED pre-fix: no dedicated spread sub-budget exists)."""
    from app.monitor import pair_processor

    async def stalled_ticker(product_id):
        await asyncio.sleep(3.0)
        return {"bids": [[99.0, 1.0]], "asks": [[101.0, 1.0]]}

    monitor = MagicMock()
    monitor.exchange.get_ticker = stalled_ticker
    monitor._previous_indicators_cache = {}

    bot = MagicMock()
    bot.strategy_type = "market_making"  # needs live spread
    bot.strategy_config = {}
    bot.account_id = 10
    bot.id = 1

    strategy = MagicMock()
    strategy.analyze_signal = AsyncMock(return_value={"action": "hold"})

    # No create=True: pre-fix this attribute does not exist -> AttributeError.
    with patch.object(pair_processor, "SPREAD_TICKER_BUDGET_SECONDS", 0.5):
        start = time.monotonic()
        result = await pair_processor._analyze_signal(
            monitor, MagicMock(), bot, "ETH-USDC", strategy,
            [], 100.0, {}, None, {}, None, True,
        )
        wall = time.monotonic() - start

    assert wall < 2.5, f"stalled spread ticker ate {wall:.2f}s (a second full budget)"
    _, kwargs = strategy.analyze_signal.call_args
    assert kwargs.get("spread_pct") is None, "stalled spread must be skipped, not block"
    assert result == {"action": "hold"}


@pytest.mark.asyncio
async def test_budget_hold_records_decision_observation(db_session):
    """A market-data budget hold must still be visible to decision-observation
    metrics (RED pre-fix: hold returns before any recorder call)."""
    from app.monitor import pair_processor

    async def stalled_first_fetch(*args, **kwargs):
        await asyncio.sleep(10.0)
        return []

    monitor = MagicMock()
    monitor.get_candles_cached = stalled_first_fetch
    monitor.exchange.get_current_price = AsyncMock(return_value=100.0)
    monitor._previous_indicators_cache = {}
    monitor._rest_decision_recorder = MagicMock()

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
        result = await pair_processor.process_bot_pair(monitor, db_session, bot, "ETH-BTC")

    assert result.get("action") == "hold"
    monitor._rest_decision_recorder.record_not_comparable.assert_called_once()


def test_fetch_budget_hold_streak_escalates_and_resets(caplog):
    """Unit: hold streak counts consecutive holds, error-logs on a streak,
    and resets after a successful fetch (sustained stalls must escalate)."""
    from app.monitor import pair_processor

    key = (10, 1, "STREAK-USDC")
    pair_processor._consecutive_fetch_budget_holds.pop(key, None)
    try:
        for i in range(1, pair_processor.FETCH_BUDGET_HOLD_ESCALATION_AFTER):
            assert pair_processor._note_fetch_budget_hold(10, 1, "STREAK-USDC") == i
        assert not [r for r in caplog.records if r.levelname == "ERROR"]
        streak = pair_processor._note_fetch_budget_hold(10, 1, "STREAK-USDC")
        assert streak == pair_processor.FETCH_BUDGET_HOLD_ESCALATION_AFTER
        assert any(
            r.levelname == "ERROR" and "in a row" in r.message
            for r in caplog.records
        ), "sustained fetch-budget holds must escalate to error level"
        pair_processor._reset_fetch_budget_holds(10, 1, "STREAK-USDC")
        assert pair_processor._note_fetch_budget_hold(10, 1, "STREAK-USDC") == 1
    finally:
        pair_processor._consecutive_fetch_budget_holds.pop(key, None)
