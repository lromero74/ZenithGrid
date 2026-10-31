"""Tests for backend/app/utils/entry_gates.py (min-daily-volume gate)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.utils.entry_gates import (
    ENTRY_GATE_ENFORCE,
    check_min_daily_volume,
    check_min_daily_volume_with_audit,
    compute_confluence_score,
    effective_confluence_threshold,
    trend_direction,
    with_volume_gate_audit,
)


def _exchange(quote_volume=None, base_volume=None, error=None):
    exchange = MagicMock()
    if error is not None:
        exchange.get_product_stats = AsyncMock(side_effect=error)
    else:
        stats = {}
        if quote_volume is not None:
            stats["quote_volume_24h"] = quote_volume
        if base_volume is not None:
            stats["volume_24h"] = base_volume
        exchange.get_product_stats = AsyncMock(return_value=stats)
    return exchange


@pytest.mark.asyncio
async def test_volume_meets_threshold_passes():
    blocked, reason = await check_min_daily_volume(
        _exchange(quote_volume=25_643_000, base_volume=367_353_000), "BTC-USDC", 6_000_000
    )
    assert blocked is False
    assert reason == ""


@pytest.mark.asyncio
async def test_btc_like_base_volume_passes_quote_threshold():
    # Live shape: BTC-USDC volume_24h=1706.55 base vs ~139M quote.
    # Thresholds are quote currency (UI: "X USDC/BTC daily volume").
    blocked, _ = await check_min_daily_volume(
        _exchange(quote_volume=139_169_024, base_volume=1706.55), "BTC-USDC", 6_000_000
    )
    assert blocked is False


@pytest.mark.asyncio
async def test_cheap_coin_huge_base_but_tiny_quote_blocks():
    blocked, reason = await check_min_daily_volume(
        _exchange(quote_volume=25_643, base_volume=367_353), "KAVA-USDC", 6_000_000
    )
    assert blocked is True
    assert "below minimum" in reason
    assert "KAVA-USDC" in reason


@pytest.mark.asyncio
async def test_missing_quote_volume_blocks_fail_closed():
    blocked, reason = await check_min_daily_volume(
        _exchange(base_volume=1706.55), "BTC-USDC", 6_000_000
    )
    assert blocked is True
    assert "unavailable" in reason


@pytest.mark.asyncio
async def test_zero_threshold_disables_gate_without_exchange_call():
    exchange = _exchange(0)
    blocked, reason = await check_min_daily_volume(exchange, "KAVA-USDC", 0)
    assert blocked is False
    exchange.get_product_stats.assert_not_awaited()


@pytest.mark.asyncio
async def test_stats_error_blocks_fail_closed():
    blocked, reason = await check_min_daily_volume(
        _exchange(error=RuntimeError("timeout")), "KAVA-USDC", 6_000_000
    )
    assert blocked is True
    assert "unavailable" in reason


@pytest.mark.asyncio
async def test_unreadable_volume_blocks_fail_closed():
    blocked, reason = await check_min_daily_volume(_exchange("n/a"), "KAVA-USDC", 6_000_000)
    assert blocked is True
    assert "unavailable" in reason


@pytest.mark.asyncio
async def test_none_stats_blocks_fail_closed():
    exchange = MagicMock()
    exchange.get_product_stats = AsyncMock(return_value=None)
    blocked, reason = await check_min_daily_volume(exchange, "KAVA-USDC", 6_000_000)
    assert blocked is True
    assert "unavailable" in reason


# ---------------------------------------------------------------------------
# Phase 1: confluence + trend helpers (warn-only telemetry)
# ---------------------------------------------------------------------------

def test_confluence_fraction_over_base_details():
    signal_data = {
        "condition_details": {
            "base_order": [
                {"result": True}, {"result": True}, {"result": False}, {"result": True},
            ]
        }
    }
    score, _ = compute_confluence_score(signal_data)
    assert score == 75.0


def test_confluence_empty_details_unevaluable():
    score, reason = compute_confluence_score({"condition_details": {"base_order": []}})
    assert score is None
    assert reason != ""


def test_confluence_missing_details_unevaluable():
    score, _ = compute_confluence_score({})
    assert score is None


def test_confluence_ai_confidence_path():
    signal_data = {"indicators": {"ai_confidence": 82}}
    score, _ = compute_confluence_score(signal_data)
    assert score == 82.0


def test_confluence_threshold_prefers_min_over_ai():
    config = {"min_confluence_score": 50, "ai_min_confluence_score": 80}
    assert effective_confluence_threshold(config) == 50.0


def test_confluence_threshold_falls_back_to_ai():
    config = {"ai_min_confluence_score": 80}
    assert effective_confluence_threshold(config) == 80.0


def test_confluence_threshold_zero_means_off():
    assert effective_confluence_threshold({}) == 0.0
    assert effective_confluence_threshold({"min_confluence_score": 0}) == 0.0


def test_trend_direction_up_down_flat():
    up = [{"close": 100.0}, {"close": 101.0}, {"close": 102.0}]
    down = [{"close": 102.0}, {"close": 101.0}, {"close": 100.0}]
    flat = [{"close": 100.0}, {"close": 100.0}, {"close": 100.0}]
    assert trend_direction(up) == "up"
    assert trend_direction(down) == "down"
    assert trend_direction(flat) == "flat"


def test_trend_direction_string_closes_and_short_series():
    candles = [{"close": "100.0"}, {"close": "99.5"}]
    assert trend_direction(candles) == "down"
    assert trend_direction([{"close": 100.0}]) == "nodata"
    assert trend_direction([]) == "nodata"


def test_phase1_is_warn_only():
    assert ENTRY_GATE_ENFORCE is False


# ---------------------------------------------------------------------------
# Slice 1: volume-gate audit record (position snapshot)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_with_audit_pass_carries_observed_volume():
    blocked, reason, audit = await check_min_daily_volume_with_audit(
        _exchange(quote_volume=25_643_000, base_volume=367_353_000), "BTC-USDC", 6_000_000
    )
    assert blocked is False
    assert reason == ""
    assert audit["threshold"] == 6_000_000
    assert audit["observed_quote_volume_24h"] == 25_643_000
    assert audit["median_7d_quote_volume"] is None
    assert audit["spread_pct"] is None
    assert audit["enabled"] is True
    assert isinstance(audit["evaluated_at_utc"], str) and audit["evaluated_at_utc"]


@pytest.mark.asyncio
async def test_with_audit_block_carries_observed_volume():
    blocked, reason, audit = await check_min_daily_volume_with_audit(
        _exchange(quote_volume=25_643, base_volume=367_353), "KAVA-USDC", 6_000_000
    )
    assert blocked is True
    assert "KAVA-USDC" in reason
    assert audit["threshold"] == 6_000_000
    assert audit["observed_quote_volume_24h"] == 25_643
    assert audit["enabled"] is True


@pytest.mark.asyncio
async def test_with_audit_disabled_gate_records_not_evaluated():
    blocked, reason, audit = await check_min_daily_volume_with_audit(
        _exchange(quote_volume=25_643_000), "BTC-USDC", 0
    )
    assert blocked is False
    assert audit == {"enabled": False, "note": "not evaluated"}


def test_with_volume_gate_audit_merges_without_touching_config():
    config = {"min_daily_volume": 100.0, "take_profit_percentage": 2.0}
    audit = {"threshold": 100.0, "enabled": True}
    snapshot = with_volume_gate_audit(config, audit)
    assert snapshot["entry_volume_gate"] == audit
    assert snapshot["min_daily_volume"] == 100.0
    assert "entry_volume_gate" not in config


def test_with_volume_gate_audit_defaults_to_not_evaluated():
    assert with_volume_gate_audit({"a": 1}, None)["entry_volume_gate"] == {
        "enabled": False, "note": "not evaluated",
    }
    assert with_volume_gate_audit(None, None)["entry_volume_gate"] == {
        "enabled": False, "note": "not evaluated",
    }


# ---------------------------------------------------------------------------
# Slice 2: robust measure, opt-in (7d median + spread)
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
async def _clear_entry_gate_caches():
    """Median history is cached cluster-wide: isolate each test's view."""
    from app.cache import api_cache

    await api_cache.clear()
    yield
    await api_cache.clear()


