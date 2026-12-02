"""T2b: record / replay of Mercari data (FR-15, ADR-007, AC-15-1..4)."""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path

import httpx  # MockTransport for recording, NoNetworkTransport for replay
import pytest

from mercari_shopper.config import Settings
from mercari_shopper.sources import make_source
from mercari_shopper.sources.base import SearchQuery, SourceError
from mercari_shopper.sources.cache import FileCache
from mercari_shopper.sources.mercari import MercariSource
from mercari_shopper.sources.recording import (
    CassetteMiss,
    CassetteStore,
    NetworkDisabled,
    NoNetworkTransport,
    scrub_detail,
    scrub_response,
)

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH_JSON = json.loads((FIXTURES / "search_procon.json").read_text("utf-8"))
DETAIL_JSON = json.loads((FIXTURES / "item_detail.json").read_text("utf-8"))
ITEM_ID = DETAIL_JSON["data"]["id"]


def detail_with_personal_data() -> dict:
    d = copy.deepcopy(DETAIL_JSON)
    d["data"]["comments"] = [{"id": 1, "message": "hi", "user": {"name": "someone"}}]
    d["data"]["seller"].update(
        name="seller-nickname", photo_url="https://x/p.jpg", photo_thumbnail_url="https://x/t.jpg"
    )
    return d


def search_with_user_ids() -> dict:
    d = copy.deepcopy(SEARCH_JSON)
    for item in d["items"]:
        item.update(sellerId="123456789", buyerId="")
    return d


class Server:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("entities:search"):
            return httpx.Response(200, json=search_with_user_ids())
        return httpx.Response(200, json=detail_with_personal_data())


@pytest.fixture
def settings(tmp_path) -> Settings:
    base = Settings(llm_provider="anthropic", llm_model="m", llm_fast_model="m", api_key="k")
    return dataclasses.replace(
        base, request_interval_s=0, cassette_dir=tmp_path / "cassettes", cache_dir=tmp_path / "c"
    )


def mode(settings: Settings, http_mode: str, name: str = "demo") -> Settings:
    return dataclasses.replace(settings, http_mode=http_mode, cassette=name)


QUERY = SearchQuery(keyword="プロコン", price_max=20000, condition_ids=(1, 2, 3))


# --- AC-15-2: record then replay gives identical Items ------------------------


def test_record_then_replay_yields_identical_items(settings):
    server = Server()
    rec = make_source(mode(settings, "record"), transport=httpx.MockTransport(server))
    recorded_page = rec.search(QUERY)
    recorded_item = rec.get_detail(ITEM_ID)
    assert len(server.requests) == 2

    replay = make_source(mode(settings, "replay"))
    assert replay.search(QUERY) == recorded_page
    assert replay.get_detail(ITEM_ID) == recorded_item
    assert len(server.requests) == 2  # replay never reached the recording server


# --- AC-15-1: replay sends zero network requests -------------------------------


def test_replay_uses_no_network(settings):
    server = Server()
    rec = make_source(mode(settings, "record"), transport=httpx.MockTransport(server))
    rec.search(QUERY)
    rec.get_detail(ITEM_ID)

    transport = NoNetworkTransport()
    src = MercariSource(
        settings,
        client=httpx.Client(transport=transport),
        store=CassetteStore(settings.cassette_dir / "demo", mode="replay"),
    )
    assert src.search(QUERY).items
    assert src.get_detail(ITEM_ID).seller_rating is not None
    assert transport.calls == 0


def test_replay_miss_names_url_and_cassette(settings):
    src = make_source(mode(settings, "replay", "eval_v1"))
    with pytest.raises(CassetteMiss) as exc:
        src.get_detail("m123")
    msg = str(exc.value)
    assert "items/get?id=m123" in msg and "eval_v1" in msg
    assert isinstance(exc.value, SourceError)

    with pytest.raises(CassetteMiss, match="プロコン"):
        src.search(QUERY)


def test_replay_source_client_cannot_reach_network(settings):
    src = make_source(mode(settings, "replay"))
    with pytest.raises(NetworkDisabled):
        src._client.get("https://api.mercari.jp/items/get?id=m1")


def test_no_network_transport_counts_and_raises():
    transport = NoNetworkTransport()
    with pytest.raises(NetworkDisabled):
        httpx.Client(transport=transport).get("https://example.com")
    assert transport.calls == 1


# --- AC-15-3: scrubbing ----------------------------------------------------------


