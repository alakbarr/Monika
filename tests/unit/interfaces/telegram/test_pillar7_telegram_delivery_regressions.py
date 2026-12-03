"""Regression tests for Pillar 7: Telegram sanitization, HTML chunking, entity fallback, voice limits, and card escaping."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram.error import BadRequest

from monika.application.agent.chat.constants import _sanitize_chat_format
from monika.application.graph.nodes.risk.proposal_notifier import _format_execution_card, _format_proposal_card
from monika.interfaces.telegram.chat_agent import ChatAgent
from monika.interfaces.telegram.controllers.media import MediaController
from monika.interfaces.telegram.controllers.outbound import OutboundDeliveryController
from monika.interfaces.telegram.formatters.text_builders import TelegramFormatter
from monika.interfaces.telegram.voice_handler import VoiceHandler


def test_sanitize_telegram_format_preserves_code_blocks_and_inline_identifiers() -> None:
    """Verify heading/emoji sanitization never mutates underscores or hashes inside code spans."""
    raw = (
        "### Ringkasan Eksekusi\n"
        "Cek `get_trade_history` dan `macro_regime_council`.\n"
        "```python\n"
        "# comment_with_hash_and_underscores\n"
        "def fetch_history_v1():\n"
        "    return {'status': 'ok'}\n"
        "```\n"
    )
    sanitized = _sanitize_chat_format(raw, interface="telegram")
    assert "`get_trade_history`" in sanitized
    assert "`macro_regime_council`" in sanitized
    assert "# comment_with_hash_and_underscores" in sanitized
    assert "def fetch_history_v1():" in sanitized


def test_chunk_text_html_headroom_and_tag_boundaries_and_markdown_overflow() -> None:
    """Verify HTML chunks never break 4096 ceiling or mid-tag, while plain chunks match exact 4000 ceiling."""
    # Plain text keeps exact 4000 split
    plain_chunks = TelegramFormatter._chunk_text("a" * 5000, max_len=4000, is_html=False)
    assert [len(c) for c in plain_chunks] == [4000, 1000]

    # Long nested HTML stays <= max_len on EVERY chunk and never splits inside <...>
    html_body = "<b>Header " + ("word " * 120) + "</b>"
    html_chunks = TelegramFormatter._chunk_text(html_body, max_len=200, is_html=True)
    assert len(html_chunks) >= 2
    assert all(len(c) <= 200 for c in html_chunks)
    assert all("<" not in c[-3:] for c in html_chunks[:-1])

    # Unclosed markdown code fence closing overflow trims cleanly within max_len
    md_long = "```python\n" + ("x = 123456\n" * 40)
    md_chunks = TelegramFormatter._chunk_text(md_long, max_len=120, is_html=False)
    assert all(len(c) <= 120 for c in md_chunks)


@pytest.mark.asyncio
async def test_outbound_and_media_chunk_fallback_on_entity_or_length_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify OutboundDeliveryController and MediaController fall back to safe <=4000 plain slices."""
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)
    sent_calls: list[dict] = []

    async def _reply_text(text: str, **kwargs):
        sent_calls.append({"text": text, **kwargs})
        if kwargs.get("parse_mode"):
            raise BadRequest("Can't parse entities: unclosed tag")
        return SimpleNamespace(text=text)

    fake_msg = SimpleNamespace(reply_text=_reply_text)
    fake_bot = SimpleNamespace(_chunk_text=TelegramFormatter._chunk_text)
    await MediaController.send_chunks(fake_bot, fake_msg, "<b>" + ("X" * 4500) + "</b>", user_id=42)
    plain_deliveries = [c for c in sent_calls if "parse_mode" not in c]
    assert len(plain_deliveries) >= 2
    assert all(len(c["text"]) <= 4000 for c in plain_deliveries)

    # OutboundDeliveryController entity fallback + 4096 safety
    bot_calls: list[dict] = []

    async def _send_message(chat_id, text, **kwargs):
        bot_calls.append({"chat_id": chat_id, "text": text, **kwargs})
        if kwargs.get("parse_mode"):
            raise BadRequest("Message is too long")

    bot = SimpleNamespace(
        _app=SimpleNamespace(bot=SimpleNamespace(send_message=_send_message)),
        _is_running=True,
        _outbound_queue=None,
        _outbound_worker_task=None,
        admin_chat_id=99,
        authorized_user_id=99,
        active_chat_id=99,
        _is_offline=lambda: False,
        _offline_buffer_path=lambda: tmp_path / "offline.jsonl",
        _chunk_text=TelegramFormatter._chunk_text,
    )
    ctrl = OutboundDeliveryController(bot)
    await ctrl.send_notification("<b>" + ("Y" * 4500) + "</b>", parse_mode="HTML")
    fallback_msgs = [c for c in bot_calls if c.get("parse_mode") is None]
    assert len(fallback_msgs) >= 1
    assert all(len(c["text"]) <= 4000 for c in fallback_msgs)


