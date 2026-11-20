# ==============================================================================
# File: plugins/manager/manager.py
# ==============================================================================

"""
Backward compatibility bridge for PluginManager.
All functionality has moved to `monika.application.plugins.engine.hooks`.
"""

from monika.application.plugins.engine.hooks import (
    BasePlugin,
    HookDispatcher,
    PluginHook,
    PluginManager,
    _filter_kwargs_for_handler,
    get_hook_dispatcher,
    get_plugin_manager,
)

__all__ = [
    "BasePlugin",
    "HookDispatcher",
    "PluginHook",
    "PluginManager",
    "_filter_kwargs_for_handler",
    "get_hook_dispatcher",
    "get_plugin_manager",
]
