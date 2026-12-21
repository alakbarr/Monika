# ==============================================================================
# File: tests/test_cycle0a_security_safety_regressions.py
# ==============================================================================
"""Cycle 0A regression tests for security, fail-closed financial safety, and SSRF proxy fidelity."""

from __future__ import annotations

import asyncio
import base64
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from monika.infrastructure.browser.ssrf_proxy import SSRFEnforcingProxy
from monika.interfaces.dashboard.api import app
from monika.interfaces.telegram.bot import TelegramBot as TelegramAdminCommandsMixin
from monika.interfaces.telegram.bot import TelegramBot as TelegramCallbackHandlerMixin
from monika.interfaces.telegram.handlers.trading_commands import TelegramTradingCommandsMixin
from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate


def test_setup_submit_requires_owner_auth() -> None:
    """POST /api/v1/setup/submit must reject unauthenticated/bad-key requests with 401 and allow valid owner key."""
    env = {
        "DASHBOARD_API_KEY": "sk-owner-0a",
    }
    with (
        patch.dict(os.environ, env, clear=False),
        patch("monika.core.config.env_file_manager.EnvFileManager.update_env_values"),
        patch("monika.core.config.atomic_writer.AtomicConfigWriter.update_in_place"),
        patch("monika.core.config.atomic_writer.AtomicConfigWriter.write"),
        patch("monika.core.config.profile_applicator.ProfileApplicator.apply_profile_to_settings"),
        patch("monika.infrastructure.database.db.init_db", new=AsyncMock()),
    ):
        client = TestClient(app)

        unauth_resp = client.post(
            "/api/v1/setup/submit",
            json={"mode": "paper"},
        )
        assert unauth_resp.status_code == 401

        bad_key_resp = client.post(
            "/api/v1/setup/submit",
            headers={"X-API-Key": "sk-wrong-0a"},
            json={"mode": "paper"},
        )
        assert bad_key_resp.status_code == 401

        owner_resp = client.post(
            "/api/v1/setup/submit",
            headers={"X-API-Key": "sk-owner-0a"},
            json={},
        )
        assert owner_resp.status_code not in (401, 403)


class _DummyAdminGuardBot(TelegramAdminCommandsMixin):
    def __init__(self, *, authorized: bool, admin: bool) -> None:
        self._authorized = authorized
        self._admin = admin
        self._reject_unauthorized = AsyncMock()
        self._reject_non_admin = AsyncMock()

    def _is_authorized(self, update: object) -> bool:
        return self._authorized

    def _is_admin(self, update: object) -> bool:
        return self._admin


def _make_tg_update() -> tuple[MagicMock, MagicMock]:
    update = MagicMock()
    update.message = MagicMock()
    update.message.reply_text = AsyncMock()
    update.message.chat = MagicMock()
    update.message.chat.send_action = AsyncMock()
    ctx = MagicMock()
    ctx.args = []
    return update, ctx


@pytest.mark.asyncio
async def test_telegram_admin_commands_enforce_authorized_then_admin() -> None:
    """_cmd_backup, _cmd_rollback, _cmd_cron, and _cmd_model must reject non-admins."""
    for method_name in ("_cmd_backup", "_cmd_rollback", "_cmd_cron", "_cmd_model"):
        unauth_bot = _DummyAdminGuardBot(authorized=False, admin=False)
        update, ctx = _make_tg_update()
        await getattr(unauth_bot, method_name)(update, ctx)
        assert unauth_bot._reject_unauthorized.await_count == 1
        assert unauth_bot._reject_non_admin.await_count == 0
        assert update.message.reply_text.await_count == 0

        non_admin_bot = _DummyAdminGuardBot(authorized=True, admin=False)
        update2, ctx2 = _make_tg_update()
        await getattr(non_admin_bot, method_name)(update2, ctx2)
        assert non_admin_bot._reject_non_admin.await_count == 1
        assert non_admin_bot._reject_unauthorized.await_count == 0
        assert update2.message.reply_text.await_count == 0


def test_voice_safety_gate_fails_closed_without_explicit_strict() -> None:
    """VoiceSafetyGate must reject BUY/SELL missing lot volume by default (never fallback to 0.01)."""
    proposal = VoiceSafetyGate.extract_trade_intent("buy XAUUSD")
    assert proposal.is_trade_command is True
    assert proposal.lots is None
    assert proposal.error is not None


