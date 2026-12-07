"""Command line: argument parsing, REPL and single runs (FR-13, design §1).

This is the only module that assembles components: Settings, LLM, source,
ranker, judge, sinks. Everything else receives them as arguments.

Exit codes: 0 success; 1 runtime failure (e.g. the LLM API); 2 bad
configuration or arguments.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import time
from collections.abc import Callable, Mapping

from dotenv import find_dotenv, load_dotenv  # load .env into the process environment
from rich.console import Console  # terminal output

from mercari_shopper.agent.gate import GateResult, guess_language, run_gate
from mercari_shopper.agent.loop import run_agent
from mercari_shopper.agent.state import CandidatePool, RunState
from mercari_shopper.config import ConfigError, Settings
from mercari_shopper.events import (
    EventSink,
    FinalReady,
    MultiSink,
    RunError,
    RunStarted,
    TraceWriter,
)
from mercari_shopper.llm import make_llm
from mercari_shopper.llm.base import LLMClient, LLMError
from mercari_shopper.models import FinalAnswer
from mercari_shopper.ranking import make_judge, make_ranker
from mercari_shopper.sources import make_source
from mercari_shopper.sources.base import SearchSource
from mercari_shopper.tools import ToolExecutor
from mercari_shopper.tools.base import ToolContext
from mercari_shopper.ui.progress import ProgressPrinter
from mercari_shopper.ui.render import print_answer, terminal_safe, write_html

EXIT_OK, EXIT_ERROR, EXIT_CONFIG = 0, 1, 2
REPL_EXIT = {"exit", "quit", ":q"}
REPL_PROMPT = "› "
InputFn = Callable[[str], str]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mercari-shopper",
        description="Describe what you want (Chinese, English or Japanese); the agent searches "
        "Mercari Japan and recommends up to 3 listings. Without a query it starts a REPL.",
    )
    parser.add_argument("query", nargs="*", help="what to buy; omit to start the REPL")
    parser.add_argument("--lang", choices=["zh", "en", "ja"], help="output language")
    parser.add_argument(
        "--no-interactive", action="store_true", help="never ask questions; state assumptions"
    )
    parser.add_argument("--verbose", action="store_true", help="show tool and LLM details")
    parser.add_argument("--html", action="store_true", help="also write an HTML report to runs/")
    parser.add_argument("--no-cache", action="store_true", help="bypass the Mercari response cache")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--record", metavar="NAME", help="record scrubbed Mercari responses to cassettes/NAME"
    )
    mode.add_argument(
        "--replay", metavar="NAME", help="serve Mercari data from cassettes/NAME, fully offline"
    )
    return parser


def build_settings(args: argparse.Namespace, env: Mapping[str, str]) -> Settings:
    """Settings from the environment plus CLI overrides; raises ConfigError."""
    settings = Settings.from_env(env)
    overrides: dict[str, object] = {"use_cache": not args.no_cache}
    if args.record:
        overrides.update(http_mode="record", cassette=args.record)
    elif args.replay:
        overrides.update(http_mode="replay", cassette=args.replay)
    return dataclasses.replace(settings, **overrides)


@dataclasses.dataclass
class Outcome:
    """Result of one run: a reply (final is None) or the agent's answer."""

    gate: GateResult
    final: FinalAnswer | None = None
    state: RunState | None = None
    duration_ms: int = 0


def execute(
    query: str,
    *,
    settings: Settings,
    llm: LLMClient,
    source: SearchSource,
    executor: ToolExecutor,
    sink: EventSink,
    interactive: bool,
    ask: InputFn | None = None,
    lang: str | None = None,
) -> Outcome:
    """Gate then agent, emitting RunStarted ... FinalReady. Shared by the CLI and the
    eval runner so both exercise exactly the same pipeline. LLMError propagates."""

    # 1. run gate: clarify the user's intent and request
    started = time.monotonic()
    sink.emit(RunStarted.from_settings(settings, query)) 
    gate = run_gate(query, llm, settings, interactive=interactive, ask=ask, lang=lang, sink=sink)
    # reply to the user if the intent is non_shopping
    if gate.action == "reply":
        return Outcome(gate=gate, duration_ms=int((time.monotonic() - started) * 1000))

    # 2. run agent: search for items and rank them
    ctx = ToolContext(
        settings=settings,
        source=source,
        ranker=make_ranker(settings),
        judge=make_judge(settings),
        request=gate.request,
        state=RunState(pool=CandidatePool(gate.request, settings.risk_words)),
        sink=sink,
        output_lang=gate.output_lang,
    )
    final = run_agent(gate.request, gate.query, ctx, llm, executor, gate.assumptions)
    state = ctx.state
    duration_ms = int((time.monotonic() - started) * 1000)
    # emit the final ready event: the agent's answer
    sink.emit(
        FinalReady(
            final=final,
            duration_ms=duration_ms,
            llm_calls=state.llm_calls,
            input_tokens=state.input_tokens,
            output_tokens=state.output_tokens,
            queries_used=state.queries_used,
            details_used=state.details_used,
        )
    )

    # 3. return the outcome: the gate result and the agent's answer
    return Outcome(gate=gate, final=final, state=state, duration_ms=duration_ms)


