"""Comparing two eval result files (evals/compare.py)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))  # compare.py imports run_evals as a sibling
_spec = importlib.util.spec_from_file_location("compare", ROOT / "evals" / "compare.py")
cmp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cmp)


def case(case_id, passed, checks, run=1, duration=10.0, tin=1000):
    return {"id": case_id, "run": run, "passed": passed, "checks": checks, "gate_action": "agent",
            "duration_s": duration, "input_tokens": tin, "output_tokens": 50, "llm_calls": 4,
            "cassette_misses": 0}  # fmt: skip


def report(cases, *, sha="aaa", parts=None, cassette="eval_v1", mode="replay", model="m"):
    return {
        "provider": "gemini", "model": model, "fast_model": model, "http_mode": mode,
        "cassette": cassette, "started_at": "20261201-000000", "repeat": 1,
        "git": {"commit": "0123456789abcdef", "dirty": []},
        "fingerprint": {"sha": sha, "parts": parts or {"system_prompt": "s1", "tools": "t1"}},
        "cases": cases,
    }  # fmt: skip


A = report([
    case("E1", False, {"count": False, "reason_lang": True}),
    case("E1", True, {"count": True, "reason_lang": True}, run=2),
    case("E2", True, {"count": True}, duration=20.0),
])  # fmt: skip
B = report(
    [
        case("E1", True, {"count": True, "reason_lang": True}, duration=14.0),
        case("E1", True, {"count": True, "reason_lang": True}, run=2, duration=14.0),
        case("E2", False, {"count": False}, duration=20.0, tin=3000),
    ],
    sha="bbb",
    parts={"system_prompt": "s2", "tools": "t1"},
)


def text(a, b):
    return "\n".join(cmp.compare(a, b))


def row_for(out, case_id, check):
    """The A, B and mark columns of a pass-rate row, or None if the row is absent."""
    for line in out.splitlines():
        cols = line.split()
        if cols[:2] == [case_id, check]:
            return cols[2:]
    return None


def test_names_the_changed_prompt_parts():
    assert "prompt changed: system_prompt" in text(A, B)
    assert "prompt identical" in text(A, A)


def test_reports_pass_rate_changes_per_case_and_check():
    out = text(A, B)
    # with 1-2 runs any change could be luck: the direction is shown with a "?"
    assert row_for(out, "E1", "passed") == ["1/2", "2/2", "▲?", "100%"]
    assert row_for(out, "E1", "count") == ["1/2", "2/2", "▲?", "100%"]
    assert row_for(out, "E2", "passed") == ["1/1", "0/1", "▼?", "100%"]
    assert row_for(out, "E1", "reason_lang") is None  # unchanged checks are not listed
    assert "overall" in out and "2/3 → 2/3" in out


def test_reports_cost_changes():
    out = text(A, B)
    assert "E1" in out and "+4.0" in out  # mean duration 10.0 -> 14.0
    assert "+2000" in out  # E2 input tokens 1000 -> 3000


def runs(case_id, passes, tins=None):
    """One result per run; passes[i] says whether run i passed, tins[i] its input tokens."""
    tins = tins or [1000] * len(passes)
    return [
        case(case_id, p, {"count": p}, run=i + 1, tin=t)
        for i, (p, t) in enumerate(zip(passes, tins, strict=True))
    ]


def test_luck_chance_is_the_chance_of_such_a_gap_between_equally_good_sides():
    assert abs(cmp.luck_chance(5, 5, 2, 5) - 42 / 252) < 1e-9  # 5/5 vs 2/5: about 1 in 6
    assert abs(cmp.luck_chance(5, 5, 1, 5) - 12 / 252) < 1e-9  # 5/5 vs 1/5: under 1 in 20
    assert abs(cmp.luck_chance(5, 5, 0, 5) - 2 / 252) < 1e-9
    assert cmp.luck_chance(1, 2, 2, 2) == 1.0
    assert cmp.luck_chance(3, 3, 3, 3) == 1.0


def test_a_pass_rate_change_is_marked_clear_only_when_luck_is_unlikely():
    a = report(runs("E1", [True] * 5))
    clear = text(a, report(runs("E1", [True, False, False, False, False])))
    assert row_for(clear, "E1", "passed") == ["5/5", "1/5", "▼", "4.8%"]
    unsure = text(a, report(runs("E1", [True, True, False, False, False])))
    assert row_for(unsure, "E1", "passed") == ["5/5", "2/5", "▼?", "17%"]
    assert row_for(text(a, a), "E1", "passed") == ["5/5", "5/5", "="]


def cost_row(out, case_id, label):
    for line in out.splitlines():
        if line.startswith(f"{case_id:<5} {label}"):
            return line.split()[len(label.split()) + 1 :]
    return None


def test_cost_shows_each_side_range_and_whether_they_overlap():
    a = report(runs("E1", [True] * 3, [100, 110, 120]))
    higher = text(a, report(runs("E1", [True] * 3, [200, 210, 220])))
    assert cost_row(higher, "E1", "input tok") == ["110", "210", "+100", "100–120", "200–220", "↑"]
    overlap = text(a, report(runs("E1", [True] * 3, [105, 115, 125])))
    assert cost_row(overlap, "E1", "input tok")[-1] == "~"
    single = text(a, report(runs("E1", [True], [500])))
    assert cost_row(single, "E1", "input tok")[-1] == "?"


def test_warns_when_the_comparison_is_not_fair():
    out = text(A, report(A["cases"], cassette="other", model="m2"))
    assert "different cassette" in out and "different model" in out
    assert "not a replay" in text(report(A["cases"], mode="record", cassette=None), A)


def test_old_result_files_without_versions_still_compare():
    old = {k: v for k, v in A.items() if k not in ("git", "fingerprint", "repeat")}
    old["cases"] = [{k: v for k, v in c.items() if k != "run"} for c in A["cases"]]
    out = text(old, B)
    assert "prompt unknown" in out


def test_main_reads_two_files(tmp_path, capsys):
    pa, pb = tmp_path / "a.json", tmp_path / "b.json"
    pa.write_text(json.dumps(A), "utf-8")
    pb.write_text(json.dumps(B), "utf-8")
    assert cmp.main([str(pa), str(pb)]) == 0
    assert "E1" in capsys.readouterr().out


# --- T12: only runs with complete data count (AC-16-1) -------------------------------------


def with_misses(results, misses, *, field=True):
    """Mark runs as having cassette misses; field=False mimics an old result file."""
    out = []
    for r, m in zip(results, misses, strict=True):
        r = {**r, "cassette_misses": m}
        if field:
            r["data_complete"] = m == 0
        out.append(r)
    return out


def test_luck_uses_only_runs_with_complete_data():
    a = report(runs("E1", [True] * 5))
    # B fails 4 runs, but each of them missed the cassette: no evidence against B
    b = report(with_misses(runs("E1", [True, False, False, False, False]), [0, 3, 3, 3, 3]))
    out = text(a, b)
    assert row_for(out, "E1", "passed") == ["5/5", "1/1", "="]  # not "▼ 4.8%"
    assert row_for(out, "E1", "count") is None
    assert row_for(out, "E1", "data_complete") == ["5/5", "1/5"]


def test_a_side_without_complete_runs_shows_a_dash():
    a = report(runs("E1", [True] * 3))
    b = report(with_misses(runs("E1", [False] * 3), [2, 2, 2]))
    out = text(a, b)
    assert row_for(out, "E1", "passed") == ["3/3", "-", "≠"]
    assert row_for(out, "E1", "data_complete") == ["3/3", "0/3"]
    assert "%" not in " ".join(row_for(out, "E1", "passed"))


def test_old_result_files_infer_completeness_from_misses():
    old = report(with_misses(runs("E4", [True, False, False]), [11, 0, 6], field=False))
    new = report(runs("E4", [True, True, True]))
    out = text(old, new)
    assert row_for(out, "E4", "data_complete") == ["1/3", "3/3"]
    assert row_for(out, "E4", "passed") == ["0/1", "3/3", "▲?", "25%"]


def test_overall_line_counts_complete_runs():
    b = report(with_misses(runs("E1", [True, False, True]), [0, 5, 0]))
    out = text(A, b)
    assert "overall passed: 2/3 → 2/2 · data complete 3/3 → 2/3" in out
    assert "left out of pass rates" in out  # the misses warning says what was done


def test_no_complete_run_on_a_side_hides_its_check_rows():
    a = report(with_misses(runs("E1", [True] * 3), [1, 1, 1]))
    b = report(runs("E1", [True] * 3))
    out = text(a, b)
    assert row_for(out, "E1", "count") is None  # no rate on A to compare with
    assert row_for(text(a, a), "E1", "passed") == ["-", "-"]  # not "=": nothing to compare


# --- T14: fixed candidate pools (ADR-009 §1) ---------------------------------------------


def pools_report(fingerprints, reviewed=False, cases=None):
    r = report(cases or A["cases"], mode="pools", cassette=None)
    r["pools"] = {
        c: {"fingerprint": fp, "items": 18, "labels_reviewed": reviewed}
        for c, fp in fingerprints.items()
    }
    return r


def test_pools_mode_is_not_warned_as_not_a_replay():
    same = pools_report({"E1": "f1", "E2": "f2"}, reviewed=True)
    out = text(same, same)
    assert "not a replay" not in out and "different candidate pools" not in out
    assert "different cassette" not in out


def test_warns_when_candidate_pools_differ():
    a = pools_report({"E1": "f1", "E2": "f2"}, reviewed=True)
    b = pools_report({"E1": "f1", "E2": "CHANGED"}, reviewed=True)
    out = text(a, b)
    assert "different candidate pools" in out and "E2" in out.split("candidate pools")[1]
    missing = pools_report({"E1": "f1"}, reviewed=True)
    assert "different candidate pools" in text(a, missing)


def test_warns_when_only_one_side_used_pools():
    out = text(A, pools_report({"E1": "f1", "E2": "f2"}))
    assert "fixed candidate pools on one side only" in out


def test_notes_unreviewed_pick_labels():
    out = text(pools_report({"E1": "f1"}), pools_report({"E1": "f1"}))
    assert "未审定" in out and "E1" in out
