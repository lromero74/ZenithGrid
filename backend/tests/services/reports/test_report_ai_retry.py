"""
Tests for AI report-summary resilience: same-provider retry, VERBATIM
prompt hardening, honest validation banner, and pinned-provider semantics.

Red-first TDD for the ai-retry fix: these tests fail until
``report_ai_service.generate_report_summary`` retries a validation-failed
provider (3 attempts max), never retries hard provider errors, pins an
explicitly selected provider unless ``allow_fallback`` is set, and reports
validation failures distinctly from provider errors.
"""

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
from app.services.reports.report_generator_service.html_builder import (
    BuildReportHtmlParams,
    build_report_html,
)


@pytest.fixture
def mock_db():
    return AsyncMock()


@pytest.fixture
def sample_report_data():
    return {
        "account_value_usd": 10000.0,
        "account_value_btc": 0.1,
        "period_start_value_usd": 9500.0,
        "period_profit_usd": 500.0,
        "period_profit_btc": 0.005,
        "total_trades": 42,
        "winning_trades": 30,
        "losing_trades": 12,
        "win_rate": 71.4,
        "net_deposits_usd": 0,
        "total_deposits_usd": 0,
        "total_withdrawals_usd": 0,
        "adjusted_account_growth_usd": 500.0,
    }


GOOD_TIERED = (
    "---SUMMARY---\nSteady week, gains held across the closed trades.\n"
    "---DETAILED---\nThe win rate above stayed firm; see the block for every figure."
)
BAD_TIERED = (
    "---SUMMARY---\nTerrible week, quantum flux $0.99 with 1.62% drift.\n"
    "---DETAILED---\nFlux drift 1.62%."
)


def _groq_client():
    """A mock Groq client whose chat completion returns ``text`` on demand."""
    mock_client = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = GOOD_TIERED
    mock_client.chat.completions.create = AsyncMock(
        return_value=MagicMock(choices=[mock_choice])
    )
    return mock_client


class TestSameProviderRetry:
    """A validation-failed summary retries the SAME provider (3 attempts max)."""

    @pytest.mark.asyncio
    async def test_retry_succeeds_on_second_attempt_returns_good_summary(
        self, mock_db, sample_report_data
    ):
        """test_retry_succeeds_on_second_attempt_returns_good_summary."""
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
        ) as mock_get:
            mock_get.return_value = _groq_client()
            mock_call.side_effect = [BAD_TIERED, GOOD_TIERED]

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )

        assert mock_call.call_count == 2
        assert provider_used == "groq"
        assert result is not None
        assert "Steady week" in result["simple"]

    @pytest.mark.asyncio
    async def test_three_validation_failures_fall_through_to_next_provider(
        self, mock_db, sample_report_data
    ):
        """test_three_validation_failures_fall_through_to_next_provider."""
        calls = []

        async def fake_call_ai(client, prov, prompt):
            calls.append(prov)
            if prov == "claude":
                return BAD_TIERED
            return GOOD_TIERED

        async def fake_get_client(provider, user_id, db):
            return MagicMock()

        with patch(
            "app.services.reports.report_ai_service._call_ai",
            side_effect=fake_call_ai,
        ), patch(
            "app.services.ai_service.get_ai_client",
            side_effect=fake_get_client,
        ):
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider=None,
            )

        assert [c for c in calls if c == "claude"] == ["claude"] * 3
        assert provider_used == "openai"
        assert result is not None
        assert "Steady week" in result["simple"]


