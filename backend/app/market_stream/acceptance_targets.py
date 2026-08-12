"""Capacity-aware evidence targets for market-stream acceptance."""

import math
from collections.abc import Iterable

from app.utils.candle_utils import TIMEFRAME_MAP


MIN_EVIDENCE_WINDOW_SECONDS = 6 * 60 * 60
MIN_STATISTICAL_SAMPLES = 3_000
MIN_COHORT_CAPACITY_FRACTION = 0.35
ONE_MINUTE_SECONDS = 60
SIX_HOUR_ONE_MINUTE_BUCKETS = MIN_EVIDENCE_WINDOW_SECONDS // ONE_MINUTE_SECONDS


def _capacity_limited_target(capacity: int, canonical_requests_per_minute: int | None) -> int:
    target = max(MIN_STATISTICAL_SAMPLES, math.ceil(capacity * MIN_COHORT_CAPACITY_FRACTION))
    if canonical_requests_per_minute is None:
        return target
    if (
        not isinstance(canonical_requests_per_minute, int)
        or isinstance(canonical_requests_per_minute, bool)
        or canonical_requests_per_minute <= 0
    ):
        raise ValueError("canonical requests per minute must be a positive integer")
    return min(target, canonical_requests_per_minute * SIX_HOUR_ONE_MINUTE_BUCKETS)


def required_evidence_closes(
    eligible_one_minute_series: int,
    canonical_requests_per_minute: int | None = None,
) -> int:
    """Return the minimum trade-bearing candle sample for this exact cohort."""
    if (
        not isinstance(eligible_one_minute_series, int)
        or isinstance(eligible_one_minute_series, bool)
        or eligible_one_minute_series <= 0
    ):
        raise ValueError("eligible one-minute series must be a positive integer")
    return _capacity_limited_target(
        eligible_one_minute_series * SIX_HOUR_ONE_MINUTE_BUCKETS,
        canonical_requests_per_minute,
    )


def required_parity_comparisons(
    required_series: Iterable[tuple[str, str]],
    canonical_requests_per_minute: int | None = None,
) -> int:
    """Return the cohort-scaled REST parity target for the six-hour window."""
    series = tuple(required_series)
    if not series or len(set(series)) != len(series):
        raise ValueError("required parity series must be non-empty and unique")
    if any(
        not isinstance(product_id, str)
        or not product_id
        or not isinstance(timeframe, str)
        or timeframe not in TIMEFRAME_MAP
        for product_id, timeframe in series
    ):
        raise ValueError("required parity series contains an unsupported timeframe")
    return _capacity_limited_target(
        sum(MIN_EVIDENCE_WINDOW_SECONDS // TIMEFRAME_MAP[timeframe] for _product_id, timeframe in series),
        canonical_requests_per_minute,
    )


def required_decision_comparisons(
    eligible_one_minute_series: int,
    canonical_requests_per_minute: int | None = None,
) -> int:
    """Return the context-identical decision sample required for this cohort."""
    return required_evidence_closes(eligible_one_minute_series, canonical_requests_per_minute)
