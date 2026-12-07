"""Gate: classify the request, clarify if needed, and route (design §11, FR-01, FR-02, ADR-001).

A single forced `classify_query` call on the fast model returns a validated
UserRequest. non_shopping is answered here, so the agent (and its search tool)
is never created for it (AC-01-1).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from pydantic import ValidationError  # UserRequest validation failures

from mercari_shopper.agent.prompts import load_prompt
from mercari_shopper.config import Settings
from mercari_shopper.events import ClarifyAsked, EventSink, GateDone, LLMCalled, NullSink
from mercari_shopper.llm.base import LLMClient, Message, ToolResult, ToolSpec
from mercari_shopper.models import UserRequest
from mercari_shopper.tools import inline_schema

CLASSIFY_TOOL = "classify_query"
MAX_ATTEMPTS = 2  # one retry on invalid output (AC-01-3)
MAX_CLARIFY_ROUNDS = 2  # AC-02-1
MAX_TOKENS = 1024
NUDGE_CLASSIFY = f"Call the {CLASSIFY_TOOL} tool with your classification."

CLASSIFY_SPEC = ToolSpec(
    name=CLASSIFY_TOOL,
    description="Record the intent and shopping slots parsed from the user's message.",
    input_schema=inline_schema(UserRequest),
)

_TEXT = {
    "zh": {
        "reply": "我是 Mercari 购物助手，可以帮你在 Mercari Japan 上找二手商品并推荐最多 3 件。"
        "告诉我想买什么、预算和成色要求吧，例如：2 万日元以内、成色好的 Switch Pro 手柄。",
        "question": "你想买的具体是什么商品呢？",
        "no_product": "没有明确的商品，按你的原话直接搜索。",
    },
    "en": {
        "reply": "I'm a shopping assistant for Mercari Japan: I find second-hand items and "
        "recommend up to 3. Tell me what you want, your budget and condition, e.g. "
        "'a Switch Pro controller under 20,000 yen in good condition'.",
        "question": "What exactly would you like to buy?",
        "no_product": "No specific product was given; searching from your words as written.",
    },
    "ja": {
        "reply": "メルカリで中古品を探して最大 3 件おすすめするアシスタントです。"
        "欲しい物・予算・状態を教えてください（例：2 万円以内で状態の良い Switch Pro コン）。",
        "question": "具体的にどんな商品をお探しですか？",
        "no_product": "具体的な商品が指定されていないため、入力内容のまま検索します。",
    },
}


@dataclass
class GateResult:
    action: Literal["reply", "agent"]
    request: UserRequest
    output_lang: str
    query: str  # the user's words, including clarification answers
    reply: str | None = None
    assumptions: list[str] = field(default_factory=list)
    clarify_rounds: int = 0


def guess_language(text: str) -> str:
    """Script-based fallback when the classifier fails: kana -> ja, CJK -> zh, else en."""
    if any(0x3040 <= ord(ch) <= 0x30FF for ch in text):  # hiragana or katakana
        return "ja"
    if any(0x4E00 <= ord(ch) <= 0x9FFF for ch in text):  # CJK unified ideographs
        return "zh"
    return "en"


def _needs_clarification(req: UserRequest) -> bool:
    return req.intent == "unclear" or (req.intent == "shopping" and not (req.product or "").strip())


def _validation_text(exc: ValidationError) -> str:
    lines = [f"- {'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()]
    return "invalid classification, fix and call again:\n" + "\n".join(lines)


def classify(
    text: str, llm: LLMClient, settings: Settings, sink: EventSink | None = None
) -> UserRequest:
    """One forced classify_query call, retried once with the validation errors (AC-01-3).

    Each attempt is traced as LLMCalled(stage="gate"), so its latency and tokens count.
    """
    sink = sink or NullSink()
    system = load_prompt("gate.md")
    messages = [Message("user", text=f"User message:\n{text}")]
    for attempt in range(MAX_ATTEMPTS):
        started = time.monotonic()
        resp = llm.chat(
            model=settings.llm_fast_model,
            system=system,
            messages=messages,
            tools=[CLASSIFY_SPEC],
            tool_choice=CLASSIFY_TOOL,
            max_tokens=MAX_TOKENS,
        )
        sink.emit(
            LLMCalled(
                turn=attempt,
                model=settings.llm_fast_model,
                stop_reason=resp.stop_reason,
                tool_names=[c.name for c in resp.tool_calls],
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
                duration_ms=int((time.monotonic() - started) * 1000),
                forced_tool=CLASSIFY_TOOL,
                text=resp.text,
                stage="gate",
            )
        )
        call = next((c for c in resp.tool_calls if c.name == CLASSIFY_TOOL), None)
        if call is None:
            messages += [Message("assistant", text=resp.text), Message("user", text=NUDGE_CLASSIFY)]
            continue
        try:
            return UserRequest.model_validate(call.arguments)
        except ValidationError as exc:
            messages += [
                Message("assistant", text=resp.text, tool_calls=[call]),
                Message("tool", tool_results=[ToolResult(call.id, _validation_text(exc), True)]),
            ]
    return UserRequest(
        intent="unclear", input_language=guess_language(text), missing_slots=["product"]
    )


def run_gate(
    raw_input: str,
    llm: LLMClient,
    settings: Settings,
    *,
    interactive: bool,
    ask: Callable[[str], str] | None = None,
    lang: str | None = None,
    sink: EventSink | None = None,
) -> GateResult:
    """Classify, clarify (interactive only, at most 2 rounds) and route.

    `ask` shows a question to the user and returns the answer; an empty answer
    stops clarifying. `lang` (--lang) overrides the detected language (FR-12).
    """
    sink = sink or NullSink()
    started = time.monotonic()

    # 1. Classify the user's input
    query = raw_input.strip()
    req = classify(query, llm, settings, sink)
    rounds = 0
    while (
        interactive
        and ask is not None
        and rounds < MAX_CLARIFY_ROUNDS
        and _needs_clarification(req)
    ):
        rounds += 1
        text = _TEXT[lang or req.input_language]
        question = (req.clarifying_question or "").strip() or text["question"]
        sink.emit(ClarifyAsked(round=rounds, question=question))
        answer = (ask(question) or "").strip()
        if not answer:
            break
        query = f"{query}\n\nQ: {question}\nA: {answer}"
        req = classify(query, llm, settings, sink)

    output_lang = lang or req.input_language
    text = _TEXT[output_lang]
    if req.intent == "non_shopping":
        # 2. Reply to the user if the intent is non_shopping
        result = GateResult(
            action="reply",
            request=req,
            output_lang=output_lang,
            query=query,
            reply=(req.reply or "").strip() or text["reply"],
            clarify_rounds=rounds,
        )
    else:
        # 3. Route to the agent if the intent is shopping
        assumptions = [a for a in req.assumptions if a.strip()]
        if _needs_clarification(req):
            assumptions.append(text["no_product"])
        result = GateResult(
            action="agent",
            request=req,
            output_lang=output_lang,
            query=query,
            assumptions=assumptions,
            clarify_rounds=rounds,
        )

    # 4. Emit the gate done event
    sink.emit(
        GateDone(
            intent=req.intent,
            action=result.action,
            product=req.product,
            output_lang=output_lang,
            assumptions=list(result.assumptions),
            clarify_rounds=rounds,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
    )
    return result
