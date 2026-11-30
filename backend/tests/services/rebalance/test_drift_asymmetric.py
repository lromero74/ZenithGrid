"""T-v3-drift-asymmetric: over (sell) and under (buy) drift thresholds.

Legacy behaviour is preserved when over/under are omitted: both fall back to the single
threshold, which is the old symmetric rule.
"""

from app.services.rebalance.rebalance_planning import needs_rebalance

TARGETS = {"usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0}


def _current(**overrides):
    base = {"usd_pct": 34.0, "btc_pct": 33.0, "eth_pct": 33.0, "usdc_pct": 0.0}
    base.update(overrides)
    return base


def test_legacy_symmetric_rule_unchanged_when_over_and_under_omitted():
    assert needs_rebalance(_current(usd_pct=40.0), TARGETS, 5.0) is True   # +6 > 5
    assert needs_rebalance(_current(usd_pct=28.0), TARGETS, 5.0) is True   # -6 < -5
    assert needs_rebalance(_current(usd_pct=38.0), TARGETS, 5.0) is False  # +4 <= 5


def test_over_threshold_triggers_on_overweight_only():
    current = _current(usd_pct=40.0)  # +6 over target
    assert needs_rebalance(current, TARGETS, 5.0, over=3.0, under=10.0) is True
    # -6 under, under limit 10: no trigger
    assert needs_rebalance(_current(usd_pct=28.0), TARGETS, 5.0, over=3.0, under=10.0) is False


def test_under_threshold_triggers_on_underweight_only():
    assert needs_rebalance(_current(usd_pct=28.0), TARGETS, 5.0, over=10.0, under=3.0) is True   # -6 under, 3
    assert needs_rebalance(_current(usd_pct=40.0), TARGETS, 5.0, over=10.0, under=3.0) is False  # +6 over, 10


def test_null_over_or_under_falls_back_to_the_legacy_threshold():
    # over falls back to 5: +6 > 5
    assert needs_rebalance(_current(usd_pct=40.0), TARGETS, 5.0, over=None, under=10.0) is True
    # under falls back to 5: -6 < -5
    assert needs_rebalance(_current(usd_pct=28.0), TARGETS, 5.0, over=10.0, under=None) is True


def test_bot_overweight_gate_uses_the_over_limit_when_set():
    from unittest.mock import MagicMock

    from app.services.rebalance.rebalance_monitor import (
        clear_account_gate_data,
        quote_is_overweight,
        set_account_gate_data,
    )
    base = {"agg_current": {"btc_pct": 40.0}, "targets": {"btc_pct": 33.0}, "threshold": 5.0}
    try:
        set_account_gate_data(901, {**base, "over": 10.0})
        assert quote_is_overweight(901, "BTC") is False      # 40 > 33 + 10? no
        set_account_gate_data(901, base)                     # legacy: no over key, threshold 5
        assert quote_is_overweight(901, "BTC") is True       # 40 > 33 + 5
    finally:
        clear_account_gate_data(901)
    assert MagicMock is not None


def test_drift_limits_fall_back_to_the_legacy_threshold():
    from types import SimpleNamespace

    from app.services.rebalance.rebalance_monitor import drift_limits

    legacy = SimpleNamespace(rebalance_drift_threshold_pct=None, rebalance_drift_over_pct=None,
                             rebalance_drift_under_pct=None)
    assert drift_limits(legacy) == (5.0, None, None)
    asym = SimpleNamespace(rebalance_drift_threshold_pct=4.0, rebalance_drift_over_pct=10.0,
                           rebalance_drift_under_pct=3.0)
    assert drift_limits(asym) == (4.0, 10.0, 3.0)
