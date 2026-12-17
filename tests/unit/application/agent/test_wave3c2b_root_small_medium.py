"""Full statement and branch coverage tests for Group B root agent modules."""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.application.agent import (
    chat_agent,
    chat_compaction,
    empty_response_guard,
    error_classifier,
    estop,
    moa_trace,
    readonly_replay_cache,
    repetition_guard,
    scratchpad_guard,
    state_rewind,
    turn_stop_gates,
)
from monika.core.errors.taxonomy import FailoverReason


# ---------------------------------------------------------------------------
# chat_agent.py
# ---------------------------------------------------------------------------


def test_chat_agent_facade_setattr(monkeypatch: pytest.MonkeyPatch) -> None:
    def sentinel(*_a, **_kw) -> str:
        return "sentinel"

    orig_chat_attr = getattr(sys.modules["monika.application.agent.chat"], "get_session", None)
    orig_coord_attr = getattr(sys.modules["monika.application.agent.chat.coordinator"], "get_session", None)
    try:
        chat_agent.other_custom_attr = 123
        assert chat_agent.other_custom_attr == 123
        chat_agent.get_session = sentinel
        assert getattr(sys.modules["monika.application.agent.chat"], "get_session") is sentinel
        assert getattr(sys.modules["monika.application.agent.chat.coordinator"], "get_session") is sentinel

        # Branch where submodules are absent from sys.modules
        saved_chat = sys.modules.pop("monika.application.agent.chat", None)
        saved_coord = sys.modules.pop("monika.application.agent.chat.coordinator", None)
        try:
            chat_agent.get_session = orig_chat_attr
        finally:
            if saved_chat is not None:
                sys.modules["monika.application.agent.chat"] = saved_chat
            if saved_coord is not None:
                sys.modules["monika.application.agent.chat.coordinator"] = saved_coord
    finally:
        if orig_chat_attr is not None:
            setattr(sys.modules["monika.application.agent.chat"], "get_session", orig_chat_attr)
        if orig_coord_attr is not None:
            setattr(sys.modules["monika.application.agent.chat.coordinator"], "get_session", orig_coord_attr)
        if hasattr(chat_agent, "other_custom_attr"):
            delattr(chat_agent, "other_custom_attr")


# ---------------------------------------------------------------------------
# estop.py
# ---------------------------------------------------------------------------


def test_estop_facade_setattr_and_delattr() -> None:
    import monika.core.security.estop as core_estop

    orig_fn = core_estop.is_estop_active
    try:
        estop.custom_unforwarded = "abc"
        assert estop.custom_unforwarded == "abc"
        del estop.custom_unforwarded

        estop.is_estop_active = lambda: False
        assert core_estop.is_estop_active() is False
        del estop.is_estop_active
    finally:
        core_estop.is_estop_active = orig_fn
        estop.is_estop_active = orig_fn


# ---------------------------------------------------------------------------
# chat_compaction.py
# ---------------------------------------------------------------------------


def test_chat_compaction_all_branches() -> None:
    c = chat_compaction.ChatMicroCompactor(max_history_tokens=100, evict_older_turns=True)
    short = [{"role": "user", "content": "hi"}]
    assert c.compact_history(short) is short

    small = [{"role": "user", "content": "ok"}, {"role": "assistant", "content": "ok"}] * 3
    assert c.compact_history(small) is small

    # Active eviction with assistant messages <= 50 tokens (compacted_any=False)
    # Use user message long enough to exceed threshold (65 tokens ~ 260 chars), short assistant msgs
    msgs_no_compact = [
        {"role": "user", "content": "u " * 160},
        {"role": "assistant", "content": "short"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "short2"},
        {"role": "user", "content": "u3"},
        {"role": "assistant", "content": "short3"},
    ]
    res_no = c.compact_history(msgs_no_compact)
    assert len(res_no) == 6

    # Append-only mode: already has summary boundary, no >50 tok assistant, WITH >50 tok assistant (user-ended & assistant-ended), and _summarize_assistant non-matching line + short summary
    c_append = chat_compaction.ChatMicroCompactor(max_history_tokens=100, evict_older_turns=False)
    already_bounded = list(msgs_no_compact) + [{"role": "system", "content": "x", "_summary_boundary": True}]
    assert len(c_append.compact_history(already_bounded)) == len(already_bounded)
    assert len(c_append.compact_history(msgs_no_compact)) == 6

    long_asst = "buy EURUSD at 1.1000 support resistance " * 15
    msgs_asst_tail = [
        {"role": "user", "content": "u1 " * 120},
        {"role": "assistant", "content": long_asst},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "u3"},
        {"role": "assistant", "content": long_asst},
    ]
    res_asst = c_append.compact_history(msgs_asst_tail)
    assert res_asst[-1]["role"] == "system" and res_asst[-1]["_summary_boundary"] is True

    msgs_user_tail = msgs_asst_tail + [{"role": "user", "content": "next?"}]
    res_user = c_append.compact_history(msgs_user_tail)
    assert res_user[-1]["role"] == "assistant" and res_user[-1]["_summary_boundary"] is True

    long_summary = c_append._summarize_assistant(
        "\n\nunrelated filler line\n"
        + "\n".join(
            f"Line {i}: buy EURUSD at 1.{1000 + i} support resistance institutional breakout confirmation"
            for i in range(6)
        )
    )
    assert long_summary.endswith("...")
    assert len(long_summary) <= 304
    assert c_append._summarize_assistant("buy EURUSD at 1.1234") == "buy EURUSD at 1.1234"


