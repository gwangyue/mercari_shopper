"""Compare two eval result files: what changed between them, and what that did.

Usage:
  .venv/bin/python evals/compare.py evals/runs/<before>.json evals/runs/<after>.json

Prints (1) what differs between the two runs (model, cassette, prompt parts, git
commit) with warnings when the comparison is not fair, (2) per case the pass rates
that changed (▲ better, ▼ worse, ≠ applicable on one side only; the "passed" row is
always shown), and (3) the mean
duration, LLM calls and tokens per case. Rates come from repeated runs
(run_evals.py --repeat N); with a single run each rate is 0/1 or 1/1, i.e. luck.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from run_evals import case_stats  # sibling script: same grouping as the eval report

from mercari_shopper.agent.fingerprint import changed_parts

COST_FIELDS = (
    ("mean_duration_s", "duration s", 1),
    ("mean_llm_calls", "llm calls", 1),
    ("mean_input_tokens", "input tok", 0),
    ("mean_output_tokens", "output tok", 0),
)


def _describe(name: str, r: dict[str, Any]) -> str:
    git = r.get("git") or {}
    commit = (git.get("commit") or "?")[:7]
    if not git:
        dirty = "unknown"
    else:
        dirty = f"+{len(git['dirty'])} uncommitted" if git.get("dirty") else "clean"
    sha = (r.get("fingerprint") or {}).get("sha", "?")
    mode = r.get("http_mode", "?")
    cassette = f" {r['cassette']}" if r.get("cassette") else ""
    return (
        f"{name}: {r.get('provider')}/{r.get('model')} · {mode}{cassette} · "
        f"repeat {r.get('repeat', 1)} · git {commit} ({dirty}) · prompt {sha}"
    )


def _warnings(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    out = []
    for label, r in (("A", a), ("B", b)):
        if r.get("http_mode") != "replay":
            out.append(f"warning: {label} is not a replay; Mercari data may differ between runs")
    if a.get("cassette") != b.get("cassette"):
        out.append("warning: different cassette; the runs did not see the same Mercari data")
    if (a.get("model"), a.get("fast_model")) != (b.get("model"), b.get("fast_model")):
        out.append("warning: different model; changes are not only from prompts or code")
    for label, r in (("A", a), ("B", b)):
        if "fingerprint" not in r:
            out.append(f"note: {label} is an older result file; its tokens exclude the gate call")
    misses = sum(c.get("cassette_misses", 0) for c in a["cases"] + b["cases"])
    if misses:
        out.append(f"warning: {misses} cassette misses; affected cases saw incomplete data")
    return out


def _version_line(a: dict[str, Any], b: dict[str, Any]) -> str:
    parts = changed_parts(a.get("fingerprint"), b.get("fingerprint"))
    if parts is None:
        prompt = "prompt unknown (a result file predates fingerprints)"
    elif parts:
        prompt = f"prompt changed: {', '.join(parts)}"
    else:
        prompt = "prompt identical"
    ga, gb = a.get("git") or {}, b.get("git") or {}
    same_code = ga.get("commit") and ga.get("commit") == gb.get("commit")
    code = (
        "same commit"
        if same_code and not ga.get("dirty") and not gb.get("dirty")
        else ("code may differ (different commit or uncommitted changes)")
    )
    return f"{prompt} · {code}"


def _rate(stat: dict[str, int] | None) -> tuple[str, float | None]:
    if not stat or not stat["applicable"]:
        return "-", None
    return f"{stat['pass']}/{stat['applicable']}", stat["pass"] / stat["applicable"]


def _mark(ra: float | None, rb: float | None) -> str:
    if (ra is None) != (rb is None):
        return "≠"  # applicable on one side only (e.g. no recommendations to check)
    if ra is None or ra == rb:
        return "="
    return "▲" if rb > ra else "▼"


def compare(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    sa, sb = case_stats(a["cases"]), case_stats(b["cases"])
    lines = [_describe("A", a), _describe("B", b), _version_line(a, b), *_warnings(a, b), ""]

    lines.append(f"{'case':<5} {'check':<28} {'A':>7} {'B':>7}")
    for case_id in sorted(set(sa) | set(sb)):
        ca, cb = sa.get(case_id), sb.get(case_id)
        pa = {"pass": ca["passed"], "applicable": ca["runs"]} if ca else None
        pb = {"pass": cb["passed"], "applicable": cb["runs"]} if cb else None
        rows = [("passed", pa, pb)]
        names = dict.fromkeys([*(ca or {}).get("checks", {}), *(cb or {}).get("checks", {})])
        for n in names:
            rows.append(
                (n, (ca or {}).get("checks", {}).get(n), (cb or {}).get("checks", {}).get(n))
            )
        for n, x, y in rows:
            (ta, ra), (tb, rb) = _rate(x), _rate(y)
            if n != "passed" and _mark(ra, rb) == "=":
                continue  # only changed checks are listed; "passed" always is
            lines.append(f"{case_id:<5} {n:<28} {ta:>7} {tb:>7} {_mark(ra, rb)}")

    total = (
        sum(c["passed"] for c in sa.values()),
        sum(c["runs"] for c in sa.values()),
        sum(c["passed"] for c in sb.values()),
        sum(c["runs"] for c in sb.values()),
    )
    lines.append(f"overall passed: {total[0]}/{total[1]} → {total[2]}/{total[3]}")

    lines += ["", f"{'case':<5} {'cost (mean per run)':<20} {'A':>9} {'B':>9} {'Δ':>9}"]
    for case_id in sorted(set(sa) & set(sb)):
        for key, label, digits in COST_FIELDS:
            va, vb = sa[case_id][key], sb[case_id][key]
            if va is None or vb is None:
                continue
            delta = round(vb - va, digits)
            fmt = f"{{:+.{digits}f}}"
            lines.append(f"{case_id:<5} {label:<20} {va:>9} {vb:>9} {fmt.format(delta):>9}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="compare.py", description=__doc__.split("\n")[0])
    parser.add_argument("before", type=Path, help="result file A (evals/runs/*.json)")
    parser.add_argument("after", type=Path, help="result file B")
    args = parser.parse_args(argv)
    a, b = (json.loads(p.read_text("utf-8")) for p in (args.before, args.after))
    print("\n".join(compare(a, b)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
