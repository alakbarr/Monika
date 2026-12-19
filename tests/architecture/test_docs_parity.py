"""
Architecture tests verifying synchronization between code, documentation, and agent directives.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from unittest.mock import patch

from scripts.generate_ast_docs import main as generate_ast_docs_main

_REPO_ROOT = Path(__file__).resolve().parents[2]
_AGENTS_MD_MAX_BYTES = 22_000
_REPO_PATH_PREFIXES = (
    "src/",
    "scripts/",
    "tests/",
    "apps/",
    "docs/",
    "config/",
    "frontend/",
    ".github/",
)
_ROOT_FILES = frozenset(
    {
        "AGENTS.md",
        "GEMINI.md",
        "PRD.md",
        "INDEX.md",
        "STRUCTURE.md",
        "pyproject.toml",
        "requirements.txt",
        "pytest.ini",
        ".importlinter",
        ".env.example",
    }
)
_BACKTICK_TOKEN_RE = re.compile(r"`([^`\n]+)`")


def extract_referenced_repo_paths(markdown_text: str) -> list[str]:
    """Extract concrete repo file/directory paths referenced inside backticks in Markdown."""
    found: set[str] = set()
    for match in _BACKTICK_TOKEN_RE.finditer(markdown_text):
        snippet = match.group(1)
        for raw_tok in re.split(r"[\s;,()]+", snippet):
            tok = raw_tok.strip("'\"[]")
            if not tok or any(ch in tok for ch in ("*", "<", ">", "{", "}", "$", "...")):
                continue
            norm = tok.replace("\\", "/")
            if norm in _ROOT_FILES or norm.startswith(_REPO_PATH_PREFIXES):
                found.add(norm.rstrip("/"))
    return sorted(found)


def validate_agents_md_budget_and_sections(agents_path: Path, *, max_bytes: int = _AGENTS_MD_MAX_BYTES) -> list[str]:
    """Return violations if AGENTS.md exceeds loader-safe byte cap or loses mandatory report items."""
    violations: list[str] = []
    raw_bytes = agents_path.read_bytes()
    if len(raw_bytes) > max_bytes:
        violations.append(
            f"{agents_path.name} is {len(raw_bytes)} bytes, exceeding zero-truncation cap ({max_bytes} bytes)"
        )
    text = raw_bytes.decode("utf-8")
    for required_item in ("1. **What changed", "3. **Verification", "6. **Risks", "7. **Commit"):
        if required_item not in text:
            violations.append(f"{agents_path.name} missing mandatory Final Report marker: {required_item!r}")
    return violations


def validate_gemini_md_import_only(gemini_path: Path) -> list[str]:
    """Ensure GEMINI.md stays a pure SSOT import stub pointing only to AGENTS.md."""
    violations: list[str] = []
    non_comment_lines = [
        line.strip()
        for line in gemini_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("<!--")
    ]
    if non_comment_lines != ["@./AGENTS.md"]:
        violations.append(f"GEMINI.md must contain only '@./AGENTS.md' import; found: {non_comment_lines!r}")
    return violations


def _is_gitignored_local_rule(filename: str) -> bool:
    gitignore = _REPO_ROOT / ".gitignore"
    if not gitignore.is_file():
        return False
    lines = {line.strip() for line in gitignore.read_text(encoding="utf-8").splitlines()}
    return filename in lines


def test_index_toc_synchronization() -> None:
    """Verify that generated AST documentation (INDEX.md & STRUCTURE.md) is strictly synchronized."""
    with patch.object(sys, "argv", ["generate_ast_docs.py", "--check"]):
        assert generate_ast_docs_main() == 0, "AST docs (INDEX.md/STRUCTURE.md) out of date"


def test_agents_md_zero_truncation_size_budget() -> None:
    """Guard AGENTS.md against silent loader truncation (<22 KB hard cap) and intact Final Report."""
    agents_path = _REPO_ROOT / "AGENTS.md"
    if not agents_path.is_file():
        assert _is_gitignored_local_rule("AGENTS.md"), "AGENTS.md missing and not gitignored"
        return
    violations = validate_agents_md_budget_and_sections(agents_path)
    assert not violations, "AGENTS.md budget/structure violation(s):\n" + "\n".join(violations)


def test_gemini_md_single_source_of_truth_import() -> None:
    """Ensure GEMINI.md never duplicates rules and strictly imports AGENTS.md."""
    gemini_path = _REPO_ROOT / "GEMINI.md"
    if not gemini_path.is_file():
        assert _is_gitignored_local_rule("GEMINI.md"), "GEMINI.md missing and not gitignored"
        return
    violations = validate_gemini_md_import_only(gemini_path)
    assert not violations, "\n".join(violations)


def test_agents_md_referenced_repo_paths_exist() -> None:
    """Every concrete repo path cited in AGENTS.md must exist on disk (zero doc drift)."""
    agents_path = _REPO_ROOT / "AGENTS.md"
    if not agents_path.is_file():
        assert _is_gitignored_local_rule("AGENTS.md"), "AGENTS.md missing and not gitignored"
        return
    agents_text = agents_path.read_text(encoding="utf-8")
    paths = extract_referenced_repo_paths(agents_text)
    assert len(paths) >= 20, f"Expected >=20 referenced repo paths in AGENTS.md, got {len(paths)}"
    missing = [rel for rel in paths if not (_REPO_ROOT / rel).exists()]
    assert not missing, "Stale/non-existent repo path(s) referenced in AGENTS.md:\n" + "\n".join(missing)


def test_engineering_standards_companion_exists_and_defers_to_agents_md() -> None:
    """Ensure companion engineering reference doc exists and declares AGENTS.md as sole authority."""
    companion = _REPO_ROOT / "docs" / "architecture" / "ENGINEERING_STANDARDS.md"
    assert companion.is_file(), f"Missing companion doc: {companion}"
    text = companion.read_text(encoding="utf-8")
    assert "never overrides `AGENTS.md`" in text
    assert "Canonical SSOT Lookup Table" in text
    assert "Adversarial Diff Self-Review Rubric" in text


def test_docs_parity_guards_reject_synthetic_violations(tmp_path: Path) -> None:
    """Prove AGENTS.md size/section/path and GEMINI.md SSOT guards fail on synthetic violations."""
    bloated = tmp_path / "AGENTS.md"
    bloated.write_text("x" * (_AGENTS_MD_MAX_BYTES + 128), encoding="utf-8")
    budget_hits = validate_agents_md_budget_and_sections(bloated)
    assert any("exceeding zero-truncation cap" in h for h in budget_hits)
    assert any("7. **Commit" in h for h in budget_hits)

    bad_gemini = tmp_path / "GEMINI.md"
    bad_gemini.write_text("@./AGENTS.md\nExtra duplicated rule\n", encoding="utf-8")
    assert validate_gemini_md_import_only(bad_gemini)

    fake_paths = extract_referenced_repo_paths("Use `src/monika/does_not_exist.py` and `scripts/nope.py`.")
    assert fake_paths == ["scripts/nope.py", "src/monika/does_not_exist.py"]