class _DummyCallbackBot(TelegramCallbackHandlerMixin):
    def __init__(self) -> None:
        self.execution_service = MagicMock()
        self.execution_service.execute_analysis = AsyncMock()
        self.settings = {}
        self._chat_agents = {}

    def _is_authorized(self, update: object) -> bool:
        return True

    def _is_admin(self, update: object) -> bool:
        return True


@pytest.mark.asyncio
async def test_callback_approval_fails_closed_when_lots_missing_or_zero() -> None:
    """ApprovalHub callback execution must reject lots <= 0 / NaN instead of silently trading 0.01."""
    bot = _DummyCallbackBot()
    query = MagicMock()
    query.data = "approve:act-001"
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()

    update = MagicMock()
    update.callback_query = query
    update.effective_user = SimpleNamespace(id=123)
    ctx = MagicMock()

    for bad_details in ({"lots": 0}, {}, {"lots": -0.5}, {"lots": float("nan")}):
        fake_req = SimpleNamespace(
            request_type="trade_proposal",
            symbol="XAUUSD",
            action_type="buy",
            details=bad_details,
        )
        fake_hub = MagicMock()
        fake_hub.get_request.return_value = fake_req
        fake_hub.approve = AsyncMock(return_value=(True, "ok"))
        fake_sess_ctx = MagicMock()
        fake_sess_ctx.__aenter__ = AsyncMock(return_value=AsyncMock())
        fake_sess_ctx.__aexit__ = AsyncMock(return_value=None)

        with (
            patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance", return_value=fake_hub),
            patch("monika.infrastructure.database.db.get_session", return_value=fake_sess_ctx),
        ):
            await bot._handle_callback(update, ctx)

        bot.execution_service.execute_analysis.assert_not_awaited()
        last_msg = query.edit_message_text.call_args[0][0]
        assert "lot" in last_msg.lower()


class _DummyTradingBot(TelegramTradingCommandsMixin):
    def __init__(self) -> None:
        self.cycle_scheduler = None
        self.execution_service = None
        self._background_tasks = set()

    def _is_authorized(self, update: object) -> bool:
        return True

    def _is_admin(self, update: object) -> bool:
        return True


@pytest.mark.asyncio
async def test_cmd_close_floors_percentage_volume_and_rejects_below_min() -> None:
    """Partial close % must floor down to volume_step (never round up) and fail closed below volume_min."""
    bot = _DummyTradingBot()
    update, ctx = _make_tg_update()
    ctx.args = ["1234", "50%"]

    pos = SimpleNamespace(volume=0.03, symbol="XAUUSD", mt5_ticket=1234, id=1234)
    exec_res = MagicMock()
    exec_res.scalar_one_or_none.return_value = pos
    session = AsyncMock()
    session.execute = AsyncMock(return_value=exec_res)
    session_ctx = MagicMock()
    session_ctx.__aenter__ = AsyncMock(return_value=session)
    session_ctx.__aexit__ = AsyncMock(return_value=None)

    symbol_info = SimpleNamespace(volume_step=0.01, volume_min=0.01, volume_max=100.0)
    fake_mt5 = SimpleNamespace(symbol_info=MagicMock(return_value=symbol_info))

    with (
        patch("monika.infrastructure.database.db.get_session", return_value=session_ctx),
        patch("monika.infrastructure.brokers.mt5_compat.get_mt5_module", return_value=fake_mt5),
        patch(
            "monika.interfaces.telegram.command_router.CommandRouter.build_close_keyboard", return_value="KB"
        ) as kb_spy,
    ):
        await bot._cmd_close(update, ctx)

    # 0.03 * 0.5 = 0.015 -> floored to step 0.01 MUST be 0.01, NOT rounded up to 0.02
    assert kb_spy.call_count == 1
    assert kb_spy.call_args.args == (1234,)
    assert kb_spy.call_args.kwargs == {"volume": 0.01}
    assert update.message.reply_text.await_count == 1
    assert "0.01" in str(update.message.reply_text.await_args.args[0])

    # Below volume_min case: 0.01 * 50% = 0.005 < 0.01 -> must reject fail-closed
    pos.volume = 0.01
    update2, ctx2 = _make_tg_update()
    ctx2.args = ["1234", "50%"]
    with (
        patch("monika.infrastructure.database.db.get_session", return_value=session_ctx),
        patch("monika.infrastructure.brokers.mt5_compat.get_mt5_module", return_value=fake_mt5),
        patch("monika.interfaces.telegram.command_router.CommandRouter.build_close_keyboard") as kb_spy2,
    ):
        await bot._cmd_close(update2, ctx2)

    assert kb_spy2.call_count == 0
    assert update2.message.reply_text.await_count == 1
    reject_msg = str(update2.message.reply_text.await_args.args[0]).lower()
    assert "minimum" in reject_msg or "lot" in reject_msg


