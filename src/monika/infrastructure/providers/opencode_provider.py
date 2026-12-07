"""Backwards-compatible facade for modularized OpenCodeProvider."""

from __future__ import annotations

from monika.infrastructure.providers.opencode.acp_sandbox import find_opencode_binary, probe_opencode_cli_version
from monika.infrastructure.providers.opencode.acp_worker import shutdown_shared_opencode_acp_worker
from monika.infrastructure.providers.opencode.client import OpenCodeProvider, logger
from monika.infrastructure.providers.opencode.models import (
    DEFAULT_OPENCODE_BASE_URL,
    DEFAULT_OPENCODE_GO_ROOT,
    DEFAULT_OPENCODE_ZEN_ROOT,
    OpenCodeModelSpec,
    get_opencode_free_model_ids,
    get_opencode_model_specs,
    model_spec_to_opencode_spec,
    normalize_opencode_root as _normalize_opencode_root,
    resolve_opencode_model,
)

__all__ = [
    "DEFAULT_OPENCODE_BASE_URL",
    "DEFAULT_OPENCODE_GO_ROOT",
    "DEFAULT_OPENCODE_ZEN_ROOT",
    "OpenCodeModelSpec",
    "OpenCodeProvider",
    "_normalize_opencode_root",
    "find_opencode_binary",
    "get_opencode_free_model_ids",
    "get_opencode_model_specs",
    "logger",
    "model_spec_to_opencode_spec",
    "probe_opencode_cli_version",
    "resolve_opencode_model",
    "shutdown_shared_opencode_acp_worker",
]
