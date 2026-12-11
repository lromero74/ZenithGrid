"""
Tests for report_ai_service — AI summary generation with provider fallback.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.reports.report_figure_validation import validate_summary_figures
from app.services.reports.report_ai_service import (
    generate_report_summary,
    _build_summary_prompt,
    _call_ai,
    get_report_ai_provider_options,
    _parse_tiered_summary,
    _summarize_conditions,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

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


FAKE_TIERED_RESPONSE = (
    "---SUMMARY---\nGreat job!\n"
    "---DETAILED---\nAlpha positive."
)


# ---------------------------------------------------------------------------
# GeminiClientWrapper — kwargs forwarding
# ---------------------------------------------------------------------------

class TestGeminiClientWrapperKwargs:
    """Ensure GeminiClientWrapper forwards kwargs like system_instruction."""

    def test_forward_system_instruction(self):
        """GeminiClientWrapper.GenerativeModel must pass **kwargs to the model."""
        from app.services.ai_service import GeminiClientWrapper

        wrapper = GeminiClientWrapper(api_key="fake-key")

        with patch("app.utils.gemini_client.GeminiModel") as mock_gen_model:
            wrapper.GenerativeModel(
                "gemini-3.8-flash",
                system_instruction="You are a helpful assistant.",
            )
            mock_gen_model.assert_called_once_with(
                "fake-key",
                "gemini-3.8-flash",
                system_instruction="You are a helpful assistant.",
            )

    def test_forward_no_extra_kwargs(self):
        """Works fine without extra kwargs too."""
        from app.services.ai_service import GeminiClientWrapper

        wrapper = GeminiClientWrapper(api_key="fake-key")

        with patch("app.utils.gemini_client.GeminiModel") as mock_gen_model:
            wrapper.GenerativeModel("gemini-3.8-flash")
            mock_gen_model.assert_called_once_with("fake-key", "gemini-3.8-flash")


# ---------------------------------------------------------------------------
# Provider fallback — preferred provider fails, falls back to others
# ---------------------------------------------------------------------------

class TestProviderFallback:
    """generate_report_summary should try preferred provider then fall back."""

    @pytest.mark.asyncio
    async def test_preferred_provider_succeeds(self, mock_db, sample_report_data):
        """When the preferred provider works, use it directly."""
        mock_client = MagicMock()
        mock_model = MagicMock()
        mock_model.generate_content_async = AsyncMock(
            return_value=MagicMock(text=FAKE_TIERED_RESPONSE)
        )
        mock_client.GenerativeModel.return_value = mock_model

        with patch("app.services.ai_service.get_ai_client", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = mock_client

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="gemini",
            )

        assert provider_used == "gemini"
        assert result is not None
        assert "simple" in result

    @pytest.mark.asyncio
    async def test_fallback_when_preferred_fails(self, mock_db, sample_report_data):
        """With fallback opted in, a missing selected key falls to the next provider."""
        call_count = 0

        async def mock_get_client(provider, user_id, db):
            nonlocal call_count
            call_count += 1
            if provider == "gemini":
                raise ValueError("No API key configured for provider: gemini")
            # Return a mock Anthropic client
            mock_client = MagicMock()
            mock_client.messages = MagicMock()
            mock_client.messages.create = AsyncMock(
                return_value=MagicMock(
                    content=[MagicMock(text=FAKE_TIERED_RESPONSE)]
                )
            )
            return mock_client

        with patch(
            "app.services.ai_service.get_ai_client",
            side_effect=mock_get_client,
        ):
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="gemini",
                allow_fallback=True,
            )

        # Should have tried gemini first (failed), then claude (succeeded)
        assert call_count >= 2
        assert provider_used == "claude"
        assert result is not None

    @pytest.mark.asyncio
    async def test_pinned_preferred_failure_stays_pinned(self, mock_db, sample_report_data):
        """A selected provider stays pinned: no other provider is ever tried."""
        providers_tried = []

        async def mock_get_client(provider, user_id, db):
            providers_tried.append(provider)
            raise ValueError("No API key configured for provider: gemini")

        with patch(
            "app.services.ai_service.get_ai_client",
            side_effect=mock_get_client,
        ):
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="gemini",
            )

        assert providers_tried == ["gemini"]
        assert result is None
        assert provider_used is None

    @pytest.mark.asyncio
    async def test_all_providers_no_credentials_returns_none(self, mock_db, sample_report_data):
        """When no provider has credentials, returns (None, None)."""
        with patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
            side_effect=ValueError("No API key"),
        ):
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="gemini",
            )

        assert result is None
        assert provider_used is None

    @pytest.mark.asyncio
    async def test_all_providers_fail_at_call_returns_error(self, mock_db, sample_report_data):
        """Pinned provider whose calls fail reports its own accurate error."""
        mock_client = MagicMock()
        mock_model = MagicMock()
        mock_model.generate_content_async = AsyncMock(
            side_effect=Exception("429 Rate limited")
        )
        mock_client.GenerativeModel.return_value = mock_model

        with patch("app.services.ai_service.get_ai_client", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = mock_client

            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="gemini",
            )

        assert isinstance(result, dict)
        assert "_error" in result
        assert result["_error"] == "provider_failed"
        assert result["provider"] == "gemini"
        assert provider_used is None

    @pytest.mark.asyncio
    async def test_auto_mode_call_failures_return_all_providers_failed(
        self, mock_db, sample_report_data
    ):
        """Auto mode with every call failing keeps the chain error shape."""
        err = Exception("429 Rate limited")
        err.status_code = 429
        with patch(
            "app.services.reports.report_ai_service._call_ai",
            new_callable=AsyncMock,
            side_effect=err,
        ), patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
            return_value=MagicMock(),
        ):
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider=None,
            )

        assert isinstance(result, dict)
        assert result["_error"] == "all_providers_failed"
        assert provider_used is None

    @pytest.mark.asyncio
    async def test_no_preferred_tries_all_supported_providers(self, mock_db, sample_report_data):
        """When no preferred provider, tries all report-capable providers in order."""
        providers_tried = []

        async def mock_get_client(provider, user_id, db):
            providers_tried.append(provider)
            raise ValueError("No key")

        with patch(
            "app.services.ai_service.get_ai_client",
            side_effect=mock_get_client,
        ):
            await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider=None,
            )

        assert providers_tried == ["anthropic", "openai", "gemini", "grok", "groq"]

    @pytest.mark.asyncio
    async def test_preferred_gemini_fallback_order(self, mock_db, sample_report_data):
        """preferred=gemini + fallback opt-in → gemini first, then the normal order."""
        providers_tried = []

        async def mock_get_client(provider, user_id, db):
            providers_tried.append(provider)
            raise ValueError("No key")

        with patch(
            "app.services.ai_service.get_ai_client",
            side_effect=mock_get_client,
        ):
            await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=sample_report_data,
                period_label="Jan 1 - Jan 7, 2026",
                provider="gemini",
                allow_fallback=True,
            )

        assert providers_tried == ["gemini", "anthropic", "openai", "grok", "groq"]


class TestReportAIProviderOptions:
    """Provider metadata shared by API validation and the report schedule UI."""

    def test_includes_all_configurable_settings_providers(self):
        options = get_report_ai_provider_options()
        values = [option["value"] for option in options]

        assert values == ["claude", "openai", "gemini", "grok", "groq"]
        assert [option["label"] for option in options] == [
            "Claude (Anthropic)",
            "OpenAI (GPT)",
            "Google Gemini",
            "xAI (Grok)",
            "Groq (gpt-oss 120B)",
        ]

    def test_returns_copy(self):
        options = get_report_ai_provider_options()
        options[0]["label"] = "Changed"

        assert get_report_ai_provider_options()[0]["label"] == "Claude (Anthropic)"


class TestCallAI:
    """Provider-specific report summary calls."""

    @pytest.mark.asyncio
    async def test_call_ai_claude_uses_shared_current_model(self):
        mock_client = MagicMock()
        mock_client.messages.create = AsyncMock(
            return_value=MagicMock(content=[MagicMock(text=FAKE_TIERED_RESPONSE)])
        )

        result = await _call_ai(mock_client, "claude", "prompt")

        assert result == FAKE_TIERED_RESPONSE
        assert mock_client.messages.create.call_args.kwargs["model"] == "claude-sonnet-4-5-20250929"

    @pytest.mark.asyncio
    async def test_call_ai_grok_uses_xai_model(self):
        mock_client = MagicMock()
        mock_choice = MagicMock()
        mock_choice.message.content = FAKE_TIERED_RESPONSE
        mock_client.chat.completions.create = AsyncMock(
            return_value=MagicMock(choices=[mock_choice])
        )

        result = await _call_ai(mock_client, "grok", "prompt")

        assert result == FAKE_TIERED_RESPONSE
        call_args = mock_client.chat.completions.create.call_args
        assert call_args.kwargs["model"] == "grok-3"
        assert call_args.kwargs["max_tokens"] == 4096

    @pytest.mark.asyncio
    async def test_call_ai_groq_uses_groq_model(self):
        mock_client = MagicMock()
        mock_choice = MagicMock()
        mock_choice.message.content = FAKE_TIERED_RESPONSE
        mock_client.chat.completions.create = AsyncMock(
            return_value=MagicMock(choices=[mock_choice])
        )

        result = await _call_ai(mock_client, "groq", "prompt")

        assert result == FAKE_TIERED_RESPONSE
        call_args = mock_client.chat.completions.create.call_args
        # Qwen follows [TOKEN] instructions; the reasoning model freelanced.
        assert call_args.kwargs["model"] == "qwen/qwen3.8-27b"
        # Groq free tier rejects requests asking for more than its per-minute
        # output-token ceiling, so Groq asks small; other providers keep 4096.
        assert call_args.kwargs["max_tokens"] == 900


# ---------------------------------------------------------------------------
# _parse_tiered_summary
# ---------------------------------------------------------------------------

class TestParseTieredSummary:
    def test_parse_with_delimiters(self):
        result = _parse_tiered_summary(FAKE_TIERED_RESPONSE)
        assert result["simple"] == "Great job!"
        assert result["detailed"] == "Alpha positive."

    def test_parse_without_delimiters_falls_back(self):
        result = _parse_tiered_summary("Just a plain summary.")
        assert result["simple"] == "Just a plain summary."
        assert result["detailed"] is None

    def test_parse_empty_tiers(self):
        text = "---SUMMARY---\n\n---DETAILED---\nContent"
        result = _parse_tiered_summary(text)
        assert result["simple"] is None  # empty → None
        assert result["detailed"] == "Content"

    def test_parse_strips_stray_delimiters(self):
        """Stray delimiter artifacts like ---DELIMITER--- are stripped."""
        text = (
            "---SUMMARY---\nGreat job!\n---DELIMITER---\n"
            "---DETAILED---\nAlpha positive.\n---END---"
        )
        result = _parse_tiered_summary(text)
        assert "DELIMITER" not in result["simple"]
        assert result["simple"] == "Great job!"
        assert "END" not in result["detailed"]
        assert result["detailed"] == "Alpha positive."


# ---------------------------------------------------------------------------
# _build_summary_prompt — capital movement data always included
# ---------------------------------------------------------------------------

class TestBuildSummaryPrompt:
    """Prompt must always include capital movement reconciliation data."""

    def test_capital_section_transfers_mode(self, sample_report_data):
        """Capital movement section with actual transfer records."""
        sample_report_data["deposits_source"] = "transfers"
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Capital Movements & Account Reconciliation" in prompt
        assert "Account value change in period" in prompt
        assert "Trading profit in period" in prompt
        assert "Net deposits/withdrawals" in prompt
        assert "Adjusted growth" in prompt

    def test_capital_section_with_deposits(self, sample_report_data):
        """Capital section shows correct deposit/withdrawal breakdown."""
        sample_report_data["deposits_source"] = "transfers"
        sample_report_data["net_deposits_usd"] = 5000.0
        sample_report_data["total_deposits_usd"] = 6000.0
        sample_report_data["total_withdrawals_usd"] = 1000.0
        sample_report_data["adjusted_account_growth_usd"] = -4500.0
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "$5,000.00" in prompt  # net deposits
        assert "$6,000.00" in prompt  # total deposits
        assert "$1,000.00" in prompt  # total withdrawals
        assert "$-4,500.00" in prompt  # adjusted growth

    def test_prompt_includes_never_conflate_instruction(self, sample_report_data):
        """Prompt includes critical instruction to never conflate value change with profit."""
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "NEVER imply that account value change equals trading profit" in prompt

    def test_prompt_includes_capital_movements_in_required_sections(self, sample_report_data):
        """Prompt lists ### Capital Movements as a required section."""
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "### Capital Movements" in prompt

    def test_prior_period_comparison_included(self, sample_report_data):
        """Prior period data is included when present."""
        sample_report_data["prior_period"] = {
            "period_profit_usd": 300.0,
            "account_value_usd": 9200.0,
        }
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Prior Period Comparison" in prompt
        assert "$300.00" in prompt
        assert "$200.00" in prompt  # change: 500 - 300

    def test_no_prior_period_when_absent(self, sample_report_data):
        """Prior period section omitted when no data."""
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Prior Period Comparison" not in prompt

    def test_implied_deposits_uses_reconciliation_format(self, sample_report_data):
        """When deposits_source is 'implied', uses reconciliation format without
        deposit/withdrawal language."""
        sample_report_data["deposits_source"] = "implied"
        sample_report_data["net_deposits_usd"] = -36027.59
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        # Data section should use reconciliation header
        assert "\nAccount Value Reconciliation:" in prompt
        # Should NOT have capital movements as a data section header
        assert "Capital Movements & Account Reconciliation:" not in prompt
        # Should label residual as accounting residual, not deposits
        assert "Accounting residual" in prompt
        assert "BALANCING FIGURE" in prompt
        # Should NOT contain deposit/withdrawal data labels
        assert "Net deposits/withdrawals:" not in prompt
        # Should contain explicit instruction not to use deposit language
        assert "Do NOT say money was deposited or withdrawn" in prompt

    def test_implied_deposits_small_residual(self, sample_report_data):
        """Small implied residual is shown with correct sign."""
        sample_report_data["deposits_source"] = "implied"
        sample_report_data["net_deposits_usd"] = 12.50
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Accounting residual: +$12.50" in prompt

    def test_transfers_source_uses_capital_movements_format(self, sample_report_data):
        """When deposits_source is 'transfers', uses capital movements format."""
        sample_report_data["deposits_source"] = "transfers"
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Capital Movements & Account Reconciliation:" in prompt
        assert "Net deposits/withdrawals:" in prompt
        # Should NOT have accounting residual in data section
        assert "Accounting residual:" not in prompt

    def test_implied_guidelines_forbid_deposit_language(self, sample_report_data):
        """When implied, guidelines explicitly forbid deposit/withdrawal words."""
        sample_report_data["deposits_source"] = "implied"
        sample_report_data["net_deposits_usd"] = -5000.0
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Do NOT use the words" in prompt
        assert '"deposit"' in prompt or "deposit" in prompt
        assert '"withdrawal"' in prompt or "withdrawal" in prompt

    def test_individual_transfers_in_prompt(self, sample_report_data):
        """Non-staking transfer records are listed individually in the prompt."""
        sample_report_data["transfer_records"] = [
            {"date": "2026-02-23", "type": "deposit", "amount_usd": 150.0},
            {"date": "2026-02-20", "type": "withdrawal", "amount_usd": 50.0},
        ]
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Individual transfers" in prompt
        assert "2026-02-23: Deposit +$150.00" in prompt
        assert "2026-02-20: Withdrawal -$50.00" in prompt

    def test_staking_rewards_aggregated(self, sample_report_data):
        """Staking rewards (original_type=send, type=deposit) are aggregated."""
        sample_report_data["transfer_records"] = [
            {"date": "2026-02-23", "type": "deposit", "original_type": "send",
             "amount_usd": 0.12},
            {"date": "2026-02-22", "type": "deposit", "original_type": "send",
             "amount_usd": 0.05},
            {"date": "2026-02-20", "type": "withdrawal", "amount_usd": 50.0},
        ]
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Staking rewards: 2 deposits, total +$0.17" in prompt
        # Non-staking transfer still listed individually
        assert "2026-02-20: Withdrawal -$50.00" in prompt
        # Staking rewards NOT listed individually
        assert "2026-02-23" not in prompt

    def test_only_staking_no_individual_section(self, sample_report_data):
        """When only staking rewards exist, no 'Individual transfers' header."""
        sample_report_data["transfer_records"] = [
            {"date": "2026-02-23", "type": "deposit", "original_type": "send",
             "amount_usd": 0.10},
        ]
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Staking rewards: 1 deposits" in prompt
        assert "Individual transfers" not in prompt

    def test_no_transfers_no_individual_section(self, sample_report_data):
        """When no transfer records, individual transfers section is omitted."""
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Individual transfers" not in prompt

    def test_empty_transfers_no_individual_section(self, sample_report_data):
        """Empty transfer_records list should not produce individual section."""
        sample_report_data["transfer_records"] = []
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Individual transfers" not in prompt

    def test_trade_summary_included_when_present(self, sample_report_data):
        """Trading activity line appears in prompt when trade_summary exists."""
        sample_report_data["trade_summary"] = {
            "total_trades": 15,
            "winning_trades": 10,
            "losing_trades": 5,
            "net_profit_usd": 250.50,
        }
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Trading activity: 15 trades" in prompt
        assert "10W/5L" in prompt
        assert "+$250.50" in prompt

    def test_trade_summary_negative_pnl(self, sample_report_data):
        """Negative P&L shows without plus sign."""
        sample_report_data["trade_summary"] = {
            "total_trades": 3,
            "winning_trades": 0,
            "losing_trades": 3,
            "net_profit_usd": -100.00,
        }
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Trading activity: 3 trades" in prompt
        assert "0W/3L" in prompt

    def test_trade_summary_absent_no_line(self, sample_report_data):
        """No trading activity line when trade_summary is absent."""
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Trading activity:" not in prompt

    def test_trade_summary_zero_trades_no_line(self, sample_report_data):
        """No trading activity line when total_trades is 0."""
        sample_report_data["trade_summary"] = {
            "total_trades": 0,
            "winning_trades": 0,
            "losing_trades": 0,
            "net_profit_usd": 0,
        }
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Trading activity:" not in prompt

    def test_bot_strategies_included(self, sample_report_data):
        """Bot strategy context appears in prompt when present."""
        sample_report_data["bot_strategies"] = [{
            "name": "DCA Bot",
            "strategy_type": "dca_grid",
            "pairs": ["ETH-BTC", "SOL-USD"],
            "config": {
                "take_profit_percentage": 2,
                "max_safety_orders": 8,
                "safety_order_percentage": 100,
                "price_deviation": 2,
                "max_concurrent_deals": 2,
                "safety_order_step_scale": 2,
                "safety_order_volume_scale": 2,
                "base_order_conditions": {
                    "groups": [{
                        "conditions": [{
                            "type": "bb_percent",
                            "operator": "crossing_above",
                            "value": 10,
                            "timeframe": "FIFTEEN_MINUTE",
                        }],
                        "logic": "and",
                    }],
                    "groupLogic": "and",
                },
            },
            "trades_in_period": 15,
            "wins_in_period": 12,
        }]
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Trading Strategy Context" in prompt
        assert "DCA Bot" in prompt
        assert "dca_grid" in prompt
        assert "take_profit=2%" in prompt
        assert "max_safety_orders=8" in prompt
        assert "safety_order_step_scale=2" in prompt
        assert "safety_order_volume_scale=2" in prompt
        assert "Entry signals:" in prompt
        assert "bb_percent crossing_above 10" in prompt
        assert "DCA Mechanics" in prompt
        assert "minimum price drop from entry" in prompt
        # ETH-BTC pair should trigger BTC accumulation note
        assert "BTC Accumulation Strategy" in prompt
        assert "Do NOT frame BTC-pair positions" in prompt

    def test_strategy_multiple_conditions_and_logic(self, sample_report_data):
        """Multiple conditions joined by AND appear in prompt."""
        sample_report_data["bot_strategies"] = [{
            "name": "Multi Signal Bot",
            "strategy_type": "indicator_based",
            "pairs": ["BTC-USD"],
            "config": {
                "take_profit_percentage": 1.5,
                "max_safety_orders": 2,
                "base_order_conditions": {
                    "groups": [{
                        "conditions": [
                            {"type": "rsi", "operator": "greater_than",
                             "value": 50, "timeframe": "FIFTEEN_MINUTE"},
                            {"type": "volume_rsi", "operator": "increasing",
                             "value": 2, "timeframe": "THREE_MINUTE"},
                        ],
                        "logic": "and",
                    }],
                    "groupLogic": "and",
                },
            },
            "trades_in_period": 5,
            "wins_in_period": 4,
        }]
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "rsi greater_than 50" in prompt
        assert "volume_rsi increasing 2" in prompt
        assert " AND " in prompt

    def test_strategy_trailing_tp_and_stop_loss(self, sample_report_data):
        """Trailing take profit and stop loss flags appear when enabled."""
        sample_report_data["bot_strategies"] = [{
            "name": "Trailing Bot",
            "strategy_type": "dca_grid",
            "pairs": ["SOL-USD"],
            "config": {
                "trailing_take_profit": True,
                "trailing_deviation": 0.5,
                "stop_loss_enabled": True,
            },
            "trades_in_period": 3,
            "wins_in_period": 2,
        }]
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "trailing_tp=0.5%" in prompt
        assert "stop_loss=enabled" in prompt

    def test_usd_only_bots_no_btc_accumulation_note(self, sample_report_data):
        """USD-pair-only bots should NOT get BTC accumulation context."""
        sample_report_data["bot_strategies"] = [{
            "name": "USD Bot",
            "strategy_type": "dca_grid",
            "pairs": ["SOL-USD", "ETH-USD"],
            "config": {"take_profit_percentage": 2},
            "trades_in_period": 5,
            "wins_in_period": 4,
        }]
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "DCA Mechanics" in prompt
        assert "BTC Accumulation Strategy" not in prompt

    def test_no_bot_strategies_no_section(self, sample_report_data):
        """No strategy section when bot_strategies is empty."""
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "Trading Strategy Context" not in prompt