class TestHardErrorsNeverRetried:
    """Hard provider errors (401/...) fail through with a single call."""

    @pytest.mark.asyncio
    async def test_rate_limit_waits_once_then_retries(
        self, mock_db, sample_report_data
    ):
        """test_rate_limit_waits_once_then_retries."""
        err = Exception("429 Rate limited")
        err.status_code = 429
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
        ) as mock_get, patch(
            "asyncio.sleep", new_callable=AsyncMock
        ) as mock_sleep:
            mock_get.return_value = _groq_client()
            mock_call.side_effect = [err, err]

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )

        # One 65s bucket wait, one retry, then give up -- never a hot loop.
        assert mock_sleep.call_count == 1
        assert mock_sleep.call_args[0][0] == 65
        assert mock_call.call_count == 2
        assert provider_used is None
        assert result["_error"] == "provider_failed"

    @pytest.mark.asyncio
    async def test_rate_limit_on_last_attempt_never_sleeps(
        self, mock_db, sample_report_data
    ):
        """test_rate_limit_on_last_attempt_never_sleeps.

        Regression: two empties then a 429 on the final attempt slept 65s
        with no attempts left, recorded no provider failure, and reported
        a validation failure with empty detail. A rate limit on the last
        attempt must fail fast as a provider error carrying the 429 detail.
        """
        err = Exception("429 Rate limited")
        err.status_code = 429
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
        ) as mock_get, patch(
            "asyncio.sleep", new_callable=AsyncMock
        ) as mock_sleep:
            mock_get.return_value = _groq_client()
            mock_call.side_effect = ["", "", err]

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )

        assert mock_call.call_count == 3
        assert mock_sleep.call_count == 0
        assert provider_used is None
        assert result["_error"] == "provider_failed"
        assert "429" in str(result.get("detail", ""))

    @pytest.mark.asyncio
    async def test_corrective_retry_resends_failures_and_recovers(
        self, mock_db, sample_report_data
    ):
        """test_corrective_retry_resends_failures_and_recovers."""
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
        ) as mock_get:
            mock_get.return_value = _groq_client()
            mock_call.side_effect = [BAD_TIERED, GOOD_TIERED]

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )

        assert provider_used == "groq"
        assert "_error" not in result
        assert result["simple"] == "Steady week, gains held across the closed trades."
        assert mock_call.call_count == 2
        # _call_ai(client, prov, prompt): the prompt is the 3rd positional.
        retry_prompt = mock_call.call_args_list[1][0][2]
        assert "CORRECTION" in retry_prompt
        assert "1.62%" in retry_prompt or "0.99" in retry_prompt

    @pytest.mark.asyncio
    async def test_matching_raw_figure_repaired_first_try(
        self, mock_db, sample_report_data, caplog
    ):
        """test_matching_raw_figure_repaired_first_try.

        The model wrote the TRUE profit raw ($500 matches PERIOD_PROFIT
        500.0): the server substitutes the exact text and accepts the
        summary on the first attempt instead of burning retries on a
        formatting miss -- and notes the repair.
        """
        raw = (
            "---SUMMARY---\nProfit of $500 on the week.\n"
            "---DETAILED---\nCosts stayed low."
        )
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
        ) as mock_get:
            mock_get.return_value = _groq_client()
            mock_call.side_effect = [raw]

            with caplog.at_level("WARNING"):
                result, provider_used = await generate_report_summary(
                    db=mock_db,
                    user_id=1,
                    report_data=sample_report_data,
                    period_label="Jan 1 - Jan 7, 2026",
                    provider="groq",
                )

        assert provider_used == "groq"
        assert "_error" not in result
        assert mock_call.call_count == 1
        assert "$500.00" in result["simple"]
        assert "auto-repaired" in caplog.text
        assert "PERIOD_PROFIT" in caplog.text or "ACCT_CHANGE" in caplog.text

    @pytest.mark.asyncio
    async def test_token_compliant_prose_accepted_with_exact_figures(
        self, mock_db, sample_report_data
    ):
        """test_token_compliant_prose_accepted_with_exact_figures.

        Regression: the service pre-substituted [TOKEN]s before parsing,
        so validation flagged the server's own exact figures and no
        figure-containing summary could ever pass. A token-compliant
        response must be accepted on the first attempt with exact
        figures stored.
        """
        raw = (
            "---SUMMARY---\nProfit was [PERIOD_PROFIT] this week.\n"
            "---DETAILED---\nWin rate [WIN_RATE]."
        )
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
        ) as mock_get:
            mock_get.return_value = _groq_client()
            mock_call.side_effect = [raw]

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )

        assert provider_used == "groq"
        assert "_error" not in result
        assert mock_call.call_count == 1
        assert "+$500.00" in result["simple"]
        assert "71.4%" in result["detailed"]
        assert "[PERIOD_PROFIT]" not in result["simple"]
        assert "[WIN_RATE]" not in result["detailed"]

    @pytest.mark.asyncio
    async def test_hard_401_never_retried_asserts_single_call(
        self, mock_db, sample_report_data
    ):
        """test_hard_401_never_retried_asserts_single_call."""
        err = Exception("401 Unauthorized")
        err.status_code = 401
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
        ) as mock_get:
            mock_get.return_value = _groq_client()
            mock_call.side_effect = err

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )

        assert mock_call.call_count == 1
        assert result["_error"] == "provider_failed"

    @pytest.mark.asyncio
    async def test_transient_error_retried_then_succeeds(
        self, mock_db, sample_report_data
    ):
        """test_transient_error_retried_then_succeeds."""
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
        ) as mock_get:
            mock_get.return_value = _groq_client()
            mock_call.side_effect = [
                Exception("connection reset by peer"),
                GOOD_TIERED,
            ]

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )

        assert mock_call.call_count == 2
        assert provider_used == "groq"
        assert "Steady week" in result["simple"]


