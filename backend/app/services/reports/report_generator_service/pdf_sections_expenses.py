"""
PDF expense sections — coverage, deposit hints, schedules, projections, savings, expense goal.
"""

from app.utils.timeutil import utcnow
from typing import Dict
from app.services.reports.report_generator_service.expense_schedule import (
    _MONTH_ABBREVS,
    _fmt_coverage_pct,
    _format_due_label,
    _get_lookahead_items,
    _get_upcoming_items,
    _ordinal_day,
)
from app.services.reports.report_generator_service.chart_pdf_renderer import (
    _render_pdf_minimap,
    _render_pdf_trend_chart,
)
from app.services.reports.report_generator_service.pdf_text import _sanitize_for_pdf, _truncate_to_width


def _build_pdf_coverage_table(pdf, cov_items: list, pfx: str, exp_period: str):
    """Render the coverage items table (category / name / amount / status)."""
    if not cov_items:
        return
    _tbl_inset = 8
    _tbl_x = pdf.l_margin + _tbl_inset
    _tbl_w = pdf.w - pdf.l_margin - pdf.r_margin - 2 * _tbl_inset
    _buf = 4
    # Pre-compute display values
    _cov_rows = []
    for ei in cov_items:
        s = ei.get("status", "uncovered")
        badge = "OK" if s == "covered" else (
            _fmt_coverage_pct(ei.get('coverage_pct', 0))
            if s == "partial" else "X"
        )
        name = _sanitize_for_pdf(ei.get('name', ''))
        cat = ei.get('category', '')
        norm = ei.get("normalized_amount", 0)
        if ei.get("amount_mode") == "percent_of_income":
            pct_val = ei.get("percent_of_income", 0)
            basis_label = ei.get("percent_basis", "pre_tax")
            basis_str = "pre-tax" if basis_label == "pre_tax" else "post-tax"
            amt = f"{pfx}{norm:,.2f} ({pct_val:g}% {basis_str})"
        else:
            amt = f"{pfx}{norm:,.2f}/{exp_period}"
        _cov_rows.append((s, badge, name, cat, amt))
    # Measure column widths from content
    pdf.set_font("Helvetica", "", 9)
    col_status = max(
        pdf.get_string_width("Status"),
        max((pdf.get_string_width(r[1]) for r in _cov_rows), default=0),
    ) + _buf
    col_cat = max(
        pdf.get_string_width("Category"),
        max((pdf.get_string_width(r[3]) for r in _cov_rows), default=0),
    ) + _buf
    col_amt = max(
        pdf.get_string_width("Amount"),
        max((pdf.get_string_width(r[4]) for r in _cov_rows), default=0),
    ) + _buf
    col_name = _tbl_w - col_status - col_cat - col_amt
    # Ensure table fits on current page
    _cov_total_h = 5 + len(_cov_rows) * 5
    if pdf.will_page_break(_cov_total_h):
        pdf.add_page()
    # Draw header
    _tbl_y_start = pdf.get_y()
    pdf.set_font("Helvetica", "B", 8)
    pdf.set_text_color(120, 120, 120)
    pdf.set_x(_tbl_x)
    pdf.cell(col_cat, 5, "Category", new_x="RIGHT")
    pdf.cell(col_name, 5, "Name", new_x="RIGHT")
    pdf.cell(col_amt, 5, "Amount", new_x="RIGHT", align="R")
    pdf.cell(col_status, 5, "Status", new_x="LMARGIN", new_y="NEXT")
    pdf.set_draw_color(200, 200, 205)
    pdf.line(_tbl_x, pdf.get_y(), _tbl_x + _tbl_w, pdf.get_y())
    # Draw rows
    pdf.set_font("Helvetica", "", 9)
    for _ri, (s, badge, name, cat, amt) in enumerate(_cov_rows):
        pdf.set_x(_tbl_x)
        if _ri % 2 == 1:
            pdf.set_fill_color(245, 245, 250)
            pdf.rect(_tbl_x, pdf.get_y(), _tbl_w, 5, "F")
        pdf.set_text_color(120, 120, 120)
        _c_txt = _truncate_to_width(pdf, cat, col_cat)
        pdf.cell(col_cat, 5, _c_txt, new_x="RIGHT")
        pdf.set_text_color(80, 80, 80)
        _n_txt = _truncate_to_width(pdf, name, col_name)
        pdf.cell(col_name, 5, _n_txt, new_x="RIGHT")
        pdf.set_text_color(80, 80, 80)
        pdf.cell(col_amt, 5, amt, new_x="RIGHT", align="R")
        if s == "covered":
            pdf.set_text_color(34, 197, 94)
        elif s == "partial":
            pdf.set_text_color(234, 179, 8)
        else:
            pdf.set_text_color(239, 68, 68)
        pdf.cell(
            col_status, 5, badge,
            new_x="LMARGIN", new_y="NEXT",
        )
    # Table outline
    pdf.set_draw_color(200, 200, 205)
    pdf.rect(_tbl_x, _tbl_y_start, _tbl_w, _cov_total_h)
    pdf.set_draw_color(0, 0, 0)


