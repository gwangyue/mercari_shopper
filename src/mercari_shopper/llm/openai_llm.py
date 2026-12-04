"""OpenAI adapter (design §8, ADR-005, ADR-008): the delivered LLM path.

The message format is the shared Chat Completions one (`chat_completions.py`);
this module owns only what is OpenAI's own: the `max_completion_tokens`
parameter, `reasoning_effort="none"` on every request, and OpenAI's errors.
"""

from __future__ import annotations

from typing import Any

import openai  # official OpenAI SDK (only llm/ may import provider SDKs)

from mercari_shopper.llm.base import LLMError, LLMResponse, Message, ToolSpec
from mercari_shopper.llm.chat_completions import build_request, from_provider_response

KEY_VAR = "OPENAI_API_KEY"


def error_detail(exc: openai.APIError) -> str:
    """The server's own message from {"error": {"message": ...}}, if any."""
    body: Any = exc.body
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            return err["message"]
    return exc.message


def readable_error(exc: openai.APIError) -> str:
    detail = error_detail(exc)
    if isinstance(exc, openai.AuthenticationError):
        return f"OpenAI rejected the API key (HTTP {exc.status_code}: {detail}); check {KEY_VAR}"
    if isinstance(exc, openai.APITimeoutError):
        return "OpenAI API timed out"
    if isinstance(exc, openai.APIConnectionError):
        return "could not connect to the OpenAI API; check the network"
    if isinstance(exc, openai.APIStatusError):
        return f"OpenAI API returned HTTP {exc.status_code}: {detail}"
    return f"OpenAI API error: {detail}"


class OpenAILLM:
    provider = "openai"
    max_tokens_param = "max_completion_tokens"
    # Chat Completions rejects function tools while reasoning is on (gpt-6.x, verified
    # 2026-12-01), and every call here has tools: turn reasoning off (ADR-005).
    reasoning_effort = "none"

    def __init__(self, client: Any) -> None:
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
