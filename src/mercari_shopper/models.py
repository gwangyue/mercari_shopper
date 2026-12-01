"""Data models and Mercari JSON parsing (design §4, FR-06).

The search API returns `price`, `itemConditionId` and `numFound` as strings,
while the detail API returns `price` as an int; the parsers normalise both.
Optional fields that are missing or null become None and never raise
(AC-06-1). `name` and `description` are seller-written, untrusted text: they
are stored as-is here and sanitised only when shown to the LLM (ADR-003).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (  # typed models and validation
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

ITEM_URL = "https://jp.mercari.com/item/{id}"
SHOP_ITEM_URL = "https://jp.mercari.com/shops/product/{id}"
SHOP_ITEM_TYPE = "ITEM_TYPE_BEYOND"
SEARCH_STATUS_PREFIX = "ITEM_STATUS_"

# Mercari item condition ids (docs/03_recon.md §5).
CONDITION_NAMES: dict[int, str] = {
    1: "新品、未使用",
    2: "未使用に近い",
    3: "目立った傷や汚れなし",
    4: "やや傷や汚れあり",
    5: "傷や汚れあり",
    6: "全体的に状態が悪い",
}


class ItemParseError(ValueError):
    """A raw Mercari item lacks a required field or has an unusable value."""


class Item(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str  # untrusted
    price: int  # JPY
    condition_id: int | None
    condition: str | None  # Japanese condition name
    status: str  # normalised: on_sale / trading / sold_out / unknown ...
    url: str
    thumbnail_url: str | None
    is_shop: bool  # ITEM_TYPE_BEYOND (Mercari Shops)
    brand: str | None
    description: str | None = None  # detail API only; untrusted
    seller_rating: float | None = None  # good / (good + normal + bad); detail only
    seller_review_count: int | None = None


NULL_STRINGS = {"", "null", "none", "n/a", "unknown"}


class UserRequest(BaseModel):
    """Gate output: intent and slots (FR-01, FR-02).

    Its JSON Schema is the `classify_query` tool's input schema, so the field
    descriptions are instructions to the gate LLM.
    """

    intent: Literal["shopping", "non_shopping", "unclear"] = Field(
        description="shopping: wants to buy something on Mercari; non_shopping: anything else; "
        "unclear: cannot tell yet"
    )
    product: str | None = Field(
        default=None, description="What to buy, as a short concrete noun phrase; null if unknown"
    )
    budget_min: int | None = Field(default=None, ge=0, description="Minimum price in JPY")
    budget_max: int | None = Field(
        default=None, ge=0, description="Maximum price in JPY, e.g. 2万円 -> 20000"
    )
    condition_ids: list[int] = Field(
        default_factory=list,
        description="Acceptable Mercari condition ids 1-6 (1=new ... 6=poor); "
        "'good condition' -> [1, 2, 3]; empty = any condition",
    )
    other_constraints: list[str] = Field(
        default_factory=list, description="Soft needs, e.g. colour, gift, Japanese version"
    )
    missing_slots: list[str] = Field(
        default_factory=list, description="Important slots the user did not give, e.g. product"
    )
    input_language: Literal["zh", "en", "ja"] = Field(description="Language the user wrote in")
    clarifying_question: str | None = Field(
        default=None,
        description="One short question in the user's language when the product is unknown",
    )
    reply: str | None = Field(
        default=None,
        description="For non_shopping only: a polite reply in the user's language that says "
        "what you can help with",
    )
    assumptions: list[str] = Field(
        default_factory=list,
        description="Reasonable assumptions in the user's language if you had to guess",
    )

    @field_validator("product", "clarifying_question", "reply", mode="before")
    @classmethod
    def _placeholder_is_none(cls, value: object) -> object:
        # Observed live (T7, Gemini): a missing product sent as the string "null".
        if isinstance(value, str) and value.strip().lower() in NULL_STRINGS:
            return None
        return value

    @field_validator("condition_ids")
    @classmethod
    def _known_conditions(cls, value: list[int]) -> list[int]:
        bad = [c for c in value if c not in CONDITION_NAMES]
        if bad:
            raise ValueError(f"condition_ids must be within 1-6, got {bad}")
        return value

    @model_validator(mode="after")
    def _budget_order(self) -> UserRequest:
        if (
            self.budget_min is not None
            and self.budget_max is not None
            and self.budget_min > self.budget_max
        ):
            raise ValueError("budget_min must not exceed budget_max")
        return self


class Qualification(BaseModel):
    """Output of qualify() (FR-08)."""

    qualified: bool  # within budget and on sale
    relaxed: list[str] = Field(default_factory=list)  # e.g. ["condition"]
    risk_flags: list[str] = Field(default_factory=list)


class ScoredItem(BaseModel):
    """Ranker output."""

    item: Item
    q: Qualification
    score: float
    breakdown: dict[str, float]


class Recommendation(BaseModel):
    item_id: str
    reason: str
    tags: list[str] = Field(default_factory=list)
    title_gloss: str


class FinalAnswer(BaseModel):
    recommendations: list[Recommendation] = Field(max_length=3)
    shortfall_note: str | None  # required when fewer than 3 (FR-10, checked by submit)
    assumptions: list[str] = Field(default_factory=list)  # non-interactive (FR-02)
    degraded: bool = False  # fallback path was used (AC-03-4)


# --- parsing -----------------------------------------------------------------


def condition_name(condition_id: int | None) -> str | None:
    return CONDITION_NAMES.get(condition_id) if condition_id is not None else None


def _to_int(value: Any) -> int | None:
    """Convert an int or numeric string to int; anything else gives None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _condition_id(value: Any) -> int | None:
    cid = _to_int(value)
    return cid if cid in CONDITION_NAMES else None


