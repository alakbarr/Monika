"""Full statement and branch coverage tests for chat __init__, constants, pending_actions, history, action_state, and action_execution."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent import chat as chat_pkg
from monika.application.agent.chat import action_execution, action_state, constants, history
from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.chat.pending_actions import PendingAction


class _TxCtx:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *_a):
        return False


def _make_agent(monkeypatch: pytest.MonkeyPatch, *, is_admin: bool = True, exec_svc=None) -> ChatAgent:
    fake_client = SimpleNamespace(model_name="fake-model", provider_name="fake", generate=AsyncMock(return_value="ok"))
    fake_runtime = SimpleNamespace(
        get_client_for_task=lambda *_a, **_kw: fake_client,
        record_trade_to_workspace=AsyncMock(
            return_value=SimpleNamespace(obsidian_path="obs.md", excel_path="book.xlsx")
        ),
        initialize_mcp_servers=AsyncMock(),
    )
    fake_store = SimpleNamespace(
        open_tx=lambda: _TxCtx(),
        save_conversation_message=AsyncMock(),
        purge_conversation_messages=AsyncMock(return_value=2),
        mark_session_wal_closed=AsyncMock(),
        list_recent_conversation_messages=AsyncMock(return_value=[]),
        upsert_pending_action=AsyncMock(),
        delete_pending_action=AsyncMock(return_value=1),
        get_pending_action_payload=AsyncMock(return_value=None),
        log_activity=AsyncMock(),
    )
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _cls: fake_store if name == "agent_chat_store" else fake_runtime,
    )
    return ChatAgent(
        settings={"paper_trading": {"enabled": True}},
        user_id=123,
        is_admin=is_admin,
        execution_service=exec_svc,
    )


# ---------------------------------------------------------------------------
# __init__.py, constants.py, pending_actions.py
# ---------------------------------------------------------------------------


def test_chat_init_constants_and_pending_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_store = SimpleNamespace(open_tx=lambda: _TxCtx())
    fake_runtime = SimpleNamespace(get_client_for_task=lambda *_a, **_kw: "cli")
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _cls: fake_store if name == "agent_chat_store" else fake_runtime,
    )
    assert chat_pkg.get_session() is not None
    assert chat_pkg.get_client_for_task("chat_telegram") == "cli"

    assert constants._sanitize_chat_format("") == ""
    assert constants._sanitize_chat_format("# Title\nBody", interface="web") == "# Title\nBody"
    assert constants._sanitize_chat_format("# Title\nBody", interface="telegram") == "*Title*\nBody"

    monkeypatch.setattr(
        "monika.core.streaming.stream_scrubber.StatefulStreamScrubber",
        lambda: (_ for _ in ()).throw(RuntimeError("scrub")),
    )
    monkeypatch.setattr(
        "monika.core.streaming.sanitizer.strip_emojis_and_emoticons",
        lambda _t: (_ for _ in ()).throw(RuntimeError("emoji")),
    )
    assert constants._sanitize_chat_format("# Heading", interface="telegram") == "*Heading*"

    pa = PendingAction("a1", "place_order", {"symbol": "EURUSD"}, "desc")
    d = pa.to_dict()
    assert pa.is_expired() is False
    restored = PendingAction.from_dict(d)
    assert restored.action_id == "a1"
    # Invalid ISO dates suppressed cleanly
    bad_d = dict(d, created_at="bad-iso", expires_at="bad-iso")
    restored_bad = PendingAction.from_dict(bad_d)
    assert restored_bad.action_id == "a1"
    # Missing created_at / expires_at
    restored_min = PendingAction.from_dict({"action_id": "a2", "action_type": "pause"})
    assert restored_min.action_id == "a2"


# ---------------------------------------------------------------------------
# history.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_history_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _make_agent(monkeypatch)
    assert history.get_session() is not None

    now = datetime.now(timezone.utc)
    naive_recent = (now - timedelta(minutes=5)).replace(tzinfo=None)
    too_old = now - timedelta(hours=100)
    rows = [
        SimpleNamespace(timestamp=naive_recent, role="user", message="   "),
        SimpleNamespace(timestamp=None, role="assistant", message="hi\n\n_[model | 1 in, 2 out]_"),
        SimpleNamespace(timestamp=naive_recent, role="user", message="hello"),
        SimpleNamespace(timestamp=too_old, role="user", message="stale"),
    ]
    store = SimpleNamespace(
        open_tx=lambda: _TxCtx(),
        list_recent_conversation_messages=AsyncMock(return_value=rows),
        save_conversation_message=AsyncMock(),
        purge_conversation_messages=AsyncMock(return_value=3),
        mark_session_wal_closed=AsyncMock(),
    )
    monkeypatch.setattr(history, "_get_chat_store", lambda: store)

    msgs = await agent._load_history(object(), session_id="s1")
    assert len(msgs) == 2 and msgs[-1]["role"] == "assistant"

    # MAX_HISTORY_CHARS truncation break
    monkeypatch.setattr(history, "MAX_HISTORY_CHARS", 1)
    assert await agent._load_history(object()) == []
    monkeypatch.setattr(history, "MAX_HISTORY_CHARS", 32000)

    # _close_durable_failed_turn: last role user -> saves boundary; non-user -> no save; exception -> swallowed
    store.list_recent_conversation_messages = AsyncMock(
        return_value=[SimpleNamespace(timestamp=now, role="user", message="u1")]
    )
    await agent._close_durable_failed_turn(session_id="s1", reason="aborted")
    store.save_conversation_message.assert_awaited_once()

    store.save_conversation_message.reset_mock()
    store.list_recent_conversation_messages = AsyncMock(
        return_value=[SimpleNamespace(timestamp=now, role="assistant", message="a1")]
    )
    await agent._close_durable_failed_turn(session_id="s1")
    store.save_conversation_message.assert_not_awaited()

    store.list_recent_conversation_messages = AsyncMock(side_effect=RuntimeError("db err"))
    await agent._close_durable_failed_turn(session_id="s1")

    # _save_message exception swallowed
    store.save_conversation_message = AsyncMock(side_effect=RuntimeError("save err"))
    await agent._save_message(object(), "user", "hi")

    # reset_session: hard_delete=False + DB err + WAL err
    assert await agent.reset_session(hard_delete=False) == 0
    store.purge_conversation_messages = AsyncMock(side_effect=RuntimeError("purge err"))
    store.mark_session_wal_closed = AsyncMock(side_effect=RuntimeError("wal err"))
    assert await agent.reset_session(hard_delete=True) == 0


# ---------------------------------------------------------------------------
# action_state.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_action_state_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _make_agent(monkeypatch, is_admin=True)
    assert action_state.get_session() is not None

    # Session approvals
    assert agent.is_symbol_session_approved("") is False
    assert agent.is_symbol_session_approved("EURUSD") is False
    agent.add_session_approval("EUR/USD")
    assert agent.is_symbol_session_approved("EURUSD") is True
    agent._session_approvals["EURUSD"] = datetime.now(timezone.utc) - timedelta(seconds=10)
    assert agent.is_symbol_session_approved("EURUSD") is False

    # Persisted pending action & restore
    pa = PendingAction("id1", "place_order", {"symbol": "XAUUSD"}, "buy gold")
    await agent._persist_pending_action(pa)
    assert pa.is_persisted is True

    store_err = SimpleNamespace(
        open_tx=lambda: _TxCtx(),
        upsert_pending_action=AsyncMock(side_effect=RuntimeError("db")),
        delete_pending_action=AsyncMock(side_effect=RuntimeError("db")),
        get_pending_action_payload=AsyncMock(side_effect=RuntimeError("db")),
        log_activity=AsyncMock(),
    )
    monkeypatch.setattr(action_state, "_get_chat_store", lambda: store_err)
    await agent._persist_pending_action(pa)
    await agent._delete_persisted_pending_action("id1")
    assert await agent._claim_persisted_pending_action("id1") is False
    assert await agent.get_pending_action("missing") is None

    # Restore valid vs expired from DB
    pa_fresh = PendingAction("fresh1", "pause_trading", {"symbol": "EURUSD"}, "pause")
    pa_exp = PendingAction("exp1", "pause_trading", {}, "pause")
    pa_exp.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    store_ok = SimpleNamespace(
        open_tx=lambda: _TxCtx(),
        upsert_pending_action=AsyncMock(),
        delete_pending_action=AsyncMock(return_value=1),
        get_pending_action_payload=AsyncMock(
            side_effect=[json.dumps(pa_fresh.to_dict()), json.dumps(pa_exp.to_dict()), None]
        ),
        log_activity=AsyncMock(),
    )
    monkeypatch.setattr(action_state, "_get_chat_store", lambda: store_ok)
    got_fresh = await agent.get_pending_action("fresh1")
    assert got_fresh is not None and agent.has_pending_action_in_memory("fresh1")
    assert await agent.get_pending_action("exp1") is None

    # expire_pending_action
    assert await agent.expire_pending_action("nope") is None
    assert await agent.expire_pending_action("fresh1") is got_fresh

    # approve_for_session: missing, fail, success with symbol
    assert (await agent.approve_for_session("missing"))[0] is False
    pa_fail = PendingAction("fail1", "pause_trading", {"symbol": "EURUSD"}, "pause")
    agent._pending_actions["fail1"] = pa_fail
    agent._execute_action = AsyncMock(return_value="[GAGAL] failed")
    assert (await agent.approve_for_session("fail1"))[0] is False
    pa_sym = PendingAction("sym1", "pause_trading", {"symbol": "EURUSD"}, "pause", is_persisted=True)
    agent._pending_actions["sym1"] = pa_sym
    agent._execute_action = AsyncMock(return_value="[OK] done")
    ok, msg = await agent.approve_for_session("sym1")
    assert ok is True and "Izin Sesi Aktif" in msg

    # confirm_action edge branches: missing, expired, persisted claim false, memory race, execution exception
    assert (await agent.confirm_action("totally_missing_id"))[0] is False
    pa_exp_mem = PendingAction("expm", "pause_trading", {}, "p")
    pa_exp_mem.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    agent._pending_actions["expm"] = pa_exp_mem
    assert (await agent.confirm_action("expm"))[0] is False

    store_ok.delete_pending_action = AsyncMock(return_value=0)
    agent._pending_actions["p2"] = PendingAction("p2", "pause_trading", {}, "p", is_persisted=True)
    assert (await agent.confirm_action("p2"))[0] is False

    # Memory race: get_pending_action returns object not in _pending_actions
    with monkeypatch.context() as m:
        m.setattr(agent, "get_pending_action", AsyncMock(return_value=PendingAction("race", "pause_trading", {}, "p")))
        assert (await agent.confirm_action("race"))[0] is False

    agent._pending_actions["boom"] = PendingAction("boom", "pause_trading", {}, "p")
    agent._execute_action = AsyncMock(side_effect=RuntimeError("exec crash"))
    assert (await agent.confirm_action("boom"))[0] is False

    # Denial breaker & reject_action
    assert agent.is_proposals_paused() is False
    assert (await agent.reject_action("nope")) == "Action not found."
    agent.record_denial()
    agent.record_denial()
    tripped, _ = agent.record_denial()
    assert tripped and agent.is_proposals_paused()
    agent.resume_proposals()
    for i in range(3):
        aid = f"rej{i}"
        agent._pending_actions[aid] = PendingAction(aid, "pause_trading", {}, f"d{i}")
        await agent.reject_action(aid)
    assert agent.is_proposals_paused() is True
    assert agent._create_pending_action({"action_type": "pause_trading", "params": {}}) is None
    agent.resume_proposals()

    # _create_pending_action: unknown + all formatting types + guardrail reject
    assert agent._create_pending_action({"action_type": "bogus"}) is None
    for act_type, params in (
        ("db_mutation", {"table_name": "t", "operation": "update", "target_id": 1, "data": {"a": 1}}),
        ("close_all_positions", {"filter": "profit"}),
        ("bulk_breakeven", {"symbol": "EURUSD"}),
        ("cancel_stale_pending_orders", {"max_age_hours": 12}),
        ("set_trailing_stop", {"symbol": "EURUSD", "trailing_pips": 20}),
        ("update_config", {"key": "k", "value": "v"}),
        ("update_user_preference", {"category": "risk", "key": "k", "value": "v"}),
        ("execute_terminal_command", {"command": "ls"}),
        ("desktop_gui_action", {"action": "click"}),
        ("mcp_write", {"tool_name": "mcp_fs_write", "args": {"path": "x"}}),
        ("file_write", {"tool_name": "write_file", "args": {"path": "x"}}),
        ("partial_close_and_breakeven", {"ticket": 1, "volume": 0.1}),
    ):
        assert agent._create_pending_action({"action_type": act_type, "params": params}) is not None

    # Non-admin mcp_write / file_write / exit_plan_mode rejected
    agent_non_admin = _make_agent(monkeypatch, is_admin=False)
    assert agent_non_admin._create_pending_action({"action_type": "mcp_write", "params": {}}) is None
    assert agent_non_admin._create_pending_action({"action_type": "file_write", "params": {}}) is None
    assert agent_non_admin._create_pending_action({"action_type": "exit_plan_mode", "params": {}}) is None
    assert await agent.get_pending_action("still_missing") is None

    # Guardrail reject
    monkeypatch.setattr(
        agent.guardrail_controller,
        "validate_tool_call",
        lambda **_kw: SimpleNamespace(allowed=False, guard_name="g", reason="blocked"),
    )
    assert agent._create_pending_action({"action_type": "pause_trading", "params": {}}) is None


# ---------------------------------------------------------------------------
# action_execution.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_action_execution_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    mt5_mock = SimpleNamespace(
        cancel_order=AsyncMock(return_value=True),
        get_open_positions=AsyncMock(return_value=[SimpleNamespace(ticket=42, price_open=1.2345)]),
    )
    exec_svc = SimpleNamespace(
        _get_current_price=AsyncMock(return_value=(1.1000, False, None)),
        execute_analysis=AsyncMock(
            return_value=SimpleNamespace(
                executed=True,
                symbol="EURUSD",
                decision="buy",
                executed_lots=0.1,
                executed_price=1.1000,
                mt5_ticket=101,
                risk_rejection_reasons=[],
                mt5_error=None,
            )
        ),
        close_position_by_ticket=AsyncMock(return_value={"success": True, "profit": 10.0, "price": 1.11}),
        close_positions_batch=AsyncMock(return_value={"closed_count": 1, "failed_count": 0, "closed_tickets": [1]}),
        kill_switch=AsyncMock(return_value={"closed": 1}),
        modify_position_sl_tp=AsyncMock(return_value={"success": True}),
        apply_immediate_breakeven=AsyncMock(
            return_value={"message": "Secured", "updated_count": 1, "skipped_count": 0}
        ),
        mt5=mt5_mock,
        risk_gate=SimpleNamespace(update_parameters=MagicMock()),
    )
    agent = _make_agent(monkeypatch, is_admin=True, exec_svc=exec_svc)
    assert action_execution.get_session() is not None

    store_mock = SimpleNamespace(
        open_tx=lambda: _TxCtx(),
        create_manual_order_analysis=AsyncMock(return_value=SimpleNamespace(id=1)),
        close_open_paper_trade=AsyncMock(
            return_value=SimpleNamespace(
                trade_id=5,
                symbol="EURUSD",
                direction="buy",
                lots=0.1,
                entry_price=1.1,
                exit_price=1.12,
                pnl_pct=1.5,
                record=SimpleNamespace(id=5),
            )
        ),
        commit_tx=AsyncMock(),
        modify_open_paper_trade_sl_tp=AsyncMock(
            return_value=SimpleNamespace(trade_id=5, symbol="EURUSD", stop_loss=1.09, take_profit=1.15)
        ),
        cancel_trade_trigger=AsyncMock(return_value=7),
        upsert_system_config_value=AsyncMock(),
        upsert_user_preference=AsyncMock(),
        get_position_entry_price_by_ticket=AsyncMock(return_value=None),
        execute_admin_table_mutation=AsyncMock(return_value=SimpleNamespace(message="[OK] mutated")),
    )
    runtime_mock = SimpleNamespace(
        record_trade_to_workspace=AsyncMock(return_value=SimpleNamespace(obsidian_path="obs.md", excel_path="xl.xlsx"))
    )
    monkeypatch.setattr(action_execution, "_get_chat_store", lambda: store_mock)
    monkeypatch.setattr(action_execution, "_get_chat_runtime", lambda: runtime_mock)

    class _FakeToolExec:
        def __init__(self, _s, settings=None) -> None:
            self.atr_res: dict = {"atr_14": 0.01}
            self.val_errs: list[str] = []

        async def _validate_manual_order_structural(self, **_kw):
            return list(self.val_errs)

        async def execute(self, name: str, _args: dict):
            if name == "get_atr":
                return self.atr_res
            return {"status": "ok"}

        async def _tool_save_market_intelligence(self, _params: dict):
            return {"status": "success", "intel_id": 1, "title": "T", "directive": "D"}

    fake_exec_state = {
        "val_errs": [],
        "atr": {"atr_14": 0.01},
        "intel": {"status": "success", "intel_id": 1, "title": "T", "directive": "D"},
    }

    class _DynamicToolExec(_FakeToolExec):
        async def _validate_manual_order_structural(self, **_kw):
            return list(fake_exec_state["val_errs"])

        async def execute(self, name: str, _args: dict):
            if name == "get_atr":
                return fake_exec_state["atr"]
            return {"ok": True}

        async def _tool_save_market_intelligence(self, _params: dict):
            return dict(fake_exec_state["intel"])

    monkeypatch.setattr("monika.application.analysis.tools.tool_executor.ToolExecutor", _DynamicToolExec)

    # place_order branches
    assert "[GAGAL]" in await agent._execute_action(PendingAction("1", "place_order", {}, "d"))
    fake_exec_state["val_errs"] = ["bad RR"]
    assert "validasi struktural" in await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy"}, "d")
    )
    fake_exec_state["val_errs"] = []

    exec_svc._get_current_price = AsyncMock(return_value=(1.1, True, None))
    assert "stale price" in await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy"}, "d")
    )
    exec_svc._get_current_price = AsyncMock(return_value=(None, False, None))
    assert "Gagal mengambil harga" in await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy"}, "d")
    )
    exec_svc._get_current_price = AsyncMock(return_value=(1.1, False, None))

    fake_exec_state["atr"] = {"atr_14": 0.0}
    assert "ATR" in await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy"}, "d")
    )
    fake_exec_state["atr"] = {"atr_14": 0.001}
    assert "slippage" in await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy", "entry_price": 1.5}, "d")
    )

    assert "Buy Limit" in await agent._execute_action(
        PendingAction(
            "1", "place_order", {"symbol": "EURUSD", "direction": "buy", "order_type": "limit", "entry_price": 1.5}, "d"
        )
    )
    assert "Sell Limit" in await agent._execute_action(
        PendingAction(
            "1",
            "place_order",
            {"symbol": "EURUSD", "direction": "sell", "order_type": "limit", "entry_price": 0.5},
            "d",
        )
    )
    assert "[OK] Order placed!" in await agent._execute_action(
        PendingAction(
            "1",
            "place_order",
            {"symbol": "EURUSD", "direction": "sell", "order_type": "limit", "entry_price": 1.5},
            "d",
        )
    )
    assert "[OK] Order placed!" in await agent._execute_action(
        PendingAction(
            "1", "place_order", {"symbol": "EURUSD", "direction": "buy", "order_type": "stop", "entry_price": 1.2}, "d"
        )
    )

    fake_exec_state["atr"] = {"atr_14": 0.05}
    runtime_mock.record_trade_to_workspace = AsyncMock(
        return_value=SimpleNamespace(obsidian_path=None, excel_path=None)
    )
    assert "[OK] Order placed!" in await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy"}, "d")
    )
    runtime_mock.record_trade_to_workspace = AsyncMock(
        return_value=SimpleNamespace(obsidian_path="obs.md", excel_path="xl.xlsx")
    )
    res_ok = await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy"}, "d")
    )
    assert "[OK] Order placed!" in res_ok and "Obsidian" in res_ok

    # WorkspaceJournal exception & blocked order
    runtime_mock.record_trade_to_workspace = AsyncMock(side_effect=RuntimeError("j err"))
    assert "[OK] Order placed!" in await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy"}, "d")
    )
    exec_svc.execute_analysis = AsyncMock(
        return_value=SimpleNamespace(executed=False, risk_rejection_reasons=["max dd"], mt5_error=None)
    )
    assert "Order blocked" in await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy"}, "d")
    )

    # close_position branches
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "close_position", {}, "d"))
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "close_position", {"ticket": "abc"}, "d"))
    assert "[OK]" in await agent._execute_action(PendingAction("1", "close_position", {"ticket": "1"}, "d"))
    runtime_mock.record_trade_to_workspace = AsyncMock(
        return_value=SimpleNamespace(obsidian_path=None, excel_path=None)
    )
    assert "[OK]" in await agent._execute_action(PendingAction("1", "close_position", {"ticket": "1"}, "d"))
    runtime_mock.record_trade_to_workspace = AsyncMock(return_value=SimpleNamespace(obsidian_path="o", excel_path="x"))
    assert "Obsidian" in await agent._execute_action(PendingAction("1", "close_position", {"ticket": "1"}, "d"))
    exec_svc.close_position_by_ticket = AsyncMock(return_value={"success": False, "error": "nope"})
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "close_position", {"ticket": "1"}, "d"))

    # close_all_positions branches
    assert "[OK]" in await agent._execute_action(PendingAction("1", "close_all_positions", {"filter": "profit"}, "d"))
    assert "[OK]" in await agent._execute_action(PendingAction("1", "close_all_positions", {"filter": "loss"}, "d"))
    exec_svc.close_positions_batch = AsyncMock(side_effect=RuntimeError("batch err"))
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "close_all_positions", {}, "d"))
    del exec_svc.close_positions_batch
    assert "kill switch" in await agent._execute_action(PendingAction("1", "close_all_positions", {}, "d"))

    # cancel_order branches
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "cancel_order", {}, "d"))
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "cancel_order", {"ticket": "x"}, "d"))
    assert "[OK]" in await agent._execute_action(PendingAction("1", "cancel_order", {"ticket": "7"}, "d"))
    mt5_mock.cancel_order = AsyncMock(return_value=False)
    assert "[GAGAL]" in await agent._execute_action(PendingAction("1", "cancel_order", {"ticket": "7"}, "d"))
    mt5_mock.cancel_order = AsyncMock(side_effect=RuntimeError("mt5 err"))
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "cancel_order", {"ticket": "7"}, "d"))
    exec_svc.mt5 = None
    assert "unavailable" in await agent._execute_action(PendingAction("1", "cancel_order", {"ticket": "7"}, "d"))
    exec_svc.mt5 = mt5_mock

    # close_paper_trade & modify_paper_sl_tp & cancel_trigger
    monkeypatch.setattr("monika.application.analytics.paper_tracker.PaperTracker._close_linked_position", AsyncMock())
    runtime_mock.record_trade_to_workspace = AsyncMock(side_effect=RuntimeError("paper j"))
    assert "[OK]" in await agent._execute_action(PendingAction("1", "close_paper_trade", {"trade_id": "bad"}, "d"))
    store_mock.close_open_paper_trade = AsyncMock(return_value=None)
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "close_paper_trade", {"symbol": "EURUSD"}, "d"))

    assert "[OK]" in await agent._execute_action(
        PendingAction("1", "modify_paper_sl_tp", {"trade_id": "bad", "sl": 1.0}, "d")
    )
    assert "[OK]" in await agent._execute_action(
        PendingAction("1", "modify_paper_sl_tp", {"symbol": "EURUSD", "sl": 1.0}, "d")
    )
    store_mock.modify_open_paper_trade_sl_tp = AsyncMock(return_value=None)
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "modify_paper_sl_tp", {"trade_id": "1"}, "d"))

    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "cancel_trigger", {}, "d"))
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "cancel_trigger", {"trigger_id": "bad"}, "d"))
    assert "[OK]" in await agent._execute_action(PendingAction("1", "cancel_trigger", {"trigger_id": "7"}, "d"))
    store_mock.cancel_trade_trigger = AsyncMock(return_value=None)
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "cancel_trigger", {"trigger_id": "7"}, "d"))

    # pause_trading & resume_trading
    gate_mock = SimpleNamespace(pause_trading=AsyncMock(), resume_trading=AsyncMock())
    monkeypatch.setattr("monika.core.container.resolve_shared_risk_gate", lambda _s: gate_mock)
    for dur in ("30m", "2d", "3h", "1.5", "bad", None):
        params = {"duration": dur} if dur is not None else {"reason": "sampai besok"}
        assert "[PAUSED]" in await agent._execute_action(PendingAction("1", "pause_trading", params, "d"))
    assert "[PAUSED]" in await agent._execute_action(PendingAction("1", "pause_trading", {}, "d"))
    assert "[RESUMED]" in await agent._execute_action(PendingAction("1", "resume_trading", {}, "d"))

    # modify_sl_tp
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "modify_sl_tp", {}, "d"))
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "modify_sl_tp", {"ticket": "bad"}, "d"))
    assert "[OK]" in await agent._execute_action(PendingAction("1", "modify_sl_tp", {"ticket": "1", "sl": 1.0}, "d"))
    exec_svc.modify_position_sl_tp = AsyncMock(return_value={"success": False, "error": "bad"})
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "modify_sl_tp", {"ticket": "1"}, "d"))

    # save_market_intelligence
    assert "[OK]" in await agent._execute_action(PendingAction("1", "save_market_intelligence", {}, "d"))
    fake_exec_state["intel"] = {"status": "error", "error": "nope"}
    assert "[GAGAL]" in await agent._execute_action(PendingAction("1", "save_market_intelligence", {}, "d"))

    # secure_positions & cancel_stale & trailing_stop
    assert "[KEAMANAN]" in await agent._execute_action(PendingAction("1", "secure_positions", {}, "d"))
    del exec_svc.apply_immediate_breakeven
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "bulk_breakeven", {}, "d"))

    monkeypatch.setattr(
        "monika.application.analysis.tools.handlers.trade_intel.handle_cancel_stale_pending_orders",
        AsyncMock(
            side_effect=[{"status": "success", "canceled_count": 2, "failed_count": 0}, {"status": "err", "error": "x"}]
        ),
    )
    assert "[OK]" in await agent._execute_action(PendingAction("1", "cancel_stale_pending_orders", {}, "d"))
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "cancel_stale_pending_orders", {}, "d"))

    monkeypatch.setattr(
        "monika.application.analysis.tools.handlers.position_mgmt.handle_set_trailing_stop",
        AsyncMock(
            side_effect=[
                {"success": True, "updated_count": 1, "updated_tickets": [1]},
                {"success": False, "error": "x"},
            ]
        ),
    )
    assert "[OK]" in await agent._execute_action(PendingAction("1", "set_trailing_stop", {}, "d"))
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "set_trailing_stop", {}, "d"))

    # update_config & update_user_preference & db_mutation
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "update_config", {}, "d"))
    assert "[OK]" in await agent._execute_action(PendingAction("1", "update_config", {"key": "k", "value": 1}, "d"))
    exec_svc.risk_gate = SimpleNamespace()
    assert "[OK]" in await agent._execute_action(PendingAction("1", "update_config", {"key": "k", "value": 1}, "d"))
    exec_svc.risk_gate = SimpleNamespace(update_parameters=lambda _d: (_ for _ in ()).throw(RuntimeError("rg")))
    assert "[OK]" in await agent._execute_action(PendingAction("1", "update_config", {"key": "k", "value": 1}, "d"))
    assert "[OK]" in await agent._execute_action(
        PendingAction("1", "update_user_preference", {"key": "k", "value": {"a": 1}}, "d")
    )

    monkeypatch.setattr(
        "monika.application.analysis.tools.handlers.db_tools.get_table_model_map", lambda: {"user_preferences": object}
    )
    assert "[GAGAL]" in await agent._execute_action(
        PendingAction("1", "db_mutation", {"table_name": "activity_log"}, "d")
    )
    assert "[GAGAL]" in await agent._execute_action(
        PendingAction("1", "db_mutation", {"table_name": "no_such_table"}, "d")
    )
    assert "[OK]" in await agent._execute_action(
        PendingAction("1", "db_mutation", {"table_name": "user_preferences", "operation": "update"}, "d")
    )

    # Admin-gated tools (terminal, gui, mcp_write, file_write, exit_plan_mode)
    agent_non = _make_agent(monkeypatch, is_admin=False, exec_svc=exec_svc)
    for t_name in (
        "execute_terminal_command",
        "desktop_gui_action",
        "mcp_write",
        "file_write",
        "exit_plan_mode",
        "db_mutation",
    ):
        assert "[GAGAL]" in await agent_non._execute_action(PendingAction("1", t_name, {}, "d"))

    assert "[TERMINAL OUTPUT]" in await agent._execute_action(
        PendingAction("1", "execute_terminal_command", {"command": "ls"}, "d")
    )
    assert "[GUI ACTION RESULT]" in await agent._execute_action(
        PendingAction("1", "desktop_gui_action", {"action": "click"}, "d")
    )
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "mcp_write", {"tool_name": "bad"}, "d"))
    assert "[ERROR]" in await agent._execute_action(
        PendingAction("1", "mcp_write", {"tool_name": "mcp_x", "args": "bad"}, "d")
    )
    assert "[MCP WRITE OUTPUT]" in await agent._execute_action(
        PendingAction("1", "mcp_write", {"tool_name": "mcp_x", "args": {"a": 1}}, "d")
    )
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "file_write", {"tool_name": "bad"}, "d"))
    assert "[ERROR]" in await agent._execute_action(
        PendingAction("1", "file_write", {"tool_name": "write_file", "args": "bad"}, "d")
    )
    assert "[FILE WRITE OUTPUT]" in await agent._execute_action(
        PendingAction("1", "file_write", {"tool_name": "write_file", "args": {"path": "x"}}, "d")
    )

    agent.guardrail_controller.plan_mode = None
    assert "[PLAN MODE EXITED]" in await agent._execute_action(
        PendingAction("1", "exit_plan_mode", {"args": {"x": 1}}, "d")
    )
    agent.guardrail_controller.plan_mode = object()
    monkeypatch.setattr(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry.dispatch",
        AsyncMock(return_value={"exited": True}),
    )
    assert "[PLAN MODE EXITED]" in await agent._execute_action(
        PendingAction("1", "exit_plan_mode", {"args": {"x": 1}}, "d")
    )

    # partial_close_and_breakeven
    assert "[ERROR]" in await agent._execute_action(PendingAction("1", "partial_close_and_breakeven", {}, "d"))
    assert "[ERROR]" in await agent._execute_action(
        PendingAction("1", "partial_close_and_breakeven", {"ticket": "bad"}, "d")
    )
    assert "[ERROR]" in await agent._execute_action(
        PendingAction("1", "partial_close_and_breakeven", {"ticket": "42"}, "d")
    )
    assert "[ERROR]" in await agent._execute_action(
        PendingAction("1", "partial_close_and_breakeven", {"ticket": "42", "volume": 0.1}, "d")
    )

    exec_svc.close_position_by_ticket = AsyncMock(return_value={"success": True, "profit": 5.0})
    exec_svc.modify_position_sl_tp = AsyncMock(return_value={"success": True})
    mt5_mock.get_open_positions = AsyncMock(
        return_value=[SimpleNamespace(ticket=99, price_open=1.0), SimpleNamespace(ticket=42, price_open=1.2345)]
    )
    assert "moved to Breakeven" in await agent._execute_action(
        PendingAction("1", "partial_close_and_breakeven", {"ticket": "42", "volume": 0.1}, "d")
    )
    store_mock.get_position_entry_price_by_ticket = AsyncMock(return_value=1.2345)
    assert "moved to Breakeven" in await agent._execute_action(
        PendingAction("1", "partial_close_and_breakeven", {"ticket": "42", "volume": 0.1}, "d")
    )
    store_mock.get_position_entry_price_by_ticket = AsyncMock(return_value=None)
    exec_svc.modify_position_sl_tp = AsyncMock(return_value={"success": False, "error": "sl err"})
    assert "sl err" in await agent._execute_action(
        PendingAction("1", "partial_close_and_breakeven", {"ticket": "42", "volume": 0.1}, "d")
    )
    mt5_mock.get_open_positions = AsyncMock(return_value=[])
    assert "open position not found" in await agent._execute_action(
        PendingAction("1", "partial_close_and_breakeven", {"ticket": "42", "volume": 0.1}, "d")
    )

    # Unknown action type
    assert "Unknown action type" in await agent._execute_action(PendingAction("1", "unknown_xyz", {}, "d"))


@pytest.mark.asyncio
async def test_action_execution_hitl_and_profile_edge_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exec_svc = SimpleNamespace(
        _get_current_price=AsyncMock(return_value=(1.1000, False, None)),
        execute_analysis=AsyncMock(
            return_value=SimpleNamespace(
                executed=True,
                symbol="EURUSD",
                decision="buy",
                executed_lots=0.1,
                executed_price=1.1000,
                mt5_ticket=102,
                risk_rejection_reasons=[],
                mt5_error=None,
            )
        ),
    )
    agent_non = _make_agent(monkeypatch, is_admin=False, exec_svc=exec_svc)
    agent = _make_agent(monkeypatch, is_admin=True, exec_svc=exec_svc)

    store_mock = SimpleNamespace(
        open_tx=lambda: _TxCtx(),
        create_manual_order_analysis=AsyncMock(return_value=SimpleNamespace(id=2)),
        close_open_paper_trade=AsyncMock(
            return_value=SimpleNamespace(
                trade_id=9,
                symbol="EURUSD",
                direction="buy",
                lots=0.1,
                entry_price=1.1,
                exit_price=1.12,
                pnl_pct=1.2,
                record=SimpleNamespace(id=9),
            )
        ),
        commit_tx=AsyncMock(),
    )
    runtime_mock = SimpleNamespace(
        record_trade_to_workspace=AsyncMock(return_value=SimpleNamespace(obsidian_path=None, excel_path=None))
    )
    monkeypatch.setattr(action_execution, "_get_chat_store", lambda: store_mock)
    monkeypatch.setattr(action_execution, "_get_chat_runtime", lambda: runtime_mock)

    class _MinExec:
        def __init__(self, _s: Any, settings: Any = None) -> None:
            pass

        async def _validate_manual_order_structural(self, **_kw: Any) -> list[str]:
            return []

        async def execute(self, name: str, _args: dict[str, Any]) -> dict[str, Any]:
            return {"status": "ok", "tool": name}

    monkeypatch.setattr("monika.application.analysis.tools.tool_executor.ToolExecutor", _MinExec)
    monkeypatch.setattr("monika.application.analytics.paper_tracker.PaperTracker._close_linked_position", AsyncMock())

    # close_paper_trade journal success path (append_links=False) & unknown order_type (skips market/pending check)
    assert "[OK]" in await agent._execute_action(PendingAction("1", "close_paper_trade", {"symbol": "EURUSD"}, "d"))
    assert "[OK] Order placed!" in await agent._execute_action(
        PendingAction("1", "place_order", {"symbol": "EURUSD", "direction": "buy", "order_type": "twap"}, "d")
    )

    # HITL edge branches: disallow tool, non-dict args, direct hardline block, non-dict _pty_stdin_buffers, close empty/dict/non-dict, save_script empty/safe/blocked
    assert "allowlist HITL" in await agent._execute_action(
        PendingAction("1", "hitl_tool_execution", {"tool_name": "not_allowed", "args": {}}, "d")
    )
    assert "args must be an object" in await agent._execute_action(
        PendingAction("1", "hitl_tool_execution", {"tool_name": "save_script", "args": "bad"}, "d")
    )
    assert "Diblokir oleh TerminalGuard:" in await agent._execute_action(
        PendingAction(
            "1",
            "hitl_tool_execution",
            {"tool_name": "terminal_interactive_send", "args": {"input_text": "rm -rf /"}},
            "d",
        )
    )
    setattr(agent, "_pty_stdin_buffers", "corrupt")
    assert "[HITL TOOL OUTPUT]" in await agent._execute_action(
        PendingAction(
            "1",
            "hitl_tool_execution",
            {"tool_name": "terminal_interactive_send", "args": {"session_id": "s2", "input_text": "echo hi"}},
            "d",
        )
    )
    assert "[HITL TOOL OUTPUT]" in await agent._execute_action(
        PendingAction("1", "hitl_tool_execution", {"tool_name": "terminal_interactive_close", "args": {}}, "d")
    )
    setattr(agent, "_pty_stdin_buffers", "corrupt")
    assert "[HITL TOOL OUTPUT]" in await agent._execute_action(
        PendingAction(
            "1",
            "hitl_tool_execution",
            {"tool_name": "terminal_interactive_close", "args": {"session_id": "s2"}},
            "d",
        )
    )
    agent._pty_stdin_buffers = {"s2": "partial"}
    assert "[HITL TOOL OUTPUT]" in await agent._execute_action(
        PendingAction(
            "1",
            "hitl_tool_execution",
            {"tool_name": "terminal_interactive_close", "args": {"session_id": "s2"}},
            "d",
        )
    )
    assert "SafetyFortress" in await agent._execute_action(
        PendingAction(
            "1",
            "hitl_tool_execution",
            {"tool_name": "save_script", "args": {"filename": "../escape.py"}},
            "d",
        )
    )
    assert "[HITL TOOL OUTPUT]" in await agent._execute_action(
        PendingAction("1", "hitl_tool_execution", {"tool_name": "save_script", "args": {}}, "d")
    )
    assert "[HITL TOOL OUTPUT]" in await agent._execute_action(
        PendingAction(
            "1",
            "hitl_tool_execution",
            {"tool_name": "save_script", "args": {"filename": "safe_probe_tmp.py"}},
            "d",
        )
    )

    # activate_strategy_profile & rollback_strategy_profile edge branches
    assert "Akses Ditolak" in await agent_non._execute_action(
        PendingAction("1", "activate_strategy_profile", {"profile_id": "x"}, "d")
    )
    assert "Akses Ditolak" in await agent_non._execute_action(PendingAction("1", "rollback_strategy_profile", {}, "d"))
    assert "wajib diisi" in await agent._execute_action(
        PendingAction("1", "activate_strategy_profile", {"profile_id": "  "}, "d")
    )

    import monika.core.config.strategy_profiles as sp_mod

    monkeypatch.setattr(
        sp_mod.StrategyProfileService,
        "get_profile",
        classmethod(lambda cls, _pid: (_ for _ in ()).throw(ValueError("missing"))),
    )
    assert "tidak ditemukan" in await agent._execute_action(
        PendingAction("1", "activate_strategy_profile", {"profile_id": "bad"}, "d")
    )

    custom_spec = SimpleNamespace(profile_id="c1", is_custom=True, asset_universe=[], custom_strategy_ids=["s_custom"])
    monkeypatch.setattr(sp_mod.StrategyProfileService, "get_profile", classmethod(lambda cls, _pid: custom_spec))
    monkeypatch.setattr("monika.core.config.custom_strategy_profiles.load_custom_profiles", lambda: {})
    assert "Spesifikasi profil kustom" in await agent._execute_action(
        PendingAction("1", "activate_strategy_profile", {"profile_id": "c1"}, "d")
    )

    cfg_yaml = tmp_path / "settings.yaml"
    cfg_yaml.write_text("trading:\n  paper_trading:\n    enabled: true\n", encoding="utf-8")
    monkeypatch.setattr("monika.core.config.custom_strategy_profiles.load_custom_profiles", lambda: {"c1": object()})
    monkeypatch.setattr(
        "monika.core.config.custom_strategy_profiles.verify_profile_certification_signature",
        lambda *_a, **_kw: (True, "ok"),
    )
    monkeypatch.setattr(sp_mod.StrategyProfileService, "apply_profile", classmethod(lambda cls, *_a, **_kw: cfg_yaml))
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda _p: {"reloaded": True})
    monkeypatch.setattr(
        "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components",
        lambda _s: True,
    )
    monkeypatch.setattr("monika.domain.ports.risk_ports.get_default_evidence_store", lambda: None)
    agent.settings = {"paper_trading": {"enabled": True}}
    assert "aktif (PAPER" in await agent._execute_action(
        PendingAction("1", "activate_strategy_profile", {"profile_id": "c1"}, "d")
    )

    builtin_spec = SimpleNamespace(profile_id="b1", is_custom=False, asset_universe=["EURUSD"], custom_strategy_ids=[])
    monkeypatch.setattr(sp_mod.StrategyProfileService, "get_profile", classmethod(lambda cls, _pid: builtin_spec))
    assert "aktif (PAPER" in await agent._execute_action(
        PendingAction("1", "activate_strategy_profile", {"profile_id": "b1"}, "d")
    )

    setattr(agent, "settings", None)
    cfg_svc = SimpleNamespace(reload_runtime_components=lambda _s: False)
    assert agent._apply_reloaded_settings({"x": 1}, cfg_svc) is False
