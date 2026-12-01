"""Ranker and ResultJudge plugin interfaces (design §6, ADR-004, ADR-006)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, Field  # Verdict model, dumped into tool results

from mercari_shopper.models import Item, Qualification, ScoredItem, UserRequest

if TYPE_CHECKING:  # annotations only: agent.state imports ranking.qualify
    from mercari_shopper.agent.state import CandidatePool, QueryStats

PRIORITY_KEYS = ("condition", "price", "seller_rating")


class Verdict(BaseModel):
    """Is the accumulated pool good enough? Returned to the LLM after each search."""

    verdict: Literal["ok", "insufficient"]
    qualified: int
    issues: list[str] = Field(default_factory=list)
    price_range: dict[str, int] | None = None  # min / median / max of qualified items


class Ranker(Protocol):
    def rank(
        self,
        items: Sequence[Item],
        quals: Mapping[str, Qualification],
        request: UserRequest,
        priorities: Sequence[str],
        *,
        include_unqualified: bool = False,
    ) -> list[ScoredItem]: ...


class ResultJudge(Protocol):
    def judge(
        self, pool: CandidatePool, last: Sequence[QueryStats], request: UserRequest
    ) -> Verdict: ...