# ---------------------------------------------------------------------------
# empty_response_guard.py
# ---------------------------------------------------------------------------


def test_empty_response_guard_all_branches() -> None:
    g = empty_response_guard.EmptyResponseGuard()
    assert g.is_empty_response(None) is True
    assert g.is_empty_response("   ", token_count=0) is True
    assert g.is_empty_response("   ", token_count=5) is True
    assert g.is_empty_response("ok", token_count=1) is False

    a2 = g.get_recovery_ladder_action("p", "m", 1, raw_response="<think>partial")
    assert a2.step == 2 and a2.action_type == "close_reasoning"
    assert g.get_recovery_ladder_action("p", "m", 1).step == 1
    assert g.get_recovery_ladder_action("p", "m", 2).step == 3
    assert g.get_recovery_ladder_action("p", "m", 3).step == 4
    assert g.get_recovery_ladder_action("p", "m", 4).step == 5
    assert g.get_recovery_ladder_action("p", "m", 5).step == 6
    assert g.get_recovery_ladder_action("p", "m", 6).step == 7


# ---------------------------------------------------------------------------
# error_classifier.py
# ---------------------------------------------------------------------------


class _HttpErr(Exception):
    def __init__(self, msg: str, status_code: int | None = None) -> None:
        super().__init__(msg)
        self.status_code = status_code


def test_error_classifier_all_branches() -> None:
    none_exc = getattr(SimpleNamespace(x=None), "x")
    assert error_classifier.classify_api_error(none_exc).reason == FailoverReason.UNKNOWN
    assert (
        error_classifier.classify_api_error(RuntimeError("market closed today")).reason == FailoverReason.MARKET_CLOSED
    )
    assert (
        error_classifier.classify_api_error(RuntimeError("invalid thinking_signature")).reason
        == FailoverReason.THINKING_SIGNATURE
    )
    assert (
        error_classifier.classify_api_error(RuntimeError("conversation roles must alternate")).reason
        == FailoverReason.ROLE_ALTERNATION
    )
    assert (
        error_classifier.classify_api_error(RuntimeError("insufficient_quota billing")).reason == FailoverReason.BILLING
    )
    assert error_classifier.classify_api_error(RuntimeError("rate_limit_exceeded")).reason == FailoverReason.RATE_LIMIT
    assert (
        error_classifier.classify_api_error(_HttpErr("cloudflare blocked", 403)).reason
        == FailoverReason.UPSTREAM_BLOCKED
    )
    assert error_classifier.classify_api_error(_HttpErr("bad api key", 401)).reason == FailoverReason.AUTH_PERMANENT
    assert error_classifier.classify_api_error(TimeoutError()).reason == FailoverReason.TIMEOUT
    assert error_classifier.classify_api_error(RuntimeError("request timed out")).reason == FailoverReason.TIMEOUT
    assert error_classifier.classify_api_error(_HttpErr("overload", 529)).reason == FailoverReason.OVERLOADED
    assert error_classifier.classify_api_error(_HttpErr("internal", 500)).reason == FailoverReason.SERVER_ERROR
    assert (
        error_classifier.classify_api_error(RuntimeError("SSL certificate verify failed")).reason
        == FailoverReason.SSL_CERT_VERIFICATION
    )
    assert error_classifier.classify_api_error(RuntimeError("weird unknown glitch")).reason == FailoverReason.UNKNOWN


