"""Wave 16D tests closing exact residual gaps in startup probes, chat history, news generation helpers, position handlers, and position_mgmt."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent import _startup_runtime_probes as srp_mod
from monika.application.agent.chat import history as hist_mod
from monika.application.analysis.tools.domain import position_handlers as ph_mod
from monika.application.analysis.tools.handlers import position_mgmt as pm_mod
from monika.core.container import ServiceContainer
from monika.core.models import store as store_mod
from monika.domain.ports.agent_chat_store_port import AgentChatStorePort
from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort
from monika.domain.ports.tool_trade_intel_runtime_port import ToolTradeIntelRuntimePort
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort


class _Tx:
    async def __aenter__(self) -> object:
        return SimpleNamespace()

    async def __aexit__(self, *_a: object) -> None:
        return None


def _swap(container: ServiceContainer, key: str, value: object) -> tuple[bool, object]:
    had = container.has(key)
    prev = container.get(key) if had else None
    container.register_instance(key, value)
    return had, prev


def _restore(container: ServiceContainer, key: str, had: bool, prev: object) -> None:
    if had and prev is not None:
        container.register_instance(key, prev)


@pytest.mark.asyncio
async def test_startup_runtime_probes_empty_keys_and_registry_import_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers _startup_runtime_probes.py: 68->65 (api_key provider with no env keys),
    # 351-353 (_ensure_builtins_loaded raises)
    pspec = SimpleNamespace(auth_mode="api_key", api_key_env="", fallback_api_key_envs=())
    snap = SimpleNamespace(document=SimpleNamespace(providers={"empty_p": pspec}, models={}))
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _c: SimpleNamespace(get_snapshot=lambda: snap)),
    )
    container = ServiceContainer.get_instance()
    fake_ops = MagicMock(spec=AgentRuntimeOpsPort)
    fake_ops.probe_provider_status = lambda *_a, **_k: {"ok": True}
    had_o, prev_o = _swap(container, "agent_runtime_ops_port", fake_ops)
    fake_ar = MagicMock(spec=AgentRuntimeStorePort)
    fake_ar.open_direct_tx = lambda: _Tx()
    had_a, prev_a = _swap(container, "agent_runtime_store", fake_ar)
    try:
        checker = SimpleNamespace(settings={"llm": {"providers": {}, "model_catalog": {}}})
        await srp_mod.check_api_keys(checker)

        from monika.application.analysis.tools import unified_registry as ur_mod

        monkeypatch.setattr(
            ur_mod.unified_tool_registry,
            "_ensure_builtins_loaded",
            lambda: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        ok, _msgs = await srp_mod.check_tool_handlers(checker)
        assert ok is False
    finally:
        _restore(container, "agent_runtime_ops_port", had_o, prev_o)
        _restore(container, "agent_runtime_store", had_a, prev_a)


@pytest.mark.asyncio
async def test_chat_history_missing_digest_attr_and_ledger_fallback() -> None:
    # Covers chat/history.py: 100 (no record_session_tool_digest), 187-188 (list_session_messages raises)
    container = ServiceContainer.get_instance()

    class _MinimalChatStore:
        def open_tx(self) -> _Tx:
            return _Tx()

        async def list_session_messages(self, **_k: object) -> list[object]:
            raise RuntimeError("ledger err")

        async def list_recent_conversation_messages(self, **_k: object) -> list[object]:
            return []

    had_c, prev_c = _swap(container, "agent_chat_store", _MinimalChatStore())
    comp = hist_mod.HistoryComponent.__new__(hist_mod.HistoryComponent)
    comp.user_id = "u1"
    try:
        # Note: resolve_port checks isinstance(AgentChatStorePort); verify via MagicMock without attr
        mock_cs = MagicMock(spec=AgentChatStorePort)
        mock_cs.open_tx = lambda: _Tx()
        mock_cs.list_session_messages = AsyncMock(side_effect=RuntimeError("ledger err"))
        mock_cs.list_recent_conversation_messages = AsyncMock(return_value=[])
        del mock_cs.record_session_tool_digest
        container.register_instance("agent_chat_store", mock_cs)

        await comp._save_tool_digests("s1", [{"tool": "get_price", "content": "1.1"}])
        rows = await comp._load_history(SimpleNamespace(), session_id="s1")
        assert rows == []
    finally:
        _restore(container, "agent_chat_store", had_c, prev_c)


@pytest.mark.asyncio
async def test_position_handlers_db_err_live_payload_reset_and_propose_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers position_handlers.py: 164-165 (list_pending_paper_orders raises), 181 (live payload nulled in paper mode)
    # Covers position_mgmt.py: 71->95 (place_order with entry_price preset), 85->89 (raw_px=0), 87-88 (get_current_price raises)
    container = ServiceContainer.get_instance()
    fake_rt = MagicMock(spec=ToolTradeIntelRuntimePort)
    fake_rt.get_broker_client = lambda _s: SimpleNamespace(
        get_orders=AsyncMock(return_value=[]),
        get_account_info=AsyncMock(return_value={"balance": 5000.0, "equity": 5000.0, "server": "Real-Live"}),
        get_current_price=AsyncMock(return_value={"ask": 0.0, "bid": 0.0}),
    )
    fake_st = MagicMock(spec=ToolTradeIntelStorePort)
    fake_st.list_pending_paper_orders = AsyncMock(side_effect=RuntimeError("db down"))
    fake_st.list_closed_paper_trades = AsyncMock(return_value=[])
    fake_st.list_open_paper_trades = AsyncMock(return_value=[])
    fake_st.log_activity = AsyncMock()

    had_r, prev_r = _swap(container, "tool_trade_intel_runtime_port", fake_rt)
    had_s, prev_s = _swap(container, "tool_trade_intel_store", fake_st)
    monkeypatch.setattr(ph_mod, "is_explicit_paper_mode", lambda _s: True)
    monkeypatch.setattr(ph_mod, "is_live_broker_account_payload", lambda _info: True)
    try:
        ph = ph_mod.PositionToolHandlers(settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}})
        orders = await ph.get_pending_orders(session=SimpleNamespace())
        assert orders == []

        monkeypatch.setattr(ph_mod, "is_explicit_paper_mode", lambda _s: False)
        info = await ph.get_account_info(session=SimpleNamespace())
        assert info is not None and info["mode"] == "paper_trading"

        # position_mgmt.py: 71->95 (entry_price preset)
        r1 = await pm_mod.handle_propose_action(
            {"action_type": "place_order", "params": {"symbol": "EURUSD", "entry_price": 1.1}},
            session=SimpleNamespace(),
        )
        assert r1["params"]["entry_price"] == 1.1

        # position_mgmt.py: 85->89 (raw_px=0 -> _entry_snapshot_missing)
        r2 = await pm_mod.handle_propose_action(
            {"action_type": "place_order", "params": {"symbol": "EURUSD", "direction": "buy"}},
            session=SimpleNamespace(),
        )
        assert r2["params"].get("_entry_snapshot_missing") is True

        # position_mgmt.py: 87-88 (get_current_price raises -> _entry_snapshot_missing)
        fake_rt.get_broker_client = lambda _s: SimpleNamespace(
            get_current_price=AsyncMock(side_effect=RuntimeError("tick err"))
        )
        r3 = await pm_mod.handle_propose_action(
            {"action_type": "place_order", "params": {"symbol": "EURUSD", "direction": "sell"}},
            session=SimpleNamespace(),
        )
        assert r3["params"].get("_entry_snapshot_missing") is True
    finally:
        _restore(container, "tool_trade_intel_runtime_port", had_r, prev_r)
        _restore(container, "tool_trade_intel_store", had_s, prev_s)
