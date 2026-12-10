"""
AI Service Module

Provides a unified interface for accessing AI clients (Anthropic, OpenAI, Google Gemini, xAI Grok, Groq).
Used by grid trading and other AI-powered features.
"""

import logging
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.ai_model_ids import AI_ANALYSIS_MODEL_IDS  # noqa: F401 -- re-exported canonical IDs

logger = logging.getLogger(__name__)


async def get_ai_client(provider: str = "anthropic", user_id: Optional[int] = None, db: Optional[AsyncSession] = None):
    """
    Get an AI client for the specified provider.

    Args:
        provider: AI provider name ("anthropic", "openai", "gemini", "grok", or "groq")
        user_id: Optional user ID to get user-specific API keys
        db: Optional database session for fetching user credentials

    Returns:
        AI client instance (AsyncAnthropic, AsyncOpenAI, or a GeminiClientWrapper)

    Raises:
        ValueError: If provider is invalid or credentials are missing
    """
    # Normalize provider name
    provider = provider.lower()

    # Get API key: try user's AIProviderCredential first, then system fallback
    api_key = None
    if user_id and db:
        try:
            from app.services.ai_credential_service import get_user_api_key
            # Map provider names to credential table names
            provider_map = {
                "anthropic": "claude",
                "claude": "claude",
                "openai": "openai",
                "gemini": "gemini",
                "grok": "grok",
                "groq": "groq",
            }
            cred_provider = provider_map.get(provider, provider)
            api_key = await get_user_api_key(db, user_id, cred_provider)
        except Exception as e:
            logger.debug(f"Could not fetch user credential for {provider}: {e}")

    # Fallback to system credentials
    if not api_key:
        from app.config import settings
        if provider == "anthropic":
            api_key = settings.anthropic_api_key
        elif provider == "openai":
            api_key = settings.openai_api_key
        elif provider == "gemini":
            api_key = settings.gemini_api_key
        elif provider == "grok":
            api_key = settings.grok_api_key
        elif provider == "groq":
            api_key = settings.groq_api_key

    if not api_key:
        raise ValueError(f"No API key configured for provider: {provider}")

    # Create and return client
    if provider == "anthropic":
        from anthropic import AsyncAnthropic
        return AsyncAnthropic(api_key=api_key)
    elif provider == "openai":
        from openai import AsyncOpenAI
        return AsyncOpenAI(api_key=api_key)
    elif provider == "gemini":
        # Return a wrapper that creates per-request model instances
        # (avoids module-global genai.configure() race condition between users)
        return GeminiClientWrapper(api_key=api_key)
    elif provider == "grok":
        from openai import AsyncOpenAI
        return AsyncOpenAI(api_key=api_key, base_url="https://api.x.ai/v1")
    elif provider == "groq":
        from openai import AsyncOpenAI
        return AsyncOpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1")
    else:
        raise ValueError(f"Unsupported AI provider: {provider}")


class GeminiClientWrapper:
    """
    Per-request Gemini client wrapper holding one user's API key.

    Every model gets its own ``genai.Client`` (see app.utils.gemini_client), so
    there is no module-global configure() state to race between users.
    """

    def __init__(self, api_key: str):
        self.api_key = api_key

    def GenerativeModel(self, model_name: str = "gemini-2.0-flash", **kwargs):
        """Create a model instance bound to this wrapper's API key."""
        from app.utils.gemini_client import GeminiModel
        return GeminiModel(self.api_key, model_name, **kwargs)


async def get_ai_analysis(
    client,
    provider: str,
    prompt: str,
    model: Optional[str] = None
) -> str:
    """
    Get AI analysis from the specified client.

    Args:
        client: AI client instance
        provider: Provider name ("anthropic", "openai", "gemini", "grok", or "groq")
        prompt: Analysis prompt
        model: Optional model name override

    Returns:
        AI response text
    """
    provider = provider.lower()

    if provider == "anthropic":
        if not model:
            model = AI_ANALYSIS_MODEL_IDS["anthropic"]

        response = await client.messages.create(
            model=model,
            max_tokens=2000,
            messages=[{"role": "user", "content": prompt}]
        )
        return response.content[0].text

    elif provider == "openai":
        if not model:
            model = AI_ANALYSIS_MODEL_IDS["openai"]

        response = await client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2000
        )
        return response.choices[0].message.content

    elif provider == "gemini":
        if not model:
            model = AI_ANALYSIS_MODEL_IDS["gemini"]

        model_instance = client.GenerativeModel(model)
        response = await model_instance.generate_content_async(prompt)
        return response.text

    elif provider == "grok":
        if not model:
            model = AI_ANALYSIS_MODEL_IDS["grok"]

        response = await client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2000,
        )
        return response.choices[0].message.content

    elif provider == "groq":
        if not model:
            model = AI_ANALYSIS_MODEL_IDS["groq"]

        response = await client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2000,
        )
        return response.choices[0].message.content

    else:
        raise ValueError(f"Unsupported AI provider: {provider}")
