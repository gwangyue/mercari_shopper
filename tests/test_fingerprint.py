"""Prompt fingerprint: a hash of everything the model reads, part by part (eval versioning)."""

from __future__ import annotations

from factories import make_settings

from mercari_shopper.agent import fingerprint as fp
from mercari_shopper.agent import loop
from mercari_shopper.tools.search import SearchItemsTool

SETTINGS = make_settings()


def test_fingerprint_is_stable_and_has_named_parts():
    a, b = fp.prompt_fingerprint(SETTINGS), fp.prompt_fingerprint(SETTINGS)
    assert a == b
    assert set(a["parts"]) == {
        "gate_prompt",
        "classify_tool",
        "system_prompt",
        "tools",
        "task_template",
        "nudges",
    }
    assert len(a["sha"]) == fp.SHORT_LEN


def test_tool_description_change_shows_up_as_the_tools_part(monkeypatch):
    before = fp.prompt_fingerprint(SETTINGS)
    monkeypatch.setattr(SearchItemsTool, "description", SearchItemsTool.description + " Extra.")
    after = fp.prompt_fingerprint(SETTINGS)
    assert after["sha"] != before["sha"]
    assert fp.changed_parts(before, after) == ["tools"]


def test_system_prompt_edit_changes_only_the_system_part(monkeypatch):
    before = fp.prompt_fingerprint(SETTINGS)
    real = loop.load_prompt
    monkeypatch.setattr(loop, "load_prompt", lambda name: real(name) + "\nBe brief.")
    after = fp.prompt_fingerprint(SETTINGS)
    assert fp.changed_parts(before, after) == ["system_prompt"]


def test_limits_in_the_task_message_count():
    before = fp.prompt_fingerprint(SETTINGS)
    after = fp.prompt_fingerprint(make_settings(max_queries=SETTINGS.max_queries + 1))
    assert fp.changed_parts(before, after) == ["task_template"]


def test_changed_parts_handles_missing_fingerprints():
    assert fp.changed_parts(None, fp.prompt_fingerprint(SETTINGS)) is None
