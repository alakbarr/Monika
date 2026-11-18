# ==============================================================================
# File: plugins/loader.py
# ==============================================================================

"""
Plugin Dependency Resolver and Topological Loader.
Orders plugins by dependency graph before initialization, preventing missing dependency
failures and detecting circular dependency cycles at startup.
"""

import logging
import os
from collections import defaultdict, deque
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml

from monika.application.plugins.manager.extension_loader import load_single_plugin, teardown_single_plugin
from monika.application.plugins.manager.manager import PluginManager, get_plugin_manager
from monika.application.plugins.manifest import PluginManifest
from monika.core.security.supply_chain_quarantine import SupplyChainQuarantine

logger = logging.getLogger("TradingAgent.Plugins.Loader")


class PluginDependencyError(Exception):
    """Base error for plugin dependency issues."""

    pass


class MissingDependencyError(PluginDependencyError):
    """Raised when a required plugin dependency is missing."""

    pass


class CircularDependencyError(PluginDependencyError):
    """Raised when circular dependencies exist between plugins."""

    pass


def load_manifest_file(manifest_path: str) -> PluginManifest:
    """Read and validate a plugin.yaml file into a PluginManifest instance."""
    with open(manifest_path, "r", encoding="utf-8") as f:
        raw_data = yaml.safe_load(f) or {}
    return PluginManifest(**raw_data)


def topological_sort_plugins(plugin_entries: List[Tuple[PluginManifest, str]]) -> List[Tuple[PluginManifest, str]]:
    """
    Sort a list of (PluginManifest, plugin_dir) tuples topologically based on dependencies.
    Dependencies must load before the plugins that depend on them.
    Raises MissingDependencyError if a required dependency is missing.
    Raises CircularDependencyError if cycles are detected.
    """
    key_for_entry = lambda m: m.id or m.name
    entry_by_key = {key_for_entry(m): (m, path) for m, path in plugin_entries}

    # Lookup map allowing resolution by either ID or Name
    lookup: Dict[str, str] = {}
    for m, _ in plugin_entries:
        k = key_for_entry(m)
        lookup[k] = k
        lookup[m.name] = k
        if m.id:
            lookup[m.id] = k

    # Graph construction: edge from dep -> dependant (dep must be loaded before dependant)
    adj: Dict[str, List[str]] = defaultdict(list)
    in_degree: Dict[str, int] = {key_for_entry(m): 0 for m, _ in plugin_entries}

    for manifest, _ in plugin_entries:
        m_key = key_for_entry(manifest)
        for dep in manifest.dependencies:
            if dep not in lookup:
                raise MissingDependencyError(f"Plugin '{manifest.name}' requires missing dependency '{dep}'")
            dep_key = lookup[dep]
            adj[dep_key].append(m_key)
            in_degree[m_key] += 1

    # Kahn's algorithm
    queue = deque([name for name, deg in in_degree.items() if deg == 0])
    sorted_keys: List[str] = []

    while queue:
        curr = queue.popleft()
        sorted_keys.append(curr)

        for neighbor in adj[curr]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    if len(sorted_keys) != len(plugin_entries):
        cyclic_plugins = [name for name, deg in in_degree.items() if deg > 0]
        raise CircularDependencyError(f"Circular dependency detected involving plugins: {', '.join(cyclic_plugins)}")

    return [entry_by_key[k] for k in sorted_keys]


class PluginLoader:
    """
    High-level orchestrator for discovering, verifying, and loading plugins.
    """

    def __init__(self, manager: Optional[PluginManager] = None):
        self.manager = manager or get_plugin_manager()
        self._loaded_manifests: Dict[str, PluginManifest] = {}

    def discover_plugins(self, plugins_dir: str) -> List[Tuple[PluginManifest, str]]:
        """Scan a directory for valid plugin subdirectories containing plugin.yaml, supporting nested categories."""
        if not os.path.isdir(plugins_dir):
            return []

        quarantine = SupplyChainQuarantine()
        discovered = []
        for root, dirs, files in os.walk(plugins_dir):
            if "plugin.yaml" in files:
                manifest_file = os.path.join(root, "plugin.yaml")
                try:
                    with open(manifest_file, "r", encoding="utf-8") as mf:
                        raw_meta = yaml.safe_load(mf) or {}
                    manifest = PluginManifest(**raw_meta)
                    if not manifest.enabled:
                        logger.info(f"Skipping disabled plugin: {manifest.name}")
                        continue

                    release_date = raw_meta.get("release_date") or (
                        manifest.config.get("release_date") if isinstance(manifest.config, dict) else None
                    )
                    expected_sha256 = raw_meta.get("sha256") or (
                        manifest.config.get("sha256") if isinstance(manifest.config, dict) else None
                    )
                    pkg_bytes: Optional[bytes] = None
                    if expected_sha256 and manifest.entrypoint:
                        ep_rel = manifest.entrypoint.split(":", 1)[0].replace(".", os.sep) + ".py"
                        ep_candidate = os.path.join(root, ep_rel)
                        if not os.path.isfile(ep_candidate):
                            ep_candidate = os.path.join(
                                root, manifest.entrypoint.split(":", 1)[0].split(".")[-1] + ".py"
                            )
                        if os.path.isfile(ep_candidate):
                            with open(ep_candidate, "rb") as ef:
                                pkg_bytes = ef.read()

                    verdict = quarantine.evaluate_package(
                        manifest.name,
                        manifest.version,
                        release_date=release_date,
                        package_bytes=pkg_bytes,
                        expected_sha256=expected_sha256,
                    )
                    if not verdict.allowed:
                        logger.warning(
                            f"[Plugins.Loader] SupplyChainQuarantine blocked plugin '{manifest.name}' "
                            f"({verdict.status}): {verdict.reason}"
                        )
                        continue

                    discovered.append((manifest, root))
                except Exception as e:
                    logger.warning(f"Invalid plugin manifest in {root}: {e}")
        return discovered

    def load_plugins_from_directory(self, plugins_dir: str) -> List[PluginManifest]:
        """
        Discover, topologically sort, and initialize all enabled plugins in a directory.
        """
        discovered = self.discover_plugins(plugins_dir)
        if not discovered:
            return []

        sorted_plugins = topological_sort_plugins(discovered)
        loaded = []

        for manifest, plugin_path in sorted_plugins:
            try:
                raw_manifest = load_single_plugin(plugin_path, manager=self.manager)
                if raw_manifest:
                    self._loaded_manifests[manifest.name] = manifest
                    loaded.append(manifest)
                    logger.info(f"Successfully loaded plugin: {manifest.name} v{manifest.version}")
            except Exception as e:
                logger.error(f"Failed to initialize plugin '{manifest.name}': {e}", exc_info=True)

        return loaded

    def unload_plugin(self, plugin_name: str, plugin_dir: str) -> bool:
        """Tear down a plugin and its registered tools."""
        success = teardown_single_plugin(plugin_dir, manager=self.manager)
        if success and plugin_name in self._loaded_manifests:
            del self._loaded_manifests[plugin_name]
        return success

    @property
    def loaded_plugins(self) -> Dict[str, PluginManifest]:
        return dict(self._loaded_manifests)
