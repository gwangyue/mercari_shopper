"""Test doubles: ScriptedLLM (T4), FakeSource and RecordingSink (T5)."""

from __future__ import annotations

import copy
import itertools
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mercari_shopper.llm.base import LLMResponse, Message, ToolCall, ToolSpec
from mercari_shopper.models import Item
from mercari_shopper.sources.base import SearchPage, SearchQuery

_ids = itertools.count(1)


def tool_call(name: str, call_id: str | None = None, **arguments: Any) -> ToolCall:
    return ToolCall(id=call_id or f"call_{next(_ids)}", name=name, arguments=arguments)


def reply(
    *calls: ToolCall, text: str | None = None, input_tokens: int = 10, output_tokens: int = 5
) -> LLMResponse:
    """A scripted LLM turn: optional text plus zero or more tool calls."""
    return LLMResponse(
        text=text,
        tool_calls=list(calls),
        stop_reason="tool_use" if calls else "end_turn",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


@dataclass
class Call:
    """What the code under test sent on one chat() call (deep-copied)."""

    model: str
    system: str
    messages: list[Message]
    tools: list[ToolSpec]
    tool_choice: str | None
    max_tokens: int


Step = LLMResponse | Callable[[Call], LLMResponse] | Exception


@dataclass
class ScriptedLLM:
    """LLMClient that plays back a script, one step per chat() call.

    A step is an LLMResponse, a function of the recorded Call (to react to
    what was sent), or an exception to raise. Running past the end fails.
    """

    script: list[Step]
    calls: list[Call] = field(default_factory=list)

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
        call = Call(model, system, copy.deepcopy(messages), list(tools), tool_choice, max_tokens)
        self.calls.append(call)
        if len(self.calls) > len(self.script):
            raise AssertionError(f"ScriptedLLM ran out of steps at call {len(self.calls)}")
        step = self.script[len(self.calls) - 1]
        if isinstance(step, Exception):
            raise step
        return step(call) if callable(step) else step

    @property
    def exhausted(self) -> bool:
        return len(self.calls) == len(self.script)


class FakeSource:
    """SearchSource over canned data; records every query and detail id.

    `pages` maps a keyword to items (or an exception to raise); unknown
    keywords return an empty page. `details` maps an id to the detailed Item
    (or an exception); unknown ids raise KeyError, which a test should not hit.
    """

    name = "fake"

    def __init__(
        self,
        pages: dict[str, list[Item] | Exception] | None = None,
        details: dict[str, Item | Exception] | None = None,
        total_found: dict[str, int] | None = None,
    ) -> None:
        self.pages = pages or {}
        self.details = details or {}
        self.total_found = total_found or {}
        self.queries: list[SearchQuery] = []
        self.detail_calls: list[str] = []

    def search(self, q: SearchQuery) -> SearchPage:
        self.queries.append(q)
        result = self.pages.get(q.keyword, [])
        if isinstance(result, Exception):
            raise result
        return SearchPage(
            items=list(result), total_found=self.total_found.get(q.keyword, len(result))
        )

    def get_detail(self, item_id: str) -> Item:
        self.detail_calls.append(item_id)
        result = self.details[item_id]
        if isinstance(result, Exception):
            raise result
        return result


class RecordingSink:
    """EventSink that keeps every event."""

    def __init__(self) -> None:
        self.events: list[Any] = []

    def emit(self, event: Any) -> None:
        self.events.append(event)

    def of(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]
