"""Builders for test data (Items, UserRequests)."""

from __future__ import annotations

from typing import Any

from mercari_shopper.models import Item, UserRequest, condition_name


def make_item(item_id: str = "m1", **kw: Any) -> Item:
    cid = kw.pop("condition_id", 3)
    base: dict[str, Any] = dict(
        id=item_id,
        name=f"item {item_id}",
        price=1000,
        condition_id=cid,
        condition=condition_name(cid),
        status="on_sale",
        url=f"https://jp.mercari.com/item/{item_id}",
        thumbnail_url=None,
        is_shop=False,
        brand=None,
    )
    base.update(kw)
    return Item(**base)


def make_request(**kw: Any) -> UserRequest:
    base: dict[str, Any] = dict(intent="shopping", input_language="zh", product="プロコン")
    base.update(kw)
    return UserRequest(**base)
