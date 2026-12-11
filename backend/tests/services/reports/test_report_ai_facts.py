"""
Tests for the AI-summary FACTS block: pre-computed factual sentences the
model must copy instead of selecting numbers itself.

Production evidence: gpt-oss-120b failed validation 6/6 rolls, always the
same error class — citing the WRONG number for a concept (period change
-$4.09 presented as the total, win rate "1.62%" lifted from an unrelated
price_deviation 1.62 config value, "$0.99" matching nothing). Retrying the
same prompt cannot fix systematic mis-selection, so the prompt now hands
the model ready-made sentences to copy word-for-word.
"""

import logging

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.reports.report_ai_service import generate_report_summary
from app.services.reports.report_figure_validation import (
    build_facts_block,
    validate_summary_figures,
)


@pytest.fixture
def prod_report_data():
    """Mirror of the production report the model failed on 6/6 rolls."""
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


class TestFactsBlock:
    """The FACTS block carries exact copy-ready sentences for the ECHO block.

    PROSE CARRIES NO NUMBERS: figure-bearing sentences belong to the block,
    never to the tiers — a FACTS sentence copied into prose fails, naming
    the smuggled figure.
    """

    def test_facts_block_contains_token_sentences_for_fixture(
        self, prod_report_data
    ):
        """test_facts_block_contains_token_sentences_for_fixture."""
        block = build_facts_block(prod_report_data)
        assert "COPY the sentence" in block
        assert (
            "Open positions changed [UPNL_CHG] in value this period; "
            "total open-position loss stands at [UPNL_ABS]." in block
        )
        assert (
            "Win rate was [WIN_RATE] ([WINS]W/[LOSSES]L, "
            "[TOTAL_TRADES] total trades)." in block
        )
        assert "Realized trading profit was [PERIOD_PROFIT]." in block
        assert (
            "Net deposits were [NET_DEPOSITS] "
            "(unexplained residual, no transfer records)." in block
        )
        assert "Goal 'Cover bills' coverage is [GOAL_COV_PCT] (behind target)." in block
        # No raw figures anywhere in the FACTS block -- nothing to lift.
        assert "$4.09" not in block
        assert "100.0%" not in block

    def test_token_sentence_in_prose_passes(self, prod_report_data):
        """test_token_sentence_in_prose_passes."""
        block = build_facts_block(prod_report_data)
        copied = "\n".join(
            line for line in block.splitlines() if line.startswith("Win rate")
        )
        assert "[WIN_RATE]" in copied
        tiered = {"simple": copied, "detailed": None}
        assert validate_summary_figures(tiered, prod_report_data) is None

    def test_all_token_sentences_in_prose_pass(self, prod_report_data):
        """test_all_token_sentences_in_prose_pass."""
        block = build_facts_block(prod_report_data)
        sentences = [
            line for line in block.splitlines()
            if line and not line.startswith("FACTS")
        ]
        assert len(sentences) >= 5
        for sentence in sentences:
            tiered = {"simple": sentence, "detailed": None}
            assert validate_summary_figures(tiered, prod_report_data) is None


class TestProductionFailuresStillFail:
    """The three production failure signatures must still be rejected.

    Any figure in prose fails now — the verdict names the smuggled figure
    with its cause window instead of attributing it figure-by-figure.
    """

    def test_change_cited_as_total_still_fails(self, prod_report_data):
        """test_change_cited_as_total_still_fails."""
        tiered = {
            "simple": "Total open-position loss stands at -$4.09.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_report_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "-$4.09" in reason

    def test_unknown_dollar_figure_still_fails(self, prod_report_data):
        """test_unknown_dollar_figure_still_fails."""
        tiered = {
            "simple": "Realized trading profit was $0.99 this period.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_report_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "$0.99" in reason

    def test_config_value_as_win_rate_still_fails(self, prod_report_data):
        """test_config_value_as_win_rate_still_fails."""
        tiered = {
            "simple": "Win rate was 1.62% this period.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_report_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "1.62%" in reason


class TestFailedTextWarningLog:
    """Failed summary text must be visible in prod (WARNING, in full)."""

    @pytest.mark.asyncio
    async def test_failed_text_logged_in_full_at_warning(
        self, mock_db, prod_report_data, caplog
    ):
        """test_failed_text_logged_in_full_at_warning."""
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
                    report_data=prod_report_data,
                    period_label="Jan 1 - Jan 7, 2026",
                    provider="groq",
                )
        assert provider_used is None
        assert result["_error"] == "validation_failed"
        failed_text_records = [
            r for r in caplog.records if "failed text" in r.getMessage()
        ]
        assert failed_text_records
        assert all(
            r.levelno == logging.WARNING for r in failed_text_records
        )
        # The full 5k+ blob, not a 2000-char truncation (truncation hid
        # evidence before; failed responses are rare and small).
        assert bad_text in failed_text_records[0].getMessage()
