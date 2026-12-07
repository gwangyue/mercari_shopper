"""search_items: 1-3 Japanese sub-queries per call, judged on the accumulated pool (design §9.1)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator  # argument model

from mercari_shopper.agent.state import QueryStats
from mercari_shopper.sources.base import SearchQuery, SourceError
from mercari_shopper.tools.base import ToolContext, ToolError, item_view

CONDITION_HELP = (
    "1=新品、未使用 2=未使用に近い 3=目立った傷や汚れなし 4=やや傷や汚れあり "
    "5=傷や汚れあり 6=全体的に状態が悪い. Omit for any condition."
)


class SearchArgs(BaseModel):
    keywords: list[str] = Field(
        min_length=1,
        max_length=3,
        description=(
            "1-3 JAPANESE sub-queries covering different names or sub-types "
            "(brand, colloquial Japanese name, model number). Not synonyms of each other."
        ),
    )
    price_min: int | None = Field(default=None, ge=0, description="Minimum price in JPY.")
    price_max: int | None = Field(default=None, ge=0, description="Maximum price in JPY.")
    condition_ids: list[Annotated[int, Field(ge=1, le=6)]] | None = Field(
        default=None, description=CONDITION_HELP
    )
    sort: Literal["relevance", "price_asc", "newest"] = "relevance"
    rationale: str = Field(description="One sentence: why these keywords (shown to the user).")

    @field_validator("keywords")
    @classmethod
    def _clean_keywords(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for kw in (k.strip() for k in value):
            if kw and kw not in cleaned:
                cleaned.append(kw)
        if not cleaned:
            raise ValueError("keywords must contain at least one non-blank keyword")
        return cleaned

    @model_validator(mode="after")
    def _price_order(self) -> SearchArgs:
        if (
            self.price_min is not None
            and self.price_max is not None
            and self.price_min > self.price_max
        ):
            raise ValueError("price_min must not exceed price_max")
        return self


def _stats_view(s: QueryStats) -> dict[str, Any]:
    view: dict[str, Any] = {
        "keyword": s.keyword,
        "found": s.found,
        "returned": s.returned,
        "new_unique_count": s.new_unique_count,
        "overlap_ratio": round(s.overlap_ratio, 2),
    }
    if s.error:
        view["error"] = s.error
    return view


class SearchItemsTool:
    name = "search_items"
    description = (
        "Search Mercari Japan (on-sale items only). Pass 1-3 JAPANESE keywords that cover "
        "different names or sub-types; put budget and condition in the filter fields, not in "
        "the keywords. Results join a deduplicated candidate pool that persists across calls. "
        "Returns per-keyword stats (new_unique_count, overlap_ratio), the items new to the "
        "pool, and a judge verdict on the whole pool with issues to fix by re-searching. "
        "Every keyword uses one unit of a limited search budget (queries_left)."
    )
    Args = SearchArgs

    def run(self, args: SearchArgs, ctx: ToolContext) -> dict[str, Any]:
        # 1. Get the current search state and the maximum number of queries allowed
        state, limit = ctx.state, ctx.settings.max_queries
        with state.lock:
            left = limit - state.queries_used
            if left <= 0:
                raise ToolError(
                    f"search budget used up ({state.queries_used}/{limit}); "
                    "rank and choose from the current pool"
                )
            if len(args.keywords) > left:
                raise ToolError(
                    f"only {left} search{'es' if left > 1 else ''} left "
                    f"({state.queries_used}/{limit} used); send at most {left} keyword(s)"
                )
            state.queries_used += len(args.keywords)  # failed requests still use budget

        # 2. Iterate through each keyword and perform a search
        stats: list[QueryStats] = []
        new_ids: list[str] = []
        for keyword in args.keywords:  # sequential: the source rate-limits anyway
            query = SearchQuery(
                keyword=keyword,
                price_min=args.price_min,
                price_max=args.price_max,
                condition_ids=tuple(args.condition_ids or ()),
                sort=args.sort,
            )
            try:
                page = ctx.source.search(query)
            except SourceError as exc:
                stats.append(QueryStats(keyword=keyword, error=str(exc)))
                continue
            with state.lock:
                added = state.pool.add(page.items[: ctx.settings.max_results_per_query])
            stats.append(QueryStats.from_add(keyword, page.total_found, added))
            new_ids += added.new_ids

        if all(s.error for s in stats):
            details = "; ".join(f"'{s.keyword}': {s.error}" for s in stats)
            raise ToolError(f"all searches failed ({details})")

        pool = state.pool
        # Under the lock: a parallel search_items call may be adding to the pool, and the
        # judge iterates it ("dictionary changed size during iteration").
        with state.lock:
            verdict = ctx.judge.judge(pool, stats, ctx.request)
            return {
                "per_query": [_stats_view(s) for s in stats],
                "pool_size": len(pool),
                "queries_left": limit - state.queries_used,
                "judge": verdict.model_dump(),
                "items": [item_view(pool.get(i), pool.quals[i]) for i in new_ids],
            }

    def summary(self, result: dict[str, Any]) -> str:
        new = sum(q["new_unique_count"] for q in result["per_query"])
        judge = result["judge"]
        pool = result["pool_size"]
        return f"+{new} new, pool {pool}, qualified {judge['qualified']} ({judge['verdict']})"
