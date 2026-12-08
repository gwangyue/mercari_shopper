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


def test_cases_cover_e1_to_e9():
    assert sorted(CASES, key=lambda c: int(c[1:])) == [f"E{i}" for i in range(1, 10)]
    assert CASES["E9"]["expect"]["research"] is True  # AC-04-2 must be exercised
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


def _outcome(n_recs=0):
    from types import SimpleNamespace

    from mercari_shopper.models import FinalAnswer

    return SimpleNamespace(
        gate=SimpleNamespace(action="agent", output_lang="en"),
        final=FinalAnswer(recommendations=[], shortfall_note="none fit"),
        state=None,
    )


def test_research_expected_case_fails_when_never_insufficient():
    # E9 (P8): a case built to start insufficient; "not applicable" is a failure there.
    case = {"expect": {"min_recs": 0, "research": True}}
    ok_first = [_search_finished("ok")]
    assert ev.evaluate(case, _outcome(), ok_first)["research_after_insufficient"] is False
    retried = [_search_finished("insufficient"), _search_finished("ok")]
    assert ev.evaluate(case, _outcome(), retried)["research_after_insufficient"] is True
    gave_up = [_search_finished("insufficient")]
    assert ev.evaluate(case, _outcome(), gave_up)["research_after_insufficient"] is False
    # other cases keep None for "not applicable"
    plain = {"expect": {"min_recs": 0}}
    assert ev.evaluate(plain, _outcome(), ok_first)["research_after_insufficient"] is None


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
    assert (s["passed"], s["complete"], s["total"]) == (1, 1, 2)
    assert s["failed_checks"] == {}  # E2 missed the cassette: its failure is no verdict (T12)
    assert s["mean_duration_s"] == 45.0 and s["cassette_misses"] == 3


# --- versioning, repeats and pass rates ---------------------------------------------------


def test_tokens_and_calls_include_the_gate(tmp_path):
    llm = ScriptedLLM([classify(intent="non_shopping", reply="我只帮你找 Mercari 商品")])
    result = ev.run_case(CASES["E5"], make_settings(), llm, FakeSource(), tmp_path)
    assert (result["llm_calls"], result["input_tokens"], result["output_tokens"]) == (1, 10, 5)


def test_run_all_repeats_each_case_with_its_own_trace(tmp_path):
    script = [classify(intent="non_shopping", reply="不是购物")] * 3
    lines = []
    results = ev.run_all(
        [CASES["E5"]], make_settings(), ScriptedLLM(script), FakeSource(), tmp_path,
        repeat=3, out=lines.append,
    )  # fmt: skip
    assert [r["run"] for r in results] == [1, 2, 3]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["E5-1.jsonl", "E5-2.jsonl", "E5-3.jsonl"]
    assert any("E5" in line for line in lines)


def test_single_run_keeps_the_plain_trace_name(tmp_path):
    llm = ScriptedLLM([classify(intent="non_shopping", reply="不是购物")])
    ev.run_all([CASES["E5"]], make_settings(), llm, FakeSource(), tmp_path, out=lambda _: None)
    assert [p.name for p in tmp_path.iterdir()] == ["E5.jsonl"]


def _result(case_id, passed, checks, duration=10.0, tin=100, tout=10, run=1):
    return {"id": case_id, "run": run, "passed": passed, "checks": checks, "gate_action": "agent",
            "duration_s": duration, "input_tokens": tin, "output_tokens": tout, "llm_calls": 3,
            "cassette_misses": 0}  # fmt: skip


def test_case_stats_count_passes_per_check():
    results = [
        _result("E1", True, {"count": True, "shortfall": None}, duration=10.0),
        _result("E1", False, {"count": False, "shortfall": None}, duration=20.0, run=2),
        _result("E1", True, {"count": True, "shortfall": None}, duration=30.0, run=3),
    ]
    stats = ev.case_stats(results)["E1"]
    assert stats["runs"] == 3 and stats["passed"] == 2
    assert stats["checks"]["count"] == {"pass": 2, "applicable": 3}
    assert stats["checks"]["shortfall"] == {"pass": 0, "applicable": 0}
    assert stats["mean_duration_s"] == 20.0 and stats["mean_input_tokens"] == 100


def test_summarize_merges_failed_checks_across_repeats():
    results = [
        _result("E1", False, {"count": False, "x": True}),
        _result("E1", False, {"count": True, "x": False}, run=2),
    ]
    s = ev.summarize(results)
    assert s["failed_checks"] == {"E1": ["count", "x"]}
    assert s["cases"]["E1"]["runs"] == 2


def test_git_info_outside_a_repository(tmp_path):
    assert ev.git_info(tmp_path) == {"commit": None, "dirty": []}


