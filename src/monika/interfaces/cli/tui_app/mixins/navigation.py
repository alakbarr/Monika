# ==============================================================================
# File: interfaces/cli/tui_app/mixins/navigation.py
# Description: Thin backward-compatible adapter delegating to TuiNavigationController
# ==============================================================================

from __future__ import annotations

from textual import events
from textual.widgets import TabbedContent

from monika.interfaces.cli.tui_app.base import _TuiMixinBase
from monika.interfaces.cli.tui_app.controllers.navigation import TuiNavigationController


class NavigationMixin(_TuiMixinBase):
    """Backward-compatible adapter forwarding to TuiNavigationController."""

    def _is_input_focused(self) -> bool:
        return TuiNavigationController(self).is_input_focused()

    def on_resize(self, event: events.Resize) -> None:
        TuiNavigationController(self).handle_resize(event)

    def action_switch_tab(self) -> None:
        TuiNavigationController(self).cycle_tab(1)

    def action_prev_tab(self) -> None:
        TuiNavigationController(self).cycle_tab(-1)

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        TuiNavigationController(self).handle_tab_activated(event)

    def set_theme(self, theme_name: str, persist: bool = True) -> bool:
        return TuiNavigationController(self).set_theme(theme_name, persist=persist)
