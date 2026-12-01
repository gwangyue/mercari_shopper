"""Prompt fingerprint: hashes of everything the model reads, part by part (eval versioning).

Covers the prompt files and every model-facing string that lives in code (tool
descriptions, schema field descriptions, the task message, nudges). Code that only
shapes tool *results* (item_view, ranking) is covered by the git commit the eval
report stores alongside.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from typing import Any

from mercari_shopper.agent import gate, loop
from mercari_shopper.agent.prompts import load_prompt
from mercari_shopper.config import Settings
from mercari_shopper.models import UserRequest
from mercari_shopper.tools import ToolExecutor

SHORT_LEN = 12
# A fixed request, so the task-message template can be hashed without a real run.
_SAMPLE_REQUEST = UserRequest(
    intent="shopping", input_language="zh", product="sample", budget_max=10000
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:SHORT_LEN]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def prompt_fingerprint(settings: Settings) -> dict[str, Any]:
    """{"sha": combined hash, "parts": {part: hash}}; equal sha = the model saw the same text."""
    langs = sorted(loop.LANGUAGE_NAMES)
    parts = {
        "gate_prompt": _sha(load_prompt("gate.md")),
        "classify_tool": _sha(_json(asdict(gate.CLASSIFY_SPEC))),
        "system_prompt": _sha("\n\n".join(loop.build_system_prompt(lang) for lang in langs)),
        "tools": _sha(_json([asdict(spec) for spec in ToolExecutor().specs()])),
        "task_template": _sha(
            "\n\n".join(
                loop.render_task(_SAMPLE_REQUEST, "sample input", settings, lang) for lang in langs
            )
        ),
        "nudges": _sha(_json([loop.NUDGE_SUBMIT, gate.NUDGE_CLASSIFY])),
    }
    return {"sha": _sha(_json(parts)), "parts": parts}


def changed_parts(a: dict[str, Any] | None, b: dict[str, Any] | None) -> list[str] | None:
    """Names of parts whose hash differs; None if either side has no fingerprint."""
    if not a or not b:
        return None
    names = sorted(set(a.get("parts", {})) | set(b.get("parts", {})))
    return [n for n in names if a["parts"].get(n) != b["parts"].get(n)]
