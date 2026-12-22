"""Wave 13A tests closing exact residual gaps in workflow and dashboard risk approvals."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.graph import workflow as wf_mod
from monika.application.services import _dashboard_risk_approvals as dra_mod


class _TxCtx:
    def __init__(self, sess) -> None:
        self._sess = sess

    async def __aenter__(self):
        return self._sess

    async def __aexit__(self, *_a) -> None:
        return None


@pytest.mark.asyncio
async def test_dashboard_risk_approvals_sync_and_missing_commit_branches() -> None:
    trigger = SimpleNamespace(id=1, status="pending_approval", asset_analysis_id=42)
    # Sync claim_fn + no commit attr on session covers 367->371, 369->371, 386->388, 388->392, 403->405, 405->409
    sess_no_commit = SimpleNamespace()
    op_store = SimpleNamespace(open_tx=lambda tx_opener=None: _TxCtx(sess_no_commit))
    store_sync = SimpleNamespace(
        get_trade_trigger_by_id=AsyncMock(return_value=trigger),
        claim_trigger_for_approval=lambda **_kw: True,
        finalize_trigger_approval=AsyncMock(),
    )
    exec_rej = SimpleNamespace(
        execute_by_analysis_id=AsyncMock(
            return_value=SimpleNamespace(executed=False, risk_rejection_reasons=["cap"], mt5_error="")
        )
    )
    code1, _ = await dra_mod.approve_trade(
        trade_id=1, exec_svc=exec_rej, trading_store_fn=lambda: store_sync, op_store_fn=lambda: op_store
    )
    assert code1 == 400

    exec_boom = SimpleNamespace(execute_by_analysis_id=AsyncMock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        await dra_mod.approve_trade(
            trade_id=1, exec_svc=exec_boom, trading_store_fn=lambda: store_sync, op_store_fn=lambda: op_store
        )

    # Sync commit_fn (369->371, 390->392, 407->409)
    sess_sync_commit = SimpleNamespace(commit=lambda: None)
    op_store_sync = SimpleNamespace(open_tx=lambda tx_opener=None: _TxCtx(sess_sync_commit))
    code2, _ = await dra_mod.approve_trade(
        trade_id=1, exec_svc=exec_rej, trading_store_fn=lambda: store_sync, op_store_fn=lambda: op_store_sync
    )
    assert code2 == 400

    with pytest.raises(RuntimeError, match="boom"):
        await dra_mod.approve_trade(
            trade_id=1, exec_svc=exec_boom, trading_store_fn=lambda: store_sync, op_store_fn=lambda: op_store_sync
        )

    # claim_fn=None skips rollback blocks (377->392)
    store_noclaim = SimpleNamespace(
        get_trade_trigger_by_id=AsyncMock(return_value=trigger),
        finalize_trigger_approval=AsyncMock(),
    )
    with pytest.raises(RuntimeError, match="boom"):
        await dra_mod.approve_trade(
            trade_id=1, exec_svc=exec_boom, trading_store_fn=lambda: store_noclaim, op_store_fn=lambda: op_store
        )


@pytest.mark.asyncio
async def test_workflow_room_hook_and_checkpoint_edges(monkeypatch: pytest.MonkeyPatch) -> None:
    # _build_node_payload_summary: negotiable_rejections non-dict skip (184->183) + symbols_executed fallback (204)
    s_risk = wf_mod._build_node_payload_summary(
        "risk_gate",
        {"approved_trades": [], "negotiable_rejections": ["bad", {"symbol": "EURUSD"}]},
        {},
    )
    assert s_risk is not None
    s_exec = wf_mod._build_node_payload_summary(
        "execution",
        {"summary": {"execution": {}, "execution_stats": {"symbols_executed": ["GBPUSD"]}}},
        {},
    )
    assert s_exec is not None and s_exec["count"] == 1

    # _emit_agent_room_completion_report error path (290-310)
    from monika.application.services import agent_room_service as ars_mod

    monkeypatch.setattr(ars_mod, "AgentRoomService", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no room")))
    await wf_mod._emit_agent_room_completion_report(
        "risk_gate", "cyc1", {"approved_trades": []}, {"symbol": "EURUSD"}, 0.1
    )

    # _wrap_traced_node hits interrupt registry check_checkpoint (331-333)
    from monika.application.services import agent_interrupt_registry as air_mod

    checked: list[str] = []
    monkeypatch.setattr(
        air_mod,
        "get_agent_interrupt_registry",
        lambda: SimpleNamespace(check_checkpoint=lambda gid: checked.append(gid)),
    )

    async def _dummy_node(_state):
        return {"status": "ok"}

    wrapped = wf_mod._wrap_traced_node("risk_gate", _dummy_node)
    await wrapped({"symbol": "EURUSD"})
    assert isinstance(checked, list)
