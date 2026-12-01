"""T6: the tool-use loop with ScriptedLLM + FakeSource (AC-03-1..4, rewrite-and-research path)."""

from __future__ import annotations

import json

import pytest
from factories import make_ctx, make_item, make_request
from fakes import FakeSource, RecordingSink, ScriptedLLM, reply, tool_call

from mercari_shopper.agent.loop import NUDGE_SUBMIT, degrade, run_agent
from mercari_shopper.events import LLMCalled, ToolFinished
from mercari_shopper.llm.base import LLMError, Message
from mercari_shopper.tools import ToolExecutor

SUBMIT = "submit_recommendations"


def rec(item_id, reason="¥1,000，成色良好"):
    return {"item_id": item_id, "reason": reason, "tags": ["便宜", "成色好"], "title_gloss": "手柄"}


def search(keywords, call_id=None):
    return tool_call("search_items", call_id=call_id, keywords=keywords, rationale="test")


def submit(*ids, note=None, call_id=None):
    args = {"recommendations": [rec(i) for i in ids]}
    if note:
        args["shortfall_note"] = note
    return tool_call(SUBMIT, call_id=call_id, **args)


def tool_message(call):
    """The latest tool-results message the LLM saw in this call."""
    return [m for m in call.messages if m.role == "tool"][-1]


def results_by_id(call):
    return {r.call_id: r for r in tool_message(call).tool_results}


def go(llm, source, request=None, **kw):
    ctx = make_ctx(source, request=request, sink=RecordingSink(), **kw)
    final = run_agent(request or ctx.request, "想买 Switch 手柄", ctx, llm, ToolExecutor())
    return final, ctx


ITEMS = [make_item(f"m{i}", price=1000 + 100 * i) for i in range(6)]


# --- AC-03-1 -------------------------------------------------------------------


def test_search_rank_detail_submit_happy_path():
    source = FakeSource({"プロコン": ITEMS}, details={"m0": make_item("m0", seller_rating=0.99)})
    llm = ScriptedLLM(
        [
            reply(search(["プロコン"], "s1"), text="Searching first."),
            reply(tool_call("rank_candidates", call_id="r1", priorities=["price"])),
            reply(tool_call("get_item_details", call_id="d1", item_id="m0")),
            reply(submit("m0", "m1", "m2", call_id="f1")),
        ]
    )
    final, ctx = go(llm, source)
    assert [r.item_id for r in final.recommendations] == ["m0", "m1", "m2"]
    assert final.degraded is False
    assert llm.exhausted and len(llm.calls) == 4
    # every turn saw the previous turn's result, paired by call id
    assert json.loads(results_by_id(llm.calls[1])["s1"].content)["pool_size"] == 6
    assert json.loads(results_by_id(llm.calls[3])["d1"].content)["seller_rating"] == 0.99
    assert all(c.tool_choice is None for c in llm.calls)  # no forcing before the last 2 turns
    assert source.detail_calls == ["m0"]


def test_messages_alternate_assistant_and_tool():
    llm = ScriptedLLM([reply(search(["プロコン"])), reply(submit("m0", "m1", "m2"))])
    go(llm, FakeSource({"プロコン": ITEMS}))
    roles = [m.role for m in llm.calls[1].messages]
    assert roles == ["user", "assistant", "tool"]
    assistant = llm.calls[1].messages[1]
    assert assistant.tool_calls[0].name == "search_items"


# --- AC-03-2 -------------------------------------------------------------------------


def test_two_tool_calls_in_one_turn_both_run_and_pair_by_id():
    details = {"m0": make_item("m0", seller_rating=0.9), "m1": make_item("m1", seller_rating=0.8)}
    source = FakeSource({"プロコン": ITEMS}, details=details)
    llm = ScriptedLLM(
        [
            reply(search(["プロコン"])),
            reply(
                tool_call("get_item_details", call_id="dA", item_id="m1"),
                tool_call("get_item_details", call_id="dB", item_id="m0"),
            ),
            reply(submit("m0", "m1", "m2")),
        ]
    )
    final, _ = go(llm, source)
    assert sorted(source.detail_calls) == ["m0", "m1"]
    msg = tool_message(llm.calls[2])
    assert [r.call_id for r in msg.tool_results] == ["dA", "dB"]
    by_id = results_by_id(llm.calls[2])
    assert json.loads(by_id["dA"].content)["id"] == "m1"
    assert json.loads(by_id["dB"].content)["id"] == "m0"
    assert len(final.recommendations) == 3


