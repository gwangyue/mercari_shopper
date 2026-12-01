"""Anthropic adapter (design §8). Conversions are pure functions; only `chat` does I/O.

Anthropic specifics: `system` is a top-level parameter; tool calls are
`tool_use` content blocks with an object `input`; tool results are
`tool_result` blocks inside a user turn and carry `is_error` natively.
"""

from __future__ import annotations

from typing import Any

import anthropic  # official Anthropic SDK (only llm/ may import provider SDKs)

from mercari_shopper.llm.base import LLMError, LLMResponse, Message, ToolCall, ToolSpec


def _user_blocks(m: Message) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = [
        {
            "type": "tool_result",
            "tool_use_id": r.call_id,
            "content": r.content,
            "is_error": r.is_error,
        }
        for r in m.tool_results
    ]
    if m.text:
        blocks.append({"type": "text", "text": m.text})
    return blocks


def _assistant_blocks(m: Message) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if m.text:  # the API rejects empty text blocks
        blocks.append({"type": "text", "text": m.text})
    blocks += [
        {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in m.tool_calls
    ]
    return blocks or [{"type": "text", "text": "(no content)"}]


def to_provider_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """Internal messages -> Anthropic `messages`.

    "tool" messages become user turns of tool_result blocks. Consecutive
    turns of the same role are merged, because the API expects alternation
    (e.g. tool results followed by a nudge become one user turn).
    """
    out: list[dict[str, Any]] = []
    for m in messages:
        role = "assistant" if m.role == "assistant" else "user"
        blocks = _assistant_blocks(m) if role == "assistant" else _user_blocks(m)
        if not blocks:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": blocks})
    return out


def tools_to_provider(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {"name": t.name, "description": t.description, "input_schema": t.input_schema}
        for t in tools
    ]


def tool_choice_to_provider(name: str | None) -> dict[str, Any] | None:
    return {"type": "tool", "name": name} if name else None


def build_request(
    model: str,
    system: str,
    messages: list[Message],
    tools: list[ToolSpec],
    tool_choice: str | None,
    max_tokens: int,
) -> dict[str, Any]:
    req: dict[str, Any] = {
        "model": model,
        "system": system,
        "messages": to_provider_messages(messages),
        "max_tokens": max_tokens,
    }
    if tools:
        req["tools"] = tools_to_provider(tools)
    choice = tool_choice_to_provider(tool_choice)
    if choice:
        req["tool_choice"] = choice
    return req


def from_provider_response(resp: Any) -> LLMResponse:
    texts: list[str] = []
    calls: list[ToolCall] = []
    for block in resp.content:
        if block.type == "text":
            texts.append(block.text)
        elif block.type == "tool_use":
            args = block.input if isinstance(block.input, dict) else {"_invalid_json": block.input}
            calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(args)))
    usage = resp.usage
    return LLMResponse(
        text="\n".join(texts) if texts else None,
        tool_calls=calls,
        stop_reason=resp.stop_reason or "unknown",
        input_tokens=getattr(usage, "input_tokens", 0) or 0,
        output_tokens=getattr(usage, "output_tokens", 0) or 0,
    )


def _readable(exc: anthropic.APIError) -> str:
    if isinstance(exc, anthropic.AuthenticationError):
        return "Anthropic rejected the API key (HTTP 401); check ANTHROPIC_API_KEY"
    if isinstance(exc, anthropic.APITimeoutError):
        return "Anthropic API timed out"
    if isinstance(exc, anthropic.APIConnectionError):
        return "could not connect to the Anthropic API; check the network"
    if isinstance(exc, anthropic.APIStatusError):
        return f"Anthropic API returned HTTP {exc.status_code}: {exc.message}"
    return f"Anthropic API error: {exc.message}"


class AnthropicLLM:
    provider = "anthropic"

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
        req = build_request(model, system, messages, tools, tool_choice, max_tokens)
        try:
            resp = self.client.messages.create(**req)
        except anthropic.APIError as exc:
            raise LLMError(_readable(exc)) from exc
        return from_provider_response(resp)
