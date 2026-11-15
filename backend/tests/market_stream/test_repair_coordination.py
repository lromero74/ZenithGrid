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


class TestBoostAfterRateLimitRecovery:
    def test_repair_boost_returns_once_the_throttled_budget_has_recovered(self):
        now = [0.0]
        budget = StreamRestRequestBudget(
            max_requests_per_minute=300, min_interval_seconds=0.2, clock=lambda: now[0],
        )
        for _ in range(5):
            budget.record_rate_limit()
        assert budget.snapshot()["effective_max_requests_per_minute"] == 97

        def repair_limit():
            rebalance_rest_budget(
                budget, _Pipeline(set(), WARMING), {}, at=NOW,
                canonical_product_count=252, warmup_boost_enabled=True, warmup_canonical_reserve_per_minute=12,
            )
            return budget.snapshot()["owner_limits"]["repair"]

        assert repair_limit() == 1  # throttled: nothing left beyond the history-repair floor
        now[0] = 30 * 60  # 30 minutes of +10/min
        assert budget.snapshot()["effective_max_requests_per_minute"] == 300
        assert repair_limit() > 1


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


def _live_gaps(n):
    return {(f"GAP{i}-USD", "ONE_MINUTE"): 20 for i in range(n)}


class TestWorkconservingRepairAllowance:
    """Bounded work-conserving live-gap repair allowance (T-rest-budget-workconserving).

    Spare global REST capacity serves live-gap repairs beyond the unconditional
    12/min, under the global cap/pacer/429 feedback, with an explicit canonical
    reserve. No profile flip: works with conservative (reserve floor 1) and
    standard (profile reserve) parameters alike.
    """

    def _budget(self, maximum=300):
        return StreamRestRequestBudget(max_requests_per_minute=maximum, min_interval_seconds=0.2)

    def test_unused_capacity_lets_repairs_exceed_base_up_to_bounded_allowance(self):
        budget = self._budget()
        gaps = _live_gaps(20)
        rebalance_rest_budget(
            budget, _Pipeline(set(gaps), dict(gaps)), {}, at=NOW,
            canonical_product_count=0, warmup_boost_enabled=False,
            warmup_canonical_reserve_per_minute=0,
        )
        # Base 12 + 8 (one per waiting gap beyond base, headroom allows it).
        assert budget.snapshot()["owner_limits"] == {"repair": 20, "canonical": 277, "parity": 0, "replay": 3}

    def test_allowance_is_bounded_by_extra_max(self):
        budget = self._budget()
        gaps = _live_gaps(100)
        rebalance_rest_budget(
            budget, _Pipeline(set(gaps), dict(gaps)), {}, at=NOW,
            canonical_product_count=0, warmup_boost_enabled=False,
            warmup_canonical_reserve_per_minute=0,
        )
        from app.market_stream.repair_coordination import (
            STREAM_LIVE_GAP_REPAIR_WORKCONSERVING_EXTRA_MAX,
        )
        assert budget.snapshot()["owner_limits"]["repair"] == (
            12 + STREAM_LIVE_GAP_REPAIR_WORKCONSERVING_EXTRA_MAX
        )

    def test_canonical_reserve_is_never_starved(self):
        budget = self._budget(maximum=30)
        gaps = _live_gaps(30)
        rebalance_rest_budget(
            budget, _Pipeline(set(gaps), dict(gaps)), {}, at=NOW,
            canonical_product_count=0, warmup_boost_enabled=True,
            warmup_canonical_reserve_per_minute=12,
        )
        limits = budget.snapshot()["owner_limits"]
        # available 27, base 12, reserve 12 -> extra capped at 3.
        assert limits == {"repair": 15, "canonical": 12, "parity": 0, "replay": 3}

    def test_rate_limit_feedback_shrinks_allowance_immediately(self):
        gaps = _live_gaps(20)
        healthy = self._budget()
        rebalance_rest_budget(
            healthy, _Pipeline(set(gaps), dict(gaps)), {}, at=NOW,
            canonical_product_count=0, warmup_boost_enabled=False,
            warmup_canonical_reserve_per_minute=0,
        )
        assert healthy.snapshot()["owner_limits"]["repair"] == 20
        throttled = self._budget()
        throttled.record_rate_limit()
        rebalance_rest_budget(
            throttled, _Pipeline(set(gaps), dict(gaps)), {}, at=NOW,
            canonical_product_count=0, warmup_boost_enabled=False,
            warmup_canonical_reserve_per_minute=0,
        )
        assert throttled.snapshot()["owner_limits"]["repair"] == 12

    def test_saturated_window_leaves_no_allowance(self):
        budget = self._budget(maximum=30)
        gaps = _live_gaps(30)
        for _ in range(35):
            budget._request_times.append(1_000_000.0)
        rebalance_rest_budget(
            budget, _Pipeline(set(gaps), dict(gaps)), {}, at=NOW,
            canonical_product_count=0, warmup_boost_enabled=False,
            warmup_canonical_reserve_per_minute=0,
        )
        assert budget.snapshot()["owner_limits"]["repair"] == 12

    def test_single_live_gap_stays_byte_identical_on_both_profiles(self):
        for boost, reserve in ((False, 0), (True, 12)):
            budget = self._budget()
            gaps = _live_gaps(1)
            rebalance_rest_budget(
                budget, _Pipeline(set(gaps), dict(gaps)), {}, at=NOW,
                canonical_product_count=150, warmup_boost_enabled=boost,
                warmup_canonical_reserve_per_minute=reserve,
            )
            assert budget.snapshot()["owner_limits"] == {
                "repair": 12, "canonical": 285, "parity": 0, "replay": 3,
            }

    def test_unknown_budget_usage_fails_closed(self):
        from unittest.mock import MagicMock
        budget = MagicMock(spec=StreamRestRequestBudget)
        budget.max_requests_per_minute = 300
        gaps = _live_gaps(20)
        rebalance_rest_budget(
            budget, _Pipeline(set(gaps), dict(gaps)), {}, at=NOW,
            canonical_product_count=0, warmup_boost_enabled=False,
            warmup_canonical_reserve_per_minute=0,
        )
        budget.set_owner_limits.assert_called_once_with(repair=12, canonical=285, parity=0, replay=3)


