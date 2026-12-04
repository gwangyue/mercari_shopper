"""T4: provider adapters are pure format conversions, testable without keys (AC-14-1/2)."""

from __future__ import annotations

import json

import anthropic  # build real SDK responses/errors for the Anthropic adapter
import httpx  # requests/responses needed to construct SDK error objects
import openai  # build real SDK responses/errors for the OpenAI adapter
import pytest
from anthropic.types import Message as AnthropicMessage  # real response type
from fakes import ScriptedLLM, reply, tool_call
from openai.types.chat import ChatCompletion  # real response type

from mercari_shopper.config import Settings
from mercari_shopper.llm import anthropic_llm as A
from mercari_shopper.llm import chat_completions as CC
from mercari_shopper.llm import make_llm
from mercari_shopper.llm.anthropic_llm import AnthropicLLM
from mercari_shopper.llm.base import LLMError, Message, ToolCall, ToolResult, ToolSpec
from mercari_shopper.llm.gemini_llm import GEMINI_BASE_URL, GeminiLLM
from mercari_shopper.llm.openai_llm import OpenAILLM

SPEC = ToolSpec(
    name="search_items",
    description="Search Mercari",
    input_schema={"type": "object", "properties": {"keywords": {"type": "array"}}},
)

CONVERSATION = [
    Message("user", text="Switch のプロコンが欲しい"),
    Message(
        "assistant",
        text="Searching.",
        tool_calls=[
            ToolCall("c1", "get_item_details", {"item_id": "m1"}),
            ToolCall("c2", "get_item_details", {"item_id": "m2"}),
        ],
    ),
    Message(
        "tool",
        tool_results=[
            ToolResult("c1", '{"price": 3400}'),
            ToolResult("c2", "item m2 is not in the pool", is_error=True),
        ],
    ),
    Message("user", text="Please submit now."),
]


# --- Anthropic -------------------------------------------------------------------


def test_anthropic_system_is_top_level_not_a_message():
    req = A.build_request(
        model="claude-sonnet-5-5",
        system="SYS",
        messages=CONVERSATION,
        tools=[SPEC],
        tool_choice=None,
        max_tokens=1000,
    )
    assert req["system"] == "SYS"
    assert all(m["role"] in ("user", "assistant") for m in req["messages"])
    assert "tool_choice" not in req
    assert req["tools"] == [
        {"name": "search_items", "description": "Search Mercari", "input_schema": SPEC.input_schema}
    ]
    assert req["max_tokens"] == 1000 and req["model"] == "claude-sonnet-5-5"


def test_anthropic_messages_tool_use_and_results():
    msgs = A.to_provider_messages(CONVERSATION)
    assert msgs[0] == {
        "role": "user",
        "content": [{"type": "text", "text": "Switch のプロコンが欲しい"}],
    }
    assistant = msgs[1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "text", "text": "Searching."}
    assert assistant["content"][1] == {
        "type": "tool_use",
        "id": "c1",
        "name": "get_item_details",
        "input": {"item_id": "m1"},  # an object, not a JSON string
    }
    # tool results and the following user text are merged into ONE user turn
    assert len(msgs) == 3
    user = msgs[2]
    assert user["role"] == "user"
    assert user["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "c1",
        "content": '{"price": 3400}',
        "is_error": False,
    }
    assert user["content"][1]["is_error"] is True
    assert user["content"][1]["content"] == "item m2 is not in the pool"  # no prefix needed
    assert user["content"][2] == {"type": "text", "text": "Please submit now."}


def test_anthropic_assistant_with_only_tool_calls_has_no_empty_text_block():
    msgs = A.to_provider_messages([Message("assistant", tool_calls=[ToolCall("c", "f", {})])])
    assert [b["type"] for b in msgs[0]["content"]] == ["tool_use"]


def test_anthropic_forced_tool_choice():
    assert A.tool_choice_to_provider("submit_recommendations") == {
        "type": "tool",
        "name": "submit_recommendations",
    }
    req = A.build_request("m", "s", CONVERSATION, [SPEC], "search_items", 100)
    assert req["tool_choice"] == {"type": "tool", "name": "search_items"}


def test_anthropic_no_tools_omits_tools():
    req = A.build_request("m", "s", [Message("user", text="hi")], [], None, 100)
    assert "tools" not in req


def anthropic_response(content, stop_reason="tool_use"):
    return AnthropicMessage.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-5",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 120, "output_tokens": 30},
        }
    )


