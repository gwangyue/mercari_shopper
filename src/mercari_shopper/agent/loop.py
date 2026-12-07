"""The tool-use agent loop (design §10, FR-03, ADR-001).

The LLM decides which tool to call, how often and when to finish; calling
submit_recommendations successfully ends the loop. The code bounds it: the
last two turns force submit_recommendations, and degrade() is the final fallback.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence

from mercari_shopper.agent.prompts import load_prompt
from mercari_shopper.config import Settings
from mercari_shopper.events import LLMCalled
from mercari_shopper.llm.base import LLMClient, Message
from mercari_shopper.models import FinalAnswer, Recommendation, UserRequest
from mercari_shopper.ranking.base import PRIORITY_KEYS
from mercari_shopper.tools import ToolExecutor
from mercari_shopper.tools.base import NAME_MAX_CHARS, ToolContext, sanitize

SUBMIT_TOOL = "submit_recommendations"
FORCED_TURNS = 2  # the last N turns force submit_recommendations
MAX_TOKENS = 4096
NUDGE_SUBMIT = (
    "Do not answer in plain text. Continue with the tools, and finish by calling "
    f"{SUBMIT_TOOL} (with a shortfall_note if fewer than 3 items fit)."
)
LANGUAGE_NAMES = {
    "zh": "Simplified Chinese (简体中文)",
    "en": "English",
    "ja": "Japanese (日本語)",
}


def build_system_prompt(output_lang: str) -> str:
    system = load_prompt("system.md").replace("{output_lang}", LANGUAGE_NAMES[output_lang])
    return f"{system}\n\n{load_prompt('shopping_workflow.md')}"


def render_task(request: UserRequest, raw_input: str, settings: Settings, output_lang: str) -> str:
    """The first user message: the user's words plus the parsed request and limits."""
    parsed = {
        "product": request.product,
        "budget_min_jpy": request.budget_min,
        "budget_max_jpy": request.budget_max,
        "acceptable_condition_ids": request.condition_ids or "any",
        "other_constraints": request.other_constraints,
    }
    s = settings
    return (
        f"User request (their own words):\n{raw_input}\n\n"
        f"Parsed request:\n{json.dumps(parsed, ensure_ascii=False)}\n\n"
        f"Limits: {s.max_queries} search keywords in total, {s.max_details} item details, "
        f"{s.max_turns} turns.\n"
        f"Write reasons, tags, title glosses and notes in {LANGUAGE_NAMES[output_lang]}."
    )


def run_agent(
    request: UserRequest,
    raw_input: str,
    ctx: ToolContext,
    llm: LLMClient,
    executor: ToolExecutor,
    assumptions: Sequence[str] = (),
) -> FinalAnswer:
    """Run the loop until a valid submission or the turn limit; never loops forever.

    LLMError propagates (the CLI reports it); tool failures go back to the LLM.
    """
    # 1. build the system prompt and tools
    settings, state = ctx.settings, ctx.state
    system = build_system_prompt(ctx.output_lang)
    tools = executor.specs()
    messages = [Message("user", text=render_task(request, raw_input, settings, ctx.output_lang))]

    # 2. iterate over the turns
    for turn in range(settings.max_turns):
        # 2.1. determine the forced tool
        forced = SUBMIT_TOOL if turn >= settings.max_turns - FORCED_TURNS else None
        started = time.monotonic()
        resp = llm.chat(
            model=settings.llm_model,
            system=system,
            messages=messages,
            tools=tools,
            tool_choice=forced,
            max_tokens=MAX_TOKENS,
        )
        state.llm_calls += 1
        state.input_tokens += resp.input_tokens
        state.output_tokens += resp.output_tokens
        messages.append(Message("assistant", text=resp.text, tool_calls=list(resp.tool_calls)))
        
        # 2.2 emit the LLM called event: the LLM's response
        ctx.sink.emit(
            LLMCalled(
                turn=turn,
                model=settings.llm_model,
                stop_reason=resp.stop_reason,
                tool_names=[c.name for c in resp.tool_calls],
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                duration_ms=int((time.monotonic() - started) * 1000),
                forced_tool=forced,
                text=resp.text,
            )
        )
        # 2.3. if the LLM didn't call any tools, add a nudge to submit
        if not resp.tool_calls:
            messages.append(Message("user", text=NUDGE_SUBMIT))
            continue

        # 2.4. run the tools in parallel
        results = executor.run_parallel(resp.tool_calls, ctx)
        messages.append(Message("tool", tool_results=results))

        if state.final is not None:
            return state.final.model_copy(update={"assumptions": list(assumptions)})

    # 3. if the turn limit is reached, degrade the results
    return degrade(ctx).model_copy(update={"assumptions": list(assumptions)})


# --- fallback (AC-03-4) -------------------------------------------------------------

_DEGRADE_TEXT = {
    "zh": {
        "note": "已达到步数上限，以下是按规则（成色 > 价格 > 卖家评分）"
        "自动选出的候选，未经 AI 精选。",
        "empty": "已达到步数上限，且没有找到符合条件的商品。可以放宽预算或成色后再试。",
        "reason": "规则选出：¥{price:,}，{condition}",
        "rating": "，好评率 {rating:.0%}",
        "tags": ["规则选出", "待确认"],
    },
    "en": {
        "note": "Step limit reached: these were picked by rule (condition > price > seller "
        "rating), not by the AI's judgment.",
        "empty": "Step limit reached and no qualifying item was found. Try a higher budget or "
        "a lower condition.",
        "reason": "Rule pick: ¥{price:,}, {condition}",
        "rating": ", {rating:.0%} positive",
        "tags": ["rule pick", "unverified"],
    },
    "ja": {
        "note": "ステップ上限に達したため、ルール（状態 > 価格 > 評価）で自動選択した候補です。",
        "empty": "ステップ上限に達し、条件に合う商品が見つかりませんでした。"
        "予算や状態の条件を緩めてお試しください。",
        "reason": "ルール選択：¥{price:,}、{condition}",
        "rating": "、評価 {rating:.0%}",
        "tags": ["ルール選択", "要確認"],
    },
}


def degrade(ctx: ToolContext) -> FinalAnswer:
    """Pick up to 3 qualified items by the default priorities, without the LLM.

    Risk-flagged items are used only when there are not enough clean ones.
    """
    text = _DEGRADE_TEXT.get(ctx.output_lang, _DEGRADE_TEXT["en"])
    pool = ctx.state.pool
    with ctx.state.lock:
        items, quals = list(pool.items.values()), dict(pool.quals)
    scored = ctx.ranker.rank(items, quals, ctx.request, list(PRIORITY_KEYS))
    scored.sort(key=lambda s: bool(s.q.risk_flags))  # stable: keeps rank order within groups
    picks = scored[:3]

    recs = []
    for s in picks:
        reason = text["reason"].format(price=s.item.price, condition=s.item.condition or "?")
        if s.item.seller_rating is not None:
            reason += text["rating"].format(rating=s.item.seller_rating)
        recs.append(
            Recommendation(
                item_id=s.item.id,
                reason=reason,
                tags=list(text["tags"]),
                title_gloss=sanitize(s.item.name, NAME_MAX_CHARS) or s.item.id,
            )
        )
    return FinalAnswer(
        recommendations=recs,
        shortfall_note=text["note"] if recs else text["empty"],
        degraded=True,
    )
