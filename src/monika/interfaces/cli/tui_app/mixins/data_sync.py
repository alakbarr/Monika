# ==============================================================================
# File: interfaces/cli/tui_app/mixins/data_sync.py
# Description: Thin backward-compatible adapter delegating to TuiDataSyncController
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict

from monika.interfaces.cli.tui_app.base import _TuiMixinBase
from monika.interfaces.cli.tui_app.controllers.data_sync import TuiDataSyncController


class DataSyncMixin(_TuiMixinBase):
    """Backward-compatible adapter forwarding to TuiDataSyncController."""

    def _scheduled_refresh(self) -> None:
        TuiDataSyncController(self).schedule_refresh()

    async def refresh_data(self) -> None:
        await TuiDataSyncController(self).refresh_data()

    async def _fetch_overview_data(self) -> Dict[str, Any]:
        return await TuiDataSyncController(self).fetch_overview_data()

    async def _fetch_data_from_db(self) -> Dict[str, Any]:
        return await TuiDataSyncController(self).fetch_data_from_db()

    def _update_ui_state(self, data: Dict[str, Any]) -> None:
        TuiDataSyncController(self).update_ui_state(data)

    def _refresh_status_bar(self) -> None:
        TuiDataSyncController(self).refresh_status_bar()
