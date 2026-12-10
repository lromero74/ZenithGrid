"""
PDF capital sections — capital movement, comparison, AI summary.
"""

from typing import Dict
from app.services.reports.report_generator_service.html_builder import _normalize_ai_summary, _transfer_label
from app.services.reports.report_generator_service.pdf_text import (
    _render_pdf_tiers,
    _sanitize_for_pdf,
    _truncate_to_width,
)


def _build_pdf_capital_movement(pdf, report_data: Dict):
    """Render Capital Movements: trading summary, staking rewards, and transfers table."""
    pdf_trade_summary = report_data.get("trade_summary")
    pdf_transfers = report_data.get("transfer_records", [])
    pdf_has_trades = (
        pdf_trade_summary
        and pdf_trade_summary.get("total_trades", 0) > 0
    )

    if not pdf_has_trades and not pdf_transfers:
        return

    pdf.ln(6)
    pdf.set_font("Helvetica", "B", 12)
    pdf.set_text_color(30, 30, 30)
    pdf.cell(
        0, 8, "Capital Movements",
        new_x="LMARGIN", new_y="NEXT",
    )
    pdf.ln(2)

    # Trading summary row
    if pdf_has_trades:
        ts = pdf_trade_summary
        net = ts["net_profit_usd"]
        t_sign = "+" if net >= 0 else ""
        w = ts["winning_trades"]
        lo = ts["losing_trades"]
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(30, 30, 30)
        pdf.cell(
            80, 7,
            f"Trading: {ts['total_trades']} trades ({w}W/{lo}L)",
            new_x="RIGHT",
        )
        pdf.cell(
            0, 7, f"{t_sign}${abs(net):,.2f}",
            new_x="LMARGIN", new_y="NEXT", align="R",
        )
        pdf.set_font("Helvetica", "", 10)
        pdf.ln(2)

    # Staking rewards summary row (aggregated)
    pdf_staking = [
        r for r in pdf_transfers
        if r.get("original_type") == "send" and r.get("type") == "deposit"
    ]
    pdf_other = [r for r in pdf_transfers if r not in pdf_staking]
    if pdf_staking:
        stk_total = sum(abs(r.get("amount_usd", 0)) for r in pdf_staking)
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(30, 30, 30)
        pdf.cell(
            80, 7,
            f"Staking Rewards: {len(pdf_staking)} deposits",
            new_x="RIGHT",
        )
        pdf.cell(
            0, 7, f"+${stk_total:,.2f}",
            new_x="LMARGIN", new_y="NEXT", align="R",
        )
        pdf.set_font("Helvetica", "", 10)
        pdf.ln(2)

    # Individual transfers table (styled)
    if pdf_other:
        _tf_inset = 8
        _tf_x = pdf.l_margin + _tf_inset
        _tf_w = pdf.w - pdf.l_margin - pdf.r_margin - 2 * _tf_inset
        _tf_buf = 4
        # Pre-compute row display values
        _tf_rows = []
        for trec in pdf_other:
            t_date = trec.get("date", "")
            t_type = _transfer_label(trec)
            t_amt = abs(trec.get("amount_usd", 0))
            t_sign = "+" if trec.get("type") == "deposit" else "-"
            _tf_rows.append((t_date, t_type, f"{t_sign}${t_amt:,.2f}"))
        # Measure column widths
        pdf.set_font("Helvetica", "", 9)
        col_date = max(
            pdf.get_string_width("Date"),
            max((pdf.get_string_width(r[0]) for r in _tf_rows), default=0),
        ) + _tf_buf
        col_amt = max(
            pdf.get_string_width("Amount"),
            max((pdf.get_string_width(r[2]) for r in _tf_rows), default=0),
        ) + _tf_buf
        col_type = _tf_w - col_date - col_amt
        # Ensure table fits on current page to avoid split border
        _tf_total_h = 5 + len(_tf_rows) * 5
        if pdf.will_page_break(_tf_total_h):
            pdf.add_page()
        # Header
        _tf_y_start = pdf.get_y()
        pdf.set_font("Helvetica", "B", 8)
        pdf.set_text_color(120, 120, 120)
        pdf.set_x(_tf_x)
        pdf.cell(col_date, 5, "Date", new_x="RIGHT")
        pdf.cell(col_type, 5, "Type", new_x="RIGHT")
        pdf.cell(
            col_amt, 5, "Amount",
            new_x="LMARGIN", new_y="NEXT", align="R",
        )
        pdf.set_draw_color(200, 200, 205)
        pdf.line(_tf_x, pdf.get_y(), _tf_x + _tf_w, pdf.get_y())
        # Rows
        pdf.set_font("Helvetica", "", 9)
        for _ri, (t_date, t_type, t_amt_str) in enumerate(_tf_rows):
            pdf.set_x(_tf_x)
            if _ri % 2 == 1:
                pdf.set_fill_color(245, 245, 250)
                pdf.rect(_tf_x, pdf.get_y(), _tf_w, 5, "F")
            pdf.set_text_color(100, 100, 100)
            pdf.cell(col_date, 5, t_date, new_x="RIGHT")
            pdf.set_text_color(80, 80, 80)
            _t_txt = _truncate_to_width(pdf, t_type, col_type)
            pdf.cell(col_type, 5, _t_txt, new_x="RIGHT")
            pdf.set_text_color(30, 30, 30)
            pdf.set_font("Helvetica", "B", 9)
            pdf.cell(
                col_amt, 5, t_amt_str,
                new_x="LMARGIN", new_y="NEXT", align="R",
            )
            pdf.set_font("Helvetica", "", 9)
        # Table outline
        pdf.set_draw_color(200, 200, 205)
        pdf.rect(
            _tf_x, _tf_y_start, _tf_w, _tf_total_h,
        )
        pdf.set_draw_color(0, 0, 0)


