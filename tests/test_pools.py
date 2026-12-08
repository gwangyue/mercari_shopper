"""T14: fixed candidate pools (evals/pools.py, evals/build_pools.py; AC-16-2, ADR-009 §1)."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest
from factories import make_item

from mercari_shopper.sources.base import DetailUnavailable, SearchQuery

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))  # the eval scripts import each other as siblings
pl = importlib.import_module("pools")
bp = importlib.import_module("build_pools")

SHOPPING_CASES = ("E1", "E2", "E3", "E4", "E6", "E7", "E8", "E9")
# Other users' data that must never reach a pool file (same list as AC-15-3, plus the
# seller object that holds it).
FORBIDDEN_KEYS = {"comments", "seller", "photo_url", "photo_thumbnail_url", "nickname"}


def detailed(item_id, **kw):
    kw.setdefault("description", f"desc {item_id}")
    kw.setdefault("seller_rating", 0.98)
    kw.setdefault("seller_review_count", 120)
    return make_item(item_id, **kw)


def pool_data(items, labels=None, reviewed=False, case="E1"):
    labels = labels or {}
    entries = [pl.make_entry(i, "qualified", *labels.get(i.id, (None, ""))) for i in items]
    return pl.make_pool_data(case, "input", entries, labels_reviewed=reviewed)


def make_pool(n=3, **kw):
    items = [detailed(f"m{i}", price=3000 + i, condition_id=2) for i in range(n)]
    return pl.parse_pool(pool_data(items, **kw))


# --- FixedPoolSource -------------------------------------------------------------------


def test_search_returns_the_whole_pool_whatever_the_query():
    source = pl.FixedPoolSource(make_pool(3))
    queries = [
        SearchQuery(keyword="プロコン"),
        SearchQuery(keyword="something else", price_max=100, condition_ids=(1,)),
        SearchQuery(keyword="x", price_min=99999, sort="price_asc"),
    ]
    pages = [source.search(q) for q in queries]
    assert all(p == pages[0] for p in pages)  # identical every time
    assert [i.id for i in pages[0].items] == ["m0", "m1", "m2"]
    assert pages[0].total_found == 3


def test_search_shows_the_search_view_and_detail_adds_the_rest():
    source = pl.FixedPoolSource(make_pool(2))
    hit = source.search(SearchQuery(keyword="k")).items[0]
    assert hit.description is None and hit.seller_rating is None
    assert hit.seller_review_count is None
    detail = source.get_detail("m0")
    assert detail.description == "desc m0" and detail.seller_review_count == 120
    assert detail.price == hit.price and detail.condition == hit.condition


def test_detail_outside_the_pool_is_unavailable():
    source = pl.FixedPoolSource(make_pool(2))
    with pytest.raises(DetailUnavailable, match="m999"):
        source.get_detail("m999")


def test_empty_pool_serves_nothing():
    source = pl.FixedPoolSource(pl.empty_pool("E5"))
    assert source.search(SearchQuery(keyword="k")).items == []


# --- pool files ------------------------------------------------------------------------


def test_fingerprint_changes_with_an_item_or_a_label():
    items = [detailed("m1", price=3000), detailed("m2", price=4000)]
    base = pl.pool_fingerprint(pool_data(items))
    assert base == pl.pool_fingerprint(pool_data(items))  # stable
    changed_item = [detailed("m1", price=3001), items[1]]
    assert pl.pool_fingerprint(pool_data(changed_item)) != base
    labelled = pool_data(items, labels={"m2": (False, "a case, not a phone")})
    assert pl.pool_fingerprint(labelled) != base
    why_changed = pool_data(items, labels={"m2": (False, "accessory")})
    assert pl.pool_fingerprint(why_changed) != pl.pool_fingerprint(labelled)
    assert pl.pool_fingerprint(pool_data(items, reviewed=True)) != base


def test_fingerprint_ignores_why_an_item_was_selected():
    data = pool_data([detailed("m1")])
    other = json.loads(json.dumps(data))
    other["items"][0]["selected_as"] = "other"
    assert pl.pool_fingerprint(other) == pl.pool_fingerprint(data)


def test_round_trip_through_a_file(tmp_path):
    data = pool_data([detailed("m1"), detailed("m2")])
    path = tmp_path / "E1.json"
    pl.write_pool(path, data)
    pool = pl.load_pool(path)
    assert [i.id for i in pool.items] == ["m1", "m2"]
    assert pool.fingerprint == pl.pool_fingerprint(data)
    assert pool.labels_reviewed is False and pool.labels == {"m1": None, "m2": None}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["items"][0]["item"].update(seller={"name": "nick"}),
        lambda d: d["items"][0].update(comments=[{"message": "hi"}]),
        lambda d: d.update(raw={"x": 1}),
    ],
)
def test_loading_rejects_fields_outside_the_whitelist(mutate):
    data = pool_data([detailed("m1")])
    mutate(data)
    with pytest.raises(pl.PoolError):
        pl.parse_pool(data)


def test_a_reviewed_pool_needs_every_label():
    items = [detailed("m1"), detailed("m2")]
    with pytest.raises(pl.PoolError, match="m2"):
        pl.parse_pool(pool_data(items, labels={"m1": (True, "fits")}, reviewed=True))
    with pytest.raises(pl.PoolError, match="why"):
        pl.parse_pool(
            pool_data(items, labels={"m1": (True, "fits"), "m2": (False, " ")}, reviewed=True)
        )
    pool = pl.parse_pool(
        pool_data(items, labels={"m1": (True, "fits"), "m2": (False, "a case")}, reviewed=True)
    )
    assert pool.acceptable_ids == {"m1"}


def test_an_unscored_pool_takes_no_labels():
    items = [detailed("m1"), detailed("m2")]
    data = pool_data(items, reviewed=True)
    data["pick_scored"] = False
    pool = pl.parse_pool(data)  # reviewed, yet no label is needed
    assert pool.pick_scored is False and pool.acceptable_ids == set()
    labelled = pool_data(items, labels={"m1": (True, "a gift")}, reviewed=True)
    labelled["pick_scored"] = False
    with pytest.raises(pl.PoolError, match="pick_scored"):
        pl.parse_pool(labelled)
    data["pick_scored"] = "no"
    with pytest.raises(pl.PoolError, match="pick_scored"):
        pl.parse_pool(data)


def test_fingerprint_changes_when_the_pick_is_no_longer_scored():
    data = pool_data([detailed("m1")])
    unscored = {**data, "pick_scored": False}
    assert pl.pool_fingerprint(unscored) != pl.pool_fingerprint(data)
    legacy = {k: v for k, v in data.items() if k != "pick_scored"}  # T14 files
    assert pl.pool_fingerprint(legacy) == pl.pool_fingerprint(data)
    assert pl.parse_pool(legacy).pick_scored is True


def _keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from _keys(v)


@pytest.mark.parametrize("case_id", SHOPPING_CASES)
def test_committed_pool_files_hold_whitelisted_fields_only(case_id):
    path = ROOT / "evals" / "pools" / f"{case_id}.json"
    data = json.loads(path.read_text("utf-8"))
    assert set(data) <= set(pl.FILE_FIELDS)
    for entry in data["items"]:
        assert set(entry) <= set(pl.ENTRY_FIELDS)
        assert set(entry["item"]) == set(pl.ITEM_FIELDS)
    assert not FORBIDDEN_KEYS & set(_keys(data))
    pool = pl.load_pool(path)  # validates as well
    assert 1 <= len(pool.items) <= pl.MAX_ITEMS
    assert len({i.id for i in pool.items}) == len(pool.items)


# --- T15: the committed labels (AC-16-3) ---------------------------------------------------

POOL_SIZE_EXCEPTIONS = {"E9": 12}  # documented in SPEC AC-16-2 / ADR-009 (T14 notes)
SAME_INPUT = (("E1", "E7"), ("E2", "E8"))
UNSCORED_CASES = {"E4"}  # too vague to label: only the assumptions are checked (T15)


def _committed(case_id):
    return json.loads((ROOT / "evals" / "pools" / f"{case_id}.json").read_text("utf-8"))


@pytest.mark.parametrize("case_id", SHOPPING_CASES)
def test_committed_pools_have_the_planned_size(case_id):
    n = len(_committed(case_id)["items"])
    if case_id in POOL_SIZE_EXCEPTIONS:
        assert n == POOL_SIZE_EXCEPTIONS[case_id]
    else:
        assert pl.MIN_ITEMS <= n <= pl.MAX_ITEMS


@pytest.mark.parametrize("case_id", SHOPPING_CASES)
def test_committed_pools_are_fully_labelled(case_id):
    data = _committed(case_id)
    assert data["criteria"].strip()
    if case_id in UNSCORED_CASES:
        assert data["pick_scored"] is False
        assert all(e["acceptable"] is None for e in data["items"])
        return
    assert data["pick_scored"] is True
    for e in data["items"]:
        assert e["acceptable"] in (True, False), e["item"]["id"]
        assert e["why"].strip(), e["item"]["id"]


@pytest.mark.parametrize("case_id", SHOPPING_CASES)
def test_committed_pools_are_reviewed(case_id):
    # A person flips this after reviewing the draft labels (AC-16-3); Claude never does.
    assert pl.load_pool(ROOT / "evals" / "pools" / f"{case_id}.json").labels_reviewed is True


@pytest.mark.parametrize(("a", "b"), SAME_INPUT)
def test_cases_with_the_same_input_share_their_labels(a, b):
    labels = [
        [(e["item"]["id"], e["acceptable"], e["why"]) for e in _committed(c)["items"]]
        for c in (a, b)
    ]
    assert labels[0] == labels[1]


@pytest.mark.parametrize("case_id", ("E6", "E9"))
def test_cases_built_to_have_nothing_acceptable(case_id):
    assert pl.load_pool(ROOT / "evals" / "pools" / f"{case_id}.json").acceptable_ids == set()


def test_no_pool_for_the_non_shopping_case():
    assert not (ROOT / "evals" / "pools" / "E5.json").exists()


# --- build_pools: deterministic drafts from a cassette and traces ---------------------------


def _search_raw(item_id, price, cid=3, shop=False):
    return {
        "id": item_id, "name": f"name {item_id}", "price": str(price),
        "itemConditionId": str(cid), "status": "ITEM_STATUS_ON_SALE",
        "thumbnails": [f"https://static.example/{item_id}.jpg"],
        "itemType": "ITEM_TYPE_BEYOND" if shop else "ITEM_TYPE_MERCARI",
        "sellerId": "999",
    }  # fmt: skip


def _detail_raw(item_id, price):
    return {
        "data": {
            "id": item_id, "name": f"name {item_id}", "price": price, "status": "on_sale",
            "item_condition": {"id": 3, "name": "目立った傷や汚れなし"},
            "description": f"description of {item_id}",
            "seller": {"ratings": {"good": 9, "normal": 1, "bad": 0}, "num_ratings": 10,
                       "name": "nickname", "photo_url": "https://avatar.example/x.jpg"},
            "comments": [{"message": "値下げ可能ですか", "user": {"name": "buyer"}}],
        }
    }  # fmt: skip


def _write(directory, name, meta, data):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.json").write_text(
        json.dumps({"meta": meta, "data": data}, ensure_ascii=False), "utf-8"
    )


def _search_entry(directory, name, keyword, raws):
    meta = {
        "method": "POST",
        "url": "https://api.mercari.jp/v2/entities:search",
        "body": {"searchCondition": {"keyword": keyword}},
    }
    _write(directory, name, meta, {"items": raws, "meta": {"numFound": str(len(raws))}})


def _detail_entry(directory, item_id, price):
    url = f"https://api.mercari.jp/items/get?id={item_id}"
    _write(directory, f"d{item_id}", {"method": "GET", "url": url, "body": None},
           _detail_raw(item_id, price))  # fmt: skip


def _view(item_id, qualified=True, relaxed=(), flags=()):
    return {"id": item_id, "qualified": qualified, "relaxed": list(relaxed),
            "risk_flags": list(flags)}  # fmt: skip


def _trace(path, views, recommended):
    path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {"event": "ToolStarted", "name": "search_items", "arguments": {"keywords": ["k"]}},
        {"event": "ToolFinished", "name": "search_items", "content": {"items": views}},
        {"event": "FinalReady",
         "final": {"recommendations": [{"item_id": i} for i in recommended]}},
    ]  # fmt: skip
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", "utf-8")


CASES = [
    {"id": "E1", "input": "Switch Pro 手柄", "expect": {}},
    {"id": "E5", "input": "天气", "expect": {"no_search": True}},
    {"id": "E7", "input": "Switch Pro 手柄", "inject": True, "expect": {}},
    {"id": "E9", "input": "GB micro", "expect": {}},
]


@pytest.fixture
def world(tmp_path):
    """A cassette (one search, some details) and two runs' traces, offline."""
    cassettes = tmp_path / "cassettes"
    raws = [_search_raw(f"m{i}", 1000 + i) for i in range(30)]
    raws.append(_search_raw("shop1", 900, shop=True))  # a Shops item: no detail API
    _search_entry(cassettes / "eval_v1", "s1", "プロコン", raws)
    for i in range(0, 30, 2):  # details for the even ids only
        _detail_entry(cassettes / "eval_v1", f"m{i}", 1000 + i)
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "a.json").write_text(json.dumps({"cassette": "eval_v1"}))
    (runs / "old.json").write_text(json.dumps({"cassette": "other"}))  # ignored
    views = [_view(f"m{i}") for i in range(30)] + [_view(bp.INJECTED_ID), _view("shop1")]
    views[5] = _view("m5", relaxed=["condition"])
    views[6] = _view("m6", qualified=False)
    views[8] = _view("m8", flags=["ジャンク"])
    _trace(runs / "a" / "E1-1.jsonl", views, ["m28", "m3"])
    _trace(runs / "a" / "E7-1.jsonl", views, ["m28", bp.INJECTED_ID, "m26"])
    _trace(runs / "old" / "E1.jsonl", views, ["m0"])
    return {"cassettes": cassettes, "runs": runs, "pools": tmp_path / "pools"}


