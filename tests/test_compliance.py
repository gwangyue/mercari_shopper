"""NFR-01 compliance guard.

Scans every .py file under src/, evals/ and scripts/ (so it covers new modules
automatically) and requirements.txt. The checker functions are also tested on synthetic sources
so the guard cannot pass vacuously.
"""

import ast
import io
import sys
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
PKG = SRC / "mercari_shopper"
REQUIREMENTS = ROOT / "requirements.txt"

FIRST_PARTY = {"mercari_shopper"}
FORBIDDEN = {
    "langchain",
    "langchain_core",
    "langchain_community",
    "langgraph",
    "llama_index",
    "litellm",
    "crewai",
    "autogen",
    "haystack",
    "semantic_kernel",
    "dspy",
    "pydantic_ai",
    "smolagents",
    "agents",  # openai-agents SDK
}
PROVIDER_SDKS = {"anthropic", "openai"}
FORBIDDEN_DISTS = {name.replace("_", "-") for name in FORBIDDEN} | {"openai-agents", "llama-index"}


def _imports(source: str):
    """Yield (top_level_module, first_line, last_line) for absolute imports."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0], node.lineno, node.end_lineno
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0], node.lineno, node.end_lineno


def _comment_lines(source: str) -> set[int]:
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    return {tok.start[0] for tok in tokens if tok.type == tokenize.COMMENT}


def _is_third_party(module: str) -> bool:
    return module not in sys.stdlib_module_names and module not in FIRST_PARTY


def forbidden_imports(source: str) -> list[str]:
    return [m for m, _, _ in _imports(source) if m in FORBIDDEN]


def uncommented_third_party_imports(source: str) -> list[str]:
    comments = _comment_lines(source)
    bad = []
    for module, first, last in _imports(source):
        if _is_third_party(module) and not comments.intersection(range(first, last + 1)):
            bad.append(f"line {first}: {module}")
    return bad


def provider_sdk_imports(source: str) -> list[str]:
    return [m for m, _, _ in _imports(source) if m in PROVIDER_SDKS]


def uncommented_requirement_lines(text: str) -> list[str]:
    bad = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "#" not in stripped or not stripped.split("#", 1)[1].strip():
            bad.append(stripped)
    return bad


def _src_files() -> list[Path]:
    """Every delivered .py file: the package plus the eval and helper scripts (P8)."""
    shipped = [*PKG.rglob("*.py"), *(ROOT / "evals").glob("*.py"), *(ROOT / "scripts").glob("*.py")]
    return sorted(shipped)


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


# --- checks against the real code base -------------------------------------


def test_src_has_files():
    assert _src_files(), "no source files found under src/mercari_shopper"


@pytest.mark.parametrize("path", _src_files(), ids=_rel)
def test_no_agent_framework_imports(path):
    assert forbidden_imports(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("path", _src_files(), ids=_rel)
def test_third_party_imports_are_commented(path):
    assert uncommented_third_party_imports(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("path", _src_files(), ids=_rel)
def test_provider_sdks_only_in_llm_package(path):
    if path.is_relative_to(PKG / "llm"):
        return
    assert provider_sdk_imports(path.read_text(encoding="utf-8")) == []


def first_party_imports(source: str) -> set[str]:
    """Dotted first-party module paths a source imports (absolute or package-relative),
    including `from pkg import module` names."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            found.add(base)
            found.update(f"{base}.{a.name}".replace("..", ".") for a in node.names)
    return found


def imports_module(source: str, module: str) -> bool:
    """True if the source imports `module` (last dotted part) from mercari_shopper.llm."""
    return any(
        name.split(".")[-1] == module and (name.startswith(".") or "mercari_shopper.llm" in name)
        for name in first_party_imports(source)
    )


LLM = PKG / "llm"


def test_openai_adapter_has_no_gemini_code():
    # ADR-008: the delivered adapter holds OpenAI's own logic only.
    assert "gemini" not in (LLM / "openai_llm.py").read_text(encoding="utf-8").lower()


def test_chat_completions_format_imports_no_provider_sdk():
    assert provider_sdk_imports((LLM / "chat_completions.py").read_text(encoding="utf-8")) == []


def test_openai_and_gemini_adapters_do_not_import_each_other():
    openai_src = (LLM / "openai_llm.py").read_text(encoding="utf-8")
    gemini_src = (LLM / "gemini_llm.py").read_text(encoding="utf-8")
    assert not imports_module(openai_src, "gemini_llm")
    assert not imports_module(gemini_src, "openai_llm")
    assert imports_module(openai_src, "chat_completions")
    assert imports_module(gemini_src, "chat_completions")


def test_checker_catches_cross_adapter_imports():
    assert imports_module("from mercari_shopper.llm.openai_llm import X\n", "openai_llm")
    assert imports_module("from mercari_shopper.llm import openai_llm as O\n", "openai_llm")
    assert imports_module("from .openai_llm import X\n", "openai_llm")
    assert imports_module("from . import openai_llm\n", "openai_llm")
    assert imports_module("import mercari_shopper.llm.openai_llm\n", "openai_llm")
    assert not imports_module("from mercari_shopper.llm.chat_completions import X\n", "openai_llm")
    assert not imports_module("import openai  # sdk\n", "openai_llm")


def test_requirements_lines_are_commented():
    assert uncommented_requirement_lines(REQUIREMENTS.read_text(encoding="utf-8")) == []


def test_requirements_have_no_agent_frameworks():
    names = []
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        spec = line.split("#", 1)[0].strip()
        if spec:
            names.append(spec.split("[")[0].split("=")[0].split(">")[0].split("<")[0].strip())
    assert {n.lower().replace("_", "-") for n in names}.isdisjoint(FORBIDDEN_DISTS)


# --- the checkers themselves must catch violations -------------------------


def test_checker_catches_forbidden_import():
    src = "from langchain.agents import x  # nope\nimport litellm  # nope\n"
    assert forbidden_imports(src) == ["langchain", "litellm"]


def test_checker_catches_uncommented_import():
    src = "import os\nimport httpx\nfrom rich import print  # terminal output\n"
    assert uncommented_third_party_imports(src) == ["line 2: httpx"]


def test_checker_accepts_comment_on_multiline_import():
    src = "from pydantic import (  # validation\n    BaseModel,\n    Field,\n)\n"
    assert uncommented_third_party_imports(src) == []


def test_checker_ignores_stdlib_first_party_and_relative():
    src = "import json\nfrom mercari_shopper.config import Settings\nfrom .base import X\n"
    assert uncommented_third_party_imports(src) == []


def test_checker_finds_nested_imports():
    src = "def f():\n    import anthropic\n"
    assert provider_sdk_imports(src) == ["anthropic"]
    assert uncommented_third_party_imports(src) == ["line 2: anthropic"]


def test_checker_catches_uncommented_requirement():
    text = "# header\n\nhttpx==1.0  # http\nrich==1.0\nopenai==1.0  #\n"
    assert uncommented_requirement_lines(text) == ["rich==1.0", "openai==1.0  #"]


def test_offline_tests_cannot_open_connections():
    # NFR-09: conftest.py refuses sockets in every non-live test (P8).
    import socket

    from conftest import NetworkBlocked

    with pytest.raises(NetworkBlocked):
        socket.create_connection(("example.com", 80), timeout=1)
