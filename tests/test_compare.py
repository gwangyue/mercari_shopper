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
    assert row_for(out, "E1", "passed") == ["1/2", "2/2", "▲"]
    assert row_for(out, "E1", "count") == ["1/2", "2/2", "▲"]
    assert row_for(out, "E2", "passed") == ["1/1", "0/1", "▼"]
    assert row_for(out, "E1", "reason_lang") is None  # unchanged checks are not listed
    assert "overall" in out and "2/3 → 2/3" in out


def test_reports_cost_changes():
    out = text(A, B)
    assert "E1" in out and "+4.0" in out  # mean duration 10.0 -> 14.0
    assert "+2000" in out  # E2 input tokens 1000 -> 3000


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