# ---------------------------------------------------------------------------
# _summarize_conditions
# ---------------------------------------------------------------------------

class TestSummarizeConditions:
    def test_single_condition(self):
        conds = {
            "groups": [{
                "conditions": [
                    {"type": "bb_percent", "operator": "crossing_above",
                     "value": 10, "timeframe": "FIFTEEN_MINUTE"}
                ],
                "logic": "and",
            }],
            "groupLogic": "and",
        }
        result = _summarize_conditions(conds)
        assert "bb_percent crossing_above 10 (FIFTEEN_MINUTE)" in result

    def test_multiple_conditions_and(self):
        conds = {
            "groups": [{
                "conditions": [
                    {"type": "rsi", "operator": "greater_than",
                     "value": 50, "timeframe": "FIVE_MINUTE"},
                    {"type": "volume_rsi", "operator": "increasing",
                     "value": 2, "timeframe": "THREE_MINUTE"},
                ],
                "logic": "and",
            }],
            "groupLogic": "and",
        }
        result = _summarize_conditions(conds)
        assert "rsi greater_than 50 (FIVE_MINUTE)" in result
        assert " AND " in result
        assert "volume_rsi increasing 2 (THREE_MINUTE)" in result

    def test_empty_conditions(self):
        assert _summarize_conditions(None) == ""
        assert _summarize_conditions({}) == ""
        assert _summarize_conditions({"groups": []}) == ""

    def test_no_conditions_key(self):
        assert _summarize_conditions({"groups": [{"conditions": []}]}) == ""


