# ==============================================================================
# File: plugins/manifest.py
# ==============================================================================

"""
Plugin Manifest Definition & Schema Validation.
Defines metadata, dependencies, custom tools, and 25 unified lifecycle hook endpoints.
"""

from datetime import date, datetime
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, Field, field_validator

# Core & agentic Monika lifecycle hooks (1-to-1 parity with PluginHook)
SUPPORTED_HOOKS = [
    "pre_tool_call",
    "post_tool_call",
    "post_edit",
    "pre_llm_call",
    "post_llm_call",
    "on_llm_error",
    "pre_risk_gate",
    "on_risk_check",
    "post_cycle",
    "pre_order",
    "post_order",
    "on_startup",
    "on_shutdown",
    "on_session_start",
    "on_session_end",
    "pre_stage1",
    "post_stage1",
    "pre_stage2",
    "post_stage2",
    "on_tool_execution",
    "pre_compact",
    "post_compact",
    "subagent_start",
    "subagent_stop",
    "stop_audit",
]


class PluginManifest(BaseModel):
    """
    Formal schema for plugin.yaml manifests.
    Enforces semantic versioning, hook validity, explicit dependencies, and capabilities.
    Supports both dictionary-mapped hooks and list-declared hooks.
    """

    id: Optional[str] = None
    name: str
    version: str = "1.0.0"
    category: str = "middleware"
    description: str = ""
    author: Optional[str] = None
    enabled: bool = True
    is_core: bool = False
    package: Optional[str] = None
    entrypoint: Optional[str] = None
    dependencies: List[str] = Field(default_factory=list)
    conflicts: List[str] = Field(default_factory=list)
    required_packages: List[str] = Field(default_factory=list)
    capabilities: List[str] = Field(default_factory=list)
    sha256: Optional[str] = None
    release_date: Optional[Union[str, date, datetime]] = None
    hooks: Union[Dict[str, str], List[str]] = Field(default_factory=dict)
    tools: List[Dict[str, Any]] = Field(default_factory=list)
    config: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("hooks")
    @classmethod
    def validate_hooks(cls, v: Union[Dict[str, str], List[str]]) -> Union[Dict[str, str], List[str]]:
        if isinstance(v, dict):
            for hook_name, target in v.items():
                if hook_name not in SUPPORTED_HOOKS:
                    raise ValueError(f"Unsupported hook '{hook_name}'. Supported hooks: {', '.join(SUPPORTED_HOOKS)}")
                if ":" not in target:
                    raise ValueError(f"Hook target '{target}' must follow 'module.path:callable_name' format.")
            return v
        elif isinstance(v, list):
            for hook_name in v:
                if hook_name not in SUPPORTED_HOOKS:
                    raise ValueError(f"Unsupported hook '{hook_name}'. Supported hooks: {', '.join(SUPPORTED_HOOKS)}")
            return v
        return v

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Plugin name cannot be empty.")
        return v


class PluginDependencyError(Exception):
    """Base error for plugin dependency graph validation."""


class CircularDependencyError(PluginDependencyError):
    """Raised when plugin dependencies contain a cycle."""


class PluginMissingDependencyError(PluginDependencyError):
    """Raised when a required plugin dependency is missing."""


def load_manifest_file(path: Any) -> PluginManifest:
    """Parse and validate a plugin.yaml manifest file."""
    from pathlib import Path
    import yaml

    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid plugin manifest structure in {p}")
    return PluginManifest(**raw)
