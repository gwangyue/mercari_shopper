"""MercariSource: Mercari Japan's internal web API (design §7, ADR-002).

Responsibilities: DPoP-signed requests, a thread-safe minimum interval between
requests, retries with exponential backoff, an optional raw-JSON store (TTL
cache, or a cassette for record/replay, ADR-007), and turning every failure
into a readable SourceError.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx  # HTTP client for api.mercari.jp

from mercari_shopper.config import Settings
from mercari_shopper.models import Item, ItemParseError, parse_detail_item, parse_search_item
from mercari_shopper.sources.base import (
    DetailUnavailable,
    RawStore,
    SearchPage,
    SearchQuery,
    SourceError,
)
from mercari_shopper.sources.cache import cache_key
from mercari_shopper.sources.dpop import DPoP

SEARCH_URL = "https://api.mercari.jp/v2/entities:search"
DETAIL_URL = "https://api.mercari.jp/items/get"

# Verified live (docs/03_recon.md): SORT_CREATED_TIME orders by `updated`
# descending (the site's 新しい順) and ignores `order`.
SORT_MAP = {
    "relevance": ("SORT_SCORE", "ORDER_DESC"),
    "price_asc": ("SORT_PRICE", "ORDER_ASC"),
    "newest": ("SORT_CREATED_TIME", "ORDER_DESC"),
}
RETRY_STATUSES = {429, 500, 502, 503, 504}


class MercariSource:
    name = "mercari"

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.Client | None = None,
        store: RawStore | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self.store = store
        self._client = client or httpx.Client(timeout=settings.timeout_s)
        self._dpop = DPoP()
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last_request: float | None = None

    # --- public API -------------------------------------------------------

    def search(self, q: SearchQuery) -> SearchPage:
        body = self._search_body(q)
        # searchSessionId is random per request, so it is kept out of the store key.
        data = self._fetch(
            "search",
            "POST",
            SEARCH_URL,
            key_body=body,
            json_body={**body, "searchSessionId": uuid.uuid4().hex},
        )
        items = []
        for raw in data.get("items") or []:
            try:
                items.append(parse_search_item(raw))
            except ItemParseError:
                continue  # one malformed item must not sink the whole page
        try:
            total = int((data.get("meta") or {}).get("numFound"))
        except (TypeError, ValueError):
            total = len(items)
        return SearchPage(items=items, total_found=total)

    def get_detail(self, item_id: str) -> Item:
        if not item_id.startswith("m"):
            # Verified live: items/get answers 400 InvalidArgument for Shops ids.
            raise DetailUnavailable(
                f"item {item_id} is a Mercari Shops item; the detail API does not support it"
            )
        url = f"{DETAIL_URL}?id={item_id}"
        try:
            data = self._fetch("item detail", "GET", url)
        except _NotFound as exc:
            raise DetailUnavailable(f"item {item_id} was not found (deleted or private)") from exc
        try:
            return parse_detail_item(data.get("data") or {})
        except ItemParseError as exc:
            raise SourceError(f"Mercari item detail for {item_id} is malformed: {exc}") from exc

    # --- internals --------------------------------------------------------

    def _search_body(self, q: SearchQuery) -> dict[str, Any]:
        sort, order = SORT_MAP[q.sort]
        return {
            "userId": "",
            "pageSize": self.settings.max_results_per_query,
            "pageToken": "",
            "indexRouting": "INDEX_ROUTING_UNSPECIFIED",
            "thumbnailTypes": [],
            "searchCondition": {
                "keyword": q.keyword,
                "excludeKeyword": "",
                "sort": sort,
                "order": order,
                "status": ["STATUS_ON_SALE"],
                "sizeId": [],
                "categoryId": [],
                "brandId": [],
                "sellerId": [],
                "priceMin": q.price_min or 0,  # 0 = no bound
                "priceMax": q.price_max or 0,
                "itemConditionId": list(q.condition_ids),
                "shippingPayerId": [],
                "shippingFromArea": [],
                "shippingMethod": [],
                "colorId": [],
                "hasCoupon": False,
                "attributes": [],
                "itemTypes": [],
                "skuIds": [],
            },
            "defaultDatasets": [],
            "serviceFrom": "suruga",
            "withItemBrand": True,
            "withItemSize": False,
            "withItemPromotions": False,
            "withItemSizes": False,
            "withShopname": True,
        }

    def _headers(self, method: str, url: str) -> dict[str, str]:
        return {
            "DPoP": self._dpop.proof(method, url),
            "X-Platform": "web",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "ja",
            "Content-Type": "application/json",
        }

    def _wait_turn(self) -> None:
        """Block until at least request_interval_s has passed since the last request."""
        with self._lock:
            if self._last_request is not None:
                wait = self._last_request + self.settings.request_interval_s - self._clock()
                if wait > 0:
                    self._sleep(wait)
            self._last_request = self._clock()

    def _fetch(
        self,
        label: str,
        method: str,
        url: str,
        key_body: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Store lookup -> network on a miss -> write back (the hook ADR-007 relies on)."""
        key = cache_key(method, url, key_body)
        meta = {"method": method, "url": url, "body": key_body}
        if self.store is not None:
            stored = self.store.get(key, meta)
            if stored is not None:
                return stored
        data = self._request_with_retry(label, method, url, json_body)
        if self.store is not None:
            self.store.set(key, data, meta)
        return data

    def _request_with_retry(
        self, label: str, method: str, url: str, json_body: dict[str, Any] | None
    ) -> dict[str, Any]:
        attempts = 1 + self.settings.retries
        problem = ""
        for attempt in range(attempts):
            if attempt:
                self._sleep(2 ** (attempt - 1))  # 1s, 2s, ...
            self._wait_turn()
            try:
                resp = self._client.request(
                    method,
                    url,
                    json=json_body,
                    headers=self._headers(method, url),
                    timeout=self.settings.timeout_s,
                )
            except httpx.TimeoutException:
                problem = f"timed out after {self.settings.timeout_s}s"
                continue
            except httpx.TransportError as exc:
                problem = f"network error ({type(exc).__name__})"
                continue

            if resp.status_code in RETRY_STATUSES:
                problem = f"HTTP {resp.status_code}"
                continue
            if resp.status_code == 404:
                raise _NotFound(f"Mercari {label} API returned HTTP 404")
            if resp.status_code in (401, 403):
                raise SourceError(
                    f"Mercari {label} API rejected the request (HTTP {resp.status_code}); "
                    "the API or its DPoP check may have changed"
                )
            if resp.status_code >= 400:
                raise SourceError(f"Mercari {label} API returned HTTP {resp.status_code}")
            try:
                data = resp.json()
            except ValueError as exc:
                raise SourceError(f"Mercari {label} API returned a non-JSON response") from exc
            if not isinstance(data, dict):
                raise SourceError(f"Mercari {label} API returned unexpected JSON")
            return data

        raise SourceError(f"Mercari {label} API failed after {attempts} attempts: {problem}")


class _NotFound(SourceError):
    """HTTP 404; get_detail turns it into DetailUnavailable."""
