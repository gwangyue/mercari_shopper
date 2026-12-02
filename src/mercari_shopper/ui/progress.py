"""ProgressPrinter: one line per step by default, details with --verbose (design §13, NFR-04/05).

Text from the LLM or from listings (keywords, rationale) is printed literally,
never as rich markup, and without control characters (`terminal_safe`).
"""

from __future__ import annotations

import json
import threading
from typing import Any

from rich.console import Console  # terminal output

from mercari_shopper.events import (
    FinalReady,
    GateDone,
    LLMCalled,
    RunError,
    RunStarted,
    ToolFinished,
    ToolStarted,
)
from mercari_shopper.ui.render import terminal_safe

TEXT = {
    "zh": {
        "start": "🧭 理解需求…",
        "product": "🧭 商品：{product}",
        "assumption": "   · 假设：{text}",
        "search": "🔍 搜索 {n} 个关键词：{keywords} — 理由：{rationale}",
        "search_done": "   → 新增 {new} 件，候选 {pool} 件，合格 {qualified} 件",
        "insufficient": " ⚠️ 不足，可能会换词重搜",
        "rank": "📊 排序：{priorities}",
        "detail": "📄 查看详情：{item_id}",
        "submit": "📝 提交推荐…",
        "done": "✨ 完成（{seconds:.1f} 秒）",
        "llm": "   🤖 第 {turn} 轮 · {ms} ms · tokens {tin}/{tout}",
        "llm_gate": "   🤖 判定 · {ms} ms · tokens {tin}/{tout}",
        "forced": "（强制提交）",
        "usage": "   共 {calls} 次 LLM 调用 · tokens {tin}/{tout} · 搜索 {q} 次 · 详情 {d} 件",
    },
    "en": {
        "start": "🧭 Understanding your request…",
        "product": "🧭 Product: {product}",
        "assumption": "   · Assumption: {text}",
        "search": "🔍 Searching {n} keyword(s): {keywords} — why: {rationale}",
        "search_done": "   → {new} new, pool {pool}, qualified {qualified}",
        "insufficient": " ⚠️ not enough, may search again",
        "rank": "📊 Ranking by {priorities}",
        "detail": "📄 Checking details: {item_id}",
        "submit": "📝 Submitting recommendations…",
        "done": "✨ Done ({seconds:.1f}s)",
        "llm": "   🤖 turn {turn} · {ms} ms · tokens {tin}/{tout}",
        "llm_gate": "   🤖 gate · {ms} ms · tokens {tin}/{tout}",
        "forced": " (submit forced)",
        "usage": "   {calls} LLM calls · tokens {tin}/{tout} · {q} searches · {d} details",
    },
    "ja": {
        "start": "🧭 リクエストを解析中…",
        "product": "🧭 商品：{product}",
        "assumption": "   · 仮定：{text}",
        "search": "🔍 {n} 個のキーワードで検索：{keywords} — 理由：{rationale}",
        "search_done": "   → 新規 {new} 件、候補 {pool} 件、条件一致 {qualified} 件",
        "insufficient": " ⚠️ 不足、再検索の可能性あり",
        "rank": "📊 並べ替え：{priorities}",
        "detail": "📄 詳細を確認：{item_id}",
        "submit": "📝 おすすめを提出中…",
        "done": "✨ 完了（{seconds:.1f} 秒）",
        "llm": "   🤖 ターン {turn} · {ms} ms · tokens {tin}/{tout}",
        "llm_gate": "   🤖 判定 · {ms} ms · tokens {tin}/{tout}",
        "forced": "（提出を強制）",
        "usage": "   LLM {calls} 回 · tokens {tin}/{tout} · 検索 {q} 回 · 詳細 {d} 件",
    },
}


