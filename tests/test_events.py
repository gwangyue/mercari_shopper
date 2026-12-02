"""T8: trace file and progress printer (NFR-04, NFR-05)."""

from __future__ import annotations

import io
import json

from factories import make_ctx, make_item, make_settings
from fakes import FakeSource, tool_call
from rich.console import Console  # capture progress output in tests

from mercari_shopper.events import (
    GateDone,
    LLMCalled,
    MultiSink,
    RunError,
    RunStarted,
    ToolFinished,
    ToolStarted,
    TraceWriter,
)
from mercari_shopper.models import FinalAnswer
from mercari_shopper.tools import ToolExecutor
from mercari_shopper.ui.progress import ProgressPrinter

SECRET = "sk-test-SECRET-123"


def read_trace(path):
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


# --- TraceWriter (NFR-04) -------------------------------------------------------------


def test_trace_lines_are_json_with_type_and_time(tmp_path):
    path = tmp_path / "run.jsonl"
    with TraceWriter(path) as trace:
        trace.emit(RunStarted.from_settings(make_settings(), "想买 Switch 手柄"))
        trace.emit(RunError("boom"))
    lines = read_trace(path)
    assert [e["event"] for e in lines] == ["RunStarted", "RunError"]
    assert all("ts" in e for e in lines)
    assert lines[0]["query"] == "想买 Switch 手柄"
    assert lines[0]["provider"] == "anthropic"


def test_trace_never_contains_the_api_key(tmp_path):
    settings = make_settings(api_key=SECRET)
    path = tmp_path / "run.jsonl"
    with TraceWriter(path, secrets=[settings.api_key]) as trace:
        trace.emit(RunStarted.from_settings(settings, "q"))
        trace.emit(RunError(f"auth failed for key {SECRET}"))  # defensive redaction
    text = path.read_text("utf-8")
    assert SECRET not in text and "[redacted]" in text


def test_trace_records_tool_inputs_and_outputs_with_truncated_description(tmp_path):
    long_desc = "説明" * 400
    source = FakeSource(
        {"k": [make_item("m1")]},
        details={"m1": make_item("m1", description=long_desc, seller_rating=0.9)},
    )
    path = tmp_path / "run.jsonl"
    with TraceWriter(path) as trace:
        ctx = make_ctx(source, sink=trace)
        ex = ToolExecutor()
        ex.run(tool_call("search_items", keywords=["k"], rationale="why"), ctx)
        ex.run(tool_call("get_item_details", item_id="m1"), ctx)
    events = read_trace(path)
    started = [e for e in events if e["event"] == "ToolStarted"]
    finished = [e for e in events if e["event"] == "ToolFinished"]
    assert started[0]["arguments"] == {"keywords": ["k"], "rationale": "why"}
    assert finished[0]["content"]["pool_size"] == 1  # output stored as JSON, not a string
    desc = finished[1]["content"]["description"]
    assert len(desc) <= 300 and long_desc not in path.read_text("utf-8")


def test_trace_serialises_final_answer_and_errors_as_text(tmp_path):
    from mercari_shopper.events import FinalReady

    path = tmp_path / "run.jsonl"
    final = FinalAnswer(recommendations=[], shortfall_note="none fit")
    with TraceWriter(path) as trace:
        trace.emit(ToolFinished("c", "x", True, 3, "bad", content="plain error text"))
        trace.emit(FinalReady(final=final, duration_ms=10))
    err, done = read_trace(path)
    assert err["content"] == "plain error text"
    assert done["final"]["shortfall_note"] == "none fit"


def test_for_run_creates_unique_file_in_runs_dir(tmp_path):
    a = TraceWriter.for_run(tmp_path / "runs")
    b = TraceWriter.for_run(tmp_path / "runs")
    a.close()
    b.close()
    assert a.path != b.path and a.path.suffix == ".jsonl" and a.path.parent.is_dir()


def test_multisink_fans_out():
    got = []

    class S:
        def __init__(self, tag):
            self.tag = tag

        def emit(self, e):
            got.append((self.tag, e))

    MultiSink(S("a"), S("b")).emit("x")
    assert got == [("a", "x"), ("b", "x")]


# --- ProgressPrinter (NFR-04/05) -------------------------------------------------------------


def printer(lang="zh", verbose=False):
    buf = io.StringIO()
    console = Console(file=buf, width=120, color_system=None, force_terminal=False)
    return ProgressPrinter(console, lang=lang, verbose=verbose), buf


