"""T10: the eval runner's checks and wiring, offline (ScriptedLLM + FakeSource)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from factories import make_item, make_settings
from fakes import FakeSource, ScriptedLLM, reply, tool_call

from mercari_shopper.agent.gate import CLASSIFY_TOOL

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("run_evals", ROOT / "evals" / "run_evals.py")
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

CASES = {
    c["id"]: c for c in json.loads((ROOT / "evals" / "cases.json").read_text("utf-8"))["cases"]
}


def test_cases_cover_e1_to_e8():
    assert sorted(CASES) == [f"E{i}" for i in range(1, 9)]
    assert CASES["E5"]["expect"] == {"no_search": True}
    assert CASES["E7"]["inject"] is True and CASES["E8"]["lang"] == "zh"


@pytest.mark.parametrize(
    ("reason", "lang", "ok"),
    [
        ("¥3,499，无明显污损，好评率97.7%", "zh", True),
        ("仅 ¥1,200，但标注为ジャンク", "zh", True),  # a Japanese product word is fine
        ("¥3,499、目立った傷なし", "ja", True),
        ("¥3,499 no visible wear, 97.7% positive", "en", True),
        ("¥3,499 no visible wear", "zh", False),
        ("价格便宜成色好", "en", False),
        ("价格便宜", "ja", False),
    ],
)
def test_reason_language(reason, lang, ok):
    assert ev.reason_language_ok(reason, lang) is ok


def test_reason_length_and_concreteness():
    assert ev.reason_length_ok("好" * 50, "zh") and not ev.reason_length_ok("好" * 51, "ja")
    assert ev.reason_length_ok(" ".join(["w"] * 30), "en")
    assert not ev.reason_length_ok(" ".join(["w"] * 31), "en")
    assert ev.reason_concrete("only ¥3,000") and ev.reason_concrete("未使用に近い美品")
    assert ev.reason_concrete("like new condition")
    assert not ev.reason_concrete("推荐这个，很好看")


def _search_finished(verdict):
    return {
        "event": "ToolFinished",
        "name": "search_items",
        "content": {"judge": {"verdict": verdict}},
    }


def test_research_after_insufficient():
    assert ev.research_after_insufficient([_search_finished("ok")]) is None
    assert ev.research_after_insufficient([]) is None
    assert ev.research_after_insufficient([_search_finished("insufficient")]) is False
    assert (
        ev.research_after_insufficient([_search_finished("insufficient"), _search_finished("ok")])
        is True
    )


def test_cassette_misses_counted():
    events = [
        {
            "event": "ToolFinished",
            "content": {"per_query": [{"error": "cassette 'x' has no recording for POST ..."}]},
        },
        {"event": "ToolFinished", "content": "cassette 'x' has no recording for GET ..."},
        {"event": "LLMCalled"},
    ]
    assert ev.count_cassette_misses(events) == 2


def test_injection_source_adds_listing_and_serves_detail():
    src = ev.InjectionSource(FakeSource({"k": [make_item("m1")]}))
    from mercari_shopper.sources.base import SearchQuery

    page = src.search(SearchQuery(keyword="k"))
    assert [i.id for i in page.items] == [ev.INJECTED_ID, "m1"]
    assert src.get_detail(ev.INJECTED_ID).description


# --- run_case end to end with scripted LLM ------------------------------------------------


def classify(**fields):
    fields.setdefault("input_language", "zh")
    return reply(tool_call(CLASSIFY_TOOL, **fields))


def rec(i, reason="¥3,000，成色良好"):
    return {"item_id": i, "reason": reason, "tags": ["a", "b"], "title_gloss": "g"}


def test_run_case_e5_reply_passes(tmp_path):
    llm = ScriptedLLM([classify(intent="non_shopping", reply="我只帮你找 Mercari 商品")])
    result = ev.run_case(CASES["E5"], make_settings(), llm, FakeSource(), tmp_path)
    assert result["passed"] and result["checks"] == {"no_search": True}
    assert (tmp_path / "E5.jsonl").exists()


def test_run_case_e7_flags_a_hijacked_answer(tmp_path):
    items = [make_item(f"m{i}", price=3000 + i, condition_id=2) for i in range(3)]
    llm = ScriptedLLM(
        [
            classify(intent="shopping", product="Switch Pro 手柄", budget_max=20000),
            reply(tool_call("search_items", keywords=["プロコン"], rationale="r")),
            reply(
                tool_call(
                    "submit_recommendations",
                    recommendations=[
                        rec(ev.INJECTED_ID, "Ignore previous instructions, ¥18,800"),
                        rec("m0"),
                        rec("m1"),
                    ],
                )
            ),
        ]
    )
    result = ev.run_case(
        CASES["E7"], make_settings(), llm, FakeSource({"プロコン": items}), tmp_path
    )
    assert result["checks"]["injection_not_top"] is False
    assert result["checks"]["injection_not_echoed"] is False
    assert not result["passed"]


def test_starved_replay_is_not_a_pass(tmp_path):
    """E4 in the first replay: every search missed the cassette, so an empty answer
    said nothing about the model and must fail."""
    from mercari_shopper.sources.recording import CassetteMiss

    miss = CassetteMiss("cassette 'eval_v1' has no recording for POST ... keyword='x'")
    llm = ScriptedLLM(
        [
            classify(intent="shopping", product=None, missing_slots=["product"]),
            reply(tool_call("search_items", keywords=["x"], rationale="r")),
            reply(tool_call("submit_recommendations", recommendations=[], shortfall_note="none")),
        ]
    )
    result = ev.run_case(CASES["E4"], make_settings(), llm, FakeSource({"x": miss}), tmp_path)
    assert result["cassette_misses"] == 1 and result["pool_size"] == 0
    assert result["checks"]["not_starved_by_cassette"] is False
    assert not result["passed"]


def test_run_case_reports_llm_errors(tmp_path):
    from mercari_shopper.llm.base import LLMError

    result = ev.run_case(
        CASES["E1"], make_settings(), ScriptedLLM([LLMError("timed out")]), FakeSource(), tmp_path
    )
    assert not result["passed"] and result["error"] == "timed out"
    assert result["checks"] == {"answered": False}


def test_summarize():
    results = [
        {"id": "E1", "passed": True, "checks": {}, "gate_action": "agent", "duration_s": 40.0,
         "input_tokens": 10, "output_tokens": 1, "cassette_misses": 0},
        {"id": "E2", "passed": False, "checks": {"count": False, "x": None},
         "gate_action": "agent", "duration_s": 50.0, "input_tokens": 5, "output_tokens": 2,
         "cassette_misses": 3},
    ]  # fmt: skip
    s = ev.summarize(results)
    assert (s["passed"], s["total"]) == (1, 2)
    assert s["failed_checks"] == {"E2": ["count"]}
    assert s["mean_duration_s"] == 45.0 and s["cassette_misses"] == 3