@pytest.mark.asyncio
async def test_chat_agent_stream_response_handles_entity_bad_request_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ChatAgent._stream_response falls back to plain text on entity parse BadRequest and re-raises others."""
    import monika.core.streaming.omnichannel_streamer as os_mod

    now = [100.0]
    monkeypatch.setattr(os_mod, "time", SimpleNamespace(monotonic=lambda: now[0]))
    agent = ChatAgent(settings={}, user_id=123)

    edit_calls: list[dict] = []

    async def _edit_text(text: str, **kwargs):
        edit_calls.append({"text": text, **kwargs})
        if kwargs.get("parse_mode") == "HTML":
            raise BadRequest("Can't parse entities")

    sent_msg = SimpleNamespace(edit_text=_edit_text)
    mock_update = MagicMock()
    mock_update.message.reply_text = AsyncMock(return_value=sent_msg)

    async def _gen():
        yield "Stream pertama lebih dari dua puluh karakter <bad&tag>."
        now[0] += 1.5
        yield " Lanjutan akhir."

    full = await agent._stream_response(mock_update, None, _gen())
    assert "Stream pertama" in full
    assert any("parse_mode" not in c for c in edit_calls)


@pytest.mark.asyncio
async def test_voice_handler_chunks_long_replies_and_escapes_html(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify VoiceHandler splits >4000-char voice replies cleanly and falls back to safe plain text on error."""
    reply_long = "<b>" + ("A" * 4400) + "</b>"
    agent = SimpleNamespace(handle=AsyncMock(return_value=(reply_long, None)), pop_pending_charts=lambda: [])
    replies: list[dict] = []

    async def _reply_text(text: str, **kwargs):
        replies.append({"text": text, **kwargs})
        if kwargs.get("parse_mode") and len(replies) > 1:
            raise BadRequest("Can't parse entities")
        return SimpleNamespace(edit_text=AsyncMock(side_effect=lambda t, **kw: replies.append({"edited": t, **kw})))

    fake_file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b"oggdata")))
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=1),
        message=SimpleNamespace(
            voice=SimpleNamespace(get_file=AsyncMock(return_value=fake_file), duration=2),
            audio=None,
            reply_text=_reply_text,
        ),
    )
    ctx = SimpleNamespace(bot=SimpleNamespace(send_chat_action=AsyncMock()))

    monkeypatch.setattr(
        "monika.interfaces.telegram.voice_handler.transcribe_audio_bytes",
        AsyncMock(return_value="tolong cek riwayat perdagangan"),
    )
    handler = VoiceHandler(chat_agent=agent, settings={})
    await handler.handle_voice(update, ctx)
    delivered_bodies = [r["text"] for r in replies if "text" in r and r["text"] != "Transcribing voice message..."]
    assert len(delivered_bodies) >= 2
    assert all(len(body) <= 4000 for body in delivered_bodies)