class TestPinnedProviderSemantics:
    """An explicitly selected provider stays pinned unless fallback opted in."""

    @pytest.mark.asyncio
    async def test_selected_provider_never_calls_other_provider(
        self, mock_db, sample_report_data
    ):
        """test_selected_provider_never_calls_other_provider."""
        seen = []

        async def fake_get_client(provider, user_id, db):
            seen.append(provider)
            return MagicMock()

        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
            return_value=BAD_TIERED,
        ), patch(
            "app.services.ai_service.get_ai_client",
            side_effect=fake_get_client,
        ):
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )

        assert seen == ["groq"]
        assert provider_used is None
        assert result["_error"] == "validation_failed"
        assert "detail" in result

    @pytest.mark.asyncio
    async def test_toggle_on_falls_through_after_three_failed_attempts(
        self, mock_db, sample_report_data
    ):
        """test_toggle_on_falls_through_after_three_failed_attempts."""
        calls = []

        async def fake_call_ai(client, prov, prompt):
            calls.append(prov)
            if prov == "groq":
                return BAD_TIERED
            return GOOD_TIERED

        async def fake_get_client(provider, user_id, db):
            return MagicMock()

        with patch(
            "app.services.reports.report_ai_service._call_ai",
            side_effect=fake_call_ai,
        ), patch(
            "app.services.ai_service.get_ai_client",
            side_effect=fake_get_client,
        ):
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
                allow_fallback=True,
            )

        assert [c for c in calls if c == "groq"] == ["groq"] * 3
        assert provider_used == "claude"
        assert "Steady week" in result["simple"]


class TestVerbatimPromptBlock:
    """The prompt carries a compact VERBATIM FIGURES block."""

    def test_verbatim_figures_block_quotes_exact_numbers(
        self, sample_report_data
    ):
        """test_verbatim_figures_block_quotes_exact_numbers."""
        sample_report_data["unrealized_pnl_usd"] = -83.2
        sample_report_data["unrealized_pnl_change_usd"] = -4.09
        sample_report_data["market_value_effect_usd"] = 120.5
        sample_report_data["deposits_source"] = "transfers"
        prompt = _build_summary_prompt(
            sample_report_data, "Jan 1 - Jan 7, 2026"
        )
        assert "VERBATIM FIGURES" in prompt
        assert "quote these numbers exactly" in prompt.lower()
        assert "ECHO-BEGIN" in prompt
        assert "ECHO-END" in prompt
        assert "account_start=$9,500.00" in prompt
        assert "account_end=$10,000.00" in prompt
        assert "account_change=$500.00" in prompt
        assert "period_profit=$500.00" in prompt
        assert "total_trades=42" in prompt
        assert "win_rate=71.4%" in prompt
        assert "unrealized_total=-$83.20" in prompt
        assert "unrealized_change=-$4.09" in prompt
        assert "market_effect=$120.50" in prompt

    def test_verbatim_block_stays_compact(self, sample_report_data):
        """test_verbatim_block_stays_compact."""
        prompt = _build_summary_prompt(
            sample_report_data, "Jan 1 - Jan 7, 2026"
        )
        start = prompt.index("VERBATIM FIGURES")
        end = prompt.index("ECHO-END") + len("ECHO-END")
        block = prompt[start:end].strip().splitlines()
        assert len(block) <= 15


