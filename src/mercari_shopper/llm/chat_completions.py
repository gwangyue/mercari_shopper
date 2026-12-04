"""Chat Completions message format: pure conversion functions (design §8, ADR-008).

Shared by every adapter that speaks the Chat Completions format. This module
holds the format only: no SDK import, no client, no provider-specific
parameter values or error handling; each adapter owns those.

Format specifics: `system` is the first message; tool call `arguments` are a
JSON *string*; every tool result is its own `role: "tool"` message and there
is no is_error field, so errors are marked with an `ERROR: ` prefix.
"""

from __future__ import annotations

import json
from typing import Any

from mercari_shopper.llm.base import LLMError, LLMResponse, Message, ToolCall, ToolSpec

ERROR_PREFIX = "ERROR: "
EMPTY_TURN = "(no content)"  # same placeholder as the Anthropic adapter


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
                        # opaque fields the server wants echoed back (ToolCall.provider_data)
                        **c.provider_data,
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
    *,
    max_tokens_param: str,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """The keyword arguments for `chat.completions.create`.

    The adapter passes its own `max_tokens_param` name (required: the parameter
    name differs between servers) and `reasoning_effort` (None: not sent).
    """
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
            # non-standard fields on the tool call, kept to be echoed back verbatim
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
