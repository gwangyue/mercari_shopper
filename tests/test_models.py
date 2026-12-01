"""T1: parsing Mercari JSON into `Item`, plus the other data models (AC-06-1)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError  # assert model validation errors

from mercari_shopper.models import (
    CONDITION_NAMES,
    FinalAnswer,
    Item,
    ItemParseError,
    Qualification,
    Recommendation,
    ScoredItem,
    UserRequest,
    condition_name,
    merge_detail,
    parse_detail_item,
    parse_search_item,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def search_items() -> list[dict]:
    return json.loads((FIXTURES / "search_procon.json").read_text("utf-8"))["items"]


@pytest.fixture(scope="module")
def detail() -> dict:
    return json.loads((FIXTURES / "item_detail.json").read_text("utf-8"))["data"]


@pytest.fixture
def first_raw(search_items) -> dict:
    return copy.deepcopy(search_items[0])


# --- parse_search_item -----------------------------------------------------


def test_all_fixture_items_parse(search_items):
    items = [parse_search_item(raw) for raw in search_items]
    assert len(items) == len(search_items)
    assert all(isinstance(i.price, int) and i.price > 0 for i in items)


def test_string_price_and_condition_become_int(first_raw):
    assert first_raw["price"] == "3400" and first_raw["itemConditionId"] == "3"
    item = parse_search_item(first_raw)
    assert item.id == "m56298972556"
    assert item.price == 3400
    assert item.condition_id == 3
    assert item.condition == "目立った傷や汚れなし"


def test_regular_item_url_status_and_thumbnail(first_raw):
    item = parse_search_item(first_raw)
    assert item.is_shop is False
    assert item.url == "https://jp.mercari.com/item/m56298972556"
    assert item.status == "on_sale"
    assert item.thumbnail_url == first_raw["thumbnails"][0]
    assert item.description is None
    assert item.seller_rating is None
    assert item.seller_review_count is None


def test_brand_name_extracted(search_items):
    raw = next(r for r in search_items if r.get("itemBrand"))
    assert parse_search_item(raw).brand == raw["itemBrand"]["name"]


def test_shop_item_flag_and_url(first_raw):
    first_raw["id"] = "2JZQKPEjwouJNB5y2PKTFP"
    first_raw["itemType"] = "ITEM_TYPE_BEYOND"
    item = parse_search_item(first_raw)
    assert item.is_shop is True
    assert item.url == "https://jp.mercari.com/shops/product/2JZQKPEjwouJNB5y2PKTFP"


@pytest.mark.parametrize("missing", [None, "absent"])
def test_missing_optional_fields_do_not_raise(first_raw, missing):
    for key in ("itemBrand", "thumbnails", "itemConditionId", "itemType", "status"):
        if missing == "absent":
            first_raw.pop(key, None)
        else:
            first_raw[key] = None
    item = parse_search_item(first_raw)
    assert item.brand is None
    assert item.thumbnail_url is None
    assert item.condition_id is None
    assert item.condition is None
    assert item.is_shop is False
    assert item.status == "unknown"


def test_empty_thumbnails_and_brand_without_name(first_raw):
    first_raw["thumbnails"] = []
    first_raw["itemBrand"] = {"id": "1"}
    item = parse_search_item(first_raw)
    assert item.thumbnail_url is None
    assert item.brand is None


@pytest.mark.parametrize("bad", ["0", "7", "abc", ""])
def test_out_of_range_condition_becomes_none(first_raw, bad):
    first_raw["itemConditionId"] = bad
    item = parse_search_item(first_raw)
    assert item.condition_id is None
    assert item.condition is None


@pytest.mark.parametrize("key", ["id", "name", "price"])
def test_missing_required_field_raises_readable_error(first_raw, key):
    first_raw.pop(key)
    with pytest.raises(ItemParseError, match=key):
        parse_search_item(first_raw)


def test_non_numeric_price_raises(first_raw):
    first_raw["price"] = "free"
    with pytest.raises(ItemParseError, match="price"):
        parse_search_item(first_raw)


# --- merge_detail -----------------------------------------------------------


def test_merge_detail_adds_seller_rating_and_description(first_raw, detail):
    item = parse_search_item(first_raw)
    merged = merge_detail(item, detail)
    assert merged.seller_rating == pytest.approx(625 / 631)
    assert merged.seller_review_count == 631
    assert merged.description == detail["description"]
    assert merged.price == 3400
    assert merged.condition_id == 3
    assert merged.condition == "目立った傷や汚れなし"
    assert merged.status == "on_sale"
    # search-only fields survive, original is unchanged
    assert merged.url == item.url and merged.thumbnail_url == item.thumbnail_url
    assert item.seller_rating is None and item.description is None


def test_merge_detail_updates_changed_price_and_status(first_raw, detail):
    item = parse_search_item(first_raw)
    d = copy.deepcopy(detail)
    d["price"] = 2900
    d["status"] = "sold_out"
    merged = merge_detail(item, d)
    assert merged.price == 2900
    assert merged.status == "sold_out"


def test_merge_detail_tolerates_missing_fields(first_raw):
    item = parse_search_item(first_raw)
    merged = merge_detail(item, {"id": item.id})
    assert merged == item


def test_merge_detail_zero_ratings_gives_none(first_raw, detail):
    d = copy.deepcopy(detail)
    d["seller"]["ratings"] = {"good": 0, "normal": 0, "bad": 0}
    d["seller"]["num_ratings"] = 0
    merged = merge_detail(parse_search_item(first_raw), d)
    assert merged.seller_rating is None
    assert merged.seller_review_count == 0


def test_merge_detail_rejects_other_item(first_raw, detail):
    first_raw["id"] = "m00000000000"
    with pytest.raises(ItemParseError, match="id"):
        merge_detail(parse_search_item(first_raw), detail)


def test_parse_detail_item_alone_matches_search_plus_merge(first_raw, detail):
    from_detail = parse_detail_item(detail)
    merged = merge_detail(parse_search_item(first_raw), detail)
    assert from_detail.id == merged.id and from_detail.url == merged.url
    assert from_detail.price == 3400 and from_detail.condition_id == 3
    assert from_detail.seller_rating == pytest.approx(625 / 631)
    assert from_detail.thumbnail_url == detail["thumbnails"][0]
    assert from_detail.is_shop is False and from_detail.brand is None


def test_parse_detail_item_missing_price_raises(detail):
    d = copy.deepcopy(detail)
    del d["price"]
    with pytest.raises(ItemParseError, match="price"):
        parse_detail_item(d)


# --- condition table ---------------------------------------------------------


def test_condition_table():
    assert sorted(CONDITION_NAMES) == [1, 2, 3, 4, 5, 6]
    assert condition_name(1) == "新品、未使用"
    assert condition_name(2) == "未使用に近い"
    assert condition_name(3) == "目立った傷や汚れなし"
    assert condition_name(4) == "やや傷や汚れあり"
    assert condition_name(5) == "傷や汚れあり"
    assert condition_name(6) == "全体的に状態が悪い"
    assert condition_name(0) is None
    assert condition_name(None) is None


# --- other models ------------------------------------------------------------


def _item(**kw) -> Item:
    base = dict(
        id="m1",
        name="x",
        price=1000,
        condition_id=None,
        condition=None,
        status="on_sale",
        url="https://jp.mercari.com/item/m1",
        thumbnail_url=None,
        is_shop=False,
        brand=None,
    )
    base.update(kw)
    return Item(**base)


def test_user_request_defaults_and_condition_range():
    req = UserRequest(intent="shopping", input_language="zh", product="プロコン")
    assert req.condition_ids == [] and req.missing_slots == []
    assert req.budget_max is None and req.reply is None
    assert UserRequest(intent="shopping", input_language="ja", condition_ids=[1, 2, 3])
    with pytest.raises(ValidationError):
        UserRequest(intent="shopping", input_language="ja", condition_ids=[9])
    with pytest.raises(ValidationError):
        UserRequest(intent="buy", input_language="ja")
    with pytest.raises(ValidationError):
        UserRequest(intent="shopping", input_language="fr")


def test_scored_item_and_qualification():
    q = Qualification(qualified=True, relaxed=["condition"], risk_flags=[])
    s = ScoredItem(item=_item(), q=q, score=0.8, breakdown={"price": 0.5})
    assert s.q.relaxed == ["condition"]


def test_final_answer_limits_and_defaults():
    rec = Recommendation(item_id="m1", reason="r", tags=["t"], title_gloss="g")
    ans = FinalAnswer(recommendations=[rec], shortfall_note="only one")
    assert ans.assumptions == [] and ans.degraded is False
    assert FinalAnswer(recommendations=[], shortfall_note=None).recommendations == []
    with pytest.raises(ValidationError):
        FinalAnswer(recommendations=[rec] * 4, shortfall_note=None)


def test_item_is_immutable():
    with pytest.raises(ValidationError):
        _item().price = 1