def _build_pdf_deposit_hints(pdf, g: Dict, coverage: Dict, pfx: str, curr: str):
    """Render deposit-needed hint lines below the coverage table."""
    partial_name = coverage.get("partial_item_name")
    next_name = coverage.get("next_uncovered_name")
    dep_partial = g.get("deposit_partial")
    dep_next = g.get("deposit_next")
    _has_dep_text = False
    if partial_name and dep_partial is not None:
        if not _has_dep_text:
            pdf.set_font("Helvetica", "", 8)
            pdf.set_text_color(120, 120, 120)
            _has_dep_text = True
        pdf.cell(
            0, 5,
            f"Finish covering {partial_name}: "
            f"deposit ~{pfx}{dep_partial:,.2f} {curr}",
            new_x="LMARGIN", new_y="NEXT", align="C",
        )
    if next_name and dep_next is not None:
        label = "Then cover" if partial_name else "Cover"
        if not _has_dep_text:
            pdf.set_font("Helvetica", "", 8)
            pdf.set_text_color(120, 120, 120)
            _has_dep_text = True
        pdf.cell(
            0, 5,
            f"{label} {next_name}: "
            f"deposit ~{pfx}{dep_next:,.2f} {curr}",
            new_x="LMARGIN", new_y="NEXT", align="C",
        )
    dep = g.get("deposit_needed")
    if dep is not None:
        already = (dep_partial or 0) + (dep_next or 0)
        extra = dep - already
        if extra > 0 and already > 0:
            dep_text = (
                f"Cover all: ~{pfx}{dep:,.2f} {curr} total"
                f" (+{pfx}{extra:,.2f} {curr})"
            )
        else:
            dep_text = (
                f"Cover all: deposit ~{pfx}{dep:,.2f} {curr} total"
            )
        if not _has_dep_text:
            pdf.set_font("Helvetica", "", 8)
            pdf.set_text_color(120, 120, 120)
            _has_dep_text = True
        pdf.cell(
            0, 5, dep_text,
            new_x="LMARGIN", new_y="NEXT", align="C",
        )
    if _has_dep_text:
        pdf.ln(4)


