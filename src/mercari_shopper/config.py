"""Runtime configuration (NFR-07).

`Settings` is built once by `Settings.from_env()` and passed down as an
argument. There is no module-level mutable configuration. Loading `.env` into
the process environment is the CLI's job; `from_env` only reads a mapping.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

PROVIDERS = ("anthropic", "openai", "gemini")
# Default = the delivery setup, verified end to end with the eval suite (ADR-005
# revision). Anthropic is supported and unit-tested but was never run with a real key.
DEFAULT_PROVIDER = "openai"
# (main model, fast model) used when LLM_MODEL is empty; gemini has no default.
DEFAULT_MODELS = {
    "openai": ("gpt-6.1-terra", "gpt-6-luna"),
    "anthropic": ("claude-sonnet-5-5", "claude-sonnet-5-5"),
}
API_KEY_VARS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
}
DEFAULT_RISK_WORDS = ("ジャンク", "部品取り", "動作未確認", "訳あり")
HTTP_MODES = ("live", "record", "replay")
CASSETTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


class ConfigError(ValueError):
    """Configuration is missing or invalid; the message is shown to the user."""


@dataclass(frozen=True)
class Settings:
    # LLM (FR-14)
    llm_provider: str
    llm_model: str
    llm_fast_model: str
    api_key: str = field(repr=False)

    # Plugins (AC-08-2)
    source: str = "mercari"
    ranker: str = "weighted"
    judge: str = "rule"  # rule-based judge or weighted judge

    # Agent limits (SPEC §5, FR-04, FR-07, FR-08)
    max_turns: int = 10
    max_queries: int = 6
    max_details: int = 6
    max_results_per_query: int = 20
    rank_top_n: int = 10
    judge_min_qualified: int = 5
    desc_max_chars: int = 300
    risk_words: tuple[str, ...] = DEFAULT_RISK_WORDS

    # Data source (NFR-03, NFR-08)
    use_cache: bool = True
    cache_ttl_s: int = 1800
    cache_dir: Path = Path(".cache")
    request_interval_s: float = 1.0
    timeout_s: float = 10
    retries: int = 2

    # Record / replay of Mercari data (FR-15, ADR-007)
    http_mode: str = "live"
    cassette: str | None = None
    cassette_dir: Path = Path("cassettes")

    # Observability (NFR-04)
    runs_dir: Path = Path("runs")

    def __post_init__(self) -> None:
        # Runs on dataclasses.replace() too, so CLI overrides are validated here.
        if self.http_mode not in HTTP_MODES:
            raise ConfigError(
                f"http_mode={self.http_mode!r} is not supported; "
                f"use one of: {', '.join(HTTP_MODES)}."
            )
        if self.http_mode == "live":
            if self.cassette is not None:
                raise ConfigError("a cassette name only applies to --record / --replay.")
            return
        if not self.cassette:
            raise ConfigError(
                f"--{self.http_mode} needs a cassette name, e.g. --{self.http_mode} demo."
            )
        if not CASSETTE_NAME.fullmatch(self.cassette):
            raise ConfigError(
                f"cassette name {self.cassette!r} is invalid; use letters, digits, '_' or '-' "
                "(at most 64 characters)."
            )

    @property
    def cassette_path(self) -> Path | None:
        return self.cassette_dir / self.cassette if self.cassette else None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Build settings from environment variables; raise ConfigError on problems."""
        env = os.environ if env is None else env

        provider = (env.get("LLM_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
        if provider not in PROVIDERS:
            raise ConfigError(
                f"LLM_PROVIDER={provider!r} is not supported; use one of: {', '.join(PROVIDERS)}."
            )

        model = (env.get("LLM_MODEL") or "").strip()
        default_fast = model
        if not model:
            if provider not in DEFAULT_MODELS:
                raise ConfigError(
                    f"LLM_MODEL is required when LLM_PROVIDER={provider} "
                    "(no default model ID is guessed for this provider)."
                )
            model, default_fast = DEFAULT_MODELS[provider]
        # An explicit LLM_MODEL without LLM_FAST_MODEL uses the same model for both.
        fast_model = (env.get("LLM_FAST_MODEL") or "").strip() or default_fast

        key_var = API_KEY_VARS[provider]
        api_key = (env.get(key_var) or "").strip()
        if not api_key:
            raise ConfigError(f"{key_var} is not set (required for LLM_PROVIDER={provider}).")

        return cls(
            llm_provider=provider,
            llm_model=model,
            llm_fast_model=fast_model,
            api_key=api_key,
        )