def test_proposal_notifier_html_escapes_fields_and_distinguishes_macro_layers() -> None:
    """Verify _format_execution_card and _format_proposal_card escape HTML and keep Quant vs Brief clear."""
    ana = SimpleNamespace(
        decision="BUY",
        confidence=0.82,
        price_at_analysis=61123.0,
        stop_loss=59151.09552,
        take_profit=61554.35410,
        source_strategy_id="macro_regime_council",
        decision_source="macro_regime_council",
        rationale="APPROVE when spread < 10 & trend > 20",
        invalidation="SL / <time_exit>",
    )
    exec_res = SimpleNamespace(
        mt5_ticket=5030319,
        executed_lots=2.13,
        executed_price=61123.0,
        sizing=SimpleNamespace(risk_percent=0.34),
        risk_checks_passed=["c"] * 31,
    )
    brief = SimpleNamespace(
        id=453,
        risk_sentiment="RISK-OFF (stagflation)",
        macro_regime="Stagflation",
        currency_bias={"JP2": "Neutral"},
        macro_narrative="VIX < 25 & elevated.",
        created_at=datetime.now(timezone.utc),
    )

    exec_card = _format_execution_card("JP225<test>", ana, brief, exec_res, is_paper=True)
    assert "&lt;test&gt;" in exec_card
    assert "VIX &lt; 25 &amp; elevated." in exec_card
    assert "Quant Macro Council vs Brief Layer" in exec_card or "Quant Macro Council evaluates" in exec_card

    prop_card = _format_proposal_card("JP225<test>", ana, brief, banner_notice="Check <alert>")
    assert "&lt;test&gt;" in prop_card
    assert "&lt;alert&gt;" in prop_card


@pytest.mark.asyncio
async def test_telegram_additional_edge_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover _chunk_text balanced overflow, mid-tag safety, _send_next_bubble BadRequest fallback, and critical offline divert."""
    import monika.core.streaming.omnichannel_streamer as os_mod

    # 1. HTML <= max_len whose unclosed tag expansion exceeds max_len -> enters chunker + mid-tag boundary
    res_expand = TelegramFormatter._chunk_text("<b>" + ("a" * 30), max_len=33, is_html=True)
    assert all(len(c) <= 33 for c in res_expand)

    mid_tag_html = "Hello world <span class='very_long_attribute_name'>content</span> end"
    tag_chunks = TelegramFormatter._chunk_text(mid_tag_html, max_len=28, is_html=True)
    assert len(tag_chunks) >= 2
    assert all(len(c) <= 28 for c in tag_chunks)

    # 2. _send_next_bubble fallback inside ChatAgent._stream_response
    now = [100.0]
    monkeypatch.setattr(os_mod, "time", SimpleNamespace(monotonic=lambda: now[0]))
    agent = ChatAgent(settings={}, user_id=321)
    bubble_calls: list[dict] = []

    async def _reply_bubble(text: str, **kwargs):
        bubble_calls.append({"text": text, **kwargs})
        if text == "Thinking...":
            return SimpleNamespace(edit_text=AsyncMock())
        if kwargs.get("parse_mode") == "HTML":
            raise BadRequest("Can't parse entities: bubble")
        return SimpleNamespace(edit_text=AsyncMock())

    mock_update = MagicMock()
    mock_update.message.reply_text = _reply_bubble

    async def _gen_overflow():
        # Exceeds max_chars_per_message=3850 so OmnichannelStreamer spawns _send_next_bubble!
        yield "Part1 " + ("A" * 3900)
        now[0] += 1.5
        yield " Part2 final chunk."

    full_txt = await agent._stream_response(mock_update, None, _gen_overflow())
    assert "Part2 final chunk." in full_txt
    assert any(c.get("parse_mode") is None and c["text"] != "Thinking..." for c in bubble_calls)

    # 3. OutboundDeliveryController >4096 oversized chunk safety + critical alert offline divert on hard failure
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)
    sent: list[dict] = []

    async def _send_fail(chat_id, text, **kwargs):
        sent.append({"text": text, **kwargs})
        raise RuntimeError("hard transport drop")

    diverted: list[dict] = []
    bot = SimpleNamespace(
        _app=SimpleNamespace(bot=SimpleNamespace(send_message=_send_fail)),
        _is_running=True,
        _outbound_queue=None,
        _outbound_worker_task=None,
        admin_chat_id=99,
        _chunk_text=lambda txt, **_kw: [txt],
    )
    ctrl = OutboundDeliveryController(bot)
    ctrl.save_to_offline_buffer_async = AsyncMock(side_effect=lambda item: diverted.append(item))
    await ctrl.send_notification("CRITICAL KILL EMERGENCY " + ("Z" * 4500), parse_mode=None, is_critical=True)
    assert all(len(c["text"]) <= 4000 for c in sent)
    assert len(diverted) >= 1
