"""Gemini adapter over Google's OpenAI-compatible endpoint (design §8, ADR-008).

Development only (ADR-005): the delivered configuration uses OpenAI. The message
format is the shared Chat Completions one (`chat_completions.py`); this module
owns only what is Gemini's own:

- the endpoint (`GEMINI_BASE_URL`) and the `max_tokens` parameter name;
- no `reasoning_effort` is sent;
- error bodies are a *list* of `{"error": {...}}`, which the SDK does not unpack;
- an invalid key is reported as HTTP 400, not 401.

Thought signatures: Gemini thinking models attach
`extra_content.google.thought_signature` to each tool call and reject the next
turn if it is not sent back. `chat_completions` keeps such non-standard fields
in `ToolCall.provider_data` and merges them back when sending, so nothing more
is needed here.
"""

from __future__ import annotations

from typing import Any

import openai  # OpenAI SDK, used as the client for Gemini's compatible endpoint (ADR-008)

from mercari_shopper.llm.base import LLMError, LLMResponse, Message, ToolSpec
from mercari_shopper.llm.chat_completions import build_request, from_provider_response

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
KEY_VAR = "GEMINI_API_KEY"


def error_detail(exc: openai.APIError) -> str:
    """The server's message from a list body `[{"error": {...}}]` (or a plain dict)."""
    body: Any = exc.body
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            return err["message"]
    return exc.message


def readable_error(exc: openai.APIError) -> str:
    detail = error_detail(exc)
    if isinstance(exc, openai.AuthenticationError) or (
        isinstance(exc, openai.APIStatusError) and "api key" in detail.lower()
    ):
        # An invalid key comes back as HTTP 400 INVALID_ARGUMENT, not 401.
        status = exc.status_code if isinstance(exc, openai.APIStatusError) else "?"
        return f"Gemini rejected the API key (HTTP {status}: {detail}); check {KEY_VAR}"
    if isinstance(exc, openai.APITimeoutError):
        return "Gemini API timed out"
    if isinstance(exc, openai.APIConnectionError):
        return "could not connect to the Gemini API; check the network"
    if isinstance(exc, openai.APIStatusError):
        return f"Gemini API returned HTTP {exc.status_code}: {detail}"
    return f"Gemini API error: {detail}"


class GeminiLLM:
    provider = "gemini"
    max_tokens_param = "max_tokens"  # the compatible endpoint does not take max_completion_tokens
    reasoning_effort = None  # not sent

    def __init__(self, client: Any) -> None:
        # `client` is openai.OpenAI(base_url=GEMINI_BASE_URL, ...), built by make_llm.
        # Retries (network, 429, 5xx) are the SDK's own; make_llm sets max_retries=1.
        self.client = client

    def chat(
        self,
        *,
        model: str,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        tool_choice: str | None = None,
        max_tokens: int = 2048,
    ) -> LLMResponse:
        req = build_request(
            model,
            system,
            messages,
            tools,
            tool_choice,
            max_tokens,
            max_tokens_param=self.max_tokens_param,
            reasoning_effort=self.reasoning_effort,
        )
        try:
            resp = self.client.chat.completions.create(**req)
        except openai.APIError as exc:
            raise LLMError(readable_error(exc)) from exc
        return from_provider_response(resp)