# ---------------------------------------------------------------------------
# moa_trace.py
# ---------------------------------------------------------------------------


def test_moa_trace_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(moa_trace, "DEFAULT_MOA_TRACE_DIR", tmp_path / "default_moa")
    assert moa_trace._sanitize_session_id(None) == "default_session"
    assert moa_trace.get_moa_trace_dir(None) == tmp_path / "default_moa"

    assert moa_trace.get_trace_history("missing_sess", trace_dir=tmp_path) == []

    p = moa_trace.save_moa_turn(
        session_id="sess:1",
        preset_name="fast",
        proposer_traces=[{"cost_usd": None}, {"cost_usd": 0.01}],
        aggregator_trace={"cost_usd": None},
        user_prompt="hi",
        total_latency_ms=12.3,
        trace_dir=tmp_path,
    )
    assert p is not None and p.exists()
    # Add blank line + another valid record to test `if line:` false branch
    with open(p, "a", encoding="utf-8") as fh:
        fh.write("\n")
    moa_trace.save_moa_turn(
        session_id="sess:1",
        preset_name="fast",
        proposer_traces=[],
        aggregator_trace={"cost_usd": 0.02},
        user_prompt="hi2",
        total_latency_ms=10.0,
        trace_dir=tmp_path,
    )
    hist = moa_trace.get_trace_history("sess:1", trace_dir=tmp_path)
    assert len(hist) == 2

    # Save I/O failure branch
    monkeypatch.setattr(moa_trace, "get_moa_trace_dir", lambda *_a: (_ for _ in ()).throw(OSError("ro")))
    assert (
        moa_trace.save_moa_turn(
            session_id="s",
            preset_name="p",
            proposer_traces=[],
            aggregator_trace={},
            user_prompt="u",
            total_latency_ms=1.0,
        )
        is None
    )

    # Read I/O / JSON failure branch
    monkeypatch.setattr(moa_trace, "get_moa_trace_dir", lambda *_a: tmp_path)
    p.write_text("{bad json\n", encoding="utf-8")
    assert moa_trace.get_trace_history("sess:1", trace_dir=tmp_path) == []


# ---------------------------------------------------------------------------
# readonly_replay_cache.py
# ---------------------------------------------------------------------------


def test_readonly_replay_cache_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = readonly_replay_cache.CacheEntry(result="x", created_at=time.time() - 10.0, ttl_seconds=1.0)
    assert entry.is_expired is True

    # get_instance / reset error suppression branches
    readonly_replay_cache.ReadOnlyReplayCache.reset()
    monkeypatch.setattr(
        "monika.core.primitives.compaction.get_compaction_registry",
        lambda: (_ for _ in ()).throw(RuntimeError("reg fail")),
    )
    inst = readonly_replay_cache.ReadOnlyReplayCache.get_instance()
    assert isinstance(inst, readonly_replay_cache.ReadOnlyReplayCache)
    readonly_replay_cache.ReadOnlyReplayCache.reset()

    # _make_key json.dumps failure fallback
    c = readonly_replay_cache.ReadOnlyReplayCache(default_ttl_seconds=60.0, maxsize=2)
    monkeypatch.setattr(readonly_replay_cache.json, "dumps", lambda *_a, **_kw: (_ for _ in ()).throw(TypeError("no")))
    key = c._make_key("Tool", {"a": 1})
    assert key.startswith("tool:")

    # invalidate specific tool & compact tier 2 above maxsize//2
    c.put("get_quote", {"s": "EURUSD"}, {"bid": 1.1})
    c.put("get_quote", {"s": "XAUUSD"}, {"bid": 2600})
    assert c.compact(tier=2) >= 2
    c.put("get_quote", {"s": "GBPUSD"}, {"bid": 1.3})
    assert c.invalidate("get_quote") == 1


# ---------------------------------------------------------------------------
# repetition_guard.py
# ---------------------------------------------------------------------------


def test_repetition_guard_all_branches() -> None:
    assert repetition_guard.is_repetition_dominated(getattr(SimpleNamespace(x=123), "x")) is False
    # Fast-path line repetition dominance (>= 5 repeats covering >= 50% of >= 400 chars)
    line = "A" * 100
    assert repetition_guard.is_repetition_dominated("\n".join([line] * 5)) is True

    # Runaway repetition with varied lines (>50% distinct -> False) vs few lines (<5 -> True)
    block60 = "X" * 60
    varied_lines = "\n".join(f"{block60}_{i}" for i in range(8))
    assert repetition_guard.is_runaway_repetition(varied_lines) is False

    # Transcript sanitization branches
    assert repetition_guard.sanitize_repetition_in_transcript([], "hi") == []
    non_loop = [{"role": "assistant", "content": "ok"}]
    assert repetition_guard.sanitize_repetition_in_transcript(non_loop, "short") == non_loop
    user_last = [{"role": "user", "content": "u"}]
    loop_text = "R" * 450
    assert repetition_guard.sanitize_repetition_in_transcript(user_last, loop_text)[0]["content"] == "u"


