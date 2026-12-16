"""
Tests for backend/app/strategies/safety_order_calculator.py

Characterization + parity tests for the DCA geometric-series math. These pin the
exact outputs of ``get_total_multiplier`` and ``calculate_base_order_size`` across
a grid of configs so that collapsing the duplicated series math into a single
source of truth (CLAUDE.md rule 13) is provably behavior-preserving.

The key invariant: wherever ``calculate_base_order_size`` auto-calculates a base
order from a budget, the divisor it uses MUST equal ``get_total_multiplier`` for
the same config. If a value here moves, the two were NOT equivalent — stop and
understand the divergence before refactoring.
"""

import itertools

import pytest

from app.strategies.safety_order_calculator import (
    calculate_base_order_size,
    calculate_safety_order_size,
    effective_max_safety_orders,
    get_total_multiplier,
    resolve_fixed_base_order_size,
)


class TestResolveFixedBaseOrderSize:
    """The btc-vs-fixed selection extracted as a single source of truth."""

    def test_fixed_btc_type_prefers_btc(self):
        cfg = {"base_order_type": "fixed_btc", "base_order_btc": 0.002, "base_order_fixed": 0.01}
        assert resolve_fixed_base_order_size(cfg) == pytest.approx(0.002)

    def test_default_btc_falls_back_to_fixed(self):
        # base_order_btc left at the 0.0001 default -> use base_order_fixed.
        cfg = {"base_order_type": "fixed", "base_order_fixed": 0.05}
        assert resolve_fixed_base_order_size(cfg) == pytest.approx(0.05)

    def test_explicit_btc_below_fixed_wins(self):
        cfg = {"base_order_type": "fixed", "base_order_btc": 0.0005, "base_order_fixed": 0.01}
        assert resolve_fixed_base_order_size(cfg) == pytest.approx(0.0005)

    def test_matches_calculate_base_order_size_non_autocalc(self):
        # Parity with the canonical consumer when auto-calc is off.
        cfg = {"base_order_type": "fixed_btc", "base_order_btc": 0.003, "base_order_fixed": 0.01,
               "auto_calculate_order_sizes": False, "max_safety_orders": 3}
        assert resolve_fixed_base_order_size(cfg) == calculate_base_order_size(cfg, 1000.0)

    def test_fixed_btc_absent_uses_default(self):
        # Absent key still means "unset" and falls back to the 0.0001 default.
        assert resolve_fixed_base_order_size({"base_order_type": "fixed_btc"}) == pytest.approx(0.0001)

    @pytest.mark.parametrize("bad", ["10", "abc", None, True, []])
    def test_fixed_btc_non_numeric_raises_value_error(self, bad):
        # A non-numeric base_order_btc used to be returned verbatim (fixed_btc)
        # or raise a raw TypeError (comparison); it must now be a clear ValueError.
        with pytest.raises(ValueError):
            resolve_fixed_base_order_size(
                {"base_order_type": "fixed_btc", "base_order_btc": bad}
            )

    @pytest.mark.parametrize("bad", ["abc", None, True])
    def test_non_selected_btc_must_still_be_numeric(self, bad):
        # base_order_btc participates in the btc-vs-fixed comparison even when
        # the type is not fixed_btc, so garbage must not slip through as a raw
        # TypeError.
        with pytest.raises(ValueError):
            resolve_fixed_base_order_size(
                {"base_order_type": "fixed", "base_order_btc": bad, "base_order_fixed": 0.01}
            )

    def test_non_numeric_fixed_raises_value_error(self):
        with pytest.raises(ValueError):
            resolve_fixed_base_order_size(
                {"base_order_type": "fixed", "base_order_btc": 0.0005, "base_order_fixed": "x"}
            )

    def test_calculate_base_order_size_propagates_value_error(self):
        with pytest.raises(ValueError):
            calculate_base_order_size(
                {"base_order_type": "fixed_btc", "base_order_btc": "10",
                 "auto_calculate_order_sizes": False, "max_safety_orders": 2},
                1000.0,
            )


def test_safety_order_size_non_numeric_safety_btc_raises():
    """safety_order_btc has the same raw-passthrough problem as base_order_btc."""
    with pytest.raises(ValueError):
        calculate_safety_order_size(
            {"safety_order_type": "fixed", "auto_calculate_order_sizes": False,
             "safety_order_btc": "x"},
            0.001, 1,
        )


def _cfg(**overrides):
    """A baseline config dict with sensible defaults, overridable per-test."""
    base = {
        "base_order_type": "percentage",
        "base_order_percentage": 10.0,
        "auto_calculate_order_sizes": True,
        "max_safety_orders": 2,
        "safety_order_type": "percentage_of_base",
        "safety_order_percentage": 50.0,
        "safety_order_volume_scale": 1.0,
    }
    base.update(overrides)
    return base