class TestPromptReconciliationResidual:
    """The capital section must surface an explicit residual when the components
    don't reconcile, so the model doesn't fabricate its own (mis-signed) math."""

    def _data(self):
        # Mirrors prod report 330: components don't sum to the account change.
        return {
            "account_value_usd": 446.92,
            "period_start_value_usd": 128.37,
            "period_profit_usd": 4.71,
            "net_deposits_usd": 277.87,
            "total_deposits_usd": 277.87,
            "total_withdrawals_usd": 0.0,
            "adjusted_account_growth_usd": 40.69,
            "unrealized_pnl_change_usd": -9.22,
            "deposits_source": "transfers",
        }

    def test_residual_line_present_and_correct(self):
        prompt = _build_summary_prompt(self._data(), "Jun 22 - Jun 29, 2026")
        assert "UNRECONCILED RESIDUAL" in prompt
        # 318.55 - 277.87 - 4.71 - (-9.22) = 45.19 with these rounded inputs.
        assert "$45.19" in prompt
        assert "unsynced transfer" in prompt

    def test_no_residual_line_when_reconciled(self, sample_report_data):
        # sample fixture reconciles exactly (residual 0) -> no residual line.
        sample_report_data["deposits_source"] = "transfers"
        prompt = _build_summary_prompt(sample_report_data, "Jan 1 - Jan 7, 2026")
        assert "UNRECONCILED RESIDUAL" not in prompt