def test_anthropic_response_with_multiple_tool_calls():
    resp = A.from_provider_response(
        anthropic_response(
            [
                {"type": "text", "text": "Looking at two items."},
                {
                    "type": "tool_use",
                    "id": "tu_1",
                    "name": "get_item_details",
                    "input": {"item_id": "m1"},
                },
                {
                    "type": "tool_use",
                    "id": "tu_2",
                    "name": "get_item_details",
                    "input": {"item_id": "m2"},
                },
            ]
        )
    )
    assert resp.text == "Looking at two items."
    assert [(c.id, c.arguments) for c in resp.tool_calls] == [
        ("tu_1", {"item_id": "m1"}),
        ("tu_2", {"item_id": "m2"}),
    ]
    assert (resp.stop_reason, resp.input_tokens, resp.output_tokens) == ("tool_use", 120, 30)


def test_anthropic_text_only_response():
    resp = A.from_provider_response(
        anthropic_response(
            [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}], "end_turn"
        )
    )
    assert resp.text == "a\nb" and resp.tool_calls == [] and resp.stop_reason == "end_turn"


class FakeMessages:
    def __init__(self, outcome):
        self.outcome = outcome
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class FakeAnthropicClient:
    def __init__(self, outcome):
        self.messages = FakeMessages(outcome)


def test_anthropic_chat_end_to_end_with_fake_client():
    client = FakeAnthropicClient(anthropic_response([{"type": "text", "text": "ok"}], "end_turn"))
    llm = AnthropicLLM(client)
    resp = llm.chat(model="m", system="S", messages=CONVERSATION, tools=[SPEC], tool_choice="x")
    assert resp.text == "ok"
    assert client.messages.kwargs["tool_choice"] == {"type": "tool", "name": "x"}
    assert client.messages.kwargs["system"] == "S"


def _req():
    return httpx.Request("POST", "https://api.example/v1")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (anthropic.APIConnectionError(request=_req()), "connect"),
        (
            anthropic.AuthenticationError(
                "invalid x-api-key", response=httpx.Response(401, request=_req()), body=None
            ),
            "ANTHROPIC_API_KEY",
        ),
        (
            anthropic.RateLimitError(
                "slow", response=httpx.Response(429, request=_req()), body=None
            ),
            "429",
        ),
    ],
)
def test_anthropic_errors_become_llm_error(error, expected):
    llm = AnthropicLLM(FakeAnthropicClient(error))
    with pytest.raises(LLMError, match=expected) as exc:
        llm.chat(model="m", system="s", messages=CONVERSATION, tools=[])
    assert "Anthropic" in str(exc.value)


# --- OpenAI / Gemini -----------------------------------------------------------------


def test_openai_system_is_first_message():
    msgs = CC.to_provider_messages("SYS", CONVERSATION)
    assert msgs[0] == {"role": "system", "content": "SYS"}
    assert msgs[1] == {"role": "user", "content": "Switch のプロコンが欲しい"}


def test_openai_tool_calls_arguments_are_json_strings():
    assistant = CC.to_provider_messages("S", CONVERSATION)[2]
    assert assistant["role"] == "assistant" and assistant["content"] == "Searching."
    first = assistant["tool_calls"][0]
    assert first["id"] == "c1" and first["type"] == "function"
    assert first["function"]["name"] == "get_item_details"
    assert isinstance(first["function"]["arguments"], str)
    assert json.loads(first["function"]["arguments"]) == {"item_id": "m1"}


def test_openai_non_ascii_arguments_kept_readable():
    msgs = CC.to_provider_messages(
        "S", [Message("assistant", tool_calls=[ToolCall("c", "f", {"k": "プロコン"})])]
    )
    assert "プロコン" in msgs[1]["tool_calls"][0]["function"]["arguments"]


def test_openai_one_tool_message_per_result_with_error_prefix():
    msgs = CC.to_provider_messages("S", CONVERSATION)
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    assert tool_msgs == [
        {"role": "tool", "tool_call_id": "c1", "content": '{"price": 3400}'},
        {"role": "tool", "tool_call_id": "c2", "content": "ERROR: item m2 is not in the pool"},
    ]
    assert msgs[-1] == {"role": "user", "content": "Please submit now."}


def test_openai_assistant_without_text_has_null_content_and_no_empty_tool_calls():
    msgs = CC.to_provider_messages(
        "S",
        [Message("assistant", tool_calls=[ToolCall("c", "f", {})]), Message("assistant", text="x")],
    )
    assert msgs[1]["content"] is None and len(msgs[1]["tool_calls"]) == 1
    assert "tool_calls" not in msgs[2]