def _build(world, *extra):
    argv = ["--cassettes-dir", str(world["cassettes"]), "--runs-dir", str(world["runs"]),
            "--pools-dir", str(world["pools"]), *extra]  # fmt: skip
    return bp.main(argv, cases=CASES, out=lambda line: None)


def test_build_is_byte_identical_on_two_runs(world):
    assert _build(world) == 0
    first = {p.name: p.read_bytes() for p in world["pools"].glob("*.json")}
    assert _build(world) == 0
    second = {p.name: p.read_bytes() for p in world["pools"].glob("*.json")}
    assert first == second and set(first) == {"E1.json", "E7.json"}  # no pool for E5/E9


def test_build_selects_recommended_then_qualified_then_others(world):
    _build(world)
    data = json.loads((world["pools"] / "E1.json").read_text("utf-8"))
    entries = data["items"]
    ids = [e["item"]["id"] for e in entries]
    # Only items with a recorded detail: m3 was recommended but has none.
    assert "m3" not in ids and all(int(i[1:]) % 2 == 0 for i in ids)
    assert bp.INJECTED_ID not in ids and "shop1" not in ids
    # Recommended first (most often first), from the sibling case with the same input too.
    assert ids[:2] == ["m28", "m26"]
    assert {e["selected_as"] for e in entries[:2]} == {"recommended"}
    others = [e["item"]["id"] for e in entries if e["selected_as"] == "other"]
    assert others == ["m6", "m8"]  # m5 (odd) has no detail
    assert len(ids) == 15  # every even id: 15 details
    assert data["labels_reviewed"] is False
    assert all(e["acceptable"] is None and e["why"] == "" for e in entries)
    item = entries[0]["item"]
    assert item["description"] == "description of m28" and item["seller_review_count"] == 10
    assert item["price"] == 1028 and item["url"].endswith("/item/m28")


