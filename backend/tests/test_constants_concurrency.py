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