def test_git_info_reports_commit_and_modified_files(tmp_path):
    import subprocess

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "a.md").write_text("v1")
    git("add", "a.md")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
    (tmp_path / "a.md").write_text("v2")
    (tmp_path / "untracked.json").write_text("{}")  # e.g. a fresh result file: ignored
    info = ev.git_info(tmp_path)
    assert len(info["commit"]) == 40 and info["dirty"] == ["a.md"]


def test_report_records_versions():
    settings = make_settings(llm_provider="gemini", llm_model="g", llm_fast_model="g")
    report = ev.build_report(
        settings, "20261201-000000", [], repeat=5, git={"commit": "abc", "dirty": []}
    )
    assert report["repeat"] == 5 and report["git"]["commit"] == "abc"
    assert report["fingerprint"]["sha"] and "tools" in report["fingerprint"]["parts"]
    assert report["model"] == "g" and report["summary"]["total"] == 0


# --- T12: data completeness and pass^k (AC-16-1, AC-16-7) ---------------------------------


def _run(case_id, passed, checks=None, misses=0, run=1, **extra):
    r = _result(case_id, passed, checks if checks is not None else {"count": passed}, run=run)
    return {**r, "cassette_misses": misses, "data_complete": misses == 0, **extra}


def test_run_case_records_whether_the_data_was_complete(tmp_path):
    from mercari_shopper.sources.recording import CassetteMiss

    llm = ScriptedLLM([classify(intent="non_shopping", reply="不是购物")])
    complete = ev.run_case(CASES["E5"], make_settings(), llm, FakeSource(), tmp_path)
    assert complete["data_complete"] is True

    # one sub-query missed, the other found items: a partial miss is still incomplete
    miss = CassetteMiss("cassette 'eval_v1' has no recording for POST ... keyword='y'")
    items = [make_item(f"m{i}", price=3000 + i, condition_id=2) for i in range(3)]
    llm = ScriptedLLM(
        [
            classify(intent="shopping", product="Switch Pro 手柄", budget_max=20000),
            reply(tool_call("search_items", keywords=["x", "y"], rationale="r")),
            reply(
                tool_call(
                    "submit_recommendations",
                    recommendations=[rec("m0"), rec("m1"), rec("m2")],
                )
            ),
        ]
    )
    partial = ev.run_case(
        CASES["E1"], make_settings(), llm, FakeSource({"x": items, "y": miss}), tmp_path
    )
    assert partial["cassette_misses"] > 0 and partial["pool_size"] > 0
    assert partial["data_complete"] is False


def test_completeness_of_old_results_is_inferred_from_misses():
    assert ev.data_complete({"cassette_misses": 0}) is True
    assert ev.data_complete({"cassette_misses": 3}) is False
    assert ev.data_complete({}) is True  # predates miss counting: live or record runs
    assert ev.data_complete({"data_complete": False, "cassette_misses": 0}) is False


def test_case_stats_count_only_runs_with_complete_data():
    results = [
        _run("E1", True, misses=0),
        _run("E1", False, misses=0, run=2),
        _run("E1", True, misses=4, run=3),  # would lift E1 to 2/3 if it counted
        _run("E1", False, misses=2, run=4),
    ]
    stats = ev.case_stats(results)["E1"]
    assert (stats["runs"], stats["complete"]) == (4, 2)
    assert stats["passed"] == 1
    assert stats["checks"]["count"] == {"pass": 1, "applicable": 2}
    assert stats["cassette_misses"] == 6


def test_case_stats_of_old_results_without_the_field():
    old = [{k: v for k, v in r.items() if k != "data_complete"} for r in (
        _run("E4", True, misses=11), _run("E4", False, misses=0, run=2),
    )]  # fmt: skip
    stats = ev.case_stats(old)["E4"]
    assert (stats["runs"], stats["complete"], stats["passed"]) == (2, 1, 0)


def test_pass_k_needs_every_complete_run_to_pass():
    def pass_k(*runs):
        return ev.case_stats(list(runs))["E1"]["pass_k"]

    assert pass_k(_run("E1", True), _run("E1", True, run=2)) is True
    assert pass_k(_run("E1", True), _run("E1", False, run=2)) is False
    # a failure in an incomplete run says nothing about the model
    assert pass_k(_run("E1", True), _run("E1", False, misses=3, run=2)) is True
    assert pass_k(_run("E1", False, misses=3)) is None  # no complete run: unknown


def test_summary_counts_complete_runs_and_pass_k():
    results = [
        _run("E1", True),
        _run("E1", True, run=2),
        _run("E2", True),
        _run("E2", False, {"count": False}, run=2),
        _run("E4", False, {"not_starved_by_cassette": False}, misses=6),
    ]
    s = ev.summarize(results)
    assert (s["passed"], s["complete"], s["total"]) == (3, 4, 5)
    assert s["pass_k"] == {"pass": 1, "applicable": 2}  # E1 yes, E2 no, E4 unknown
    assert s["failed_checks"] == {"E2": ["count"]}  # E4's starved run is not a verdict
