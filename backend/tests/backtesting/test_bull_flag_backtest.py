"""
Tests for the perps bull-flag backtest engine.

Two layers:
- simulate_perps_deal(): the core leverage P&L + liquidation + R-multiple
  (2R / trailing) exit simulation for ONE deal. All exit thresholds come from
  the shared pure helpers in trailing_stops.py (single source of truth).
- run_bull_flag_backtest(): orchestration over a candle series.
"""

import pytest

from app.backtesting.bull_flag_backtest import (
    simulate_perps_deal,
    run_bull_flag_backtest,
)


def _c(low, high, close, ts=0, open_=None, volume=100.0):
    return {
        "low": low, "high": high, "close": close,
        "open": open_ if open_ is not None else close,
        "volume": volume, "start": ts,
    }


# ── simulate_perps_deal: core P&L + R-engine exits ───────────────────────────

class TestSimulatePerpsDeal:
    def test_trailing_take_profit_after_2r(self):
        """Price runs to 2R+ → TTP activates, peaks at 130, trails by 1R (=10),
        exits at 120 when price drops back. P&L = (120-100)/100 * notional."""
        # entry 100, stop 90 (risk 10), 2R target 120, 5x on 100 margin → notional 500
        candles = [
            _c(low=121, high=130, close=125, ts=1),  # TTP activates, peak 130
            _c(low=119, high=126, close=120, ts=2),  # drops to trigger (120) → exit
        ]
        r = simulate_perps_deal(
            entry_price=100.0, stop_loss=90.0, take_profit_target=120.0,
            candles_after=candles, leverage=5, margin=100.0, fee_pct=0.0,
        )
        assert r.exit_reason == "trailing_take_profit"
        assert r.exit_price == pytest.approx(120.0)
        assert r.pnl_quote == pytest.approx(100.0)  # 0.20 * 500
        assert r.bars_held == 2

    def test_stop_loss_hit(self):
        candles = [_c(low=89, high=101, close=95, ts=1)]
        r = simulate_perps_deal(
            entry_price=100.0, stop_loss=90.0, take_profit_target=120.0,
            candles_after=candles, leverage=5, margin=100.0, fee_pct=0.0,
        )
        assert r.exit_reason == "trailing_stop_loss"
        assert r.exit_price == pytest.approx(90.0)
        assert r.pnl_quote == pytest.approx(-50.0)  # (-10/100) * 500

    def test_liquidation_before_stop_at_high_leverage(self):
        """10x → liquidation ≈ entry*(1-1/10)=90, which is ABOVE a 15% stop (85).
        A drop to 88 liquidates first; loss is capped at the full margin."""
        candles = [_c(low=88, high=101, close=92, ts=1)]
        r = simulate_perps_deal(
            entry_price=100.0, stop_loss=85.0, take_profit_target=130.0,
            candles_after=candles, leverage=10, margin=100.0, fee_pct=0.0,
        )
        assert r.exit_reason == "liquidation"
        assert r.exit_price == pytest.approx(90.0)
        assert r.pnl_quote == pytest.approx(-100.0)  # full margin lost, not more

    def test_leverage_scales_pnl_linearly(self):
        candles = [
            _c(low=121, high=130, close=125, ts=1),
            _c(low=119, high=126, close=120, ts=2),
        ]
        r5 = simulate_perps_deal(
            entry_price=100.0, stop_loss=90.0, take_profit_target=120.0,
            candles_after=candles, leverage=5, margin=100.0, fee_pct=0.0,
        )
        r10 = simulate_perps_deal(
            entry_price=100.0, stop_loss=90.0, take_profit_target=120.0,
            candles_after=candles, leverage=10, margin=100.0, fee_pct=0.0,
        )
        assert r10.pnl_quote == pytest.approx(2 * r5.pnl_quote)

    def test_open_at_end_of_data_closes_at_last_close(self):
        candles = [
            _c(low=99, high=105, close=104, ts=1),
            _c(low=103, high=110, close=108, ts=2),  # never hits 120 or 90
        ]
        r = simulate_perps_deal(
            entry_price=100.0, stop_loss=90.0, take_profit_target=120.0,
            candles_after=candles, leverage=5, margin=100.0, fee_pct=0.0,
        )
        assert r.exit_reason == "end_of_data"
        assert r.exit_price == pytest.approx(108.0)
        assert r.pnl_quote == pytest.approx(40.0)  # (8/100) * 500

    def test_fees_reduce_pnl(self):
        candles = [_c(low=89, high=101, close=95, ts=1)]
        r = simulate_perps_deal(
            entry_price=100.0, stop_loss=90.0, take_profit_target=120.0,
            candles_after=candles, leverage=5, margin=100.0, fee_pct=0.1,
        )
        # base loss -50, minus fees on notional (500) * 0.1% * 2 sides = -1.0
        assert r.pnl_quote == pytest.approx(-51.0)


# ── run_bull_flag_backtest: orchestration ────────────────────────────────────

class TestRunBullFlagBacktest:
    @pytest.mark.asyncio
    async def test_no_pattern_no_trades(self, monkeypatch):
        """When the detector never finds a pattern, no deals open."""
        import app.backtesting.bull_flag_backtest as mod
        monkeypatch.setattr(mod, "detect_bull_flag_pattern", lambda candles, config: (None, "no pattern"))
        candles = [_c(low=100 + i, high=102 + i, close=101 + i, ts=i) for i in range(60)]
        result = await run_bull_flag_backtest(
            strategy_config={}, candles=candles, product_id="BTC-PERP",
            initial_capital=1000.0, leverage=5,
        )
        assert result.num_trades == 0
        assert result.final_capital == pytest.approx(1000.0)

    @pytest.mark.asyncio
    async def test_single_pattern_opens_and_books_one_deal(self, monkeypatch):
        """A detector that fires once opens exactly one deal and books its P&L."""
        import app.backtesting.bull_flag_backtest as mod
        fired = {"done": False}

        def fake_detect(candles, config):
            if fired["done"]:
                return (None, "already fired")
            fired["done"] = True
            return ({
                "entry_price": 100.0, "stop_loss": 90.0,
                "take_profit_target": 120.0, "risk": 10.0,
            }, None)

        monkeypatch.setattr(mod, "detect_bull_flag_pattern", fake_detect)
        # Flat-ish lead-in, then a runup that hits TTP and trails out.
        candles = [_c(low=99, high=101, close=100, ts=i) for i in range(40)]
        candles += [
            _c(low=121, high=130, close=125, ts=40),
            _c(low=119, high=126, close=120, ts=41),
        ]
        result = await run_bull_flag_backtest(
            strategy_config={"fixed_usd_amount": 100.0}, candles=candles,
            product_id="BTC-PERP", initial_capital=1000.0, leverage=5,
        )
        assert result.num_trades == 1
        assert result.num_wins == 1
        assert result.total_profit_quote == pytest.approx(100.0)
        assert result.final_capital == pytest.approx(1100.0)
