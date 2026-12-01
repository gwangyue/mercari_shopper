"""Run events (design §13). T5/T6 add the tool and LLM events; T8 adds the rest and
the sinks that print progress and write traces."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ClarifyAsked:
    round: int
    question: str


@dataclass(frozen=True)
class GateDone:
    intent: str
    action: str  # "reply" | "agent"
    product: str | None
    output_lang: str
    assumptions: list[str]
    clarify_rounds: int
    duration_ms: int


@dataclass(frozen=True)
class ToolStarted:
    call_id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolFinished:
    call_id: str
    name: str
    is_error: bool
    duration_ms: int
    summary: str  # one line for progress output; never the full tool result


@dataclass(frozen=True)
class LLMCalled:
    turn: int
    model: str
    stop_reason: str
    tool_names: list[str]
    input_tokens: int
    output_tokens: int
    duration_ms: int
    forced_tool: str | None = None
    text: str | None = None  # the model's own words this turn (may explain its plan)


class EventSink(Protocol):
    def emit(self, event: Any) -> None: ...


class NullSink:
    """Discards events."""

    def emit(self, event: Any) -> None:
        return None
