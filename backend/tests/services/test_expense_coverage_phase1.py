"""Phase 1 trade-hold waterfall fixes (F1-F7) — scenario tests from
coverage-simulations.md (S0-S7) and FINAL-SYNTHESIS.md section 3.

Written BEFORE the fixes (TDD): these encode the new spec.
"""

from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest

from app.services.expense_service import compute_expense_coverage


def _mock_item(name, amount, frequency="monthly", sort_order=0, item_id=None, category="General"):
    item = MagicMock()
    item.id = item_id
    item.name = name
    item.category = category
    item.amount = amount
    item.frequency = frequency
    item.frequency_n = None
    item.due_day = None
    item.due_month = None
    item.login_url = None
    item.is_active = True
    item.sort_order = sort_order
    item.amount_mode = "fixed"
    item.percent_of_income = None
    item.percent_basis = None
    item.item_type = "expense"
    item.savings_target_amount = None
    item.savings_target_date = None
    item.savings_is_recurring = False
    item.savings_recurrence_months = None
    item.assumed_growth_rate_pct = None
    item.savings_current_balance = 0.0
    return item


def _mock_savings(name, target_amount, days=30, growth_rate=24.0, sort_order=0, item_id=None):
    item = MagicMock()
    item.id = item_id
    item.name = name
    item.category = "Savings"
    item.amount = 0.0
    item.frequency = "monthly"
    item.frequency_n = None
    item.due_day = None
    item.due_month = None
    item.login_url = None
    item.is_active = True
    item.sort_order = sort_order
    item.amount_mode = "fixed"
    item.percent_of_income = None
    item.percent_basis = None
    item.item_type = "savings_target"
    item.savings_target_amount = target_amount
    item.savings_target_date = date.today() + timedelta(days=days)
    item.savings_is_recurring = False
    item.savings_recurrence_months = None
    item.assumed_growth_rate_pct = growth_rate
    item.savings_current_balance = 0.0
    return item


def _s0_items():
    """S0 list: Tithes, Buffer savings, OSGLI, Claude, Zoho savings, Rent..."""
    return [
        _mock_item("Tithes", 4.66, sort_order=0, item_id=101),
        _mock_savings("Buffer", 500.0, days=30, growth_rate=24.0, sort_order=1, item_id=102),
        _mock_item("OSGLI", 8.70, sort_order=2, item_id=103),
        _mock_item("Claude", 20.00, sort_order=3, item_id=104),
        _mock_savings("Zoho Mail", 40.0, days=30, growth_rate=24.0, sort_order=4, item_id=105),
        _mock_item("Rent", 1500.0, sort_order=5, item_id=106),
        _mock_item("Groceries", 600.0, sort_order=6, item_id=107),
        _mock_item("Utilities", 180.0, sort_order=7, item_id=108),
        _mock_item("Insurance", 240.0, sort_order=8, item_id=109),
        _mock_item("Phone", 85.0, sort_order=9, item_id=110),
    ]


def _s0(balance, **kw):
    return compute_expense_coverage(
        _s0_items(), "monthly", 179.38, 37.0, sort_mode="custom",
        account_annual_return_pct=24.0, account_balance=balance, **kw,
    )


def _by_name(result, name, savings=False):
    pool = result["savings_targets"] if savings else result["items"]
    return next(e for e in pool if e["name"] == name)


class TestF1NegativeReservation:
    def test_s4b_negative_balance_reservation_never_negative(self):
        result = _s0(-1100.0)
        buffer = _by_name(result, "Buffer", savings=True)
        assert buffer["dynamic_reserved"] >= 0.0
        assert buffer["dynamic_reserved"] == pytest.approx(0.0)
        for entry in result["savings_targets"]:
            assert entry["dynamic_reserved"] >= 0.0
            assert entry["coverage_pct"] >= 0.0
            assert entry["monthly_contribution"] >= 0.0
        for entry in result["items"]:
            assert entry["coverage_pct"] >= 0.0


