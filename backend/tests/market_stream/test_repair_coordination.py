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


class TestDeadProductTracker:
    """Hysteresis (P1d round 2): a transient 404 never parks a live pair;
    sustained 404-class failures confirm; any success clears (relist
    auto-clears). Non-404 errors are neutral; INVALID_ARGUMENT never
    counts (client errors must not park)."""

    def _tracker(self):
        from app.market_stream.repair_coordination import DeadProductTracker
        return DeadProductTracker()

    def test_single_404_is_not_dead(self):
        tracker = self._tracker()
        tracker.note_failure("OMNI-USD", "404 NOT_FOUND")
        assert not tracker.confirmed("OMNI-USD")

    def test_flapping_resets_the_streak(self):
        tracker = self._tracker()
        for _ in range(4):
            tracker.note_failure("OMNI-USD", "ticker not found (negative cached)")
        tracker.note_success("OMNI-USD")
        for _ in range(4):
            tracker.note_failure("OMNI-USD", "ticker not found (negative cached)")
        assert not tracker.confirmed("OMNI-USD")

    def test_sustained_404s_confirm(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        tracker = self._tracker()
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES):
            tracker.note_failure("IOTX-USD", "404 NOT_FOUND")
        assert tracker.confirmed("IOTX-USD")
        assert tracker.confirmed_products() == {"IOTX-USD"}

    def test_non_404_errors_are_neutral(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        tracker = self._tracker()
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES - 1):
            tracker.note_failure("STORJ-USD", "404 NOT_FOUND")
        tracker.note_failure("STORJ-USD", "timed out after 5s")
        assert not tracker.confirmed("STORJ-USD")
        tracker.note_failure("STORJ-USD", "404 NOT_FOUND")
        assert tracker.confirmed("STORJ-USD")

    def test_invalid_argument_never_counts(self):
        tracker = self._tracker()
        for _ in range(10):
            tracker.note_failure("OMNI-USD", "400 INVALID_ARGUMENT")
        assert not tracker.confirmed("OMNI-USD")

    def test_dead_product_candles_400_confirms(self):
        """Coinbase answers candles for a delisted product with 400
        INVALID_ARGUMENT 'valid product_id is required' (the product
        endpoint itself 404s). That exact text is a dead-product signal."""
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES, is_unfillable_error
        msg = (
            "Public API candles fetch failed for GRT-BTC: Client error '400 Bad Request' "
            '{"error":"INVALID_ARGUMENT","error_details":"valid product_id is required"}'
        )
        assert is_unfillable_error(msg)
        tracker = self._tracker()
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES - 1):
            tracker.note_failure("GRT-BTC", msg)
        assert not tracker.confirmed("GRT-BTC")
        tracker.note_failure("GRT-BTC", msg)
        assert tracker.confirmed("GRT-BTC")

    def test_delisted_candles_error_confirms_through_repair_cycles(self):
        """The error a delisted product's candle fetch now raises (not an empty,
        quiet-looking result) strikes once per repair cycle and confirms."""
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        msg = "Public API product not found for /products/GRT-BTC/candles (HTTP 400 INVALID_ARGUMENT)"
        tracker = self._tracker()
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES):
            assert not tracker.confirmed("GRT-BTC")
            tracker.note_cycle({("GRT-BTC", "ONE_MINUTE"): msg, ("GRT-BTC", "ONE_HOUR"): msg})
        assert tracker.confirmed("GRT-BTC")

    def test_other_invalid_argument_still_neutral(self):
        from app.market_stream.repair_coordination import is_unfillable_error
        assert not is_unfillable_error('400 INVALID_ARGUMENT "granularity is invalid"')

    def test_success_clears_confirmation(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        tracker = self._tracker()
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES):
            tracker.note_failure("BADGER-USD", "404 NOT_FOUND")
        assert tracker.confirmed("BADGER-USD")
        tracker.note_success("BADGER-USD")
        assert not tracker.confirmed("BADGER-USD")
        assert tracker.confirmed_products() == set()

    def test_products_are_independent(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        tracker = self._tracker()
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES):
            tracker.note_failure("OMNI-USD", "404 NOT_FOUND")
        assert tracker.confirmed("OMNI-USD")
        assert not tracker.confirmed("IOTX-USD")