# ---------------------------------------------------------------------------
# scratchpad_guard.py
# ---------------------------------------------------------------------------


def test_scratchpad_guard_all_branches() -> None:
    g = scratchpad_guard.scratchpad_guard
    assert g.has_incomplete_scratchpad("") is False
    assert g.has_incomplete_scratchpad("<think>open") is True
    assert g.extract_reasoning_and_content("") == (None, "", False)
    assert g.extract_reasoning_and_content("<think>abc</think>hello") == ("abc", "hello", False)
    assert g.close_dangling_scratchpad("") == ""
    assert "<REASONING_SCRATCHPAD>" in g.close_dangling_scratchpad(
        "<REASONING_SCRATCHPAD>wip"
    ) or "</REASONING_SCRATCHPAD>" in g.close_dangling_scratchpad("<REASONING_SCRATCHPAD>wip")


# ---------------------------------------------------------------------------
# state_rewind.py
# ---------------------------------------------------------------------------


def test_state_rewind_all_branches() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE session_messages (row_id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, turn_ordinal INTEGER, created_at TEXT, carrier_marker TEXT)"
        )
        conn.execute(
            "CREATE TABLE tool_records (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, turn_ordinal INTEGER, has_side_effects INTEGER)"
        )

        class _FakeDb:
            def __init__(self, c: sqlite3.Connection) -> None:
                self._conn = c
                self.messages: list[dict] = []

            def get_connection(self) -> sqlite3.Connection:
                return self._conn

            def get_messages(self, _session_id: str) -> list[dict]:
                return list(self.messages)

            def has_financial_side_effects(self, session_id: str, min_turn_ordinal: int) -> bool:
                cur = self._conn.execute(
                    "SELECT COUNT(*) FROM tool_records WHERE session_id = ? AND turn_ordinal >= ? AND has_side_effects = 1",
                    (session_id, min_turn_ordinal),
                )
                return bool(cur.fetchone()[0])

            def mark_messages_carrier(self, session_id: str, min_turn_ordinal: int, carrier_marker: str) -> int:
                cur = self._conn.execute(
                    "UPDATE session_messages SET carrier_marker = ? WHERE session_id = ? AND turn_ordinal >= ?",
                    (carrier_marker, session_id, min_turn_ordinal),
                )
                self._conn.commit()
                return int(cur.rowcount or 0)

            def delete_messages_from_row(self, session_id: str, min_row_id: int) -> int:
                cur = self._conn.execute(
                    "DELETE FROM session_messages WHERE session_id = ? AND row_id >= ?",
                    (session_id, min_row_id),
                )
                self._conn.commit()
                return int(cur.rowcount or 0)

            def insert_system_message(
                self,
                session_id: str,
                content: str,
                turn_ordinal: int,
                created_at: float | None = None,
            ) -> int:
                del created_at
                cur = self._conn.execute(
                    "INSERT INTO session_messages (row_id, session_id, role, content, turn_ordinal) VALUES (?, ?, 'system', ?, ?)",
                    (abs(hash(content)) % 100000 + 200, session_id, content, turn_ordinal),
                )
                self._conn.commit()
                return int(cur.lastrowid or 0)

        db = _FakeDb(conn)
        mgr = state_rewind.StateRewindManager(db)

        # Empty history -> RewindTargetUnavailableError
        with pytest.raises(state_rewind.RewindTargetUnavailableError):
            mgr.rewind_session("s1")

        # Concurrency conflict
        db.messages = [{"row_id": 1, "role": "user", "content": "hi", "turn_ordinal": 1}]
        with pytest.raises(state_rewind.ConcurrencyConflictError):
            mgr.rewind_session("s1", expected_active_ids=[999])

        # Non-financial rewind with composite carrier summary preserved + positive ordinal
        summary_msg = "[Summary of earlier conversation (2 turns compacted)]:\nPrior context\n\nNew prompt"
        conn.execute(
            "INSERT INTO session_messages (row_id, session_id, role, content, turn_ordinal) VALUES (1, 's1', 'user', ?, 1)",
            (summary_msg,),
        )
        conn.execute(
            "INSERT INTO session_messages (row_id, session_id, role, content, turn_ordinal) VALUES (2, 's1', 'assistant', 'ans', 1)"
        )
        conn.commit()
        db.messages = [
            {"row_id": 1, "role": "user", "content": summary_msg, "turn_ordinal": 1},
            {"row_id": 2, "role": "assistant", "content": "ans", "turn_ordinal": 1},
        ]
        out_clean = mgr.rewind_session("s1", user_ordinal=0, expected_active_ids=[1, 2])
        assert out_clean.carrier_side_effect_persisted is False
        assert out_clean.undone_count == 2
        assert out_clean.active_prefix and out_clean.active_prefix[-1]["role"] == "system"

        # Non-financial rewind WITHOUT carrier summary
        conn.execute(
            "INSERT INTO session_messages (row_id, session_id, role, content, turn_ordinal) VALUES (99, 's1', 'user', 'plain turn', 1)"
        )
        conn.commit()
        db.messages = [{"row_id": 99, "role": "user", "content": "plain turn", "turn_ordinal": 1}]
        out_plain = mgr.rewind_session("s1", user_ordinal=0)
        assert out_plain.carrier_side_effect_persisted is False and out_plain.active_prefix == []

        # Financial side-effects rewind (negative ordinal) -> sets carrier_marker
        conn.execute(
            "INSERT INTO session_messages (row_id, session_id, role, content, turn_ordinal) VALUES (10, 's1', 'user', 'buy', 2)"
        )
        conn.execute("INSERT INTO tool_records (session_id, turn_ordinal, has_side_effects) VALUES ('s1', 2, 1)")
        conn.commit()
        db.messages = [{"row_id": 10, "role": "user", "content": "buy", "turn_ordinal": 2}]
        out_fin = mgr.rewind_session("s1", user_ordinal=-1)
        assert out_fin.carrier_side_effect_persisted is True
        marker = conn.execute("SELECT carrier_marker FROM session_messages WHERE row_id = 10").fetchone()[0]
        assert marker == state_rewind.CARRIER_SIDE_EFFECT_PERSISTED
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# turn_stop_gates.py
# ---------------------------------------------------------------------------