def _build_pdf_comparison(pdf, report_data: Dict):
    """Render the Prior Period Comparison section."""
    prior = report_data.get("prior_period")
    if not prior:
        return

    value_usd = report_data.get("account_value_usd", 0)
    profit_usd = report_data.get("period_profit_usd", 0)

    pdf.ln(6)
    pdf.set_font("Helvetica", "B", 12)
    pdf.set_text_color(30, 30, 30)
    pdf.cell(0, 8, "Period Comparison", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font("Helvetica", "", 10)

    comparisons = [
        ("Account Value",
         f"${value_usd:,.2f}",
         f"${prior.get('account_value_usd', 0):,.2f}"),
        ("Period Profit",
         f"${profit_usd:,.2f}",
         f"${prior.get('period_profit_usd', 0):,.2f}"),
    ]
    for label, current, previous in comparisons:
        pdf.set_text_color(100, 100, 100)
        pdf.cell(0, 7, f"{label}: {current} (prev: {previous})",
                 new_x="LMARGIN", new_y="NEXT")


def _build_pdf_ai_section(pdf, report_data: Dict, brand_rgb: tuple):
    """Render the AI Summary section with tiered or legacy plain text."""
    br, bg, bb = brand_rgb
    raw_summary = report_data.get("_ai_summary")
    if isinstance(raw_summary, dict) and "_error" in raw_summary:
        # Same dead-branch trap as the HTML builder: normalize turns the
        # error dict truthy, so check it first and say so in the PDF.
        pdf.ln(6)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(br, bg, bb)
        pdf.cell(0, 8, "AI Analysis", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        pdf.set_font("Helvetica", "", 10)
        pdf.set_text_color(60, 60, 60)
        if raw_summary.get("_error") == "validation_failed":
            pdf_error_text = (
                "AI insights unavailable — the AI checked its own math and failed."
            )
        else:
            pdf_error_text = (
                "AI insights temporarily unavailable — provider rate-limited or credits exhausted."
            )
        pdf.multi_cell(0, 6, _sanitize_for_pdf(pdf_error_text))
        return
    tiered = _normalize_ai_summary(raw_summary)
    if tiered:
        _render_pdf_tiers(pdf, tiered, br, bg, bb)
    elif isinstance(raw_summary, str) and raw_summary:
        # Legacy plain string
        pdf.ln(6)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(30, 30, 30)
        pdf.cell(0, 8, "AI Analysis", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        pdf.set_font("Helvetica", "", 10)
        pdf.set_text_color(60, 60, 60)
        pdf.multi_cell(0, 6, _sanitize_for_pdf(raw_summary))