class ProgressPrinter:
    """EventSink that prints progress lines in the output language."""

    def __init__(self, console: Console, lang: str = "zh", verbose: bool = False) -> None:
        self.console = console
        self.lang = lang if lang in TEXT else "en"
        self.verbose = verbose
        self._lock = threading.Lock()

    def _line(self, text: str, style: str | None = None) -> None:
        with self._lock:
            self.console.print(
                terminal_safe(text), markup=False, highlight=False, style=style, soft_wrap=True
            )

    def _t(self, key: str, **kw: Any) -> str:
        return TEXT[self.lang][key].format(**kw)

    def emit(self, event: Any) -> None:
        handler = getattr(self, f"_on_{type(event).__name__}", None)
        if handler is not None:
            handler(event)

    def _on_RunStarted(self, e: RunStarted) -> None:  # noqa: N802 - named after the event
        self._line(self._t("start"))

    def _on_GateDone(self, e: GateDone) -> None:  # noqa: N802
        if e.output_lang in TEXT:
            self.lang = e.output_lang
        if e.action != "agent":
            return
        if e.product:
            self._line(self._t("product", product=e.product))
        for text in e.assumptions:
            self._line(self._t("assumption", text=text), style="yellow")
        if self.verbose:
            self._line(f"   intent={e.intent} rounds={e.clarify_rounds} {e.duration_ms} ms", "dim")

    def _on_ToolStarted(self, e: ToolStarted) -> None:  # noqa: N802
        args = e.arguments
        if e.name == "search_items":
            keywords = [str(k) for k in args.get("keywords") or []]
            line = self._t(
                "search",
                n=len(keywords),
                keywords=" / ".join(keywords),
                rationale=args.get("rationale", ""),
            )
        elif e.name == "rank_candidates":
            line = self._t("rank", priorities=" > ".join(map(str, args.get("priorities") or [])))
        elif e.name == "get_item_details":
            line = self._t("detail", item_id=args.get("item_id", "?"))
        elif e.name == "submit_recommendations":
            line = self._t("submit")
        else:
            line = f"🔧 {e.name}"
        self._line(line)
        if self.verbose:
            self._line(f"   args: {json.dumps(args, ensure_ascii=False)[:300]}", "dim")

    def _on_ToolFinished(self, e: ToolFinished) -> None:  # noqa: N802
        timing = f" ({e.duration_ms} ms)" if self.verbose else ""
        if e.is_error:
            first = (e.content or e.summary).splitlines()[0] if (e.content or e.summary) else ""
            self._line(f"   ⚠️ {first}{timing}", "yellow")
            return
        if e.name == "search_items":
            self._search_done(e, timing)
        elif self.verbose:
            self._line(f"   → {e.summary}{timing}", "dim")

    def _search_done(self, e: ToolFinished, timing: str) -> None:
        try:
            data = json.loads(e.content)
        except ValueError:
            self._line(f"   → {e.summary}{timing}")
            return
        judge = data.get("judge", {})
        new = sum(q.get("new_unique_count", 0) for q in data.get("per_query", []))
        line = self._t(
            "search_done",
            new=new,
            pool=data.get("pool_size", 0),
            qualified=judge.get("qualified", 0),
        )
        insufficient = judge.get("verdict") == "insufficient"
        if insufficient:
            line += self._t("insufficient")
        self._line(line + timing, "yellow" if insufficient else None)
        if self.verbose:
            for issue in judge.get("issues", []):
                self._line(f"     · {issue}", "dim")

    def _on_LLMCalled(self, e: LLMCalled) -> None:  # noqa: N802
        if not self.verbose:
            return
        key = "llm_gate" if e.stage == "gate" else "llm"
        line = self._t(
            key, turn=e.turn + 1, ms=e.duration_ms, tin=e.input_tokens, tout=e.output_tokens
        )
        if e.forced_tool and e.stage != "gate":
            line += self._t("forced")
        self._line(line, "dim")
        if e.text:
            self._line(f"     “{e.text.strip()[:200]}”", "dim")

    def _on_FinalReady(self, e: FinalReady) -> None:  # noqa: N802
        self._line(self._t("done", seconds=e.duration_ms / 1000), "green")
        if self.verbose:
            self._line(
                self._t(
                    "usage",
                    calls=e.llm_calls,
                    tin=e.input_tokens,
                    tout=e.output_tokens,
                    q=e.queries_used,
                    d=e.details_used,
                ),
                "dim",
            )

    def _on_RunError(self, e: RunError) -> None:  # noqa: N802
        self._line(f"❌ {e.message}", "red")
