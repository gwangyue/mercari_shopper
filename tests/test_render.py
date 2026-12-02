"""T8: terminal cards and HTML report (AC-11-1, AC-11-2, FR-12)."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from factories import make_item, make_request
from rich.console import Console  # render to text for snapshot comparison

from mercari_shopper.config import DEFAULT_RISK_WORDS
from mercari_shopper.models import FinalAnswer, Recommendation
from mercari_shopper.ranking.qualify import qualify
from mercari_shopper.ui.render import LABELS, print_answer, render_html, write_html

SNAPSHOTS = Path(__file__).parent / "snapshots"
REQUEST = make_request(budget_max=20000, condition_ids=[1, 2, 3])

ITEMS = {
    i.id: i
    for i in [
        make_item(
            "m111",
            name="Nintendo Switch Proコントローラー 純正 美品",
            price=3499,
            condition_id=3,
            seller_rating=0.977,
            seller_review_count=174,
            thumbnail_url="https://static.mercdn.net/thumb/item/webp/m111_1.jpg",
        ),
        make_item(
            "m222",
            name="プロコン ジャンク 部品取り",
            price=1200,
            condition_id=5,
            thumbnail_url="https://static.mercdn.net/thumb/item/webp/m222_1.jpg",
        ),
        make_item(
            "m333",
            name="<script>alert(1)</script>[bold]markup[/bold]",
            price=5000,
            condition_id=2,
            thumbnail_url="javascript:alert(1)",
        ),
    ]
}
QUALS = {i: qualify(item, REQUEST, DEFAULT_RISK_WORDS) for i, item in ITEMS.items()}

REASONS = {
    "zh": (
        "¥3,499，无明显污损，好评率 97.7%",
        "仅 ¥1,200，但标注为ジャンク，适合拆零件",
        "近全新，¥5,000",
    ),
    "en": (
        "¥3,499, no visible wear, 97.7% positive",
        "Only ¥1,200 but sold as junk",
        "Like new, ¥5,000",
    ),
    "ja": ("¥3,499、目立った傷なし、評価97.7%", "¥1,200だがジャンク品", "未使用に近い、¥5,000"),
}


def final(lang, degraded=False):
    a, b, c = REASONS[lang]
    return FinalAnswer(
        recommendations=[
            Recommendation(
                item_id="m111", reason=a, tags=["good", "seller"], title_gloss="Pro gloss"
            ),
            Recommendation(
                item_id="m222", reason=b, tags=["cheap", "parts"], title_gloss="Junk gloss"
            ),
            Recommendation(item_id="m333", reason=c, tags=["new", "x"], title_gloss="Odd gloss"),
        ],
        shortfall_note=None,
        assumptions=["assumed: used is fine"],
        degraded=degraded,
    )


def render_text(answer, lang):
    buf = io.StringIO()
    console = Console(file=buf, width=100, color_system=None, force_terminal=False)
    print_answer(console, answer, ITEMS, QUALS, lang)
    return buf.getvalue()


def check_snapshot(name, text):
    path = SNAPSHOTS / name
    if os.environ.get("UPDATE_SNAPSHOTS") == "1":
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, "utf-8")
    assert path.exists(), f"missing snapshot {name}; run with UPDATE_SNAPSHOTS=1 and review it"
    assert text == path.read_text("utf-8")


# --- terminal (AC-11-1) --------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["zh", "en", "ja"])
def test_terminal_snapshot(lang):
    check_snapshot(f"render_{lang}.txt", render_text(final(lang), lang))


@pytest.mark.parametrize("lang", ["zh", "en", "ja"])
def test_cards_show_all_fields_with_localised_labels(lang):
    out = render_text(final(lang), lang)
    labels = LABELS[lang]
    for key in ("price", "condition", "seller", "reason", "assumptions"):
        assert labels[key] in out
    assert "Nintendo Switch Proコントローラー 純正 美品" in out and "Pro gloss" in out
    assert "¥3,499" in out and "目立った傷や汚れなし" in out
    assert "97.7%" in out and "174" in out
    assert "#good" in out and "https://jp.mercari.com/item/m111" in out
    assert REASONS[lang][0] in out
    assert "assumed: used is fine" in out


def test_relaxed_and_risk_items_are_flagged():
    out = render_text(final("zh"), "zh")
    assert LABELS["zh"]["relaxed"] in out  # m222 condition 5 < requested 1-3
    assert "ジャンク" in out and LABELS["zh"]["risk"] in out


def test_markup_in_titles_is_not_interpreted():
    out = render_text(final("en"), "en")
    assert "[bold]markup[/bold]" in out


def test_shortfall_and_empty_answer():
    answer = FinalAnswer(recommendations=[], shortfall_note="预算内没有在售的未使用品")
    out = render_text(answer, "zh")
    assert LABELS["zh"]["none"] in out and "预算内没有在售的未使用品" in out
    assert LABELS["zh"]["shortfall"] in out


def test_degraded_banner():
    out = render_text(final("en", degraded=True), "en")
    assert LABELS["en"]["degraded"] in out


# --- HTML (AC-11-2) ------------------------------------------------------------------------


def test_html_has_images_links_and_escapes_untrusted_text(tmp_path):
    html = render_html(final("zh"), ITEMS, QUALS, "zh", query="想买 Switch 手柄")
    assert '<img src="https://static.mercdn.net/thumb/item/webp/m111_1.jpg"' in html
    assert 'href="https://jp.mercari.com/item/m111"' in html
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "javascript:" not in html  # non-https URLs are dropped
    assert '<html lang="zh">' in html and "想买 Switch 手柄" in html
    assert LABELS["zh"]["assumptions"] in html


def test_write_html_creates_file(tmp_path):
    path = write_html(tmp_path / "out" / "report.html", final("en"), ITEMS, QUALS, "en", query="q")
    assert path.exists() and path.read_text("utf-8").startswith("<!doctype html>")


def test_terminal_escape_sequences_in_untrusted_text_are_dropped():
    # P8: rich strips BEL/CR/BS but not ESC, so a seller title could carry OSC/CSI
    # sequences (window title, clipboard via OSC 52, fake hyperlinks) to the terminal.
    evil = "Pro\x1b]52;c;ZXZpbA==\x1b\\コン\x1b[2J\x9b31m"
    items = {"m111": ITEMS["m111"].model_copy(update={"name": evil})}
    answer = FinalAnswer(
        recommendations=[
            Recommendation(item_id="m111", reason=f"r{evil}", tags=["a", evil], title_gloss=evil)
        ],
        shortfall_note=evil,
        assumptions=[evil],
    )
    buf = io.StringIO()
    console = Console(file=buf, width=100, color_system=None, force_terminal=False)
    print_answer(console, answer, items, QUALS, "en")
    out = buf.getvalue()
    assert "\x1b" not in out and "\x9b" not in out  # leftover printable text is harmless
    assert "Pro]52;c;ZXZpbA==\\コン" in out