# --- AC-03-3 ----------------------------------------------------------------------------


def test_tool_error_is_returned_and_loop_continues():
    llm = ScriptedLLM(
        [
            reply(tool_call("get_item_details", call_id="bad", item_id="m404")),
            reply(search(["プロコン"])),
            reply(submit("m0", "m1", "m2")),
        ]
    )
    final, _ = go(llm, FakeSource({"プロコン": ITEMS}))
    err = results_by_id(llm.calls[1])["bad"]
    assert err.is_error and "unknown item_id" in err.content
    assert len(final.recommendations) == 3


def test_tool_exception_does_not_crash_loop():
    class Exploding(FakeSource):
        def search(self, q):
            raise RuntimeError("source bug")

    llm = ScriptedLLM([reply(search(["プロコン"], "s1")), reply(submit(note="nothing found"))])
    final, _ = go(llm, Exploding())
    assert results_by_id(llm.calls[1])["s1"].is_error
    assert final.recommendations == []


# --- AC-03-4 ------------------------------------------------------------------------------


def test_never_submitting_forces_submit_then_degrades():
    rank = tool_call("rank_candidates", priorities=["price"])
    script = [reply(search(["プロコン"]))] + [reply(rank) for _ in range(5)]
    llm = ScriptedLLM(script)
    final, ctx = go(llm, FakeSource({"プロコン": ITEMS}), max_turns=6)
    assert len(llm.calls) == 6  # bounded: no infinite loop
    assert [c.tool_choice for c in llm.calls] == [None, None, None, None, SUBMIT, SUBMIT]
    assert final.degraded is True
    assert len(final.recommendations) == 3
    assert final.shortfall_note  # explains the fallback


def test_degrade_after_invalid_forced_submits():
    script = [reply(search(["プロコン"]))] + [reply(submit("m_fake")) for _ in range(3)]
    final, _ = go(ScriptedLLM(script), FakeSource({"プロコン": ITEMS}), max_turns=4)
    assert final.degraded is True


# --- rewrite and re-search (AC-04-2 scripted path) ------------------------------------------


def test_insufficient_verdict_then_rewrite_and_research():
    request = make_request(budget_max=5000)
    source = FakeSource(
        {
            "Switch コントローラー": [make_item("a0", price=4000), make_item("x", price=9000)],
            "プロコン": [make_item(f"b{i}", price=2000 + i) for i in range(6)],
        }
    )

    def second_turn(call):
        verdict = json.loads(tool_message(call).tool_results[0].content)["judge"]
        assert verdict["verdict"] == "insufficient" and verdict["qualified"] == 1
        return reply(search(["プロコン"]), text="Too few; trying the colloquial name.")

    def third_turn(call):
        data = json.loads(tool_message(call).tool_results[0].content)
        assert data["judge"]["verdict"] == "ok" and data["pool_size"] == 8
        return reply(submit("a0", "b0", "b1"))

    llm = ScriptedLLM([reply(search(["Switch コントローラー"])), second_turn, third_turn])
    final, ctx = go(llm, source, request=request)
    assert [q.keyword for q in source.queries] == ["Switch コントローラー", "プロコン"]
    assert len(ctx.state.pool) == 8  # union of both searches
    assert [r.item_id for r in final.recommendations] == ["a0", "b0", "b1"]


# --- submit validation retry, text-only nudge ---------------------------------------------


def test_rejected_submit_then_corrected_submit():
    llm = ScriptedLLM(
        [
            reply(search(["プロコン"])),
            reply(submit("m0", "m_fake", "m1", call_id="bad")),
            reply(submit("m0", "m1", "m2")),
        ]
    )
    final, _ = go(llm, FakeSource({"プロコン": ITEMS}))
    assert results_by_id(llm.calls[2])["bad"].is_error
    assert [r.item_id for r in final.recommendations] == ["m0", "m1", "m2"]


