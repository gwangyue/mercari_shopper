"""SearchSource plugin interface (design §6) and its value types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from mercari_shopper.models import CONDITION_NAMES, Item

SORTS = ("relevance", "price_asc", "newest")


class SourceError(Exception):
    """A data-source request failed; the message is readable by humans and the LLM."""


class DetailUnavailable(SourceError):
    """The source cannot provide details for this item (Shops item, or removed)."""


@dataclass(frozen=True)
class SearchQuery:
    keyword: str
    price_min: int | None = None
    price_max: int | None = None
    condition_ids: tuple[int, ...] = ()  # empty = any condition
    sort: str = "relevance"

    def __post_init__(self) -> None:
        if self.sort not in SORTS:
            raise ValueError(f"sort must be one of {SORTS}, got {self.sort!r}")
        bad = [c for c in self.condition_ids if c not in CONDITION_NAMES]
        if bad:
            raise ValueError(f"condition_ids must be within 1-6, got {bad}")


@dataclass(frozen=True)
class SearchPage:
    items: list[Item] = field(default_factory=list)
    total_found: int = 0  # matches on the site, not just this page


class SearchSource(Protocol):
    name: str

    def search(self, q: SearchQuery) -> SearchPage: ...

    def get_detail(self, item_id: str) -> Item: ...
