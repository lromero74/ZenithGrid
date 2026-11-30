"""Boundary pins for rebalance_planning, chunk C (mutation audit module 4, T-money-audit-m4).

Dust sweep, locked-amount query, and underweight selection. Each boundary is pinned
at the exact edge and one step either side with exact expected numbers.
"""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import app.services.rebalance.rebalance_planning as rp

NOW = datetime(2026, 11, 30, 12, 0, 0)
TARGETS = {"usd_pct": 0.0, "btc_pct": 0.0, "eth_pct": 0.0, "usdc_pct": 0.0}


def _sweep(balances, prices, products, threshold, targets=TARGETS):
    return rp.plan_dust_sweeps(
        all_balances=balances,
        targets=targets,
        prices=prices,
        available_products=products,
        threshold_usd=threshold,
    )


# ---------------------------------------------------------------------------
# get_position_locked_amounts: account and status filters (L371, L372)
# ---------------------------------------------------------------------------

class TestLockedAmountsQueryFilters:
    @pytest.mark.asyncio
    async def test_query_filters_by_this_account_and_open_status_only(self):
        captured = {}

        async def _execute(query):
            captured["sql"] = str(query.compile(compile_kwargs={"literal_binds": True}))
            result = MagicMock()
            result.scalars.return_value.all.return_value = []
            return result

        db = MagicMock()
        db.execute = AsyncMock(side_effect=_execute)
        await rp.get_position_locked_amounts(db, account_id=7)

        sql = captured["sql"]
        assert "account_id = 7" in sql
        assert "status = 'open'" in sql
        assert "!=" not in sql
        assert "<>" not in sql


# ---------------------------------------------------------------------------
# should_dust_sweep: exactly DUST_SWEEP_INTERVAL_DAYS (L402)
# ---------------------------------------------------------------------------

class TestDustSweepIntervalBoundary:
    def _at(self, delta):
        with patch("app.services.rebalance.rebalance_planning.utcnow", return_value=NOW):
            return rp.should_dust_sweep(NOW - delta)

    def test_exactly_interval_ago_is_due(self):
        assert self._at(timedelta(days=rp.DUST_SWEEP_INTERVAL_DAYS)) is True

    def test_one_second_short_of_interval_is_not_due(self):
        assert self._at(timedelta(days=rp.DUST_SWEEP_INTERVAL_DAYS) - timedelta(seconds=1)) is False

    def test_one_second_past_interval_is_due(self):
        assert self._at(timedelta(days=rp.DUST_SWEEP_INTERVAL_DAYS) + timedelta(seconds=1)) is True


# ---------------------------------------------------------------------------
# plan_dust_sweeps: zero portfolio fallback (L435)
# ---------------------------------------------------------------------------

class TestZeroPortfolioFallback:
    def test_zero_target_value_uses_usd_fallback_not_highest_target(self):
        # No target-currency balance: total is 0, so the most-underweight is the
        # USD fallback and the direct BTC pair must NOT be used.
        targets = {"usd_pct": 0.0, "btc_pct": 100.0, "eth_pct": 0.0, "usdc_pct": 0.0}
        out = _sweep({"DOGE": 1000.0}, {"DOGE-USD": 0.5}, {"DOGE-USD", "DOGE-BTC"}, 1.0, targets)
        assert len(out) == 1
        assert out[0]["product_id"] == "DOGE-USD"
        assert out[0]["target_currency"] == "USD"


# ---------------------------------------------------------------------------
# plan_dust_sweeps: underweight ordering (L441) and direct-pair preference (L468)
# ---------------------------------------------------------------------------

class TestUnderweightSelection:
    def test_underweight_btc_selects_direct_btc_pair(self):
        # USD holds 100% but targets 50% USD / 50% BTC, so BTC is the underweight target.
        targets = {"usd_pct": 50.0, "btc_pct": 50.0, "eth_pct": 0.0, "usdc_pct": 0.0}
        out = _sweep(
            {"USD": 100.0, "DOGE": 1000.0},
            {"BTC-USD": 100000.0, "DOGE-USD": 0.5},
            {"DOGE-USD", "DOGE-BTC"},
            1.0,
            targets,
        )
        assert len(out) == 1
        assert out[0]["product_id"] == "DOGE-BTC"
        assert out[0]["target_currency"] == "BTC"


# ---------------------------------------------------------------------------
# plan_dust_sweeps: target coins are never dust (L451 or -> and)
# ---------------------------------------------------------------------------

class TestTargetCoinsNotDust:
    def test_held_btc_is_not_swept_as_dust(self):
        out = _sweep(
            {"BTC": 0.5, "DOGE": 1000.0},
            {"BTC-USD": 100000.0, "DOGE-USD": 0.5},
            {"DOGE-USD", "BTC-USD"},
            1.0,
        )
        assert [s["coin"] for s in out] == ["DOGE"]


# ---------------------------------------------------------------------------
# plan_dust_sweeps: dust USD value (L459) and threshold boundary (L460)
# ---------------------------------------------------------------------------

class TestDustValueAndThreshold:
    def test_usd_value_is_amount_times_price(self):
        out = _sweep({"DOGE": 1000.0}, {"DOGE-USD": 0.5}, {"DOGE-USD"}, 1.0)
        assert out[0]["usd_value"] == 500.0

    def test_value_exactly_at_threshold_is_swept(self):
        out = _sweep({"DOGE": 10.0}, {"DOGE-USD": 0.5}, {"DOGE-USD"}, 5.0)
        assert len(out) == 1
        assert out[0]["usd_value"] == 5.0

    def test_value_one_cent_below_threshold_is_not_swept(self):
        out = _sweep({"DOGE": 10.0}, {"DOGE-USD": 0.5}, {"DOGE-USD"}, 5.01)
        assert out == []

    def test_value_one_cent_above_threshold_is_swept(self):
        out = _sweep({"DOGE": 10.0}, {"DOGE-USD": 0.5}, {"DOGE-USD"}, 4.99)
        assert len(out) == 1
