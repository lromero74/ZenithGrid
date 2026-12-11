"""
Tests for the no-figures-in-prose redesign of AI report summaries.

PROSE CARRIES NO NUMBERS: the model copies the structured ECHO block
correctly every time and then freelances different numbers in the prose
tiers (1.62% win rate lifted from a config value, $0.99 unattributed,
Residual ($5.13) parens read as negative vs +$5.13 true, change-cited-as-
total). Policing prose figure-by-figure misfires on punctuation and
phrasing, so the failure class is removed instead: the ECHO block
validates exactly as before, and the prose tiers must contain zero
$ amounts, zero % figures and zero W/L counts.
"""

import logging

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.reports.report_ai_service import (
    generate_report_summary,
    _build_summary_prompt,
)
from app.services.reports.report_figure_validation import (
    build_verbatim_figures_block,
    validate_figures_echo,
    validate_summary_figures,
)


@pytest.fixture
def nofig_report_data():
    """Mirror of the production report the model misattributed figures on."""
    return {
        "account_value_usd": 10000.0,
        "account_value_btc": 0.1,
        "period_start_value_usd": 10500.0,
        "period_profit_usd": 7.02,
        "period_profit_btc": 0.00007,
        "total_trades": 74,
        "winning_trades": 74,
        "losing_trades": 0,
        "win_rate": 100.0,
        "unrealized_pnl_usd": -85.90,
        "unrealized_pnl_change_usd": -4.09,
        "market_value_effect_usd": -400.0,
        "net_deposits_usd": -1.85,
        "total_deposits_usd": 0,
        "total_withdrawals_usd": 0,
        "adjusted_account_growth_usd": 7.02,
        "deposits_source": "implied",
        "goals": [
            {
                "name": "Cover bills",
                "target_type": "expenses",
                "target_currency": "USD",
                "on_track": False,
                "expense_coverage": {"coverage_pct": 1.0},
            }
        ],
        "bot_strategies": [
            {
                "name": "dca-btc",
                "strategy_type": "dca",
                "pairs": ["ETH-BTC"],
                "trades_in_period": 74,
                "wins_in_period": 74,
                "profit_usd_in_period": 7.02,
                "config": {"price_deviation": 1.62},
            }
        ],
    }


@pytest.fixture
def mock_db():
    return AsyncMock()


def _echo_text(data):
    """The exact ECHO block the model must reproduce verbatim."""
    block = build_verbatim_figures_block(data)
    return block[block.index("ECHO-BEGIN"):block.index("ECHO-END") + len("ECHO-END")]


FIGURE_FREE_PROSE = (
    "Performance was steady. The win rate above held firm across the closed "
    "trades, total open loss narrowed slightly, and the residual is explained "
    "in the block. Coverage for the goal remains behind target — see the "
    "figures above."
)


