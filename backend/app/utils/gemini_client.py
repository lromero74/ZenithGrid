"""Thin adapter over the ``google-genai`` SDK (successor of ``google-generativeai``).

Keeps the small ``GenerativeModel(...)`` / ``generate_content_async`` /
``start_chat().send_message_async`` surface the app already used, so callers do
not each re-implement SDK plumbing. Each model owns its own ``genai.Client`` --
no module-global ``configure()`` state, so concurrent users never share a key.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types


def _to_part(item: Any) -> Any:
    """Turn ``{"function_response": {...}}`` dicts into SDK Parts; pass the rest through."""
    if isinstance(item, dict) and "function_response" in item:
        fr = item["function_response"]
        return types.Part.from_function_response(name=fr["name"], response=fr["response"])
    return item


class GeminiChat:
    """Stateful chat (history kept by the SDK chat object)."""

    def __init__(self, chat: Any):
        self._chat = chat

    async def send_message_async(self, message: Any):
        if isinstance(message, list):
            message = [_to_part(m) for m in message]
        else:
            message = _to_part(message)
        return await self._chat.send_message(message)


class GeminiModel:
    """A Gemini model bound to one API key plus fixed system/tools config."""

    def __init__(
        self,
        api_key: str,
        model_name: str,
        system_instruction: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        generation_config: Optional[Dict[str, Any]] = None,
    ):
        self.model_name = model_name
        self._client = genai.Client(api_key=api_key)
        self._system_instruction = system_instruction
        self._tools = tools
        self._generation_config = generation_config or {}

    def _config(self, generation_config: Optional[Dict[str, Any]] = None) -> types.GenerateContentConfig:
        kwargs: Dict[str, Any] = dict(self._generation_config)
        kwargs.update(generation_config or {})
        if self._system_instruction:
            kwargs["system_instruction"] = self._system_instruction
        if self._tools:
            kwargs["tools"] = [types.Tool(**t) for t in self._tools]
            # The app executes tools itself; never let the SDK auto-call anything.
            kwargs["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)
        return types.GenerateContentConfig(**kwargs)

    async def generate_content_async(self, prompt: Any, generation_config: Optional[Dict[str, Any]] = None):
        return await self._client.aio.models.generate_content(
            model=self.model_name, contents=prompt, config=self._config(generation_config),
        )

    def generate_content(self, prompt: Any, generation_config: Optional[Dict[str, Any]] = None):
        """Blocking variant (for ``asyncio.to_thread`` callers)."""
        return self._client.models.generate_content(
            model=self.model_name, contents=prompt, config=self._config(generation_config),
        )

    def start_chat(self) -> GeminiChat:
        return GeminiChat(self._client.aio.chats.create(model=self.model_name, config=self._config()))
