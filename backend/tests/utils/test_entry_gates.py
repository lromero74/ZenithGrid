"""Tests for backend/app/utils/entry_gates.py (min-daily-volume gate)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.utils.entry_gates import (
    ENTRY_GATE_ENFORCE,
    check_min_daily_volume,
    compute_confluence_score,
    effective_confluence_threshold,
    trend_direction,
)


def _exchange(volume=None, error=None):
    exchange = MagicMock()
    if error is not None:
        exchange.get_product_stats = AsyncMock(side_effect=error)
    else:
        exchange.get_product_stats = AsyncMock(return_value={"volume_24h": volume})
    return exchange


@pytest.mark.asyncio
async def test_volume_meets_threshold_passes():
    blocked, reason = await check_min_daily_volume(_exchange(7_000_000), "KAVA-USDC", 6_000_000)
    assert blocked is False
    assert reason == ""


@pytest.mark.asyncio
async def test_volume_below_threshold_blocks():
    blocked, reason = await check_min_daily_volume(_exchange(367_353), "KAVA-USDC", 6_000_000)
    assert blocked is True
    assert "below minimum" in reason
    assert "KAVA-USDC" in reason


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