def _spike_exchange(*, observed=25_000_000.0, daily_volumes=None, bid=99.0, ask=101.0):
    """Exchange mock: spiky 24h print over flat daily history, 2% spread book."""
    import time

    exchange = _exchange(quote_volume=observed)
    now = int(time.time())
    midnight = now - (now % 86400)
    if daily_volumes is None:
        daily_volumes = [1_000_000.0] * 8
    candles = []
    for i, vol in enumerate(daily_volumes):
        candles.append({
            "start": midnight - (len(daily_volumes) - 1 - i) * 86400,
            "low": 99.0, "high": 101.0, "open": 100.0, "close": 100.0,
            "volume": vol,
        })
    exchange.get_candles = AsyncMock(return_value=candles)
    exchange.get_product_book = AsyncMock(return_value={
        "pricebook": {"bids": [{"price": bid, "size": 1.0}], "asks": [{"price": ask, "size": 1.0}]},
    })
    return exchange


@pytest.mark.asyncio
async def test_spike_blocked_with_median_option_on():
    """Spike (24h high, 7d median low) BLOCKED when the option is on."""
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(daily_volumes=[10_000.0] * 8)
    config = {"min_daily_volume": 6_000_000.0, "volume_gate_use_7d_median": True}
    blocked, reason, audit = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
    assert blocked is True
    assert "median" in reason.lower()
    assert audit["median_7d_quote_volume"] == pytest.approx(10_000.0 * 100.0)
    assert audit["observed_quote_volume_24h"] == 25_000_000.0


