"""RuleJudge: cheap rule-based verdict on the accumulated pool (design §6, ADR-006).

Semantic problems (e.g. too many accessories) are left to the LLM, which
reads the titles itself; a future LLMJudge can take them over.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from typing import TYPE_CHECKING

from mercari_shopper.models import UserRequest
from mercari_shopper.ranking.base import Verdict

if TYPE_CHECKING:  # annotations only: agent.state imports ranking.qualify
    from mercari_shopper.agent.state import CandidatePool, QueryStats

NEAR_BUDGET_RATIO = 0.8  # "near the limit" = at least 80% of budget_max


class RuleJudge:
    def __init__(self, min_qualified: int) -> None:
        self.min_qualified = min_qualified

    def judge(
        self, pool: CandidatePool, last: Sequence[QueryStats], request: UserRequest
    ) -> Verdict:
        qualified = pool.qualified()
        issues: list[str] = []

        if len(qualified) < self.min_qualified:
            issues.append(
                f"only {len(qualified)} qualified items in the pool (want >= {self.min_qualified})"
            )

        for s in last:
            if s.error:
                issues.append(f"'{s.keyword}' failed: {s.error}")
            elif s.found == 0 or s.returned == 0:
                issues.append(f"'{s.keyword}' found nothing: too narrow, try a broader term")
            elif s.new_unique_count == 0:
                issues.append(
                    f"'{s.keyword}' added 0 new items: it overlaps earlier keywords, "
                    "try a different name or sub-type"
                )

        prices = sorted(i.price for i in qualified)
        price_range = (
            {"min": prices[0], "median": int(statistics.median(prices)), "max": prices[-1]}
            if prices
            else None
        )

        budget = request.budget_max
        if budget and prices and prices[0] >= NEAR_BUDGET_RATIO * budget:
            issues.append(
                f"all qualified items cost >= {int(NEAR_BUDGET_RATIO * 100)}% of the budget "
                f"({budget} JPY); the budget may be tight"
            )
        if budget and len(pool):
            over = sum(1 for i in pool.items.values() if i.price > budget)
            if over * 2 > len(pool):  # more than half of the items exceed the budget
                issues.append(f"{over} of {len(pool)} items exceed the budget ({budget} JPY)")

        return Verdict(
            verdict="ok" if len(qualified) >= self.min_qualified else "insufficient",
            qualified=len(qualified),
            issues=issues,
            price_range=price_range,
        )
