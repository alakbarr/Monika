"""Backwards-compatible facade for modularized OpenCodeProvider."""

from __future__ import annotations

from monika.infrastructure.providers.opencode.client import OpenCodeProvider, logger
from monika.infrastructure.providers.opencode.models import (
    DEFAULT_OPENCODE_BASE_URL,
    DEFAULT_OPENCODE_GO_ROOT,
    DEFAULT_OPENCODE_ZEN_ROOT,
    OpenCodeModelSpec,
    _OPENCODE_MODEL_ALIASES,
    _OPENCODE_MODEL_SPECS,
    normalize_opencode_root as _normalize_opencode_root,
    resolve_opencode_model,
)

__all__ = [
    "DEFAULT_OPENCODE_BASE_URL",
    "DEFAULT_OPENCODE_GO_ROOT",
    "DEFAULT_OPENCODE_ZEN_ROOT",
    "OpenCodeModelSpec",
    "OpenCodeProvider",
    "_OPENCODE_MODEL_ALIASES",
    "_OPENCODE_MODEL_SPECS",
    "_normalize_opencode_root",
    "logger",
    "resolve_opencode_model",
]
