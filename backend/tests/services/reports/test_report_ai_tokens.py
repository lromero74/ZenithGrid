"""
Tests for token-substituted figures in AI report summaries.

Production evidence: gpt-oss-120b failed numeric validation 9/9 rolls, each
time citing a figure lifted from an unrelated prompt section as the metric
(period-change as total, price_deviation 1.62 as win rate, goal-trend 0.19
as win rate 0.2%). Retries, verbatim blocks, and FACTS sentences do not fix
systematic misattribution -- the model must be structurally prevented from
emitting raw numbers. So the prompt hands the model copy-safe [TOKEN]
placeholders for the ECHO block, the server substitutes the exact
formatted value BEFORE validation, and any raw $/% figure or W/L count in
the prose tiers fails — prose carries no numbers.
"""

import re

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.reports.report_ai_service import (
    generate_report_summary,
    _build_summary_prompt,
)
from app.services.reports.report_figure_validation import (
    build_token_figures_block,
    build_token_values,
    substitute_token_figures,
    validate_or_repair_summary_figures,
    validate_summary_figures,
)


@pytest.fixture
def prod_9x9_data():
    """Mirror of the production report the model failed on 9/9 rolls."""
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
                "projected_coverage_pct": 0.19,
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


TOKEN_REWRITE_SIMPLE = (
    "Account went from [ACCT_START] to [ACCT_END] "
    "(change [ACCT_CHANGE]). Realized trading profit was [PERIOD_PROFIT] "
    "across [TOTAL_TRADES] total trades "
    "([WINS]W/[LOSSES]L, win rate [WIN_RATE]). "
    "Open positions changed [UPNL_CHG] in value this period; "
    "total open-position loss stands at [UPNL_ABS]. "
    "Market value effect was [MKT_EFFECT]. "
    "Net deposits were [NET_DEPOSITS]. "
    "Goal 'Cover bills' coverage is [GOAL_COV_PCT] (behind target)."
)

TOKEN_ECHO_SIMPLE = (
    "ECHO-BEGIN\n"
    "account_start=[ACCT_START]\n"
    "account_end=[ACCT_END]\n"
    "account_change=[ACCT_CHANGE]\n"
    "period_profit=[PERIOD_PROFIT]\n"
    "total_trades=[TOTAL_TRADES]\n"
    "win_rate=[WIN_RATE]\n"
    "unrealized_total=[UPNL_ABS]\n"
    "unrealized_change=[UPNL_CHG]\n"
    "market_effect=[MKT_EFFECT]\n"
    "net_deposits=[NET_DEPOSITS]\n"
    "residual=[RESIDUAL]\n"
    "ECHO-END\n"
    "---SUMMARY---\n"
    "The account moved as shown above; trading profit is in the block, "
    "the win rate above held firm, and the residual is explained in the block.\n"
    "---DETAILED---\n"
    "See the block for every figure; coverage for the goal remains behind target."
)


class TestTokenVocabulary:
    """The fixed token vocabulary maps to exact report values."""

    def test_token_values_cover_all_production_figures(
        self, prod_9x9_data
    ):
        """test_token_values_cover_all_production_figures."""
        values = build_token_values(prod_9x9_data)
        assert values["ACCT_START"][0] == "$10,500.00"
        assert values["ACCT_END"][0] == "$10,000.00"
        assert values["ACCT_CHANGE"][0] == "-$500.00"
        assert values["PERIOD_PROFIT"][0] == "+$7.02"
        assert values["UPNL_ABS"][0] == "-$85.90"
        assert values["UPNL_CHG"][0] == "-$4.09"
        assert values["MKT_EFFECT"][0] == "-$400.00"
        assert values["NET_DEPOSITS"][0] == "-$1.85"
        assert values["RESIDUAL"][0] == "-$1.85"
        assert values["WIN_RATE"] == ("100.0%", 100.0, "pct")
        assert values["WINS"] == ("74", 74, "int")
        assert values["LOSSES"] == ("0", 0, "int")
        assert values["TOTAL_TRADES"] == ("74", 74, "int")
        assert values["GOAL_COV_PCT"] == ("1%", 1.0, "pct")

    def test_token_values_cover_goal_projection_figure(
        self, prod_9x9_data
    ):
        """test_token_values_cover_goal_projection_figure."""
        values = build_token_values(prod_9x9_data)
        assert values["GOAL_PROJ_PCT"] == ("0.19%", 0.19, "pct")

    def test_token_block_instructs_token_only_emission(
        self, prod_9x9_data
    ):
        """test_token_block_instructs_token_only_emission."""
        block = build_token_figures_block(prod_9x9_data)
        assert "TOKEN" in block
        assert "[WIN_RATE]" in block
        assert "[PERIOD_PROFIT]" in block
        assert "[UPNL_ABS]" in block
        assert "[GOAL_COV_PCT]" in block
        assert "ONLY the token" in block

    def test_summary_prompt_contains_token_block(self, prod_9x9_data):
        """test_summary_prompt_contains_token_block."""
        prompt = _build_summary_prompt(prod_9x9_data, "Jan 1 - Jan 7, 2026")
        assert "[WIN_RATE]" in prompt
        assert "never write your own" in prompt.lower()