class TestWorkconservingAccountFairness:
    """rebalance_rest_budget is stream-global: it takes no account/user input,
    keeps no per-account state, and fully recomputes the split every call, so
    one account's backlog can never bleed into another's (HARD RULE)."""

    def _budget(self):
        return StreamRestRequestBudget(max_requests_per_minute=300, min_interval_seconds=0.2)

    def _account_pipeline(self, account_id, n):
        gaps = {(f"{account_id}-GAP{i}", "ONE_MINUTE"): 20 for i in range(n)}
        pipeline = _Pipeline(set(gaps), dict(gaps))
        pipeline.account_id = account_id
        return pipeline

    def test_identical_global_state_gives_identical_split_for_any_account(self):
        heavy_a = self._account_pipeline("acct-A-user-1", 20)
        heavy_b = self._account_pipeline("acct-B-user-1", 20)
        budget_a, budget_b = self._budget(), self._budget()
        rebalance_rest_budget(budget_a, heavy_a, {}, at=NOW)
        rebalance_rest_budget(budget_b, heavy_b, {}, at=NOW)
        assert budget_a.snapshot()["owner_limits"] == budget_b.snapshot()["owner_limits"]
        assert budget_a.snapshot()["owner_limits"]["repair"] == 20

    def test_heavy_account_leaves_no_residue_for_next_account(self):
        shared = self._budget()
        rebalance_rest_budget(shared, self._account_pipeline("acct-A-user-1", 20), {}, at=NOW)
        assert shared.snapshot()["owner_limits"]["repair"] == 20
        rebalance_rest_budget(shared, self._account_pipeline("acct-B-user-2", 1), {}, at=NOW)
        fresh = self._budget()
        rebalance_rest_budget(fresh, self._account_pipeline("acct-B-user-2", 1), {}, at=NOW)
        assert shared.snapshot()["owner_limits"] == fresh.snapshot()["owner_limits"]
        assert shared.snapshot()["owner_limits"]["repair"] == 12

    def test_split_carries_no_account_keyed_state(self):
        import inspect
        from app.market_stream import repair_coordination
        params = inspect.signature(repair_coordination.rebalance_rest_budget).parameters
        assert not [name for name in params if "account" in name or "user" in name]
        budget = self._budget()
        rebalance_rest_budget(budget, self._account_pipeline("acct-A-user-1", 20), {}, at=NOW)
        assert set(budget.snapshot()["owner_limits"]) == {"repair", "canonical", "parity", "replay"}


