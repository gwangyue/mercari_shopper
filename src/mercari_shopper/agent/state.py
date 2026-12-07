"""Per-run state: the accumulated candidate pool and usage counters (design §5)."""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field

from mercari_shopper.models import FinalAnswer, Item, Qualification, UserRequest
from mercari_shopper.ranking.qualify import qualify


@dataclass(frozen=True)
class AddStats:
    """What one batch (one sub-query's results) contributed to the pool."""

    returned: int
    new_unique_count: int
    overlap_ratio: float  # share of returned items already in the pool (0 if none returned)
    new_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class QueryStats:
    """Per sub-query statistics shown to the LLM and the judge (AC-04-1)."""

    keyword: str      # eg "Nintendo Switch"
    found: int = 0    # number of matches on the site . total_count
    returned: int = 0 # number of items returned by the search, page_count
    new_unique_count: int = 0  # number of new items added to the pool, deduped_count
    overlap_ratio: float = 0.0 # deduped ration
    error: str | None = None   # set when this sub-query failed

    @classmethod
    def from_add(cls, keyword: str, found: int, add: AddStats) -> QueryStats:
        return cls(
            keyword=keyword,
            found=found,
            returned=add.returned,
            new_unique_count=add.new_unique_count,
            overlap_ratio=add.overlap_ratio,
        )


class CandidatePool:
    """All search results of a run, deduplicated by id and never dropped.

    Qualification always uses the user's original request, so items found
    after the LLM relaxed its search terms are marked `relaxed`, not hidden.
    """

    def __init__(self, request: UserRequest, risk_words: Iterable[str]) -> None:
        self.request = request
        self.risk_words = tuple(risk_words)
        self.items: dict[str, Item] = {}
        self.quals: dict[str, Qualification] = {}

    def __len__(self) -> int:
        return len(self.items)

    def __contains__(self, item_id: object) -> bool:
        return item_id in self.items

    def get(self, item_id: str) -> Item:
        return self.items[item_id]

    def _store(self, item: Item) -> None:
        self.items[item.id] = item
        self.quals[item.id] = qualify(item, self.request, self.risk_words)

    def add(self, items: Iterable[Item]) -> AddStats:
        batch = list(items)
        new_ids: list[str] = []
        for item in batch:
            if item.id in self.items:
                continue  # keep the first copy: it may already carry details
            self._store(item)
            new_ids.append(item.id)
        returned = len(batch)
        overlap = (returned - len(new_ids)) / returned if returned else 0.0
        return AddStats(
            returned=returned,
            new_unique_count=len(new_ids),
            overlap_ratio=max(overlap, 0.0),
            new_ids=new_ids,
        )

    def update_detail(self, detailed: Item) -> Item:
        """Replace an item with its detailed version and re-qualify it.

        Fields the detail lacks (None) keep their search values.
        """
        if detailed.id not in self.items:
            raise KeyError(f"item {detailed.id} is not in the candidate pool")
        old = self.items[detailed.id]
        keep = {
            name: getattr(old, name)
            for name in Item.model_fields
            if getattr(detailed, name) is None and getattr(old, name) is not None
        }
        merged = detailed.model_copy(update=keep) if keep else detailed
        self._store(merged)
        return merged

    def qualified(self) -> list[Item]:
        return [item for item_id, item in self.items.items() if self.quals[item_id].qualified]


@dataclass
class RunState:
    pool: CandidatePool
    queries_used: int = 0
    details_used: int = 0
    detailed: set[str] = field(default_factory=set)  # ids whose details were fetched
    # ids whose detail request is in flight; a parallel call for the same id waits on
    # the event instead of spending budget on a second request (P8 L2)
    fetching: dict[str, threading.Event] = field(default_factory=dict)
    final: FinalAnswer | None = None
    # LLM usage of the agent loop (NFR-06)
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # Tools in one turn may run in parallel (run_parallel): budget counters and
    # pool updates are done while holding this lock.
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