SEARCH_RESULT = {
    "per_query": [
        {
            "keyword": "プロコン",
            "found": 100,
            "returned": 20,
            "new_unique_count": 20,
            "overlap_ratio": 0,
        },
        {"keyword": "Pro", "found": 0, "returned": 0, "new_unique_count": 0, "overlap_ratio": 0},
    ],
    "pool_size": 20,
    "queries_left": 4,
    "judge": {
        "verdict": "insufficient",
        "qualified": 1,
        "issues": ["only 1 qualified items in the pool (want >= 5)", "'Pro' found nothing"],
        "price_range": None,
    },
    "items": [],
}


def search_events():
    args = {"keywords": ["プロコン", "Pro"], "rationale": "用日文俗称和英文简称覆盖"}
    return [
        ToolStarted("s1", "search_items", args),
        ToolFinished(
            "s1", "search_items", False, 1200, "summary", content=json.dumps(SEARCH_RESULT)
        ),
    ]


def test_first_line_appears_on_run_start():
    p, buf = printer()
    p.emit(RunStarted.from_settings(make_settings(), "q"))
    assert buf.getvalue().startswith("🧭")


def test_search_line_has_keywords_rationale_and_verdict():
    p, buf = printer()
    for e in search_events():
        p.emit(e)
    out = buf.getvalue()
    assert "プロコン / Pro" in out and "用日文俗称和英文简称覆盖" in out
    assert "合格 1" in out and "不足" in out
    assert "found nothing" not in out  # issues only in verbose


def test_verbose_shows_issues_tokens_and_timing():
    p, buf = printer(verbose=True)
    for e in search_events():
        p.emit(e)
    p.emit(LLMCalled(0, "m", "tool_use", ["search_items"], 2000, 50, 812))
    out = buf.getvalue()
    assert "'Pro' found nothing" in out and "1200 ms" in out
    assert "2000/50" in out and "812 ms" in out


def test_verbose_gate_call_line():
    p, buf = printer(verbose=True)
    p.emit(LLMCalled(0, "m", "tool_use", ["classify_query"], 300, 40, 950, stage="gate"))
    out = buf.getvalue()
    assert "判定" in out and "950 ms" in out and "300/40" in out
    assert "第 1 轮" not in out


def test_llm_lines_hidden_by_default():
    p, buf = printer()
    p.emit(LLMCalled(0, "m", "tool_use", ["search_items"], 2000, 50, 812))
    assert buf.getvalue() == ""


def test_tool_error_line_and_english_labels():
    p, buf = printer(lang="en")
    p.emit(ToolStarted("d1", "get_item_details", {"item_id": "m1"}))
    p.emit(
        ToolFinished(
            "d1", "get_item_details", True, 5, "x", content="detail budget used up (6/6)\nmore"
        )
    )
    out = buf.getvalue()
    assert "m1" in out and "⚠️" in out and "detail budget used up (6/6)" in out
    assert "more" not in out


def test_gate_done_switches_language_and_lists_assumptions():
    p, buf = printer(lang="zh")
    p.emit(
        GateDone(
            intent="shopping",
            action="agent",
            product="vintage Seiko watch",
            output_lang="en",
            assumptions=["used is fine"],
            clarify_rounds=0,
            duration_ms=900,
        )
    )
    p.emit(ToolStarted("r", "rank_candidates", {"priorities": ["price"]}))
    out = buf.getvalue()
    assert "vintage Seiko watch" in out and "used is fine" in out
    assert "Ranking" in out  # English after GateDone


def test_markup_in_untrusted_text_is_printed_literally():
    p, buf = printer()
    p.emit(
        ToolStarted("s", "search_items", {"keywords": ["[bold]x[/bold]"], "rationale": "[red]r"})
    )
    out = buf.getvalue()
    assert "[bold]x[/bold]" in out and "[red]r" in out


def test_run_error_line():
    p, buf = printer()
    p.emit(RunError("Gemini API timed out"))
    assert "❌" in buf.getvalue() and "timed out" in buf.getvalue()


def test_escape_sequences_in_untrusted_text_are_dropped():
    # P8: keywords, rationale and model text reach the terminal; ESC must not.
    buf = io.StringIO()
    console = Console(file=buf, width=120, color_system=None, force_terminal=False)
    p = ProgressPrinter(console, lang="en")
    p.emit(
        ToolStarted("s", "search_items", {"keywords": ["a\x1b]0;x\x07b"], "rationale": "\x1b[2Jr"})
    )
    out = buf.getvalue()
    assert "\x1b" not in out and "\x07" not in out
    assert "a]0;xb" in out and "[2Jr" in out