def test_text_only_reply_gets_a_nudge():
    llm = ScriptedLLM(
        [
            reply(search(["プロコン"])),
            reply(text="Here are my picks: m0, m1, m2."),
            reply(submit("m0", "m1", "m2")),
        ]
    )
    final, _ = go(llm, FakeSource({"プロコン": ITEMS}))
    last = llm.calls[2].messages
    assert last[-2] == Message("assistant", text="Here are my picks: m0, m1, m2.")
    assert last[-1].role == "user" and last[-1].text == NUDGE_SUBMIT
    assert SUBMIT in NUDGE_SUBMIT
    assert len(final.recommendations) == 3


# --- what the LLM is told ----------------------------------------------------------------


def test_system_prompt_and_task_message():
    request = make_request(budget_max=20000, condition_ids=[1, 2, 3], input_language="zh")
    llm = ScriptedLLM([reply(submit(note="none"))])
    go(llm, FakeSource(), request=request, output_lang="en")
    call = llm.calls[0]
    assert "English" in call.system
    assert "untrusted" in call.system.lower()
    task = call.messages[0].text
    assert "想买 Switch 手柄" in task
    assert "20000" in task and "[1, 2, 3]" in task
    assert "English" in task
    assert {t.name for t in call.tools} == {
        "search_items",
        "rank_candidates",
        "get_item_details",
        SUBMIT,
    }
    assert call.model == "m"


# --- bookkeeping ----------------------------------------------------------------------------


def test_assumptions_attached_and_tokens_counted():
    ctx = make_ctx(FakeSource({"プロコン": ITEMS}), sink=RecordingSink())
    llm = ScriptedLLM(
        [
            reply(search(["プロコン"]), input_tokens=100, output_tokens=20),
            reply(submit("m0", "m1", "m2"), input_tokens=300, output_tokens=40),
        ]
    )
    final = run_agent(
        ctx.request, "q", ctx, llm, ToolExecutor(), assumptions=["budget assumed ≤ ¥20,000"]
    )
    assert final.assumptions == ["budget assumed ≤ ¥20,000"]
    assert (ctx.state.llm_calls, ctx.state.input_tokens, ctx.state.output_tokens) == (2, 400, 60)
    calls = ctx.sink.of(LLMCalled)
    assert [c.turn for c in calls] == [0, 1]
    assert calls[0].tool_names == ["search_items"] and calls[1].input_tokens == 300
    assert len(ctx.sink.of(ToolFinished)) == 2


def test_llm_error_propagates():
    llm = ScriptedLLM([LLMError("Anthropic API timed out")])
    with pytest.raises(LLMError, match="timed out"):
        go(llm, FakeSource())


# --- degrade ---------------------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["zh", "en", "ja"])
def test_degrade_picks_top3_qualified_with_valid_reasons(lang):
    request = make_request(budget_max=1300)
    ctx = make_ctx(FakeSource(), request=request, output_lang=lang)
    ctx.state.pool.add([make_item(f"m{i}", price=1000 + 100 * i, condition_id=2) for i in range(6)])
    final = degrade(ctx)
    assert final.degraded is True
    ids = [r.item_id for r in final.recommendations]
    assert ids == ["m0", "m1", "m2"]  # cheapest qualified first; m4, m5 are over budget
    for r in final.recommendations:
        assert len(r.tags) >= 2
        if lang == "en":
            assert len(r.reason.split()) <= 30
        else:
            assert len(r.reason) <= 50
        assert "1,0" in r.reason or "1,1" in r.reason or "1,2" in r.reason
    assert final.shortfall_note


def test_degrade_with_empty_pool():
    final = degrade(make_ctx(FakeSource()))
    assert final.recommendations == [] and final.degraded and final.shortfall_note


def test_degrade_prefers_clean_items_over_risky_ones():
    ctx = make_ctx(FakeSource())
    ctx.state.pool.add(
        [
            make_item("junk", price=500, name="プロコン ジャンク"),
            make_item("ok1", price=1500),
            make_item("ok2", price=1600),
            make_item("ok3", price=1700),
        ]
    )
    assert "junk" not in [r.item_id for r in degrade(ctx).recommendations]