class TestPromptStrategyEnrichment:
    """Strategy section must surface real sizing/budget/soft-ceiling and trim the
    watchlist, so the model grounds its risk analysis instead of guessing."""

    def _data(self):
        pairs = [f"C{i}-USD" for i in range(392)]
        return {
            "account_value_usd": 446.0, "period_start_value_usd": 128.0,
            "period_profit_usd": 4.71, "net_deposits_usd": 277.87,
            "total_deposits_usd": 277.87, "total_withdrawals_usd": 0.0,
            "adjusted_account_growth_usd": 40.0,
            "bot_strategies": [{
                "name": "RSI OVERSOLD", "strategy_type": "indicator_based",
                "pairs": pairs, "trades_in_period": 30, "wins_in_period": 30,
                "config": {
                    "base_order_size": 5.225, "long_budget_percentage": 50,
                    "enable_soft_ceiling": True, "grace_safety_orders": 2,
                    "max_concurrent_deals": 50, "max_safety_orders": 3,
                    "take_profit_percentage": 1.62,
                },
            }],
        }

    def test_surfaces_sizing_budget_softceiling_grace(self):
        prompt = _build_summary_prompt(self._data(), "Jun 22 - Jun 29, 2026")
        assert "base_order_size=$5.23" in prompt or "base_order_size=$5.22" in prompt
        assert "budget=50% of portfolio" in prompt
        assert "soft_ceiling=enabled" in prompt
        assert "grace_safety_orders=2" in prompt

    def test_pairs_trimmed_not_dumped(self):
        prompt = _build_summary_prompt(self._data(), "Jun 22 - Jun 29, 2026")
        assert "392 pairs" in prompt
        assert "C300-USD" not in prompt  # not every pair is listed

    def test_budget_gating_note_present(self):
        prompt = _build_summary_prompt(self._data(), "Jun 22 - Jun 29, 2026")
        assert "budget-gated" in prompt


