"""Manual smoke test of the configured LLM adapter (T4). Costs a few cheap calls.

Usage: .venv/bin/python -m mercari_shopper.llm --smoke

Checks one tool-calling round trip (call -> result -> final text, with the
model free to call the tool more than once in a turn) and a forced
tool_choice. Prints only behaviour, token counts and errors, never the key.
"""

from __future__ import annotations

import argparse
import json
import sys

from dotenv import find_dotenv, load_dotenv  # load .env into the environment for this CLI

from mercari_shopper.config import ConfigError, Settings
from mercari_shopper.llm import make_llm
from mercari_shopper.llm.base import LLMError, Message, ToolResult, ToolSpec

WEATHER = ToolSpec(
    name="get_weather",
    description="Get today's weather for one city.",
    input_schema={
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
)
FAKE_WEATHER = {"tokyo": "sunny, 18C", "osaka": "rain, 15C"}


def smoke(settings: Settings) -> bool:
    llm = make_llm(settings)
    model = settings.llm_model
    print(f"provider={settings.llm_provider} model={model}")
    system = "You answer weather questions. Always use the get_weather tool."
    messages = [Message("user", text="What is the weather in Tokyo and in Osaka?")]

    r1 = llm.chat(model=model, system=system, messages=messages, tools=[WEATHER])
    print(
        f"1. tool turn: stop={r1.stop_reason} calls={len(r1.tool_calls)} "
        f"tokens={r1.input_tokens}/{r1.output_tokens}"
    )
    for c in r1.tool_calls:
        print(f"   - id={c.id!r} {c.name}({json.dumps(c.arguments, ensure_ascii=False)})")
    if not r1.tool_calls:
        print("   FAIL: the model did not call the tool")
        return False

    messages.append(Message("assistant", text=r1.text, tool_calls=r1.tool_calls))
    results = [
        ToolResult(c.id, FAKE_WEATHER.get(str(c.arguments.get("city", "")).lower(), "unknown"))
        for c in r1.tool_calls
    ]
    messages.append(Message("tool", tool_results=results))
    r2 = llm.chat(model=model, system=system, messages=messages, tools=[WEATHER])
    print(
        f"2. answer turn: stop={r2.stop_reason} calls={len(r2.tool_calls)} "
        f"text={(r2.text or '')[:80]!r}"
    )

    error_turn = messages[:-1] + [
        Message(
            "tool", tool_results=[ToolResult(c.id, "city not found", True) for c in r1.tool_calls]
        )
    ]
    r3 = llm.chat(model=model, system=system, messages=error_turn, tools=[WEATHER])
    print(f"3. after is_error result: stop={r3.stop_reason} text={(r3.text or '')[:80]!r}")

    r4 = llm.chat(
        model=model,
        system="Be brief.",
        messages=[Message("user", text="Just say hello.")],
        tools=[WEATHER],
        tool_choice="get_weather",
    )
    forced_ok = bool(r4.tool_calls) and all(c.name == "get_weather" for c in r4.tool_calls)
    print(
        f"4. forced tool_choice: stop={r4.stop_reason} calls={[c.name for c in r4.tool_calls]} "
        f"-> {'OK' if forced_ok else 'FAIL'}"
    )
    return bool(r2.text) and bool(forced_ok)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m mercari_shopper.llm")
    parser.add_argument("--smoke", action="store_true", help="run the adapter smoke test")
    args = parser.parse_args(argv)
    if not args.smoke:
        parser.print_help()
        return 0
    load_dotenv(find_dotenv(usecwd=True))  # .env of the current directory, not the package
    try:
        ok = smoke(Settings.from_env())
    except (ConfigError, LLMError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print("SMOKE OK" if ok else "SMOKE FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