def _normalise_status(value: Any) -> str:
    """`ITEM_STATUS_ON_SALE` (search) and `on_sale` (detail) both -> `on_sale`."""
    if not isinstance(value, str) or not value:
        return "unknown"
    if value.startswith(SEARCH_STATUS_PREFIX):
        value = value[len(SEARCH_STATUS_PREFIX) :]
    return value.lower()


def _required(raw: dict[str, Any], key: str) -> Any:
    value = raw.get(key)
    if value is None or value == "":
        raise ItemParseError(f"item is missing required field {key!r}")
    return value


def parse_search_item(raw: dict[str, Any]) -> Item:
    """Build an Item from one element of the search API's `items` array."""
    item_id = str(_required(raw, "id"))
    name = str(_required(raw, "name"))
    price = _to_int(_required(raw, "price"))
    if price is None:
        raise ItemParseError(f"item {item_id}: price {raw['price']!r} is not a number")

    is_shop = raw.get("itemType") == SHOP_ITEM_TYPE
    thumbnails = raw.get("thumbnails") or []
    brand = raw.get("itemBrand") or {}
    cid = _condition_id(raw.get("itemConditionId"))

    return Item(
        id=item_id,
        name=name,
        price=price,
        condition_id=cid,
        condition=condition_name(cid),
        status=_normalise_status(raw.get("status")),
        url=(SHOP_ITEM_URL if is_shop else ITEM_URL).format(id=item_id),
        thumbnail_url=thumbnails[0] if thumbnails else None,
        is_shop=is_shop,
        brand=(brand.get("name") or None) if isinstance(brand, dict) else None,
    )


def _seller_stats(seller: Any) -> tuple[float | None, int | None]:
    """Return (positive rating ratio, review count) from `data.seller`."""
    if not isinstance(seller, dict):
        return None, None
    ratings = seller.get("ratings") or {}
    counts = [_to_int(ratings.get(k)) or 0 for k in ("good", "normal", "bad")]
    total = sum(counts)
    review_count = _to_int(seller.get("num_ratings"))
    if review_count is None and ratings:
        review_count = total
    rating = counts[0] / total if total > 0 else None
    return rating, review_count


def merge_detail(item: Item, raw_detail: dict[str, Any]) -> Item:
    """Return a copy of `item` enriched with the detail API's `data` object.

    Fields absent from the detail keep their search values.
    """
    detail_id = raw_detail.get("id")
    if detail_id is not None and str(detail_id) != item.id:
        raise ItemParseError(f"detail id {detail_id!r} does not match item id {item.id!r}")

    update: dict[str, Any] = {}

    price = _to_int(raw_detail.get("price"))
    if price is not None:
        update["price"] = price

    if raw_detail.get("status"):
        update["status"] = _normalise_status(raw_detail["status"])

    condition = raw_detail.get("item_condition")
    if isinstance(condition, dict):
        cid = _condition_id(condition.get("id"))
        if cid is not None:
            update["condition_id"] = cid
            update["condition"] = condition.get("name") or condition_name(cid)

    description = raw_detail.get("description")
    if isinstance(description, str):
        update["description"] = description

    rating, review_count = _seller_stats(raw_detail.get("seller"))
    if rating is not None:
        update["seller_rating"] = rating
    if review_count is not None:
        update["seller_review_count"] = review_count

    return item.model_copy(update=update)


def parse_detail_item(raw_detail: dict[str, Any]) -> Item:
    """Build a full Item from the detail API's `data` object alone.

    The detail API only serves regular items (Shops items return HTTP 400), so
    the item is never a Shops item. Seller stats and description come from
    `merge_detail`.
    """
    item_id = str(_required(raw_detail, "id"))
    name = str(_required(raw_detail, "name"))
    price = _to_int(_required(raw_detail, "price"))
    if price is None:
        raise ItemParseError(f"item {item_id}: price {raw_detail['price']!r} is not a number")
    thumbnails = raw_detail.get("thumbnails") or []
    brand = raw_detail.get("item_brand") or {}
    base = Item(
        id=item_id,
        name=name,
        price=price,
        condition_id=None,
        condition=None,
        status=_normalise_status(raw_detail.get("status")),
        url=ITEM_URL.format(id=item_id),
        thumbnail_url=thumbnails[0] if thumbnails else None,
        is_shop=False,
        brand=(brand.get("name") or None) if isinstance(brand, dict) else None,
    )
    return merge_detail(base, raw_detail)