class TestDelistedProductQuarantine:
    """Delisted products stop being polled for a TTL (poll-noise fix).

    Confirmation reuses DeadProductTracker (no second 404 classifier). A
    quarantined product is dropped from repair pending, logged once when it
    enters quarantine, and re-eligible after the TTL. Market data is
    account-agnostic, so nothing here is keyed by account."""

    def _quarantine(self):
        from app.market_stream.repair_coordination import DelistedProductQuarantine
        return DelistedProductQuarantine(ttl_seconds=6 * 3600)

    def test_add_reports_new_quarantine_once(self):
        quarantine = self._quarantine()
        assert quarantine.add("FIL-BTC", now=1000.0) is True
        assert quarantine.add("FIL-BTC", now=1001.0) is False

    def test_quarantine_holds_for_ttl_then_expires(self):
        quarantine = self._quarantine()
        quarantine.add("GRT-BTC", now=1000.0)
        assert quarantine.is_quarantined("GRT-BTC", now=1000.0 + 6 * 3600 - 1)
        assert not quarantine.is_quarantined("GRT-BTC", now=1000.0 + 6 * 3600)

    def test_filter_pending_drops_only_quarantined_products(self):
        quarantine = self._quarantine()
        quarantine.add("OMNI-USD", now=1000.0)
        pending = {("OMNI-USD", "ONE_MINUTE"): 5, ("OMNI-USD", "ONE_HOUR"): 3, ("BTC-USD", "ONE_MINUTE"): 5}
        assert quarantine.filter_pending(pending, now=1001.0) == {("BTC-USD", "ONE_MINUTE"): 5}
        assert quarantine.filter_pending(pending, now=1000.0 + 6 * 3600) == pending

    def test_sync_quarantines_confirmed_dead_products_once(self):
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES, DeadProductTracker
        tracker = DeadProductTracker()
        quarantine = self._quarantine()
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES):
            tracker.note_failure("COMP-BTC", "400 INVALID_ARGUMENT valid product_id is required")
        assert quarantine.sync(tracker, now=1000.0, fresh_products={"COMP-BTC"}) == ["COMP-BTC"]
        assert quarantine.sync(tracker, now=1060.0, fresh_products={"COMP-BTC"}) == []
        assert quarantine.is_quarantined("COMP-BTC", now=1060.0)

    def test_sync_does_not_quarantine_unconfirmed_products(self):
        from app.market_stream.repair_coordination import DeadProductTracker
        tracker = DeadProductTracker()
        tracker.note_failure("IOTX-USD", "404 NOT_FOUND")
        assert self._quarantine().sync(tracker, now=1000.0, fresh_products={"IOTX-USD"}) == []

    def test_expired_quarantine_is_not_renewed_without_fresh_failure(self):
        """Regression (codex P2 on bd5a4858): a deferred, expired product must not be
        re-quarantined by a stale tracker verdict when an unrelated product completes."""
        from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES, DeadProductTracker
        tracker = DeadProductTracker()
        quarantine = self._quarantine()
        for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES):
            tracker.note_failure("OLD-USD", "404 NOT_FOUND")
        t0 = 1000.0
        ttl = 6 * 3600
        assert quarantine.sync(tracker, now=t0, fresh_products={"OLD-USD"}) == ["OLD-USD"]
        # TTL lapses: OLD is admitted again, but the batch defers it while BTC completes.
        after = t0 + ttl
        pending = quarantine.filter_pending({("OLD-USD", "ONE_MINUTE"): 5, ("BTC-USD", "ONE_MINUTE"): 5}, now=after)
        assert ("OLD-USD", "ONE_MINUTE") in pending
        # Cycle outcome: BTC completed, OLD deferred (no error, no probe). Nothing fresh for OLD.
        assert quarantine.sync(tracker, now=after + 60, fresh_products=set()) == []
        assert not quarantine.is_quarantined("OLD-USD", now=after + 60)
        # The retry is not starved: when OLD is actually probed and fails again, it re-quarantines.
        assert quarantine.sync(tracker, now=after + 120, fresh_products={"OLD-USD"}) == ["OLD-USD"]