def test_turn_stop_gates_all_branches() -> None:
    ctx_empty = turn_stop_gates.StopGateContext(turn_id="t1")
    assert turn_stop_gates.apply_stop_gates("", ctx_empty) == (True, None)

    # Missing entry/SL
    ctx_missing = turn_stop_gates.StopGateContext(
        turn_id="t2", proposed_actions=[{"action": "buy", "symbol": "EURUSD"}]
    )
    ok, msg = turn_stop_gates.apply_stop_gates("done", ctx_missing)
    assert not ok and "missing required entry" in (msg or "")

    # Unparseable price/SL
    ctx_bad = turn_stop_gates.StopGateContext(
        turn_id="t3", proposed_actions=[{"action": "buy", "symbol": "EURUSD", "entry_price": "abc", "sl": "1.0"}]
    )
    ok, msg = turn_stop_gates.apply_stop_gates("done", ctx_bad)
    assert not ok and "unparseable" in (msg or "")

    # Non-positive entry/SL
    ctx_nonpos = turn_stop_gates.StopGateContext(
        turn_id="t4", proposed_actions=[{"action": "buy", "symbol": "EURUSD", "entry_price": -1.0, "sl": 1.0}]
    )
    ok, msg = turn_stop_gates.apply_stop_gates("done", ctx_nonpos)
    assert not ok and "non-positive" in (msg or "")

    # Equal entry & SL (zero distance)
    ctx_eq = turn_stop_gates.StopGateContext(
        turn_id="t5", proposed_actions=[{"action": "buy", "symbol": "EURUSD", "entry_price": 1.1, "sl": 1.1}]
    )
    ok, msg = turn_stop_gates.apply_stop_gates("done", ctx_eq)
    assert not ok and "invalid SL distance" in (msg or "")

    # SELL with SL <= entry
    ctx_sell_bad = turn_stop_gates.StopGateContext(
        turn_id="t6", proposed_actions=[{"action": "sell", "symbol": "EURUSD", "entry_price": 1.1, "sl": 1.05}]
    )
    ok, msg = turn_stop_gates.apply_stop_gates("done", ctx_sell_bad)
    assert not ok and "below or at entry" in (msg or "")
