"""T3: WeightedRanker (FR-08, AC-08-3) and plugin factories (AC-08-2)."""

from __future__ import annotations

import dataclasses

import pytest
from factories import make_item, make_request

from mercari_shopper.config import DEFAULT_RISK_WORDS, Settings
from mercari_shopper.models import Qualification
from mercari_shopper.ranking import make_judge, make_ranker
from mercari_shopper.ranking.qualify import qualify
from mercari_shopper.ranking.rule_judge import RuleJudge
from mercari_shopper.ranking.weighted import WeightedRanker

REQ = make_request(budget_max=10000)


def quals(items, request=REQ):
    return {i.id: qualify(i, request, DEFAULT_RISK_WORDS) for i in items}


def rank(items, priorities, **kw):
    return WeightedRanker().rank(items, quals(items), REQ, priorities, **kw)


# cheap but worn vs. pricey but new: priorities must flip the order
CHEAP_WORN = make_item("cheap", price=1000, condition_id=5)
PRICEY_NEW = make_item("new", price=5000, condition_id=1)


def ids(scored):
    return [s.item.id for s in scored]


def test_priorities_change_the_order():
    pair = [CHEAP_WORN, PRICEY_NEW]
    assert ids(rank(pair, ["condition", "price", "seller_rating"])) == ["new", "cheap"]
    assert ids(rank(pair, ["price", "condition", "seller_rating"])) == ["cheap", "new"]


def test_breakdown_uses_weights_in_priority_order():
    [top, _] = rank([CHEAP_WORN, PRICEY_NEW], ["condition", "price", "seller_rating"])
    assert top.item.id == "new"
    assert top.breakdown["condition"] == pytest.approx(0.5)  # 0.5 * 1.0
    assert top.breakdown["price"] == pytest.approx(0.0)  # most expensive
    assert top.breakdown["seller_rating"] == pytest.approx(0.1)  # 0.2 * neutral 0.5
    assert top.breakdown["penalty"] == 0
    assert top.score == pytest.approx(sum(top.breakdown.values()))


def test_partial_priorities_fill_in_default_order():
    a = rank([CHEAP_WORN, PRICEY_NEW], ["price"])
    b = rank([CHEAP_WORN, PRICEY_NEW], ["price", "condition", "seller_rating"])
    assert [s.score for s in a] == [s.score for s in b]


@pytest.mark.parametrize("bad", [["colour"], ["price", "price"]])
def test_invalid_priorities_rejected(bad):
    with pytest.raises(ValueError, match="priorit"):
        rank([CHEAP_WORN], bad)


def test_missing_rating_scores_neutral():
    rated = make_item("rated", seller_rating=1.0)
    unrated = make_item("unrated")
    low = make_item("low", seller_rating=0.2)
    scored = {s.item.id: s for s in rank([rated, unrated, low], ["seller_rating"])}
    assert scored["unrated"].breakdown["seller_rating"] == pytest.approx(0.25)  # 0.5 * 0.5
    assert ids(rank([rated, unrated, low], ["seller_rating"])) == ["rated", "unrated", "low"]


def test_relaxed_and_risk_items_are_penalised():
    request = make_request(budget_max=10000, condition_ids=[1, 2, 3])
    clean = make_item("clean", condition_id=3)
    relaxed = make_item("relaxed", condition_id=4)
    risky = make_item("risky", condition_id=3, name="プロコン ジャンク")
    pool = [clean, relaxed, risky]
    scored = {
        s.item.id: s
        for s in WeightedRanker().rank(pool, quals(pool, request), request, ["condition"])
    }
    assert scored["relaxed"].breakdown["penalty"] == pytest.approx(-0.15)
    assert scored["risky"].breakdown["penalty"] == pytest.approx(-0.3)
    assert scored["clean"].score - scored["risky"].score == pytest.approx(0.3)
    assert scored["clean"].score > scored["relaxed"].score > scored["risky"].score


def test_unqualified_excluded_by_default_included_on_request():
    over = make_item("over", price=20000)
    ok = make_item("ok", price=2000)
    assert ids(rank([over, ok], ["price"])) == ["ok"]
    both = rank([over, ok], ["price"], include_unqualified=True)
    assert set(ids(both)) == {"over", "ok"}
    assert next(s for s in both if s.item.id == "over").q.qualified is False


def test_price_normalised_among_ranked_candidates_only():
    # the unqualified 20000-yen item must not stretch the price scale
    a, b = make_item("a", price=1000), make_item("b", price=3000)
    over = make_item("over", price=20000)
    scored = {s.item.id: s for s in rank([a, b, over], ["price"])}
    assert scored["a"].breakdown["price"] == pytest.approx(0.5)
    assert scored["b"].breakdown["price"] == pytest.approx(0.0)


def test_single_item_and_empty_input():
    [only] = rank([CHEAP_WORN], ["price"])
    assert only.breakdown["price"] == pytest.approx(0.5)  # no spread: full price score
    assert rank([], ["price"]) == []


def test_ties_break_by_price_then_id():
    x, y, z = make_item("x", price=2000), make_item("y", price=1000), make_item("w", price=1000)
    scored = WeightedRanker().rank(
        [x, y, z],
        {i.id: Qualification(qualified=True) for i in (x, y, z)},
        REQ,
        ["seller_rating"],
    )
    assert ids(scored) == ["w", "y", "x"]


# --- factories (AC-08-2) --------------------------------------------------------------


@pytest.fixture
def settings() -> Settings:
    return Settings(llm_provider="anthropic", llm_model="m", llm_fast_model="m", api_key="k")


def test_factories_pick_by_name(settings):
    assert isinstance(make_ranker(settings), WeightedRanker)
    judge = make_judge(settings)
    assert isinstance(judge, RuleJudge)
    assert judge.min_qualified == settings.judge_min_qualified


def test_factories_reject_unknown_names(settings):
    with pytest.raises(ValueError, match="weighted"):
        make_ranker(dataclasses.replace(settings, ranker="ltr"))
    with pytest.raises(ValueError, match="rule"):
        make_judge(dataclasses.replace(settings, judge="llm"))
