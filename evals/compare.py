"""Compare two eval result files: what changed between them, and what that did.

Usage:
  .venv/bin/python evals/compare.py evals/runs/<before>.json evals/runs/<after>.json

Prints (1) what differs between the two runs (model, cassette, prompt parts, git
commit) with warnings when the comparison is not fair, (2) per case the pass rates
that changed, and (3) the mean duration, LLM calls and tokens per case.

Models give different answers to the same input, so a change can be luck. For pass
rates, the "luck" column is the chance of a gap at least this big if A and B were
equally good (Fisher's exact test); the change is marked ▲/▼ only when that chance is
under 5%, otherwise ▲?/▼? (≠ = applicable on one side only). For costs, each side's
lowest-highest value over its runs is shown; ↑/↓ only when the two ranges do not
overlap, ~ when they do, ? when a side has a single run. Rates and ranges come from
repeated runs (run_evals.py --repeat N): more runs can separate smaller changes.
"""

from __future__ import annotations

import argparse
import json
import sys
from math import comb
from pathlib import Path
from typing import Any

from run_evals import case_stats  # sibling script: same grouping as the eval report

from mercari_shopper.agent.fingerprint import changed_parts

COST_FIELDS = (  # (mean in case_stats, label, digits, per-run field)
    ("mean_duration_s", "duration s", 1, "duration_s"),
    ("mean_llm_calls", "llm calls", 1, "llm_calls"),
    ("mean_input_tokens", "input tok", 0, "input_tokens"),
    ("mean_output_tokens", "output tok", 0, "output_tokens"),
)
CLEAR = 0.05  # a pass-rate change counts as clear when luck explains it less than 1 in 20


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


def luck_chance(pass_a: int, n_a: int, pass_b: int, n_b: int) -> float:
    """Chance of a gap at least this big if both sides were equally good.

    Fisher's exact test, two-sided: given the total passes, every way to split them
    between A's and B's runs is equally likely; sum the splits no likelier than the
    observed one.
    """
    total_pass, total = pass_a + pass_b, n_a + n_b
    ways = comb(total, n_a)

    def chance(k: int) -> float:  # A gets k of the passes
        return comb(total_pass, k) * comb(total - total_pass, n_a - k) / ways

    observed = chance(pass_a)
    low, high = max(0, total_pass - n_b), min(n_a, total_pass)
    p = sum(c for k in range(low, high + 1) if (c := chance(k)) <= observed * (1 + 1e-9))
    return min(1.0, p)


def _luck_text(p: float) -> str:
    if p < 0.001:
        return "<0.1%"
    return f"{p * 100:.1f}%" if p < 0.1 else f"{p * 100:.0f}%"


def _mark(x: dict[str, int] | None, y: dict[str, int] | None) -> tuple[str, str]:
    """(mark, luck column) for one pass-rate row."""
    (_, ra), (_, rb) = _rate(x), _rate(y)
    if (ra is None) != (rb is None):
        return "≠", ""  # applicable on one side only (e.g. no recommendations to check)
    if ra is None or ra == rb:
        return "=", ""
    p = luck_chance(x["pass"], x["applicable"], y["pass"], y["applicable"])
    arrow = "▲" if rb > ra else "▼"
    return (arrow if p < CLEAR else f"{arrow}?"), _luck_text(p)


def _ranges(results: list[dict[str, Any]]) -> dict[str, dict[str, list[float]]]:
    """Per case and cost field: the values of every run."""
    out: dict[str, dict[str, list[float]]] = {}
    for r in results:
        per_case = out.setdefault(r["id"], {})
        for _, _, _, field in COST_FIELDS:
            per_case.setdefault(field, []).append(r.get(field, 0))
    return out


def _range_text(values: list[float], digits: int) -> str:
    return f"{min(values):.{digits}f}–{max(values):.{digits}f}"


def _range_mark(va: list[float], vb: list[float]) -> str:
    if len(va) < 2 or len(vb) < 2:
        return "?"  # a single run shows no wobble
    if min(vb) > max(va):
        return "↑"
    if max(vb) < min(va):
        return "↓"
    return "~"


def compare(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    sa, sb = case_stats(a["cases"]), case_stats(b["cases"])
    lines = [_describe("A", a), _describe("B", b), _version_line(a, b), *_warnings(a, b), ""]

    lines.append(
        "▲/▼ clear change · ▲?/▼? could be luck · luck: chance of a gap this big"
        " if A and B were equally good"
    )
    lines.append(f"{'case':<5} {'check':<28} {'A':>7} {'B':>7}       luck")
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
            (ta, _), (tb, _) = _rate(x), _rate(y)
            mark, luck = _mark(x, y)
            if n != "passed" and mark == "=":
                continue  # only changed checks are listed; "passed" always is
            lines.append(f"{case_id:<5} {n:<28} {ta:>7} {tb:>7} {mark:<3} {luck:>6}".rstrip())

    total = (
        sum(c["passed"] for c in sa.values()),
        sum(c["runs"] for c in sa.values()),
        sum(c["passed"] for c in sb.values()),
        sum(c["runs"] for c in sb.values()),
    )
    lines.append(f"overall passed: {total[0]}/{total[1]} → {total[2]}/{total[3]}")

    range_a, range_b = _ranges(a["cases"]), _ranges(b["cases"])
    lines += [
        "",
        "range: lowest–highest over the runs · ↑/↓ ranges do not overlap · ~ they overlap"
        " (within the wobble) · ? a side has a single run",
        f"{'case':<5} {'cost (mean per run)':<20} {'A':>9} {'B':>9} {'Δ':>9}"
        f" {'A range':>15} {'B range':>15}",
    ]
    for case_id in sorted(set(sa) & set(sb)):
        for key, label, digits, field in COST_FIELDS:
            va, vb = sa[case_id][key], sb[case_id][key]
            if va is None or vb is None:
                continue
            delta = round(vb - va, digits)
            fmt = f"{{:+.{digits}f}}"
            xa, xb = range_a[case_id][field], range_b[case_id][field]
            ta, tb = _range_text(xa, digits), _range_text(xb, digits)
            lines.append(
                f"{case_id:<5} {label:<20} {va:>9} {vb:>9} {fmt.format(delta):>9}"
                f" {ta:>15} {tb:>15} {_range_mark(xa, xb)}"
            )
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
