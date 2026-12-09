"""Phase 2D verification tests: Telegram /cron -> UnifiedCronEngine, CLI/RBAC /api/v1/ parity, and Telegram pending expiry."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fastapi.testclient import TestClient

from monika.application.agent.chat.pending_actions import PendingAction
from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app
from monika.interfaces.telegram.bot import TelegramBot
from monika.interfaces.telegram.chat_agent import ChatAgent
from monika.interfaces.telegram.bot import TelegramBot as TelegramAdminCommandsMixin
from monika.interfaces.telegram.bot import TelegramBot as TelegramMediaHandlerMixin


class _FakeCronAdmin(TelegramAdminCommandsMixin):
    def _is_authorized(self, _update: Any) -> bool:
        return True

    def _is_admin(self, _update: Any) -> bool:
        return True

    def _chunk_text(self, text: str) -> List[str]:
        return [text]


class _FakeMediaBot(TelegramMediaHandlerMixin):
    def __init__(self) -> None:
        self.settings: Dict[str, Any] = {}
        self._chat_agents: Dict[Any, Any] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.monitored: List[tuple[Any, str, Any, float]] = []

    def _is_authorized(self, _update: Any) -> bool:
        return True

    def _is_admin(self, _update: Any) -> bool:
        return True

    def _chunk_text(self, text: str) -> List[str]:
        return [text]

    async def _monitor_pending_expiry(self, msg: Any, action_id: str, agent: Any, timeout: float = 90.0) -> None:
        self.monitored.append((msg, action_id, agent, timeout))

    async def _reject_unauthorized(self, _update: Any) -> None:
        return None


@pytest.mark.asyncio
async def test_telegram_cmd_cron_registers_and_removes_live_unified_cron_engine(tmp_path: Path) -> None:
    engine_stub = MagicMock()
    engine_stub.register_job = MagicMock()
    engine_stub.unregister_job = MagicMock(return_value=True)
    engine_stub.list_jobs = MagicMock(return_value=[])

    from monika.application.analysis.tools.domain.cron_tool import CronRegistry

    isolated_registry = CronRegistry(str(tmp_path / "cron_schedules.json"))
    replies: List[str] = []
    msg = SimpleNamespace(
        chat=SimpleNamespace(send_action=AsyncMock()),
        reply_text=AsyncMock(side_effect=lambda text, **_kw: replies.append(text)),
    )
    update = SimpleNamespace(message=msg)
    handler = _FakeCronAdmin()

    with (
        patch.object(CronRegistry, "add_job", side_effect=isolated_registry.add_job),
        patch.object(CronRegistry, "remove_job", side_effect=isolated_registry.remove_job),
        patch.object(CronRegistry, "list_jobs", side_effect=isolated_registry.list_jobs),
        patch("monika.application.scheduler.unified_cron_engine.get_unified_cron_engine", return_value=engine_stub),
    ):
        await handler._cmd_cron(
            update,
            SimpleNamespace(args=["add", "cot_scan", "*/30", "*", "*", "*", "*", "Jalankan", "audit", "COT"]),
        )
        engine_stub.register_job.assert_called_once()
        reg_kwargs = engine_stub.register_job.call_args.kwargs
        assert reg_kwargs["job_id"] == "cot_scan"
        assert reg_kwargs["schedule_expression"] == "*/30 * * * *"
        assert reg_kwargs["prompt"] == "Jalankan audit COT"

        await handler._cmd_cron(update, SimpleNamespace(args=["remove", "cot_scan"]))
        engine_stub.unregister_job.assert_called_once_with("cot_scan")


def test_rbac_and_cli_tui_use_v1_api_paths() -> None:
    app = assemble_unified_dashboard_app()
    openapi_paths = app.openapi().get("paths", {})
    client = TestClient(app)
    for required_v1 in (
        "POST:/api/v1/actions/trigger-cycle",
        "POST:/api/v1/actions/approve-trade/{trade_id}",
        "POST:/api/v1/actions/close-position",
        "POST:/api/v1/actions/override-risk",
        "PUT:/api/v1/config/settings",
        "POST:/api/v1/kill",
        "POST:/api/v1/actions/emergency-kill",
        "POST:/api/v1/actions/pause",
        "POST:/api/v1/actions/resume",
        "POST:/api/v1/actions/unsuspend",
        "POST:/api/v1/actions/shutdown",
    ):
        method, path = required_v1.split(":", 1)
        assert path in openapi_paths
        assert method.lower() in openapi_paths[path]
        req_path = path.replace("{trade_id}", "1")
        assert client.request(method, req_path, json={}).status_code == 401

    # CLI & TUI API consumers must target /api/v1/ endpoints, not unversioned /api/ 404 paths
    files_to_check = [
        Path("src/monika/interfaces/cli/commands/config_ctrl.py"),
        Path("src/monika/interfaces/cli/commands/daemon_ctrl.py"),
        Path("src/monika/interfaces/cli/commands/inspect_ctrl.py"),
        Path("src/monika/interfaces/cli/context.py"),
        Path("src/monika/interfaces/cli/tui_app/controllers/data_sync.py"),
        Path("src/monika/interfaces/cli/tui_app/controllers/plugins_benchmark.py"),
    ]
    unversioned_tokens = (
        "/api/overview",
        "/api/positions",
        "/api/activity",
        "/api/paper-trading",
        "/api/signals/mt5",
        "/api/risk/scorecard",
        "/api/market/yields",
        "/api/market/fear-greed",
        "/api/calendar/events",
        "/api/benchmark/leaderboard",
        "/api/config/settings",
        "/api/actions/",
        "/api/sessions",
    )
    for fp in files_to_check:
        text = fp.read_text(encoding="utf-8")
        for tok in unversioned_tokens:
            assert tok not in text, f"{fp} still calls unversioned {tok}"


@pytest.mark.asyncio
async def test_telegram_monitor_pending_expiry_handles_none_agent_and_public_expiry() -> None:
    bot = TelegramBot({"telegram": {"bot_token": "mock_token"}})
    voice_msg = SimpleNamespace(edit_text=AsyncMock())
    # Must not raise AttributeError when voice_handler passes agent=None
    await bot._monitor_pending_expiry(voice_msg, "voice-req-1", None, timeout=0.01)
    voice_msg.edit_text.assert_awaited_once()
    assert voice_msg.edit_text.call_args.kwargs.get("reply_markup") is None

    agent = ChatAgent({"telegram": {"bot_token": "mock_token"}}, user_id=42, is_admin=True)
    action = PendingAction(
        action_id="act-expire-1",
        action_type="place_order",
        params={"symbol": "XAUUSD", "volume": 0.01},
        description="Buy 0.01 XAUUSD",
    )
    agent._pending_actions[action.action_id] = action
    setattr(agent, "_delete_persisted_pending_action", AsyncMock())

    action_msg = SimpleNamespace(edit_text=AsyncMock())
    await bot._monitor_pending_expiry(action_msg, action.action_id, agent, timeout=0.01)
    action_msg.edit_text.assert_awaited_once()
    assert not agent.has_pending_action_in_memory(action.action_id)
    agent._delete_persisted_pending_action.assert_awaited_once_with(action.action_id)


@pytest.mark.asyncio
async def test_telegram_pdf_handler_attaches_pending_expiry_monitor() -> None:
    fake_bot = _FakeMediaBot()
    pdf_bytes = b"%PDF-1.4\n%%EOF\n"
    doc_file = SimpleNamespace(download_to_memory=AsyncMock(side_effect=lambda buf: buf.write(pdf_bytes)))
    reply_msg = SimpleNamespace(edit_text=AsyncMock())
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=77),
        effective_chat=SimpleNamespace(id=77),
        message=SimpleNamespace(
            document=SimpleNamespace(
                file_name="report.pdf",
                mime_type="application/pdf",
                file_size=len(pdf_bytes),
                get_file=AsyncMock(return_value=doc_file),
            ),
            caption="Analyze this report",
            message_thread_id=None,
            chat=SimpleNamespace(send_action=AsyncMock()),
            reply_text=AsyncMock(return_value=reply_msg),
        ),
    )
    pending_action = PendingAction(
        action_id="pdf-act-1",
        action_type="close_position",
        params={"ticket": 123},
        description="Close ticket 123",
    )
    fake_agent = MagicMock()
    fake_agent.handle = AsyncMock(return_value=("Summary done", pending_action))
    fake_agent.pop_pending_charts = MagicMock(return_value=[])
    fake_agent.pop_pending_files = MagicMock(return_value=[])
    fake_bot._chat_agents["77"] = fake_agent

    fake_reader = SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "PDF content page 1")])
    with patch("pypdf.PdfReader", return_value=fake_reader):
        await fake_bot._handle_document(update, SimpleNamespace())
        await asyncio.sleep(0)

    assert len(fake_bot.monitored) == 1
    assert fake_bot.monitored[0][1] == "pdf-act-1"
    assert fake_bot.monitored[0][2] is fake_agent
