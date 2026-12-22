"""Wave 11B tests closing edge coverage gaps in _dashboard_risk_approvals.py."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.services import _dashboard_risk_approvals as dra_mod


class _TxCtx:
    def __init__(self, session) -> None:
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *_a) -> None:
        return None


@pytest.mark.asyncio
async def test_approve_trade_claim_conflict_and_rollbacks() -> None:
    trigger = SimpleNamespace(id=1, status="pending_approval", asset_analysis_id=42)
    session = SimpleNamespace(commit=AsyncMock())
    op_store = SimpleNamespace(open_tx=lambda tx_opener=None: _TxCtx(session))

    # 1. Claim conflict returns 409 (363)
    store_conflict = SimpleNamespace(
        get_trade_trigger_by_id=AsyncMock(return_value=trigger),
        claim_trigger_for_approval=AsyncMock(return_value=False),
        finalize_trigger_approval=AsyncMock(),
    )
    code, body = await dra_mod.approve_trade(
        trade_id=1,
        trading_store_fn=lambda: store_conflict,
        op_store_fn=lambda: op_store,
    )
    assert code == 409 and body["status"] == "rejected"

    # 2. Execution raises -> rolls back trigger to prior_status and re-raises (376-392)
    claim_calls: list[str] = []

    async def _claim(**kw):
        claim_calls.append(kw["new_status"])
        return True

    store_ok = SimpleNamespace(
        get_trade_trigger_by_id=AsyncMock(return_value=trigger),
        claim_trigger_for_approval=_claim,
        finalize_trigger_approval=AsyncMock(),
    )
    exec_boom = SimpleNamespace(execute_by_analysis_id=AsyncMock(side_effect=RuntimeError("rpc fail")))
    with pytest.raises(RuntimeError, match="rpc fail"):
        await dra_mod.approve_trade(
            trade_id=1,
            exec_svc=exec_boom,
            trading_store_fn=lambda: store_ok,
            op_store_fn=lambda: op_store,
        )
    assert claim_calls == ["executing", "pending_approval"]

    # 3. Execution returns executed=False -> rolls back trigger and returns 400 (395-408)
    claim_calls.clear()
    exec_rej = SimpleNamespace(
        execute_by_analysis_id=AsyncMock(
            return_value=SimpleNamespace(executed=False, risk_rejection_reasons=["spread"], mt5_error="")
        )
    )
    code3, body3 = await dra_mod.approve_trade(
        trade_id=1,
        exec_svc=exec_rej,
        trading_store_fn=lambda: store_ok,
        op_store_fn=lambda: op_store,
    )
    assert code3 == 400 and "spread" in body3["message"]
    assert claim_calls == ["executing", "pending_approval"]
