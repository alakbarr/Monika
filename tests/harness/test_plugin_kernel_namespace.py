"""
Unit tests for plugin_kernel namespace re-export bridge.
"""


def test_plugin_kernel_exports():
    import monika.application.plugins as pk
    import monika.application.plugins.engine as pe

    assert hasattr(pe, "TradingPlugin")
    assert hasattr(pe, "PluginMetadata")
    assert hasattr(pe, "PluginCategory")
    assert hasattr(pe, "PluginOrigin")
    assert hasattr(pe, "PluginState")
    assert hasattr(pe, "PluginEngine")
    assert hasattr(pk, "get_plugin_engine")


def test_plugin_kernel_instantiation():
    from monika.application.plugins.engine import PluginMetadata, PluginCategory, PluginOrigin, PluginState

    meta = PluginMetadata(
        id="test_kernel_plugin",
        name="Test Kernel Plugin",
        category=PluginCategory.MIDDLEWARE,
        origin=PluginOrigin.BUILTIN,
    )
    assert meta.id == "test_kernel_plugin"
    assert PluginState.ACTIVE.value == "ACTIVE"
