"""WeightedRanker: exact scoring by LLM-chosen priorities (design §6, ADR-004)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from mercari_shopper.models import Item, Qualification, ScoredItem, UserRequest
from mercari_shopper.ranking.base import PRIORITY_KEYS

WEIGHTS = (0.5, 0.3, 0.2)  # by position in the priority order
RELAXED_PENALTY = 0.15  # per relaxed constraint
RISK_PENALTY = 0.3  # any risk flag
NEUTRAL = 0.5  # score for an unknown condition or seller rating
WORST_CONDITION = 6


def normalise_priorities(priorities: Sequence[str]) -> list[str]:
    """Validate a (possibly partial) priority order; missing keys follow in default order."""
    unknown = [p for p in priorities if p not in PRIORITY_KEYS]
    if unknown:
        raise ValueError(f"unknown priorities {unknown}; use {list(PRIORITY_KEYS)}")
    if len(set(priorities)) != len(priorities):
        raise ValueError(f"duplicate priorities in {list(priorities)}")
    return list(priorities) + [k for k in PRIORITY_KEYS if k not in priorities]


class WeightedRanker:
    """Weights 0.5 / 0.3 / 0.2 in priority order; every component is in 0..1.

    - price: min-max among the ranked candidates, cheaper is better;
    - condition: id 1 (new) -> 1.0 ... id 6 -> 0.0;
    - seller_rating: the positive-rating ratio; unknown -> neutral 0.5.
    Penalties: 0.15 per relaxed constraint, 0.3 if risk-flagged.
    """

    def rank(
        self,
        items: Sequence[Item],
        quals: Mapping[str, Qualification],
        request: UserRequest,
        priorities: Sequence[str],
        *,
        include_unqualified: bool = False,
    ) -> list[ScoredItem]:
        order = normalise_priorities(priorities)
        weights = dict(zip(order, WEIGHTS, strict=True))
        candidates = [i for i in items if include_unqualified or quals[i.id].qualified]
        if not candidates:
            return []

        low = min(i.price for i in candidates)
        high = max(i.price for i in candidates)

        def components(item: Item) -> dict[str, float]:
            price = (high - item.price) / (high - low) if high > low else 1.0
            condition = (
                (WORST_CONDITION - item.condition_id) / (WORST_CONDITION - 1)
                if item.condition_id is not None
                else NEUTRAL
            )
            rating = item.seller_rating if item.seller_rating is not None else NEUTRAL
            return {"condition": condition, "price": price, "seller_rating": rating}

        scored = []
        for item in candidates:
            q = quals[item.id]
            raw = components(item)
            breakdown = {k: round(weights[k] * raw[k], 4) for k in PRIORITY_KEYS}
            penalty = RELAXED_PENALTY * len(q.relaxed) + (RISK_PENALTY if q.risk_flags else 0)
            breakdown["penalty"] = -round(penalty, 4) if penalty else 0
            scored.append(
                ScoredItem(
                    item=item, q=q, score=round(sum(breakdown.values()), 4), breakdown=breakdown
                )
            )
        scored.sort(key=lambda s: (-s.score, s.item.price, s.item.id))
        return scored
