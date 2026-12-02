"""Tests for Settings (NFR-07, FR-14)."""

import dataclasses
from pathlib import Path

import pytest

from mercari_shopper.config import ConfigError, Settings


def test_defaults_to_openai_delivery_models():
    """No LLM_PROVIDER: the verified delivery setup (OpenAI terra + luna), not Claude."""
    s = Settings.from_env({"OPENAI_API_KEY": "k"})
    assert s.llm_provider == "openai"
    assert s.llm_model == "gpt-6.1-terra"
    assert s.llm_fast_model == "gpt-6-luna"
    assert (s.source, s.ranker, s.judge) == ("mercari", "weighted", "rule")
    assert s.max_turns == 10
    assert s.max_queries == 6
    assert s.max_details == 6
    assert s.max_results_per_query == 20
    assert s.rank_top_n == 10
    assert s.judge_min_qualified == 5
    assert s.desc_max_chars == 300
    assert s.cache_ttl_s == 1800
    assert s.cache_dir == Path(".cache")
    assert s.request_interval_s == 1.0
    assert s.timeout_s == 10
    assert s.retries == 2
    assert s.risk_words == ("ジャンク", "部品取り", "動作未確認", "訳あり")
    assert s.runs_dir == Path("runs")
    assert s.use_cache is True


def test_default_provider_needs_the_openai_key():
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        Settings.from_env({"ANTHROPIC_API_KEY": "k"})


def test_anthropic_still_has_a_default_model_when_chosen():
    s = Settings.from_env({"LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "k"})
    assert s.llm_model == "claude-sonnet-5-5"
    assert s.llm_fast_model == "claude-sonnet-5-5"


def test_explicit_openai_model_without_fast_model_uses_it_for_both():
    s = Settings.from_env({"OPENAI_API_KEY": "k", "LLM_MODEL": "gpt-x"})
    assert (s.llm_model, s.llm_fast_model) == ("gpt-x", "gpt-x")


def test_explicit_model_and_fast_model():
    s = Settings.from_env(
        {
            "LLM_PROVIDER": "anthropic",
            "ANTHROPIC_API_KEY": "k",
            "LLM_MODEL": "claude-opus-5-5",
            "LLM_FAST_MODEL": "claude-haiku-5-5",
        }
    )
    assert s.llm_model == "claude-opus-5-5"
    assert s.llm_fast_model == "claude-haiku-5-5"


def test_provider_is_case_insensitive_and_trimmed():
    s = Settings.from_env({"LLM_PROVIDER": " Anthropic ", "ANTHROPIC_API_KEY": "k"})
    assert s.llm_provider == "anthropic"


def test_gemini_requires_model():
    with pytest.raises(ConfigError, match="LLM_MODEL"):
        Settings.from_env({"LLM_PROVIDER": "gemini", "GEMINI_API_KEY": "k"})


@pytest.mark.parametrize(
    ("provider", "key_var"),
    [("openai", "OPENAI_API_KEY"), ("gemini", "GEMINI_API_KEY")],
)
def test_openai_and_gemini_with_model(provider, key_var):
    s = Settings.from_env({"LLM_PROVIDER": provider, key_var: "k", "LLM_MODEL": "m-1"})
    assert s.llm_provider == provider
    assert s.llm_model == "m-1"
    assert s.llm_fast_model == "m-1"
    assert s.api_key == "k"


@pytest.mark.parametrize(
    ("provider", "key_var"),
    [
        ("anthropic", "ANTHROPIC_API_KEY"),
        ("openai", "OPENAI_API_KEY"),
        ("gemini", "GEMINI_API_KEY"),
    ],
)
def test_missing_key_names_the_variable(provider, key_var):
    env = {"LLM_PROVIDER": provider, "LLM_MODEL": "m"}
    with pytest.raises(ConfigError, match=key_var):
        Settings.from_env(env)


def test_blank_key_counts_as_missing():
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        Settings.from_env({"OPENAI_API_KEY": "  "})


def test_unknown_provider():
    with pytest.raises(ConfigError, match="LLM_PROVIDER"):
        Settings.from_env({"LLM_PROVIDER": "cohere"})


def test_settings_is_frozen():
    s = Settings.from_env({"OPENAI_API_KEY": "k"})
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.max_turns = 99  # type: ignore[misc]


def test_api_key_not_in_repr():
    s = Settings.from_env({"OPENAI_API_KEY": "sk-secret-value"})
    assert "sk-secret-value" not in repr(s)


def test_replace_for_overrides():
    s = Settings.from_env({"OPENAI_API_KEY": "k"})
    s2 = dataclasses.replace(s, use_cache=False)
    assert s2.use_cache is False
    assert s.use_cache is True


# --- record / replay (FR-15) ---------------------------------------------------


def _base() -> Settings:
    return Settings.from_env({"OPENAI_API_KEY": "k"})


def test_http_mode_defaults_to_live():
    s = _base()
    assert (s.http_mode, s.cassette, s.cassette_dir) == ("live", None, Path("cassettes"))
    assert s.cassette_path is None


@pytest.mark.parametrize("mode", ["record", "replay"])
def test_record_and_replay_need_a_cassette(mode):
    with pytest.raises(ConfigError, match=mode):
        dataclasses.replace(_base(), http_mode=mode)
    s = dataclasses.replace(_base(), http_mode=mode, cassette="eval_v1")
    assert s.cassette_path == Path("cassettes/eval_v1")


def test_unknown_http_mode_rejected():
    with pytest.raises(ConfigError, match="http_mode"):
        dataclasses.replace(_base(), http_mode="offline")


@pytest.mark.parametrize("name", ["../etc", "a/b", "", ".hidden", "x" * 65, "日本"])
def test_cassette_name_must_be_a_safe_directory_name(name):
    with pytest.raises(ConfigError):
        dataclasses.replace(_base(), http_mode="replay", cassette=name)


def test_cassette_without_mode_rejected():
    with pytest.raises(ConfigError, match="cassette"):
        dataclasses.replace(_base(), cassette="demo")