class TestTokenSubstitution:
    """The server substitutes tokens with exact values before validating."""

    def test_token_substitution_replaces_all_tokens_with_exact_values(
        self, prod_9x9_data
    ):
        """test_token_substitution_replaces_all_tokens_with_exact_values."""
        substituted = substitute_token_figures(
            TOKEN_REWRITE_SIMPLE, prod_9x9_data
        )
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", substituted)
        for exact in (
            "$10,500.00",
            "$10,000.00",
            "-$500.00",
            "+$7.02",
            "100.0%",
            "74W/0L",
            "74 total trades",
            "-$4.09",
            "-$85.90",
            "-$400.00",
            "-$1.85",
            "1%",
        ):
            assert exact in substituted

    def test_token_substitution_unknown_token_left_intact(
        self, prod_9x9_data
    ):
        """test_token_substitution_unknown_token_left_intact."""
        substituted = substitute_token_figures(
            "Profit was [BOGUS_TOKEN].", prod_9x9_data
        )
        assert "[BOGUS_TOKEN]" in substituted

    def test_token_using_rewrite_in_echo_passes_validation(
        self, prod_9x9_data
    ):
        """test_token_using_rewrite_in_echo_passes_validation."""
        tiered = {"simple": TOKEN_ECHO_SIMPLE, "detailed": None}
        assert validate_summary_figures(tiered, prod_9x9_data) is None

    def test_token_using_rewrite_in_prose_passes(self, prod_9x9_data):
        """test_token_using_rewrite_in_prose_passes.

        [TOKEN] placeholders substitute to exact figures before validation,
        so token-cited prose passes -- tokens are the only sanctioned way
        to put a figure in prose. Raw freelanced figures still fail.
        """
        tiered = {"simple": TOKEN_ECHO_SIMPLE + TOKEN_REWRITE_SIMPLE, "detailed": None}
        assert validate_summary_figures(tiered, prod_9x9_data) is None

    def test_leftover_token_fails_validation(self, prod_9x9_data):
        """test_leftover_token_fails_validation."""
        tiered = {
            "simple": "Realized trading profit was [BOGUS_TOKEN].",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_9x9_data)
        assert reason is not None
        assert "BOGUS_TOKEN" in reason

    def test_leftover_near_miss_token_suggests_defined_token(
        self, prod_9x9_data
    ):
        """test_leftover_near_miss_token_suggests_defined_token.

        Production: the model cited [UPNL_TOTAL] (undefined) instead of
        [UPNL_ABS]; the bare "matches no defined token" retry hint failed
        3/3 rolls because the model could not map to the right name. The
        failure must name the closest defined token so the corrective
        retry can comply.
        """
        tiered = {
            "simple": "Total open-position loss stands at [UPNL_TOTAL].",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_9x9_data)
        assert reason is not None
        assert "UPNL_TOTAL" in reason
        assert "UPNL_ABS" in reason

    def test_leftover_unrelated_token_suggests_nothing(
        self, prod_9x9_data
    ):
        """test_leftover_unrelated_token_suggests_nothing."""
        tiered = {
            "simple": "Realized trading profit was [BOGUS_TOKEN].",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_9x9_data)
        assert reason is not None
        assert "did you mean" not in reason


