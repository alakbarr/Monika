"""
Plugin System for Monika Trading Agent.
Unified facade backed by PluginEngine and PluginManifest.
"""

from monika.application.plugins.engine.engine import PluginEngine, get_plugin_engine
from monika.application.plugins.manifest import (
    SUPPORTED_HOOKS,
    CircularDependencyError,
    PluginDependencyError,
    PluginManifest,
    PluginMissingDependencyError,
    load_manifest_file,
)

__all__ = [
    "PluginEngine",
    "get_plugin_engine",
    "PluginManifest",
    "SUPPORTED_HOOKS",
    "PluginDependencyError",
    "CircularDependencyError",
    "PluginMissingDependencyError",
    "load_manifest_file",
]
