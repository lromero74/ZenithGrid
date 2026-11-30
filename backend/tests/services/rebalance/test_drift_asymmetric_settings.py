"""T-v3-drift-asymmetric settings: PUT validation (0..100, clearable to NULL) and GET fields."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.schemas.accounts import RebalanceSettingsUpdate


@pytest.mark.parametrize("field", ["drift_over_pct", "drift_under_pct"])
def test_over_and_under_accept_zero_to_hundred(field):
    assert getattr(RebalanceSettingsUpdate(**{field: 0.0}), field) == 0.0
    assert getattr(RebalanceSettingsUpdate(**{field: 100.0}), field) == 100.0


@pytest.mark.parametrize("field", ["drift_over_pct", "drift_under_pct"])
@pytest.mark.parametrize("bad", [-0.1, 100.1])
def test_over_and_under_reject_out_of_range(field, bad):
    with pytest.raises(ValidationError):
        RebalanceSettingsUpdate(**{field: bad})


def test_clear_flags_default_off_so_none_means_unchanged():
    update = RebalanceSettingsUpdate()
    assert update.clear_drift_over_pct is False
    assert update.clear_drift_under_pct is False


def test_settings_response_reports_over_under_and_their_effective_values():
    from app.services.account.account_responses import build_rebalance_settings_response

    legacy = SimpleNamespace(
        id=1, rebalance_enabled=True, rebalance_drift_threshold_pct=4.0,
        rebalance_drift_over_pct=None, rebalance_drift_under_pct=None,
        rebalance_check_interval_minutes=60, rebalance_min_trade_pct=5.0,
        rebalance_target_usd_pct=34.0, rebalance_target_btc_pct=33.0, rebalance_target_eth_pct=33.0,
        rebalance_target_usdc_pct=0.0, rebalance_target_usdt_pct=0.0,
        min_balance_usd=0.0, min_balance_btc=0.0, min_balance_eth=0.0, min_balance_usdc=0.0, min_balance_usdt=0.0,
    )
    resp = build_rebalance_settings_response(legacy)
    assert resp.drift_over_pct is None and resp.drift_under_pct is None
    assert resp.drift_over_effective == 4.0 and resp.drift_under_effective == 4.0
    legacy.rebalance_drift_over_pct = 10.0
    legacy.rebalance_drift_under_pct = 2.0
    resp = build_rebalance_settings_response(legacy)
    assert resp.drift_over_pct == 10.0 and resp.drift_under_pct == 2.0
    assert resp.drift_over_effective == 10.0 and resp.drift_under_effective == 2.0
