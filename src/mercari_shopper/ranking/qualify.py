"""Deterministic qualification against the user's original request (FR-08)."""

from __future__ import annotations

from collections.abc import Iterable

from mercari_shopper.models import Item, Qualification, UserRequest


def qualify(item: Item, request: UserRequest, risk_words: Iterable[str]) -> Qualification:
    """Judge one item against the request the user made, not the search parameters.

    - qualified: price within [budget_min, budget_max] and status on_sale;
    - relaxed ["condition"]: worse than the worst condition the user accepted
      (or unknown while the user asked for one); the item is kept;
    - risk_flags: configured risk words found in the name or description;
      flagged items are kept because the user may want them (e.g. parts).
    """
    within_budget = (request.budget_max is None or item.price <= request.budget_max) and (
        request.budget_min is None or item.price >= request.budget_min
    )
    qualified = within_budget and item.status == "on_sale"

    relaxed: list[str] = []
    if request.condition_ids and (
        item.condition_id is None or item.condition_id > max(request.condition_ids)
    ):
        relaxed.append("condition") # worse than the user's accepted condition

    text = f"{item.name}\n{item.description or ''}".lower()
    risk_flags = [w for w in risk_words if w.lower() in text] 

    return Qualification(qualified=qualified, relaxed=relaxed, risk_flags=risk_flags)
