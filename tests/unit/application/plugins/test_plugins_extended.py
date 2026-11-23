"""
Unit tests for canonical PluginEngine, TradingPlugin, waterfall hooks, and PluginManifest.
"""

import pytest
from monika.application.plugins.engine.contract import (
    PluginCategory,
    PluginMetadata,
    PluginOrigin,
    TradingPlugin,
)
from monika.application.plugins.engine.engine import PluginEngine
from monika.application.plugins.manifest import PluginManifest, load_manifest_file


class _SampleQuantPlugin(TradingPlugin):
    metadata = PluginMetadata(
        id="sample_quant_plugin",
        name="Sample Quant Plugin",
        version="2.1.0",
        category=PluginCategory.MIDDLEWARE,
        origin=PluginOrigin.BUILTIN,
        description="Institutional quant calculation plugin",
    )


@pytest.mark.asyncio
async def test_plugin_engine_hooks_and_waterfall():
    engine = PluginEngine()
    engine.hook_manager.clear()
    seen = []

    def _on_startup():
        seen.append("startup")

    def _veto_hook(payload, **_kwargs):
        if payload.get("block"):
            return (False, "vetoed")
        return payload

    disposer = engine.register_hook("on_startup", _on_startup)
    engine.register_hook("pre_order", _veto_hook)

    await engine.emit_hook("on_startup")
    assert seen == ["startup"]

    ok_allow, out_allow = await engine.emit_waterfall("pre_order", {"symbol": "EURUSD", "block": False})
    assert ok_allow is True
    assert out_allow["symbol"] == "EURUSD"

    ok_veto, out_veto = await engine.emit_waterfall("pre_order", {"symbol": "EURUSD", "block": True})
    assert ok_veto is False
    assert "vetoed" in str(out_veto)

    disposer()


def test_plugin_manifest_loading(tmp_path):
    pdir = tmp_path / "sample_p"
    pdir.mkdir()
    mpath = pdir / "plugin.yaml"
    mpath.write_text("name: sample_p\nversion: 1.0.0\nenabled: true\n", encoding="utf-8")
    manifest = load_manifest_file(str(mpath))
    assert isinstance(manifest, PluginManifest)
    assert manifest.name == "sample_p"
    assert manifest.enabled is True
