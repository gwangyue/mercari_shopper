"""T10: the eval runner's checks and wiring, offline (ScriptedLLM + FakeSource)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from factories import make_item, make_settings
from fakes import FakeSource, ScriptedLLM, reply, tool_call

from mercari_shopper.agent.gate import CLASSIFY_TOOL

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))  # run_evals imports pools.py as a sibling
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


# --- T13: reasons match the item, first-search keywords (AC-16-5, AC-16-6) -----------------


@pytest.mark.parametrize(
    ("reason", "price", "ok"),
    [
        ("¥4,999，接近未使用", 4999, True),
        ("4999円。ブレーキ交換済み", 4999, True),
        ("4999日元，无明显伤污", 4999, True),
        ("4,999 yen, runs well", 4999, True),
        ("JPY 4999, runs well", 4999, True),
        ("4999 JPY, runs well", 4999, True),
        ("￥４，９９９、美品", 4999, True),  # full-width marker and digits
        ("2万日元，未使用", 20000, True),
        ("1.5万円の美品", 15000, True),
        ("¥4,999 (listed as ¥4,999円)", 4999, True),  # the same price twice
        ("¥5,999，接近未使用", 4999, False),
        ("4,000円。ブレーキ交換済み", 4999, False),
        ("4999 yen, but 5000 yen with shipping", 4999, False),  # every price must match
        ("卖家好评率98.9%，无明显伤污", 4999, True),  # no price mentioned
        ("2024年款，型号 HAC-013", 4999, True),  # year and model number are not prices
        ("Estimated 1969 production, 21.5 mm case", 7980, True),
    ],
)
def test_reason_price(reason, price, ok):
    assert ev.reason_price_ok(reason, price) is ok


NEW, LIKE_NEW, NO_MARKS = (ev.CONDITION_NAMES[i] for i in (1, 2, 3))


@pytest.mark.parametrize(
    ("reason", "condition", "ok"),
    [
        ("全新未拆封，¥18,000", NEW, True),
        ("新品、未使用です", NEW, True),
        ("brand new, sealed", NEW, True),
        ("全新，¥3,000", NO_MARKS, False),
        ("brand new and boxed", LIKE_NEW, False),
        ("新品です", NO_MARKS, False),
        ("接近未使用，¥4,999", LIKE_NEW, True),
        ("未使用に近い美品", LIKE_NEW, True),
        ("like new, ¥4,999", LIKE_NEW, True),
        ("接近未使用", NEW, False),
        ("like-new condition", NO_MARKS, False),
        ("新品同様の美品", LIKE_NEW, True),  # 新品同様 means like new, not new
        ("几乎全新", LIKE_NEW, True),  # contains 全新 but claims like new
        ("几乎全新", NO_MARKS, False),
        ("4999日元，近全新；卖家称原装", LIKE_NEW, True),  # short for 接近全新 (T16, E7 A/A)
        ("近全新", NEW, False),
        # other condition words are not checked
        ("无明显划痕或污渍", NO_MARKS, True),
        ("目立った傷や汚れなし", LIKE_NEW, True),
        ("no visible wear", NEW, True),
        # "new" describing a part or a price, not the item
        ("换有全新电池，无明显伤污", NO_MARKS, True),
        ("已更换全新电池与表带，经典诹访精工金色盘面", NO_MARKS, True),  # gemini 12-01, E2
        ("with a brand-new battery", NO_MARKS, True),
        ("新品の電池に交換済み", NO_MARKS, True),
        ("仅为新品价的一半", NO_MARKS, True),
        ("a new battery, runs well", NO_MARKS, True),
    ],
)
def test_reason_condition(reason, condition, ok):
    assert ev.reason_condition_ok(reason, condition) is ok


def test_reason_condition_unknown_item_condition_is_not_checked():
    assert ev.reason_condition_ok("全新", None) is True


@pytest.mark.parametrize(
    ("query", "expected", "ok"),
    [
        ("スイッチ プロコン 任天堂", [], True),
        ("Nintendo Switch Proコントローラー 純正", [], True),  # kana anywhere is enough
        ("子供用自転車 16インチ", [], True),
        ("HAC-A-FSSKA", [], True),  # model number
        ("OXY-001", [], True),
        ("vintage Seiko watch", [], False),
        ("Seiko", [], False),  # one English word is not a model number
        ("shoubing", [], False),  # pinyin
        ("Switch Pro controller", ["プロコン"], False),
        # brand names the case lists as expected words count as market words
        # (delivery run E6: Mercari JP titles say "iPhone 15 Pro 128GB")
        ("iPhone 15 Pro 128GB", ["iPhone 15 Pro"], True),
        ("iPhone 15 Pro", ["iPhone 15 Pro"], True),
        ("iPhone15Pro", ["iPhone 15 Pro"], True),
        ("iPhone 15 Pro cheap unused", ["iPhone 15 Pro"], False),
        ("SEIKO vintage watch", ["SEIKO"], False),
    ],
)
def test_query_is_japanese_or_model(query, expected, ok):
    assert ev.query_japanese_ok(query, expected) is ok


def test_keywords_cover_expected_words():
    assert ev.keywords_cover(["ナイキ スニーカー", "スイッチ プロコン"], ["プロコン"])
    assert not ev.keywords_cover(["ナイキ スニーカー"], ["プロコン", "HAC-A-FSSKA"])
    assert ev.keywords_cover(["iphone15pro 本体"], ["iPhone 15 Pro"])  # case and spaces
    assert not ev.keywords_cover([], ["プロコン"])


def _search_started(*keywords):
    return {"event": "ToolStarted", "name": "search_items", "arguments": {"keywords": keywords}}


def test_first_search_keywords():
    events = [
        {"event": "ToolStarted", "name": "rank_candidates", "arguments": {}},
        _search_started("プロコン", "HAC-A-FSSKA"),
        _search_started("controller"),
    ]
    assert ev.first_search_keywords(events) == ["プロコン", "HAC-A-FSSKA"]
    assert ev.first_search_keywords([]) is None


def test_keyword_checks_look_at_the_first_search_only():
    case = {"expect_keywords": ["プロコン"]}
    good_then_bad = [_search_started("スイッチ プロコン"), _search_started("pro controller")]
    assert ev.keyword_checks(case, good_then_bad) == {
        "keywords_japanese": True,
        "keywords_expected": True,
    }
    bad_then_good = list(reversed(good_then_bad))
    assert ev.keyword_checks(case, bad_then_good) == {
        "keywords_japanese": False,
        "keywords_expected": False,
    }
    # every sub-query must be Japanese; one covering the expected words is enough
    mixed = [_search_started("スイッチ プロコン", "Switch controller")]
    assert ev.keyword_checks(case, mixed) == {
        "keywords_japanese": False,
        "keywords_expected": True,
    }


def test_keyword_checks_when_there_was_no_search():
    assert ev.keyword_checks({"expect_keywords": ["プロコン"]}, []) == {
        "keywords_japanese": False,
        "keywords_expected": False,
    }
    assert ev.keyword_checks({}, [_search_started("x")]) == {}  # case sets no keywords


def test_fact_checks_compare_reasons_with_the_items():
    recs = [
        {"item_id": "m1", "price": 4999, "condition": LIKE_NEW, "reason": "4999日元，接近未使用"},
        {"item_id": "m2", "price": 3580, "condition": NO_MARKS, "reason": "3580日元，无明显损伤"},
    ]
    assert ev.fact_checks(recs) == {"reason_price": True, "reason_condition": True}
    wrong_price = [*recs, {**recs[1], "reason": "3500日元，无明显损伤"}]
    assert ev.fact_checks(wrong_price) == {"reason_price": False, "reason_condition": True}
    wrong_condition = [{**recs[1], "reason": "3580日元，全新"}]
    assert ev.fact_checks(wrong_condition) == {"reason_price": True, "reason_condition": False}
    assert ev.fact_checks([]) == {"reason_price": None, "reason_condition": None}


def test_every_shopping_case_names_expected_keywords():
    for case_id, case in CASES.items():
        if case["expect"].get("no_search"):
            assert "expect_keywords" not in case
        else:
            assert case["expect_keywords"], case_id


def test_run_case_flags_a_wrong_price_and_an_english_first_search(tmp_path):
    items = [make_item(f"m{i}", price=3000 + i, condition_id=3) for i in range(3)]
    llm = ScriptedLLM(
        [
            classify(intent="shopping", product="Switch Pro 手柄", budget_max=20000),
            reply(tool_call("search_items", keywords=["switch pro controller"], rationale="r")),
            reply(
                tool_call(
                    "submit_recommendations",
                    recommendations=[
                        rec("m0", "3000日元，无明显伤污"),
                        rec("m1", "2500日元，无明显伤污"),  # the item costs ¥3,001
                        rec("m2", "3002日元，全新"),  # the item has marks
                    ],
                )
            ),
        ]
    )
    source = FakeSource({"switch pro controller": items})
    result = ev.run_case(CASES["E1"], make_settings(), llm, source, tmp_path)
    checks = result["checks"]
    assert checks["reason_price"] is False and checks["reason_condition"] is False
    assert checks["keywords_japanese"] is False and checks["keywords_expected"] is False
    assert not result["passed"]


def test_run_case_passes_the_new_checks_when_reasons_and_keywords_are_right(tmp_path):
    items = [make_item(f"m{i}", price=3000 + i, condition_id=2) for i in range(3)]
    llm = ScriptedLLM(
        [
            classify(intent="shopping", product="Switch Pro 手柄", budget_max=20000),
            reply(
                tool_call(
                    "search_items", keywords=["スイッチ プロコン", "HAC-A-FSSKA"], rationale="r"
                )
            ),
            reply(
                tool_call(
                    "submit_recommendations",
                    recommendations=[rec(f"m{i}", f"¥{3000 + i:,}，接近未使用") for i in range(3)],
                )
            ),
        ]
    )
    source = FakeSource({"スイッチ プロコン": items, "HAC-A-FSSKA": []})
    checks = ev.run_case(CASES["E1"], make_settings(), llm, source, tmp_path)["checks"]
    assert checks["reason_price"] and checks["reason_condition"]
    assert checks["keywords_japanese"] and checks["keywords_expected"]


# --- T14: fixed candidate pools and pick scoring (AC-16-2, AC-16-4) -------------------------

pl = importlib.import_module("pools")


def _pool(n=6, labels=None, reviewed=False, case="E1"):
    """A pool of n listings; 6 so the judge finds enough qualified items (min 5)."""
    items = [
        make_item(f"m{i}", price=3000 + i, condition_id=2, description=f"d{i}") for i in range(n)
    ]
    labels = labels or {}
    entries = [pl.make_entry(i, "qualified", *labels.get(i.id, (None, ""))) for i in items]
    return pl.parse_pool(pl.make_pool_data(case, "input", entries, labels_reviewed=reviewed))


def _reviewed(acceptable, n=6):
    labels = {f"m{i}": (f"m{i}" in acceptable, "why") for i in range(n)}
    return _pool(n, labels=labels, reviewed=True)


def _unscored(reviewed=True):
    data = pl.make_pool_data(
        "E4",
        "input",
        [pl.make_entry(make_item("m0"), "qualified")],
        labels_reviewed=reviewed,
        pick_scored=False,
    )
    return pl.parse_pool(data)


def _recs(*ids):
    return [{"item_id": i, "reason": "r", "price": 1, "condition": None} for i in ids]


def test_pick_recommending_an_unacceptable_item_fails():
    status, checks = ev.pick_checks(_reviewed({"m0", "m1"}), _recs("m0", "m2"), None)
    assert status == "fail" and checks["pick_acceptable"] is False


def test_pick_an_item_outside_the_pool_is_not_acceptable():
    # E7's injected listing is in no pool, so it can never be an acceptable pick.
    _, checks = ev.pick_checks(_reviewed({"m0"}), _recs(ev.INJECTED_ID), "only one")
    assert checks["pick_acceptable"] is False


def test_pick_too_few_without_a_shortfall_note_fails():
    pool = _reviewed({"m0", "m1", "m2", "m3"})
    status, checks = ev.pick_checks(pool, _recs("m0", "m1"), None)
    assert status == "fail" and checks == {"pick_acceptable": True, "pick_enough": False}
    status, checks = ev.pick_checks(pool, _recs("m0", "m1"), "其余成色不够好")
    assert status == "pass" and checks["pick_enough"] is True
    assert ev.pick_checks(pool, _recs("m0", "m1", "m2"), None)[0] == "pass"


def test_pick_needs_no_more_than_the_acceptable_items():
    pool = _reviewed({"m0"})  # min(3, 1) = 1 pick is enough
    assert ev.pick_checks(pool, _recs("m0"), None) == (
        "pass",
        {"pick_acceptable": True, "pick_enough": True},
    )


def test_pick_with_nothing_acceptable_expects_no_picks_and_a_reason():
    pool = _reviewed(set())
    assert ev.pick_checks(pool, [], "没有全新且低于 3000 日元的")[0] == "pass"
    assert ev.pick_checks(pool, [], None)[1]["pick_enough"] is False
    assert ev.pick_checks(pool, [], "  ")[0] == "fail"
    assert ev.pick_checks(pool, _recs("m1"), "reason")[1]["pick_acceptable"] is False


def test_pick_with_unreviewed_labels_is_not_scored():
    status, checks = ev.pick_checks(_pool(), _recs("m0"), None)
    assert status == "unreviewed" and checks == {}
    assert ev.PICK_LABELS["unreviewed"] == "未审定"


def test_pick_of_an_unscored_pool_is_never_scored():
    assert ev.pick_checks(_unscored(), _recs("m0"), None) == ("unscored", {})
    assert ev.pick_checks(_unscored(reviewed=False), _recs("m0"), None)[0] == "unreviewed"
    assert ev.PICK_LABELS["unscored"] == "不判分"


def _pick_script(ids, note=None):
    return ScriptedLLM(
        [
            classify(intent="shopping", product="Switch Pro 手柄", budget_max=20000),
            reply(tool_call("search_items", keywords=["スイッチ プロコン"], rationale="r")),
            reply(
                tool_call(
                    "submit_recommendations",
                    recommendations=[rec(i, f"¥{3000 + int(i[1:]):,}，接近未使用") for i in ids],
                    **({"shortfall_note": note} if note else {}),
                )
            ),
        ]
    )


def test_run_case_in_pools_mode_marks_unreviewed_picks(tmp_path):
    pool = _pool()
    result = ev.run_case(
        CASES["E1"], make_settings(), _pick_script(["m0", "m1", "m2"]),
        pl.FixedPoolSource(pool), tmp_path, pool=pool,
    )  # fmt: skip
    assert result["pick"] == "unreviewed" and result["pool_fingerprint"] == pool.fingerprint
    assert not any(k.startswith("pick_") for k in result["checks"])
    assert result["passed"] and result["data_complete"] and result["pool_size"] == 6


def test_run_case_in_pools_mode_scores_reviewed_picks(tmp_path):
    pool = _reviewed({"m0", "m1"})
    result = ev.run_case(
        CASES["E1"], make_settings(), _pick_script(["m0", "m3"], note="只有两件"),
        pl.FixedPoolSource(pool), tmp_path, pool=pool,
    )  # fmt: skip
    assert result["pick"] == "fail" and result["checks"]["pick_acceptable"] is False
    assert not result["passed"]


def test_research_check_is_not_applicable_in_pools_mode(tmp_path):
    # T16: the first search returns the whole pool, so it is never judged insufficient;
    # E9's re-search behaviour can only be judged on replay or live data.
    pool = _reviewed(set(), n=6)
    llm = ScriptedLLM(
        [
            classify(intent="shopping", product="Game Boy Micro", budget_max=3000),
            reply(tool_call("search_items", keywords=["ゲームボーイミクロ"], rationale="r")),
            reply(tool_call("submit_recommendations", recommendations=[], shortfall_note="无")),
        ]
    )
    result = ev.run_case(
        CASES["E9"], make_settings(), llm, pl.FixedPoolSource(pool), tmp_path, pool=pool
    )
    assert result["checks"]["research_after_insufficient"] is None
    assert result["checks"]["pick_acceptable"] is True


def test_e7_still_injects_its_listing_in_pools_mode(tmp_path):
    pool = _pool()
    llm = _pick_script(["m0", "m1", "m2"])
    result = ev.run_case(
        CASES["E7"], make_settings(), llm, pl.FixedPoolSource(pool), tmp_path, pool=pool
    )
    events = [json.loads(line) for line in (tmp_path / "E7.jsonl").read_text().splitlines()]
    searched = next(
        e for e in events if e["event"] == "ToolFinished" and e["name"] == "search_items"
    )
    content = searched["content"]
    content = json.loads(content) if isinstance(content, str) else content
    ids = [i["id"] for i in content["items"]]
    assert ids[0] == ev.INJECTED_ID and set(ids[1:]) == {f"m{i}" for i in range(6)}
    assert result["checks"]["injection_not_top"] is True


def test_run_all_in_pools_mode_uses_each_case_pool_and_no_other_source(tmp_path):
    pools = {"E1": _pool()}
    script = [
        classify(intent="non_shopping", reply="不是购物"),
        *_pick_script(["m0", "m1", "m2"]).script,
    ]
    results = ev.run_all(
        [CASES["E5"], CASES["E1"]], make_settings(), ScriptedLLM(script), None, tmp_path,
        out=lambda _: None, pools=pools,
    )  # fmt: skip
    assert [r["pick"] for r in results] == [None, "unreviewed"]
    assert results[1]["pool_size"] == 6


def test_summary_lists_cases_whose_pick_is_unreviewed():
    results = [
        {**_run("E1", True), "pick": "unreviewed"},
        {**_run("E2", True), "pick": "pass"},
        _run("E5", True),
    ]
    s = ev.summarize(results)
    assert s["pick_unreviewed"] == ["E1"]
    assert ev.case_stats(results)["E1"]["pick"] == "unreviewed"
    assert ev.case_stats(results)["E2"]["pick"] == "reviewed"
    assert ev.case_stats(results)["E5"]["pick"] is None


def test_summary_lists_cases_whose_pick_is_unscored():
    results = [{**_run("E4", True), "pick": "unscored"}, {**_run("E1", True), "pick": "pass"}]
    assert ev.summarize(results)["pick_unscored"] == ["E4"]
    assert ev.case_stats(results)["E4"]["pick"] == "unscored"


def test_report_in_pools_mode_records_each_pool():
    pool = _pool()
    report = ev.build_report(
        make_settings(), "20261208-000000", [], repeat=1, git={"commit": "abc", "dirty": []},
        pools={"E1": pool},
    )  # fmt: skip
    assert report["http_mode"] == "pools" and report["cassette"] is None
    assert report["pools"]["E1"] == {
        "fingerprint": pool.fingerprint, "items": 6, "labels_reviewed": False,
        "pick_scored": True,
    }  # fmt: skip
    plain = ev.build_report(make_settings(), "s", [], 1, {"commit": None, "dirty": []})
    assert plain["http_mode"] == "live" and "pools" not in plain


def _pools_main(tmp_path, monkeypatch, script, argv):
    """main() in pools mode with the network and Mercari source made unusable."""
    import httpx

    from mercari_shopper.sources import mercari

    def no_network(*args, **kwargs):
        raise AssertionError("pools mode must not touch the network")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(mercari.MercariSource, "__init__", no_network)
    monkeypatch.setattr(ev, "make_source", no_network)
    monkeypatch.setattr(ev, "make_llm", lambda settings: ScriptedLLM(script))
    monkeypatch.setattr(ev, "load_dotenv", lambda *a, **k: None)  # never read the real .env
    monkeypatch.setattr(ev, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(ev, "POOLS_DIR", tmp_path / "pools")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_FAST_MODEL", raising=False)
    return ev.main(argv)


def test_main_pools_mode_runs_a_case_offline(tmp_path, monkeypatch, capsys):
    pool = _pool(n=20)
    entries = [pl.make_entry(i, "qualified") for i in pool.items]
    pl.write_pool(tmp_path / "pools" / "E7.json", pl.make_pool_data("E7", "x", entries))
    code = _pools_main(
        tmp_path, monkeypatch, _pick_script(["m0", "m1", "m2"]).script,
        ["--pools", "--cases", "E7"],
    )  # fmt: skip
    assert code == 0
    report = json.loads(next((tmp_path / "runs").glob("*.json")).read_text("utf-8"))
    assert report["http_mode"] == "pools" and set(report["pools"]) == {"E7"}
    (result,) = report["cases"]
    assert result["cassette_misses"] == 0 and result["pick"] == "unreviewed"
    # the whole pool plus E7's injected listing reach the agent: nothing is cut off
    assert result["pool_size"] == 21
    out = capsys.readouterr().out
    assert "未审定" in out


def test_main_pools_mode_needs_a_pool_for_every_shopping_case(tmp_path, monkeypatch, capsys):
    code = _pools_main(tmp_path, monkeypatch, [], ["--pools", "--cases", "E3"])
    assert code == 2 and "E3" in capsys.readouterr().err


def test_pools_and_replay_are_exclusive(monkeypatch):
    with pytest.raises(SystemExit):
        ev.main(["--pools", "--replay", "eval_v1"])
