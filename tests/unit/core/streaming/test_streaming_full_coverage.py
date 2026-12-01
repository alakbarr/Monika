"""Comprehensive unit tests driving 100% statement and branch coverage for monika.core.streaming."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from monika.core.streaming import (
    bot_loop_guard,
    live_event_hub,
    message_debouncer,
    omnichannel_streamer,
    sanitizer,
    session_keys,
    stream_scrubber,
    streaming_lease,
)


# ---------------------------------------------------------------------------
# bot_loop_guard.py
# ---------------------------------------------------------------------------


def test_bot_loop_guard_empty_bypass_echo_and_lru(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = bot_loop_guard.BotLoopGuard(window_seconds=4.0, max_messages=4, max_conversations=2)

    assert guard.check_and_record("tg", "1", "u1", "") == (True, None)
    assert guard.check_and_record("tg", "1", "u1", "   \n ") == (True, None)
    assert guard.check_and_record("tg", "1", "u1", "/kill@monika_bot") == (True, None)
    assert guard.check_and_record("tg", "1", "u1", "/emergency stop now") == (True, None)

    allowed, reason = guard.check_and_record("tg", "1", "u1", "reply [MONIKA_ECHO] ok")
    assert not allowed and "echo header" in (reason or "").lower()

    allowed2, reason2 = guard.check_and_record("tg", "1", "u1", "X-Bot-Loop-Prevent: True")
    assert not allowed2 and "echo header" in (reason2 or "").lower()

    now = [100.0]
    monkeypatch.setattr(bot_loop_guard.time, "monotonic", lambda: now[0])

    # Exercise LRU creation, move_to_end, and eviction (max_conversations=2)
    assert guard.check_and_record("tg", "c1", "u1", "alpha") == (True, None)
    assert guard.check_and_record("tg", "c1", "u1", "beta") == (True, None)  # move_to_end
    assert guard.check_and_record("tg", "c2", "u1", "gamma") == (True, None)
    assert guard.check_and_record("tg", "c3", "u1", "delta") == (True, None)  # evicts c1
    assert "tg:c1" not in guard._history

    # Window expiration removes stale messages before checking duplicates
    assert guard.check_and_record("tg", "c2", "u1", "repeat") == (True, None)
    assert guard.check_and_record("tg", "c2", "u1", "repeat") == (True, None)
    now[0] += 10.0  # expire old entries
    assert guard.check_and_record("tg", "c2", "u1", "repeat") == (True, None)
    assert guard.check_and_record("tg", "c2", "u1", "repeat") == (True, None)
    blocked_dup, dup_reason = guard.check_and_record("tg", "c2", "u1", "repeat")
    assert not blocked_dup and "identical messages" in (dup_reason or "").lower()


def test_bot_loop_guard_similarity_storm_and_distinct_history(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [10.0]
    monkeypatch.setattr(bot_loop_guard.time, "monotonic", lambda: now[0])

    guard = bot_loop_guard.BotLoopGuard(window_seconds=10.0, max_messages=4, similarity_threshold=0.80)
    # Dissimilar entries -> len(history) >= max_messages but similar_count < 3
    for msg in ("zzzzzz one", "yyyyyy two", "xxxxxx three", "wwwwww four", "vvvvvv five"):
        assert guard.check_and_record("dc", "room1", "bot", msg) == (True, None)

    guard2 = bot_loop_guard.BotLoopGuard(window_seconds=10.0, max_messages=4, similarity_threshold=0.80)
    assert guard2.check_and_record("dc", "room2", "bot", "completely different anchor message") == (True, None)
    assert guard2.check_and_record("dc", "room2", "bot", "price alert eurusd breakout 1001") == (True, None)
    assert guard2.check_and_record("dc", "room2", "bot", "price alert eurusd breakout 1002") == (True, None)
    assert guard2.check_and_record("dc", "room2", "bot", "price alert eurusd breakout 1003") == (True, None)
    blocked, reason = guard2.check_and_record("dc", "room2", "bot", "price alert eurusd breakout 1004")
    assert not blocked and "ping-pong storm" in (reason or "").lower()


# ---------------------------------------------------------------------------
# live_event_hub.py
# ---------------------------------------------------------------------------


async def test_live_event_hub_sequence_and_broadcast() -> None:
    live_event_hub.StreamSequenceManager.reset()
    live_event_hub._active_websockets.clear()
    live_event_hub._client_queues.clear()
    try:
        assert live_event_hub.get_current_stream_seq() == 0
        # Tick with zero clients returns early without recording
        await live_event_hub.broadcast_live_event("tick", {"bid": 1.1})
        assert live_event_hub.get_current_stream_seq() == 0

        # Non-tick with zero clients records event then returns early
        await live_event_hub.broadcast_live_event("status", {"ok": True})
        assert live_event_hub.get_current_stream_seq() == 1
        assert len(live_event_hub.get_buffered_events_since(0)) == 1

        class WsJsonOk:
            def __init__(self) -> None:
                self.msgs: list[dict[str, Any]] = []
                self.closed = False

            async def send_json(self, data: dict[str, Any]) -> None:
                self.msgs.append(data)

            async def close(self) -> None:
                self.closed = True

        class WsTextOk:
            def __init__(self) -> None:
                self.texts: list[str] = []

            async def send_text(self, text: str) -> None:
                self.texts.append(text)

            async def close(self) -> None:
                pass

        class WsBroken:
            async def send_json(self, _data: dict[str, Any]) -> None:
                raise RuntimeError("socket gone")

            async def close(self) -> None:
                raise RuntimeError("close failed")

        class BrokenQueue:
            def put_nowait(self, _item: str) -> None:
                raise RuntimeError("queue error")

        ws_queued = WsJsonOk()
        q_ok: asyncio.Queue[str] = asyncio.Queue(maxsize=2)
        ws_full = WsJsonOk()
        q_full: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        q_full.put_nowait("occupied")
        ws_q_err = WsJsonOk()
        ws_direct_json = WsJsonOk()
        ws_direct_text = WsTextOk()
        ws_direct_err = WsBroken()

        live_event_hub._active_websockets.update(
            {ws_queued, ws_full, ws_q_err, ws_direct_json, ws_direct_text, ws_direct_err}
        )
        live_event_hub._client_queues[ws_queued] = q_ok
        live_event_hub._client_queues[ws_full] = q_full
        live_event_hub._client_queues[ws_q_err] = cast(Any, BrokenQueue())

        await live_event_hub.broadcast_live_event("alert", {"msg": "fill"})

        assert not q_ok.empty()
        assert len(ws_direct_json.msgs) == 1
        assert len(ws_direct_text.texts) == 1
        assert ws_full.closed is True
        assert ws_q_err.closed is True
        assert ws_full not in live_event_hub._active_websockets
        assert ws_q_err not in live_event_hub._active_websockets
        assert ws_direct_err not in live_event_hub._active_websockets
    finally:
        live_event_hub._active_websockets.clear()
        live_event_hub._client_queues.clear()
        live_event_hub.StreamSequenceManager.reset()


# ---------------------------------------------------------------------------
# message_debouncer.py
# ---------------------------------------------------------------------------


async def test_message_debouncer_all_branches() -> None:
    debouncer: message_debouncer.MessageDebouncer[str] = message_debouncer.MessageDebouncer(
        window_s=0.05, max_batch_chars=256
    )
    calls: list[str] = []

    async def echo(text: str) -> str:
        calls.append(text)
        return f"R:{text}"

    # Slash command bypasses debounce immediately
    assert await debouncer.submit("k1", "  /status ", echo) == "R:/status"

    # Zero window bypasses debounce immediately
    zero_deb = message_debouncer.MessageDebouncer[str](window_s=0.0, max_batch_chars=256)
    assert await zero_deb.submit("k1", "hello", echo) == "R:hello"
    await zero_deb.shutdown()  # shutdown with no pending tasks

    # Coalescing rapid messages cancels first timer and batches both
    t1 = asyncio.create_task(debouncer.submit("k2", "first", echo))
    await asyncio.sleep(0.005)
    t2 = asyncio.create_task(debouncer.submit("k2", "second", echo))
    res1, res2 = await asyncio.gather(t1, t2)
    assert res1 == "R:first\nsecond"
    assert res2 == "R:first\nsecond"

    # Batch exceeding max_batch_chars skips sleep
    big_res = await debouncer.submit("k3", "x" * 300, echo)
    assert len(big_res) == 258

    # Cancelled waiter future before handler succeeds skips set_result on done future
    async def slow_ok(text: str) -> str:
        await asyncio.sleep(0.03)
        return f"OK:{text}"

    c1 = asyncio.create_task(debouncer.submit("k4", "a", slow_ok))
    await asyncio.sleep(0.005)
    c2 = asyncio.create_task(debouncer.submit("k4", "b", slow_ok))
    await asyncio.sleep(0.06)
    c1.cancel()
    await asyncio.gather(c1, return_exceptions=True)
    assert await c2 == "OK:a\nb"

    # Handler exception propagates to pending futures and ignores already-done futures
    async def fail_handler(_text: str) -> str:
        await asyncio.sleep(0.02)
        raise ValueError("boom")

    f1 = asyncio.create_task(debouncer.submit("k5", "p1", fail_handler))
    await asyncio.sleep(0.005)
    f2 = asyncio.create_task(debouncer.submit("k5", "p2", fail_handler))
    await asyncio.sleep(0.055)
    f1.cancel()
    await asyncio.gather(f1, return_exceptions=True)
    with pytest.raises(ValueError, match="boom"):
        await f2

    # Shutdown cancels pending tasks & futures AND tolerates already-done tasks & futures
    p_task = asyncio.create_task(debouncer.submit("k6", "pending", slow_ok))
    await asyncio.sleep(0.005)
    done_task = asyncio.create_task(asyncio.sleep(0))
    await done_task
    done_fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    done_fut.set_result("already")
    debouncer._tasks["done_k"] = done_task
    debouncer._futures["done_k"] = [done_fut]

    await debouncer.shutdown()
    with pytest.raises(asyncio.CancelledError):
        await p_task


# ---------------------------------------------------------------------------
# omnichannel_streamer.py
# ---------------------------------------------------------------------------


async def test_omnichannel_streamer_helpers_and_edge_branches() -> None:
    assert omnichannel_streamer.scrub_thinking_tokens("") == ("", "")
    assert omnichannel_streamer.scrub_thinking_tokens("<think>a</think>hi<thought>b") == ("hi", "a\nb")
    assert omnichannel_streamer.balance_code_fences("") == ""
    assert omnichannel_streamer.balance_code_fences("```py\nx=1") == "```py\nx=1\n```"

    # Empty feed + None send_message_fn + finish on empty stream
    async def send_none(_txt: str) -> Any:
        return None

    s_none = omnichannel_streamer.OmnichannelStreamer(send_message_fn=send_none, initial_interval=0.0)
    await s_none.feed_token("")
    await s_none.feed_token("1234567890123456")  # >15 chars -> _ensure_active_message returns None
    empty_res = await s_none.finish()
    assert empty_res == "1234567890123456"

    # Finish on completely empty streamer produces warning text
    sent_empty: list[str] = []

    async def send_record(txt: str) -> SimpleNamespace:
        sent_empty.append(txt)
        return SimpleNamespace(text=txt)

    s_empty = omnichannel_streamer.OmnichannelStreamer(send_message_fn=send_record, scrub_thinking=False)
    assert await s_empty.finish() == ""
    assert "No response" in sent_empty[0]

    # Object without edit_text + scrub_thinking=True empty display_text + scrub_thinking=False edits
    class MsgWithoutEdit:
        pass

    async def send_plain(_txt: str) -> MsgWithoutEdit:
        return MsgWithoutEdit()

    s_no_edit = omnichannel_streamer.OmnichannelStreamer(
        send_message_fn=send_plain,
        edit_message_fn=None,
        initial_interval=0.0,
        max_chars_per_message=100,
        scrub_thinking=True,
    )
    # Bubble has only <think>...</think> (>15 chars) -> display_text becomes empty -> early return at L138
    await s_no_edit.feed_token("<think>only thoughts here</think>")
    # Progressive edit on MsgWithoutEdit (no edit_text attr)
    await s_no_edit.feed_token("hello world 123456")
    assert s_no_edit._active_message is not None
    # Split with MsgWithoutEdit active
    await s_no_edit.feed_token("x" * 105)
    await s_no_edit.finish()

    # Split when _active_message is still None (single token >= max_chars_per_message)
    s_split_none = omnichannel_streamer.OmnichannelStreamer(
        send_message_fn=send_plain,
        initial_interval=0.0,
        max_chars_per_message=20,
    )
    await s_split_none.feed_token("z" * 25)
    assert s_split_none._active_message is not None


async def test_omnichannel_streamer_edits_errors_split_and_flood() -> None:
    sent: list[str] = []
    edits: list[str] = []

    async def send_fn(txt: str) -> dict[str, Any]:
        sent.append(txt)
        return {"id": len(sent)}

    mode = {"behavior": "ok"}

    async def edit_fn(_msg: Any, txt: str) -> None:
        edits.append(txt)
        if mode["behavior"] == "other_err":
            raise RuntimeError("transient glitch")
        if mode["behavior"] == "429":
            raise RuntimeError("HTTP 429 flood retry after 1s")

    streamer = omnichannel_streamer.OmnichannelStreamer(
        send_message_fn=send_fn,
        edit_message_fn=edit_fn,
        initial_interval=0.0,
        max_interval=0.5,
        max_chars_per_message=40,
        flood_threshold=2,
        scrub_thinking=False,
    )

    # Normal progressive edit via edit_message_fn
    await streamer.feed_token("hello world 123456")
    assert len(edits) == 1

    # Non-429 edit error is ignored
    mode["behavior"] = "other_err"
    await streamer.feed_token("more")

    # Seal edit failure + unclosed code fence split
    await streamer.feed_token("\n```python\n" + "z" * 40)
    assert streamer._current_bubble_text.startswith("```python\n")

    # Trigger 2x 429 to trip fallback_tail_only (keep total < max_chars_per_message=40)
    mode["behavior"] = "429"
    await streamer.feed_token("a" * 20)
    await streamer.feed_token("b" * 5)
    assert streamer.is_fallback_tail_only is True

    # In tail-only mode, small tokens do not trigger progressive edit
    before_edits = len(edits)
    await streamer.feed_token("tail")
    assert len(edits) == before_edits

    # Finish edit exception is caught gracefully
    res = await streamer.finish()
    assert "hello world" in res


# ---------------------------------------------------------------------------
# sanitizer.py
# ---------------------------------------------------------------------------


def test_sanitizer_full_branches() -> None:
    assert sanitizer.strip_emojis_and_emoticons("") == ""
    assert sanitizer.sanitize_telegram_html("") == ""

    raw = (
        "# Heading\n"
        "**Bold** and *Star* and _italic_ EUR_USD <raw>\n"
        'Keep <b>tag</b> and <a href="https://example.com">link</a> :)\n'
        "Inline `a < b & c`\n"
        "```python\nx < y & z\n```\n\n\n\nEnd 🚀"
    )
    out = sanitizer.sanitize_telegram_html(raw)
    assert "<b>Heading</b>" in out
    assert "<b>Bold</b>" in out
    assert "<b>Star</b>" in out
    assert "<i>italic</i>" in out
    assert "EUR_USD" in out
    assert "&lt;raw&gt;" in out
    assert "<b>tag</b>" in out
    assert '<a href="https://example.com">link</a>' in out
    assert "<code>a &lt; b &amp; c</code>" in out
    assert "<pre>x &lt; y &amp; z</pre>" in out
    assert "🚀" not in out

    # Bullet list + bold + HTML entities (exact production regression: * **P&L & System Health:**)
    bullet_md = (
        "* **P&L & System Health:** System optimal with **defensive-neutral posture**.\n"
        "- **Key Risks:** Heavy calendar ~~removed~~ [docs](https://example.com)\n"
        "> Quoted executive brief line 1\n"
        "> Quoted executive brief line 2\n"
    )
    bullet_out = sanitizer.sanitize_telegram_html(bullet_md)
    assert "• <b>P&amp;L &amp; System Health:</b>" in bullet_out
    assert "<b>defensive-neutral posture</b>" in bullet_out
    assert "<s>removed</s>" in bullet_out
    assert '<a href="https://example.com">docs</a>' in bullet_out
    assert "<blockquote>Quoted executive brief line 1\nQuoted executive brief line 2</blockquote>" in bullet_out
    assert "* *" not in bullet_out

    # Markdown table -> Unicode box-drawing <pre> table with preserved alignment
    md_table = (
        "| Asset | Side | Price |\n| :--- | :---: | ---: |\n| US500 | BUY | 7367.31 |\n| XTIUSD | BUY | 81.95 |\n"
    )
    table_out = sanitizer.sanitize_telegram_html(md_table)
    assert "<pre>┌" in table_out
    assert "│ US500  │ BUY  │ 7367.31 │" in table_out
    assert "└" in table_out

    # Existing <pre> block preserves exact internal spacing while stripping emojis
    raw_pre = "<pre>A    B 🚀\n1    2</pre>"
    assert sanitizer.sanitize_telegram_html(raw_pre) == "<pre>A    B \n1    2</pre>"

    # Existing HTML entities are NOT double-escaped
    assert sanitizer.sanitize_telegram_html("<code>/pair &lt;CODE&gt;</code>") == "<code>/pair &lt;CODE&gt;</code>"

    # render_unicode_table edge cases (empty headers, ragged row padding, invalid align fallback)
    assert sanitizer.render_unicode_table([], []) == ""
    t_ragged = sanitizer.render_unicode_table(["A", "B", "C"], [["1"]], align=["l", "c", "x"])
    assert "┌" in t_ragged and "└" in t_ragged

    # Non-table pipe lines stay untouched & borderless markdown table also converts
    assert "| not | a | table |" in sanitizer.sanitize_telegram_html("| not | a | table |\n| bad | sep | line |")
    assert "<pre>┌" in sanitizer.sanitize_telegram_html("Col1 | Col2\n--- | ---\nV1 | V2")
    assert sanitizer._parse_md_alignment([]) is None
    assert sanitizer._strip_emojis_preserving_whitespace("") == ""

    # balance_telegram_html & split_telegram_html preserve tag attributes and never cut mid-tag
    assert sanitizer.balance_telegram_html("") == ""
    assert sanitizer.split_telegram_html("") == []
    assert sanitizer.split_telegram_html("<b>short</b>", max_len=100) == ["<b>short</b>"]
    assert sanitizer.balance_telegram_html_chunk("<br><b>hi</i>")[0] == "<br><b>hi</i></b>"
    bal, reopen = sanitizer.balance_telegram_html_chunk("<blockquote expandable><b>Line 1")
    assert bal == "<blockquote expandable><b>Line 1</b></blockquote>"
    assert reopen == "<blockquote expandable><b>"
    long_html = "<blockquote expandable>" + ("Word " * 40 + "\n\n") * 5 + "</blockquote>"
    split_chunks = sanitizer.split_telegram_html(long_html, max_len=200)
    assert len(split_chunks) >= 2
    assert all(c.endswith("</blockquote>") for c in split_chunks)
    assert split_chunks[1].startswith("<blockquote expandable>")
    # Test single-line, tag-boundary, and trailing-whitespace split paths
    no_newline = "<b>" + ("x" * 100) + "</b>" + ("y" * 100)
    assert len(sanitizer.split_telegram_html(no_newline, max_len=140)) >= 2
    mid_tag = ("a" * 62) + "<b>bold</b>" + ("b" * 90)
    chunks_mid = sanitizer.split_telegram_html(mid_tag, max_len=160)
    assert len(chunks_mid) >= 2
    assert sanitizer.split_telegram_html(("a" * 60) + (" " * 110), max_len=160) == ["a" * 60]
    nl_only = ("a" * 50 + "\n") * 5
    assert len(sanitizer.split_telegram_html(nl_only, max_len=160)) >= 2
    sp_only = " ".join(["token"] * 40)
    assert len(sanitizer.split_telegram_html(sp_only, max_len=160)) >= 2


# ---------------------------------------------------------------------------
# session_keys.py
# ---------------------------------------------------------------------------


def test_session_keys_build_parse_and_ownership() -> None:
    assert session_keys._sanitize_segment(None) == "default"
    assert session_keys._sanitize_segment("!!!") == "default"

    dm_with_user = session_keys.build_session_key(
        session_keys.SessionSource(platform="Telegram", chat_id="100", chat_type="dm", user_id="u1", scope_id="s1")
    )
    assert dm_with_user == "agent:telegram:dm:scope_s1:chat_100:user_u1"

    dm_no_user = session_keys.build_session_key(
        session_keys.SessionSource(platform="Telegram", chat_id="100", chat_type="dm", user_id=None)
    )
    assert dm_no_user == "agent:telegram:dm:chat_100"

    thread_per_user = session_keys.build_session_key(
        session_keys.SessionSource(platform="Discord", chat_id="200", chat_type="thread", thread_id="t1", user_id="u2"),
        thread_sessions_per_user=True,
    )
    assert thread_per_user == "agent:discord:thread:chat_200:thread_t1:user_u2"

    thread_shared = session_keys.build_session_key(
        session_keys.SessionSource(platform="Discord", chat_id="200", chat_type="thread", thread_id="t1", user_id="u2"),
        thread_sessions_per_user=False,
    )
    assert thread_shared == "agent:discord:thread:chat_200:thread_t1"

    group_shared = session_keys.build_session_key(
        session_keys.SessionSource(platform="Slack", chat_id="300", chat_type="group", user_id="u3"),
        group_sessions_per_user=False,
    )
    assert group_shared == "agent:slack:group:chat_300"

    group_per_user = session_keys.build_session_key(
        session_keys.SessionSource(platform="Slack", chat_id="300", chat_type="group", user_id="u3"),
        group_sessions_per_user=True,
    )
    assert group_per_user == "agent:slack:group:chat_300:user_u3"

    assert session_keys.parse_session_key("") is None
    assert session_keys.parse_session_key("a:b:c") is None
    parsed = session_keys.parse_session_key("agent:telegram:thread:scope_sc:chat_99:thread_t5:user_u9:extra_seg")
    assert parsed == {
        "namespace": "agent",
        "platform": "telegram",
        "chat_type": "thread",
        "scope_id": "sc",
        "chat_id": "99",
        "thread_id": "t5",
        "user_id": "u9",
    }

    # assert_session_owner branches
    session_keys.assert_session_owner("anything", caller_user_id=None, is_admin=True)
    session_keys.assert_session_owner(dm_with_user, caller_user_id="u1")
    session_keys.assert_session_owner(group_shared, caller_user_id="anyone")
    with pytest.raises(PermissionError, match="another user"):
        session_keys.assert_session_owner(dm_with_user, caller_user_id="intruder")

    session_keys.assert_session_owner("dash:alice:sess1", caller_user_id="alice")
    session_keys.assert_session_owner("dash:operator:sess1", caller_user_id="alice")
    session_keys.assert_session_owner("dash:short", caller_user_id="alice")
    with pytest.raises(PermissionError, match="another user"):
        session_keys.assert_session_owner("dash:bob:sess1", caller_user_id="alice")

    with pytest.raises(PermissionError, match="Admin role"):
        session_keys.assert_session_owner("raw_unscoped_key", caller_user_id="alice")


# ---------------------------------------------------------------------------
# stream_scrubber.py
# ---------------------------------------------------------------------------


def test_stream_scrubber_full_coverage() -> None:
    assert stream_scrubber.StatefulStreamScrubber.scrub_text("") == ""
    assert (
        stream_scrubber.StatefulStreamScrubber.scrub_text(
            "Hello <think>secret reasoning</think> sk-1234567890123456789012 :)"
        )
        == "Hello [REDACTED_API_KEY]"
    )

    # Flags disabled
    s_raw = stream_scrubber.StatefulStreamScrubber(
        strip_thinking=False,
        strip_internal_tags=False,
        redact_secrets=False,
        strip_emojis=False,
    )
    assert s_raw.process_delta("") == ""
    out_raw = s_raw.process_delta("<think>keep</think><memory-context>m</memory-context> sk-1234567890123456789012 :)")
    flushed_raw = s_raw.flush()
    assert "<think>keep</think>" in out_raw + flushed_raw
    assert ":)" in out_raw + flushed_raw

    # Think block chunking: '<' >=50 chars from end, '<' <50 chars from end, no '<', closing tag
    s_think = stream_scrubber.StatefulStreamScrubber()
    assert s_think.process_delta("Lead <think>") == "Lead "
    assert s_think.process_delta("plan < " + "a" * 55) == ""
    assert s_think.process_delta("plain chunk") == ""
    assert s_think.process_delta("tail <partial") == ""
    assert s_think.process_delta("</think> Done") == " Done"
    assert "plan < " in s_think.accumulated_thinking

    # Flush while still inside _in_think returns ""
    s_open_think = stream_scrubber.StatefulStreamScrubber()
    s_open_think.process_delta("<think>unclosed")
    assert s_open_think.flush() == ""

    # Internal tag chunking + flush while inside _in_internal_tag
    s_int = stream_scrubber.StatefulStreamScrubber()
    assert s_int.process_delta("<memory-context>hidden < " + "b" * 55) == ""
    assert s_int.process_delta("more hidden") == ""
    assert s_int.process_delta("edge <tag") == ""
    assert s_int.process_delta("</memory-context><b>visible</b>") == "<b>visible"
    assert s_int.flush() == "</b>"

    s_open_int = stream_scrubber.StatefulStreamScrubber()
    s_open_int.process_delta("<volatile_overlay>stay")
    assert s_open_int.flush() == ""

    # Outside tags: '<' >=50 chars from end flushes immediately; partial secret across deltas & flush
    s_sec = stream_scrubber.StatefulStreamScrubber()
    long_lt = "x < " + "c" * 55
    assert s_sec.process_delta(long_lt) == long_lt
    assert s_sec.process_delta("key sk-abc") == "key "
    assert s_sec.process_delta("defghijklmnopqrstuv tail") == "[REDACTED_API_KEY] tail"

    # Flush remaining trailing secret + emoji
    s_flush = stream_scrubber.StatefulStreamScrubber()
    assert s_flush.process_delta("tok sk-1234567890123456789012") == "tok [REDACTED_API_KEY]"
    assert s_flush.process_delta(" prefix sk-part") == " prefix "
    assert s_flush.process_delta("<incomplete") == ""
    flushed = s_flush.flush()
    assert "sk-part" in flushed and "<incomplete" in flushed

    s_flush_emoji = stream_scrubber.StatefulStreamScrubber()
    s_flush_emoji.process_delta("hello <partial :)")
    assert ":)" not in s_flush_emoji.flush()


# ---------------------------------------------------------------------------
# streaming_lease.py
# ---------------------------------------------------------------------------


async def test_streaming_lease_full_lifecycle_and_eviction() -> None:
    assert isinstance(streaming_lease.get_stream_lease_coordinator(), streaming_lease.StreamWriterLeaseCoordinator)

    coord = streaming_lease.StreamWriterLeaseCoordinator(default_duration_sec=1.0)
    written: list[str] = []

    def sync_writer(chunk: str) -> None:
        written.append(f"sync:{chunk}")

    async def async_writer(chunk: str) -> None:
        await asyncio.sleep(0)
        written.append(f"async:{chunk}")

    async with coord.acquire_lease("surf-1", owner="w1", timeout_sec=1.0) as handle:
        assert handle.is_valid
        await handle.write("none-fn", writer_fn=None)
        await handle.write("one", writer_fn=sync_writer)
        await handle.write("two", writer_fn=async_writer)

        # Competing writer times out while lease is still active
        with pytest.raises(streaming_lease.LeaseAcquisitionTimeoutError):
            async with coord.acquire_lease("surf-1", owner="w2", timeout_sec=0.02):
                pytest.fail("Expected timeout before acquiring lease")

    assert written == ["sync:one", "async:two"]
    assert not handle.is_valid
    with pytest.raises(streaming_lease.LeaseExpiredOrInvalidError):
        handle.heartbeat()
    with pytest.raises(streaming_lease.LeaseExpiredOrInvalidError):
        await handle.write("after-release")
    # Releasing twice is a no-op
    await handle._release_internal()


async def test_streaming_lease_stale_eviction_and_unlocked_stale() -> None:
    coord = streaming_lease.StreamWriterLeaseCoordinator(default_duration_sec=0.02)

    # Stale lease with unlocked/missing lock in surface_locks
    coord._active_leases["surf-unlocked"] = streaming_lease.LeaseRecord(
        lease_id="old-id",
        surface_id="surf-unlocked",
        owner="dead",
        acquired_at=0.0,
        expires_at=0.0,
    )
    async with coord.acquire_lease("surf-unlocked", owner="fresh", duration_sec=1.0) as fresh_h:
        assert fresh_h.is_valid

    # Stale lease whose surface_lock is STILL locked -> replaced cleanly; evicted writer cannot unlock new owner
    entered_old = asyncio.Event()
    proceed_old = asyncio.Event()

    async def slow_holder() -> None:
        async with coord.acquire_lease("surf-stale", owner="old", duration_sec=0.02) as old_h:
            entered_old.set()
            await proceed_old.wait()
            assert not old_h.is_valid

    holder_task = asyncio.create_task(slow_holder())
    await entered_old.wait()
    await asyncio.sleep(0.05)  # expire old lease while lock is still held

    async with coord.acquire_lease("surf-stale", owner="new", timeout_sec=0.2, duration_sec=1.0) as new_h:
        assert new_h.is_valid
        proceed_old.set()
        await holder_task
        assert new_h.is_valid


def test_sanitizer_reporting_formatting_helpers_full_coverage() -> None:
    from datetime import datetime, timezone

    ref = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    ref_naive = datetime(2026, 12, 1, 12, 0, 0)

    # format_human_utc: None/empty, datetime (naive & aware), ISO str valid/invalid, non-str/dt, future/sec/min/hr/day
    assert sanitizer.format_human_utc(None, now=ref) == "N/A"
    assert sanitizer.format_human_utc("", now=ref) == "N/A"
    assert sanitizer.format_human_utc("not-a-timestamp", now=ref) == "not-a-timestamp"
    assert sanitizer.format_human_utc(12345, now=ref) == "12345"
    assert sanitizer.format_human_utc(datetime(2026, 12, 1, 13, 0, 0, tzinfo=timezone.utc), now=ref) == (
        "01 Dec 2026, 13:00 UTC"
    )
    assert sanitizer.format_human_utc(datetime(2026, 12, 1, 11, 59, 45), now=ref_naive) == (
        "01 Dec 2026, 11:59 UTC (just now)"
    )
    assert sanitizer.format_human_utc("2026-12-01T11:45:00Z", now=ref) == "01 Dec 2026, 11:45 UTC (15m ago)"
    assert sanitizer.format_human_utc("2026-12-01T09:00:00+00:00", now=ref) == "01 Dec 2026, 09:00 UTC (3h ago)"
    assert sanitizer.format_human_utc("2026-11-12T01:00:15.011713+00:00", now=ref) == (
        "12 Nov 2026, 01:00 UTC (19d ago)"
    )
    assert "UTC" in sanitizer.format_human_utc("2026-11-12T01:00:15Z")

    # format_signed_usd: positive, zero, negative, None, invalid, NaN/inf
    assert sanitizer.format_signed_usd(0.0) == "+$0.00"
    assert sanitizer.format_signed_usd(None) == "+$0.00"
    assert sanitizer.format_signed_usd(1234.5) == "+$1,234.50"
    assert sanitizer.format_signed_usd(-42.1) == "-$42.10"
    assert sanitizer.format_signed_usd("bad") == "$0.00"
    assert sanitizer.format_signed_usd(float("nan")) == "$0.00"

    # format_instrument_price: None, invalid, NaN, index/commodity/crypto, JPY, standard FX
    assert sanitizer.format_instrument_price("US500", None) == "-"
    assert sanitizer.format_instrument_price("US500", "n/a") == "n/a"
    assert sanitizer.format_instrument_price("US500", float("inf")) == "-"
    assert sanitizer.format_instrument_price("US500", 7203.129892) == "7,203.13"
    assert sanitizer.format_instrument_price("XTIUSD", 78.725504) == "78.73"
    assert sanitizer.format_instrument_price("BTCUSD", 96123.456) == "96,123.46"
    assert sanitizer.format_instrument_price("USDJPY", 154.1234) == "154.123"
    assert sanitizer.format_instrument_price("EURUSD", 1.084561) == "1.08456"

    # format_grouped_universe: all 4 groups, blanks ignored, and partial/empty lists
    full = sanitizer.format_grouped_universe(["", "US500", "XAUUSD", "BTCUSD", "EURUSD"])
    assert "Indices (1):" in full
    assert "Metals &amp; Energy (1):" in full
    assert "Crypto (1):" in full
    assert "FX (1):" in full
    assert sanitizer.format_grouped_universe([]) == ""
    assert sanitizer.format_grouped_universe(["US500"]) == "<b>Indices (1):</b> US500"
    assert sanitizer.format_grouped_universe(["EURUSD"]) == "<b>FX (1):</b> EURUSD"