@pytest.mark.asyncio
async def test_spike_allowed_with_median_option_off():
    """Same spike ALLOWED with the option off; no candle fetch happens."""
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange()
    config = {"min_daily_volume": 6_000_000.0}
    blocked, _, audit = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
    assert blocked is False
    assert audit["median_7d_quote_volume"] is None
    exchange.get_candles.assert_not_awaited()
    exchange.get_product_book.assert_not_awaited()


@pytest.mark.asyncio
async def test_fewer_than_five_days_blocks_fail_closed():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(daily_volumes=[1_000_000.0] * 4)
    config = {"min_daily_volume": 100.0, "volume_gate_use_7d_median": True}
    blocked, reason, _ = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
    assert blocked is True
    assert "completed daily candles" in reason.lower()


@pytest.mark.asyncio
async def test_spread_above_max_blocks():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(observed=25_000_000.0, bid=99.0, ask=101.0)
    config = {"min_daily_volume": 100.0, "max_entry_spread_pct": 1.0}
    blocked, reason, audit = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
    assert blocked is True
    assert "spread" in reason.lower()
    assert audit["spread_pct"] == pytest.approx(2.0, abs=0.05)


@pytest.mark.asyncio
async def test_spread_below_max_passes():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(observed=25_000_000.0, bid=99.9, ask=100.1)
    config = {"min_daily_volume": 100.0, "max_entry_spread_pct": 1.0}
    blocked, _, audit = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
    assert blocked is False
    assert audit["spread_pct"] == pytest.approx(0.2, abs=0.05)


@pytest.mark.asyncio
async def test_spread_missing_book_blocks_fail_closed():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(observed=25_000_000.0)
    exchange.get_product_book = AsyncMock(return_value={"pricebook": {"bids": [], "asks": []}})
    config = {"min_daily_volume": 100.0, "max_entry_spread_pct": 1.0}
    blocked, reason, _ = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
    assert blocked is True
    assert "bid/ask" in reason.lower()


