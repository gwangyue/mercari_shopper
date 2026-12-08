"""Record / replay of raw Mercari JSON (FR-15, ADR-007, design §7.1).

`CassetteStore` plugs into the same `_fetch()` store hook as the TTL cache:
- record: get() always misses, so every request goes to the network; set()
  scrubs other users' data (scrub_response) and writes cassettes/<name>/<key>.json;
- replay: get() returns the recording or raises CassetteMiss; set() is never
  reached. `NoNetworkTransport` backs this up: any real request raises.

Only Mercari data is recorded, never LLM responses.
"""

from __future__ import annotations

import copy
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import httpx  # BaseTransport for the replay-mode network guard

from mercari_shopper.sources.base import SourceError

CASSETTE_MODES = ("record", "replay")
# Other users' data the agent never needs: nickname and avatar (AC-15-3), plus the
# account id and account timestamps (P8). Ratings and counts are kept.
SELLER_PERSONAL_FIELDS = (
    "name",
    "photo_url",
    "photo_thumbnail_url",
    "id",
    "register_sms_confirmation_at",
    "created",
)
SEARCH_ITEM_USER_FIELDS = ("sellerId", "buyerId")  # other users' data the agent never needs


class CassetteMiss(SourceError):
    """Replay asked for a request that the cassette does not contain."""


class NetworkDisabled(SourceError):
    """A network request was attempted in replay mode (a bug: replay is offline)."""


def scrub_detail(response: Any) -> Any:
    """Return a copy of an items/get response without other users' personal data.

    Drops `data.comments` and the seller's nickname, avatar, account id and account
    timestamps. Other shapes (e.g. search responses) are returned unchanged.
    """
    if not isinstance(response, dict) or not isinstance(response.get("data"), dict):
        return response
    out = copy.deepcopy(response)
    data = out["data"]
    data.pop("comments", None)  # other users' data the agent never needs
    seller = data.get("seller")
    if isinstance(seller, dict):
        for key in SELLER_PERSONAL_FIELDS:
            seller.pop(key, None)
    return out


def scrub_search(response: Any) -> Any:
    """Return a copy of an entities:search response without seller / buyer ids."""
    if not isinstance(response, dict) or not isinstance(response.get("items"), list):
        return response
    out = copy.deepcopy(response)
    for item in out["items"]:
        if isinstance(item, dict):
            for key in SEARCH_ITEM_USER_FIELDS:
                item.pop(key, None)
    return out


def scrub_response(response: Any) -> Any:
    """Scrub a search or detail response before it is written to a cassette."""
    return scrub_search(scrub_detail(response))


def _describe(meta: dict[str, Any] | None) -> str:
    if not meta:
        return "request"
    text = f"{meta.get('method', '?')} {meta.get('url', '?')}"
    body = meta.get("body")
    if isinstance(body, dict):
        keyword = (body.get("searchCondition") or {}).get("keyword")
        if keyword:
            text += f" keyword={keyword!r}"
    return text


class CassetteStore:
    """One JSON file per request: {"meta": {...}, "data": <scrubbed response>}. No TTL."""

    def __init__(self, directory: Path | str, mode: str) -> None:
        if mode not in CASSETTE_MODES:
            raise ValueError(f"cassette mode must be one of {CASSETTE_MODES}, got {mode!r}")
        self.directory = Path(directory)
        self.mode = mode

    @property
    def name(self) -> str:
        return self.directory.name

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str, meta: dict[str, Any] | None = None) -> Any | None:
        if self.mode == "record":
            return None  # always fetch fresh data while recording (AC-15-4)
        try:
            return json.loads(self._path(key).read_text("utf-8"))["data"]
        except FileNotFoundError:
            raise CassetteMiss(
                f"cassette {self.name!r} has no recording for {_describe(meta)}; "
                "replay is offline, so only recorded requests can be answered"
            ) from None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CassetteMiss(
                f"cassette {self.name!r}: recording for {_describe(meta)} is unreadable ({exc})"
            ) from exc

    def set(self, key: str, data: Any, meta: dict[str, Any] | None = None) -> None:
        if self.mode != "record":
            raise RuntimeError("a replay cassette is read-only")
        self.directory.mkdir(parents=True, exist_ok=True)
        entry = {
            "meta": {**(meta or {}), "recorded_at": int(time.time())},
            "data": scrub_response(data),
        }
        path = self._path(key)
        # A unique temp name: parallel tool calls may write the same key at once.
        tmp = path.with_name(f"{path.stem}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(entry, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, path)


class NoNetworkTransport(httpx.BaseTransport):
    """httpx transport that refuses every request; `calls` counts attempts."""

    def __init__(self) -> None:
        self.calls = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        raise NetworkDisabled(
            f"network access is disabled in replay mode ({request.method} {request.url})"
        )
