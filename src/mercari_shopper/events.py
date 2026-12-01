"""Run events (design §13). T5 adds the tool events; T8 adds the rest and the sinks
that print progress and write traces."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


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


class EventSink(Protocol):
    def emit(self, event: Any) -> None: ...


class NullSink:
    """Discards events."""

    def emit(self, event: Any) -> None:
        return None