T0 = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)
CYCLE_SECONDS = 300
BTC_KEY = ("BTC-USD", "ONE_MINUTE")


class _LoopClock:
    """Drives the repair loop's clock (repair_coordination reads datetime.now once per cycle)."""

    def __init__(self, monkeypatch, start):
        from app.market_stream import repair_coordination

        self.now = start
        clock = self

        class _Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.now

        monkeypatch.setattr(repair_coordination, "datetime", _Frozen)

    def advance(self, seconds):
        from datetime import timedelta

        self.now = self.now + timedelta(seconds=seconds)


def _loop_supervisor(monkeypatch, *, pending, backfill_results, cycles, start=T0):
    """Run _repair_candles for `cycles` iterations; return (supervisor, backfill, clock)."""
    from app.market_stream.repair_coordination import DeadProductTracker, DelistedProductQuarantine

    clock = _LoopClock(monkeypatch, start)
    pipeline = MagicMock()
    pipeline.get_repair_requirements.side_effect = lambda *, now=None: dict(pending)
    pipeline.get_gap_requirements.side_effect = lambda *, restart_only=False: {}
    pipeline.get_repair_fences.side_effect = lambda keys: {key: None for key in keys}
    pipeline.get_repair_gap_windows.side_effect = lambda keys, *, now=None: {}
    pipeline.get_restart_repair_prior_candles.return_value = {}
    pipeline.apply_backfill = AsyncMock(return_value={})
    backfill = AsyncMock()
    backfill.backfill_requirements.side_effect = backfill_results
    iterations = 0

    async def sleep(seconds):
        nonlocal iterations
        iterations += 1
        clock.advance(CYCLE_SECONDS)
        if iterations == cycles:
            raise asyncio.CancelledError

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=pipeline,
        requirement_loader=MagicMock(), backfill=backfill, sleep=sleep,
    )
    # Fresh per-run state: the supervisor otherwise shares the module-global dead tracker.
    supervisor._dead_tracker = DeadProductTracker()
    supervisor._delisted_quarantine = DelistedProductQuarantine()
    return supervisor, backfill, clock


def _result(*, completed=(), deferred=(), errors=None):
    return RequirementBackfillResult(
        completed={key: () for key in completed}, deferred=tuple(deferred), errors=errors or {},
        request_count=1, coverage_windows={}, authoritative_empty_starts={},
    )


def _polled_keys(backfill, call_index):
    return set(backfill.backfill_requirements.call_args_list[call_index].args[0])