def test_openai_tools_and_forced_choice():
    req = CC.build_request(
        "gpt",
        "S",
        CONVERSATION,
        [SPEC],
        "submit_recommendations",
        500,
        max_tokens_param="max_completion_tokens",
    )
    assert req["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "search_items",
                "description": "Search Mercari",
                "parameters": SPEC.input_schema,
            },
        }
    ]
    assert req["tool_choice"] == {
        "type": "function",
        "function": {"name": "submit_recommendations"},
    }
    assert req["max_completion_tokens"] == 500


def test_openai_reasoning_effort_only_when_set():
    """Chat Completions rejects function tools with reasoning on (gpt-6.x, 2026-12):
    OpenAI requests carry reasoning_effort="none"; Gemini requests carry nothing."""
    req = CC.build_request(
        "m",
        "S",
        CONVERSATION,
        [SPEC],
        None,
        500,
        max_tokens_param="max_completion_tokens",
        reasoning_effort="none",
    )
    assert req["reasoning_effort"] == "none"
    assert "reasoning_effort" not in CC.build_request(
        "m", "S", CONVERSATION, [SPEC], None, 500, max_tokens_param="max_completion_tokens"
    )


def test_openai_adapter_sends_its_reasoning_effort():
    client = FakeOpenAIClient(completion({"role": "assistant", "content": "ok"}, "stop"))
    OpenAILLM(client).chat(
        model="m", system="S", messages=CONVERSATION, tools=[SPEC], max_tokens=99
    )
    assert client.chat.completions.kwargs["reasoning_effort"] == "none"


def test_openai_max_tokens_param_is_configurable_for_gemini():
    req = CC.build_request("g", "S", CONVERSATION, [], None, 500, max_tokens_param="max_tokens")
    assert req["max_tokens"] == 500 and "max_completion_tokens" not in req
    assert "tools" not in req and "tool_choice" not in req


def completion(message, finish_reason="tool_calls", usage=True):
    data = {
        "id": "c",
        "object": "chat.completion",
        "created": 0,
        "model": "g",
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
    }
    if usage:
        data["usage"] = {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57}
    return ChatCompletion.model_validate(data)


def test_openai_response_multiple_tool_calls_parse_json():
    resp = CC.from_provider_response(
        completion(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "t1",
                        "type": "function",
                        "function": {"name": "get_item_details", "arguments": '{"item_id":"m1"}'},
                    },
                    {
                        "id": "t2",
                        "type": "function",
                        "function": {"name": "get_item_details", "arguments": '{"item_id":"m2"}'},
                    },
                ],
            }
        )
    )
    assert resp.text is None
    assert [(c.id, c.arguments) for c in resp.tool_calls] == [
        ("t1", {"item_id": "m1"}),
        ("t2", {"item_id": "m2"}),
    ]
    assert (resp.stop_reason, resp.input_tokens, resp.output_tokens) == ("tool_calls", 50, 7)


def test_gemini_thought_signature_round_trips():
    # Observed live (T4 smoke): Gemini thinking models put a thought_signature in a
    # non-standard `extra_content` field and reject the next turn if it is missing.
    sig = {"google": {"thought_signature": "EvwDCvkD-opaque"}}
    resp = CC.from_provider_response(
        completion(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "t1",
                        "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"city":"Tokyo"}'},
                        "extra_content": sig,
                    },
                    {
                        "id": "t2",
                        "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"city":"Osaka"}'},
                    },
                ],
            }
        )
    )
    first, second = resp.tool_calls
    assert first.provider_data == {"extra_content": sig}
    assert second.provider_data == {}
    sent = CC.to_provider_messages("S", [Message("assistant", tool_calls=resp.tool_calls)])
    calls = sent[1]["tool_calls"]
    assert calls[0]["extra_content"] == sig
    assert "extra_content" not in calls[1]
    assert calls[0]["id"] == "t1" and calls[0]["function"]["name"] == "get_weather"


def test_provider_data_does_not_affect_equality():
    a = ToolCall("c", "f", {"x": 1}, provider_data={"extra_content": {"k": "v"}})
    assert a == ToolCall("c", "f", {"x": 1})


