"""
Tests for backend/app/services/reports/report_generator_service/expense_sections.py

Covers _build_deposit_hints_html's deposit-suggestion lines, including the
"catch up to ideal pace" hint shown when a must-pay-expenses goal is behind
the ideal linear trend line.
"""

from app.services.reports.report_generator_service.expense_sections import (
    _build_deposit_hints_html,
)


class TestPaceCatchupHint:
    def test_shown_when_behind_pace(self):
        html = _build_deposit_hints_html(
            g={"deposit_pace_catchup": 12345.67},
            coverage={},
            prefix="$", fmt=",.2f", currency="USD",
        )
        assert "Catch up to ideal pace" in html
        assert "$12,345.67" in html

    def test_absent_when_on_or_ahead_of_pace(self):
        """_compute_pace_catchup_deposit already returns None when on/ahead of
        pace, so the hint line simply must not render for that None."""
        html = _build_deposit_hints_html(
            g={"deposit_pace_catchup": None},
            coverage={},
            prefix="$", fmt=",.2f", currency="USD",
        )
        assert "Catch up to ideal pace" not in html

    def test_shown_alongside_other_deposit_hints(self):
        html = _build_deposit_hints_html(
            g={"deposit_needed": 5000.0, "deposit_pace_catchup": 1200.0},
            coverage={},
            prefix="$", fmt=",.2f", currency="USD",
        )
        assert "Cover all listed expenses" in html
        assert "Catch up to ideal pace" in html
        assert "$1,200.00" in html