@pytest.mark.asyncio
async def test_loop_suppresses_confirmed_dead_product_during_quarantine(monkeypatch, caplog):
    """Wiring: confirmed-dead is quarantined by the loop, dropped from pending, and logged once."""
    from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES

    dead_error = {DEAD: "404 NOT_FOUND"}
    failing = _result(completed=[BTC_KEY], errors=dead_error)
    supervisor, backfill, _clock = _loop_supervisor(
        monkeypatch,
        pending={DEAD: 5, BTC_KEY: 5},
        backfill_results=[failing] * (DEAD_PRODUCT_CONFIRM_CYCLES + 3),
        cycles=DEAD_PRODUCT_CONFIRM_CYCLES + 3,
    )
    with caplog.at_level("WARNING"), pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    # Polled every cycle until confirmed, then never again while quarantined.
    assert all(DEAD in _polled_keys(backfill, i) for i in range(DEAD_PRODUCT_CONFIRM_CYCLES))
    for i in range(DEAD_PRODUCT_CONFIRM_CYCLES, backfill.backfill_requirements.await_count):
        assert DEAD not in _polled_keys(backfill, i)
        assert BTC_KEY in _polled_keys(backfill, i)
    quarantined_logs = [r for r in caplog.records if "quarantined delisted product" in r.getMessage()]
    assert len(quarantined_logs) == 1
    assert quarantined_logs[0].levelname == "WARNING"


@pytest.mark.asyncio
async def test_loop_expired_deferred_product_stays_eligible_until_a_real_failure(monkeypatch):
    """Regression for codex P2 #7475 at loop level: an expired, deferred product is not
    re-quarantined by a stored verdict; only its own fresh 404 renews the quarantine."""
    from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES

    results = [
        _result(completed=[BTC_KEY], deferred=[DEAD]),  # DEAD expired: polled, budget defers it
        _result(completed=[BTC_KEY], errors={DEAD: "404 NOT_FOUND"}),  # now really probed and 404s
    ]
    supervisor, backfill, clock = _loop_supervisor(
        monkeypatch, pending={DEAD: 5, BTC_KEY: 5}, backfill_results=results, cycles=2,
    )
    for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES):
        supervisor._dead_tracker.note_failure(DEAD[0], "404 NOT_FOUND")
    supervisor._delisted_quarantine.add(DEAD[0], now=T0.timestamp() - 7 * 3600)
    seen_before_second_cycle = {}

    async def observed_backfill(pending, **kwargs):
        index = backfill.backfill_requirements.await_count - 1
        if index == 1:
            # State after cycle 1 (deferred, no fresh failure), before cycle 2 decides anything.
            seen_before_second_cycle["quarantined"] = supervisor._delisted_quarantine.is_quarantined(
                DEAD[0], now=clock.now.timestamp(),
            )
        return results[index]

    backfill.backfill_requirements.side_effect = observed_backfill

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    assert DEAD in _polled_keys(backfill, 0)  # expired -> eligible again
    assert seen_before_second_cycle == {"quarantined": False}  # not renewed by stored verdict
    # Cycle 2's own fresh 404 renews the quarantine.
    assert supervisor._delisted_quarantine.is_quarantined(DEAD[0], now=clock.now.timestamp())


@pytest.mark.asyncio
async def test_loop_success_after_ttl_leaves_a_product_listed(monkeypatch):
    """A product polled after its TTL and answering OK is not quarantined and stays unconfirmed."""
    from app.market_stream.repair_coordination import DEAD_PRODUCT_CONFIRM_CYCLES, DelistedProductQuarantine

    supervisor, backfill, _clock = _loop_supervisor(
        monkeypatch,
        pending={DEAD: 5, BTC_KEY: 5},
        backfill_results=[_result(completed=[DEAD, BTC_KEY])],
        cycles=1,
    )
    for _ in range(DEAD_PRODUCT_CONFIRM_CYCLES):
        supervisor._dead_tracker.note_failure(DEAD[0], "404 NOT_FOUND")
    supervisor._delisted_quarantine = DelistedProductQuarantine()
    supervisor._delisted_quarantine.add(DEAD[0], now=T0.timestamp() - 7 * 3600)

    with pytest.raises(asyncio.CancelledError):
        await supervisor._repair_candles()

    assert DEAD in _polled_keys(backfill, 0)
    assert not supervisor._delisted_quarantine.is_quarantined(DEAD[0], now=T0.timestamp())
    assert not supervisor._dead_tracker.confirmed(DEAD[0])
