"""Prompt markdown files shipped as package data (design §10.1)."""

from __future__ import annotations

from importlib import resources


def load_prompt(name: str) -> str:
    """Read a prompt file from this package; works from a wheel as well as a checkout."""
    path = resources.files(__name__).joinpath(name)
    if not path.is_file():
        raise FileNotFoundError(f"prompt file {name!r} is missing from {__name__}")
    return path.read_text(encoding="utf-8")