# The config grid from the PRP: every combination is a characterization point.
_SAFETY_TYPES = ["percentage_of_base", "fixed"]
_VOLUME_SCALES = [1.0, 1.62, 2.0]
_MAX_SOS = [0, 1, 2, 5]
_SO_PCTS = [50.0, 100.0]
_GRID = list(
    itertools.product(_SAFETY_TYPES, _VOLUME_SCALES, _MAX_SOS, _SO_PCTS)
)


class TestEffectiveMaxSafetyOrders:
    """Grace safety orders extend the placement ceiling only."""

    def test_no_grace_returns_configured(self):
        assert effective_max_safety_orders(_cfg(max_safety_orders=3)) == 3

    def test_grace_adds_on_top(self):
        assert effective_max_safety_orders(
            _cfg(max_safety_orders=3, grace_safety_orders=2)
        ) == 5

    def test_grace_missing_defaults_zero(self):
        cfg = _cfg(max_safety_orders=4)
        cfg.pop("grace_safety_orders", None)
        assert effective_max_safety_orders(cfg) == 4

    def test_negative_grace_clamped(self):
        assert effective_max_safety_orders(
            _cfg(max_safety_orders=3, grace_safety_orders=-5)
        ) == 3

    def test_zero_configured_with_grace(self):
        # SOs disabled (0 configured) — grace alone still reports as the ceiling,
        # but the gate also short-circuits on max_safety_orders==0 upstream.
        assert effective_max_safety_orders(
            _cfg(max_safety_orders=0, grace_safety_orders=2)
        ) == 2


class TestGraceExcludedFromBudget:
    """Grace must NEVER enter the budget/sizing math (rule 13). The multiplier and
    auto-calc base size must be byte-for-byte identical with and without grace."""

    def test_multiplier_ignores_grace(self):
        for st in _SAFETY_TYPES:
            for vs in _VOLUME_SCALES:
                for n in _MAX_SOS:
                    base = _cfg(safety_order_type=st, safety_order_volume_scale=vs,
                                max_safety_orders=n)
                    withg = dict(base, grace_safety_orders=3)
                    assert get_total_multiplier(withg) == get_total_multiplier(base)

    def test_base_order_size_ignores_grace(self):
        base = _cfg(base_order_type="fixed", auto_calculate_order_sizes=True,
                    max_safety_orders=3, safety_order_volume_scale=1.62)
        withg = dict(base, grace_safety_orders=2)
        assert calculate_base_order_size(withg, 1000.0) == calculate_base_order_size(base, 1000.0)


class TestGetTotalMultiplier:
    """Direct characterization of get_total_multiplier."""

    def test_no_safety_orders_returns_one(self):
        """Edge: 0 safety orders means the base order is the whole cycle."""
        assert get_total_multiplier(_cfg(max_safety_orders=0)) == 1.0

    def test_explicit_null_max_safety_orders_treated_as_zero(self):
        """Regression: explicit null max_safety_orders must normalize like the
        missing-key default (mirrors effective_max_safety_orders' or-0)."""
        assert get_total_multiplier(_cfg(max_safety_orders=None)) == 1.0

    def test_percentage_of_base_flat_scale(self):
        """Happy path: 1 + so_pct * n with volume_scale == 1."""
        cfg = _cfg(max_safety_orders=2, safety_order_percentage=50.0, safety_order_volume_scale=1.0)
        assert get_total_multiplier(cfg) == pytest.approx(1.0 + 0.5 * 2)

    def test_percentage_of_base_geometric_scale(self):
        """Happy path: geometric sum when volume_scale != 1."""
        cfg = _cfg(max_safety_orders=3, safety_order_percentage=50.0, safety_order_volume_scale=2.0)
        # 1 + 0.5 * (2^3 - 1)/(2 - 1) = 1 + 0.5 * 7 = 4.5
        assert get_total_multiplier(cfg) == pytest.approx(4.5)

    def test_fixed_type_flat_scale(self):
        """Happy path: fixed SO type, base(1) + SO1(1) + (n-1) flat."""
        cfg = _cfg(safety_order_type="fixed", max_safety_orders=3, safety_order_volume_scale=1.0)
        # 2.0 + (3 - 1) = 4.0
        assert get_total_multiplier(cfg) == pytest.approx(4.0)

    def test_fixed_type_single_so(self):
        """Edge: fixed type with exactly 1 SO is just base + SO1 = 2.0."""
        cfg = _cfg(safety_order_type="fixed", max_safety_orders=1, safety_order_volume_scale=2.0)
        assert get_total_multiplier(cfg) == pytest.approx(2.0)

    def test_always_at_least_one_for_valid_configs(self):
        """Invariant: a valid config never yields a multiplier below 1.0."""
        for st, vs, n, pct in _GRID:
            cfg = _cfg(
                safety_order_type=st,
                safety_order_volume_scale=vs,
                max_safety_orders=n,
                safety_order_percentage=pct,
            )
            assert get_total_multiplier(cfg) >= 1.0


