"""Test doubles: ScriptedLLM (T4). FakeSource is added in T5."""

from __future__ import annotations

import copy
import itertools
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mercari_shopper.llm.base import LLMResponse, Message, ToolCall, ToolSpec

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
