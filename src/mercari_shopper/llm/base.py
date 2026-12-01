"""Internal LLM types (design §8, ADR-005).

The agent, gate and tools depend only on this module. Provider SDKs are
imported solely by the adapters in this package.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


class LLMError(Exception):
    """An LLM call failed after the adapter's retry; the message is user-readable."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]  # JSON Schema of the arguments object


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    # Parsed arguments. If a provider sent malformed JSON, this is
    # {"_invalid_json": "<raw text>"} so argument validation reports it.
    arguments: dict[str, Any]
    # Opaque provider fields the adapter must send back unchanged in the
    # assistant turn, e.g. Gemini's extra_content.google.thought_signature.
    # Agent code never reads it; traces should not log it.
    provider_data: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


@dataclass
class Message:
    role: Literal["user", "assistant", "tool"]
    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)  # role == "tool"


@dataclass(frozen=True)
class LLMResponse:
    text: str | None
    tool_calls: list[ToolCall]
    stop_reason: str
    input_tokens: int
    output_tokens: int


class LLMClient(Protocol):
    def chat(
        self,
        *,
        model: str,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        tool_choice: str | None = None,  # a tool name forces that tool; None = model decides
        max_tokens: int = 2048,
    ) -> LLMResponse: ...