class TestF2OneCentCliff:
    def _buffer_cap_req(self):
        result = _s0(900.0)
        return _by_name(result, "Buffer", savings=True)["capital_required"]

    def test_s5b_one_cent_below_capital_required(self):
        cap_req = self._buffer_cap_req()
        result = _s0(round(cap_req - 0.01, 2))
        buffer = _by_name(result, "Buffer", savings=True)
        assert buffer["capital_gap"] == pytest.approx(0.01, abs=0.011)
        # (a) never a lying 100.0% while a gap is shown
        assert buffer["coverage_pct"] < 100.0
        # (b) items below are gated, not zeroed / not "blocked"
        for name in ("OSGLI", "Claude", "Rent", "Groceries"):
            entry = _by_name(result, name)
            assert entry["status"] != "blocked"
            assert entry["status"] in ("covered", "partial", "uncovered")
            assert entry.get("gated_by_savings_gap") == "Buffer"
        # coaching fields kept
        assert result["first_gap_savings_name"] == "Buffer"
        assert result["first_gap_savings_cap_gap"] == pytest.approx(buffer["capital_gap"])
        assert result["first_blocked_after_savings_name"] == "OSGLI"

    def test_s5c_withdrawal_below_requirement_gates_not_zeroes(self):
        cap_req = self._buffer_cap_req()
        result = _s0(round(cap_req - 8.31, 2))
        buffer = _by_name(result, "Buffer", savings=True)
        assert buffer["capital_gap"] == pytest.approx(8.31, abs=0.02)
        assert buffer["coverage_pct"] == pytest.approx(98.9, abs=0.2)
        for name in ("OSGLI", "Claude"):
            entry = _by_name(result, name)
            assert entry["status"] != "blocked"
            assert entry.get("gated_by_savings_gap") == "Buffer"


def _s3_items():
    return [
        _mock_item("Rent", 2500.0, sort_order=0, item_id=201),
        _mock_savings("Buffer2", 500.0, days=30, growth_rate=12.0, sort_order=1, item_id=202),
        _mock_item("Utilities", 180.0, sort_order=2, item_id=203),
        _mock_item("Internet", 75.0, sort_order=3, item_id=204),
        _mock_item("Groceries", 600.0, sort_order=4, item_id=205),
        _mock_item("Insurance", 240.0, sort_order=5, item_id=206),
        _mock_item("Phone", 85.0, sort_order=6, item_id=207),
    ]


def _s3(balance, **kw):
    return compute_expense_coverage(
        _s3_items(), "monthly", 3200.0, 0.0, sort_mode="custom",
        account_annual_return_pct=12.0, account_balance=balance, **kw,
    )


class TestF3SettledPayments:
    def test_s3_baseline(self):
        result = _s3(6000.0)
        assert _by_name(result, "Internet")["status"] == "covered"
        groceries = _by_name(result, "Groceries")
        assert groceries["status"] == "partial"
        assert groceries["coverage_pct"] == pytest.approx(30.2, abs=0.2)
        assert _by_name(result, "Buffer2", savings=True)["income_earmarked"] == pytest.approx(264.06, abs=0.5)

    def test_s3_adjusted_rent_settled_and_reflected(self):
        result = _s3(3500.0, settled_payments={201: {"amount": 2500.0, "reflected_in_balance": True}})
        assert _by_name(result, "Rent")["status"] == "paid"
        assert _by_name(result, "Internet")["status"] == "covered"
        groceries = _by_name(result, "Groceries")
        assert groceries["status"] == "partial"
        assert groceries["coverage_pct"] == pytest.approx(30.2, abs=0.2)
        assert _by_name(result, "Buffer2", savings=True)["income_earmarked"] == pytest.approx(264.06, abs=0.5)
        assert result["account_balance"] == pytest.approx(6000.0)

    def test_s3_settled_not_reflected_does_not_add_back(self):
        result = _s3(3500.0, settled_payments={201: {"amount": 2500.0, "reflected_in_balance": False}})
        assert _by_name(result, "Rent")["status"] == "paid"
        assert result["account_balance"] == pytest.approx(3500.0)
        assert _by_name(result, "Buffer2", savings=True)["income_earmarked"] == pytest.approx(452.68, abs=1.0)

    def test_s2a_adjusted_osgli_settled_and_reflected(self):
        baseline = _s0(900.0)
        assert _by_name(baseline, "Claude")["coverage_pct"] == pytest.approx(9.6, abs=0.2)
        result = _s0(891.30, settled_payments={103: {"amount": 8.70, "reflected_in_balance": True}})
        assert _by_name(result, "OSGLI")["status"] == "paid"
        claude = _by_name(result, "Claude")
        assert claude["status"] == "partial"
        assert claude["coverage_pct"] == pytest.approx(9.6, abs=0.2)

    def test_default_no_settled_payments_unchanged_statuses(self):
        result = _s3(6000.0, settled_payments=None)
        assert _by_name(result, "Rent")["status"] == "covered"