class TestFallbackToggleRoundTrip:
    """The opt-in fallback flag survives schemas and serialization."""

    def test_schedule_create_accepts_ai_provider_fallback(self):
        """test_schedule_create_accepts_ai_provider_fallback."""
        from app.reports_routers._shared import ScheduleCreate

        body = ScheduleCreate(
            name="x",
            schedule_type="weekly",
            period_window="full_prior",
            ai_provider="groq",
            ai_provider_fallback=True,
        )
        assert body.ai_provider == "groq"
        assert body.ai_provider_fallback is True

    def test_schedule_create_defaults_fallback_false(self):
        """test_schedule_create_defaults_fallback_false."""
        from app.reports_routers._shared import ScheduleCreate

        body = ScheduleCreate(
            name="x",
            schedule_type="weekly",
            period_window="full_prior",
        )
        assert body.ai_provider_fallback is False

    def test_schedule_update_accepts_ai_provider_fallback(self):
        """test_schedule_update_accepts_ai_provider_fallback."""
        from app.reports_routers._shared import ScheduleUpdate

        body = ScheduleUpdate(ai_provider_fallback=True)
        assert body.ai_provider_fallback is True

    def _fake_schedule(self, **overrides):
        from types import SimpleNamespace

        attrs = dict(
            id=1,
            name="x",
            periodicity="Weekly",
            schedule_type="weekly",
            schedule_days=None,
            quarter_start_month=None,
            period_window="full_prior",
            lookback_value=None,
            lookback_unit=None,
            force_standard_days=None,
            account_id=None,
            is_enabled=True,
            recipients=[],
            ai_provider="groq",
            ai_provider_fallback=True,
            generate_ai_summary=True,
            show_expense_lookahead=True,
            chart_horizon="auto",
            chart_lookahead_multiplier=1.0,
            show_minimap=True,
            goal_links=[],
            last_run_at=None,
            next_run_at=None,
            created_at=None,
            retention_count=None,
            retention_days=None,
            link_group_id=None,
        )
        attrs.update(overrides)
        return SimpleNamespace(**attrs)

    def test_schedule_to_dict_includes_ai_provider_fallback(self):
        """test_schedule_to_dict_includes_ai_provider_fallback."""
        from app.reports_routers._shared import _schedule_to_dict

        assert _schedule_to_dict(self._fake_schedule())["ai_provider_fallback"] is True

    def test_schedule_to_dict_defaults_fallback_false_when_none(self):
        """test_schedule_to_dict_defaults_fallback_false_when_none."""
        from app.reports_routers._shared import _schedule_to_dict

        d = _schedule_to_dict(self._fake_schedule(ai_provider_fallback=None))
        assert d["ai_provider_fallback"] is False


class TestHonestBanner:
    """The stored _error shape renders a distinct, honest UI message."""

    def _html(self, ai_summary):
        params = BuildReportHtmlParams(
            report_data={},
            ai_summary=ai_summary,
            user_name="Test",
            period_label="Jan 1 - Jan 7, 2026",
        )
        return build_report_html(params)

    def test_banner_renders_validation_message_for_validation_failed(self):
        """test_banner_renders_validation_message_for_validation_failed."""
        html = self._html(
            {"_error": "validation_failed", "detail": "win-rate mismatch"}
        )
        assert "AI checked its own math and failed" in html
        assert "rate-limited or credits exhausted" not in html

    def test_banner_renders_provider_message_for_all_providers_failed(self):
        """test_banner_renders_provider_message_for_all_providers_failed."""
        html = self._html({"_error": "all_providers_failed"})
        assert "rate-limited or credits exhausted" in html

    def test_banner_renders_credentials_prompt_when_ai_summary_none(self):
        """test_banner_renders_credentials_prompt_when_ai_summary_none."""
        html = self._html(None)
        assert "Add AI provider credentials in Settings" in html