@dataclasses.dataclass
class App:
    """Components shared by every run in this process."""

    settings: Settings
    llm: LLMClient
    source: SearchSource
    args: argparse.Namespace
    console: Console
    input_fn: InputFn
    executor: ToolExecutor = dataclasses.field(default_factory=ToolExecutor)

    def ask(self, question: str) -> str:
        """Clarifying question; EOF (or a closed input) counts as no answer."""
        self.console.print(f"❓ {terminal_safe(question)}", markup=False, highlight=False)
        try:
            return self.input_fn(REPL_PROMPT)
        except (EOFError, StopIteration):
            return ""

    def run_once(self, query: str) -> tuple[int, GateResult | None]:
        """One full run; returns (exit code, the gate result, None if the run failed)."""
        settings, args = self.settings, self.args
        trace = TraceWriter.for_run(settings.runs_dir, secrets=[settings.api_key])
        printer = ProgressPrinter(
            self.console, lang=args.lang or guess_language(query), verbose=args.verbose
        )
        sink = MultiSink(printer, trace) # create a multi-sink object that prints progress and writes to the trace file
        try:
            # 1. run the gate and agent
            outcome = execute(
                query,
                settings=settings,
                llm=self.llm,
                source=self.source,
                executor=self.executor,
                sink=sink,
                interactive=not args.no_interactive,
                ask=self.ask,
                lang=args.lang,
            )

            # 2. print replay if no final answer
            gate = outcome.gate
            if outcome.final is None or outcome.state is None:
                self.console.print(terminal_safe(gate.reply or ""), markup=False, highlight=False)
                return EXIT_OK, gate

            # 3. print the final answer
            final, state = outcome.final, outcome.state
            print_answer(self.console, final, state.pool.items, state.pool.quals, gate.output_lang)
            if args.html:
                path = write_html(
                    settings.runs_dir / f"{trace.path.stem}.html",
                    final,
                    state.pool.items,
                    state.pool.quals,
                    gate.output_lang,
                    query=gate.query,
                )
                self.console.print(f"HTML: {path}", markup=False, highlight=False)
            if args.verbose:
                self.console.print(f"trace: {trace.path}", markup=False, highlight=False)
            return EXIT_OK, gate
        except LLMError as exc:
            sink.emit(RunError(str(exc)))
            return EXIT_ERROR, None
        finally:
            trace.close()

    def repl(self) -> int:
        previous: str | None = None
        while True:
            try:
                line = self.input_fn(REPL_PROMPT).strip() # read a line from the console
            except (EOFError, StopIteration, KeyboardInterrupt):
                return EXIT_OK
            if not line:
                continue # skip empty lines
            if line.lower() in REPL_EXIT: # exit the REPL if the user enters "exit", "quit" or ":q"
                return EXIT_OK
            query = line # set the query to the line the user entered
            if previous:
                # Follow-ups such as "cheaper" refine the last request; the gate decides.
                query = f"Earlier request (may be unrelated): {previous}\nNew message: {line}"
            _, gate = self.run_once(query)
            previous = follow_up_context(gate, line)


def follow_up_context(gate: GateResult | None, line: str) -> str:
    """What the next REPL message is compared with: the request the gate parsed (which
    already merges earlier refinements) plus the user's last message.

    Bounded size: using the previous composed query instead nested "Earlier request"
    blocks and grew with every turn (P8 L4).
    """
    req = gate.request if gate is not None else None
    if req is None or req.intent != "shopping" or not (req.product or "").strip():
        return line
    fields = {
        "product": req.product,
        "budget_min_jpy": req.budget_min,
        "budget_max_jpy": req.budget_max,
        "condition_ids": req.condition_ids,
        "other_constraints": req.other_constraints,
    }
    parsed = json.dumps({k: v for k, v in fields.items() if v}, ensure_ascii=False)
    return f"{parsed} (last message: {line})"


def main(
    argv: list[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    llm: LLMClient | None = None,
    source: SearchSource | None = None,
    input_fn: InputFn | None = None,
    console: Console | None = None,
) -> int:
    """CLI entry point. Keyword arguments let tests inject the environment,
    LLM, data source, user input and console."""
    args = build_parser().parse_args(argv)
    console = console or Console() # create a console object if not provided
    if env is None:
        load_dotenv(find_dotenv(usecwd=True))
        env = dict(os.environ)
    try:
        settings = build_settings(args, env)
    except ConfigError as exc:
        console.print(f"configuration error: {exc}", markup=False, highlight=False)
        return EXIT_CONFIG

    app = App(
        settings=settings,
        llm=llm or make_llm(settings),
        source=source or make_source(settings),
        args=args,
        console=console,
        input_fn=input_fn or (lambda prompt: console.input(prompt, markup=False)),
    )
    try:
        if args.query:
            code, _ = app.run_once(" ".join(args.query))
            return code
        return app.repl()
    except KeyboardInterrupt:
        console.print("interrupted", markup=False)
        return 130


if __name__ == "__main__":
    sys.exit(main())
