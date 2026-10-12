"""User/AI-controlled values must be escaped in report HTML (injection guard)."""

import re

from app.services.reports.report_generator_service.html_builder import (
    BuildReportHtmlParams,
    build_report_html,
)
from app.utils.html_escape import esc, esc_url

XSS = '<script>alert(1)</script>'
IMG = '<img src=x onerror=alert(2)>'

_DATA = {
    "account_value_usd": 1000.0, "account_value_btc": 0.01,
    "period_profit_usd": 50.0, "period_profit_btc": 0.0005,
    "total_trades": 10, "winning_trades": 7, "losing_trades": 3, "win_rate": 70.0,
    "goals": [
        {"name": XSS, "target_type": "balance", "target_currency": "USD",
         "current_value": 5, "target_value": 10, "progress_pct": 50, "on_track": True},
        {"name": IMG, "target_type": "income", "target_currency": "USD",
         "current_value": 5, "target_value": 10, "progress_pct": 50, "on_track": True,
         "income_period": "monthly"},
        {"name": "<b>Exp</b>", "target_type": "expenses", "target_currency": "USD",
         "goal_id": 3, "expense_period": "monthly",
         "expense_changes": {"added": [{"name": "<i>chg</i>", "amount": 1}]},
         "expense_coverage": {
             "coverage_pct": 50, "total_expenses": 10, "income_after_tax": 5,
             "items": [{"name": "<u>rent</u>", "category": "<s>cat</s>", "amount": 5,
                        "due_day": 28, "login_url": 'javascript:alert(3)"x'}],
             "savings_targets": [{"name": "<em>sv</em>", "target_amount": 5,
                                  "sort_order": 9}],
         }},
    ],
}


def _html(ai="hello", **kw):
    p = dict(report_data=_DATA, ai_summary=ai, user_name="<svg onload=a>",
             period_label="Jan", schedule_name="<script>sched</script>",
             account_name='"><script>acct</script>')
    p.update(kw)
    return build_report_html(BuildReportHtmlParams(**p))


def test_names_escaped_everywhere():
    out = _html()
    for bad in ("<script>", "<img src=x", "<svg onload", "<b>Exp", "<i>chg", "<u>rent",
                "<s>cat", "<em>sv", 'javascript:alert(3)'):
        assert bad not in out, bad
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert "&lt;script&gt;sched&lt;/script&gt;" in out


def test_ai_summary_raw_html_neutralised():
    ai = {"simple": f"hi {XSS}\n\n{IMG}\n\n[x](javascript:alert(4))\n\n"
                    "para {: onclick=\"evil()\" }\n\n<div onclick=x>d</div>"}
    for mode in (True, False):
        out = _html(ai=ai, email_mode=mode)
        assert "<script>" not in out and "<img" not in out and "<div onclick" not in out
        assert "javascript:" not in out
        assert not re.search(r"<[^>]*onclick", out)


def test_ai_markdown_still_renders():
    out = _html(ai={"simple": "### Head\n\n**bold** and *it*\n\n- a\n- b\n\n> q & r\n"
                              "[ok](https://example.com)"})
    assert "<strong" in out and "<em" in out and "<li" in out and "<h3" in out
    assert 'href="https://example.com"' in out and "<blockquote>" in out


def test_legit_names_unchanged():
    d = {**_DATA, "goals": [{"name": "Retire 2030", "target_type": "balance",
                             "target_currency": "USD", "current_value": 1,
                             "target_value": 2, "progress_pct": 50}]}
    out = build_report_html(BuildReportHtmlParams(
        report_data=d, ai_summary=None, user_name="Louis", period_label="Jan"))
    assert "Retire 2030" in out and "Prepared for Louis" in out


def test_helpers():
    assert esc('<a href="x">&\'') == "&lt;a href=&quot;x&quot;&gt;&amp;&#x27;"
    assert esc_url("javascript:alert(1)") == "#"
    assert esc_url("https://a.com/?a=1&b=2") == "https://a.com/?a=1&amp;b=2"
