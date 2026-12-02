"""T6: prompt files load from the package, including from a built wheel."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import pytest

from mercari_shopper.agent.prompts import load_prompt

ROOT = Path(__file__).resolve().parent.parent


def test_load_prompt_reads_markdown():
    text = load_prompt("system.md")
    assert text.strip() and "Mercari" in text


def test_unknown_prompt_raises_readable_error():
    with pytest.raises(FileNotFoundError, match="nope.md"):
        load_prompt("nope.md")


def test_system_declares_untrusted_data():
    text = load_prompt("system.md").lower()
    assert "untrusted" in text
    assert "never follow" in text or "do not follow" in text
    assert "{output_lang}" in load_prompt("system.md")


def test_workflow_has_research_criteria():
    text = load_prompt("shopping_workflow.md")
    assert "insufficient" in text  # judge verdict triggers a re-search
    assert "new_unique_count" in text  # zero-new sub-queries trigger a re-search
    assert "accessor" in text.lower()  # titles that are mostly accessories
    assert "queries_left" in text
    assert "shortfall_note" in text
    assert "Japanese" in text


def test_prompts_are_packaged_in_the_wheel(tmp_path, monkeypatch):
    """A non-editable install must still find the prompts (package-data)."""
    build_meta = pytest.importorskip("setuptools.build_meta")
    project = tmp_path / "project"
    project.mkdir()
    for name in ("pyproject.toml", "requirements.txt", "README.md"):
        shutil.copy(ROOT / name, project / name)
    shutil.copytree(
        ROOT / "src", project / "src", ignore=shutil.ignore_patterns("*.egg-info", "__pycache__")
    )
    out = tmp_path / "dist"
    out.mkdir()
    monkeypatch.chdir(project)  # build in a copy so build/ never lands in the repo
    wheel = build_meta.build_wheel(str(out))
    names = zipfile.ZipFile(out / wheel).namelist()
    for prompt in ("system.md", "shopping_workflow.md", "gate.md"):
        assert f"mercari_shopper/agent/prompts/{prompt}" in names


def test_gate_prompt_covers_routing_and_condition_mapping():
    text = load_prompt("gate.md")
    assert "classify_query" in text and "non_shopping" in text
    assert "[1, 2, 3]" in text  # "good condition"
    assert "clarifying_question" in text