class TestProseFigureSign:
    """A leading minus belongs to the cited figure: the repair span eats it."""

    def test_negated_pct_repair_consumes_minus(self, prod_9x9_data):
        """test_negated_pct_repair_consumes_minus.

        Regression: "Win rate was -75%" was repaired to "-[WIN_RATE]"
        (span covered only "75%"), which renders the false claim
        "-100.0%" while validation stays green. The minus belongs to the
        cited figure, so the repair span must consume it and the rendered
        text must carry the token's true sign.
        """
        tiered = {
            "simple": "Win rate was -75% this period.",
            "detailed": None,
        }
        failure, repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is None
        assert repaired["simple"] == "Win rate was [WIN_RATE] this period."
        assert "corrected -75% to [WIN_RATE]" in notes[0]

    def test_negative_token_matches_negated_cite(self, prod_9x9_data):
        """test_negative_token_matches_negated_cite."""
        tiered = {
            "simple": "Total open loss stands at -$85.90 right now.",
            "detailed": None,
        }
        failure, repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is None
        assert "[UPNL_ABS]" in repaired["simple"]
        assert any("UPNL_ABS" in note for note in notes)


class TestProseFigureSuffix:
    """SI-suffixed figures ($4k) are figures and must fail, never pass."""

    def test_si_suffix_money_figure_fails_closed(self, prod_9x9_data):
        """test_si_suffix_money_figure_fails_closed.

        Regression: "$4k" slipped through validation entirely (the money
        pattern rejects the k-suffix, so no figure was ever seen) and a
        compliant-looking summary with a raw figure shipped.
        """
        tiered = {
            "simple": "Realized trading profit was $4k this period.",
            "detailed": None,
        }
        failure, _repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is not None
        assert "4k" in failure
        assert notes == []


class TestProseFigureRepair:
    """Exact-match raw figures are repaired, not failed.

    Production: the model writes the TRUE figure raw (realized +$7.02,
    win rate 100.0%) instead of as a [TOKEN]. Discarding the whole
    summary over a formatting miss leaves insights blank forever; the
    digits provably equal a defined metric, so the server substitutes
    the exact text and notes the repair. Invented figures, unknown
    tokens, echo mismatches and W/L counts still fail closed -- repair
    can only ever insert digits the report data already contains.
    """

    def test_matching_money_figure_repaired(self, prod_9x9_data):
        """test_matching_money_figure_repaired."""
        tiered = {
            "simple": "Realized trading profit was $7.02 this period.",
            "detailed": None,
        }
        failure, repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is None
        # Repair inserts the token the model should have cited; the
        # pipeline substitutes it to exact text before storing.
        assert repaired["simple"] == (
            "Realized trading profit was [PERIOD_PROFIT] this period."
        )
        assert any("PERIOD_PROFIT" in note for note in notes)

    def test_matching_pct_figure_repaired(self, prod_9x9_data):
        """test_matching_pct_figure_repaired."""
        tiered = {
            "simple": "The win rate above held at 100.0% all week.",
            "detailed": None,
        }
        failure, repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is None
        assert repaired["simple"] == (
            "The win rate above held at [WIN_RATE] all week."
        )
        assert any("WIN_RATE" in note for note in notes)

    def test_miscued_money_figure_corrected_to_accurate_value(
        self, prod_9x9_data
    ):
        """test_miscued_money_figure_corrected_to_accurate_value.

        $0.99 is invented, but the sentence uniquely cues PERIOD_PROFIT,
        so the server substitutes the accurate +$7.02 and notes it --
        exactly the user's "substitute accurate data" request. A figure
        with no unique cue still fails closed (see ambiguous test).
        """
        tiered = {
            "simple": "Realized trading profit was $0.99 this period.",
            "detailed": None,
        }
        failure, repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is None
        assert repaired["simple"] == (
            "Realized trading profit was [PERIOD_PROFIT] this period."
        )
        assert any("corrected $0.99" in note for note in notes)
        assert any("PERIOD_PROFIT" in note for note in notes)

    def test_ambiguous_cue_not_repaired(self, prod_9x9_data):
        """test_ambiguous_cue_not_repaired.

        "$10,000.00" equals ACCT_END, but "Account is at" cues START,
        END and CHANGE equally -- no unique cue, so repair stays out
        and the failure stands.
        """
        tiered = {
            "simple": "Account is at $10,000.00 right now.",
            "detailed": None,
        }
        failure, repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is not None
        assert "10,000.00" in failure
        assert notes == []
        assert repaired == tiered

    def test_miscued_change_cited_as_total_corrected(self, prod_9x9_data):
        """test_cuess_change_cited_as_total_corrected.

        The production incident: "total open loss" uniquely cues
        UPNL_ABS while the digits are the change (-$4.09). Repair
        substitutes the accurate total (-$85.90), turning the false
        claim into a true one instead of blanking the insights.
        """
        tiered = {
            "simple": "Total open loss stands at -$4.09.",
            "detailed": None,
        }
        failure, repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is None
        assert repaired["simple"] == (
            "Total open loss stands at [UPNL_ABS]."
        )
        assert any("corrected -$4.09" in note for note in notes)
        assert any("UPNL_ABS" in note for note in notes)

    def test_unknown_token_never_repaired(self, prod_9x9_data):
        """test_unknown_token_never_repaired."""
        tiered = {
            "simple": "Total open-position loss stands at [UPNL_TOTAL].",
            "detailed": None,
        }
        failure, repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is not None
        assert "UPNL_TOTAL" in failure
        assert notes == []
        assert repaired == tiered

    def test_wl_counts_never_repaired(self, prod_9x9_data):
        """test_wl_counts_never_repaired."""
        tiered = {
            "simple": "Closed out 74W/0L on the week.",
            "detailed": None,
        }
        failure, repaired, notes = validate_or_repair_summary_figures(
            tiered, prod_9x9_data
        )
        assert failure is not None
        assert notes == []
        assert repaired == tiered