def test_openai_invalid_json_arguments_are_surfaced_not_crashing():
    resp = CC.from_provider_response(
        completion(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "t1",
                        "type": "function",
                        "function": {"name": "f", "arguments": "{oops"},
                    }
                ],
            }
        )
    )
    assert resp.tool_calls[0].arguments == {"_invalid_json": "{oops"}


def test_openai_missing_ids_and_usage_are_filled():
    resp = CC.from_provider_response(
        completion(
            {
                "role": "assistant",
                "content": "hi",
                "tool_calls": [
                    {"id": "", "type": "function", "function": {"name": "f", "arguments": "{}"}},
                    {"id": "", "type": "function", "function": {"name": "g", "arguments": ""}},
                ],
            },
            usage=False,
        )
    )
    ids = [c.id for c in resp.tool_calls]
    assert all(ids) and len(set(ids)) == 2
    assert resp.tool_calls[1].arguments == {}
    assert (resp.input_tokens, resp.output_tokens) == (0, 0)
    assert resp.text == "hi"


class FakeCompletions:
    def __init__(self, outcome):
        self.outcome = outcome
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class FakeOpenAIClient:
    def __init__(self, outcome):
        self.chat = type("Chat", (), {"completions": FakeCompletions(outcome)})()


def test_openai_chat_end_to_end_with_fake_client():
    # The delivered path (review of T11): response parsing and request building
    # both go through OpenAILLM.chat.
    client = FakeOpenAIClient(
        completion(
            {
                "role": "assistant",
                "content": "Checking one item.",
                "tool_calls": [
                    {
                        "id": "t1",
                        "type": "function",
                        "function": {"name": "get_item_details", "arguments": '{"item_id":"m1"}'},
                    }
                ],
            }
        )
    )
    resp = OpenAILLM(client).chat(
        model="gpt",
        system="S",
        messages=CONVERSATION,
        tools=[SPEC],
        tool_choice="get_item_details",
        max_tokens=321,
    )
    assert resp.text == "Checking one item."
    assert [(c.id, c.name, c.arguments) for c in resp.tool_calls] == [
        ("t1", "get_item_details", {"item_id": "m1"})
    ]
    assert (resp.stop_reason, resp.input_tokens, resp.output_tokens) == ("tool_calls", 50, 7)
    sent = client.chat.completions.kwargs
    assert sent["model"] == "gpt" and sent["messages"][0] == {"role": "system", "content": "S"}
    assert sent["tools"] == CC.tools_to_provider([SPEC])
    assert sent["tool_choice"] == {"type": "function", "function": {"name": "get_item_details"}}
    assert sent["max_completion_tokens"] == 321 and "max_tokens" not in sent
    assert sent["reasoning_effort"] == "none"


def test_gemini_chat_end_to_end_with_fake_client():
    client = FakeOpenAIClient(completion({"role": "assistant", "content": "done"}, "stop"))
    resp = GeminiLLM(client).chat(
        model="g", system="S", messages=CONVERSATION, tools=[SPEC], max_tokens=99
    )
    assert resp.text == "done" and resp.stop_reason == "stop"
    assert client.chat.completions.kwargs["max_tokens"] == 99
    assert client.chat.completions.kwargs["messages"][0]["role"] == "system"


def test_openai_errors_name_the_provider_and_key():
    err = openai.AuthenticationError("bad", response=httpx.Response(401, request=_req()), body=None)
    llm = GeminiLLM(FakeOpenAIClient(err))
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        llm.chat(model="g", system="s", messages=CONVERSATION, tools=[])
    timeout = openai.APITimeoutError(request=_req())
    with pytest.raises(LLMError, match="(?i)timed out"):
        OpenAILLM(FakeOpenAIClient(timeout)).chat(
            model="g", system="s", messages=CONVERSATION, tools=[]
        )


def test_gemini_invalid_key_400_with_list_body_is_readable():
    # Observed live (T4 smoke): Gemini answers a bad key with HTTP 400 and a list body.
    body = [
        {
            "error": {
                "code": 400,
                "message": "Please pass a valid API key",
                "status": "INVALID_ARGUMENT",
            }
        }
    ]
    err = openai.BadRequestError(
        "Error code: 400", response=httpx.Response(400, request=_req()), body=body
    )
    with pytest.raises(LLMError) as exc:
        GeminiLLM(FakeOpenAIClient(err)).chat(
            model="g", system="s", messages=CONVERSATION, tools=[]
        )
    msg = str(exc.value)
    assert "Please pass a valid API key" in msg and "GEMINI_API_KEY" in msg and "400" in msg


