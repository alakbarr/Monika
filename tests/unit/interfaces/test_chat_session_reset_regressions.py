"""Regression tests for Telegram, CLI REPL, and Textual TUI session isolation & reset commands."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from rich.console import Console

from monika.interfaces.cli.chat import session as cli_session_mod
from monika.interfaces.cli.chat import session_artifacts, session_local
from monika.interfaces.cli.chat.completer import ChatCommandCompleter
from monika.interfaces.cli.chat.renderer import ChatRenderer
from monika.interfaces.telegram.command_router import COMMAND_REGISTRY
from monika.interfaces.telegram.controllers import admin_ops, media, media_vision, trading_control
from monika.interfaces.telegram.controllers.common import (
    lookup_cached_chat_agent,
    resolve_telegram_chat_scope,
)
from monika.interfaces.telegram.voice_handler import VoiceHandler


def _make_tg_update(*, user_id: int = 12345, chat_id: int = 12345, thread_id: int | None = None, text: str = "hi"):
    msg = SimpleNamespace(
        text=text,
        message_thread_id=thread_id,
        chat=SimpleNamespace(send_action=AsyncMock()),
        reply_text=AsyncMock(return_value=SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock())),
        reply_document=AsyncMock(),
        voice=SimpleNamespace(file_id="v1", get_file=AsyncMock()),
        audio=None,
    )
    return SimpleNamespace(
        message=msg,
        effective_message=msg,
        effective_user=SimpleNamespace(id=user_id, username="owner", first_name="Owner"),
        effective_chat=SimpleNamespace(id=chat_id),
    )


def _make_tg_bot(*, is_admin: bool = True, topic_session: str | None = "tg_topic_100_9"):
    return SimpleNamespace(
        settings={"telegram": {"streaming": False}},
        execution_service=None,
        _is_authorized=lambda _u: True,
        _is_admin=lambda _u: is_admin,
        _reject_unauthorized=AsyncMock(),
        _chat_agents={},
        _chunk_text=lambda t, **_kw: [t],
        _background_tasks=set(),
        topic_manager=SimpleNamespace(
            get_session_for_topic=AsyncMock(return_value=topic_session),
            create_topic_session=AsyncMock(return_value=topic_session or "tg_topic_100_9"),
        ),
    )


@pytest.mark.asyncio
async def test_telegram_dm_and_topic_reset_undo_export_voice_doc_use_unified_scope() -> None:
    # 1. CommandRegistry exposes /reset, /new alias, and Telegram BotCommand menu description
    reset_spec = COMMAND_REGISTRY.get("reset")
    assert reset_spec is not None and "new" in reset_spec.aliases
    assert COMMAND_REGISTRY.get("new") is reset_spec
    assert any(cmd.command == "reset" for cmd in COMMAND_REGISTRY.build_bot_commands())

    # 2. DM scope uses dm:<uid>:<role>, evicts & resets active ChatAgent in bot._chat_agents
    bot = _make_tg_bot(is_admin=True)
    dm_upd = _make_tg_update(user_id=555, chat_id=555, thread_id=None)
    dm_agent = SimpleNamespace(reset=AsyncMock(return_value=4), is_admin=True, last_active=None)
    bot._chat_agents["dm:555:1"] = dm_agent

    await admin_ops.cmd_reset(bot, dm_upd, SimpleNamespace(args=[]))
    dm_agent.reset.assert_awaited_once_with("dm:555:1")
    assert "dm:555:1" not in bot._chat_agents
    assert "4" in dm_upd.message.reply_text.await_args.args[0]

    # 3. Topic scope uses tg_topic_<chat>_<thread>:<uid>:<role>, evicts & resets all matching users in topic
    topic_upd = _make_tg_update(user_id=555, chat_id=100, thread_id=9)
    topic_agent = SimpleNamespace(reset=AsyncMock(return_value=6))
    bot._chat_agents["tg_topic_100_9:555:1"] = topic_agent
    await admin_ops.cmd_reset(bot, topic_upd, SimpleNamespace(args=[]))
    topic_agent.reset.assert_awaited_once_with("tg_topic_100_9")
    assert "tg_topic_100_9:555:1" not in bot._chat_agents

    # 4. /undo and /export_chat pass canonical dm:... and tg_topic_... keys
    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.undo_user_chat",
            new_callable=AsyncMock,
            return_value=2,
        ) as mock_undo,
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.export_user_chat",
            new_callable=AsyncMock,
            return_value=[{"role": "user", "content": "hi"}],
        ) as mock_exp,
        patch(
            "monika.application.analysis.memory.sharegpt_exporter.ShareGptExporter.to_sharegpt_format",
            return_value=[{"conversations": []}],
        ),
    ):
        await admin_ops.cmd_undo(bot, dm_upd, SimpleNamespace(args=[]))
        mock_undo.assert_awaited_once_with("dm:555:1")
        await admin_ops.cmd_export_chat(bot, topic_upd, SimpleNamespace(args=[]))
        mock_exp.assert_awaited_once_with("tg_topic_100_9", 50)

    # 5. lookup_cached_chat_agent handles missing/non-dict _chat_agents and finds dm:uid:role & topic:uid:role
    assert (
        lookup_cached_chat_agent(
            SimpleNamespace(_chat_agents=None),
            topic_session=None,
            db_session_key="dm:1:0",
            user_id=1,
            is_admin_user=False,
        )
        is None
    )
    bot._chat_agents = {
        "dm:555:1": SimpleNamespace(
            interrupt=MagicMock(return_value=True), resume_proposals=MagicMock(return_value="ok")
        ),
        "tg_topic_100_9:555:1": SimpleNamespace(
            interrupt=MagicMock(return_value=True), resume_proposals=MagicMock(return_value="topic_ok")
        ),
    }
    await trading_control.cmd_interrupt(bot, dm_upd, SimpleNamespace(args=[]))
    bot._chat_agents["dm:555:1"].interrupt.assert_called_once()
    await trading_control.cmd_resume_proposals(bot, topic_upd, SimpleNamespace(args=[]))
    bot._chat_agents["tg_topic_100_9:555:1"].resume_proposals.assert_called_once()

    # 6. Voice DM routes through MediaController.get_isolated_chat_agent (dm:555:1, session_id=None)
    bot._chat_agents = {}
    voice_agent = SimpleNamespace(handle=AsyncMock(return_value=("voice ok", None)))
    voice_file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b"ogg")))
    dm_upd.message.voice = SimpleNamespace(get_file=AsyncMock(return_value=voice_file))
    vh = VoiceHandler(bot=bot)
    vh._transcribe = AsyncMock(return_value="cek pasar")
    with patch.object(media.MediaController, "get_isolated_chat_agent", return_value=voice_agent) as mock_iso:
        await vh.handle_voice(dm_upd, MagicMock())
        mock_iso.assert_called_once_with(bot, user_id=555, session_scope=None, is_admin_user=True)
        assert voice_agent.handle.await_args.kwargs["session_id"] is None

    # 7. Document handler uses TopicManager / DM isolation (session_id=None for DM)
    doc_file = SimpleNamespace(download_to_memory=AsyncMock(side_effect=lambda b: b.write(b"txt")))
    doc_upd = _make_tg_update(user_id=555, chat_id=555, thread_id=None)
    doc_upd.message.document = SimpleNamespace(
        file_name="notes.txt", mime_type="text/plain", file_size=3, get_file=AsyncMock(return_value=doc_file)
    )
    doc_upd.message.caption = ""
    doc_agent = SimpleNamespace(handle=AsyncMock(return_value=("doc ok", None)))
    with patch.object(media.MediaController, "get_isolated_chat_agent", return_value=doc_agent) as mock_doc_iso:
        await media_vision.handle_document_message(bot, doc_upd, MagicMock(), media.MediaController)
        mock_doc_iso.assert_called_once_with(bot, user_id=555, session_scope=None, is_admin_user=True)
        assert doc_agent.handle.await_args.kwargs["session_id"] is None

    # 8. resolve_telegram_chat_scope handles missing effective_user/message cleanly + cmd_reset without dict _chat_agents
    ts, dkey, uid, cid, adm = await resolve_telegram_chat_scope(
        SimpleNamespace(), SimpleNamespace(effective_user=None, effective_chat=None, message=None)
    )
    assert (ts, dkey, uid, cid, adm) == (None, "dm:0:0", 0, 0, False)

    bot_no_dict = _make_tg_bot(is_admin=False)
    bot_no_dict._chat_agents = None
    with patch(
        "monika.interfaces.telegram.chat_agent.ChatAgent",
        return_value=SimpleNamespace(reset=AsyncMock(return_value=0)),
    ):
        await admin_ops.cmd_reset(bot_no_dict, dm_upd, SimpleNamespace(args=[]))


@pytest.mark.asyncio
async def test_cli_local_no_double_prefix_and_reset_syncs_ws_and_tui(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    from monika.core import paths as core_paths

    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(core_paths, "get_logs_dir", lambda: tmp_path / "logs")
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)

    # 1. session_local passes session.session_id verbatim without adding extra "cli:"
    captured_sids: list[str | None] = []

    class _LocalAgent:
        user_id = "cli:repl_user"

        async def handle(self, text: str, token_callback=None, session_id: str | None = None):
            captured_sids.append(session_id)
            return "ok", None

    sess = cli_session_mod.ChatReplSession(session_id="cli:repl_user")
    sess.renderer = ChatRenderer(console=Console(file=io.StringIO(), force_terminal=False, width=100))
    sess.local_agent = _LocalAgent()
    await session_local.execute_local_turn(sess, "halo", "auto", 0.0)
    assert captured_sids == ["cli:repl_user"]

    # 2. Completer includes /reset and /new
    completer = ChatCommandCompleter()
    completions = [c.text for c in completer.get_completions(Document("/"), CompleteEvent())]
    assert "/reset" in completions and "/new" in completions

    # 3. ChatReplSession._handle_reset_session over WebSocket (ignores heartbeat & non-reset frames, clears history & pending)
    ws_ok = SimpleNamespace(
        closed=False,
        send_json=AsyncMock(),
        receive_json=AsyncMock(
            side_effect=[
                "not-a-dict",
                {"type": "pong"},
                {"type": "delta", "text": "ignored"},
                {"type": "session_reset", "deleted_messages": 7},
            ]
        ),
    )
    sess.ws = ws_ok
    sess.history = [{"sender": "user", "text": "old"}]
    sess.pending_action_id = "act_1"
    sess.local_agent = SimpleNamespace(reset_state=MagicMock(), reset=AsyncMock(return_value=1))
    res = await sess.command_router.handle("/new")
    assert res.handled is True
    ws_ok.send_json.assert_awaited_once_with({"type": "reset_session"})
    assert sess.history == []
    assert sess.pending_action_id is None
    sess.local_agent.reset_state.assert_called_once()

    # WS reset with local_agent=None
    sess.local_agent = None
    sess.ws = SimpleNamespace(
        closed=False,
        send_json=AsyncMock(),
        receive_json=AsyncMock(return_value={"type": "session_reset", "deleted_messages": 0}),
    )
    await sess._handle_reset_session()
    sess.local_agent = SimpleNamespace(reset_state=MagicMock(), reset=AsyncMock(return_value=1))

    # Forbidden error stops without falling back to local reset
    ws_forbid = SimpleNamespace(
        closed=False,
        send_json=AsyncMock(),
        receive_json=AsyncMock(return_value={"type": "error", "message": "Forbidden: Operator required"}),
    )
    sess.ws = ws_forbid
    await sess._handle_reset_session()
    sess.local_agent.reset.assert_not_awaited()

    # Non-forbidden WS timeout falls back to local_agent.reset(session_id)
    ws_timeout = SimpleNamespace(
        closed=False,
        send_json=AsyncMock(),
        receive_json=AsyncMock(side_effect=TimeoutError("timed out")),
    )
    sess.ws = ws_timeout
    await sess._handle_reset_session()
    sess.local_agent.reset.assert_awaited_once_with("cli:repl_user")

    # Offline reset without local_agent creates temporary ChatAgent and catches errors gracefully
    sess.ws = None
    sess.local_agent = None
    fake_cli_agent = SimpleNamespace(reset=AsyncMock(return_value=2))
    with (
        patch("monika.interfaces.cli.chat.session.load_settings", return_value={}),
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=fake_cli_agent),
    ):
        await sess._handle_reset_session()
    fake_cli_agent.reset.assert_awaited_once_with("cli:repl_user")

    with patch("monika.interfaces.cli.chat.session.load_settings", side_effect=RuntimeError("boom")):
        await sess._handle_reset_session()

    # 4. reset_ws_chat_session empty error message branch
    ws_err_empty = SimpleNamespace(
        send_json=AsyncMock(),
        receive_json=AsyncMock(return_value={"type": "error"}),
    )
    ok, deleted, err = await session_artifacts.reset_ws_chat_session(ws_err_empty)
    assert (ok, deleted, err) == (False, 0, "WebSocket reset failed")

    # 5. Textual ChatScreen intercepts /reset and /new without forwarding to LLM
    from monika.interfaces.cli.tui_chat import ChatScreen

    screen = ChatScreen(api_url="http://127.0.0.1:8000", session_id="cli:tui_test")
    mock_log = MagicMock()
    mock_ws = SimpleNamespace(
        closed=False,
        send_json=AsyncMock(),
        receive_json=AsyncMock(return_value={"type": "session_reset", "deleted_messages": 3}),
    )
    screen._ws = mock_ws
    screen._local_agent = SimpleNamespace(reset_state=MagicMock(), reset=AsyncMock(return_value=1))
    screen._pending_action_id = "act_tui"
    evt = SimpleNamespace(value="/reset", input=SimpleNamespace(value="/reset"))
    with patch.object(screen, "query_one", return_value=mock_log):
        await screen.on_input_submitted(evt)
    mock_ws.send_json.assert_awaited_once_with({"type": "reset_session"})
    assert screen._pending_action_id is None
    screen._local_agent.reset_state.assert_called_once()

    screen._local_agent = None
    with patch.object(screen, "query_one", return_value=mock_log):
        await screen._handle_reset_session()
    screen._local_agent = SimpleNamespace(reset_state=MagicMock(), reset=AsyncMock(return_value=1))

    # ChatScreen WS Forbidden & offline fallback & exception catch
    screen._ws = SimpleNamespace(
        closed=False,
        send_json=AsyncMock(),
        receive_json=AsyncMock(return_value={"type": "error", "message": "Forbidden: Operator"}),
    )
    with patch.object(screen, "query_one", return_value=mock_log):
        await screen._handle_reset_session()
    screen._local_agent.reset.assert_not_awaited()

    # Non-forbidden WS error/timeout falls through line 236 to local agent reset
    screen._ws = SimpleNamespace(
        closed=False,
        send_json=AsyncMock(),
        receive_json=AsyncMock(side_effect=TimeoutError("ws timeout")),
    )
    with patch.object(screen, "query_one", return_value=mock_log):
        await screen._handle_reset_session()
    screen._local_agent.reset.assert_awaited_once_with("cli:tui_test")

    screen._ws = None
    screen._local_agent = None
    offline_http = SimpleNamespace(
        closed=False,
        ws_connect=AsyncMock(side_effect=ConnectionError("offline")),
        close=AsyncMock(),
    )
    fake_tui_agent = SimpleNamespace(reset=AsyncMock(return_value=5))
    evt_new = SimpleNamespace(value="/new", input=SimpleNamespace(value="/new"))
    with (
        patch.object(screen, "query_one", return_value=mock_log),
        patch("aiohttp.ClientSession", return_value=offline_http),
        patch("monika.interfaces.cli.tui_chat.load_settings", return_value={}),
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=fake_tui_agent),
    ):
        await screen.on_input_submitted(evt_new)
    fake_tui_agent.reset.assert_awaited_once_with("cli:tui_test")

    screen._local_agent = SimpleNamespace(reset=AsyncMock(side_effect=RuntimeError("db fail")))
    with (
        patch.object(screen, "query_one", return_value=mock_log),
        patch("aiohttp.ClientSession", return_value=offline_http),
    ):
        await screen._handle_reset_session()
