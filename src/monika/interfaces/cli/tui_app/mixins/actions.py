# ==============================================================================
# File: interfaces/cli/tui_app/mixins/actions.py
# Description: Thin backward-compatible adapter delegating to TuiActionDispatcher
# ==============================================================================

from __future__ import annotations

from typing import Any

from monika.interfaces.cli.tui_app.base import _TuiMixinBase
from monika.interfaces.cli.tui_app.controllers.actions import TuiActionDispatcher


class ActionsMixin(_TuiMixinBase):
    """Backward-compatible adapter forwarding to TuiActionDispatcher."""

    async def _dispatch_steer(self, msg: str, mode: str = "steer") -> None:
        await TuiActionDispatcher(self).dispatch_steer(msg, mode=mode)

    async def action_pause(self, force_hotkey: bool = False) -> None:
        await TuiActionDispatcher(self).action_pause(force_hotkey=force_hotkey)

    def action_kill(self, force_hotkey: bool = False) -> None:
        TuiActionDispatcher(self).action_kill(force_hotkey=force_hotkey)

    async def _execute_kill(self) -> None:
        await TuiActionDispatcher(self).execute_kill()

    async def _send_inline_chat(self, prompt: str) -> None:
        await TuiActionDispatcher(self).send_inline_chat(prompt)

    async def on_input_submitted(self, event: Any) -> None:
        await TuiActionDispatcher(self).handle_input_submitted(event)
