"""OpenAI Chat Completions adapter; also serves Gemini's OpenAI-compatible endpoint.

OpenAI specifics: `system` is the first message; tool call `arguments` are a
JSON *string*; every tool result is its own `role: "tool"` message and there
is no is_error field, so errors are marked with an `ERROR: ` prefix.
"""

from __future__ import annotations

import json
from typing import Any

import openai  # official OpenAI SDK (only llm/ may import provider SDKs)

from mercari_shopper.llm.base import LLMError, LLMResponse, Message, ToolCall, ToolSpec

ERROR_PREFIX = "ERROR: "
EMPTY_TURN = "(no content)"  # same placeholder as the Anthropic adapter
API_KEY_VARS = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}


def to_provider_messages(system: str, messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in messages:
        if m.role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": m.text or None}
            if not m.text and not m.tool_calls:
                # content=null is only valid next to tool_calls; an empty turn (answered
                # by a nudge) would otherwise be rejected with HTTP 400.
                msg["content"] = EMPTY_TURN
            if m.tool_calls:
                msg["tool_calls"] = [
                    {
                        **c.provider_data,  # e.g. Gemini's thought_signature, echoed back
                        "id": c.id,
                        "type": "function",
                        "function": {
                            "name": c.name,
                            "arguments": json.dumps(c.arguments, ensure_ascii=False),
                        },
                    }
                    for c in m.tool_calls
                ]
            out.append(msg)
            continue
        for r in m.tool_results:
            content = ERROR_PREFIX + r.content if r.is_error else r.content
            out.append({"role": "tool", "tool_call_id": r.call_id, "content": content})
        if m.text:
            out.append({"role": "user", "content": m.text})
    return out


def tools_to_provider(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.input_schema,
            },
        }
        for t in tools
    ]


def tool_choice_to_provider(name: str | None) -> dict[str, Any] | None:
    return {"type": "function", "function": {"name": name}} if name else None


def build_request(
    model: str,
    system: str,
    messages: list[Message],
    tools: list[ToolSpec],
    tool_choice: str | None,
    max_tokens: int,
    max_tokens_param: str = "max_completion_tokens",
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    req: dict[str, Any] = {
        "model": model,
        "messages": to_provider_messages(system, messages),
        max_tokens_param: max_tokens,
    }
    if reasoning_effort:
        req["reasoning_effort"] = reasoning_effort
    if tools:
        req["tools"] = tools_to_provider(tools)
    choice = tool_choice_to_provider(tool_choice)
    if choice:
        req["tool_choice"] = choice
    return req


def _parse_arguments(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {"_invalid_json": raw}
    return value if isinstance(value, dict) else {"_invalid_json": raw}


def from_provider_response(resp: Any) -> LLMResponse:
    if not resp.choices:
        raise LLMError("the LLM returned no choices")
    choice = resp.choices[0]
    msg = choice.message
    calls = [
        ToolCall(
            # some OpenAI-compatible servers omit ids; results must still pair up
            id=tc.id or f"call_{i}",
            name=tc.function.name,
            arguments=_parse_arguments(tc.function.arguments),
            provider_data=dict(tc.model_extra or {}),
        )
        for i, tc in enumerate(msg.tool_calls or [])
    ]
    usage = resp.usage
    return LLMResponse(
        text=msg.content or None,
        tool_calls=calls,
        stop_reason=choice.finish_reason or "unknown",
        input_tokens=(usage.prompt_tokens if usage else 0) or 0,
        output_tokens=(usage.completion_tokens if usage else 0) or 0,
    )


def error_detail(exc: openai.APIError) -> str:
    """The server's own error message, if any.

    OpenAI sends {"error": {"message": ...}}; Gemini's compatible endpoint
    sends a list of those, which the SDK does not unpack.
    """
    body: Any = exc.body
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            return err["message"]
    return exc.message


class OpenAILLM:
    def __init__(
        self,
        client: Any,
        *,
        provider: str = "openai",
        max_tokens_param: str = "max_completion_tokens",
        reasoning_effort: str | None = None,
    ) -> None:
        # Retries (network, 429, 5xx) are the SDK's own; make_llm sets max_retries=1.
        self.client = client
        self.provider = provider
        self.max_tokens_param = max_tokens_param
        self.reasoning_effort = reasoning_effort  # None: the parameter is not sent

    def _readable(self, exc: openai.APIError) -> str:
        name = self.provider.capitalize()
        key_var = API_KEY_VARS.get(self.provider, "the API key")
        detail = error_detail(exc)
        if isinstance(exc, openai.AuthenticationError) or (
            isinstance(exc, openai.APIStatusError) and "api key" in detail.lower()
        ):
            # Gemini reports an invalid key as HTTP 400, not 401.
            status = exc.status_code if isinstance(exc, openai.APIStatusError) else "?"
            return f"{name} rejected the API key (HTTP {status}: {detail}); check {key_var}"
        if isinstance(exc, openai.APITimeoutError):
            return f"{name} API timed out"
        if isinstance(exc, openai.APIConnectionError):
            return f"could not connect to the {name} API; check the network"
        if isinstance(exc, openai.APIStatusError):
            return f"{name} API returned HTTP {exc.status_code}: {detail}"
        return f"{name} API error: {detail}"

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
            self.max_tokens_param,
            self.reasoning_effort,
        )
        try:
            resp = self.client.chat.completions.create(**req)
        except openai.APIError as exc:
            raise LLMError(self._readable(exc)) from exc
        return from_provider_response(resp)
