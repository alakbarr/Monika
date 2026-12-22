"""Wave 16G tests closing exact residual gaps in mt5_rpc_bridge, tradingview_news, telegram bot, media, and outbound."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.core.models import store as store_mod
from monika.infrastructure.brokers import mt5_rpc_bridge as rpc_mod
from monika.infrastructure.data_ingestion.scrapers.news import tradingview_news as tv_mod
from monika.interfaces.telegram import bot as bot_mod
from monika.interfaces.telegram.controllers import media as media_mod
from monika.interfaces.telegram.controllers import outbound as out_mod


def test_mt5_rpc_bridge_client_close_oserror_on_recv_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers mt5_rpc_bridge.py: 391-392 (sock.close() OSError ignored on RPC error reset)
    class _BadSock:
        def close(self) -> None:
            raise OSError("already closed")

    cli = rpc_mod.MT5AuthenticatedRpcClient.__new__(rpc_mod.MT5AuthenticatedRpcClient)
    cli._lock = __import__("threading").Lock()
    cli._sock = _BadSock()
    cli._ensure_connected = lambda: None
    monkeypatch.setattr(rpc_mod, "_send_frame", lambda *_a, **_k: None)
    monkeypatch.setattr(rpc_mod, "_recv_frame", lambda *_a, **_k: (_ for _ in ()).throw(ConnectionError("reset")))

    with pytest.raises(ConnectionError, match="reset"):
        cli.call("account_info")
    assert cli._sock is None


def test_tradingview_news_parse_lxml_errors_return_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers tradingview_news.py: 41-42 (_parse_tv_browser_html lxml error), 96-97 (_extract_tv_article_paragraphs error)
    monkeypatch.setattr(
        tv_mod.lxml_html,
        "fromstring",
        lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad html")),
    )
    assert tv_mod._parse_tv_browser_html("<html>broken", 5) == []
    assert tv_mod._extract_tv_article_paragraphs("<p>broken</p>") == ""


@pytest.mark.asyncio
async def test_telegram_bot_catalog_reload_and_unsubscribe_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers bot.py: 132->137 (non-dict settings), 141->138 (agent without update_settings/settings),
    # 175-176 (unsubscribe raises RuntimeError)
    monkeypatch.setattr(bot_mod, "load_settings", lambda: {"a": 1})
    monkeypatch.setattr(bot_mod.lifecycle, "cleanup_runtime", AsyncMock())
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(
            lambda _c: SimpleNamespace(unsubscribe=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("unsub fail")))
        ),
    )

    bot = bot_mod.TelegramBot.__new__(bot_mod.TelegramBot)
    bot.settings = "non-dict"
    bot._chat_agents = {"1": object()}
    bot._is_running = True
    bot._on_catalog_reloaded(SimpleNamespace())
    await bot.stop()
    assert bot._is_running is False


@pytest.mark.asyncio
async def test_telegram_media_principal_id_error_and_sync_mark_presented(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers media.py: 89-90 (resolve_owner_principal_id raises), 298 (sync mark_pending_presented)
    from monika.core.security import owner_principal as op_mod

    monkeypatch.setattr(
        op_mod,
        "resolve_owner_principal_id",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("pid fail")),
    )
    from monika.interfaces.telegram import chat_agent as ca_mod

    monkeypatch.setattr(ca_mod, "ChatAgent", lambda *_a, **_k: SimpleNamespace(last_active=None))
    bot = SimpleNamespace(
        settings={},
        _chat_agents={},
        _monitor_pending_expiry=AsyncMock(),
    )
    ag = media_mod.MediaController.get_isolated_chat_agent(bot, user_id=123, session_scope="dm-123", is_admin_user=True)
    assert ag is not None

    marked: list[str] = []
    pending = SimpleNamespace(action_id="a1", description="desc", presented_at=None)
    agent = SimpleNamespace(mark_pending_presented=lambda aid: marked.append(aid))
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock(return_value=SimpleNamespace(message_id=9))))
    monkeypatch.setattr(media_mod.CommandRouter, "build_confirm_keyboard", staticmethod(lambda _aid: None))
    await media_mod.MediaController.send_pending_confirmation(bot, update, pending, agent)
    assert marked == ["a1"]

    async_mark = AsyncMock()
    await media_mod.MediaController.send_pending_confirmation(
        bot, update, pending, SimpleNamespace(mark_pending_presented=async_mark)
    )
    assert async_mark.await_count == 1


@pytest.mark.asyncio
async def test_telegram_outbound_plain_chunk_split_and_fallback_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers outbound.py: 304 (plain text > 4096 split), 369-370 (direct plain-text fallback raises)
    from telegram.constants import ParseMode

    bot = SimpleNamespace(
        _is_running=True,
        _chunk_text=lambda txt, **_k: [txt],
        _app=SimpleNamespace(
            bot=SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError("can't parse entities")))
        ),
    )
    ctrl = out_mod.OutboundDeliveryController(bot)
    ctrl.save_to_offline_buffer_async = AsyncMock()
    await ctrl.send_notification("x" * 4200, chat_id=1, parse_mode=ParseMode.HTML, is_critical=False)
    await ctrl.send_notification("x" * 4200, chat_id=1, parse_mode=None, is_critical=False)
    assert bot._app.bot.send_message.await_count >= 2
