"""rank_candidates: exact scoring of the pool by LLM-chosen priorities (design §9.2, ADR-004)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator  # argument model

from mercari_shopper.ranking.weighted import normalise_priorities
from mercari_shopper.tools.base import ToolContext, ToolError, item_view, rating_view

Priority = Literal["condition", "price", "seller_rating"]


class RankArgs(BaseModel):
    priorities: list[Priority] = Field(
        min_length=1,
        max_length=3,
        description=(
            "Most important first, chosen from the user's needs, e.g. "
            '["condition", "price", "seller_rating"]. Missing keys follow in that default order.'
        ),
    )
    top_n: int = Field(default=10, ge=1, le=10, description="How many to return (max 10).")
    include_unqualified: bool = Field(
        default=False, description="Also rank items that are over budget or not on sale."
    )

    @field_validator("priorities")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("priorities must not repeat a key")
        return value


class RankCandidatesTool:
    name = "rank_candidates"
    description = (
        "Score and sort the whole candidate pool by your priority order (weights 0.5/0.3/0.2). "
        "Qualified items only by default; relaxed and risk-flagged items are penalised. "
        "Returns the top items with score and per-component breakdown. No network access: "
        "call it again after get_item_details adds seller ratings."
    )
    Args = RankArgs

    def run(self, args: RankArgs, ctx: ToolContext) -> dict[str, Any]:
        pool = ctx.state.pool
        if not len(pool):
            raise ToolError("the candidate pool is empty; call search_items first")
        with ctx.state.lock:
            items = list(pool.items.values())
            quals = dict(pool.quals)
        scored = ctx.ranker.rank(
            items,
            quals,
            ctx.request,
            args.priorities,
            include_unqualified=args.include_unqualified,
        )
        top_n = min(args.top_n, ctx.settings.rank_top_n)
        ranked = [
            {
                "rank": n,
                **item_view(s.item, s.q),
                "seller_rating": rating_view(s.item),
                "score": s.score,
                "breakdown": s.breakdown,
            }
            for n, s in enumerate(scored[:top_n], start=1)
        ]
        result: dict[str, Any] = {
            "priorities": normalise_priorities(args.priorities),
            "pool_size": len(pool),
            "qualified_count": sum(1 for q in quals.values() if q.qualified),
            "ranked": ranked,
        }
        if not ranked:
            result["note"] = (
                "no qualified items; search again with other keywords, or pass "
                "include_unqualified=true to inspect near-misses"
            )
        return result

    def summary(self, result: dict[str, Any]) -> str:
        top = result["ranked"][0]["id"] if result["ranked"] else "none"
        return f"ranked {len(result['ranked'])} by {'>'.join(result['priorities'])}, top {top}"