class TestProductionSignaturesFailPreSubstitution:
    """The 9/9 production failure signatures fail as raw (tokenless) text."""

    def test_change_cited_as_total_fails(self, prod_9x9_data):
        """test_change_cited_as_total_fails."""
        tiered = {
            "simple": "Total open-position loss stands at -$4.09.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_9x9_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "-$4.09" in reason

    def test_config_value_cited_as_win_rate_fails(self, prod_9x9_data):
        """test_config_value_cited_as_win_rate_fails."""
        tiered = {
            "simple": "Win rate was 1.62% this period.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_9x9_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "1.62%" in reason

    def test_goal_trend_cited_as_win_rate_fails(self, prod_9x9_data):
        """test_goal_trend_cited_as_win_rate_fails."""
        tiered = {
            "simple": "Win rate was 0.2% this period.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_9x9_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "0.2%" in reason

    def test_unknown_dollar_figure_fails(self, prod_9x9_data):
        """test_unknown_dollar_figure_fails."""
        tiered = {
            "simple": "Realized trading profit was $0.99 this period.",
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_9x9_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "$0.99" in reason

    def test_cueless_stray_percentage_fails_without_cue(
        self, prod_9x9_data
    ):
        """test_cueless_stray_percentage_fails_without_cue."""
        tiered = {
            "simple": (
                "Growth of 5% this period. "
                "Realized trading profit was +$7.02 on 74 total trades "
                "(74W/0L, win rate 100.0%)."
            ),
            "detailed": None,
        }
        reason = validate_summary_figures(tiered, prod_9x9_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "5%" in reason


class TestTokenRetryLoop:
    """A token-using summary passes on attempt 1; pinning is unchanged."""

    @pytest.mark.asyncio
    async def test_token_summary_passes_on_first_attempt(
        self, mock_db, prod_9x9_data
    ):
        """test_token_summary_passes_on_first_attempt."""
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
            return_value=TOKEN_ECHO_SIMPLE,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
            return_value=MagicMock(),
        ):
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=prod_9x9_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )
        assert mock_call.call_count == 1
        assert provider_used == "groq"
        assert result is not None and "_error" not in result
        assert "win rate above" in result["simple"]
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", result["simple"])

    @pytest.mark.asyncio
    async def test_pinned_provider_stays_pinned_for_token_summary(
        self, mock_db, prod_9x9_data
    ):
        """test_pinned_provider_stays_pinned_for_token_summary."""
        seen = []

        async def fake_get_client(provider, user_id, db):
            seen.append(provider)
            return MagicMock()

        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
            return_value=TOKEN_ECHO_SIMPLE,
        ), patch(
            "app.services.ai_service.get_ai_client",
            side_effect=fake_get_client,
        ):
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=prod_9x9_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )
        assert seen == ["groq"]
        assert provider_used == "groq"
        assert result is not None and "_error" not in result
