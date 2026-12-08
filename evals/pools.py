"""Fixed candidate pools for the pick layer of the evals (ADR-009 §1, FR-16 AC-16-2).

A pool file evals/pools/<case>.json freezes the listings one case sees, so every run
of that case gets exactly the same candidates whatever keywords the agent chooses:

  {"case": "E1", "input": "...", "labels_reviewed": false, "pick_scored": true,
   "criteria": "", "built_from": {...},
   "items": [{"item": {<Item fields>}, "selected_as": "recommended",
              "acceptable": null, "why": ""}, ...]}

- `item` holds only the Item fields (search view + description, seller rating and
  review count): no comments, seller nickname or avatar (AC-15-3). Loading rejects
  any other key.
- `acceptable` / `why` are the human labels (AC-16-3). They count only once a person
  has reviewed them and set `labels_reviewed` to true; until then the pick layer is
  reported as 未审定 (not reviewed) and stays out of pass rates.
- `pick_scored: false` (E4) says the request is too vague to label: no item carries a
  label and the pick layer is never scored (不判分), reviewed or not (T15).
- The fingerprint hashes the items and labels, so result files built on different
  pools are never compared silently (evals/compare.py warns).

`FixedPoolSource` plugs into the CLI's `execute()` through the SearchSource protocol:
search() ignores keywords and filters and returns the whole pool; get_detail() serves
the stored detail. It never builds a MercariSource, so it makes no network request.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mercari_shopper.models import Item
from mercari_shopper.sources.base import DetailUnavailable, SearchPage, SearchQuery

HERE = Path(__file__).resolve().parent
POOLS_DIR = HERE / "pools"
MIN_ITEMS, MAX_ITEMS = 15, 20  # AC-16-2
ITEM_FIELDS = tuple(Item.model_fields)  # the whitelist: what the agent can ever see
DETAIL_ONLY_FIELDS = ("description", "seller_rating", "seller_review_count")
ENTRY_FIELDS = ("item", "selected_as", "acceptable", "why")
FILE_FIELDS = (
    "case",
    "input",
    "labels_reviewed",
    "pick_scored",
    "criteria",
    "built_from",
    "items",
)
SELECTED_AS = ("recommended", "qualified", "other")


class PoolError(ValueError):
    """A pool file is malformed, holds non-whitelisted fields, or has incomplete labels."""


@dataclass(frozen=True)
class Pool:
    case: str
    items: tuple[Item, ...]  # detailed items, in file order
    labels: dict[str, bool | None]  # item id -> acceptable (None = not labelled)
    labels_reviewed: bool
    fingerprint: str
    pick_scored: bool = True  # False: too vague to label (E4), the pick is never scored

    @property
    def acceptable_ids(self) -> set[str]:
        return {item_id for item_id, ok in self.labels.items() if ok is True}


def make_entry(
    item: Item, selected_as: str, acceptable: bool | None = None, why: str = ""
) -> dict[str, Any]:
    if selected_as not in SELECTED_AS:
        raise ValueError(f"selected_as must be one of {SELECTED_AS}, got {selected_as!r}")
    return {
        "item": item.model_dump(include=set(ITEM_FIELDS)),
        "selected_as": selected_as,
        "acceptable": acceptable,
        "why": why,
    }


def make_pool_data(
    case: str,
    input_text: str,
    entries: Sequence[dict[str, Any]],
    *,
    labels_reviewed: bool = False,
    pick_scored: bool = True,
    criteria: str = "",
    built_from: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "case": case,
        "input": input_text,
        "labels_reviewed": labels_reviewed,
        "pick_scored": pick_scored,
        "criteria": criteria,
        "built_from": built_from or {},
        "items": list(entries),
    }


def pool_fingerprint(data: dict[str, Any]) -> str:
    """Hash of the item data, the labels and the review and scoring flags (not of
    `selected_as` or `built_from`, which only say how the draft was made)."""
    payload = {
        "labels_reviewed": bool(data.get("labels_reviewed")),
        "pick_scored": data.get("pick_scored", True) is not False,
        "items": [
            {"item": e.get("item"), "acceptable": e.get("acceptable"), "why": e.get("why", "")}
            for e in data.get("items", [])
        ],
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _unexpected(keys: Iterable[str], allowed: Sequence[str]) -> list[str]:
    return sorted(set(keys) - set(allowed))


def parse_pool(data: dict[str, Any], where: str = "pool") -> Pool:
    """Validate pool data (whitelisted keys, labels) and build a Pool."""
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise PoolError(f"{where}: expected an object with an 'items' list")
    if extra := _unexpected(data, FILE_FIELDS):
        raise PoolError(f"{where}: unexpected top-level fields {extra}")
    reviewed = data.get("labels_reviewed") is True
    scored = data.get("pick_scored", True)
    if scored not in (True, False):
        raise PoolError(f"{where}: pick_scored must be true or false")
    items: list[Item] = []
    labels: dict[str, bool | None] = {}
    for n, entry in enumerate(data["items"]):
        if not isinstance(entry, dict) or not isinstance(entry.get("item"), dict):
            raise PoolError(f"{where}: items[{n}] needs an 'item' object")
        if extra := _unexpected(entry, ENTRY_FIELDS):
            raise PoolError(f"{where}: items[{n}] has unexpected fields {extra}")
        if extra := _unexpected(entry["item"], ITEM_FIELDS):
            raise PoolError(f"{where}: items[{n}].item has non-whitelisted fields {extra}")
        try:
            item = Item(**entry["item"])
        except ValueError as exc:
            raise PoolError(f"{where}: items[{n}].item is not a valid Item ({exc})") from exc
        if item.id in labels:
            raise PoolError(f"{where}: item {item.id} appears twice")
        acceptable = entry.get("acceptable")
        if acceptable not in (True, False, None):
            raise PoolError(f"{where}: {item.id}: acceptable must be true, false or null")
        if not scored and acceptable is not None:
            raise PoolError(f"{where}: pick_scored is false but {item.id} has a label")
        if reviewed and scored:
            if acceptable is None:
                raise PoolError(f"{where}: labels_reviewed is true but {item.id} has no label")
            if not str(entry.get("why") or "").strip():
                raise PoolError(f"{where}: {item.id} needs a one-line 'why' for its label")
        items.append(item)
        labels[item.id] = acceptable
    return Pool(
        case=str(data.get("case") or ""),
        items=tuple(items),
        labels=labels,
        labels_reviewed=reviewed,
        fingerprint=pool_fingerprint(data),
        pick_scored=scored,
    )


def load_pool(path: Path) -> Pool:
    try:
        data = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise PoolError(f"{path}: cannot read pool file ({exc})") from exc
    return parse_pool(data, where=str(path))


def load_pools(case_ids: Iterable[str], directory: Path = POOLS_DIR) -> dict[str, Pool]:
    """The pools that exist among `case_ids` (callers decide whether a missing one is OK)."""
    pools = {}
    for case_id in case_ids:
        path = Path(directory) / f"{case_id}.json"
        if path.exists():
            pools[case_id] = load_pool(path)
    return pools


def empty_pool(case_id: str) -> Pool:
    """For a case without a pool (E5): searches find nothing, still with no network."""
    return parse_pool(make_pool_data(case_id, "", []))


def dumps_pool(data: dict[str, Any]) -> str:
    """The one on-disk format, so rebuilding identical data gives identical bytes."""
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def write_pool(path: Path, data: dict[str, Any]) -> None:
    parse_pool(data, where=str(path))  # never write a file that would not load
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps_pool(data), "utf-8")


def search_view(item: Item) -> Item:
    """What a search hit carries: the detail-only fields are not known yet."""
    return item.model_copy(update=dict.fromkeys(DETAIL_ONLY_FIELDS))


class FixedPoolSource:
    """SearchSource over one frozen pool (ADR-009 §1).

    search() ignores the keyword, price, condition and sort: filtering would bring back
    the run-to-run differences the pool exists to remove (E1's condition 1-3 vs 2-3
    split). Qualification against the user's own request still happens in the agent's
    CandidatePool, as in a real run.
    """

    def __init__(self, pool: Pool) -> None:
        self.pool = pool
        self.name = f"pool:{pool.case}"
        self._page = SearchPage(
            items=[search_view(i) for i in pool.items], total_found=len(pool.items)
        )
        self._details = {i.id: i for i in pool.items}

    def search(self, q: SearchQuery) -> SearchPage:
        return SearchPage(items=list(self._page.items), total_found=self._page.total_found)

    def get_detail(self, item_id: str) -> Item:
        try:
            return self._details[item_id]
        except KeyError:
            raise DetailUnavailable(
                f"item {item_id} is not in the fixed candidate pool of {self.pool.case}"
            ) from None
