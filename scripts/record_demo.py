"""Record the `demo` cassette for eval scenario E1 (T2b, FR-15).

Sends a handful of real, rate-limited requests to Mercari: three sub-queries
for "Switch Pro controller under 20,000 yen, good condition" and the details
of the top two regular items. Responses are scrubbed before they are written
to cassettes/demo/, so the result can be committed.

Usage:  .venv/bin/python scripts/record_demo.py [cassette_name]
Replay: .venv/bin/python -m mercari_shopper ... --replay demo   (after T9)

Since P7 the demo cassette is also topped up through the CLI with the delivery
model (`--record demo`), because the LLM picks its own keywords; see design §7.1.
"""

from __future__ import annotations

import sys

from mercari_shopper.config import Settings
from mercari_shopper.sources import make_source
from mercari_shopper.sources.base import SearchQuery

KEYWORDS = ("プロコン", "Proコントローラー", "Switch Pro コントローラー")
PRICE_MAX = 20000
CONDITIONS = (1, 2, 3)  # "good condition"
DETAILS = 2


def main(name: str = "demo") -> None:
    # The LLM is not used here; Settings only needs placeholder LLM fields.
    settings = Settings(
        llm_provider="anthropic",
        llm_model="unused",
        llm_fast_model="unused",
        api_key="unused",
        http_mode="record",
        cassette=name,
    )
    source = make_source(settings)
    seen: dict[str, object] = {}
    for keyword in KEYWORDS:
        page = source.search(
            SearchQuery(keyword=keyword, price_max=PRICE_MAX, condition_ids=CONDITIONS)
        )
        new = [i for i in page.items if i.id not in seen]
        seen.update((i.id, i) for i in page.items)
        print(f"{keyword!r}: found={page.total_found} returned={len(page.items)} new={len(new)}")

    regular = [i for i in seen.values() if not i.is_shop][:DETAILS]
    for item in regular:
        detail = source.get_detail(item.id)
        print(f"detail {detail.id}: ¥{detail.price} rating={detail.seller_rating}")
    print(f"recorded into {settings.cassette_path}/")


if __name__ == "__main__":
    main(*sys.argv[1:2])
