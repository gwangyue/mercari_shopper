"""T3: qualify() against the user's original request (FR-08, AC-08-1)."""

from __future__ import annotations

import pytest
from factories import make_item, make_request

from mercari_shopper.config import DEFAULT_RISK_WORDS
from mercari_shopper.ranking.qualify import qualify


def q(item, **req):
    return qualify(item, make_request(**req), DEFAULT_RISK_WORDS)


def test_within_budget_and_on_sale_is_qualified():
    r = q(make_item(price=20000), budget_max=20000)
    assert r.qualified and r.relaxed == [] and r.risk_flags == []


def test_over_budget_is_not_qualified():
    assert not q(make_item(price=20001), budget_max=20000).qualified


def test_under_budget_min_is_not_qualified():
    assert not q(make_item(price=900), budget_min=1000).qualified
    assert q(make_item(price=1000), budget_min=1000).qualified


def test_no_budget_means_any_price():
    assert q(make_item(price=10**7)).qualified


@pytest.mark.parametrize("status", ["sold_out", "trading", "unknown"])
def test_not_on_sale_is_not_qualified(status):
    assert not q(make_item(status=status)).qualified


def test_worse_condition_is_relaxed_but_still_qualified():
    r = q(make_item(condition_id=4), condition_ids=[1, 2, 3])
    assert r.qualified and r.relaxed == ["condition"]


@pytest.mark.parametrize("cid", [1, 2, 3])
def test_accepted_condition_not_relaxed(cid):
    assert q(make_item(condition_id=cid), condition_ids=[1, 2, 3]).relaxed == []


def test_better_condition_than_requested_not_relaxed():
    # user asked only for "目立った傷や汚れなし"; a new item is better, not a relaxation
    assert q(make_item(condition_id=1), condition_ids=[3]).relaxed == []


def test_unknown_condition_is_relaxed_only_when_user_cares():
    assert q(make_item(condition_id=None), condition_ids=[1, 2]).relaxed == ["condition"]
    assert q(make_item(condition_id=None)).relaxed == []


def test_no_condition_requirement_never_relaxed():
    assert q(make_item(condition_id=6)).relaxed == []


def test_risk_word_in_name_flags_but_keeps_qualified():
    r = q(make_item(name="プロコン ジャンク 部品取りに"), budget_max=5000)
    assert r.qualified
    assert r.risk_flags == ["ジャンク", "部品取り"]


def test_risk_word_in_description_is_flagged():
    r = q(make_item(name="プロコン", description="動作未確認です"))
    assert r.risk_flags == ["動作未確認"]


def test_risk_words_are_configurable():
    item = make_item(name="プロコン 難あり")
    assert qualify(item, make_request(), ("難あり",)).risk_flags == ["難あり"]
    assert qualify(item, make_request(), DEFAULT_RISK_WORDS).risk_flags == []


def test_multiple_failures_still_report_relaxed_and_flags():
    r = q(
        make_item(price=99999, condition_id=5, name="ジャンク"), budget_max=1000, condition_ids=[1]
    )
    assert not r.qualified
    assert r.relaxed == ["condition"] and r.risk_flags == ["ジャンク"]