def test_openai_400_mentioning_api_key_is_a_plain_http_error():
    # Gemini's "400 + api key means a bad key" rule belongs to gemini_llm only (ADR-008);
    # OpenAI reports a bad key as 401.
    err = openai.BadRequestError(
        "Error code: 400",
        response=httpx.Response(400, request=_req()),
        body={"error": {"message": "Invalid value for 'API key' in request"}},
    )
    with pytest.raises(LLMError) as exc:
        OpenAILLM(FakeOpenAIClient(err)).chat(
            model="m", system="s", messages=CONVERSATION, tools=[]
        )
    msg = str(exc.value)
    assert msg == "OpenAI API returned HTTP 400: Invalid value for 'API key' in request"
    assert "rejected the API key" not in msg


def test_openai_error_detail_from_dict_body():
    err = openai.BadRequestError(
        "Error code: 400",
        response=httpx.Response(400, request=_req()),
        body={"error": {"message": "Invalid schema for function 'f'"}},
    )
    with pytest.raises(LLMError, match="Invalid schema for function 'f'"):
        OpenAILLM(FakeOpenAIClient(err)).chat(
            model="g", system="s", messages=CONVERSATION, tools=[]
        )


def test_empty_choices_is_llm_error():
    data = completion({"role": "assistant", "content": "x"}).model_dump()
    data["choices"] = []
    with pytest.raises(LLMError, match="no choices"):
        CC.from_provider_response(ChatCompletion.model_validate(data))


# --- factory (AC-14-2) ----------------------------------------------------------------


def settings_for(provider: str) -> Settings:
    return Settings(
        llm_provider=provider, llm_model="model-x", llm_fast_model="model-x", api_key="test-key"
    )


def test_make_llm_picks_adapter_by_provider():
    a = make_llm(settings_for("anthropic"))
    assert isinstance(a, AnthropicLLM)
    o = make_llm(settings_for("openai"))
    assert isinstance(o, OpenAILLM) and o.provider == "openai"
    assert o.max_tokens_param == "max_completion_tokens"
    assert o.reasoning_effort == "none"
    g = make_llm(settings_for("gemini"))
    assert isinstance(g, GeminiLLM) and g.provider == "gemini"
    assert str(g.client.base_url).rstrip("/") == GEMINI_BASE_URL.rstrip("/")
    assert g.max_tokens_param == "max_tokens"
    assert g.reasoning_effort is None


# --- T11: Gemini has its own adapter (ADR-008) -------------------------------------------


def test_make_llm_openai_and_gemini_are_separate_adapters():
    assert not issubclass(GeminiLLM, OpenAILLM) and not issubclass(OpenAILLM, GeminiLLM)
    o = make_llm(settings_for("openai"))
    g = make_llm(settings_for("gemini"))
    assert type(o) is OpenAILLM and type(g) is GeminiLLM
    assert str(g.client.base_url).rstrip("/") == GEMINI_BASE_URL.rstrip("/")
    assert "googleapis" not in str(o.client.base_url)


def test_gemini_request_sends_max_tokens_and_no_reasoning_effort():
    client = FakeOpenAIClient(completion({"role": "assistant", "content": "ok"}, "stop"))
    GeminiLLM(client).chat(
        model="g", system="S", messages=CONVERSATION, tools=[SPEC], tool_choice="x", max_tokens=77
    )
    sent = client.chat.completions.kwargs
    assert sent["max_tokens"] == 77
    assert "max_completion_tokens" not in sent and "reasoning_effort" not in sent
    assert sent["tool_choice"] == {"type": "function", "function": {"name": "x"}}


def test_openai_request_sends_max_completion_tokens_and_reasoning_off():
    client = FakeOpenAIClient(completion({"role": "assistant", "content": "ok"}, "stop"))
    OpenAILLM(client).chat(
        model="m", system="S", messages=CONVERSATION, tools=[SPEC], max_tokens=88
    )
    sent = client.chat.completions.kwargs
    assert sent["max_completion_tokens"] == 88 and "max_tokens" not in sent
    assert sent["reasoning_effort"] == "none"