@pytest.mark.asyncio
async def test_cmd_orders_uses_to_thread_and_cmd_run_tracks_task() -> None:
    """_cmd_orders must offload blocking _get_orders via asyncio.to_thread and _cmd_run must track background tasks."""
    bot = _DummyTradingBot()
    update, ctx = _make_tg_update()

    to_thread_calls: list[object] = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(func, *args, **kwargs):
        to_thread_calls.append(func)
        return await real_to_thread(func, *args, **kwargs)

    import sys

    mock_get_orders = MagicMock(return_value=[])
    with pytest.MonkeyPatch.context() as mp:
        if "MetaTrader5" not in sys.modules:
            from types import ModuleType

            fake_mt5 = ModuleType("MetaTrader5")
            setattr(fake_mt5, "orders_get", mock_get_orders)
            mp.setitem(sys.modules, "MetaTrader5", fake_mt5)
        with (
            patch("MetaTrader5.orders_get", mock_get_orders),
            patch("asyncio.to_thread", side_effect=spy_to_thread),
        ):
            await bot._cmd_orders(update, ctx)

    assert any(getattr(fn, "__name__", "") == "get_broker_pending_orders" for fn in to_thread_calls)
    assert mock_get_orders.call_count == 1

    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_cycle(_update):
        started.set()
        await release.wait()

    bot.cycle_scheduler = MagicMock()
    update_run, ctx_run = _make_tg_update()
    with patch(
        "monika.interfaces.telegram.controllers.trading_overrides.run_cycle_and_notify",
        new=lambda _bot, upd: fake_cycle(upd),
    ):
        await bot._cmd_run(update_run, ctx_run)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert len(bot._background_tasks) == 1
        tracked = next(iter(bot._background_tasks))
        release.set()
        await tracked
        await asyncio.sleep(0)
        assert len(bot._background_tasks) == 0


@pytest.mark.asyncio
async def test_ssrf_proxy_forwards_http_headers_and_body() -> None:
    """Non-CONNECT HTTP requests through SSRFEnforcingProxy must preserve headers and JSON body."""
    received_raw = bytearray()
    got_request = asyncio.Event()

    async def origin_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.0)
            received_raw.extend(head)
            body = await asyncio.wait_for(reader.readexactly(17), timeout=2.0)
            received_raw.extend(body)
            got_request.set()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
        finally:
            writer.close()

    origin_server = await asyncio.start_server(origin_handler, "127.0.0.1", 0)
    origin_port = origin_server.sockets[0].getsockname()[1]

    proxy = SSRFEnforcingProxy(allowed_ports={origin_port, 80, 443})
    with patch(
        "monika.infrastructure.browser.ssrf_proxy.resolve_and_validate_host",
        new=AsyncMock(return_value=("127.0.0.1", origin_port)),
    ):
        proxy_port = await proxy.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
        proxy_creds = base64.b64encode(f"{proxy.username}:{proxy.password}".encode("utf-8")).decode("ascii")
        payload = b'{"hello":"world"}'
        raw_req = (
            f"POST http://public.example.test:{origin_port}/v1/items?a=1 HTTP/1.1\r\n"
            f"Host: public.example.test:{origin_port}\r\n"
            f"Authorization: Bearer tok-xyz\r\n"
            f"Content-Type: application/json\r\n"
            f"Proxy-Authorization: Basic {proxy_creds}\r\n"
            f"Content-Length: {len(payload)}\r\n"
            f"Connection: keep-alive\r\n\r\n"
        ).encode("latin1") + payload
        writer.write(raw_req)
        await writer.drain()

        resp = await asyncio.wait_for(reader.read(), timeout=3.0)
        writer.close()
        await proxy.stop()

    origin_server.close()
    await origin_server.wait_closed()

    assert got_request.is_set()
    captured = received_raw.decode("latin1")
    assert "POST /v1/items?a=1 HTTP/1.1" in captured
    assert "Authorization: Bearer tok-xyz" in captured
    assert "Content-Type: application/json" in captured
    assert '{"hello":"world"}' in captured
    assert "Proxy-Authorization" not in captured
    assert resp.endswith(b"ok")