class TestProseFiguresRejected:
    """Any $ amount, % figure or W/L count in prose fails, naming the snippet."""

    def test_prose_with_smuggled_dollar_figure_fails_naming_snippet(
        self, nofig_report_data
    ):
        """test_prose_with_smuggled_dollar_figure_fails_naming_snippet."""
        tiered = {
            "simple": _echo_text(nofig_report_data) + "\nTotal open loss is -$85.90 and growing.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, nofig_report_data)
        assert reason is not None
        assert "-$85.90" in reason
        # The ~40-char cause window is visible in the verdict itself.
        assert "Total open loss is -$85.90" in reason

    def test_prose_with_percent_figure_fails(self, nofig_report_data):
        """test_prose_with_percent_figure_fails."""
        tiered = {
            "simple": _echo_text(nofig_report_data) + "\nWin rate was 100% this period.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, nofig_report_data)
        assert reason is not None
        assert "100%" in reason

    def test_prose_with_wl_count_fails(self, nofig_report_data):
        """test_prose_with_wl_count_fails."""
        tiered = {
            "simple": _echo_text(nofig_report_data) + "\nClosed trades went 32W/0L.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, nofig_report_data)
        assert reason is not None
        assert "32W/0L" in reason


class TestQualitativeProsePasses:
    """Figure-free prose pointing at the block passes with a correct ECHO."""

    def test_prose_referencing_win_rate_above_with_correct_echo_passes(
        self, nofig_report_data
    ):
        """test_prose_referencing_win_rate_above_with_correct_echo_passes."""
        tiered = {"simple": _echo_text(nofig_report_data) + "\n" + FIGURE_FREE_PROSE, "detailed": None}
        assert validate_summary_figures(tiered, nofig_report_data) is None

    def test_echo_mismatch_still_fails_as_today(self, nofig_report_data):
        """test_echo_mismatch_still_fails_as_today."""
        bad_echo = _echo_text(nofig_report_data).replace("win_rate=100.0%", "win_rate=1.62%")
        assert validate_figures_echo(bad_echo, nofig_report_data) is not None
        tiered = {"simple": bad_echo + "\n" + FIGURE_FREE_PROSE, "detailed": None}
        reason = validate_summary_figures(tiered, nofig_report_data)
        assert reason is not None
        assert "win_rate" in reason


class TestProductionSignatures:
    """The production misattribution signatures fail with figures in prose and
    pass as qualitative prose pointing at the ECHO block."""

    def test_change_cited_as_total_fails(self, nofig_report_data):
        """test_change_cited_as_total_fails."""
        tiered = {
            "simple": _echo_text(nofig_report_data)
            + "\nTotal open-position loss stands at -$4.09.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, nofig_report_data)
        assert reason is not None
        assert "-$4.09" in reason

    def test_change_cited_as_total_qualitative_passes(self, nofig_report_data):
        """test_change_cited_as_total_qualitative_passes."""
        tiered = {
            "simple": _echo_text(nofig_report_data)
            + "\nTotal open loss stands well above the period change — see the block.",
            "detailed": None,
        }
        assert validate_summary_figures(tiered, nofig_report_data) is None

    def test_unknown_dollar_figure_fails(self, nofig_report_data):
        """test_unknown_dollar_figure_fails."""
        tiered = {
            "simple": _echo_text(nofig_report_data)
            + "\nRealized trading profit was $0.99 this period.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, nofig_report_data)
        assert reason is not None
        assert "$0.99" in reason

    def test_unknown_dollar_figure_qualitative_passes(self, nofig_report_data):
        """test_unknown_dollar_figure_qualitative_passes."""
        tiered = {
            "simple": _echo_text(nofig_report_data)
            + "\nRealized trading profit is recorded in the block above.",
            "detailed": None,
        }
        assert validate_summary_figures(tiered, nofig_report_data) is None

    def test_residual_paren_form_fails_in_prose(self, nofig_report_data):
        """test_residual_paren_form_fails_in_prose.

        Residual ($5.13) reads as negative against a +$5.13 true value; with
        no $ at all in prose the paren-convention trap disappears.
        """
        tiered = {
            "simple": _echo_text(nofig_report_data) + "\nResidual ($5.13) remains unreconciled.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, nofig_report_data)
        assert reason is not None
        assert "$5.13" in reason

    def test_residual_qualitative_passes(self, nofig_report_data):
        """test_residual_qualitative_passes."""
        tiered = {
            "simple": _echo_text(nofig_report_data)
            + "\nThe residual in the block is a small unexplained leftover.",
            "detailed": None,
        }
        assert validate_summary_figures(tiered, nofig_report_data) is None

    def test_wl_style_count_fails_in_prose(self, nofig_report_data):
        """test_wl_style_count_fails_in_prose."""
        tiered = {
            "simple": _echo_text(nofig_report_data) + "\nThe desk closed the period 32W/0L.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, nofig_report_data)
        assert reason is not None
        assert "32W/0L" in reason

    def test_wl_style_count_qualitative_passes(self, nofig_report_data):
        """test_wl_style_count_qualitative_passes."""
        tiered = {
            "simple": _echo_text(nofig_report_data)
            + "\nEvery closed trade won — see the counts in the block.",
            "detailed": None,
        }
        assert validate_summary_figures(tiered, nofig_report_data) is None


class TestNoFigPrompt:
    """The prompt carries the hard prose-carries-no-numbers rule."""

    def test_prompt_allows_only_token_figures_in_tiers(self, nofig_report_data):
        """test_prompt_allows_only_token_figures_in_tiers."""
        prompt = _build_summary_prompt(nofig_report_data, "Jan 1 - Jan 7, 2026")
        lowered = prompt.lower()
        assert "[token]" in lowered
        assert "never write a" in lowered
        assert "raw $ amount" in lowered
        assert "the win rate above" in lowered

    def test_prompt_keeps_echo_block_machinery(self, nofig_report_data):
        """test_prompt_keeps_echo_block_machinery."""
        prompt = _build_summary_prompt(nofig_report_data, "Jan 1 - Jan 7, 2026")
        assert "ECHO-BEGIN" in prompt
        assert "ECHO-END" in prompt
        assert "[WIN_RATE]" in prompt
        assert "COPY the sentence" in prompt


class TestFailedTextWarningLogUntruncated:
    """Failed summary text is logged in full (truncation hid evidence before)."""

    @pytest.mark.asyncio
    async def test_failed_text_logged_in_full(
        self, mock_db, nofig_report_data, caplog
    ):
        """test_failed_text_logged_in_full."""
        # Cue-less invented figure: no sentence cues any metric, so repair
        # stays out and the failure (plus the full-text log) stands.
        bad_text = "Quantum flux was 1.62% this period. " + "x" * 5000
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
            return_value=bad_text,
        ), patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
            return_value=MagicMock(),
        ):
            with caplog.at_level(
                logging.WARNING,
                logger="app.services.reports.report_ai_service",
            ):
                result, provider_used = await generate_report_summary(
                    db=mock_db,
                    user_id=1,
                    report_data=nofig_report_data,
                    period_label="Jan 1 - Jan 7, 2026",
                    provider="groq",
                )
        assert provider_used is None
        assert result["_error"] == "validation_failed"
        failed_text_records = [
            r for r in caplog.records if "failed text" in r.getMessage()
        ]
        assert failed_text_records
        assert bad_text in failed_text_records[0].getMessage()
