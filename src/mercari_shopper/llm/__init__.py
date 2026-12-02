"""LLM layer: internal types (`llm.base`) and provider adapters (design §8, ADR-005).

Adapters (and their provider SDKs) are imported inside `make_llm`, so only the
configured provider's SDK is loaded: the anthropic SDK alone takes about 0.5 s to
import, which would delay the first progress line (NFR-05).
"""

from __future__ import annotations

from mercari_shopper.config import Settings
from mercari_shopper.llm.base import LLMClient

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
SDK_RETRIES = 1  # design §8: one retry on network errors, 429 and 5xx
TIMEOUT_S = 60.0
OPENAI_REASONING_EFFORT = "none"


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
    if provider in ("openai", "gemini"):
        import openai  # OpenAI client construction, also for Gemini (loaded only when used)

        from mercari_shopper.llm.openai_llm import OpenAILLM

        if provider == "openai":
            client = openai.OpenAI(
                api_key=settings.api_key, max_retries=SDK_RETRIES, timeout=TIMEOUT_S
            )
            # Chat Completions rejects function tools while reasoning is on (gpt-6.x,
            # verified 2026-12-01), and every call here has tools: turn reasoning off
            # (ADR-005).
            return OpenAILLM(client, provider="openai", reasoning_effort=OPENAI_REASONING_EFFORT)
        client = openai.OpenAI(
            api_key=settings.api_key,
            base_url=GEMINI_BASE_URL,
            max_retries=SDK_RETRIES,
            timeout=TIMEOUT_S,
        )
        # Development only (ADR-005). Gemini's compatible endpoint takes max_tokens.
        return OpenAILLM(client, provider="gemini", max_tokens_param="max_tokens")
    raise ValueError(f"unknown LLM provider {provider!r}; use anthropic, openai or gemini")