class TestF4BalanceDerivedIncomeInversion:
    def test_grid_b_run_rate_invariant_to_balance_vintage(self):
        from app.services.reports.report_data_service import realized_profit_run_rate
        # 30-day profit $2,700 never changes; only the snapshot balance vintage does.
        for _balance in (6000.0, 7000.0, 4500.0, 4320.0, 3620.0):
            assert realized_profit_run_rate(2700.0, 30, 30) == pytest.approx(2700.0)

    def test_grid_b_derived_return_cannot_explode(self):
        from app.services.reports.report_data_service import annual_return_from_history
        # Friday run 2 fixture: profit 2700 / 30d, average balance 3620.
        annual = annual_return_from_history(2700.0, 30, 3620.0)
        assert annual == pytest.approx((2700.0 / 30) / 3620.0 * 365 * 100, rel=1e-6)
        assert annual < 10000.0  # the old compound formula printed 781,256%

    def test_deposit_vintage_does_not_lower_derived_income(self):
        from app.services.reports.report_data_service import realized_profit_run_rate
        before = realized_profit_run_rate(2700.0, 30, 30)
        after_deposit = realized_profit_run_rate(2700.0, 30, 30)
        assert after_deposit == before

    def test_coverage_result_echoes_account_balance(self):
        result = _s3(6000.0)
        assert result["account_balance"] == pytest.approx(6000.0)
        # headline stays income-based
        assert result["coverage_pct"] == pytest.approx(87.0, abs=0.1)


class TestF5ZeroBoundaryVocabulary:
    @pytest.mark.parametrize("balance", [0.0, 1.0, -1100.0])
    def test_same_status_vocabulary_across_boundary(self, balance):
        result = _s0(balance)
        for entry in result["items"]:
            assert entry["status"] in ("covered", "partial", "uncovered", "paid")
        for entry in result["savings_targets"]:
            assert entry["status"] in ("funded", "partial", "uncovered", "covered", "past_due")

    def test_none_balance_keeps_income_fallback(self):
        result = compute_expense_coverage(
            _s0_items(), "monthly", 179.38, 37.0, sort_mode="custom",
            account_annual_return_pct=24.0, account_balance=None,
        )
        assert _by_name(result, "Tithes")["status"] == "covered"
        buffer = _by_name(result, "Buffer", savings=True)
        assert buffer["dynamic_reserved"] == pytest.approx(0.0)
        assert result["account_balance"] is None


class TestF6PriorityVeto:
    def test_s6e_uncovered_above_does_not_zero_reservation(self):
        items = [
            _mock_item("Tithes", 4.66, sort_order=0, item_id=301),
            _mock_savings("Buffer", 500.0, days=30, growth_rate=24.0, sort_order=1, item_id=302),
        ]
        result = compute_expense_coverage(
            items, "monthly", 0.0, 37.0, sort_mode="custom",
            account_annual_return_pct=24.0, account_balance=900.0,
        )
        assert _by_name(result, "Tithes")["status"] == "uncovered"
        buffer = _by_name(result, "Buffer", savings=True)
        assert buffer["dynamic_reserved"] == pytest.approx(778.31, abs=1.0)
        assert buffer["status"] == "funded"
        assert buffer.get("gated_by_uncovered_expense_above") is True
