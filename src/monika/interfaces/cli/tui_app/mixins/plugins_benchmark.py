# ==============================================================================
# File: interfaces/cli/tui_app/mixins/plugins_benchmark.py
# Description: Thin backward-compatible adapter delegating to TuiPluginsBenchmarkController
# ==============================================================================

from __future__ import annotations

from monika.interfaces.cli.tui_app.base import _TuiMixinBase
from monika.interfaces.cli.tui_app.controllers.plugins_benchmark import TuiPluginsBenchmarkController


class PluginsBenchmarkMixin(_TuiMixinBase):
    """Backward-compatible adapter forwarding to TuiPluginsBenchmarkController."""

    async def refresh_benchmark_table(self) -> None:
        await TuiPluginsBenchmarkController(self).refresh_benchmark_table()

    async def refresh_plugins_table(self, force: bool = False) -> None:
        await TuiPluginsBenchmarkController(self).refresh_plugins_table(force=force)

    async def action_toggle_plugin(self) -> None:
        await TuiPluginsBenchmarkController(self).action_toggle_plugin()

    def action_install_plugin(self) -> None:
        TuiPluginsBenchmarkController(self).action_install_plugin()
