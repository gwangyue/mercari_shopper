"""T3: RuleJudge judges the accumulated pool (FR-08, AC-04-4)."""

from __future__ import annotations

from factories import make_item, make_request

from mercari_shopper.agent.state import CandidatePool, QueryStats
from mercari_shopper.config import DEFAULT_RISK_WORDS
from mercari_shopper.ranking.rule_judge import RuleJudge


def setup(**req):
    request = make_request(**req)
    return CandidatePool(request, DEFAULT_RISK_WORDS), request, RuleJudge(min_qualified=5)


def stats(keyword, found, add_stats):
    return QueryStats.from_add(keyword, found, add_stats)


def test_judges_accumulated_pool_across_rounds():
    pool, request, judge = setup(budget_max=10000)
    first = pool.add([make_item("m0", price=3000), make_item("x", price=50000)])
    v1 = judge.judge(pool, [stats("プロコン", 2, first)], request)
    assert v1.verdict == "insufficient" and v1.qualified == 1
    assert any("1 qualified" in i and ">= 5" in i for i in v1.issues)

    second = pool.add([make_item(f"m{i}", price=1000 + i * 100) for i in range(1, 9)])
    v2 = judge.judge(pool, [stats("Proコントローラー", 8, second)], request)
    assert v2.verdict == "ok" and v2.qualified == 9  # judged on the pool, not just batch 2
    assert not any("qualified" in i for i in v2.issues)


def test_duplicate_and_empty_subqueries_are_reported():
    pool, request, judge = setup()
    a = pool.add([make_item("m1"), make_item("m2")])
    b = pool.add([make_item("m1"), make_item("m2")])
    c = pool.add([])
    v = judge.judge(
        pool,
        [stats("プロコン", 2, a), stats("プロコン 純正", 2, b), stats("Pro 白", 0, c)],
        request,
    )
    text = "\n".join(v.issues)
    assert "'プロコン 純正' added 0 new items" in text
    assert "'Pro 白' found nothing" in text
    assert not any(i.startswith("'プロコン' ") for i in v.issues)  # healthy one not flagged


def test_failed_subquery_is_reported():
    pool, request, judge = setup()
    failed = QueryStats(keyword="プロコン", error="Mercari search API returned HTTP 500")
    v = judge.judge(pool, [failed], request)
    assert any("'プロコン' failed" in i and "HTTP 500" in i for i in v.issues)
    assert not any("found nothing" in i for i in v.issues)


def test_price_range_of_qualified_items():
    pool, request, judge = setup(budget_max=10000)
    pool.add([make_item(f"m{p}", price=p) for p in (1000, 2000, 3000, 9000, 50000)])
    v = judge.judge(pool, [], request)
    assert v.price_range == {"min": 1000, "median": 2500, "max": 9000}


def test_prices_all_near_budget_limit_hint():
    pool, request, judge = setup(budget_max=10000)
    pool.add([make_item(f"m{p}", price=p) for p in (8500, 9000, 9800)])
    v = judge.judge(pool, [], request)
    assert any("budget may be tight" in i for i in v.issues)

    pool2, request2, _ = setup(budget_max=10000)
    pool2.add([make_item(f"m{p}", price=p) for p in (2000, 9000, 9800)])
    assert not any("budget" in i for i in judge.judge(pool2, [], request2).issues)


def test_most_items_over_budget_hint():
    pool, request, judge = setup(budget_max=1000)
    pool.add([make_item(f"m{p}", price=p) for p in (900, 5000, 6000, 7000)])
    v = judge.judge(pool, [], request)
    assert any("3 of 4 items exceed the budget" in i for i in v.issues)


def test_empty_pool():
    pool, request, judge = setup()
    v = judge.judge(pool, [], request)
    assert v.verdict == "insufficient" and v.qualified == 0 and v.price_range is None


def test_verdict_serialises_for_tool_result():
    pool, request, judge = setup()
    pool.add([make_item("m1")])
    d = judge.judge(pool, [], request).model_dump()
    assert set(d) == {"verdict", "qualified", "issues", "price_range"}
