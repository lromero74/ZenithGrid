"""Tests for GeminiProvider.call_with_tools.

Mocks app.utils.gemini_client.GeminiModel at the provider level. Covers:
- Schema translation: {name, description, input_schema} → FunctionDeclaration dict
- Single function_call turn → function_response, then final text
- Multi function_call in one turn
- Text-only response terminates
- MAX_TURNS cap forces a final text call
- Tool error surfaces in function_response
- No tools → single shot (plain .text)
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.indicators.ai_providers import GeminiProvider, NormalizedToolCall, TokenUsage
from app.indicators.ai_providers.gemini_provider import translate_schema
from app.indicators.ai_tools import ToolContext


def _ctx():
    return ToolContext(
        db=MagicMock(), user_id=1, product_id="ETH-USD",
        current_price=100.0, account_id=1,
    )


def _fc_part(name, args):
    fc = SimpleNamespace(name=name, args=args)
    return SimpleNamespace(function_call=fc, text=None)


def _text_part(text):
    return SimpleNamespace(function_call=None, text=text)


def _response(parts, text=None, prompt_token_count=0, candidates_token_count=0):
    content = SimpleNamespace(parts=parts)
    candidate = SimpleNamespace(content=content)
    usage_metadata = SimpleNamespace(
        prompt_token_count=prompt_token_count,
        candidates_token_count=candidates_token_count,
    )
    resp = SimpleNamespace(
        candidates=[candidate], text=text or "", usage_metadata=usage_metadata,
    )
    return resp


PORTFOLIO_SCHEMA = [{
    "name": "get_portfolio_context",
    "description": "Returns other open positions.",
    "input_schema": {"type": "object", "properties": {}},
}]


class TestTranslateSchema:
    def test_produces_function_declaration_list(self):
        out = translate_schema(PORTFOLIO_SCHEMA)
        assert len(out) == 1
        decl = out[0]
        assert decl["name"] == "get_portfolio_context"
        assert decl["description"] == "Returns other open positions."
        assert decl["parameters"] == {"type": "object", "properties": {}}

    def test_empty_returns_empty(self):
        assert translate_schema([]) == []


class TestGeminiProvider:
    @pytest.mark.asyncio
    async def test_single_tool_turn(self):
        final_json = json.dumps({"signal": "buy", "confidence": 80, "reasoning": "ok"})
        scripted = [
            _response([_fc_part("get_portfolio_context", {})]),
            _response([_text_part(final_json)], text=final_json),
        ]
        mock_chat = MagicMock()
        mock_chat.send_message_async = AsyncMock(side_effect=scripted)
        mock_model = MagicMock()
        mock_model.start_chat = MagicMock(return_value=mock_chat)

        provider = GeminiProvider(api_key="sk-test")
        with patch.object(provider, "_execute_tool",
                          new_callable=AsyncMock, return_value={"other_open_positions": []}):
            with patch("app.utils.gemini_client.GeminiModel", return_value=mock_model):
                text, calls, _ = await provider.call_with_tools(
                    system=None, user="prompt", tools=PORTFOLIO_SCHEMA,
                    tool_ctx=_ctx(), max_turns=4,
                )

        assert text == final_json
        assert len(calls) == 1
        assert isinstance(calls[0], NormalizedToolCall)
        assert calls[0].name == "get_portfolio_context"
        assert mock_chat.send_message_async.await_count == 2

    @pytest.mark.asyncio
    async def test_multi_tool_single_turn(self):
        final_json = json.dumps({"signal": "hold", "confidence": 50, "reasoning": "m"})
        scripted = [
            _response([
                _fc_part("get_position_context", {}),
                _fc_part("get_portfolio_context", {}),
            ]),
            _response([_text_part(final_json)], text=final_json),
        ]
        mock_chat = MagicMock()
        mock_chat.send_message_async = AsyncMock(side_effect=scripted)
        mock_model = MagicMock()
        mock_model.start_chat = MagicMock(return_value=mock_chat)

        tools = PORTFOLIO_SCHEMA + [{
            "name": "get_position_context",
            "description": "Position details.",
            "input_schema": {"type": "object", "properties": {}},
        }]
        provider = GeminiProvider(api_key="sk-test")
        with patch.object(provider, "_execute_tool",
                          new_callable=AsyncMock, return_value={"ok": True}):
            with patch("app.utils.gemini_client.GeminiModel", return_value=mock_model):
                text, calls, _ = await provider.call_with_tools(
                    system=None, user="p", tools=tools, tool_ctx=_ctx(), max_turns=4,
                )

        assert text == final_json
        assert {c.name for c in calls} == {"get_position_context", "get_portfolio_context"}

    @pytest.mark.asyncio
    async def test_cap_reached_forces_text(self):
        """After max_turns tool-call responses, provider must force a final text turn."""
        scripted = [
            _response([_fc_part("get_portfolio_context", {})])
            for _ in range(4)
        ]
        final_json = json.dumps({"signal": "hold", "confidence": 0, "reasoning": "capped"})
        scripted.append(_response([_text_part(final_json)], text=final_json))

        mock_chat = MagicMock()
        mock_chat.send_message_async = AsyncMock(side_effect=scripted)
        mock_model = MagicMock()
        mock_model.start_chat = MagicMock(return_value=mock_chat)

        provider = GeminiProvider(api_key="sk-test")
        with patch.object(provider, "_execute_tool",
                          new_callable=AsyncMock, return_value={"ok": True}):
            with patch("app.utils.gemini_client.GeminiModel", return_value=mock_model):
                text, _, _ = await provider.call_with_tools(
                    system=None, user="p", tools=PORTFOLIO_SCHEMA,
                    tool_ctx=_ctx(), max_turns=4,
                )
        assert text == final_json

    @pytest.mark.asyncio
    async def test_tool_error_in_result(self):
        final_json = json.dumps({"signal": "hold", "confidence": 0, "reasoning": ""})
        scripted = [
            _response([_fc_part("get_portfolio_context", {})]),
            _response([_text_part(final_json)], text=final_json),
        ]
        mock_chat = MagicMock()
        mock_chat.send_message_async = AsyncMock(side_effect=scripted)
        mock_model = MagicMock()
        mock_model.start_chat = MagicMock(return_value=mock_chat)

        provider = GeminiProvider(api_key="sk-test")
        with patch.object(provider, "_execute_tool",
                          new_callable=AsyncMock, return_value={"error": "boom"}):
            with patch("app.utils.gemini_client.GeminiModel", return_value=mock_model):
                text, calls, _ = await provider.call_with_tools(
                    system=None, user="p", tools=PORTFOLIO_SCHEMA,
                    tool_ctx=_ctx(), max_turns=4,
                )
        assert text == final_json
        assert calls[0].output == {"error": "boom"}

    @pytest.mark.asyncio
    async def test_no_tools_is_single_shot(self):
        final_json = json.dumps({"signal": "buy", "confidence": 90, "reasoning": ""})
        mock_model = MagicMock()
        mock_model.generate_content_async = AsyncMock(
            return_value=_response([_text_part(final_json)], text=final_json)
        )
        provider = GeminiProvider(api_key="sk-test")
        with patch("app.utils.gemini_client.GeminiModel", return_value=mock_model):
            text, calls, _ = await provider.call_with_tools(
                system=None, user="p", tools=[], tool_ctx=_ctx(), max_turns=4,
            )
        assert text == final_json
        assert calls == []

    @pytest.mark.asyncio
    async def test_system_prompt_becomes_system_instruction(self):
        final_json = json.dumps({"signal": "hold", "confidence": 0, "reasoning": ""})
        captured_kwargs = {}

        def _make_model(*args, **kwargs):
            captured_kwargs.update(kwargs)
            m = MagicMock()
            m.generate_content_async = AsyncMock(
                return_value=_response([_text_part(final_json)], text=final_json)
            )
            return m

        provider = GeminiProvider(api_key="sk-test")
        with patch("app.utils.gemini_client.GeminiModel", side_effect=_make_model):
            await provider.call_with_tools(
                system="You are an expert trader.", user="go",
                tools=[], tool_ctx=_ctx(), max_turns=4,
            )
        assert captured_kwargs.get("system_instruction") == "You are an expert trader."


class TestGeminiUsage:
    """Phase F: usage tokens are summed across every turn and returned."""

    @pytest.mark.asyncio
    async def test_usage_summed_across_tool_turns(self):
        final_json = json.dumps({"signal": "hold", "confidence": 0, "reasoning": ""})
        scripted = [
            _response(
                [_fc_part("get_portfolio_context", {})],
                prompt_token_count=100, candidates_token_count=50,
            ),
            _response(
                [_text_part(final_json)], text=final_json,
                prompt_token_count=150, candidates_token_count=75,
            ),
        ]
        mock_chat = MagicMock()
        mock_chat.send_message_async = AsyncMock(side_effect=scripted)
        mock_model = MagicMock()
        mock_model.start_chat = MagicMock(return_value=mock_chat)

        provider = GeminiProvider(api_key="sk-test")
        with patch.object(provider, "_execute_tool",
                          new_callable=AsyncMock, return_value={"ok": True}):
            with patch("app.utils.gemini_client.GeminiModel", return_value=mock_model):
                _, _, usage = await provider.call_with_tools(
                    system=None, user="p", tools=PORTFOLIO_SCHEMA,
                    tool_ctx=_ctx(), max_turns=4,
                )
        assert isinstance(usage, TokenUsage)
        assert usage.input_tokens == 250
        assert usage.output_tokens == 125

    @pytest.mark.asyncio
    async def test_usage_on_single_shot_call(self):
        final_json = json.dumps({"signal": "buy", "confidence": 80, "reasoning": ""})
        mock_model = MagicMock()
        mock_model.generate_content_async = AsyncMock(
            return_value=_response(
                [_text_part(final_json)], text=final_json,
                prompt_token_count=42, candidates_token_count=17,
            )
        )
        provider = GeminiProvider(api_key="sk-test")
        with patch("app.utils.gemini_client.GeminiModel", return_value=mock_model):
            _, _, usage = await provider.call_with_tools(
                system=None, user="p", tools=[], tool_ctx=_ctx(), max_turns=4,
            )
        assert usage.input_tokens == 42
        assert usage.output_tokens == 17

    @pytest.mark.asyncio
    async def test_usage_defaults_to_zero_when_missing(self):
        """A response without usage_metadata doesn't crash — counts 0."""
        final_json = json.dumps({"signal": "hold", "confidence": 0, "reasoning": ""})
        content = SimpleNamespace(parts=[_text_part(final_json)])
        candidate = SimpleNamespace(content=content)
        mock_model = MagicMock()
        mock_model.generate_content_async = AsyncMock(
            return_value=SimpleNamespace(
                candidates=[candidate], text=final_json,
            )
        )
        provider = GeminiProvider(api_key="sk-test")
        with patch("app.utils.gemini_client.GeminiModel", return_value=mock_model):
            _, _, usage = await provider.call_with_tools(
                system=None, user="p", tools=[], tool_ctx=_ctx(), max_turns=4,
            )
        assert usage.input_tokens == 0
        assert usage.output_tokens == 0