class TestFiguresEchoValidation:
    """The verbatim ECHO reproduction is checked before the prose cues."""

    def test_correct_echo_block_passes(self, sample_report_data):
        """test_correct_echo_block_passes."""
        text = (
            "ECHO-BEGIN\n"
            "account_start=$9,500.00\n"
            "account_end=$10,000.00\n"
            "account_change=$500.00\n"
            "period_profit=$500.00\n"
            "total_trades=42\n"
            "win_rate=71.4%\n"
            "net_deposits=$0.00\n"
            "ECHO-END\n"
            "---SUMMARY---\nSteady week, profit $500.00 on 42 trades.\n"
            "---DETAILED---\nWin rate 71.4% with 30W/12L."
        )
        assert validate_figures_echo(text, sample_report_data) is None
        tiered = {"simple": text, "detailed": None}
        # NOTE: the tier prose above still smuggles figures, so the tiered
        # form must now fail even though the ECHO block itself is correct.
        assert validate_summary_figures(tiered, sample_report_data) is not None
        clean = text.replace(
            "---SUMMARY---\nSteady week, profit $500.00 on 42 trades.\n"
            "---DETAILED---\nWin rate 71.4% with 30W/12L.",
            "---SUMMARY---\nSteady week, gains held across the closed trades.\n"
            "---DETAILED---\nThe win rate above stayed firm.",
        )
        assert validate_summary_figures(
            {"simple": clean, "detailed": None}, sample_report_data
        ) is None

    def test_wrong_echo_value_fails_naming_key(self, sample_report_data):
        """test_wrong_echo_value_fails_naming_key."""
        text = (
            "ECHO-BEGIN\n"
            "account_start=$9,500.00\n"
            "win_rate=1.62%\n"
            "ECHO-END\n"
        )
        reason = validate_figures_echo(text, sample_report_data)
        assert reason is not None
        assert "win_rate" in reason
        tiered = {"simple": text, "detailed": None}
        assert "win_rate" in (
            validate_summary_figures(tiered, sample_report_data) or ""
        )

    @pytest.mark.asyncio
    async def test_raw_response_top_echo_wrong_value_retries_then_succeeds(
        self, mock_db, sample_report_data
    ):
        """test_raw_response_top_echo_wrong_value_retries_then_succeeds.

        The echo block sits before ---SUMMARY--- (stripped by tier parsing),
        so the service must check the raw response text, not just the tiers.
        """
        block = build_verbatim_figures_block(sample_report_data)
        good_text = (
            block + "\n---SUMMARY---\nSteady week, gains held across the closed trades.\n"
            "---DETAILED---\nThe win rate above stayed firm."
        )
        bad_text = good_text.replace("win_rate=71.4%", "win_rate=1.62%")
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
        ) as mock_call, patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
        ) as mock_get:
            mock_get.return_value = MagicMock()
            mock_call.side_effect = [bad_text, good_text]

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="groq",
            )

        assert mock_call.call_count == 2
        assert provider_used == "groq"
        assert "Steady week" in result["simple"]

    def test_missing_echo_block_with_clean_prose_passes(
        self, sample_report_data
    ):
        """test_missing_echo_block_with_clean_prose_passes."""
        assert validate_figures_echo("no echo here", sample_report_data) is None
        tiered = {"simple": GOOD_TIERED, "detailed": None}
        assert validate_summary_figures(tiered, sample_report_data) is None
        bad = {"simple": BAD_TIERED, "detailed": None}
        reason = validate_summary_figures(bad, sample_report_data)
        assert reason is not None
        assert "prose carries a figure" in reason

    def test_coverage_mention_without_figures_passes(
        self, sample_report_data
    ):
        """test_coverage_mention_without_figures_passes.

        Qualitative goal/coverage mentions pass; the old cue-based
        attribution (coverage figure next to a win mention) is gone with
        the figures themselves.
        """
        sample_report_data["win_rate"] = 100.0
        sample_report_data["goals"] = [
            {"name": "Retire early", "coverage_pct": 1.62, "on_track": False}
        ]
        text = (
            "---SUMMARY---\n"
            "Coverage for the goal above is still thin, "
            "but the win rate above held firm.\n"
            "---DETAILED---\nProfit is in the block; see the figures above."
        )
        tiered = {"simple": text, "detailed": None}
        assert validate_summary_figures(tiered, sample_report_data) is None

    def test_cueless_figure_hallucination_still_fails(
        self, sample_report_data
    ):
        """test_cueless_figure_hallucination_still_fails.

        A raw figure no sentence cues to a metric cannot be repaired --
        there is nothing to map it to -- so it fails closed naming the
        snippet. (A miscued figure whose sentence DOES cue a metric is
        corrected to that metric's exact value instead.)
        """
        sample_report_data["win_rate"] = 100.0
        tiered = {"simple": "Quantum flux drift hit 1.62%.", "detailed": None}
        reason = validate_summary_figures(tiered, sample_report_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "1.62%" in reason
