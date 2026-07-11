"""
PDF summary sections — header, metadata, metrics table, goals, footer.
"""

from app.utils.timeutil import utcnow
from typing import Dict, Optional
from app.services.reports.report_generator_service.chart_pdf_renderer import (
    _render_pdf_minimap,
    _render_pdf_trend_chart,
)
from app.services.reports.report_generator_service.pdf_sections_expenses import _build_pdf_expense_goal
from app.services.reports.report_generator_service.pdf_text import _sanitize_for_pdf


def _build_pdf_header(pdf, brand: Dict, brand_rgb: tuple):
    """Render the brand header: short name and tagline, centered."""
    br, bg, bb = brand_rgb
    pdf.set_font("Helvetica", "B", 22)
    pdf.set_text_color(br, bg, bb)
    pdf.cell(0, 12, brand["shortName"], new_x="LMARGIN", new_y="NEXT", align="C")
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(148, 163, 184)  # slate-400
    pdf.cell(0, 6, brand["tagline"], new_x="LMARGIN", new_y="NEXT", align="C")
    pdf.ln(5)


def _build_pdf_metadata(
    pdf, schedule_name: Optional[str], account_name: Optional[str],
):
    """Render title, account name, and generation timestamp."""
    title = _sanitize_for_pdf(schedule_name) if schedule_name else "Performance Report"
    pdf.set_font("Helvetica", "B", 16)
    pdf.set_text_color(30, 30, 30)
    pdf.cell(0, 10, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(100, 100, 100)
    if account_name:
        pdf.cell(
            0, 6,
            f"Account: {_sanitize_for_pdf(account_name)}",
            new_x="LMARGIN", new_y="NEXT",
        )
    now_str = utcnow().strftime("%B %d, %Y at %H:%M UTC")
    pdf.cell(0, 6, f"Generated on {now_str}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(8)


def _build_pdf_metrics_table(pdf, report_data: Dict):
    """Render the Key Metrics section with all metric rows."""
    pdf.set_font("Helvetica", "B", 12)
    pdf.set_text_color(30, 30, 30)
    pdf.cell(0, 8, "Key Metrics", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    value_usd = report_data.get("account_value_usd", 0)
    value_btc = report_data.get("account_value_btc", 0)
    profit_usd = report_data.get("period_profit_usd", 0)
    total_trades = report_data.get("total_trades", 0)
    win_rate = report_data.get("win_rate", 0)

    pdf_period_days = report_data.get("period_days")
    pdf_trades_label = "Total Trades"
    if pdf_period_days:
        pdf_trades_label += f" (last {pdf_period_days}d)"

    metrics = [
        ("Account Value", f"${value_usd:,.2f} ({value_btc:.6f} BTC)"),
        ("Period Profit", f"${profit_usd:,.2f}"),
        (pdf_trades_label, str(total_trades)),
        ("Win Rate", f"{win_rate:.1f}%"),
        ("Winning Trades", str(report_data.get("winning_trades", 0))),
        ("Losing Trades", str(report_data.get("losing_trades", 0))),
    ]

    # Always show capital movement metrics for full transparency
    pdf_start_val = report_data.get("period_start_value_usd", 0)
    pdf_net_deposits = report_data.get("net_deposits_usd", 0)
    pdf_total_dep = report_data.get("total_deposits_usd", 0)
    pdf_total_wth = report_data.get("total_withdrawals_usd", 0)
    pdf_adj_growth = report_data.get("adjusted_account_growth_usd", 0)
    metrics.append(("Period Start Value", f"${pdf_start_val:,.2f}"))
    dep_sign = "+" if pdf_net_deposits >= 0 else "-"
    metrics.append(
        ("Net Deposits", f"{dep_sign}${abs(pdf_net_deposits):,.2f}")
    )
    if pdf_total_dep or pdf_total_wth:
        metrics.append(
            ("  Deposits / Withdrawals",
             f"${pdf_total_dep:,.2f} / ${pdf_total_wth:,.2f}")
        )
    adj_sign = "+" if pdf_adj_growth >= 0 else "-"
    metrics.append(
        ("Adjusted Growth", f"{adj_sign}${abs(pdf_adj_growth):,.2f}")
    )
    pdf_mve = report_data.get("market_value_effect_usd")
    if pdf_mve is not None:
        mve_sign = "+" if pdf_mve >= 0 else "-"
        metrics.append(
            ("Market Value Effect",
             f"{mve_sign}${abs(pdf_mve):,.2f}")
        )
    # Projected return from 30-day trading history (from first expenses goal)
    import math as _math
    for _g in report_data.get("goals", []):
        if _g.get("goal_type") == "expenses":
            _dr = _g.get("daily_return_rate")
            if _dr and _dr > 0:
                _mo = (_math.pow(1 + _dr, 30) - 1) * 100
                _yr = (_math.pow(1 + _dr, 365) - 1) * 100
                metrics.append(("Proj. Monthly Return", f"+{_mo:.2f}%"))
                metrics.append(("Proj. Annual Return", f"+{_yr:.1f}%"))
            break

    pdf.set_font("Helvetica", "", 10)
    for label, value in metrics:
        pdf.set_text_color(100, 100, 100)
        pdf.cell(60, 7, label + ":", new_x="RIGHT")
        pdf.set_text_color(30, 30, 30)
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(0, 7, value, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 10)


def _build_pdf_goals_section(pdf, report_data: Dict, brand_rgb: tuple):
    """Render Goal Progress (income + standard) and Expense Coverage goals."""
    br, bg, bb = brand_rgb
    all_goals = report_data.get("goals", [])
    expense_goals = [g for g in all_goals if g.get("target_type") == "expenses"]
    other_goals = [g for g in all_goals if g.get("target_type") != "expenses"]

    # Goal Progress (income + standard goals) — rendered before Capital Movements
    if other_goals:
        pdf.ln(6)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(30, 30, 30)
        pdf.cell(0, 8, "Goal Progress", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        pdf.set_font("Helvetica", "", 10)

        for g in other_goals:
            pct = g.get("progress_pct", 0)
            status = "On Track" if g.get("on_track") else "Behind"
            curr = g.get("target_currency", "USD")
            pfx = "$" if curr == "USD" else ""
            pdf.set_text_color(30, 30, 30)

            if g.get("target_type") == "income":
                period = g.get("income_period", "monthly")
                pdf.set_font("Helvetica", "B", 10)
                goal_name = _sanitize_for_pdf(g.get("name", ""))
                pdf.cell(
                    0, 7,
                    f"{goal_name} (Income/{period.capitalize()}) - {status}",
                    new_x="LMARGIN", new_y="NEXT",
                )
                pdf.set_font("Helvetica", "", 9)
                pdf.set_text_color(80, 80, 80)
                pdf.cell(
                    0, 6,
                    f"Target: {pfx}{g.get('target_value', 0)} {curr}/{period} | "
                    f"Linear: {pfx}{g.get('projected_income_linear', 0)} | "
                    f"Compound: {pfx}{g.get('projected_income_compound', 0)}",
                    new_x="LMARGIN", new_y="NEXT",
                )
                sample = g.get("sample_trades", 0)
                lookback = g.get("lookback_days_used", 0)
                pdf.cell(
                    0, 6,
                    f"Based on {sample} trades over {lookback} days",
                    new_x="LMARGIN", new_y="NEXT",
                )
                pdf.set_font("Helvetica", "", 10)
            else:
                goal_name = _sanitize_for_pdf(g.get("name", ""))
                pdf.cell(
                    0, 7,
                    f"{goal_name}: {pct:.1f}% "
                    f"({pfx}{g.get('current_value', 0)} / "
                    f"{pfx}{g.get('target_value', 0)} {curr}) - {status}",
                    new_x="LMARGIN", new_y="NEXT",
                )
                # Render trend chart if data available
                trend_data = g.get("trend_data")
                if trend_data:
                    _render_pdf_trend_chart(
                        pdf, trend_data, (br, bg, bb),
                    )
                # Render minimap when chart doesn't reach target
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

    # Expense Coverage goals
    if expense_goals:
        pdf.ln(6)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(30, 30, 30)
        pdf.cell(0, 8, "Expense Coverage", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        pdf.set_font("Helvetica", "", 10)

        for g in expense_goals:
            _build_pdf_expense_goal(pdf, g, report_data, brand_rgb)


def _build_pdf_footer(pdf, brand: Dict):
    """Render the copyright footer."""
    pdf.ln(10)
    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(150, 150, 150)
    pdf.cell(0, 5, f"(c) {brand['copyright']}", new_x="LMARGIN", new_y="NEXT", align="C")
