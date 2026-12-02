"""Recommendation cards for the terminal and a standalone HTML report (design §14, FR-11/12).

Listing titles are untrusted: in the terminal they are appended as plain rich
Text (never parsed as markup) with control characters removed (`terminal_safe`);
in HTML everything is escaped and only https:// URLs are used in href/src.
"""

from __future__ import annotations

import html
import unicodedata
from collections.abc import Mapping
from pathlib import Path

from rich.console import Console  # terminal output
from rich.panel import Panel  # one bordered card per recommendation
from rich.style import Style  # clickable link style
from rich.text import Text  # markup-free text for untrusted strings

from mercari_shopper.models import FinalAnswer, Item, Qualification, Recommendation

LABELS = {
    "zh": {
        "title": "推荐",
        "price": "价格",
        "condition": "成色",
        "seller": "卖家",
        "rating": "好评率 {pct}（{n} 条评价）",
        "tags": "标签",
        "reason": "理由",
        "link": "链接",
        "assumptions": "假设",
        "shortfall": "说明",
        "none": "没有找到足够合适的商品。",
        "degraded": "⚠️ 已达到步数上限，以下是按规则选出的候选，未经 AI 精选。",
        "relaxed": "⚠️ 成色低于你的要求",
        "risk": "⚠️ 风险词",
        "shop": "Mercari Shops 商品",
        "query": "需求",
    },
    "en": {
        "title": "Recommendations",
        "price": "Price",
        "condition": "Condition",
        "seller": "Seller",
        "rating": "{pct} positive ({n} reviews)",
        "tags": "Tags",
        "reason": "Why",
        "link": "Link",
        "assumptions": "Assumptions",
        "shortfall": "Note",
        "none": "No item fit well enough.",
        "degraded": "⚠️ Step limit reached: these were picked by rule, not by the AI's judgment.",
        "relaxed": "⚠️ Condition below what you asked for",
        "risk": "⚠️ Risk words",
        "shop": "Mercari Shops item",
        "query": "Request",
    },
    "ja": {
        "title": "おすすめ",
        "price": "価格",
        "condition": "状態",
        "seller": "出品者",
        "rating": "評価 {pct}（{n}件）",
        "tags": "タグ",
        "reason": "理由",
        "link": "リンク",
        "assumptions": "仮定",
        "shortfall": "補足",
        "none": "条件に十分合う商品が見つかりませんでした。",
        "degraded": "⚠️ ステップ上限に達したため、ルールで選んだ候補です（AI による精査なし）。",
        "relaxed": "⚠️ 希望より状態が低い",
        "risk": "⚠️ 注意ワード",
        "shop": "メルカリShops の商品",
        "query": "リクエスト",
    },
}


def terminal_safe(text: str) -> str:
    """Drop control and format characters (Unicode category C*) except newlines.

    rich removes BEL, BS and CR but passes ESC through, so seller or LLM text could
    otherwise send escape sequences (window title, OSC 52 clipboard writes, fake
    hyperlinks, screen clears) to the user's terminal.
    """
    return "".join(ch for ch in text if ch == "\n" or not unicodedata.category(ch).startswith("C"))


def _labels(lang: str) -> dict[str, str]:
    return LABELS.get(lang, LABELS["en"])


def _rating(item: Item, lang: str) -> str | None:
    if item.seller_rating is None:
        return None
    pct = f"{item.seller_rating * 100:.1f}%"
    return _labels(lang)["rating"].format(pct=pct, n=item.seller_review_count or 0)


def _warnings(q: Qualification | None, lang: str) -> list[str]:
    if q is None:
        return []
    labels = _labels(lang)
    out = []
    if "condition" in q.relaxed:
        out.append(labels["relaxed"])
    if q.risk_flags:
        out.append(f"{labels['risk']}：{'、'.join(q.risk_flags)}")
    return out


def _safe_url(url: str | None) -> str | None:
    return url if url and url.startswith("https://") else None


# --- terminal ---------------------------------------------------------------------------


def _card(
    n: int, rec: Recommendation, item: Item | None, q: Qualification | None, lang: str
) -> Panel:
    labels = _labels(lang)
    body = Text()
    if item is None:  # should not happen: submit validates ids against the pool
        body.append(terminal_safe(rec.item_id), style="bold")
        return Panel(body, title=Text(f"#{n}"), title_align="left")

    safe = terminal_safe
    body.append(safe(item.name), style="bold")
    body.append("\n")
    body.append(safe(rec.title_gloss), style="italic")
    body.append(f"\n{labels['price']}  ")
    body.append(f"¥{item.price:,}", style="bold")
    body.append(f"    {labels['condition']}  {safe(item.condition or '?')}")
    rating = _rating(item, lang)
    if rating:
        body.append(f"    {labels['seller']}  {rating}")
    if item.is_shop:
        body.append(f"    ({labels['shop']})")
    body.append(f"\n{labels['tags']}  " + " ".join(f"#{safe(t)}" for t in rec.tags))
    body.append(f"\n{labels['reason']}  {safe(rec.reason)}")
    warnings = _warnings(q, lang)
    for w in warnings:
        body.append(f"\n{w}", style="yellow")
    body.append(f"\n{labels['link']}  ")
    body.append(item.url, style=Style(link=item.url, underline=True))
    return Panel(
        body,
        title=Text(f"#{n} · ¥{item.price:,}"),
        title_align="left",
        border_style="yellow" if warnings else "green",
    )