# ---------------------------------------------------------------------------
# Slice 3: real-money safeguard
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_real_account_without_threshold_blocks_fail_closed():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _exchange(quote_volume=25_643_000)
    blocked, reason, audit = await evaluate_entry_volume_gate(
        exchange, "BTC-USDC", {}, is_paper=False
    )
    assert blocked is True
    assert "real-account bot has no min_daily_volume" in reason
    assert audit["enabled"] is True
    assert isinstance(audit["evaluated_at_utc"], str) and audit["evaluated_at_utc"]


@pytest.mark.asyncio
async def test_real_account_allow_override_passes_without_stats_call():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _exchange(quote_volume=25_643_000)
    config = {"allow_unrestricted_volume": True}
    blocked, _, _ = await evaluate_entry_volume_gate(
        exchange, "BTC-USDC", config, is_paper=False
    )
    assert blocked is False
    exchange.get_product_stats.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_account_with_threshold_uses_normal_gate():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _exchange(quote_volume=25_643_000)
    config = {"min_daily_volume": 6_000_000.0}
    blocked, _, audit = await evaluate_entry_volume_gate(
        exchange, "BTC-USDC", config, is_paper=False
    )
    assert blocked is False
    assert audit["observed_quote_volume_24h"] == 25_643_000


@pytest.mark.asyncio
async def test_paper_account_without_threshold_passes():
    """Paper accounts are unchanged: no threshold needed, no stats call."""
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _exchange(quote_volume=25_643_000)
    blocked, _, _ = await evaluate_entry_volume_gate(
        exchange, "BTC-USDC", {}, is_paper=True
    )
    assert blocked is False
    exchange.get_product_stats.assert_not_awaited()


@pytest.mark.asyncio
async def test_cross_account_isolation_same_product():
    """A paper user's bot is unaffected by a real bot's missing threshold."""
    from app.utils.entry_gates import evaluate_entry_volume_gate

    real_exchange = _exchange(quote_volume=25_643_000)
    paper_exchange = _exchange(quote_volume=25_643_000)
    real_blocked, _, _ = await evaluate_entry_volume_gate(
        real_exchange, "BTC-USDC", {}, is_paper=False
    )
    paper_blocked, _, _ = await evaluate_entry_volume_gate(
        paper_exchange, "BTC-USDC", {}, is_paper=True
    )
    assert real_blocked is True
    assert paper_blocked is False


# ---------------------------------------------------------------------------
# Review follow-up: spread stage runs without a volume threshold
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_spread_only_config_blocks_wide_spread():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(observed=25_643_000, bid=99.0, ask=101.0)
    blocked, reason, audit = await evaluate_entry_volume_gate(
        exchange, "BTC-USDC", {"max_entry_spread_pct": 1.0}
    )
    assert blocked is True
    assert "spread" in reason.lower()
    assert audit["spread_pct"] == pytest.approx(2.0, abs=0.05)
    assert audit["enabled"] is True


@pytest.mark.asyncio
async def test_spread_only_config_allows_tight_spread():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(observed=25_643_000, bid=99.9, ask=100.1)
    blocked, _, audit = await evaluate_entry_volume_gate(
        exchange, "BTC-USDC", {"max_entry_spread_pct": 1.0}
    )
    assert blocked is False
    assert audit["median_7d_quote_volume"] is None
    assert audit["observed_quote_volume_24h"] is None


@pytest.mark.asyncio
async def test_spread_only_config_missing_book_blocks():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(observed=25_643_000)
    exchange.get_product_book = AsyncMock(return_value={"pricebook": {"bids": [], "asks": []}})
    blocked, reason, _ = await evaluate_entry_volume_gate(
        exchange, "BTC-USDC", {"max_entry_spread_pct": 1.0}
    )
    assert blocked is True
    assert "bid/ask" in reason.lower()


@pytest.mark.asyncio
async def test_no_gate_keys_means_no_book_or_stats_calls():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(observed=25_643_000)
    blocked, _, _ = await evaluate_entry_volume_gate(exchange, "BTC-USDC", {})
    assert blocked is False
    exchange.get_product_stats.assert_not_awaited()
    exchange.get_product_book.assert_not_awaited()
    exchange.get_candles.assert_not_awaited()


