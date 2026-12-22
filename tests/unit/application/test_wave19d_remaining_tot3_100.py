"""Wave 19D tests closing residual tot=3 gaps in mt5 connection, telegram lifecycle, voice safety gate, and memory tool."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.tools.domain import memory_tool as mt_mod
from monika.infrastructure.brokers.mt5 import connection as mt5_conn_mod
from monika.interfaces.telegram import voice_safety_gate as vsg_mod
from monika.interfaces.telegram.controllers import lifecycle as tg_lc_mod


def test_mt5_connection_resolve_process_op_returns_none_for_unknown() -> None:
    # Covers mt5/connection.py: 161 (return None when op_name not allowlisted)
    def _not_allowed() -> None:
        return None

    assert mt5_conn_mod.MT5ConnectionComponent._resolve_process_op(_not_allowed) is None


@pytest.mark.asyncio
async def test_telegram_lifecycle_stale_guard_noop_and_add_handler_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers controllers/lifecycle.py: 187->exit (not stale), 211-212 (add_handler raises)
    monkeypatch.setattr(tg_lc_mod, "is_stale_non_emergency_update", lambda _u: False)
    await tg_lc_mod._stale_update_guard(SimpleNamespace(), SimpleNamespace())

    stop_evt = asyncio.Event()

    async def _stop_on_init() -> None:
        stop_evt.set()

    fake_app = SimpleNamespace(
        _initialized=False,
        running=True,
        initialize=_stop_on_init,
        start=AsyncMock(),
        stop=AsyncMock(),
        shutdown=AsyncMock(),
        updater=None,
        add_handler=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("handler boom")),
    )
    bot = SimpleNamespace(
        _app=fake_app,
        _stop_event=stop_evt,
        _outbound_worker_task=None,
        _process_outbound_queue=AsyncMock(),
        _flush_offline_queue=AsyncMock(),
        _tasks=set(),
        admin_chat_id=1,
        settings={},
    )
    await tg_lc_mod.run_polling_lifecycle(bot, logging.getLogger("test_tg_lc"))
    assert stop_evt.is_set()


@pytest.mark.asyncio
async def test_voice_safety_gate_clause_no_symbol_and_fallback_det(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers voice_safety_gate.py: 93->95 (clause matches verb with no symbol), 337 (return det)
    sym = vsg_mod.VoiceSafetyGate._extract_symbol_for_action("please buy now, hold eurusd", "BUY")
    assert sym == "EURUSD"

    fake_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"voice_intent": "OTHER_AMBIGUOUS", "active_action": "UNKNOWN"}),
    )
    from monika.domain.ports import runtime_ports as rp_mod

    monkeypatch.setattr(rp_mod, "resolve_native_decision_client", lambda **_k: fake_cli)
    out = await vsg_mod.VoiceSafetyGate.aextract_trade_intent("maybe wait", decision_client=fake_cli)
    assert out.is_trade_command is False


@pytest.mark.asyncio
async def test_memory_tool_dict_principal_and_duplicate_add(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers memory_tool.py: 71 (principal_id extracted from dict context), 277->280 (add already present)
    from monika.application.services import agent_memory_service as ams_mod

    saved_vals: list[str] = []
    monkeypatch.setattr(
        ams_mod.AgentMemoryService,
        "list_memories",
        AsyncMock(return_value=[{"id": 1, "key": "pref", "value": "prefer london"}]),
    )

    async def _fake_upsert(**kw: object) -> dict[str, object]:
        saved_vals.append(str(kw["value"]))
        return {"id": 1, "key": kw["key"], "value": kw["value"]}

    monkeypatch.setattr(ams_mod.AgentMemoryService, "upsert_memory", _fake_upsert)
    params = mt_mod.MemoryActionInput(action="add", key="pref", value="prefer london", target_agent="monika")
    res = await mt_mod.handle_memory_tool(params, context={"principal_id": "owner_1", "is_admin": True})
    assert res["status"] == "success" and saved_vals == ["prefer london"]