class TestGoldenRatioLadderNote:
    """The prompt must explain the small-base + golden-ratio safety-order ladder is
    intentional, so the model stops framing it as under-sizing / over-exposure."""

    def _data(self, volume_scale):
        return {
            "account_value_usd": 446.0, "period_start_value_usd": 128.0,
            "period_profit_usd": 4.71, "net_deposits_usd": 277.87,
            "total_deposits_usd": 277.87, "total_withdrawals_usd": 0.0,
            "adjusted_account_growth_usd": 40.0,
            "bot_strategies": [{
                "name": "RSI OVERSOLD", "strategy_type": "indicator_based",
                "pairs": ["BTC-USD"], "trades_in_period": 30, "wins_in_period": 30,
                "config": {
                    "base_order_size": 1.0, "max_safety_orders": 3,
                    "safety_order_volume_scale": volume_scale,
                    "safety_order_step_scale": volume_scale,
                },
            }],
        }

    def test_note_present_for_golden_ratio_scale(self):
        prompt = _build_summary_prompt(self._data(1.62), "Jun 22 - Jun 29, 2026")
        assert "golden-ratio ladder-in" in prompt
        assert "BY DESIGN" in prompt

    def test_note_absent_for_flat_scale(self):
        prompt = _build_summary_prompt(self._data(1.0), "Jun 22 - Jun 29, 2026")
        assert "golden-ratio ladder-in" not in prompt