def print_answer(
    console: Console,
    final: FinalAnswer,
    items: Mapping[str, Item],
    quals: Mapping[str, Qualification],
    lang: str,
) -> None:
    labels = _labels(lang)
    if final.degraded:
        console.print(Text(labels["degraded"], style="bold yellow"))
    if final.assumptions:
        console.print(Text(f"{labels['assumptions']}:", style="bold"))
        for a in final.assumptions:
            console.print(Text(f"  · {terminal_safe(a)}"))
    if not final.recommendations:
        console.print(Text(labels["none"], style="bold"))
    for n, rec in enumerate(final.recommendations, start=1):
        console.print(_card(n, rec, items.get(rec.item_id), quals.get(rec.item_id), lang))
    if final.shortfall_note:
        console.print(
            Text(f"{labels['shortfall']}: ", style="bold")
            + Text(terminal_safe(final.shortfall_note))
        )


# --- HTML (AC-11-2) -----------------------------------------------------------------------

_CSS = """
body{font-family:system-ui,-apple-system,"Hiragino Sans","PingFang SC",sans-serif;
max-width:860px;margin:2rem auto;padding:0 1rem;color:#1f2328;background:#fff}
h1{font-size:1.4rem}.query{color:#57606a}
.card{display:flex;gap:1rem;border:1px solid #d0d7de;border-radius:10px;padding:1rem;margin:1rem 0}
.card.warn{border-color:#d4a72c;background:#fff8e1}
.card img{width:140px;height:140px;object-fit:cover;border-radius:6px;flex:none}
.name{font-weight:600}.gloss{color:#57606a;font-style:italic}
.price{font-size:1.2rem;font-weight:700}.tag{background:#eef1f4;border-radius:4px;
padding:0 .4rem;margin-right:.3rem;font-size:.85rem}.warning{color:#9a6700}
.note{background:#f6f8fa;border-radius:8px;padding:.8rem 1rem}
"""


def _html_card(
    n: int, rec: Recommendation, item: Item | None, q: Qualification | None, lang: str
) -> str:
    e = html.escape
    labels = _labels(lang)
    if item is None:
        return f'<div class="card"><div>#{n} {e(rec.item_id)}</div></div>'
    warnings = _warnings(q, lang)
    thumb = _safe_url(item.thumbnail_url)
    link = _safe_url(item.url)
    img = f'<img src="{e(thumb)}" alt="{e(item.name)}">' if thumb else ""
    rating = _rating(item, lang)
    tags = "".join(f'<span class="tag">#{e(t)}</span>' for t in rec.tags)
    warn = "".join(f'<div class="warning">{e(w)}</div>' for w in warnings)
    href = (
        f'<a href="{e(link)}" target="_blank" rel="noopener noreferrer">{e(link)}</a>'
        if link
        else ""
    )
    # Pieces are built first: nested f-strings that reuse quotes need Python 3.12+.
    card_class = "card warn" if warnings else "card"
    condition = e(item.condition or "?")
    seller = " · " + e(labels["seller"]) + ": " + e(rating) if rating else ""
    facts = (
        f'<span class="price">¥{item.price:,}</span> · '
        + e(labels["condition"])
        + ": "
        + condition
        + seller
    )
    reason = e(labels["reason"]) + ": " + e(rec.reason)
    link_line = e(labels["link"]) + ": " + href
    return (
        f'<div class="{card_class}">{img}<div>\n'
        f'<div>#{n}</div><div class="name">{e(item.name)}</div>'
        f'<div class="gloss">{e(rec.title_gloss)}</div>\n'
        f"<div>{facts}</div>\n"
        f"<div>{tags}</div><div>{reason}</div>{warn}\n"
        f"<div>{link_line}</div></div></div>"
    )


def render_html(
    final: FinalAnswer,
    items: Mapping[str, Item],
    quals: Mapping[str, Qualification],
    lang: str,
    query: str = "",
) -> str:
    e = html.escape
    labels = _labels(lang)
    parts = []
    if final.degraded:
        parts.append(f'<p class="note warning">{e(labels["degraded"])}</p>')
    if final.assumptions:
        items_html = "".join(f"<li>{e(a)}</li>" for a in final.assumptions)
        parts.append(
            f'<div class="note"><b>{e(labels["assumptions"])}</b><ul>{items_html}</ul></div>'
        )
    if not final.recommendations:
        parts.append(f"<p><b>{e(labels['none'])}</b></p>")
    parts += [
        _html_card(n, r, items.get(r.item_id), quals.get(r.item_id), lang)
        for n, r in enumerate(final.recommendations, start=1)
    ]
    if final.shortfall_note:
        parts.append(
            f'<div class="note"><b>{e(labels["shortfall"])}:</b> {e(final.shortfall_note)}</div>'
        )
    body = "\n".join(parts)
    return f"""<!doctype html>
<html lang="{e(lang)}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mercari {e(labels["title"])}</title><style>{_CSS}</style></head>
<body><h1>Mercari {e(labels["title"])}</h1>
<p class="query">{e(labels["query"])}: {e(query)}</p>
{body}
</body></html>
"""


def write_html(
    path: Path | str,
    final: FinalAnswer,
    items: Mapping[str, Item],
    quals: Mapping[str, Qualification],
    lang: str,
    query: str = "",
) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(final, items, quals, lang, query), encoding="utf-8")
    return out
