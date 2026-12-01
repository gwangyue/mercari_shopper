"""Builders for test data (Items, UserRequests, ToolContexts)."""

from __future__ import annotations

import dataclasses
from typing import Any

from mercari_shopper.agent.state import CandidatePool, RunState
from mercari_shopper.config import Settings
from mercari_shopper.models import Item, UserRequest, condition_name
from mercari_shopper.ranking import make_judge, make_ranker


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


def make_settings(**overrides: Any) -> Settings:
    base = Settings(llm_provider="anthropic", llm_model="m", llm_fast_model="m", api_key="k")
    return dataclasses.replace(base, **overrides)


def make_ctx(
    source: Any,
    request: UserRequest | None = None,
    sink: Any = None,
    output_lang: str = "zh",
    **settings_overrides: Any,
):
    """A ToolContext wired with real ranker/judge, a fresh RunState and the given source."""
    from fakes import RecordingSink

    from mercari_shopper.tools.base import ToolContext

    settings = make_settings(**settings_overrides)
    request = request or make_request()
    return ToolContext(
        settings=settings,
        source=source,
        ranker=make_ranker(settings),
        judge=make_judge(settings),
        request=request,
        state=RunState(pool=CandidatePool(request, settings.risk_words)),
        sink=sink if sink is not None else RecordingSink(),
        output_lang=output_lang,
    )