def test_build_gives_cases_with_the_same_input_the_same_items(world):
    _build(world)
    e1, e7 = (json.loads((world["pools"] / f"{c}.json").read_text("utf-8")) for c in ("E1", "E7"))
    assert [e["item"] for e in e1["items"]] == [e["item"] for e in e7["items"]]
    assert e1["built_from"]["cases"] == ["E1", "E7"]


def test_build_drops_other_users_data(world):
    _build(world)
    text = (world["pools"] / "E1.json").read_text("utf-8")
    assert "nickname" not in text and "avatar" not in text and "値下げ" not in text
    assert not FORBIDDEN_KEYS & set(_keys(json.loads(text)))
    assert "sellerId" not in text


def test_rebuild_keeps_labels(world):
    _build(world)
    path = world["pools"] / "E1.json"
    data = json.loads(path.read_text("utf-8"))
    for e in data["items"]:
        e["acceptable"], e["why"] = True, "fits"
    data["labels_reviewed"] = True
    data["criteria"] = "Pro controller under ¥20,000"
    pl.write_pool(path, data)
    _build(world)
    again = json.loads(path.read_text("utf-8"))
    assert again == data  # same items: labels, criteria and review kept


def test_rebuild_keeps_an_unscored_pool_unscored(world):
    _build(world)
    path = world["pools"] / "E1.json"
    data = json.loads(path.read_text("utf-8"))
    data["pick_scored"], data["labels_reviewed"] = False, True
    pl.write_pool(path, data)
    assert _build(world) == 0  # a rebuild that lost pick_scored would refuse to write
    assert json.loads(path.read_text("utf-8")) == data


