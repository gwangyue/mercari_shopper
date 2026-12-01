"""T7: Gate classification, routing and clarification (AC-01-1..3, AC-02-1/2, FR-12, AC-05-1)."""

from __future__ import annotations

import pytest
from factories import make_settings
from fakes import RecordingSink, ScriptedLLM, reply, tool_call

from mercari_shopper.agent.gate import CLASSIFY_TOOL, guess_language, run_gate
from mercari_shopper.events import ClarifyAsked, GateDone
from mercari_shopper.llm.base import LLMError

SETTINGS = make_settings(llm_model="main-model", llm_fast_model="fast-model")


def classify(**fields):
    fields.setdefault("input_language", "zh")
    return reply(tool_call(CLASSIFY_TOOL, **fields))


SHOPPING = dict(
    intent="shopping",
    product="Switch Pro 手柄",
    budget_max=20000,
    condition_ids=[1, 2, 3],
)
NEEDS_PRODUCT = dict(
    intent="shopping",
    product=None,
    missing_slots=["product"],
    clarifying_question="想买什么类型的礼物呢？",
    other_constraints=["给女朋友的生日礼物"],
)


def gate(llm, text="想买二手的 Switch Pro 手柄，2 万日元以内，成色好一点", **kw):
    kw.setdefault("interactive", False)
    kw.setdefault("sink", RecordingSink())
    return run_gate(text, llm, SETTINGS, **kw)


# --- classification call -----------------------------------------------------------


def test_shopping_goes_to_agent_with_parsed_slots():
    llm = ScriptedLLM([classify(**SHOPPING)])
    result = gate(llm)
    assert result.action == "agent"
    assert result.request.budget_max == 20000
    assert result.request.condition_ids == [1, 2, 3]  # "成色好一点" (AC-05-1 slot part)
    assert result.output_lang == "zh"
    call = llm.calls[0]
    assert call.model == "fast-model"
    assert call.tool_choice == CLASSIFY_TOOL
    assert [t.name for t in call.tools] == [CLASSIFY_TOOL]
    schema = call.tools[0].input_schema
    assert "$ref" not in str(schema) and "intent" in schema["properties"]
    assert "想买二手的 Switch Pro 手柄" in call.messages[0].text


def test_condition_ids_range_is_validated_by_code():
    llm = ScriptedLLM([classify(**{**SHOPPING, "condition_ids": [0, 9]}), classify(**SHOPPING)])
    result = gate(llm)
    assert len(llm.calls) == 2  # rejected, retried
    retry = llm.calls[1].messages
    assert retry[-1].role == "tool" and retry[-1].tool_results[0].is_error
    assert "condition_ids" in retry[-1].tool_results[0].content
    assert result.request.condition_ids == [1, 2, 3]


# --- AC-01-1 --------------------------------------------------------------------------


def test_non_shopping_replies_without_agent():
    llm = ScriptedLLM([classify(intent="non_shopping", reply="我只能帮你在 Mercari 上找商品哦。")])
    sink = RecordingSink()
    result = gate(llm, "今天天气怎么样", sink=sink)
    assert result.action == "reply"
    assert result.reply == "我只能帮你在 Mercari 上找商品哦。"
    [done] = sink.of(GateDone)
    assert done.intent == "non_shopping" and done.action == "reply"


def test_non_shopping_without_reply_gets_default_in_user_language():
    result = gate(ScriptedLLM([classify(intent="non_shopping", input_language="en")]), "weather?")
    assert result.action == "reply" and "Mercari" in result.reply


# --- AC-01-2 / AC-02-1 -------------------------------------------------------------------


def test_missing_product_triggers_clarification_interactive():
    asked = []

    def ask(question):
        asked.append(question)
        return "她喜欢拍照，想要一台复古相机"

    llm = ScriptedLLM([classify(**NEEDS_PRODUCT), classify(intent="shopping", product="复古相机")])
    sink = RecordingSink()
    result = gate(llm, "给女朋友买个生日礼物", interactive=True, ask=ask, sink=sink)
    assert asked == ["想买什么类型的礼物呢？"]
    assert result.action == "agent" and result.request.product == "复古相机"
    assert result.clarify_rounds == 1
    second = llm.calls[1].messages[0].text
    assert "给女朋友买个生日礼物" in second and "复古相机" in second
    assert "想买什么类型的礼物呢？" in second
    assert [e.round for e in sink.of(ClarifyAsked)] == [1]


def test_at_most_two_clarification_rounds_then_continue():
    asked = []
    llm = ScriptedLLM([classify(**NEEDS_PRODUCT)] * 3)
    result = gate(llm, "买点东西", interactive=True, ask=lambda q: asked.append(q) or "随便吧")
    assert len(asked) == 2 and len(llm.calls) == 3
    assert result.action == "agent" and result.clarify_rounds == 2
    assert result.assumptions  # says it went ahead without a product


@pytest.mark.parametrize("placeholder", ["null", "None", "", "  "])
def test_placeholder_product_string_counts_as_missing(placeholder):
    # Observed live (T7, Gemini): product came back as the string "null".
    asked = []
    llm = ScriptedLLM([classify(**{**NEEDS_PRODUCT, "product": placeholder}), classify(**SHOPPING)])
    result = gate(
        llm, "给女朋友买个生日礼物", interactive=True, ask=lambda q: asked.append(q) or "相机"
    )
    assert asked == ["想买什么类型的礼物呢？"] and result.request.product == "Switch Pro 手柄"


