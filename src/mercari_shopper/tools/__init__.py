"""ToolExecutor: registers the four tools, validates arguments and turns every
failure into an is_error result the LLM can act on (design §9, AC-03-2/3, AC-05-2)."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydantic import BaseModel, ValidationError  # argument validation and JSON Schema

from mercari_shopper.events import ToolFinished, ToolStarted
from mercari_shopper.llm.base import ToolCall, ToolResult, ToolSpec
from mercari_shopper.tools.base import Tool, ToolContext, ToolError
from mercari_shopper.tools.detail import GetItemDetailsTool
from mercari_shopper.tools.rank import RankCandidatesTool
from mercari_shopper.tools.search import SearchItemsTool
from mercari_shopper.tools.submit import SubmitRecommendationsTool

MAX_PARALLEL = 3  # design §10: tool calls of one turn run concurrently


def default_tools() -> list[Tool]:
    return [
        SearchItemsTool(),
        RankCandidatesTool(),
        GetItemDetailsTool(),
        SubmitRecommendationsTool(),
    ]


def inline_schema(model: type[BaseModel]) -> dict[str, Any]:
    """A self-contained JSON Schema for a tool's arguments.

    Resolves $ref/$defs, drops titles and collapses Optional (anyOf with null)
    to the non-null branch: some OpenAI-compatible servers reject the rest.
    """
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            target = defs[node["$ref"].split("/")[-1]]
            merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
            return walk(merged)
        branches = node.get("anyOf")
        if isinstance(branches, list):
            non_null = [b for b in branches if b != {"type": "null"}]
            if len(non_null) == 1 and len(non_null) < len(branches):
                rest = {k: v for k, v in node.items() if k != "anyOf"}
                return walk({**non_null[0], **rest})
        out = {}
        for key, value in node.items():
            if key == "title" or (key == "default" and value is None):
                continue
            # "properties" maps field names to schemas: keep names, walk values
            out[key] = (
                {k: walk(v) for k, v in value.items()} if key == "properties" else walk(value)
            )
        return out

    return walk(raw)


def _validation_message(tool: str, exc: ValidationError) -> str:
    lines = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err["loc"]) or "arguments"
        lines.append(f"- {loc}: {err['msg']}")
    return f"invalid arguments for {tool}:\n" + "\n".join(lines)


class ToolExecutor:
    def __init__(self, tools: Sequence[Tool] | None = None) -> None:
        self.tools: dict[str, Tool] = {t.name: t for t in (tools or default_tools())}

    def specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(name=t.name, description=t.description, input_schema=inline_schema(t.Args))
            for t in self.tools.values()
        ]

    def run(self, call: ToolCall, ctx: ToolContext) -> ToolResult:
        ctx.sink.emit(ToolStarted(call.id, call.name, dict(call.arguments)))
        started = time.monotonic()
        content, is_error, summary = self._execute(call, ctx)
        ctx.sink.emit(
            ToolFinished(
                call_id=call.id,
                name=call.name,
                is_error=is_error,
                duration_ms=int((time.monotonic() - started) * 1000),
                summary=summary,
                content=content,
            )
        )
        return ToolResult(call_id=call.id, content=content, is_error=is_error)

    def _execute(self, call: ToolCall, ctx: ToolContext) -> tuple[str, bool, str]:
        """Returns (content, is_error, one-line summary)."""
        tool = self.tools.get(call.name)
        if tool is None:
            msg = f"unknown tool '{call.name}'; available: {', '.join(self.tools)}"
            return msg, True, msg
        if "_invalid_json" in call.arguments:
            msg = f"arguments for {call.name} were not valid JSON; send a JSON object"
            return msg, True, msg
        try:
            args = tool.Args.model_validate(call.arguments)
        except ValidationError as exc:
            msg = _validation_message(call.name, exc)
            return msg, True, msg.splitlines()[1].lstrip("- ")
        try:
            result = tool.run(args, ctx)
        except ToolError as exc:
            msg = str(exc)
            return msg, True, msg.splitlines()[0]
        except Exception as exc:  # noqa: BLE001 - any tool bug must not kill the loop (AC-03-3)
            msg = f"internal error in {call.name}: {type(exc).__name__}: {exc}"
            return msg, True, msg
        return json.dumps(result, ensure_ascii=False), False, tool.summary(result)

    def run_parallel(self, calls: Sequence[ToolCall], ctx: ToolContext) -> list[ToolResult]:
        """Run one turn's calls concurrently; results keep the order of `calls`."""
        if len(calls) <= 1:
            return [self.run(c, ctx) for c in calls]
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
            return list(pool.map(lambda c: self.run(c, ctx), calls))
