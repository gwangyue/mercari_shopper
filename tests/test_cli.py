"""T9: CLI wiring, offline end to end with ScriptedLLM + FakeSource (AC-13-1, FR-13, FR-15)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from factories import make_item
from fakes import FakeSource, ScriptedLLM, reply, tool_call
from rich.console import Console  # capture CLI output

from mercari_shopper.agent.gate import CLASSIFY_TOOL
from mercari_shopper.llm.base import LLMError
from mercari_shopper.ui.cli import build_parser, build_settings, main

ENV = {"ANTHROPIC_API_KEY": "sk-test-cli-key"}
QUERY = "想买二手的 Switch Pro 手柄，2 万日元以内，成色好一点"
ITEMS = [
    make_item(f"m{i}", price=3000 + 100 * i, thumbnail_url=f"https://static.mercdn.net/m{i}.jpg")
    for i in range(5)
]


@pytest.fixture(autouse=True)
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # runs/ and .cache/ land in the temp dir


def classify(**fields):
    fields.setdefault("input_language", "zh")
    return reply(tool_call(CLASSIFY_TOOL, **fields))


SHOPPING = classify(
    intent="shopping", product="Switch Pro 手柄", budget_max=20000, condition_ids=[1, 2, 3]
)


def rec(i):
    return {
        "item_id": i,
        "reason": f"¥{3000},成色良好",
        "tags": ["便宜", "成色好"],
        "title_gloss": "手柄",
    }


def agent_script():
    return [
        reply(tool_call("search_items", keywords=["プロコン"], rationale="日文俗称")),
        reply(
            tool_call("submit_recommendations", recommendations=[rec("m0"), rec("m1"), rec("m2")])
        ),
    ]


def run(argv, script, source=None, inputs=()):
    out = io.StringIO()
    console = Console(file=out, width=110, color_system=None, force_terminal=False)
    answers = iter(inputs)
    llm = ScriptedLLM(script)
    source = source or FakeSource({"プロコン": ITEMS})
    code = main(
        argv,
        env=dict(ENV),
        llm=llm,
        source=source,
        input_fn=lambda prompt: next(answers),
        console=console,
    )
    return code, out.getvalue(), llm, source


def traces():
    return sorted(Path("runs").glob("*.jsonl"))


def trace_events(path):
    return [json.loads(line)["event"] for line in path.read_text("utf-8").splitlines()]


# --- AC-13-1: arguments ------------------------------------------------------------------


def test_help_lists_all_options(capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["--help"])
    assert exc.value.code == 0
    text = capsys.readouterr().out
    for flag in (
        "--lang",
        "--no-interactive",
        "--verbose",
        "--html",
        "--no-cache",
        "--record",
        "--replay",
    ):
        assert flag in text


def test_record_and_replay_are_mutually_exclusive(capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["q", "--record", "a", "--replay", "b"])
    assert exc.value.code == 2


def test_build_settings_applies_flags():
    args = build_parser().parse_args(["q", "--no-cache", "--replay", "demo"])
    s = build_settings(args, ENV)
    assert s.use_cache is False and s.http_mode == "replay" and s.cassette == "demo"
    s = build_settings(build_parser().parse_args(["q", "--record", "eval_v1"]), ENV)
    assert s.http_mode == "record" and s.cassette == "eval_v1"
    assert build_settings(build_parser().parse_args(["q"]), ENV).http_mode == "live"


# --- startup checks --------------------------------------------------------------------------


def test_missing_key_exits_2_with_readable_message():
    out = io.StringIO()
    code = main(["q"], env={}, console=Console(file=out, color_system=None))
    assert code == 2 and "ANTHROPIC_API_KEY" in out.getvalue()
    assert not Path("runs").exists()


def test_invalid_cassette_name_exits_2():
    out = io.StringIO()
    code = main(
        ["q", "--replay", "../x"], env=dict(ENV), console=Console(file=out, color_system=None)
    )
    assert code == 2 and "cassette" in out.getvalue()


# --- single run, offline end to end -----------------------------------------------------------


def test_single_run_prints_cards_and_writes_trace():
    code, out, llm, source = run([QUERY, "--no-interactive"], [SHOPPING, *agent_script()])
    assert code == 0
    assert out.startswith("🧭")  # first progress line comes first (NFR-05)
    assert "#1 · ¥3,000" in out and "https://jp.mercari.com/item/m0" in out
    assert llm.exhausted and [q.keyword for q in source.queries] == ["プロコン"]
    [trace] = traces()
    events = trace_events(trace)
    assert events[0] == "RunStarted" and events[-1] == "FinalReady"
    assert {"GateDone", "LLMCalled", "ToolStarted", "ToolFinished"} <= set(events)
    assert "sk-test-cli-key" not in trace.read_text("utf-8")


def test_query_words_are_joined():
    code, _, llm, _ = run(
        ["vintage", "Seiko", "watch", "--no-interactive"], [SHOPPING, *agent_script()]
    )
    assert code == 0 and "vintage Seiko watch" in llm.calls[0].messages[0].text


def test_gate_uses_fast_model_and_agent_uses_main_model():
    env_models = {"LLM_MODEL": "main-m", "LLM_FAST_MODEL": "fast-m"}
    out = io.StringIO()
    llm = ScriptedLLM([SHOPPING, *agent_script()])
    code = main(
        [QUERY, "--no-interactive"],
        env={**ENV, **env_models},
        llm=llm,
        source=FakeSource({"プロコン": ITEMS}),
        console=Console(file=out, color_system=None),
    )
    assert code == 0
    assert [c.model for c in llm.calls] == ["fast-m", "main-m", "main-m"]


def test_html_report_written():
    code, out, _, _ = run([QUERY, "--no-interactive", "--html"], [SHOPPING, *agent_script()])
    assert code == 0
    [html] = sorted(Path("runs").glob("*.html"))
    text = html.read_text("utf-8")
    assert '<img src="https://static.mercdn.net/m0.jpg"' in text
    assert "https://jp.mercari.com/item/m0" in text
    assert html.name in out


def test_lang_flag_sets_output_language():
    code, out, llm, _ = run(
        [QUERY, "--no-interactive", "--lang", "en"], [SHOPPING, *agent_script()]
    )
    assert code == 0
    assert "English" in llm.calls[1].system
    assert "Price" in out


def test_non_shopping_replies_without_searching():
    script = [classify(intent="non_shopping", reply="我只能帮你在 Mercari 上找商品。")]
    code, out, _, source = run(["今天天气怎么样"], script)
    assert code == 0 and "我只能帮你在 Mercari 上找商品。" in out
    assert source.queries == [] and source.detail_calls == []
    records = [json.loads(line) for line in traces()[0].read_text("utf-8").splitlines()]
    events = [r["event"] for r in records]
    assert "ToolStarted" not in events
    assert [r["stage"] for r in records if r["event"] == "LLMCalled"] == ["gate"]


def test_llm_error_exits_1_and_is_traced():
    code, out, _, _ = run([QUERY], [LLMError("Gemini API timed out")])
    assert code == 1 and "Gemini API timed out" in out
    assert trace_events(traces()[0])[-1] == "RunError"


def test_interactive_single_run_asks_clarification():
    vague = classify(
        intent="shopping",
        product=None,
        missing_slots=["product"],
        clarifying_question="想买什么类型的礼物？",
    )
    code, out, llm, _ = run(
        ["给女朋友买个生日礼物"], [vague, SHOPPING, *agent_script()], inputs=["相机"]
    )
    assert code == 0 and "想买什么类型的礼物？" in out
    assert "相机" in llm.calls[1].messages[0].text


def test_no_interactive_never_reads_input():
    def forbidden(prompt):
        raise AssertionError("input read in --no-interactive mode")

    vague = classify(intent="shopping", product=None, missing_slots=["product"])
    out = io.StringIO()
    code = main(
        ["给女朋友买个生日礼物", "--no-interactive"],
        env=dict(ENV),
        llm=ScriptedLLM([vague, *agent_script()]),
        source=FakeSource({"プロコン": ITEMS}),
        input_fn=forbidden,
        console=Console(file=out, width=110, color_system=None),
    )
    assert code == 0
    assert "按你的原话直接搜索" in out.getvalue()  # the assumption is shown


# --- REPL ---------------------------------------------------------------------------------


def test_repl_runs_queries_until_exit_and_passes_previous_request():
    script = [SHOPPING, *agent_script(), SHOPPING, *agent_script()]
    code, out, llm, _ = run([], script, inputs=[QUERY, "便宜一点的", "exit"])
    assert code == 0
    assert len(traces()) == 2
    follow_up = llm.calls[3].messages[0].text  # second gate call
    assert "便宜一点的" in follow_up and QUERY in follow_up


def test_repl_survives_an_error_and_ends_on_eof():
    items = iter(["q1"])

    def eof_after(prompt):
        return next(items)  # StopIteration after q1 -> treated as EOF

    out = io.StringIO()
    code = main(
        [],
        env=dict(ENV),
        llm=ScriptedLLM([LLMError("boom")]),
        source=FakeSource(),
        input_fn=eof_after,
        console=Console(file=out, color_system=None),
    )
    assert code == 0 and "boom" in out.getvalue()


def test_repl_follow_up_context_does_not_nest():
    # P8 L4: the context used to be the previous composed query, so the third message
    # carried "Earlier request: Earlier request: ..." and grew every turn.
    script = [SHOPPING, *agent_script()] * 3
    code, _, llm, _ = run([], script, inputs=[QUERY, "便宜一点的", "要黑色的", "exit"])
    assert code == 0
    third = llm.calls[6].messages[0].text  # third gate call
    assert third.count("Earlier request") == 1
    assert "要黑色的" in third and "便宜一点的" in third  # last message is kept
    assert "Switch Pro 手柄" in third and "20000" in third  # the merged request is kept
    assert QUERY not in third  # older raw text is summarised, not repeated
