"""Review-cleanup tests for the dynamic soft ceiling.

Pins: no test-framework imports in production code, one authoritative apply
helper, one headroom formula, and flush failures that are never swallowed.
"""

import inspect
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.trading_engine import dynamic_ceiling, soft_ceiling_config
from app.trading_engine.dynamic_ceiling import (
    apply_stored_dynamic_cap,
    compute_dynamic_cap,
    is_dynamic_ceiling_enabled,
    maybe_recompute_dynamic_cap,
    raw_dynamic_cap,
)
from app.utils.timeutil import utcnow


def _bot(**overrides):
    base = dict(
        id=1, account_id=7, strategy_type="indicator_based", strategy_config={},
        dynamic_soft_ceiling=True, soft_ceiling_dynamic_max=None,
        dynamic_ceiling_recomputed_at=None, total_running_seconds=30 * 86400,
        is_active=False, last_started_at=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class TestNoTestFrameworkInProduction:
    @pytest.mark.parametrize("module", [dynamic_ceiling, soft_ceiling_config])
    def test_module_does_not_import_unittest(self, module):
        assert "unittest" not in inspect.getsource(module)

    def test_adaptive_budgets_does_not_import_unittest(self):
        from app.services.rebalance import adaptive_budgets
        assert "unittest" not in inspect.getsource(adaptive_budgets)

    def test_magicmock_bot_reads_as_disabled(self):
        # A MagicMock invents truthy attributes; strict typing must ignore them.
        assert is_dynamic_ceiling_enabled(MagicMock()) is False

    def test_magicmock_soft_ceiling_column_falls_back_to_config(self):
        bot = MagicMock()
        bot.strategy_config = {"enable_soft_ceiling": True}
        assert soft_ceiling_config.is_soft_ceiling_enabled(bot) is True
        assert soft_ceiling_config.is_soft_ceiling_enabled(MagicMock()) is False


class TestSingleHeadroomFormula:
    @pytest.mark.parametrize("peak", [0, 1, 2, 5, 9, 40])
    def test_clamped_cap_derives_from_raw(self, peak):
        assert compute_dynamic_cap(peak, 1000) == raw_dynamic_cap(peak)


class TestApplyStoredDynamicCap:
    def test_off_leaves_effective_max_unchanged(self):
        bot = _bot(dynamic_soft_ceiling=False, soft_ceiling_dynamic_max=3)
        assert apply_stored_dynamic_cap(bot, 10, 10) == 10

    def test_grid_leaves_effective_max_unchanged(self):
        bot = _bot(strategy_type="grid", soft_ceiling_dynamic_max=3)
        assert apply_stored_dynamic_cap(bot, 10, 10) == 10

    def test_no_stored_value_leaves_unchanged(self):
        assert apply_stored_dynamic_cap(_bot(), 10, 10) == 10

    def test_stored_value_lowers_cap(self):
        assert apply_stored_dynamic_cap(_bot(soft_ceiling_dynamic_max=4), 10, 10) == 4

    def test_never_raises_cap(self):
        assert apply_stored_dynamic_cap(_bot(soft_ceiling_dynamic_max=40), 6, 10) == 6

    def test_stored_clamped_to_user_max(self):
        assert apply_stored_dynamic_cap(_bot(soft_ceiling_dynamic_max=40), 10, 5) == 5


class _FlushDB:
    """db whose flush raises; execute returns scripted scalars."""

    def __init__(self, rows=(), scalar=0):
        self._rows, self._scalar = list(rows), scalar

    async def execute(self, *_a, **_k):
        res = MagicMock()
        res.all.return_value = self._rows
        res.scalar.return_value = self._scalar
        return res

    async def flush(self):
        raise RuntimeError("flush failed")


class TestFlushFailureNotSwallowed:
    async def test_first_compute_flush_failure_propagates_and_rolls_back(self):
        bot = _bot()
        with pytest.raises(RuntimeError, match="flush failed"):
            await maybe_recompute_dynamic_cap(_FlushDB(), bot, 10, open_count=0)
        assert bot.soft_ceiling_dynamic_max is None
        assert bot.dynamic_ceiling_recomputed_at is None

    async def test_downward_step_flush_failure_restores_old_state(self):
        long_ago = utcnow() - timedelta(days=3)
        bot = _bot(soft_ceiling_dynamic_max=20, dynamic_ceiling_recomputed_at=long_ago)
        with pytest.raises(RuntimeError, match="flush failed"):
            await maybe_recompute_dynamic_cap(_FlushDB(), bot, 30, open_count=0)
        assert bot.soft_ceiling_dynamic_max == 20
        assert bot.dynamic_ceiling_recomputed_at == long_ago
