"""
Tests for the PURE (sync, db-free) TSL/TTP decision helpers in
trading_engine/trailing_stops.py.

These helpers are the single source of truth for the bull-flag R-multiple exit
logic: the live async functions wrap them (adding db.commit), and the perps
backtest calls them directly. The parity test proves the pure helpers and the
async wrappers make identical decisions and identical field mutations.
"""

from types import SimpleNamespace

import pytest
from unittest.mock import AsyncMock, MagicMock

from app.trading_engine.trailing_stops import (
    step_update_trailing_stop_loss,
    step_update_trailing_take_profit,
    step_check_bull_flag_exit,
    update_trailing_stop_loss,
    update_trailing_take_profit,
)


def _pos(
    entry_price=100.0,
    stop_loss=90.0,
    take_profit=120.0,
    tsl_active=True,
    ttp_active=False,
    highest_since_entry=None,
    highest_since_tp=None,
):
    return SimpleNamespace(
        id=1,
        average_buy_price=entry_price,
        entry_stop_loss=stop_loss,
        entry_take_profit_target=take_profit,
        trailing_stop_loss_active=tsl_active,
        trailing_tp_active=ttp_active,
        trailing_stop_loss_price=stop_loss,
        highest_price_since_entry=highest_since_entry or entry_price,
        highest_price_since_tp=highest_since_tp,
        exit_reason=None,
    )


# ── TSL ──────────────────────────────────────────────────────────────────────

class TestStepTSL:
    def test_triggers_sell_at_stop(self):
        pos = _pos(entry_price=100.0, stop_loss=90.0)
        should_sell, reason, changed = step_update_trailing_stop_loss(pos, 89.0)
        assert should_sell is True
        assert changed is True
        assert pos.exit_reason == "trailing_stop_loss"

    def test_trails_up_maintaining_risk_distance(self):
        pos = _pos(entry_price=100.0, stop_loss=90.0)  # risk = 10
        should_sell, reason, changed = step_update_trailing_stop_loss(pos, 115.0)
        assert should_sell is False
        assert changed is True
        assert pos.trailing_stop_loss_price == 105.0  # 115 - 10

    def test_never_trails_down(self):
        pos = _pos(entry_price=100.0, stop_loss=90.0)
        pos.trailing_stop_loss_price = 95.0
        should_sell, reason, changed = step_update_trailing_stop_loss(pos, 100.0)
        assert should_sell is False
        assert changed is False
        assert pos.trailing_stop_loss_price == 95.0  # 100-10=90 < 95, unchanged

    def test_skipped_when_ttp_active(self):
        pos = _pos(ttp_active=True)
        should_sell, reason, changed = step_update_trailing_stop_loss(pos, 85.0)
        assert should_sell is False
        assert changed is False
        assert "TTP active" in reason


# ── TTP ──────────────────────────────────────────────────────────────────────

class TestStepTTP:
    def test_activates_at_2r_target_and_disables_tsl(self):
        # entry 100, stop 90 → risk 10 → 2R target = 120
        pos = _pos(entry_price=100.0, stop_loss=90.0, take_profit=120.0)
        should_sell, reason, changed = step_update_trailing_take_profit(pos, 120.0)
        assert should_sell is False
        assert changed is True
        assert pos.trailing_tp_active is True
        assert pos.trailing_stop_loss_active is False
        assert pos.highest_price_since_tp == 120.0

    def test_does_not_activate_below_target(self):
        pos = _pos(entry_price=100.0, stop_loss=90.0, take_profit=120.0)
        should_sell, reason, changed = step_update_trailing_take_profit(pos, 119.99)
        assert should_sell is False
        assert pos.trailing_tp_active is False

    def test_trails_from_peak_by_risk_distance(self):
        pos = _pos(entry_price=100.0, stop_loss=90.0, take_profit=120.0,
                   ttp_active=True, highest_since_tp=130.0)
        # peak 130, risk 10 → trigger 120; price 119 <= 120 → sell
        should_sell, reason, changed = step_update_trailing_take_profit(pos, 119.0)
        assert should_sell is True
        assert pos.exit_reason == "trailing_take_profit"

    def test_updates_peak(self):
        pos = _pos(entry_price=100.0, stop_loss=90.0, take_profit=120.0,
                   ttp_active=True, highest_since_tp=125.0)
        should_sell, reason, changed = step_update_trailing_take_profit(pos, 135.0)
        assert should_sell is False
        assert changed is True
        assert pos.highest_price_since_tp == 135.0