class TestGeminiThoughtsTokens:
    """Gemini 2.5 thinking tokens are billed as output and must be counted."""

    @staticmethod
    def _resp(**meta):
        return SimpleNamespace(usage_metadata=SimpleNamespace(**meta))

    def test_thoughts_tokens_counted_as_output(self):
        from app.indicators.ai_providers.gemini_provider import _accumulate_gemini_usage
        usage = TokenUsage()
        _accumulate_gemini_usage(usage, self._resp(
            prompt_token_count=10, candidates_token_count=5, thoughts_token_count=7))
        assert usage.input_tokens == 10
        assert usage.output_tokens == 12

    def test_thoughts_none_leaves_output_unchanged(self):
        from app.indicators.ai_providers.gemini_provider import _accumulate_gemini_usage
        usage = TokenUsage()
        _accumulate_gemini_usage(usage, self._resp(
            prompt_token_count=10, candidates_token_count=5, thoughts_token_count=None))
        assert usage.output_tokens == 5

    def test_thoughts_absent_attribute_unchanged(self):
        from app.indicators.ai_providers.gemini_provider import _accumulate_gemini_usage
        usage = TokenUsage()
        _accumulate_gemini_usage(usage, self._resp(
            prompt_token_count=10, candidates_token_count=5))
        assert usage.output_tokens == 5
