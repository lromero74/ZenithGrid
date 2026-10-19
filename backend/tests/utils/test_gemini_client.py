"""Tests for app.utils.gemini_client (adapter over the google-genai SDK).

The SDK client is mocked; real SDK ``types`` are used so config/part
construction is validated against the installed SDK. No network.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from google.genai import types

from app.utils.gemini_client import GeminiChat, GeminiModel

TOOLS = [{"function_declarations": [{
    "name": "get_portfolio_context",
    "description": "d",
    "parameters": {"type": "object", "properties": {"a": {"type": "string"}}},
}]}]


@pytest.fixture
def sdk_client():
    with patch("app.utils.gemini_client.genai.Client") as MockClient:
        yield MockClient.return_value


class TestGeminiModel:
    def test_client_bound_to_given_key(self):
        with patch("app.utils.gemini_client.genai.Client") as MockClient:
            GeminiModel("k-1", "gemini-2.0-flash")
        MockClient.assert_called_once_with(api_key="k-1")

    def test_config_has_system_tools_and_disables_auto_calls(self, sdk_client):
        model = GeminiModel("k", "m", system_instruction="sys", tools=TOOLS)
        cfg = model._config()
        assert cfg.system_instruction == "sys"
        assert cfg.tools[0].function_declarations[0].name == "get_portfolio_context"
        assert cfg.automatic_function_calling.disable is True

    def test_config_without_tools_has_no_auto_call_override(self, sdk_client):
        cfg = GeminiModel("k", "m")._config({"temperature": 0, "max_output_tokens": 8192})
        assert cfg.temperature == 0
        assert cfg.max_output_tokens == 8192
        assert cfg.tools is None
        assert cfg.automatic_function_calling is None

    def test_invalid_generation_option_fails_fast(self, sdk_client):
        with pytest.raises(Exception):
            GeminiModel("k", "m")._config({"not_a_real_option": 1})

    @pytest.mark.asyncio
    async def test_generate_content_async_passes_model_and_prompt(self, sdk_client):
        sdk_client.aio.models.generate_content = AsyncMock(return_value="resp")
        out = await GeminiModel("k", "gemini-x").generate_content_async("hi")
        assert out == "resp"
        kwargs = sdk_client.aio.models.generate_content.call_args.kwargs
        assert kwargs["model"] == "gemini-x" and kwargs["contents"] == "hi"

    def test_generate_content_sync_merges_generation_config(self, sdk_client):
        sdk_client.models.generate_content = MagicMock(return_value="resp")
        out = GeminiModel("k", "m").generate_content("p", generation_config={"temperature": 0})
        assert out == "resp"
        assert sdk_client.models.generate_content.call_args.kwargs["config"].temperature == 0


class TestGeminiChat:
    @pytest.mark.asyncio
    async def test_function_response_dicts_become_sdk_parts(self, sdk_client):
        chat = MagicMock()
        chat.send_message = AsyncMock(return_value="r")
        sdk_client.aio.chats.create = MagicMock(return_value=chat)

        gc = GeminiModel("k", "m", tools=TOOLS).start_chat()
        assert isinstance(gc, GeminiChat)
        await gc.send_message_async([{"function_response": {"name": "f", "response": {"x": 1}}}])

        sent = chat.send_message.call_args.args[0]
        assert isinstance(sent[0], types.Part)
        assert sent[0].function_response.name == "f"
        assert sent[0].function_response.response == {"x": 1}

    @pytest.mark.asyncio
    async def test_plain_text_message_passes_through(self, sdk_client):
        chat = MagicMock()
        chat.send_message = AsyncMock(return_value="r")
        sdk_client.aio.chats.create = MagicMock(return_value=chat)
        await GeminiModel("k", "m").start_chat().send_message_async("hello")
        chat.send_message.assert_awaited_once_with("hello")