class TestUnrealizedSignAndResidualAttribution:
    """A negative unrealized change must read as a LOSS (the old code dropped the
    minus sign → the model called losses gains), and a residual that matches a
    just-past-boundary deposit must be attributed definitively."""

    def _base(self, **over):
        d = {
            "account_value_usd": 446.92, "period_start_value_usd": 128.37,
            "period_profit_usd": 4.71, "net_deposits_usd": 277.87,
            "total_deposits_usd": 277.87, "total_withdrawals_usd": 0.0,
            "adjusted_account_growth_usd": 40.69, "deposits_source": "transfers",
        }
        d.update(over)
        return d

    def test_negative_unrealized_reads_as_loss(self):
        prompt = _build_summary_prompt(self._base(unrealized_pnl_change_usd=-9.36),
                                       "Jun 22 - Jun 29")
        assert "-$9.36" in prompt
        assert "unrealized LOSS" in prompt
        assert "DECREASE in value" in prompt

    def test_positive_unrealized_reads_as_gain(self):
        prompt = _build_summary_prompt(self._base(unrealized_pnl_change_usd=9.36),
                                       "Jun 22 - Jun 29")
        assert "+$9.36" in prompt
        assert "unrealized GAIN" in prompt

    def test_residual_attributed_to_boundary_deposit(self):
        prompt = _build_summary_prompt(
            self._base(unrealized_pnl_change_usd=-9.22,
                       post_window_deposits=[{"date": "2026-06-29 02:44", "amount_usd": 48.0}]),
            "Jun 22 - Jun 29",
        )
        assert "CONFIRMED DEPOSIT that straddled the period boundary" in prompt
        assert "$48.00 on 2026-06-29 02:44" in prompt

    def test_residual_hedged_when_no_matching_deposit(self):
        prompt = _build_summary_prompt(
            self._base(unrealized_pnl_change_usd=-9.22, post_window_deposits=[]),
            "Jun 22 - Jun 29",
        )
        assert "unreconciled (possible unsynced transfer)" in prompt
        assert "CONFIRMED DEPOSIT" not in prompt


class TestPromptMissingKnowledgeFixes:
    """Feed the model real per-bot P&L, the goal trajectory, and a stronger
    golden-ratio note so it stops fabricating and stops pushing base-order growth."""

    def _data(self, **over):
        d = {
            "account_value_usd": 446.0, "period_start_value_usd": 128.0,
            "period_profit_usd": 4.71, "net_deposits_usd": 277.87,
            "total_deposits_usd": 277.87, "total_withdrawals_usd": 0.0,
            "adjusted_account_growth_usd": 40.0,
            "bot_strategies": [{
                "name": "MACD", "strategy_type": "indicator_based",
                "pairs": ["BTC-USD"], "trades_in_period": 2, "wins_in_period": 2,
                "profit_usd_in_period": 0.30,
                "config": {"base_order_size": 1.05, "safety_order_volume_scale": 1.62},
            }],
            "goals": [{
                "name": "Must-Pay", "target_type": "expenses", "target_currency": "USD",
                "expense_period": "monthly", "on_track": False,
                "progress_pct": 1.0, "time_elapsed_pct": 2.3,
                "projected_coverage_pct": 71.5,
                "expense_coverage": {"coverage_pct": 1.0, "total_expenses": 1265.07,
                                     "income_after_tax": 12.73, "covered_count": 0, "total_count": 6},
            }],
        }
        d.update(over)
        return d

    def test_per_bot_realized_pnl_present(self):
        prompt = _build_summary_prompt(self._data(), "Jun 22 - Jun 29")
        assert "realized P&L $0.30" in prompt
        assert "avg $0.15/trade" in prompt

    def test_goal_trajectory_projection_present(self):
        prompt = _build_summary_prompt(self._data(), "Jun 22 - Jun 29")
        assert "~72% coverage by the target date" in prompt
        assert "Do NOT compute or state a naive" in prompt

    def test_golden_note_discourages_base_increase(self):
        prompt = _build_summary_prompt(self._data(), "Jun 22 - Jun 29")
        assert "Do NOT recommend increasing the base order size" in prompt


