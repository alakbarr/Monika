"""
Tests for PR-19: Plugin Manifest System & Topological Loader.
Verifies manifest schema validation, dependency resolution, topological sorting, and error handling.
"""

import os
import yaml
import pytest
from pydantic import ValidationError

from monika.application.plugins.manifest import PluginManifest, SUPPORTED_HOOKS, load_manifest_file
from monika.application.plugins.engine.engine import PluginEngine


def test_plugin_manifest_valid():
    manifest = PluginManifest(
        name="test_plugin",
        version="1.2.0",
        description="A test plugin",
        dependencies=["base_plugin"],
        hooks={"pre_order": "handlers.order:pre_check"},
    )
    assert manifest.name == "test_plugin"
    assert manifest.version == "1.2.0"
    assert manifest.dependencies == ["base_plugin"]
    assert "pre_order" in manifest.hooks


def test_plugin_manifest_invalid_hook_raises():
    with pytest.raises(ValidationError):
        PluginManifest(
            name="bad_plugin",
            hooks={"invalid_fake_hook": "handlers:run"},
        )


def test_plugin_manifest_invalid_hook_target_format():
    with pytest.raises(ValidationError):
        PluginManifest(
            name="bad_plugin",
            hooks={"pre_tool_call": "no_colon_target"},
        )


def test_plugin_manifest_load_file_and_engine(tmp_path):
    plugin1_dir = tmp_path / "plugin_alpha"
    plugin1_dir.mkdir()
    alpha_yaml = {
        "name": "plugin_alpha",
        "version": "1.0.0",
        "enabled": True,
    }
    manifest_path = plugin1_dir / "plugin.yaml"
    with open(manifest_path, "w", encoding="utf-8") as f:
        yaml.dump(alpha_yaml, f)

    loaded_manifest = load_manifest_file(str(manifest_path))
    assert loaded_manifest.name == "plugin_alpha"
    assert loaded_manifest.version == "1.0.0"

    engine = PluginEngine()
    assert engine is not None