def test_unclear_intent_also_clarifies():
    llm = ScriptedLLM(
        [
            classify(intent="unclear", clarifying_question="你是想买东西吗？"),
            classify(**SHOPPING),
        ]
    )
    result = gate(llm, "Switch", interactive=True, ask=lambda q: "想买 Pro 手柄")
    assert result.action == "agent" and result.clarify_rounds == 1


def test_empty_answer_stops_clarifying():
    llm = ScriptedLLM([classify(**NEEDS_PRODUCT)])
    result = gate(llm, "买礼物", interactive=True, ask=lambda q: "  ")
    assert result.clarify_rounds == 1 and len(llm.calls) == 1
    assert result.action == "agent" and result.assumptions


def test_clarification_can_turn_into_non_shopping():
    llm = ScriptedLLM(
        [classify(intent="unclear", clarifying_question="?"), classify(intent="non_shopping")]
    )
    assert gate(llm, "hmm", interactive=True, ask=lambda q: "算了，聊天吧").action == "reply"


def test_missing_budget_does_not_clarify():
    asked = []
    llm = ScriptedLLM([classify(intent="shopping", product="Switch Pro 手柄")])
    result = gate(llm, interactive=True, ask=asked.append)
    assert asked == [] and result.action == "agent"


# --- AC-02-2 -------------------------------------------------------------------------------


def test_non_interactive_never_asks_and_records_assumptions():
    def ask(_):
        raise AssertionError("must not ask in non-interactive mode")

    llm = ScriptedLLM([classify(**NEEDS_PRODUCT, assumptions=["假设预算 1 万日元以内"])])
    result = gate(llm, "给女朋友买个生日礼物", interactive=False, ask=ask)
    assert result.action == "agent" and result.clarify_rounds == 0
    assert "假设预算 1 万日元以内" in result.assumptions
    assert len(result.assumptions) >= 2  # plus: went ahead without a product


def test_non_interactive_keeps_model_assumptions_even_when_complete():
    llm = ScriptedLLM([classify(**SHOPPING, assumptions=["二手即可"])])
    assert gate(llm).assumptions == ["二手即可"]


# --- AC-01-3 ---------------------------------------------------------------------------------


def test_invalid_twice_becomes_unclear():
    bad = reply(tool_call(CLASSIFY_TOOL, intent="buy", input_language="zh"))
    llm = ScriptedLLM([bad, bad])
    result = gate(llm, "給我買個東西")
    assert len(llm.calls) == 2
    assert result.request.intent == "unclear"
    assert result.action == "agent" and result.assumptions  # non-interactive: goes on


def test_no_tool_call_counts_as_invalid():
    llm = ScriptedLLM([reply(text="I think it's shopping"), classify(**SHOPPING)])
    result = gate(llm)
    assert len(llm.calls) == 2 and result.request.product == "Switch Pro 手柄"
    nudge = llm.calls[1].messages[-1]
    assert nudge.role == "user" and CLASSIFY_TOOL in nudge.text


def test_budget_order_is_validated():
    llm = ScriptedLLM([classify(**{**SHOPPING, "budget_min": 30000}), classify(**SHOPPING)])
    assert gate(llm).request.budget_min is None


def test_llm_error_propagates():
    with pytest.raises(LLMError):
        gate(ScriptedLLM([LLMError("Gemini API timed out")]))


# --- FR-12 -------------------------------------------------------------------------------------


def test_lang_flag_overrides_detected_language():
    llm = ScriptedLLM([classify(**{**SHOPPING, "input_language": "en"})])
    assert gate(llm, "vintage Seiko watch under 30000 yen", lang="zh").output_lang == "zh"
    llm = ScriptedLLM([classify(**{**SHOPPING, "input_language": "en"})])
    assert gate(llm, "vintage Seiko watch under 30000 yen").output_lang == "en"


@pytest.mark.parametrize(
    ("text", "lang"),
    [
        ("子供用の自転車 16インチ", "ja"),
        ("想买二手手柄", "zh"),
        ("vintage Seiko watch", "en"),
        ("", "en"),
    ],
)
def test_guess_language(text, lang):
    assert guess_language(text) == lang


# --- the gate's LLM call is traced like the agent's (eval cost and latency) -------------


def test_gate_call_is_traced_as_llm_called():
    from mercari_shopper.events import LLMCalled

    sink = RecordingSink()
    gate(
        ScriptedLLM(
            [
                reply(
                    tool_call(CLASSIFY_TOOL, input_language="zh", **SHOPPING),
                    input_tokens=300,
                    output_tokens=40,
                )
            ]
        ),
        sink=sink,
    )
    (call,) = sink.of(LLMCalled)
    assert call.stage == "gate" and call.model == "fast-model"
    assert call.forced_tool == CLASSIFY_TOOL and call.tool_names == [CLASSIFY_TOOL]
    assert (call.input_tokens, call.output_tokens) == (300, 40) and call.duration_ms >= 0


def test_gate_retry_is_traced_per_attempt():
    from mercari_shopper.events import LLMCalled

    sink = RecordingSink()
    gate(ScriptedLLM([reply(text="hmm"), classify(**SHOPPING)]), sink=sink)
    assert [c.turn for c in sink.of(LLMCalled)] == [0, 1]
