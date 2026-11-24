"""Pure model-family predicates for specialized Gemini API endpoints."""

from __future__ import annotations

_GEMINI_DECISION_PREFIXES: tuple[str, ...] = ("gemini-decision-",)
_GEMINI_INTERACTIONS_PREFIXES: tuple[str, ...] = ("antigravity-preview-",)
_LOCAL_ACP_PREFIXES: tuple[str, ...] = ("antigravity/", "antigravity:", "agy/", "agy:")


def strip_gemini_prefix(model_name: str | None) -> str:
    """Strip canonical Gemini API routing prefixes while preserving bare model IDs."""
    clean = str(model_name or "").strip().lower()
    changed = True
    while changed:
        changed = False
        for pfx in ("gemini:", "google/", "models/"):
            if clean.startswith(pfx):
                clean = clean[len(pfx) :]
                changed = True
                break
    return clean


def is_gemini_decision_model(model_name: str | None) -> bool:
    """Return True for Google Gemini Decisions API models (e.g. gemini-decision-1)."""
    raw = str(model_name or "").strip().lower()
    if not raw or raw.startswith(_LOCAL_ACP_PREFIXES):
        return False
    return strip_gemini_prefix(raw).startswith(_GEMINI_DECISION_PREFIXES)


def is_gemini_interactions_agent_model(model_name: str | None) -> bool:
    """Return True for Gemini Interactions API managed agent models (antigravity-preview-*).

    Explicitly excludes local Antigravity CLI ACP bridge prefixes (antigravity/, antigravity:, agy/, agy:).
    """
    raw = str(model_name or "").strip().lower()
    if not raw or raw.startswith(_LOCAL_ACP_PREFIXES):
        return False
    return strip_gemini_prefix(raw).startswith(_GEMINI_INTERACTIONS_PREFIXES)


__all__ = [
    "is_gemini_decision_model",
    "is_gemini_interactions_agent_model",
    "strip_gemini_prefix",
]