# ── combined exit ────────────────────────────────────────────────────────────

class TestStepCheckExit:
    def test_ttp_takes_priority(self):
        pos = _pos(entry_price=100.0, stop_loss=90.0, take_profit=120.0,
                   ttp_active=True, highest_since_tp=130.0)
        should_sell, reason, changed = step_check_bull_flag_exit(pos, 119.0)
        assert should_sell is True
        assert "take profit" in reason.lower()

    def test_tsl_when_ttp_inactive(self):
        pos = _pos(entry_price=100.0, stop_loss=90.0, take_profit=120.0)
        should_sell, reason, changed = step_check_bull_flag_exit(pos, 89.0)
        assert should_sell is True
        assert "stop loss" in reason.lower()

    def test_hold_in_range(self):
        pos = _pos(entry_price=100.0, stop_loss=90.0, take_profit=120.0)
        should_sell, reason, changed = step_check_bull_flag_exit(pos, 110.0)
        assert should_sell is False


# ── parity: pure helper == async wrapper ─────────────────────────────────────

class TestParityAsyncVsPure:
    @pytest.mark.asyncio
    async def test_tsl_parity_over_price_path(self):
        """The async wrapper and the pure helper produce identical decisions and
        identical field states across a rising-then-falling price path."""
        prices = [105.0, 115.0, 112.0, 130.0, 119.0]  # trail up, then drop into stop

        async_pos = MagicMock()
        async_pos.id = 1
        async_pos.average_buy_price = 100.0
        async_pos.entry_stop_loss = 90.0
        async_pos.entry_take_profit_target = 120.0
        async_pos.trailing_stop_loss_active = True
        async_pos.trailing_tp_active = False
        async_pos.trailing_stop_loss_price = 90.0
        async_pos.highest_price_since_entry = 100.0
        async_pos.highest_price_since_tp = None
        async_pos.exit_reason = None
        db = AsyncMock()

        pure_pos = _pos(entry_price=100.0, stop_loss=90.0, take_profit=120.0)

        for price in prices:
            a_sell, a_reason = await update_trailing_stop_loss(async_pos, price, db)
            p_sell, p_reason, _ = step_update_trailing_stop_loss(pure_pos, price)
            assert a_sell == p_sell
            assert a_reason == p_reason
            assert async_pos.trailing_stop_loss_price == pure_pos.trailing_stop_loss_price
            assert async_pos.exit_reason == pure_pos.exit_reason
            if a_sell:
                break

    @pytest.mark.asyncio
    async def test_ttp_parity_over_price_path(self):
        prices = [121.0, 130.0, 140.0, 128.0]  # activate, peak, then drop to trigger

        async_pos = MagicMock()
        async_pos.id = 1
        async_pos.average_buy_price = 100.0
        async_pos.entry_stop_loss = 90.0
        async_pos.entry_take_profit_target = 120.0
        async_pos.trailing_stop_loss_active = True
        async_pos.trailing_tp_active = False
        async_pos.trailing_stop_loss_price = 90.0
        async_pos.highest_price_since_entry = 100.0
        async_pos.highest_price_since_tp = None
        async_pos.exit_reason = None
        db = AsyncMock()

        pure_pos = _pos(entry_price=100.0, stop_loss=90.0, take_profit=120.0)

        for price in prices:
            a_sell, a_reason = await update_trailing_take_profit(async_pos, price, db)
            p_sell, p_reason, _ = step_update_trailing_take_profit(pure_pos, price)
            assert a_sell == p_sell
            assert a_reason == p_reason
            assert async_pos.trailing_tp_active == pure_pos.trailing_tp_active
            assert async_pos.trailing_stop_loss_active == pure_pos.trailing_stop_loss_active
            assert async_pos.highest_price_since_tp == pure_pos.highest_price_since_tp
            assert async_pos.exit_reason == pure_pos.exit_reason
            if a_sell:
                break
