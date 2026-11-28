"""Modularized OpenCode v2 Dual-Transport (Local ACP Free Tier + Cloud HTTP Console/Go/SystemOne) provider."""

from __future__ import annotations

from monika.infrastructure.providers.opencode.acp_sandbox import find_opencode_binary, probe_opencode_cli_version
from monika.infrastructure.providers.opencode.acp_worker import (
    get_shared_opencode_acp_worker,
    shutdown_shared_opencode_acp_worker,
)
from monika.infrastructure.providers.opencode.client import OpenCodeProvider, logger
from monika.infrastructure.providers.opencode.models import (
    DEFAULT_OPENCODE_BASE_URL,
    DEFAULT_OPENCODE_GO_ROOT,
    DEFAULT_OPENCODE_ZEN_ROOT,
    OPENCODE_FREE_MODEL_IDS,
    OpenCodeModelSpec,
    _OPENCODE_MODEL_ALIASES,
    _OPENCODE_MODEL_SPECS,
    extract_opencode_usage_metadata,
    normalize_opencode_root,
    resolve_opencode_model,
)

__all__ = [
    "DEFAULT_OPENCODE_BASE_URL",
    "DEFAULT_OPENCODE_GO_ROOT",
    "DEFAULT_OPENCODE_ZEN_ROOT",
    "OPENCODE_FREE_MODEL_IDS",
    "OpenCodeModelSpec",
    "OpenCodeProvider",
    "_OPENCODE_MODEL_ALIASES",
    "_OPENCODE_MODEL_SPECS",
    "extract_opencode_usage_metadata",
    "find_opencode_binary",
    "get_shared_opencode_acp_worker",
    "logger",
    "normalize_opencode_root",
    "probe_opencode_cli_version",
    "resolve_opencode_model",
    "shutdown_shared_opencode_acp_worker",
]
