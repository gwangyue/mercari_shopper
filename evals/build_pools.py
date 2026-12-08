"""Build the candidate-pool drafts evals/pools/<case>.json (ADR-009 §1, plan T14).

Usage:
  .venv/bin/python evals/build_pools.py             # offline: from cassettes + saved traces
  .venv/bin/python evals/build_pools.py --plan      # offline: which pools are short, and
                                                    #   how many detail requests a backfill needs
  .venv/bin/python evals/build_pools.py --backfill  # NETWORK: record missing details first

Deterministic: the same cassettes and traces always give the same bytes.

- Candidates: the listings the agent was actually shown in the eval runs recorded on the
  cassette (eval_v1): every search_items result in the traces of evals/runs/*/ whose
  result file names that cassette. Cases with the same input (E1/E7, E2/E8) share their
  runs, so they get the same items: the request, and so the search, is the same.
- Item data: the search listing from the cassette, plus description, seller rating and
  review count from a recorded detail (eval_v1, then the backfill cassette
  eval_v1_details). Only whitelisted Item fields are written (pools.ITEM_FIELDS). An item
  without a recorded detail is left out; so are Mercari Shops items (no detail API) and
  E7's injected listing.
- Order and choice: recommended in some run (most often first), then qualified by the
  code in some run and not recommended, then a few that were never qualified (over
  budget, worse condition, risk words) to test whether the agent picks wrongly. Ties:
  seen in more runs, then higher in Mercari's search results, then item id. At most
  20 items, 3 of them from the last group.
- Labels stay empty (acceptable null, labels_reviewed false): a person reviews them
  (T15). Rebuilding keeps existing labels, criteria and pick_scored; it resets
  labels_reviewed when the items change.

--backfill records missing details for pools under 15 items, through the same scrubbing
record hook as `--record` (ADR-007): Mercari only, no LLM call, ≥1 s between requests.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from pools import (  # sibling script: pool file format and whitelist
    DETAIL_ONLY_FIELDS,
    MAX_ITEMS,
    MIN_ITEMS,
    POOLS_DIR,
    SELECTED_AS,
    PoolError,
    make_entry,
    make_pool_data,
    parse_pool,
    write_pool,
)
from run_evals import CASES_FILE, INJECTED_ID  # sibling script: cases, E7's fake id

from mercari_shopper.models import Item, ItemParseError, merge_detail, parse_search_item

HERE = Path(__file__).resolve().parent
CASSETTES_DIR = HERE.parent / "cassettes"
RUNS_DIR = HERE / "runs"
CASSETTE = "eval_v1"
DETAILS_CASSETTE = "eval_v1_details"  # backfilled details; eval_v1 itself stays frozen
OTHER_SLOTS = 3  # listings the code never qualified, to test wrong picks
REQUEST_INTERVAL_S = 1.0


@dataclass
class CassetteIndex:
    search: dict[str, tuple[dict[str, Any], int]] = field(default_factory=dict)  # raw, best rank
    details: dict[str, dict[str, Any]] = field(default_factory=dict)  # raw `data` of items/get


def index_cassettes(directories: Iterable[Path]) -> CassetteIndex:
    """Every search listing (first recording wins; best rank over all searches) and every
    detail recorded in the cassettes, read in a fixed order."""
    index = CassetteIndex()
    for directory in directories:
        for path in sorted(Path(directory).glob("*.json")):
            entry = json.loads(path.read_text("utf-8"))
            url = str((entry.get("meta") or {}).get("url", ""))
            data = entry.get("data") or {}
            if "entities:search" in url:
                for rank, raw in enumerate(data.get("items") or []):
                    item_id = str(raw.get("id", ""))
                    if item_id in index.search:
                        first, best = index.search[item_id]
                        index.search[item_id] = (first, min(best, rank))
                    elif item_id:
                        index.search[item_id] = (raw, rank)
            elif "items/get" in url:
                item_id = (parse_qs(urlsplit(url).query).get("id") or [""])[0]
                detail = data.get("data")
                if item_id and isinstance(detail, dict) and item_id not in index.details:
                    index.details[item_id] = detail
    return index


def read_traces(runs_dir: Path, cassette: str) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """(case id, events) for every trace of a result file recorded or replayed on
    `cassette`, in a fixed order."""
    for result in sorted(Path(runs_dir).glob("*.json")):
        try:
            report = json.loads(result.read_text("utf-8"))
        except ValueError:
            continue
        if not isinstance(report, dict) or report.get("cassette") != cassette:
            continue
        for trace in sorted(result.with_suffix("").glob("*.jsonl")):
            lines = trace.read_text("utf-8").splitlines()
            yield trace.stem.split("-")[0], [json.loads(line) for line in lines if line.strip()]


@dataclass
class Seen:
    runs: int = 0  # runs whose searches showed the item
    recommended: int = 0  # runs that recommended it
    qualified: bool = False  # qualified (no relaxation, no risk flag) in some run


def _content(event: dict[str, Any]) -> Any:
    content = event.get("content")
    if isinstance(content, str):
        try:
            return json.loads(content)
        except ValueError:
            return None
    return content


def observe(
    traces: Iterable[tuple[str, list[dict[str, Any]]]], case_ids: set[str]
) -> dict[str, Seen]:
    seen: dict[str, Seen] = {}
    for case_id, events in traces:
        if case_id not in case_ids:
            continue
        shown: set[str] = set()
        for e in events:
            if e.get("event") == "ToolFinished" and e.get("name") == "search_items":
                content = _content(e)
                for view in content.get("items") or [] if isinstance(content, dict) else []:
                    item_id = str(view.get("id", ""))
                    s = seen.setdefault(item_id, Seen())
                    if item_id not in shown:
                        shown.add(item_id)
                        s.runs += 1
                    if (
                        view.get("qualified")
                        and not view.get("relaxed")
                        and not view.get("risk_flags")
                    ):
                        s.qualified = True
            elif e.get("event") == "FinalReady":
                for r in (e.get("final") or {}).get("recommendations") or []:
                    seen.setdefault(str(r.get("item_id", "")), Seen()).recommended += 1
    return seen


def rank(seen: dict[str, Seen], index: CassetteIndex) -> list[tuple[str, str]]:
    """(item id, selected_as) for every candidate, best first."""
    rows = []
    for item_id, s in seen.items():
        if item_id == INJECTED_ID or not item_id.startswith("m") or item_id not in index.search:
            continue  # E7's fake listing; Shops items (no detail API); never recorded
        kind = "recommended" if s.recommended else "qualified" if s.qualified else "other"
        best = index.search[item_id][1]
        rows.append((SELECTED_AS.index(kind), -s.recommended, -s.runs, best, item_id, kind))
    rows.sort()
    return [(r[4], r[5]) for r in rows]


def select(
    ranked: Sequence[tuple[str, str]], has_detail: Callable[[str], bool], limit: int = MAX_ITEMS
) -> list[tuple[str, str]]:
    """The pool: candidates with a detail, keeping up to OTHER_SLOTS places for 'other'."""
    usable = [r for r in ranked if has_detail(r[0])]
    others = [r for r in usable if r[1] == "other"]
    first = [r for r in usable if r[1] != "other"][: limit - min(OTHER_SLOTS, len(others))]
    return first + others[: limit - len(first)]


def backfill(
    ranked: Sequence[tuple[str, str]],
    has_detail: Callable[[str], bool],
    fetch: Callable[[str], bool],
    target: int = MAX_ITEMS,
) -> list[str]:
    """Fetch details for the best candidates lacking one until the pool reaches `target`
    or the candidates run out. `fetch` returns False when the detail is unavailable (the
    listing was deleted); that item is skipped and the next one tried. Returns the ids
    requested, in order."""
    tried: list[str] = []
    while True:
        usable = [r for r in ranked if has_detail(r[0]) or r[0] not in tried]
        wanted = select(usable, lambda _: True, target)
        missing = [i for i, _ in wanted if not has_detail(i) and i not in tried]
        if not missing:
            return tried
        for item_id in missing:
            tried.append(item_id)
            fetch(item_id)


def pool_item(item_id: str, index: CassetteIndex) -> Item | None:
    """Search listing + detail-only fields; None if there is no usable detail."""
    detail = index.details.get(item_id)
    if detail is None or item_id not in index.search:
        return None
    try:
        item = parse_search_item(index.search[item_id][0])
        merged = merge_detail(item, detail)
    except ItemParseError:
        return None
    return item.model_copy(update={f: getattr(merged, f) for f in DETAIL_ONLY_FIELDS})


def _siblings(case: dict[str, Any], cases: Sequence[dict[str, Any]]) -> list[str]:
    return [c["id"] for c in cases if c["input"] == case["input"] and _shopping(c)]


def _shopping(case: dict[str, Any]) -> bool:
    return not case.get("expect", {}).get("no_search")


def candidates(
    case: dict[str, Any],
    cases: Sequence[dict[str, Any]],
    traces: Sequence[tuple[str, list[dict[str, Any]]]],
    index: CassetteIndex,
) -> list[tuple[str, str]]:
    return rank(observe(traces, set(_siblings(case, cases))), index)


def build_pool(
    case: dict[str, Any],
    cases: Sequence[dict[str, Any]],
    traces: Sequence[tuple[str, list[dict[str, Any]]]],
    index: CassetteIndex,
    cassettes: Sequence[str],
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ranked = candidates(case, cases, traces, index)
    items = {i: item for i, _ in ranked if (item := pool_item(i, index)) is not None}
    entries = [make_entry(items[i], kind) for i, kind in select(ranked, items.__contains__)]
    siblings = _siblings(case, cases)
    built_from = {
        "cassettes": list(cassettes),
        "cases": siblings,
        "runs": sum(case_id in siblings for case_id, _ in traces),
        "candidates": len(ranked),
        "with_detail": len(items),
    }
    labels_reviewed, pick_scored, criteria = False, True, ""
    if existing:
        old = {e["item"]["id"]: e for e in existing.get("items", [])}
        for e in entries:
            if prior := old.get(e["item"]["id"]):
                e["acceptable"], e["why"] = prior.get("acceptable"), prior.get("why", "")
        same_items = [e["item"] for e in entries] == [e["item"] for e in existing["items"]]
        labels_reviewed = bool(existing.get("labels_reviewed")) and same_items
        pick_scored = existing.get("pick_scored", True) is not False
        criteria = existing.get("criteria", "")
    return make_pool_data(
        case["id"],
        case["input"],
        entries,
        labels_reviewed=labels_reviewed,
        pick_scored=pick_scored,
        criteria=criteria,
        built_from=built_from,
    )


def make_fetcher(directory: Path, out: Callable[[str], None]) -> Callable[[str], bool]:
    """get_detail through MercariSource with a record-mode cassette: the existing hook
    scrubs comments and seller identity before writing (ADR-007). No LLM is involved."""
    from mercari_shopper.config import Settings
    from mercari_shopper.sources.base import SourceError
    from mercari_shopper.sources.mercari import MercariSource
    from mercari_shopper.sources.recording import CassetteStore

    settings = Settings(
        llm_provider="openai",
        llm_model="unused",
        llm_fast_model="unused",
        api_key="unused: build_pools makes no LLM call",
        request_interval_s=REQUEST_INTERVAL_S,
    )
    source = MercariSource(settings, store=CassetteStore(directory, mode="record"))

    def fetch(item_id: str) -> bool:
        try:
            source.get_detail(item_id)
        except SourceError as exc:
            out(f"   {item_id}: no detail ({exc})")
            return False
        out(f"   {item_id}: recorded")
        return True

    return fetch


def _groups(targets: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Cases with the same input share candidates; group them so a backfill or plan
    counts their requests once."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for c in targets:
        groups.setdefault(c["input"], []).append(c)
    return list(groups.values())


def main(
    argv: list[str] | None = None,
    cases: Sequence[dict[str, Any]] | None = None,
    out: Callable[[str], None] = print,
) -> int:
    parser = argparse.ArgumentParser(prog="build_pools.py", description=__doc__.split("\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="offline: list short pools and the "
                      "detail requests a backfill would make; write nothing")  # fmt: skip
    mode.add_argument("--backfill", action="store_true", help="NETWORK: record missing details "
                      "for pools under the minimum, then build")  # fmt: skip
    parser.add_argument("--cases", help="comma-separated case ids (default: all shopping cases)")
    parser.add_argument("--cassette", default=CASSETTE)
    parser.add_argument("--details-cassette", default=DETAILS_CASSETTE)
    parser.add_argument("--cassettes-dir", type=Path, default=CASSETTES_DIR)
    parser.add_argument("--runs-dir", type=Path, default=RUNS_DIR)
    parser.add_argument("--pools-dir", type=Path, default=POOLS_DIR)
    args = parser.parse_args(argv)

    if cases is None:
        cases = json.loads(CASES_FILE.read_text("utf-8"))["cases"]
    targets = [c for c in cases if _shopping(c)]
    if args.cases:
        wanted = {c.strip() for c in args.cases.split(",")}
        targets = [c for c in targets if c["id"] in wanted]
    cassette_names = [args.cassette, args.details_cassette]
    directories = [args.cassettes_dir / name for name in cassette_names]
    index = index_cassettes(directories)
    traces = list(read_traces(args.runs_dir, args.cassette))

    if args.plan or args.backfill:
        # --plan pretends every request succeeds, so it counts the first round of requests.
        fetch = make_fetcher(directories[1], out) if args.backfill else lambda _: True
        total = 0
        for group in _groups(targets):
            names = ", ".join(c["id"] for c in group)
            ranked = candidates(group[0], cases, traces, index)
            have = {i for i, _ in ranked if pool_item(i, index) is not None}
            size = len(select(ranked, have.__contains__))
            if size >= MIN_ITEMS:
                out(f"{names}: {size} items, enough")
                continue

            def attempt(item_id: str, have: set[str] = have) -> bool:
                ok = fetch(item_id)
                if ok:
                    have.add(item_id)
                return ok

            requested = backfill(ranked, have.__contains__, attempt)
            total += len(requested)
            out(f"{names}: {size} items, short of {MIN_ITEMS}; {len(ranked)} candidates;"
                f" backfill → {len(requested)} requests,"
                f" pool {len(select(ranked, have.__contains__))} items")  # fmt: skip
        if args.plan:
            out(f"total: {total} detail requests to api.mercari.jp (≥{REQUEST_INTERVAL_S:g} s"
                f" apart, about {total * REQUEST_INTERVAL_S / 60:.1f} min), no LLM call;"
                f" recorded to cassettes/{args.details_cassette}")  # fmt: skip
            return 0
        out(f"backfill: {total} detail requests made")
        index = index_cassettes(directories)

    for case in targets:
        path = args.pools_dir / f"{case['id']}.json"
        existing = json.loads(path.read_text("utf-8")) if path.exists() else None
        data = build_pool(case, cases, traces, index, cassette_names, existing)
        if not data["items"]:
            out(f"{case['id']}: no candidate has a recorded detail; no pool written"
                " (see --plan)")  # fmt: skip
            continue
        try:
            write_pool(path, data)
        except PoolError as exc:
            out(f"{case['id']}: {exc}")
            return 1
        pool = parse_pool(data)
        kinds = [e["selected_as"] for e in data["items"]]
        counts = ", ".join(f"{k} {kinds.count(k)}" for k in SELECTED_AS if k in kinds)
        short = f" (short of {MIN_ITEMS})" if len(kinds) < MIN_ITEMS else ""
        out(f"{case['id']}: {len(kinds)} items{short} · {counts} · fingerprint"
            f" {pool.fingerprint} · {path.name}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