# ---------------------------------------------------------------------------
# NaN fail-open hardening (Terra BLOCKING): non-finite or negative numbers
# never read as satisfied; invalid config blocks on every account.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_nan_threshold_blocks_real_account():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _exchange(quote_volume=25_643_000)
    for bad in ("nan", float("nan"), float("inf"), float("-inf"), "abc"):
        blocked, reason, audit = await evaluate_entry_volume_gate(
            exchange, "BTC-USDC", {"min_daily_volume": bad}, is_paper=False
        )
        assert blocked is True, bad
        assert "invalid min_daily_volume" in reason, bad
        assert audit["enabled"] is True, bad
        assert isinstance(audit["evaluated_at_utc"], str) and audit["evaluated_at_utc"], bad


@pytest.mark.asyncio
async def test_none_and_zero_threshold_still_mean_unset():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    # No paper flag => safeguard skipped; unset threshold disables the gate
    # with zero exchange calls (real-account + unset still safeguard-blocks,
    # covered by the Slice 3 tests).
    for off in (None, 0, 0.0):
        exchange = _exchange(quote_volume=25_643_000)
        blocked, _, audit = await evaluate_entry_volume_gate(
            exchange, "BTC-USDC", {"min_daily_volume": off}
        )
        assert blocked is False, off
        assert audit == {"enabled": False, "note": "not evaluated"}, off
        exchange.get_product_stats.assert_not_awaited()


@pytest.mark.asyncio
async def test_nan_quote_volume_blocks():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    for bad in ("nan", float("nan"), float("inf"), -5.0):
        exchange = _exchange(quote_volume=bad)
        blocked, reason, audit = await evaluate_entry_volume_gate(
            exchange, "BTC-USDC", {"min_daily_volume": 100.0}
        )
        assert blocked is True, bad
        assert audit["observed_quote_volume_24h"] is None, bad
        assert "unavailable" in reason or "invalid" in reason, bad


@pytest.mark.asyncio
async def test_nan_daily_candle_excluded_from_median():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    vols = [10_000.0] * 6 + [float("nan")] + [10_000.0]
    exchange = _spike_exchange(observed=25_000_000.0, daily_volumes=vols)
    config = {"min_daily_volume": 6_000_000.0, "volume_gate_use_7d_median": True}
    blocked, _, audit = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
    assert blocked is True  # median 1M < 6M even without the poisoned candle
    assert audit["median_7d_quote_volume"] == pytest.approx(10_000.0 * 100.0)


@pytest.mark.asyncio
async def test_all_nan_daily_history_blocks():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    exchange = _spike_exchange(
        observed=25_000_000.0, daily_volumes=[float("nan")] * 8
    )
    config = {"min_daily_volume": 100.0, "volume_gate_use_7d_median": True}
    blocked, reason, _ = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
    assert blocked is True
    assert "completed daily candles" in reason


@pytest.mark.asyncio
async def test_nan_bid_or_ask_blocks_spread():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    for bid, ask in [(float("nan"), 101.0), (99.0, float("nan")), (101.0, 99.0)]:
        exchange = _spike_exchange(observed=25_000_000.0, bid=bid, ask=ask)
        config = {"min_daily_volume": 100.0, "max_entry_spread_pct": 1.0}
        blocked, _, audit = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
        assert blocked is True, (bid, ask)
        assert audit["spread_pct"] is None, (bid, ask)


@pytest.mark.asyncio
async def test_nan_max_spread_blocks():
    from app.utils.entry_gates import evaluate_entry_volume_gate

    for bad in ("nan", float("nan"), "abc"):
        exchange = _spike_exchange(observed=25_000_000.0, bid=99.9, ask=100.1)
        config = {"min_daily_volume": 100.0, "max_entry_spread_pct": bad}
        blocked, reason, _ = await evaluate_entry_volume_gate(exchange, "BTC-USDC", config)
        assert blocked is True, bad
        assert "spread" in reason.lower(), bad
