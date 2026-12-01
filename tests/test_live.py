"""Live checks against the real Mercari API. Run sparingly: `pytest -m live`."""

from __future__ import annotations

import dataclasses

import pytest

from mercari_shopper.config import Settings
from mercari_shopper.sources import make_source
from mercari_shopper.sources.base import DetailUnavailable, SearchQuery

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def source():
    settings = Settings(llm_provider="anthropic", llm_model="m", llm_fast_model="m", api_key="k")
    return make_source(dataclasses.replace(settings, use_cache=False))


@pytest.fixture(scope="module")
def page(source):
    return source.search(SearchQuery(keyword="プロコン", price_max=20000, condition_ids=(1, 2, 3)))


def test_live_search_returns_items(page):
    assert page.total_found > 0 and page.items
    assert all(i.price <= 20000 for i in page.items)
    assert all(i.condition_id in (1, 2, 3) for i in page.items)


def test_live_detail_has_seller_rating(source, page):
    item = next(i for i in page.items if not i.is_shop)
    detail = source.get_detail(item.id)
    assert detail.seller_rating is not None
    assert detail.seller_review_count


def test_live_missing_item_is_unavailable(source):
    with pytest.raises(DetailUnavailable):
        source.get_detail("m00000000000")
