"""LLM layer: internal types (`llm.base`) and provider adapters (design §8, ADR-005, ADR-008).

OpenAI and Gemini have separate adapters that share only the Chat Completions
format functions (`llm.chat_completions`).

Adapters (and their provider SDKs) are imported inside `make_llm`, so only the
configured provider's SDK is loaded: the anthropic SDK alone takes about 0.5 s to
import, which would delay the first progress line (NFR-05).
"""

from __future__ import annotations

from mercari_shopper.config import Settings
from mercari_shopper.llm.base import LLMClient

SDK_RETRIES = 1  # design §8: one retry on network errors, 429 and 5xx
TIMEOUT_S = 60.0


def make_llm(settings: Settings) -> LLMClient:
    """Build the adapter for LLM_PROVIDER; switching providers needs only .env (AC-14-2)."""
    provider = settings.llm_provider
    if provider == "anthropic":
        import anthropic  # Anthropic client construction (loaded only for this provider)

        from mercari_shopper.llm.anthropic_llm import AnthropicLLM

        client = anthropic.Anthropic(
            api_key=settings.api_key, max_retries=SDK_RETRIES, timeout=TIMEOUT_S
        )
        return AnthropicLLM(client)
    if provider == "openai":
        import openai  # OpenAI client construction (loaded only for this provider)

        from mercari_shopper.llm.openai_llm import OpenAILLM

        client = openai.OpenAI(api_key=settings.api_key, max_retries=SDK_RETRIES, timeout=TIMEOUT_S)
        return OpenAILLM(client)
    if provider == "gemini":
        import openai  # client for Gemini's OpenAI-compatible endpoint (ADR-008; dev only)

        from mercari_shopper.llm.gemini_llm import GEMINI_BASE_URL, GeminiLLM

        client = openai.OpenAI(
            api_key=settings.api_key,
            base_url=GEMINI_BASE_URL,
            max_retries=SDK_RETRIES,
            timeout=TIMEOUT_S,
        )
        return GeminiLLM(client)
    raise ValueError(f"unknown LLM provider {provider!r}; use anthropic, openai or gemini")
