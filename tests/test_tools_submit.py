"""T5: submit_recommendations validation (AC-09-1, AC-09-3, FR-10)."""

from __future__ import annotations

import json

from factories import make_ctx, make_item, make_request
from fakes import FakeSource, tool_call

from mercari_shopper.tools import ToolExecutor

EX = ToolExecutor()


def ctx_with(ids=("m1", "m2", "m3", "m4"), output_lang="zh", **kw):
    ctx = make_ctx(FakeSource({"k": [make_item(i) for i in ids]}), output_lang=output_lang, **kw)
    EX.run(tool_call("search_items", keywords=["k"], rationale="r"), ctx)
    return ctx


def rec(item_id, reason="¥1,000，成色良好，性价比高", tags=("便宜", "成色好"), gloss="Switch 手柄"):
    return {"item_id": item_id, "reason": reason, "tags": list(tags), "title_gloss": gloss}


def submit(ctx, recs, shortfall_note=None):
    args = {"recommendations": recs}
    if shortfall_note is not None:
        args["shortfall_note"] = shortfall_note
    return EX.run(tool_call("submit_recommendations", **args), ctx)


def test_valid_submission_sets_final():
    ctx = ctx_with()
    result = submit(ctx, [rec("m1"), rec("m2"), rec("m3")])
    assert not result.is_error
    assert json.loads(result.content) == {"accepted": True, "count": 3}
    final = ctx.state.final
    assert [r.item_id for r in final.recommendations] == ["m1", "m2", "m3"]
    assert final.recommendations[0].tags == ["便宜", "成色好"]
    assert final.shortfall_note is None and final.degraded is False


def test_unknown_item_rejected_and_final_not_set():
    ctx = ctx_with()
    result = submit(ctx, [rec("m1"), rec("m2"), rec("m_fake")])
    assert result.is_error
    assert "m_fake" in result.content and "not in the candidate pool" in result.content
    assert ctx.state.final is None


def test_duplicate_item_rejected():
    result = submit(ctx_with(), [rec("m1"), rec("m1"), rec("m2")])
    assert result.is_error and "duplicate" in result.content and "m1" in result.content


def test_unqualified_item_rejected():
    ctx = make_ctx(
        FakeSource({"k": [make_item("m1", price=9000), make_item("m2")]}),
        request=make_request(budget_max=5000),
    )
    EX.run(tool_call("search_items", keywords=["k"], rationale="r"), ctx)
    result = submit(ctx, [rec("m1"), rec("m2")], shortfall_note="only a few fit")
    assert result.is_error and "m1" in result.content and "not qualified" in result.content


def test_reason_length_chinese_and_japanese_50_chars():
    ok = submit(ctx_with(), [rec("m1", reason="好" * 50)], shortfall_note="x")
    assert not ok.is_error
    long = submit(ctx_with(), [rec("m1", reason="好" * 51)], shortfall_note="x")
    assert long.is_error and "51" in long.content and "50" in long.content
    ja = submit(ctx_with(output_lang="ja"), [rec("m1", reason="良" * 51)], shortfall_note="x")
    assert ja.is_error


def test_reason_length_english_30_words():
    words30 = " ".join(["word"] * 30)
    ok = submit(ctx_with(output_lang="en"), [rec("m1", reason=words30)], shortfall_note="x")
    assert not ok.is_error
    words31 = words30 + " more"
    long = submit(ctx_with(output_lang="en"), [rec("m1", reason=words31)], shortfall_note="x")
    assert long.is_error and "31 words" in long.content


def test_empty_reason_rejected():
    result = submit(ctx_with(), [rec("m1", reason="   ")], shortfall_note="x")
    assert result.is_error and "reason" in result.content


def test_shortfall_note_required_below_three():
    missing = submit(ctx_with(), [rec("m1"), rec("m2")])
    assert missing.is_error and "shortfall_note" in missing.content
    blank = submit(ctx_with(), [rec("m1")], shortfall_note="  ")
    assert blank.is_error
    ctx = ctx_with()
    ok = submit(
        ctx, [], shortfall_note="预算内没有在售的未使用品；把预算提高到 4 万日元会多出 5 件"
    )
    assert not ok.is_error and ctx.state.final.recommendations == []


def test_all_problems_listed_at_once():
    result = submit(ctx_with(), [rec("m_fake"), rec("m1", reason="好" * 60)])
    lines = [line for line in result.content.splitlines() if line.startswith("- ")]
    assert len(lines) == 3  # unknown id, too long, missing shortfall_note


def test_schema_limits_tags_and_count():
    too_few_tags = submit(ctx_with(), [rec("m1", tags=["one"])], shortfall_note="x")
    assert too_few_tags.is_error and "tags" in too_few_tags.content
    four = submit(ctx_with(), [rec("m1"), rec("m2"), rec("m3"), rec("m4")])
    assert four.is_error and "recommendations" in four.content


def test_resubmission_after_fix_succeeds():
    ctx = ctx_with()
    assert submit(ctx, [rec("m_fake")], shortfall_note="x").is_error
    assert not submit(ctx, [rec("m1")], shortfall_note="only one is good").is_error
    assert ctx.state.final.shortfall_note == "only one is good"