class TestDeadProductObservationWindows:
    """Round 3: high-rate price-path observations feed the SAME tracker with
    time-window bucketing (one strike max per product per window) under the
    same hysteresis. A tick storm in one window cannot fast-track."""

    def _tracker(self, confirm=2):
        from app.market_stream.repair_coordination import DeadProductTracker
        return DeadProductTracker(confirm_cycles=confirm)

    def test_window_is_five_minutes(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_OBSERVATION_WINDOW_SECONDS
        assert DEAD_PRODUCT_OBSERVATION_WINDOW_SECONDS == 300

    def test_rapid_observations_in_one_window_strike_once(self):
        tracker = self._tracker()
        for _ in range(10):
            tracker.note_observation("OMNI-USD", "ticker not found (negative cached)", now_timestamp=900.0)
        assert not tracker.confirmed("OMNI-USD")

    def test_next_window_strikes_again(self):
        tracker = self._tracker()
        tracker.note_observation("OMNI-USD", "404 NOT_FOUND", now_timestamp=900.0)
        tracker.note_observation("OMNI-USD", "404 NOT_FOUND", now_timestamp=900.0 + 299.0)
        assert not tracker.confirmed("OMNI-USD")
        tracker.note_observation("OMNI-USD", "404 NOT_FOUND", now_timestamp=900.0 + 301.0)
        assert tracker.confirmed("OMNI-USD")

    def test_success_clears_windowed_strikes(self):
        tracker = self._tracker()
        tracker.note_observation("OMNI-USD", "404 NOT_FOUND", now_timestamp=900.0)
        tracker.note_success("OMNI-USD")
        tracker.note_observation("OMNI-USD", "404 NOT_FOUND", now_timestamp=1200.0)
        assert not tracker.confirmed("OMNI-USD")

    def test_window_timestamp_digits_are_neutral(self):
        tracker = self._tracker()
        for window in range(5):
            tracker.note_observation(
                "OMNI-USD",
                "empty candles response for window 1790404000-1790404001",
                now_timestamp=900.0 + window * 300.0,
            )
        assert not tracker.confirmed("OMNI-USD")

    def test_non_404_observations_never_strike(self):
        tracker = self._tracker()
        for window in range(5):
            tracker.note_observation("OMNI-USD", "timed out after 5s", now_timestamp=900.0 + window * 300.0)
        assert not tracker.confirmed("OMNI-USD")

    def test_observation_and_repair_cycle_share_counts(self):
        """A product struck by both signals confirms on the shared total."""
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        from app.market_stream.repair_coordination import DeadProductTracker
        tracker = DeadProductTracker()
        for window in range(DEAD_PRODUCT_CONFIRM_CYCLES - 1):
            tracker.note_observation("OMNI-USD", "404 NOT_FOUND", now_timestamp=900.0 + window * 300.0)
        assert not tracker.confirmed("OMNI-USD")
        tracker.note_cycle({("OMNI-USD", "ONE_HOUR"): "404 NOT_FOUND"})
        assert tracker.confirmed("OMNI-USD")

    def test_shared_global_singleton(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        from app.market_stream.repair_coordination import DeadProductTracker, dead_product_tracker
        assert isinstance(dead_product_tracker, DeadProductTracker)
        assert dead_product_tracker._confirm_cycles == DEAD_PRODUCT_CONFIRM_CYCLES


DEAD = ("OMNI-USD", "ONE_MINUTE")


@pytest.mark.asyncio
async def test_repair_loop_confirms_sustained_404s():
    """Five repair cycles failing 404-class feed the tracker to confirmed."""
    from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES

    pipeline = MagicMock()
    pipeline.get_repair_requirements.return_value = {DEAD: 5}
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: {} if restart_only else {DEAD: 1}
    pipeline.get_repair_fences.return_value = {DEAD: None}
    pipeline.get_repair_gap_windows.return_value = {DEAD: (1_790_485_200, 1_790_485_500)}
    pipeline.get_restart_repair_prior_candles.return_value = {}
    pipeline.apply_backfill = AsyncMock(return_value={})
    backfill = AsyncMock()
    backfill.backfill_requirements.return_value = RequirementBackfillResult(
        completed={}, deferred=(), errors={DEAD: "404 NOT_FOUND"},
        request_count=1, coverage_windows={}, authoritative_empty_starts={},
    )
    iterations = 0

    async def sleep(_seconds):
        nonlocal iterations
        iterations += 1
        if iterations == DEAD_PRODUCT_CONFIRM_CYCLES:
            raise asyncio.CancelledError

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=pipeline,
        requirement_loader=MagicMock(), backfill=backfill, sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    assert backfill.backfill_requirements.await_count == DEAD_PRODUCT_CONFIRM_CYCLES
    assert supervisor._dead_tracker.confirmed("OMNI-USD")


def test_confirmed_dead_reaches_parked_exempt_and_unblocks_warmup():
    """A subscribed dead pair reads as listed (verdict TRANSIENT), but the
    confirmed-dead force-include still parks it so warmup can complete."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock as _MagicMock
    from app.market_stream.candle_store import CandleStore

    LIVE = ("BTC-USD", "ONE_MINUTE")
    pipeline = _MagicMock()
    store = _MagicMock(spec=CandleStore)
    store.contiguous_count.side_effect = lambda product, timeframe, lookback: 200
    store.get_health.side_effect = lambda product, timeframe: SimpleNamespace(
        value="healthy" if product == "BTC-USD" else "warming"
    )
    store.get_history.return_value = []
    pipeline.store = store
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=pipeline,
        requirement_loader=MagicMock(), backfill=AsyncMock(),
        sleep=AsyncMock(),
    )
    supervisor._requirements = {DEAD: 200, LIVE: 200}
    supervisor._desired_eligible_products = {"OMNI-USD", "BTC-USD"}
    supervisor._eligible_products = {"OMNI-USD", "BTC-USD"}
    supervisor.health = _MagicMock()
    for _ in range(5):
        supervisor._dead_tracker.note_failure("OMNI-USD", "404 NOT_FOUND")

    supervisor._record_candle_health()

    payload = supervisor.health.record_warmup.call_args[0][0]
    assert payload["series_parked_exempt"] == 1
    assert payload["series_total"] == 1  # only BTC counts: OMNI left the denominator
    assert payload["complete"] is True  # BTC ready + OMNI parked: warmup unblocked


class TestDeadProductTrackerCycle:
    """B1/B2 delta: strikes are per-CYCLE per product (7 failing timeframes
    in one cycle = 1 strike), and window timestamps containing 404 must not
    count as strikes."""

    def _tracker(self):
        from app.market_stream.repair_coordination import DeadProductTracker
        return DeadProductTracker()

    def test_seven_timeframes_one_cycle_is_one_strike(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        tracker = self._tracker()
        errors = {
            ("OMNI-USD", tf): "404 NOT_FOUND"
            for tf in ("ONE_MINUTE", "FIVE_MINUTE", "ONE_HOUR", "FOUR_HOUR",
                       "ONE_DAY", "ONE_WEEK", "ONE_MONTH")
        }
        tracker.note_cycle(errors, completed_keys=set(), quiet_keys=set())
        assert not tracker.confirmed("OMNI-USD")
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES - 1):
            tracker.note_cycle(errors, completed_keys=set(), quiet_keys=set())
        assert tracker.confirmed("OMNI-USD")

    def test_window_timestamp_containing_404_is_not_a_strike(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        tracker = self._tracker()
        message = (
            "empty candles response for OMNI-USD/ONE_MINUTE "
            "window 1790404000-1790407600"
        )
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES + 3):
            tracker.note_failure("OMNI-USD", message)
        assert not tracker.confirmed("OMNI-USD")

    def test_real_404_with_timestamp_still_counts(self):
        tracker = self._tracker()
        tracker.note_failure("OMNI-USD", "404 NOT_FOUND window 1790488800-1790492400")
        assert tracker._strikes == {"OMNI-USD": 1}

    def test_any_success_in_cycle_clears_despite_other_404s(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES
        tracker = self._tracker()
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES - 1):
            tracker.note_cycle(
                {("OMNI-USD", "ONE_MINUTE"): "404 NOT_FOUND"},
                completed_keys=set(), quiet_keys=set(),
            )
        tracker.note_cycle(
            {("OMNI-USD", "ONE_MINUTE"): "404 NOT_FOUND"},
            completed_keys={("OMNI-USD", "FIVE_MINUTE")}, quiet_keys=set(),
        )
        assert not tracker.confirmed("OMNI-USD")

    def test_quiet_alive_window_clears(self):
        tracker = self._tracker()
        tracker.note_failure("OMNI-USD", "404 NOT_FOUND")
        tracker.note_cycle({}, completed_keys=set(), quiet_keys={("OMNI-USD", "ONE_MINUTE")})
        assert not tracker.confirmed("OMNI-USD")
        assert tracker._strikes == {}
