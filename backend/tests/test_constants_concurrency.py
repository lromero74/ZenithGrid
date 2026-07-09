"""Tests for resource-aware concurrency / pair-delay helpers in app.constants."""

import pytest
from unittest.mock import MagicMock, patch


class TestComputePairProcessingDelay:
    def test_high_headroom_near_min(self):
        """Happy: free RAM → delay approaches MIN."""
        from app.constants import (
            PAIR_PROCESSING_DELAY_SECONDS_MIN,
            PAIR_PROCESSING_DELAY_SECONDS_MAX,
            compute_pair_processing_delay,
        )

        with patch("app.constants._resource_headroom_t", return_value=1.0):
            delay = compute_pair_processing_delay()
        assert delay == pytest.approx(PAIR_PROCESSING_DELAY_SECONDS_MIN)
        assert delay < PAIR_PROCESSING_DELAY_SECONDS_MAX

    def test_low_headroom_near_max(self):
        """Edge: no free RAM → delay at MAX (event-loop fairness)."""
        from app.constants import (
            PAIR_PROCESSING_DELAY_SECONDS_MAX,
            compute_pair_processing_delay,
        )

        with patch("app.constants._resource_headroom_t", return_value=0.0):
            delay = compute_pair_processing_delay()
        assert delay == pytest.approx(PAIR_PROCESSING_DELAY_SECONDS_MAX)

    def test_mid_headroom_between_bounds(self):
        """Mid t → delay strictly between MIN and MAX."""
        from app.constants import (
            PAIR_PROCESSING_DELAY_SECONDS_MIN,
            PAIR_PROCESSING_DELAY_SECONDS_MAX,
            compute_pair_processing_delay,
        )

        with patch("app.constants._resource_headroom_t", return_value=0.5):
            delay = compute_pair_processing_delay()
        assert PAIR_PROCESSING_DELAY_SECONDS_MIN < delay < PAIR_PROCESSING_DELAY_SECONDS_MAX


class TestComputeDynamicConcurrencyUsesSharedHeadroom:
    def test_zero_headroom_returns_minimum(self):
        """Failure/safe: t=0 → (1, 1)."""
        from app.constants import compute_dynamic_concurrency

        with patch("app.constants._resource_headroom_t", return_value=0.0), \
             patch("app.constants.get_resource_plan", create=True):
            # get_resource_plan imported inside function from server_resources
            with patch("app.server_resources.get_resource_plan") as plan_fn:
                plan = MagicMock()
                plan.bot_concurrency_max = 10
                plan.pair_concurrency_max = 5
                plan_fn.return_value = plan
                assert compute_dynamic_concurrency() == (1, 1)


class TestComputeBotTaskTimeout:
    """Budgeted bot-task timeout — replaces the flat 300s wall clock."""

    def test_small_bot_stays_near_the_floor(self):
        """Happy: 1 pair at high concurrency ≈ historical flat budget."""
        from app.constants import (
            BOT_TASK_TIMEOUT_MIN_SECONDS,
            compute_bot_task_timeout,
        )

        budget = compute_bot_task_timeout(
            pair_count=1, max_concurrent_deals=1, pair_concurrency=8,
        )
        assert BOT_TASK_TIMEOUT_MIN_SECONDS <= budget <= BOT_TASK_TIMEOUT_MIN_SECONDS + 60

    def test_wide_bot_low_concurrency_gets_more_than_flat_300(self):
        """Happy: 392 pairs, mcd=3, concurrency=1 → 9 slice-bounded waves
        need far more than the old flat 300s (the false-cancel bug)."""
        from app.constants import (
            BOT_TASK_TIMEOUT_MAX_SECONDS,
            BOT_TASK_TIMEOUT_MIN_SECONDS,
            compute_bot_task_timeout,
        )

        budget = compute_bot_task_timeout(
            pair_count=392, max_concurrent_deals=3, pair_concurrency=1,
        )
        assert budget > BOT_TASK_TIMEOUT_MIN_SECONDS
        assert budget <= BOT_TASK_TIMEOUT_MAX_SECONDS

    def test_pairs_bounded_by_slice_not_raw_count(self):
        """The budget scales with the fair slice (mcd + BOT_PAIR_SLICE_MAX),
        not the raw configured pair count."""
        from app.constants import compute_bot_task_timeout

        narrow = compute_bot_task_timeout(
            pair_count=9, max_concurrent_deals=3, pair_concurrency=1,
        )
        wide = compute_bot_task_timeout(
            pair_count=392, max_concurrent_deals=3, pair_concurrency=1,
        )
        assert narrow == wide  # both bounded to 3 + 6 = 9 pairs

    def test_open_position_pairs_can_exceed_current_cap(self):
        """Regression: if a bot's max_deals was lowered below existing open
        positions, budget for every open-position pair plus the new-pair slice."""
        from app.constants import compute_bot_task_timeout

        capped = compute_bot_task_timeout(
            pair_count=392, max_concurrent_deals=2, pair_concurrency=1,
        )
        with_open_positions = compute_bot_task_timeout(
            pair_count=392, max_concurrent_deals=2, pair_concurrency=1,
            open_position_pair_count=12,
        )
        assert with_open_positions > capped

    def test_zero_inputs_do_not_crash(self):
        """Edge: zero pairs / zero concurrency → floor, no ZeroDivisionError."""
        from app.constants import (
            BOT_TASK_TIMEOUT_MIN_SECONDS,
            compute_bot_task_timeout,
        )

        budget = compute_bot_task_timeout(
            pair_count=0, max_concurrent_deals=0, pair_concurrency=0,
        )
        assert BOT_TASK_TIMEOUT_MIN_SECONDS <= budget <= BOT_TASK_TIMEOUT_MIN_SECONDS + 60

    def test_absurd_inputs_clamp_to_ceiling(self):
        """Failure/safe: even absurd workloads clamp to the hang-guard max."""
        from app.constants import (
            BOT_TASK_TIMEOUT_MAX_SECONDS,
            compute_bot_task_timeout,
        )

        assert compute_bot_task_timeout(
            pair_count=10_000, max_concurrent_deals=10_000, pair_concurrency=1,
        ) == BOT_TASK_TIMEOUT_MAX_SECONDS