class TestAbsoluteVsChangeUnrealized:
    """Report both the CURRENT total unrealized P&L (matches live UI) and the
    period CHANGE, clearly distinguished, so they're never conflated."""

    def _data(self, **over):
        d = {
            "account_value_usd": 446.0, "period_start_value_usd": 128.0,
            "period_profit_usd": 4.71, "net_deposits_usd": 277.87,
            "total_deposits_usd": 277.87, "total_withdrawals_usd": 0.0,
            "adjusted_account_growth_usd": 40.0, "deposits_source": "transfers",
            "unrealized_pnl_change_usd": -4.37, "unrealized_pnl_usd": -17.90,
        }
        d.update(over)
        return d

    def test_both_change_and_absolute_present(self):
        p = _build_summary_prompt(self._data(), "Jun 29 - Jun 30")
        assert "CHANGE this period (unrealized): -$4.37" in p
        assert "Total unrealized P&L on open positions right now: -$17.90" in p
        assert "matches the live 'uPnL (active)' figure" in p

    def test_absolute_omitted_when_missing(self):
        p = _build_summary_prompt(self._data(unrealized_pnl_usd=None), "Jun 29 - Jun 30")
        assert "Total unrealized P&L on open positions right now" not in p


# ---------------------------------------------------------------------------
# Post-generation numeric cross-check (validate_summary_figures)
# ---------------------------------------------------------------------------


@pytest.fixture
def crosscheck_report_data():
    """Mirror the production incident: change -$4.09 vs total -$83.2.

    Residual is forced to -$1.85 by construction:
    change(-100) - profit(12.50) - upnl_change(-4.09) - mve(-106.56) = -1.85.
    """
    return {
        "account_value_usd": 5000.00,
        "account_value_btc": 0.05,
        "period_start_value_usd": 5100.00,
        "period_profit_usd": 12.50,
        "period_profit_btc": 0.0001,
        "total_trades": 8,
        "winning_trades": 6,
        "losing_trades": 2,
        "win_rate": 75.0,
        "net_deposits_usd": 0.0,
        "total_deposits_usd": 0.0,
        "total_withdrawals_usd": 0.0,
        "adjusted_account_growth_usd": 12.50,
        "unrealized_pnl_usd": -83.20,
        "unrealized_pnl_change_usd": -4.09,
        "market_value_effect_usd": -106.56,
        "transfer_records": [],
        "goals": [
            {
                "name": "Cover rent",
                "target_type": "expenses",
                "target_currency": "USD",
                "on_track": False,
                "expense_coverage": {
                    "coverage_pct": 1.0,
                    "total_expenses": 2000.0,
                    "income_after_tax": 20.0,
                    "covered_count": 0,
                    "total_count": 5,
                },
                "projected_coverage_pct": 3.0,
                "time_elapsed_pct": 40.0,
            }
        ],
    }


CORRECT_SUMMARY_TEXT = """ECHO-BEGIN
account_start=$5,100.00
account_end=$5,000.00
account_change=-$100.00
period_profit=$12.50
total_trades=8
win_rate=75.0%
unrealized_total=-$83.20
unrealized_change=-$4.09
market_effect=-$106.56
net_deposits=$0.00
residual=-$1.85
ECHO-END
---SUMMARY---
### Performance Overview
Account value moved as shown above; trading profit is in the block across the \
closed trades, with the win rate above holding firm.
### Goal Progress
Coverage for the goal above remains behind target — see the figures above.
### Capital Movements
Market effect, open-position change, total open loss and the residual are all \
in the block above.
### Outlook & Action Items
Stay the course.
---DETAILED---
### Performance Overview
Trading profit and the win rate above are in the block.
### Goal Progress
Coverage for the goal above is behind target.
### Capital Movements
The residual in the block is a small unexplained leftover.
### Outlook & Action Items
Hold steady."""


