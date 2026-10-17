"""Tests for backend/app/utils/entry_gates.py (min-daily-volume gate)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.utils.entry_gates import check_min_daily_volume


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
