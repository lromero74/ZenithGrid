"""Repair scheduling: a live gap that repair cannot heal must not starve warmup."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.gap_repair import RequirementBackfillResult
from app.market_stream.repair_coordination import (
    LIVE_GAP_STUCK_ATTEMPTS,
    PARKED_EXEMPT,
    PARKED_TRANSIENT,
    fillability_verdict,
    rebalance_rest_budget,
    stuck_live_gaps,
    update_unhealed_live_gaps,
)
from app.market_stream.rest_budget import StreamRestRequestBudget
from app.market_stream.supervisor import CoinbaseStreamSupervisor

NOW = datetime(2026, 9, 27, 11, 0, tzinfo=timezone.utc)
STUCK = ("ENS-USD", "FIVE_MINUTE")
OTHER = ("BTC-USD", "FIVE_MINUTE")
WARMING = {(f"W{i}-USD", "FOUR_HOUR"): 200 for i in range(300)}


class _Pipeline:
    def __init__(self, gaps, pending):
        self.gaps, self.pending = gaps, pending

    def get_gap_requirements(self, *, restart_only=False):
        return {} if restart_only else {key: 1 for key in self.gaps}

    def get_repair_requirements(self, *, now=None):
        return dict(self.pending)


class TestUnhealedLiveGaps:
    def test_gap_becomes_stuck_after_consecutive_unhealed_repairs(self):
        unhealed = {}
        for _ in range(LIVE_GAP_STUCK_ATTEMPTS):
            assert stuck_live_gaps(unhealed) == set()
            update_unhealed_live_gaps(unhealed, live_gap_keys={STUCK}, completed={STUCK}, degraded={STUCK})
        assert stuck_live_gaps(unhealed) == {STUCK}

    def test_healed_or_closed_gap_resets(self):
        unhealed = {STUCK: LIVE_GAP_STUCK_ATTEMPTS, OTHER: LIVE_GAP_STUCK_ATTEMPTS}
        update_unhealed_live_gaps(unhealed, live_gap_keys={STUCK}, completed={STUCK}, degraded=set())
        assert unhealed == {}  # STUCK healed, OTHER is no longer a live gap

    def test_errors_and_deferrals_do_not_count_as_unhealed(self):
        unhealed = {}
        update_unhealed_live_gaps(unhealed, live_gap_keys={STUCK}, completed=set(), degraded={STUCK})
        assert unhealed == {}


class TestBudget:
    def _budget(self):
        return StreamRestRequestBudget(max_requests_per_minute=300, min_interval_seconds=0.2)

    def test_stuck_live_gap_releases_budget_to_warmup_boost(self):
        budget = self._budget()
        rebalance_rest_budget(
            budget, _Pipeline({STUCK}, {STUCK: 20, **WARMING}), {}, at=NOW, stuck_live_gap_keys={STUCK},
            canonical_product_count=5, warmup_boost_enabled=True, warmup_canonical_reserve_per_minute=12,
        )
        # 300 - 3 replay - 1 parity - 12 canonical reserve: the rest warms histories.
        assert budget.snapshot()["owner_limits"] == {"repair": 284, "canonical": 12, "parity": 1, "replay": 3}

    def test_warmup_boost_keeps_one_confirmation_request_per_market(self):
        """Quiet minutes are only confirmed by canonical REST requests; starving
        them reopens holes in histories that were already warm."""
        budget = self._budget()
        rebalance_rest_budget(
            budget, _Pipeline(set(), WARMING), {}, at=NOW,
            canonical_product_count=272, warmup_boost_enabled=True, warmup_canonical_reserve_per_minute=12,
        )
        assert budget.snapshot()["owner_limits"] == {"repair": 24, "canonical": 272, "parity": 1, "replay": 3}

    def test_warmup_boost_with_more_markets_than_capacity_keeps_history_repair_alive(self):
        budget = self._budget()
        rebalance_rest_budget(
            budget, _Pipeline(set(), WARMING), {}, at=NOW,
            canonical_product_count=900, warmup_boost_enabled=True, warmup_canonical_reserve_per_minute=12,
        )
        limits = budget.snapshot()["owner_limits"]
        assert limits["repair"] == 1  # the history-repair floor
        assert limits["canonical"] == 295

    def test_healthy_live_gap_still_takes_live_repair_mode(self):
        budget = self._budget()
        rebalance_rest_budget(
            budget, _Pipeline({STUCK}, {STUCK: 20, **WARMING}), {}, at=NOW,
            canonical_product_count=150, warmup_boost_enabled=True, warmup_canonical_reserve_per_minute=12,
        )
        assert budget.snapshot()["owner_limits"]["repair"] == 12


@pytest.mark.asyncio
async def test_repair_loop_backs_off_a_live_gap_repairs_cannot_heal():
    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {STUCK: 20}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: {} if restart_only else {STUCK: 1}
    pipeline.get_repair_fences.return_value = {STUCK: None}
    pipeline.get_repair_gap_windows.return_value = {STUCK: (1_790_485_200, 1_790_485_500)}
    pipeline.get_restart_repair_prior_candles.return_value = {}
    pipeline.apply_backfill = AsyncMock(return_value={STUCK: 20})  # completes, never heals
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={STUCK: ()}, deferred=(), errors={}, request_count=1,
    )
    iterations = 0

    async def sleep(_seconds):
        nonlocal iterations
        iterations += 1
        if iterations == LIVE_GAP_STUCK_ATTEMPTS + 3:
            raise asyncio.CancelledError

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=pipeline,
        requirement_loader=MagicMock(), backfill=backfill, sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    assert backfill.backfill_requirements.await_count == LIVE_GAP_STUCK_ATTEMPTS
    assert stuck_live_gaps(supervisor._live_gap_unhealed) == {STUCK}


class TestParkedFillabilityVerdict:
    """A parked series is exempt only when the cached listing has no history
    behind it (delisted); a listed series keeps bounded repair."""

    LISTING = ("BTC-USD", "ETH-USD")

    def test_delisted_parked_series_is_exempt(self):
        assert fillability_verdict(("DEAD-USD", "ONE_HOUR"), eligible_products=self.LISTING) == PARKED_EXEMPT

    def test_listed_parked_series_stays_transient(self):
        assert (
            fillability_verdict(("BTC-USD", "ONE_HOUR"), eligible_products=self.LISTING) == PARKED_TRANSIENT
        )

    def test_empty_listing_never_exempts(self):
        assert fillability_verdict(("DEAD-USD", "ONE_HOUR"), eligible_products=()) == PARKED_TRANSIENT


class TestPriorCloseUnfillable:
    def test_prior_close_errors_are_parked_for_now(self):
        from app.market_stream.repair_coordination import prior_close_unfillable_keys
        errors = {
            ("ALIGN-USD", "ONE_DAY"): "authoritative leading candle fill requires a prior close",
            ("BTC-USD", "ONE_DAY"): "boom",
        }
        assert prior_close_unfillable_keys(errors) == {("ALIGN-USD", "ONE_DAY")}
        assert prior_close_unfillable_keys({}) == set()
