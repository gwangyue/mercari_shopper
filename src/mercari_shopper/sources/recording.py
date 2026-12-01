"""Record / replay of raw Mercari JSON (FR-15, ADR-007, design §7.1).

`CassetteStore` plugs into the same `_fetch()` store hook as the TTL cache:
- record: get() always misses, so every request goes to the network; set()
  scrubs personal data and writes cassettes/<name>/<key>.json;
- replay: get() returns the recording or raises CassetteMiss; set() is never
  reached. `NoNetworkTransport` backs this up: any real request raises.

Only Mercari data is recorded, never LLM responses.
"""

from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx  # BaseTransport for the replay-mode network guard

from mercari_shopper.sources.base import SourceError

CASSETTE_MODES = ("record", "replay")
SELLER_PERSONAL_FIELDS = ("name", "photo_url", "photo_thumbnail_url")


class CassetteMiss(SourceError):
    """Replay asked for a request that the cassette does not contain."""


class NetworkDisabled(SourceError):
    """A network request was attempted in replay mode (a bug: replay is offline)."""


def scrub_detail(response: Any) -> Any:
    """Return a copy of an items/get response without other users' personal data.

    Drops `data.comments` and the seller's nickname and avatar. Other shapes
    (e.g. search responses) are returned unchanged.
    """
    if not isinstance(response, dict) or not isinstance(response.get("data"), dict):
        return response
    out = copy.deepcopy(response)
    data = out["data"]
    data.pop("comments", None)
    seller = data.get("seller")
    if isinstance(seller, dict):
        for key in SELLER_PERSONAL_FIELDS:
            seller.pop(key, None)
    return out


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
            "data": scrub_detail(data),
        }
        path = self._path(key)
        tmp = path.with_suffix(".tmp")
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
