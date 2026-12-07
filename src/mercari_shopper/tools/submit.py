"""submit_recommendations: validate the final picks and end the loop (design §9.4, ADR-004)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field  # argument model

from mercari_shopper.models import FinalAnswer, Recommendation
from mercari_shopper.tools.base import ToolContext, ToolError

MAX_REASON_CHARS = 50  # zh / ja
MAX_REASON_WORDS = 30  # en
TARGET = 3


class RecommendationArg(BaseModel):
    item_id: str = Field(description="Must come from this run's candidate pool.")
    reason: str = Field(
        description=(
            "In the user's language; zh/ja <= 50 characters, en <= 30 words. Cite at least one "
            "concrete fact (price, condition, rating). Mention relaxed or risk-flagged points."
        )
    )
    tags: list[str] = Field(min_length=2, max_length=3, description="2-3 short labels.")
    title_gloss: str = Field(description="The Japanese title explained in the user's language.")


class SubmitArgs(BaseModel):
    recommendations: list[RecommendationArg] = Field(
        max_length=TARGET, description="0-3 items that truly fit; never pad the list."
    )
    shortfall_note: str | None = Field(
        default=None,
        description=(
            "Required when fewer than 3: why, plus a concrete relaxation, e.g. "
            "'raising the budget to 25,000 JPY adds 4 items'."
        ),
    )


def _reason_problem(reason: str, lang: str) -> str | None:
    text = reason.strip()
    if not text:
        return "reason is empty"
    if lang == "en":
        words = len(text.split())
        if words > MAX_REASON_WORDS:
            return f"reason has {words} words; the limit is {MAX_REASON_WORDS}"
    elif len(text) > MAX_REASON_CHARS:
        return f"reason has {len(text)} characters; the limit is {MAX_REASON_CHARS}"
    return None


class SubmitRecommendationsTool:
    name = "submit_recommendations"
    description = (
        "Submit the final 0-3 recommendations and finish. Every item_id must come from the "
        "candidate pool and be qualified; no duplicates; 2-3 tags each; reasons within the "
        "length limit. With fewer than 3, shortfall_note is required. If rejected, fix every "
        "listed problem and submit again."
    )
    Args = SubmitArgs

    def run(self, args: SubmitArgs, ctx: ToolContext) -> dict[str, Any]:
        pool = ctx.state.pool
        problems: list[str] = []
        seen: set[str] = set()
        # 1. iterate over the recommendations and check for problems
        for n, rec in enumerate(args.recommendations, start=1):
            item_id = rec.item_id.strip()
            where = f"recommendation {n} ({item_id})"
            if item_id in seen:
                problems.append(f"{where}: duplicate item_id")
            seen.add(item_id)
            if item_id not in pool:
                problems.append(
                    f"{where}: item_id is not in the candidate pool; use ids from search_items"
                )
            elif not pool.quals[item_id].qualified:
                problems.append(f"{where}: item is not qualified (over budget or not on sale)")
            reason_problem = _reason_problem(rec.reason, ctx.output_lang)
            if reason_problem:
                problems.append(f"{where}: {reason_problem}")         
        if len(args.recommendations) < TARGET and not (args.shortfall_note or "").strip():
            problems.append(
                f"shortfall_note is required with fewer than {TARGET} recommendations: "
                "say why and suggest a concrete relaxation"
            )

        # 2. raise an error if there are problems
        if problems:
            raise ToolError("submission rejected:\n" + "\n".join(f"- {p}" for p in problems))

        # 3. create the final answer
        final = FinalAnswer(
            recommendations=[
                Recommendation(
                    item_id=r.item_id.strip(),
                    reason=r.reason.strip(),
                    tags=[t.strip() for t in r.tags],
                    title_gloss=r.title_gloss.strip(),
                )
                for r in args.recommendations
            ],
            shortfall_note=(args.shortfall_note or "").strip() or None,
        )
        with ctx.state.lock:
            ctx.state.final = final
        return {"accepted": True, "count": len(final.recommendations)}

    def summary(self, result: dict[str, Any]) -> str:
        return f"accepted {result['count']} recommendation(s)"
