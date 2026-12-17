"""Pure filesystem lookup helpers for crystallized skills and deprecation status."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import List, Optional

from monika.core.paths import get_runtime_skills_dir, get_skills_dir, get_static_skills_dir

logger = logging.getLogger("TradingAgent.Skills.CrystallizedRegistry")

_DEPRECATED_MARKERS = (
    "status: deprecated",
    "status: 'deprecated'",
    'status: "deprecated"',
    "is_deprecated: true",
)


def _is_marked_deprecated(content_str: str) -> bool:
    return any(marker in content_str for marker in _DEPRECATED_MARKERS)


def _resolve_search_dirs(skills_dir: Optional[Path] = None, default_dir: Optional[Path] = None) -> List[Path]:
    if skills_dir is not None:
        return [skills_dir]
    runtime_cryst = default_dir if default_dir is not None else (get_runtime_skills_dir() / "crystallized")
    return [
        runtime_cryst,
        get_static_skills_dir() / "crystallized",
        get_skills_dir() / "crystallized",
    ]


def is_skill_deprecated(
    skill_name: str,
    skills_dir: Optional[Path] = None,
    default_dir: Optional[Path] = None,
) -> bool:
    """Return True if the specified skill is explicitly marked as deprecated."""
    if not skill_name:
        return False
    clean_name = skill_name.strip().lower().replace(".md", "")
    search_dirs = _resolve_search_dirs(skills_dir=skills_dir, default_dir=default_dir)
    candidates: List[Path] = []
    for base_dir in search_dirs:
        candidates.extend(
            [
                base_dir / f"{clean_name}.md",
                base_dir / f"{clean_name.replace('crystallized_', '')}.md",
                base_dir.parent / "trading" / "playbooks" / f"{clean_name}.md",
                base_dir.parent / "trading" / f"{clean_name}.md",
                base_dir.parent / "playbooks" / f"{clean_name}.md",
            ]
        )
    for path in candidates:
        if path.exists():
            try:
                content_str = path.read_text(encoding="utf-8")
                if _is_marked_deprecated(content_str):
                    return True
            except Exception as exc:
                logger.debug("Crystallized skill deprecation check skipped for %s: %s", path, exc)
    return False


def get_crystallized_skills_for_symbol(
    symbol: str,
    skills_dir: Optional[Path] = None,
    default_dir: Optional[Path] = None,
) -> List[str]:
    """Return stems of active, non-deprecated crystallized skills matching target symbol."""
    if not symbol:
        return []
    sym_clean = symbol.strip().lower().replace("/", "")
    search_dirs = _resolve_search_dirs(skills_dir=skills_dir, default_dir=default_dir)

    matching: List[str] = []
    seen_stems: set[str] = set()
    for s_dir in search_dirs:
        if not s_dir.exists():
            continue
        for f in s_dir.glob("*.md"):
            stem = f.stem
            if stem in seen_stems:
                continue
            seen_stems.add(stem)

            if sym_clean in f.name.lower():
                if is_skill_deprecated(stem, skills_dir=s_dir, default_dir=default_dir):
                    continue
                try:
                    content_str = f.read_text(encoding="utf-8")
                    if _is_marked_deprecated(content_str):
                        logger.debug(f"[CrystallizedRegistry] Skipping deprecated crystallized skill: {f.name}")
                        continue
                except Exception as exc:
                    logger.debug("Crystallized skill scan skipped for %s: %s", f.name, exc)
                matching.append(stem)
    return matching
