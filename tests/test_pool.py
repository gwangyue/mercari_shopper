"""T3: CandidatePool accumulates and dedupes across rounds (FR-08, AC-08-4)."""

from __future__ import annotations

import pytest
from factories import make_item, make_request

from mercari_shopper.agent.state import CandidatePool, RunState
from mercari_shopper.config import DEFAULT_RISK_WORDS


def pool(**req) -> CandidatePool:
    return CandidatePool(make_request(**req), DEFAULT_RISK_WORDS)


def items(*ids, **kw):
    return [make_item(i, **kw) for i in ids]


def test_two_batches_give_deduped_union():
    p = pool()
    first = p.add(items("m1", "m2", "m3"))
    second = p.add(items("m3", "m4"))
    assert [i.id for i in p.items.values()] == ["m1", "m2", "m3", "m4"]
    assert len(p) == 4 and "m4" in p and "m9" not in p
    assert (first.returned, first.new_unique_count, first.overlap_ratio) == (3, 3, 0.0)
    assert (second.returned, second.new_unique_count, second.overlap_ratio) == (2, 1, 0.5)
    assert second.new_ids == ["m4"]


def test_full_overlap_and_empty_batch():
    p = pool()
    p.add(items("m1", "m2"))
    again = p.add(items("m2", "m1"))
    assert (again.new_unique_count, again.overlap_ratio) == (0, 1.0)
    empty = p.add([])
    assert (empty.returned, empty.new_unique_count, empty.overlap_ratio) == (0, 0, 0.0)


def test_duplicates_inside_one_batch_count_once():
    stats = pool().add(items("m1", "m1", "m2"))
    assert stats.new_unique_count == 2 and stats.returned == 3
    assert stats.new_ids == ["m1", "m2"]


def test_existing_item_is_not_overwritten_by_later_search():
    p = pool()
    p.add([make_item("m1", price=1000)])
    p.add([make_item("m1", price=1500)])
    assert p.get("m1").price == 1000


def test_qualification_uses_original_request_not_search_params():
    p = pool(budget_max=5000, condition_ids=[1, 2, 3])
    p.add(
        [make_item("m1", price=4000), make_item("m2", price=6000), make_item("m3", condition_id=5)]
    )
    assert p.quals["m1"].qualified
    assert not p.quals["m2"].qualified
    assert p.quals["m3"].relaxed == ["condition"]
    assert [i.id for i in p.qualified()] == ["m1", "m3"]


def test_update_detail_fills_fields_and_requalifies():
    p = pool(budget_max=5000)
    p.add([make_item("m1", price=4000, brand="Nintendo", thumbnail_url="https://t/1.jpg")])
    assert p.quals["m1"].qualified
    detailed = make_item(
        "m1",
        price=5500,  # price went up since the search
        description="動作未確認",
        seller_rating=0.99,
        seller_review_count=120,
        brand=None,  # detail lacks brand: keep the search value
        thumbnail_url=None,
    )
    updated = p.update_detail(detailed)
    assert updated.seller_rating == 0.99 and updated.price == 5500
    assert updated.brand == "Nintendo" and updated.thumbnail_url == "https://t/1.jpg"
    assert p.get("m1") is updated
    q = p.quals["m1"]
    assert not q.qualified and q.risk_flags == ["動作未確認"]
    assert p.qualified() == []


def test_update_detail_sold_out_requalifies():
    p = pool()
    p.add(items("m1"))
    p.update_detail(make_item("m1", status="sold_out"))
    assert not p.quals["m1"].qualified


def test_update_detail_unknown_item_raises():
    with pytest.raises(KeyError, match="m404"):
        pool().update_detail(make_item("m404"))


def test_run_state_starts_empty():
    state = RunState(pool=pool())
    assert state.queries_used == 0 and state.details_used == 0
    assert state.final is None and len(state.pool) == 0
