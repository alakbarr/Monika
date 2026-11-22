# ==============================================================================
# File: interfaces/cli/tui_app/mixins/websocket.py
# Description: Thin backward-compatible adapter delegating to TuiWsClient
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict

from monika.interfaces.cli.tui_app.base import _TuiMixinBase
from monika.interfaces.cli.tui_app.controllers.ws_client import TuiWsClient


class WebSocketMixin(_TuiMixinBase):
    """Backward-compatible adapter forwarding to TuiWsClient."""

    async def _websocket_worker(self) -> None:
        await TuiWsClient(self).run()

    async def _handle_ws_event(self, event: Dict[str, Any]) -> None:
        await TuiWsClient(self).handle_event(event)