class TestBaseOrderConsumesMultiplier:
    """
    The parity oracle: for every auto-calculate path that derives a base order
    from a budget, base_order_size * total_multiplier == budget. This is what
    lets calculate_base_order_size delegate to get_total_multiplier.
    """

    BALANCE = 1000.0

    @pytest.mark.parametrize("safety_type,volume_scale,max_sos,so_pct", _GRID)
    def test_percentage_base_order_parity(self, safety_type, volume_scale, max_sos, so_pct):
        """
        base_order_type == 'percentage', auto-calc on.

        Only the percentage_of_base safety type takes the multiplier path; the
        fixed safety type falls through to the flat base_order_percentage. Both
        behaviors are pinned here.
        """
        cfg = _cfg(
            base_order_type="percentage",
            base_order_percentage=10.0,
            auto_calculate_order_sizes=True,
            safety_order_type=safety_type,
            safety_order_volume_scale=volume_scale,
            max_safety_orders=max_sos,
            safety_order_percentage=so_pct,
        )
        result = calculate_base_order_size(cfg, self.BALANCE)

        if safety_type == "percentage_of_base" and max_sos > 0:
            # Auto-calculated: result * multiplier reconstructs the budget.
            assert result == pytest.approx(self.BALANCE / get_total_multiplier(cfg))
        else:
            # Flat percentage path (no auto-calc divisor applied).
            assert result == pytest.approx(self.BALANCE * 0.10)

    @pytest.mark.parametrize("safety_type,volume_scale,max_sos,so_pct", _GRID)
    def test_fixed_base_order_parity(self, safety_type, volume_scale, max_sos, so_pct):
        """
        base_order_type == 'fixed', auto-calc on, balance > 0.

        Both safety types take the multiplier path here; the divisor must equal
        get_total_multiplier for the same config.
        """
        cfg = _cfg(
            base_order_type="fixed",
            auto_calculate_order_sizes=True,
            safety_order_type=safety_type,
            safety_order_volume_scale=volume_scale,
            max_safety_orders=max_sos,
            safety_order_percentage=so_pct,
        )
        result = calculate_base_order_size(cfg, self.BALANCE)

        if max_sos > 0:
            assert result == pytest.approx(self.BALANCE / get_total_multiplier(cfg))
        else:
            # No safety orders -> falls through to the fixed-size literal path.
            assert result == pytest.approx(cfg.get("base_order_fixed", 0.001))


class TestBaseOrderNonAutoPaths:
    """Failure / fallback cases that must NOT route through the multiplier."""

    def test_percentage_without_auto_calculate(self):
        """No auto-calc: plain percentage of balance."""
        cfg = _cfg(auto_calculate_order_sizes=False, base_order_percentage=25.0, max_safety_orders=3)
        assert calculate_base_order_size(cfg, 800.0) == pytest.approx(200.0)

    def test_fixed_without_auto_calculate_uses_literal(self):
        """No auto-calc on a fixed base order returns the configured fixed size."""
        cfg = _cfg(base_order_type="fixed", auto_calculate_order_sizes=False, base_order_fixed=0.05)
        assert calculate_base_order_size(cfg, 1000.0) == pytest.approx(0.05)

    def test_fixed_auto_calculate_zero_balance_uses_literal(self):
        """Edge: balance == 0 disables auto-calc for fixed and uses the literal."""
        cfg = _cfg(base_order_type="fixed", auto_calculate_order_sizes=True, base_order_fixed=0.02, max_safety_orders=3)
        assert calculate_base_order_size(cfg, 0.0) == pytest.approx(0.02)

    def test_divide_by_zero_guard_never_infinite(self):
        """
        Failure: a degenerate config that makes the multiplier non-positive must
        never produce Infinity or raise (CLAUDE.md rule 13).

        With so_pct=100% (1.0), volume_scale=-2, max_safety_orders=2 the geometric
        sum is ((-2)^2 - 1)/((-2) - 1) = 3/-3 = -1, so the multiplier collapses to
        1 + 1.0*(-1) = 0. The pre-refactor inline code divided by this and raised
        ZeroDivisionError; the refactor must guard and return a finite floor.
        """
        cfg = _cfg(
            base_order_type="fixed",
            auto_calculate_order_sizes=True,
            safety_order_type="percentage_of_base",
            safety_order_volume_scale=-2.0,
            max_safety_orders=2,
            safety_order_percentage=100.0,
        )
        assert get_total_multiplier(cfg) == pytest.approx(0.0)
        result = calculate_base_order_size(cfg, 1000.0)
        assert result != float("inf")
        assert result == result  # not NaN