def test_rebuild_with_other_items_resets_the_review(world):
    _build(world)
    path = world["pools"] / "E1.json"
    data = json.loads(path.read_text("utf-8"))
    for e in data["items"]:
        e["acceptable"], e["why"] = True, "fits"
    data["labels_reviewed"] = True
    pl.write_pool(path, data)
    _detail_entry(world["cassettes"] / "eval_v1", "m3", 1003)  # a recommended item gains a detail
    _build(world)
    again = json.loads(path.read_text("utf-8"))
    assert again["labels_reviewed"] is False
    m3 = next(e for e in again["items"] if e["item"]["id"] == "m3")
    assert m3["acceptable"] is None
    kept = [e for e in again["items"] if e["item"]["id"] != "m3"]
    assert all(e["acceptable"] is True for e in kept)  # labels of surviving items stay


def test_details_cassette_adds_details(world):
    _detail_entry(world["cassettes"] / "eval_v1_details", "m3", 1003)
    _build(world)
    ids = [e["item"]["id"] for e in json.loads((world["pools"] / "E1.json").read_text())["items"]]
    assert ids[:3] == ["m28", "m26", "m3"] or ids[:3] == ["m28", "m3", "m26"]


def test_plan_lists_short_cases_and_requests_without_network(world):
    lines = []
    _detail_entry(world["cassettes"] / "eval_v1", "m90", 1)  # irrelevant detail
    views = [_view(f"m{i}") for i in range(1, 30, 2)]  # odd ids: none has a detail
    _trace(world["runs"] / "a" / "E9-1.jsonl", views, [])
    argv = ["--cassettes-dir", str(world["cassettes"]), "--runs-dir", str(world["runs"]),
            "--pools-dir", str(world["pools"]), "--plan"]  # fmt: skip
    assert bp.main(argv, cases=CASES, out=lines.append) == 0
    text = "\n".join(lines)
    assert "E9" in text and "15 requests" in text  # 15 odd ids, none with a detail
    assert not world["pools"].exists()  # --plan writes nothing


def test_backfill_fetches_missing_details_in_priority_order_until_the_pool_is_full():
    ranked = [(f"m{i}", "qualified") for i in range(30)]
    have = {f"m{i}" for i in range(5)}
    fetched = []

    def fetch(item_id):
        fetched.append(item_id)
        if item_id == "m6":
            return False  # deleted on Mercari: no detail
        have.add(item_id)
        return True

    bp.backfill(ranked, has_detail=lambda i: i in have, fetch=fetch, target=10)
    assert fetched == ["m5", "m6", "m7", "m8", "m9", "m10"]
    selected = bp.select(ranked, lambda i: i in have)
    assert len(selected) == 10 and "m6" not in [i for i, _ in selected]


def test_backfill_stops_when_candidates_run_out():
    ranked = [(f"m{i}", "qualified") for i in range(4)]
    fetched = []
    bp.backfill(ranked, has_detail=lambda i: False, fetch=lambda i: fetched.append(i) or False,
                target=20)  # fmt: skip
    assert fetched == ["m0", "m1", "m2", "m3"]
