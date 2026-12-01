"""P3 spike (throwaway code): can plain Python get Mercari search results?

Question this spike answers: can we call api.mercari.jp directly, without a
browser, by generating our own DPoP proof (ES256 JWT signed with a throwaway
key)? If yes, save real responses as test fixtures.

This is NOT production code: no error handling, no abstractions.
Usage:  .venv/bin/python spikes/try_api.py
"""

import base64
import json
import time
import uuid
from pathlib import Path

import httpx  # HTTP client
from cryptography.hazmat.primitives import hashes  # SHA-256 for the ES256 signature
from cryptography.hazmat.primitives.asymmetric import ec  # P-256 key pair for DPoP
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

SEARCH_URL = "https://api.mercari.jp/v2/entities:search"
ITEM_URL = "https://api.mercari.jp/items/get"
FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class DPoP:
    """One throwaway key per process, one signed proof per request."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        nums = self.key.public_key().public_numbers()
        self.jwk = {
            "crv": "P-256",
            "kty": "EC",
            "x": b64url(nums.x.to_bytes(32, "big")),
            "y": b64url(nums.y.to_bytes(32, "big")),
        }
        self.device_uuid = str(uuid.uuid4())

    def proof(self, method: str, url: str) -> str:
        header = {"typ": "dpop+jwt", "alg": "ES256", "jwk": self.jwk}
        payload = {
            "iat": int(time.time()),
            "jti": str(uuid.uuid4()),
            "htu": url,
            "htm": method,
            "uuid": self.device_uuid,
        }
        signing_input = f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(payload).encode())}"
        der = self.key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")  # JWS wants raw r||s
        return f"{signing_input}.{b64url(sig)}"


def headers(dpop: DPoP, method: str, url: str) -> dict:
    return {
        "DPoP": dpop.proof(method, url),
        "X-Platform": "web",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ja",
        "Content-Type": "application/json",
    }


def search(client: httpx.Client, dpop: DPoP, keyword: str, **cond) -> dict:
    body = {
        "userId": "",
        "pageSize": 30,
        "pageToken": "",
        "searchSessionId": uuid.uuid4().hex,
        "indexRouting": "INDEX_ROUTING_UNSPECIFIED",
        "thumbnailTypes": [],
        "searchCondition": {
            "keyword": keyword,
            "excludeKeyword": "",
            "sort": cond.get("sort", "SORT_SCORE"),
            "order": cond.get("order", "ORDER_DESC"),
            "status": ["STATUS_ON_SALE"],
            "sizeId": [],
            "categoryId": [],
            "brandId": [],
            "sellerId": [],
            "priceMin": cond.get("price_min", 0),
            "priceMax": cond.get("price_max", 0),
            "itemConditionId": cond.get("conditions", []),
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
    r = client.post(SEARCH_URL, json=body, headers=headers(dpop, "POST", SEARCH_URL))
    print(f"search {keyword!r}: HTTP {r.status_code}")
    r.raise_for_status()
    return r.json()


def item_detail(client: httpx.Client, dpop: DPoP, item_id: str) -> dict:
    r = client.get(ITEM_URL, params={"id": item_id}, headers=headers(dpop, "GET", ITEM_URL))
    print(f"item {item_id}: HTTP {r.status_code}")
    r.raise_for_status()
    return r.json()


def scrub_detail(d: dict) -> dict:
    """Drop data about people that tests never need (other users' comments, seller name/photo)."""
    data = d.get("data", {})
    data.pop("comments", None)
    seller = data.get("seller", {})
    for k in ("name", "photo_url", "photo_thumbnail_url"):
        seller.pop(k, None)
    return d


def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    dpop = DPoP()
    with httpx.Client(timeout=10) as client:
        res = search(client, dpop, "プロコン", price_max=5000, conditions=[1, 2, 3])
        items = res.get("items", [])
        print(f"  numFound={res.get('meta', {}).get('numFound')} items={len(items)}")
        for it in items[:3]:
            print(f"  {it['id']} ¥{it['price']} cond={it['itemConditionId']} {it['name'][:40]}")
        (FIXTURES / "search_procon.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))

        time.sleep(1.5)  # be polite: never burst requests
        first = next(i for i in items if i.get("itemType") == "ITEM_TYPE_MERCARI")
        detail = scrub_detail(item_detail(client, dpop, first["id"]))
        seller = detail["data"]["seller"]
        print(f"  seller ratings={seller.get('ratings')} star={seller.get('star_rating_score')}")
        (FIXTURES / "item_detail.json").write_text(json.dumps(detail, ensure_ascii=False, indent=1))
    print(f"fixtures written to {FIXTURES}")


if __name__ == "__main__":
    main()
