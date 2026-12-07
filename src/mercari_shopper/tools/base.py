"""Tool protocol, per-run context and untrusted-text handling (design §9, §12, ADR-003)."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol

from pydantic import BaseModel  # tool argument models: validation and JSON Schema

from mercari_shopper.agent.state import RunState
from mercari_shopper.config import Settings
from mercari_shopper.events import EventSink
from mercari_shopper.models import Item, Qualification, UserRequest
from mercari_shopper.ranking.base import Ranker, ResultJudge
from mercari_shopper.sources.base import SearchSource

NAME_MAX_CHARS = 120  # item titles shown to the LLM
ELLIPSIS = "…"
# ASCII angle brackets become full-width so seller text cannot fake delimiters
# such as </tool_result> (ADR-003 layer 2).
_BRACKETS = str.maketrans({"<": "＜", ">": "＞"})


class ToolError(Exception):
    """A business-rule failure; returned to the LLM as is_error with this message."""


@dataclass
class ToolContext:
    """Everything a tool may use during one run."""

    settings: Settings
    source: SearchSource
    ranker: Ranker
    judge: ResultJudge
    request: UserRequest
    state: RunState
    sink: EventSink   # record the events for the trace
    output_lang: str  # zh | en | ja: language of reasons (FR-12)


class Tool(Protocol):
    name: ClassVar[str]
    description: ClassVar[str]
    Args: ClassVar[type[BaseModel]]

    def run(self, args: Any, ctx: ToolContext) -> dict[str, Any]: ...

    def summary(self, result: dict[str, Any]) -> str: ...


def sanitize(text: str | None, max_chars: int) -> str | None:
    """Make seller-written text safe to hand to the LLM as data.

    Tabs become spaces; other control/format/invisible characters (Unicode
    category C*, e.g. NUL, ESC, zero-width and bidi overrides) are dropped,
    newlines kept; `<` `>` become full-width; the result is at most
    `max_chars` characters, ending in "…" when cut.
    """
    if text is None:
        return None
    text = text.replace("\t", " ")
    text = "".join(ch for ch in text if ch == "\n" or not unicodedata.category(ch).startswith("C"))
    text = text.translate(_BRACKETS)
    if len(text) > max_chars:
        text = text[: max_chars - 1] + ELLIPSIS
    return text


def rating_view(item: Item) -> float | None:
    return None if item.seller_rating is None else round(item.seller_rating, 3)


def item_view(item: Item, q: Qualification) -> dict[str, Any]:
    """The whitelisted, compact view of a pool item that the LLM sees."""
    return {
        "id": item.id,
        "name": sanitize(item.name, NAME_MAX_CHARS),
        "price": item.price,
        "condition": item.condition,
        "qualified": q.qualified,
        "relaxed": list(q.relaxed),
        "risk_flags": list(q.risk_flags),
        "shop": item.is_shop,
    }