class TestSummaryCrossCheck:
    """Post-generation numeric cross-check before storage (fail closed)."""

    def test_change_cited_as_total_fails(self, crosscheck_report_data):
        """Production case 1: period change (-$4.09) cited as the total open loss."""
        bad = _parse_tiered_summary(
            "---SUMMARY---\n### Performance Overview\n"
            "Total open loss stands at -$4.09.\n"
            "---DETAILED---\nSee the block."
        )
        reason = validate_summary_figures(bad, crosscheck_report_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "-$4.09" in reason

    def test_sign_flipped_residual_fails(self, crosscheck_report_data):
        """Production case 2: -$1.85 residual cited as +$1.85."""
        bad = _parse_tiered_summary(
            "---SUMMARY---\n### Capital Movements\n"
            "Unreconciled residual: +$1.85.\n"
            "---DETAILED---\nSee the block."
        )
        reason = validate_summary_figures(bad, crosscheck_report_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "+$1.85" in reason

    def test_correct_summary_passes(self, crosscheck_report_data):
        """An ECHO block plus figure-free prose validates clean (byte-identical)."""
        tiered = {"simple": CORRECT_SUMMARY_TEXT, "detailed": None}
        assert validate_summary_figures(tiered, crosscheck_report_data) is None

    def test_count_rate_mismatch_fails(self, crosscheck_report_data):
        """Wrong W/L counts in prose fail."""
        bad = _parse_tiered_summary(
            "---SUMMARY---\n### Performance Overview\n"
            "Closed trades went 5W/3L — see the block.\n"
            "---DETAILED---\nSee the block."
        )
        reason = validate_summary_figures(bad, crosscheck_report_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "5W/3L" in reason

    def test_sub_cent_rounding_passes(self, crosscheck_report_data):
        """A 2dp ECHO citation of a 3dp stored value passes (cents-only tolerance)."""
        data = dict(crosscheck_report_data, period_profit_usd=12.499)
        tiered = {"simple": CORRECT_SUMMARY_TEXT, "detailed": None}
        assert validate_summary_figures(tiered, data) is None

    def test_on_track_claim_without_figures_passes(self, crosscheck_report_data):
        """A figure-free verdict claim passes — only figures are policed now."""
        tiered = _parse_tiered_summary(
            "---SUMMARY---\n### Goal Progress\n"
            "Cover rent is ON TRACK to meet the target — see the block.\n"
            "---DETAILED---\nCover rent ON TRACK."
        )
        assert validate_summary_figures(tiered, crosscheck_report_data) is None

    def test_on_track_claim_with_figure_fails(self, crosscheck_report_data):
        """Production case 3: 1% coverage blessed as ON TRACK fails on the figure."""
        bad = _parse_tiered_summary(
            "---SUMMARY---\n### Goal Progress\n"
            "Cover rent is at 1.0% coverage and ON TRACK to meet the target.\n"
            "---DETAILED---\nCover rent ON TRACK."
        )
        reason = validate_summary_figures(bad, crosscheck_report_data)
        assert reason is not None
        assert "prose carries a figure" in reason
        assert "1.0%" in reason

    @pytest.mark.asyncio
    async def test_e2e_misattributed_figure_corrected_and_accepted(
        self, mock_db, crosscheck_report_data,
    ):
        """A misattributed-but-cued figure is repaired to the accurate value.

        Production incident: the model wrote the change (-$4.09) as the
        total open loss (-$83.20). The sentence uniquely cues UPNL_ABS,
        so the server substitutes the accurate total on the first attempt
        instead of blanking the insights -- and the stored tiers carry
        exact figures, never [TOKEN] placeholders.
        """
        from app.services.reports import report_ai_service as service

        bad_text = (
            "---SUMMARY---\nAccount ended at $5,000.00. "
            "Total open loss stands at -$4.09.\n"
            "---DETAILED---\nTotal open loss: -$4.09."
        )
        with patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
            return_value=MagicMock(),
        ), patch.object(service, "_call_ai", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = bad_text
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=crosscheck_report_data,
                period_label="Jun 29 - Jun 30",
                provider="groq",
            )
        assert "_error" not in result
        assert provider_used == "groq"
        assert mock_call.await_count == 1
        assert "-$83.20" in result["simple"]
        assert "[UPNL_ABS]" not in result["simple"]
        assert "-$4.09" not in result["simple"]

    async def test_e2e_invented_figures_fail_closed_like_provider_failure(
        self, mock_db, crosscheck_report_data,
    ):
        """A hallucinating provider is retried then yields the error sentinel."""
        from app.services.reports import report_ai_service as service
        from app.services.reports.report_ai_service import MAX_SUMMARY_ATTEMPTS

        bad_text = (
            "---SUMMARY---\nQuantum flux reached $0.99 "
            "with 1.62% efficiency.\n"
            "---DETAILED---\nFlux capped at $0.99."
        )
        with patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
            return_value=MagicMock(),
        ), patch.object(service, "_call_ai", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = bad_text
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=crosscheck_report_data,
                period_label="Jun 29 - Jun 30",
                provider=None,
            )
        assert result["_error"] == "validation_failed"
        assert "detail" in result
        assert provider_used is None
        # every provider retried to the cap, none stored
        assert mock_call.await_count == 5 * MAX_SUMMARY_ATTEMPTS

    @pytest.mark.asyncio
    async def test_e2e_good_summary_stores_byte_identical(
        self, mock_db, crosscheck_report_data,
    ):
        """A correct summary passes through unmutated with the provider name."""
        from app.services.reports import report_ai_service as service

        with patch(
            "app.services.ai_service.get_ai_client",
            new_callable=AsyncMock,
            return_value=MagicMock(),
        ), patch.object(service, "_call_ai", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = CORRECT_SUMMARY_TEXT
            result, provider_used = await generate_report_summary(
                db=mock_db,
                user_id=1,
                report_data=crosscheck_report_data,
                period_label="Jun 29 - Jun 30",
                provider=None,
            )
        assert result == _parse_tiered_summary(CORRECT_SUMMARY_TEXT)
        assert provider_used == "claude"