def test_recorded_detail_is_scrubbed(settings):
    rec = make_source(mode(settings, "record"), transport=httpx.MockTransport(Server()))
    rec.get_detail(ITEM_ID)
    files = list((settings.cassette_dir / "demo").glob("*.json"))
    assert len(files) == 1
    text = files[0].read_text("utf-8")
    entry = json.loads(text)
    data = entry["data"]["data"]
    assert "comments" not in data
    for key in ("name", "photo_url", "photo_thumbnail_url"):
        assert key not in data["seller"]
    # P8: the account id and account timestamps are not needed either
    for key in ("id", "register_sms_confirmation_at", "created"):
        assert key not in data["seller"]
    assert "seller-nickname" not in text and "someone" not in text
    assert data["seller"]["ratings"]  # what we need is kept
    assert entry["meta"]["url"].endswith(f"items/get?id={ITEM_ID}")
    assert entry["meta"]["method"] == "GET"
    assert "recorded_at" in entry["meta"]


def test_scrub_does_not_mutate_input_and_ignores_other_shapes():
    raw = detail_with_personal_data()
    before = copy.deepcopy(raw)
    out = scrub_detail(raw)
    assert raw == before
    assert "comments" not in out["data"]
    assert scrub_detail(SEARCH_JSON) == SEARCH_JSON
    assert scrub_detail({"data": None}) == {"data": None}


def test_recorded_search_drops_seller_and_buyer_ids(settings):
    # P8: search items carry sellerId/buyerId, which parsing never uses.
    rec = make_source(mode(settings, "record"), transport=httpx.MockTransport(Server()))
    items = rec.search(QUERY).items
    files = list((settings.cassette_dir / "demo").glob("*.json"))
    data = json.loads(files[0].read_text("utf-8"))["data"]
    assert data["items"] and all("sellerId" not in i and "buyerId" not in i for i in data["items"])
    replay = make_source(mode(settings, "replay"))
    assert replay.search(QUERY).items == items


def test_scrub_response_handles_both_shapes_without_mutating():
    raw = search_with_user_ids()
    out = scrub_response(raw)
    assert raw == search_with_user_ids()
    assert all("sellerId" not in i for i in out["items"])
    assert "id" not in scrub_response(detail_with_personal_data())["data"]["seller"]
    assert scrub_response([1]) == [1]


# --- AC-15-4: record always hits the network; key ignores session id -------------


def test_record_ignores_cache_and_key_is_stable(settings):
    # A warm TTL cache must not short-circuit recording.
    live = make_source(settings, transport=httpx.MockTransport(Server()))
    live.search(QUERY)
    assert isinstance(live.store, FileCache)

    server = Server()
    rec = make_source(mode(settings, "record"), transport=httpx.MockTransport(server))
    rec.search(QUERY)
    rec.search(QUERY)
    assert len(server.requests) == 2  # record never reads a store

    bodies = [json.loads(r.content) for r in server.requests]
    assert bodies[0]["searchSessionId"] != bodies[1]["searchSessionId"]
    assert server.requests[0].headers["DPoP"] != server.requests[1].headers["DPoP"]
    files = list((settings.cassette_dir / "demo").glob("*.json"))
    assert len(files) == 1  # same key despite random session id and DPoP
    meta = json.loads(files[0].read_text("utf-8"))["meta"]
    assert "searchSessionId" not in meta["body"]
    assert meta["body"]["searchCondition"]["keyword"] == "プロコン"


def test_record_does_not_write_ttl_cache(settings):
    rec = make_source(mode(settings, "record"), transport=httpx.MockTransport(Server()))
    rec.search(QUERY)
    assert not settings.cache_dir.exists()


# --- make_source wiring -------------------------------------------------------------


def test_make_source_stores_by_mode(settings):
    assert isinstance(make_source(settings).store, FileCache)
    assert make_source(dataclasses.replace(settings, use_cache=False)).store is None
    rec = make_source(mode(settings, "record"))
    assert isinstance(rec.store, CassetteStore) and rec.store.mode == "record"
    rep = make_source(mode(settings, "replay"))
    assert isinstance(rep.store, CassetteStore) and rep.store.mode == "replay"


def test_cassette_store_rejects_unknown_mode(tmp_path):
    with pytest.raises(ValueError, match="mode"):
        CassetteStore(tmp_path, mode="live")


def test_replay_store_never_writes(tmp_path):
    store = CassetteStore(tmp_path / "x", mode="replay")
    with pytest.raises(RuntimeError):
        store.set("k", {"a": 1}, {"method": "GET", "url": "u", "body": None})


CASSETTES = Path(__file__).parent.parent / "cassettes"


def test_committed_cassettes_are_scrubbed():
    """Every cassette on disk is already scrubbed (guards hand-edits and old recordings)."""
    files = sorted(CASSETTES.glob("*/*.json"))
    assert files, "expected committed cassettes under cassettes/"
    dirty = [
        str(path.relative_to(CASSETTES))
        for path in files
        if (data := json.loads(path.read_text("utf-8"))["data"]) != scrub_response(data)
    ]
    assert not dirty, f"cassettes with other users' data (re-scrub them): {dirty[:5]}"