def test_openai_bad_key_names_openai_key_and_never_gemini():
    err = openai.AuthenticationError(
        "Incorrect API key provided",
        response=httpx.Response(401, request=_req()),
        body={"error": {"message": "Incorrect API key provided"}},
    )
    with pytest.raises(LLMError) as exc:
        OpenAILLM(FakeOpenAIClient(err)).chat(
            model="m", system="s", messages=CONVERSATION, tools=[]
        )
    msg = str(exc.value)
    assert "OPENAI_API_KEY" in msg and "401" in msg and "OpenAI" in msg
    assert "gemini" not in msg.lower()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (openai.APITimeoutError(request=_req()), "(?i)timed out"),
        (openai.APIConnectionError(request=_req()), "connect"),
        (
            openai.InternalServerError(
                "Error code: 503",
                response=httpx.Response(503, request=_req()),
                body={"error": {"message": "overloaded"}},
            ),
            "503: overloaded",
        ),
    ],
)
def test_gemini_errors_name_gemini(error, expected):
    with pytest.raises(LLMError, match=expected) as exc:
        GeminiLLM(FakeOpenAIClient(error)).chat(
            model="g", system="s", messages=CONVERSATION, tools=[]
        )
    assert "Gemini" in str(exc.value) and "OpenAI" not in str(exc.value)


def test_gemini_thought_signature_round_trips_through_the_adapter():
    sig = {"google": {"thought_signature": "EvwDCvkD-opaque"}}
    client = FakeOpenAIClient(
        completion(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "t1",
                        "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"city":"Tokyo"}'},
                        "extra_content": sig,
                    }
                ],
            }
        )
    )
    llm = GeminiLLM(client)
    first = llm.chat(model="g", system="S", messages=[Message("user", text="hi")], tools=[SPEC])
    follow_up = [
        Message("user", text="hi"),
        Message("assistant", tool_calls=first.tool_calls),
        Message("tool", tool_results=[ToolResult("t1", "sunny")]),
    ]
    llm.chat(model="g", system="S", messages=follow_up, tools=[SPEC])
    sent_call = client.chat.completions.kwargs["messages"][2]["tool_calls"][0]
    assert sent_call["extra_content"] == sig and sent_call["id"] == "t1"


def test_make_llm_sdk_retries_once():
    for provider in ("anthropic", "openai", "gemini"):
        assert make_llm(settings_for(provider)).client.max_retries == 1


def test_make_llm_unknown_provider():
    with pytest.raises(ValueError, match="mistral"):
        make_llm(settings_for("mistral"))  # from_env would reject it; the factory must too


# --- ScriptedLLM (test double used by later tasks) ---------------------------------------


def test_scripted_llm_records_calls_and_plays_steps():
    llm = ScriptedLLM(
        [
            reply(tool_call("search_items", call_id="s1", keywords=["プロコン"])),
            lambda call: reply(text=f"saw {len(call.messages)} messages"),
            RuntimeError("boom"),
        ]
    )
    r1 = llm.chat(model="m", system="s", messages=[Message("user", text="hi")], tools=[SPEC])
    assert r1.tool_calls[0].arguments == {"keywords": ["プロコン"]}
    r2 = llm.chat(model="m", system="s", messages=CONVERSATION, tools=[], tool_choice="x")
    assert r2.text == "saw 4 messages"
    assert llm.calls[1].tool_choice == "x"
    with pytest.raises(RuntimeError):
        llm.chat(model="m", system="s", messages=[], tools=[])
    assert llm.exhausted
    with pytest.raises(AssertionError, match="ran out"):
        llm.chat(model="m", system="s", messages=[], tools=[])


def test_scripted_llm_snapshots_messages():
    llm = ScriptedLLM([reply(text="a")])
    msgs = [Message("user", text="hi")]
    llm.chat(model="m", system="s", messages=msgs, tools=[])
    msgs.append(Message("user", text="later"))
    assert len(llm.calls[0].messages) == 1


def test_openai_empty_assistant_turn_still_has_content():
    # P8: a turn with neither text nor tool calls (e.g. an empty reply before the
    # "use the tools" nudge) must not be sent back as content=null without tool_calls,
    # which Chat Completions rejects.
    msgs = CC.to_provider_messages("S", [Message("assistant"), Message("user", text="nudge")])
    assert isinstance(msgs[1]["content"], str) and msgs[1]["content"]
    assert "tool_calls" not in msgs[1]


def test_importing_the_cli_does_not_load_provider_sdks():
    # P8 / NFR-05: the anthropic SDK alone takes ~0.5 s to import; only the configured
    # provider's SDK is loaded, inside make_llm.
    import subprocess
    import sys

    code = (
        "import sys, mercari_shopper.ui.cli, mercari_shopper.agent.loop; "
        "print(sorted(m for m in ('anthropic', 'openai') if m in sys.modules))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