def _build_pdf_schedule_tables(pdf, coverage: Dict, pfx: str, now, schedule_meta: Dict):
    """Render upcoming and lookahead schedule tables."""
    _upcoming = _get_upcoming_items(
        coverage.get("items", []), now,
    )
    _pw = schedule_meta.get("period_window", "full_prior")
    _show_la = schedule_meta.get("show_expense_lookahead", True)
    _lookahead = []
    if _show_la and _pw in ("mtd", "wtd", "qtd", "ytd"):
        _lookahead = _get_lookahead_items(
            coverage.get("items", []), now, _pw,
        )
    # Pre-compute display rows for both tables
    _uc_rows = []
    for _, _ei in _upcoming:
        _s = _ei.get("status", "uncovered")
        _badge = ("OK" if _s == "covered"
                  else _fmt_coverage_pct(
                      _ei.get('coverage_pct', 0))
                  if _s == "partial" else "X")
        _uc_rows.append((
            _format_due_label(_ei, now=now),
            _ei.get('category', ''),
            _sanitize_for_pdf(_ei.get('name', '')),
            f"{pfx}{_ei.get('amount', 0):,.2f}",
            _s, _badge,
        ))
    _la_rows = []
    for _, _la_ei in _lookahead:
        _la_s = _la_ei.get("status", "uncovered")
        _la_badge = ("OK" if _la_s == "covered"
                     else _fmt_coverage_pct(
                         _la_ei.get('coverage_pct', 0))
                     if _la_s == "partial" else "X")
        _la_due = _la_ei.get("_lookahead_due_date")
        if _la_due:
            _la_lbl = (
                f"{_MONTH_ABBREVS[_la_due.month - 1]} "
                f"{_ordinal_day(_la_due.day)}"
            )
        else:
            _la_lbl = _format_due_label(_la_ei, now=now)
        _la_rows.append((
            _la_lbl,
            _la_ei.get('category', ''),
            _sanitize_for_pdf(_la_ei.get('name', '')),
            f"{pfx}{_la_ei.get('amount', 0):,.2f}",
            _la_s, _la_badge,
        ))
    # Measure shared column widths across both tables
    _uc_inset = 8
    _uc_x = pdf.l_margin + _uc_inset
    _uc_w = pdf.w - pdf.l_margin - pdf.r_margin - 2 * _uc_inset
    _all_sched = _uc_rows + _la_rows
    if _all_sched:
        _buf = 4
        pdf.set_font("Helvetica", "", 9)
        uc_due = max(
            pdf.get_string_width("Due"),
            max((pdf.get_string_width(r[0]) for r in _all_sched), default=0),
        ) + _buf
        uc_cat = max(
            pdf.get_string_width("Category"),
            max((pdf.get_string_width(r[1]) for r in _all_sched), default=0),
        ) + _buf
        uc_amt = max(
            pdf.get_string_width("Amount"),
            max((pdf.get_string_width(r[3]) for r in _all_sched), default=0),
        ) + _buf
        uc_status = max(
            pdf.get_string_width("Status"),
            max((pdf.get_string_width(r[5]) for r in _all_sched), default=0),
        ) + _buf
        uc_name = _uc_w - uc_due - uc_cat - uc_amt - uc_status
    # --- Upcoming table ---
    if _uc_rows:
        # Ensure upcoming table fits on current page
        _uc_total_h = 5 + len(_uc_rows) * 5
        if pdf.will_page_break(6 + _uc_total_h):
            pdf.add_page()
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_text_color(80, 80, 80)
        pdf.cell(
            0, 6, "Upcoming:",
            new_x="LMARGIN", new_y="NEXT",
        )
        _uc_y_start = pdf.get_y()
        pdf.set_font("Helvetica", "B", 8)
        pdf.set_text_color(120, 120, 120)
        pdf.set_x(_uc_x)
        pdf.cell(uc_due, 5, "Due", new_x="RIGHT")
        pdf.cell(uc_cat, 5, "Category", new_x="RIGHT")
        pdf.cell(uc_name, 5, "Name", new_x="RIGHT")
        pdf.cell(uc_amt, 5, "Amount", new_x="RIGHT", align="R")
        pdf.cell(uc_status, 5, "Status", new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(200, 200, 205)
        pdf.line(_uc_x, pdf.get_y(), _uc_x + _uc_w, pdf.get_y())
        pdf.set_font("Helvetica", "", 9)
        for _ri, (due, cat, name, amt, _s, badge) in enumerate(_uc_rows):
            pdf.set_x(_uc_x)
            if _ri % 2 == 1:
                pdf.set_fill_color(245, 245, 250)
                pdf.rect(_uc_x, pdf.get_y(), _uc_w, 5, "F")
            pdf.set_text_color(80, 80, 80)
            pdf.cell(uc_due, 5, due, new_x="RIGHT")
            pdf.set_text_color(120, 120, 120)
            _c_txt = _truncate_to_width(pdf, cat, uc_cat)
            pdf.cell(uc_cat, 5, _c_txt, new_x="RIGHT")
            pdf.set_text_color(80, 80, 80)
            _n_txt = _truncate_to_width(pdf, name, uc_name)
            pdf.cell(uc_name, 5, _n_txt, new_x="RIGHT")
            pdf.cell(uc_amt, 5, amt, new_x="RIGHT", align="R")
            if _s == "covered":
                pdf.set_text_color(34, 197, 94)
            elif _s == "partial":
                pdf.set_text_color(234, 179, 8)
            else:
                pdf.set_text_color(239, 68, 68)
            pdf.cell(
                uc_status, 5, badge,
                new_x="LMARGIN", new_y="NEXT",
            )
        pdf.set_draw_color(200, 200, 205)
        pdf.rect(_uc_x, _uc_y_start, _uc_w, _uc_total_h)
        pdf.set_draw_color(0, 0, 0)
    # --- Lookahead table ---
    if _la_rows:
        pdf.ln(3)
        # Ensure lookahead table fits on current page
        _la_total_h = 5 + len(_la_rows) * 5
        if pdf.will_page_break(6 + _la_total_h):
            pdf.add_page()
        _la_labels = {
            "mtd": "Next Month",
            "wtd": "Next Week",
            "qtd": "Next Quarter",
            "ytd": "Next Year",
        }
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_text_color(150, 150, 150)
        pdf.cell(
            0, 6,
            f"{_la_labels.get(_pw, 'Next Period')} Preview:",
            new_x="LMARGIN", new_y="NEXT",
        )
        _la_y_start = pdf.get_y()
        pdf.set_font("Helvetica", "B", 8)
        pdf.set_text_color(150, 150, 150)
        pdf.set_x(_uc_x)
        pdf.cell(uc_due, 5, "Due", new_x="RIGHT")
        pdf.cell(uc_cat, 5, "Category", new_x="RIGHT")
        pdf.cell(uc_name, 5, "Name", new_x="RIGHT")
        pdf.cell(uc_amt, 5, "Amount", new_x="RIGHT", align="R")
        pdf.cell(uc_status, 5, "Status", new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(200, 200, 205)
        pdf.line(_uc_x, pdf.get_y(), _uc_x + _uc_w, pdf.get_y())
        pdf.set_font("Helvetica", "", 9)
        pdf.set_text_color(150, 150, 150)
        for _ri, (due, cat, name, amt, _s, badge) in enumerate(_la_rows):
            pdf.set_x(_uc_x)
            if _ri % 2 == 1:
                pdf.set_fill_color(245, 245, 250)
                pdf.rect(_uc_x, pdf.get_y(), _uc_w, 5, "F")
            pdf.cell(uc_due, 5, due, new_x="RIGHT")
            _c_txt = _truncate_to_width(pdf, cat, uc_cat)
            pdf.cell(uc_cat, 5, _c_txt, new_x="RIGHT")
            _n_txt = _truncate_to_width(pdf, name, uc_name)
            pdf.cell(uc_name, 5, _n_txt, new_x="RIGHT")
            pdf.cell(uc_amt, 5, amt, new_x="RIGHT", align="R")
            if _s == "covered":
                pdf.set_text_color(34, 197, 94)
            elif _s == "partial":
                pdf.set_text_color(234, 179, 8)
            else:
                pdf.set_text_color(239, 68, 68)
            pdf.cell(
                uc_status, 5, badge,
                new_x="LMARGIN", new_y="NEXT",
            )
            pdf.set_text_color(150, 150, 150)
        pdf.set_draw_color(200, 200, 205)
        pdf.rect(_uc_x, _la_y_start, _uc_w, _la_total_h)
        pdf.set_draw_color(0, 0, 0)
        pdf.set_text_color(80, 80, 80)


def _build_pdf_expense_projections(pdf, g: Dict, pfx: str, curr: str,
                                   exp_period: str, total_exp: float):
    """Render the projections section (daily income, linear/compound, deposits)."""
    _daily_inc = g.get("current_daily_income", 0)
    _proj_lin = g.get("projected_income")
    _proj_cmp = g.get("projected_income_compound")
    if not (_daily_inc or _proj_lin or _proj_cmp):
        return
    pdf.ln(3)
    _tax = g.get("tax_withholding_pct", 0)
    _atf = (1 - _tax / 100) if _tax < 100 else 0
    _lin_at = (_proj_lin or 0) * _atf
    _cmp_at = (_proj_cmp or 0) * _atf
    _dep_lin = g.get("deposit_needed")
    _dep_cmp = g.get("deposit_needed_compound")
    pdf.set_font("Helvetica", "B", 9)
    pdf.set_text_color(80, 80, 80)
    pdf.cell(
        0, 6, "Projections:",
        new_x="LMARGIN", new_y="NEXT",
    )
    pdf.set_font("Helvetica", "", 9)
    _proj_rows = [
        ("Target", f"{pfx}{total_exp:,.2f} {curr}/{exp_period}"),
        ("Daily Avg Income", f"{pfx}{_daily_inc:,.2f} {curr}"),
        ("Linear (after tax)", f"{pfx}{_lin_at:,.2f} {curr}/{exp_period}"),
        ("Compound (after tax)", f"{pfx}{_cmp_at:,.2f} {curr}/{exp_period}"),
    ]
    if _dep_lin is not None:
        _proj_rows.append(("Deposit Needed (Linear)", f"{pfx}{_dep_lin:,.2f}"))
    if _dep_cmp is not None:
        _proj_rows.append(("Deposit Needed (Compound)", f"{pfx}{_dep_cmp:,.2f}"))
    _smp = g.get("sample_trades", 0)
    _lbk = g.get("lookback_days_used", 0)
    _proj_rows.append(("Based on", f"{_smp} trades over {_lbk} days"))
    for _lbl, _val in _proj_rows:
        pdf.set_text_color(100, 100, 100)
        pdf.cell(55, 5, f"  {_lbl}:", new_x="RIGHT")
        pdf.set_text_color(30, 30, 30)
        pdf.cell(0, 5, _val, new_x="LMARGIN", new_y="NEXT")


def _build_pdf_savings_targets(pdf, savings_targets: list, pfx: str, exp_period: str):
    """Render the Savings Targets section below the expense coverage table."""
    if not savings_targets:
        return

    _tbl_inset = 8
    _tbl_x = pdf.l_margin + _tbl_inset
    _tbl_w = pdf.w - pdf.l_margin - pdf.r_margin - 2 * _tbl_inset

    # Section header
    pdf.set_font("Helvetica", "B", 9)
    pdf.set_text_color(16, 185, 129)  # emerald-500
    pdf.set_x(_tbl_x)
    pdf.cell(0, 6, "Savings Targets", new_x="LMARGIN", new_y="NEXT")

    # Pre-compute rows
    _rows = []
    for st in savings_targets:
        name = _sanitize_for_pdf(st.get("name", ""))
        recur = " (recurring)" if st.get("is_recurring") else ""
        target_amt = st.get("target_amount", 0) or 0
        target_date = st.get("target_date", "") or ""
        cap_req = st.get("capital_required", 0) or 0
        dyn_res = st.get("dynamic_reserved", st.get("current_balance", 0)) or 0
        cap_gap = st.get("capital_gap", max(0.0, cap_req - dyn_res)) or 0
        status = st.get("waterfall_status", "") or st.get("status", "")

        if status == "blocked":
            status_txt = f"Blocked (need {pfx}{cap_req:,.2f})"
        elif cap_gap <= 0 and cap_req > 0:
            status_txt = f"Reserved: {pfx}{dyn_res:,.2f} OK"
        elif cap_req > 0:
            funded_pct = round(dyn_res / cap_req * 100, 0) if cap_req > 0 else 0
            status_txt = f"{funded_pct:.0f}% funded ({pfx}{dyn_res:,.2f}/{pfx}{cap_req:,.2f})"
        else:
            status_txt = "no target set"

        due = target_date[:10] if len(target_date) >= 10 else target_date
        target_str = f"{pfx}{target_amt:,.2f}" + (f" by {due}" if due else "")
        _rows.append((name + recur, target_str, status_txt, cap_gap))

    pdf.set_font("Helvetica", "", 9)
    col_name_w = _tbl_w * 0.40
    col_target_w = _tbl_w * 0.25
    col_status_w = _tbl_w - col_name_w - col_target_w

    _cov_total_h = 5 + len(_rows) * 5
    if pdf.will_page_break(_cov_total_h):
        pdf.add_page()

    # Header row
    _tbl_y_start = pdf.get_y()
    pdf.set_font("Helvetica", "B", 8)
    pdf.set_text_color(120, 120, 120)
    pdf.set_x(_tbl_x)
    pdf.cell(col_name_w, 5, "Name", new_x="RIGHT")
    pdf.cell(col_target_w, 5, "Target", new_x="RIGHT", align="R")
    pdf.cell(col_status_w, 5, "Status", new_x="LMARGIN", new_y="NEXT")
    pdf.set_draw_color(200, 200, 205)
    pdf.line(_tbl_x, pdf.get_y(), _tbl_x + _tbl_w, pdf.get_y())

    # Data rows
    pdf.set_font("Helvetica", "", 9)
    for _ri, (name, target_str, status_txt, cap_gap) in enumerate(_rows):
        pdf.set_x(_tbl_x)
        if _ri % 2 == 1:
            pdf.set_fill_color(245, 250, 248)
            pdf.rect(_tbl_x, pdf.get_y(), _tbl_w, 5, "F")
        pdf.set_text_color(80, 80, 80)
        pdf.cell(col_name_w, 5, _truncate_to_width(pdf, name, col_name_w), new_x="RIGHT")
        pdf.set_text_color(100, 100, 100)
        pdf.cell(col_target_w, 5, _truncate_to_width(pdf, target_str, col_target_w),
                 new_x="RIGHT", align="R")
        if cap_gap <= 0:
            pdf.set_text_color(34, 197, 94)   # green — on track
        else:
            pdf.set_text_color(234, 179, 8)   # amber — behind
        pdf.cell(col_status_w, 5, _truncate_to_width(pdf, status_txt, col_status_w),
                 new_x="LMARGIN", new_y="NEXT")

    pdf.set_draw_color(200, 200, 205)
    pdf.rect(_tbl_x, _tbl_y_start, _tbl_w, _cov_total_h)
    pdf.set_draw_color(0, 0, 0)
    pdf.set_text_color(30, 30, 30)
    pdf.ln(3)


def _build_pdf_expense_goal(pdf, g: Dict, report_data: Dict, brand_rgb: tuple):
    """Render a single expense coverage goal with tables and projections."""
    br, bg, bb = brand_rgb
    curr = g.get("target_currency", "USD")
    pfx = "$" if curr == "USD" else ""
    pdf.set_text_color(30, 30, 30)
    coverage = g.get("expense_coverage", {})
    exp_period = g.get("expense_period", "monthly")
    cov_pct = coverage.get("coverage_pct", 0)
    total_exp = coverage.get("total_expenses", 0)
    income_at = coverage.get("income_after_tax", 0)
    pdf.set_font("Helvetica", "B", 10)
    goal_name = _sanitize_for_pdf(g.get("name", ""))
    pdf.cell(
        0, 7,
        f"{goal_name} - Returns Cover "
        f"{_fmt_coverage_pct(cov_pct)} of "
        f"{exp_period.capitalize()} Expenses",
        new_x="LMARGIN", new_y="NEXT",
    )
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(80, 80, 80)
    pdf.cell(
        0, 6,
        f"Total Required: {pfx}{total_exp:,.2f} {curr}/{exp_period} | "
        f"Income after tax: {pfx}{income_at:,.2f}",
        new_x="LMARGIN", new_y="NEXT",
    )
    # Trend chart
    trend_data = g.get("trend_data")
    if trend_data:
        _render_pdf_trend_chart(pdf, trend_data, (br, bg, bb))
    # Minimap
    chart_settings = g.get("chart_settings", {})
    if chart_settings.get("show_minimap"):
        try:
            _render_pdf_minimap(
                pdf,
                chart_settings.get("full_data_points", []),
                chart_settings.get("horizon_date", ""),
                chart_settings["target_date"],
                (br, bg, bb),
            )
        except (KeyError, ValueError):
            pass
    # Coverage items table (expense items only)
    _build_pdf_coverage_table(pdf, coverage.get("items", []), pfx, exp_period)
    # Savings targets section (separate from expense items)
    _build_pdf_savings_targets(pdf, coverage.get("savings_targets", []), pfx, exp_period)
    # Expense changes from prior report
    _render_expense_changes_pdf(
        pdf, g.get("expense_changes"), pfx, curr,
    )
    # Deposit hints
    _build_pdf_deposit_hints(pdf, g, coverage, pfx, curr)
    # Schedule tables (upcoming + lookahead)
    _now = utcnow()
    _meta = report_data.get("_schedule_meta", {})
    _build_pdf_schedule_tables(pdf, coverage, pfx, _now, _meta)
    # Projections
    _build_pdf_expense_projections(pdf, g, pfx, curr, exp_period, total_exp)
    pdf.set_font("Helvetica", "", 10)


def _render_expense_changes_pdf(pdf, changes: dict, prefix: str, curr: str):
    """Render expense changes section into PDF.

    Args:
        pdf: FPDF instance.
        changes: Dict with keys: increased, decreased, added, removed.
        prefix: Currency prefix ("$" or "").
        curr: Currency label ("USD" or "BTC").
    """
    if not changes:
        return

    section_config = [
        ("increased", "Increased", (239, 68, 68)),       # red
        ("decreased", "Decreased", (16, 185, 129)),      # green
        ("added", "Added", (245, 158, 11)),              # amber
        ("removed", "Removed", (16, 185, 129)),          # green
    ]

    has_any = any(changes.get(k) for k, _, _ in section_config)
    if not has_any:
        return

    # Estimate height needed (header + items)
    total_items = sum(len(changes.get(k, [])) for k, _, _ in section_config)
    est_height = 8 + total_items * 5 + 4 * 6  # header + rows + sub-headers
    if pdf.will_page_break(est_height):
        pdf.add_page()

    # Section header
    pdf.set_draw_color(180, 180, 190)
    y = pdf.get_y()
    pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
    pdf.ln(2)
    pdf.set_font("Helvetica", "B", 9)
    pdf.set_text_color(100, 100, 110)
    pdf.cell(0, 5, "Changes from Prior Report", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)

    fmt = ".8f" if curr == "BTC" else ",.2f"

    for key, label, (r, g_c, b) in section_config:
        items = changes.get(key)
        if not items:
            continue

        pdf.set_font("Helvetica", "B", 8)
        pdf.set_text_color(r, g_c, b)
        pdf.cell(0, 5, label, new_x="LMARGIN", new_y="NEXT")

        pdf.set_font("Helvetica", "", 8)
        for item in items:
            name = _sanitize_for_pdf(item.get("name", ""))
            amount = item.get("amount", 0)

            if key in ("increased", "decreased"):
                delta = item.get("delta", 0)
                pct = item.get("pct_delta", 0)
                sign = "+" if delta > 0 else ""
                right_text = (
                    f"{prefix}{amount:{fmt}}  "
                    f"{sign}{prefix}{delta:{fmt}} ({sign}{pct:.1f}%)"
                )
            elif key == "added":
                right_text = f"{prefix}{amount:{fmt}}  (new)"
            else:
                right_text = f"-{prefix}{amount:{fmt}}  (removed)"

            pdf.set_text_color(80, 80, 80)
            name_w = pdf.w - pdf.l_margin - pdf.r_margin - pdf.get_string_width(right_text) - 4
            name_txt = _truncate_to_width(pdf, name, name_w)
            pdf.cell(name_w, 4, name_txt, new_x="RIGHT")
            pdf.set_text_color(r, g_c, b)
            pdf.cell(0, 4, right_text, new_x="LMARGIN", new_y="NEXT", align="R")

    pdf.ln(2)
    pdf.set_draw_color(0, 0, 0)
