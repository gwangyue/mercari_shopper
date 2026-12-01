"""T2: MercariSource over httpx.MockTransport (design §7, ADR-002, NFR-03/08)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import httpx  # MockTransport stands in for api.mercari.jp
import pytest

from mercari_shopper.config import Settings
from mercari_shopper.sources import make_source
from mercari_shopper.sources.base import DetailUnavailable, SearchQuery, SourceError
from mercari_shopper.sources.cache import FileCache
from mercari_shopper.sources.mercari import DETAIL_URL, SEARCH_URL, MercariSource

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH_JSON = json.loads((FIXTURES / "search_procon.json").read_text("utf-8"))
DETAIL_JSON = json.loads((FIXTURES / "item_detail.json").read_text("utf-8"))


class FakeClock:
    """Monotonic clock whose sleep() just advances time."""

    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Server:
    """Scripted responses; records each request and the fake time it arrived."""

    def __init__(self, clock: FakeClock, responses: list) -> None:
        self.clock = clock
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []
        self.times: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.times.append(self.clock.now)
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        if callable(r):
            return r(request)
        return r

    def body(self, i: int = -1) -> dict:
        return json.loads(self.requests[i].content)


def ok(data: dict) -> httpx.Response:
    return httpx.Response(200, json=data)


@pytest.fixture
def settings() -> Settings:
    return Settings(llm_provider="anthropic", llm_model="m", llm_fast_model="m", api_key="k")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def make(settings, clock, responses, cache=None):
    server = Server(clock, responses)
    client = httpx.Client(transport=httpx.MockTransport(server))
    src = MercariSource(settings, client=client, cache=cache, clock=clock, sleep=clock.sleep)
    return src, server


# --- parsing ----------------------------------------------------------------


def test_search_parses_items_and_total(settings, clock):
    src, server = make(settings, clock, [ok(SEARCH_JSON)])
    page = src.search(SearchQuery(keyword="プロコン"))
    assert len(page.items) == 30
    assert page.items[0].price == 3400
    assert page.total_found == int(SEARCH_JSON["meta"]["numFound"])
    req = server.requests[0]
    assert req.method == "POST" and str(req.url) == SEARCH_URL
    assert req.headers["DPoP"].count(".") == 2
    assert req.headers["X-Platform"] == "web"


def test_search_skips_unparseable_items(settings, clock):
    data = json.loads(json.dumps(SEARCH_JSON))
    del data["items"][0]["price"]
    src, _ = make(settings, clock, [ok(data)])
    assert len(src.search(SearchQuery(keyword="x")).items) == 29


def test_get_detail_returns_enriched_item(settings, clock):
    src, server = make(settings, clock, [ok(DETAIL_JSON)])
    item = src.get_detail("m56298972556")
    assert item.id == "m56298972556"
    assert item.seller_rating == pytest.approx(625 / 631)
    assert item.description
    assert item.url == "https://jp.mercari.com/item/m56298972556"
    assert item.thumbnail_url
    assert str(server.requests[0].url) == f"{DETAIL_URL}?id=m56298972556"


# --- request body mapping (AC-05-1, source side) ----------------------------


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("relevance", ("SORT_SCORE", "ORDER_DESC")),
        ("price_asc", ("SORT_PRICE", "ORDER_ASC")),
        ("newest", ("SORT_CREATED_TIME", "ORDER_DESC")),
    ],
)
def test_search_condition_mapping(settings, clock, sort, expected):
    src, server = make(settings, clock, [ok(SEARCH_JSON)])
    src.search(
        SearchQuery(
            keyword="プロコン", price_min=1000, price_max=20000, condition_ids=(1, 2, 3), sort=sort
        )
    )
    body = server.body()
    cond = body["searchCondition"]
    assert cond["keyword"] == "プロコン"
    assert (cond["priceMin"], cond["priceMax"]) == (1000, 20000)
    assert cond["itemConditionId"] == [1, 2, 3]
    assert (cond["sort"], cond["order"]) == expected
    assert cond["status"] == ["STATUS_ON_SALE"]
    assert body["pageSize"] == settings.max_results_per_query


def test_search_defaults_mean_unbounded(settings, clock):
    src, server = make(settings, clock, [ok(SEARCH_JSON)])
    src.search(SearchQuery(keyword="x"))
    cond = server.body()["searchCondition"]
    assert (cond["priceMin"], cond["priceMax"]) == (0, 0)
    assert cond["itemConditionId"] == []


def test_unknown_sort_rejected():
    with pytest.raises(ValueError, match="sort"):
        SearchQuery(keyword="x", sort="cheapest")


# --- retries and errors (NFR-03) --------------------------------------------


def test_500_then_200_retries_once(settings, clock):
    src, server = make(settings, clock, [httpx.Response(500), ok(SEARCH_JSON)])
    assert len(src.search(SearchQuery(keyword="x")).items) == 30
    assert len(server.requests) == 2


def test_429_is_retried(settings, clock):
    src, server = make(settings, clock, [httpx.Response(429), ok(SEARCH_JSON)])
    src.search(SearchQuery(keyword="x"))
    assert len(server.requests) == 2


def test_backoff_grows(settings, clock):
    src, server = make(settings, clock, [httpx.Response(503)])
    with pytest.raises(SourceError):
        src.search(SearchQuery(keyword="x"))
    gaps = [b - a for a, b in zip(server.times[:-1], server.times[1:], strict=True)]
    assert gaps[0] >= 1.0 and gaps[1] >= 2.0


def test_401_not_retried_and_message_has_status(settings, clock):
    src, server = make(settings, clock, [httpx.Response(401, text="nope")])
    with pytest.raises(SourceError, match="401") as exc:
        src.search(SearchQuery(keyword="x"))
    assert len(server.requests) == 1
    assert "search" in str(exc.value)


def test_timeout_retried_twice_then_raises(settings, clock):
    src, server = make(settings, clock, [httpx.ReadTimeout("slow")])
    with pytest.raises(SourceError, match="(?i)timed out"):
        src.search(SearchQuery(keyword="x"))
    assert len(server.requests) == 1 + settings.retries


def test_connection_error_becomes_source_error(settings, clock):
    src, _ = make(settings, clock, [httpx.ConnectError("dns")])
    with pytest.raises(SourceError):
        src.search(SearchQuery(keyword="x"))


def test_non_json_body_is_source_error(settings, clock):
    src, _ = make(settings, clock, [httpx.Response(200, text="<html>")])
    with pytest.raises(SourceError, match="JSON"):
        src.search(SearchQuery(keyword="x"))


def test_detail_404_is_detail_unavailable(settings, clock):
    src, _ = make(settings, clock, [httpx.Response(404, json={"result": "error"})])
    with pytest.raises(DetailUnavailable):
        src.get_detail("m00000000000")


def test_shop_item_detail_unavailable_without_request(settings, clock):
    src, server = make(settings, clock, [ok(DETAIL_JSON)])
    with pytest.raises(DetailUnavailable, match="Shops"):
        src.get_detail("2JaJwYmMpUc5HeyzbYtaRP")
    assert server.requests == []
    assert isinstance(DetailUnavailable("x"), SourceError)


# --- rate limit (NFR-03) ------------------------------------------------------


def test_requests_are_spaced_by_interval(settings, clock):
    src, server = make(settings, clock, [ok(SEARCH_JSON), ok(SEARCH_JSON), ok(DETAIL_JSON)])
    src.search(SearchQuery(keyword="a"))
    src.search(SearchQuery(keyword="b"))
    src.get_detail("m56298972556")
    gaps = [b - a for a, b in zip(server.times[:-1], server.times[1:], strict=True)]
    assert all(g >= settings.request_interval_s for g in gaps), gaps


def test_first_request_does_not_wait(settings, clock):
    src, _ = make(settings, clock, [ok(SEARCH_JSON)])
    src.search(SearchQuery(keyword="a"))
    assert clock.sleeps == []


# --- cache (NFR-08) -----------------------------------------------------------


def test_cache_hit_sends_no_request(settings, clock, tmp_path):
    cache = FileCache(tmp_path, ttl_s=60)
    src, server = make(settings, clock, [ok(SEARCH_JSON)], cache=cache)
    first = src.search(SearchQuery(keyword="プロコン", price_max=5000))
    second = src.search(SearchQuery(keyword="プロコン", price_max=5000))
    assert len(server.requests) == 1
    assert first == second
    src.search(SearchQuery(keyword="プロコン", price_max=6000))
    assert len(server.requests) == 2


def test_detail_is_cached(settings, clock, tmp_path):
    src, server = make(settings, clock, [ok(DETAIL_JSON)], cache=FileCache(tmp_path, ttl_s=60))
    src.get_detail("m56298972556")
    src.get_detail("m56298972556")
    assert len(server.requests) == 1


def test_cache_expiry_refetches(settings, clock, tmp_path):
    wall = [0.0]
    cache = FileCache(tmp_path, ttl_s=60, clock=lambda: wall[0])
    src, server = make(settings, clock, [ok(SEARCH_JSON)], cache=cache)
    src.search(SearchQuery(keyword="x"))
    wall[0] = 61.0
    src.search(SearchQuery(keyword="x"))
    assert len(server.requests) == 2


def test_errors_are_not_cached(settings, clock, tmp_path):
    src, server = make(
        settings, clock, [httpx.Response(401), ok(SEARCH_JSON)], cache=FileCache(tmp_path, 60)
    )
    with pytest.raises(SourceError):
        src.search(SearchQuery(keyword="x"))
    src.search(SearchQuery(keyword="x"))
    assert len(server.requests) == 2


def test_make_source_respects_no_cache(settings, tmp_path):
    with_cache = make_source(dataclasses.replace(settings, cache_dir=tmp_path))
    assert isinstance(with_cache, MercariSource) and with_cache.cache is not None
    no_cache = make_source(dataclasses.replace(settings, use_cache=False, cache_dir=tmp_path))
    assert no_cache.cache is None


def test_make_source_unknown_name(settings):
    with pytest.raises(ValueError, match="mercari"):
        make_source(dataclasses.replace(settings, source="ebay"))
