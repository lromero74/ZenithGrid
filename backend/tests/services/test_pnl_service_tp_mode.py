"""Single shared take-profit-mode inference (gate and price-bar threshold)."""
import pytest

from app.services.pnl_service import resolve_take_profit_mode


@pytest.mark.parametrize("cfg,expected", [
    ({"take_profit_mode": "fixed", "trailing_take_profit": True}, "fixed"),
    ({"trailing_take_profit": True}, "trailing"),
    ({"min_profit_for_conditions": 1.0}, "minimum"),
    ({"trailing_take_profit": True, "min_profit_for_conditions": 1.0}, "trailing"),
    ({}, "fixed"),
    (None, "fixed"),
])
def test_resolve_take_profit_mode(cfg, expected):
    assert resolve_take_profit_mode(cfg) == expected
