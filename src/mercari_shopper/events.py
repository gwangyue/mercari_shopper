"""Run events, sinks and the JSONL trace (design §13, NFR-04).

Components only emit events; ProgressPrinter (ui/progress.py) turns them into
progress lines and TraceWriter writes one JSON object per event. Events never
carry Settings, so the API key cannot reach a trace; TraceWriter also redacts
any configured secret strings as a second guard.
"""

from __future__ import annotations

import dataclasses
import json
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel  # FinalAnswer and other models are dumped into the trace

from mercari_shopper.config import Settings
from mercari_shopper.models import FinalAnswer


@dataclass(frozen=True)
class RunStarted:
    query: str
    provider: str
    model: str
    fast_model: str
    http_mode: str
    cassette: str | None

    @classmethod
    def from_settings(cls, settings: Settings, query: str) -> RunStarted:
        return cls(
            query=query,
            provider=settings.llm_provider,
            model=settings.llm_model,
            fast_model=settings.llm_fast_model,
            http_mode=settings.http_mode,
            cassette=settings.cassette,
        )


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
    summary: str  # one line for progress output
    content: str = ""  # the exact (sanitized) result the LLM received, for the trace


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
    stage: str = "agent"  # agent: a loop turn; gate: a classify_query attempt


@dataclass(frozen=True)
class FinalReady:
    final: FinalAnswer
    duration_ms: int
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    queries_used: int = 0
    details_used: int = 0


@dataclass(frozen=True)
class RunError:
    message: str


class EventSink(Protocol):
    def emit(self, event: Any) -> None: ...


class NullSink:
    """Discards events."""

    def emit(self, event: Any) -> None:
        return None


class MultiSink:
    """Sends every event to each sink in order."""

    def __init__(self, *sinks: EventSink) -> None:
        self.sinks = sinks

    def emit(self, event: Any) -> None:
        for sink in self.sinks:
            sink.emit(event)


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, (set, frozenset, tuple)):
        return list(obj)
    return str(obj)  # Path, datetime, anything else


class TraceWriter:
    """One JSON object per line: {"ts", "event", ...event fields}. Thread-safe."""

    def __init__(self, path: Path | str, secrets: list[str] | tuple[str, ...] = ()) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._secrets = [s for s in secrets if s]
        self._lock = threading.Lock()
        self._file = self.path.open("w", encoding="utf-8", buffering=1)

    @classmethod
    def for_run(
        cls, runs_dir: Path | str, secrets: list[str] | tuple[str, ...] = ()
    ) -> TraceWriter:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return cls(Path(runs_dir) / f"{stamp}-{uuid.uuid4().hex[:6]}.jsonl", secrets)

    def emit(self, event: Any) -> None:
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": type(event).__name__,
        }
        if dataclasses.is_dataclass(event):
            record.update({f.name: getattr(event, f.name) for f in dataclasses.fields(event)})
        else:
            record["value"] = event
        if isinstance(event, ToolFinished):
            try:  # store tool output as JSON, not as an escaped string
                record["content"] = json.loads(event.content)
            except ValueError:
                pass
        line = json.dumps(record, ensure_ascii=False, default=_jsonable)
        for secret in self._secrets:
            line = line.replace(secret, "[redacted]")
        with self._lock:
            self._file.write(line + "\n")

    def close(self) -> None:
        with self._lock:
            if not self._file.closed:
                self._file.close()

    def __enter__(self) -> TraceWriter:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
