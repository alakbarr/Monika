# ==============================================================================
# File: tests/risk/test_w3d_fortress_security.py
# ==============================================================================

"""Verification suite for Wave 3D: Kill-Switch/ESTOP, Honest Metrics, PendingAction, Security & D2-A."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.estop import arm_estop, disarm_estop
from monika.application.bootstrap import resolve_shared_risk_gate
from monika.application.execution.effect_gate import AbortRequested, EffectGate
from monika.core.contracts.plugin import PluginCategory, PluginMetadata
from monika.core.primitives.event_bus import TickPriceEvent
from monika.domain.execution.order_emulator import ClientOrderEmulator
from monika.domain.risk.approval_hub import ApprovalHub
from monika.domain.risk.approval_transport import ApprovalTransport
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_gate import RiskGate, get_current_risk_state
from monika.domain.risk.risk_rule_plugin import IPostTradeInspectionPlugin, ModularRiskRegistry
from monika.infrastructure.storage.crypto_audit_ledger import (
    CryptographicAuditLedger,
    LedgerCorruptionError,
)
from monika.infrastructure.storage.pending_action import PendingActionManager, PendingActionStatus


def _sample_sizing(symbol: str = "EURUSD") -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.1,
        recommended_lots=0.1,
        rr_ratio=2.0,
        is_valid=True,
    )


@pytest.mark.asyncio
async def test_risk_gate_blocks_on_estop_and_unprivileged_resume_denied() -> None:
    gate = resolve_shared_risk_gate(settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}})
    arm_estop("test estop trigger", actor="unit_test")
    try:
        verdict = await gate.evaluate(
            session=None,
            symbol="EURUSD",
            direction="BUY",
            sizing=_sample_sizing(),
            account_equity=10000.0,
            is_backtest=False,
        )
        assert verdict.approved is False
        assert "disk_kill_switch_active" in verdict.checks_failed

        repo = MagicMock()
        repo.get_system_config_value = AsyncMock(return_value="true")
        repo.get_risk_gate_read_snapshot = AsyncMock(return_value={"state": {"reason": "KILL SWITCH: estop"}})
        repo.set_trading_paused = AsyncMock()
        gate._data_provider = repo

        with pytest.raises(PermissionError):
            await gate.resume_trading(session=None, allow_clear_emergency=False, clear_disk_flag=False)
        repo.set_trading_paused.assert_not_awaited()
    finally:
        disarm_estop()


@pytest.mark.asyncio
async def test_get_current_risk_state_live_unavailable_no_fake_10k_fallback() -> None:
    repo = MagicMock()
    repo.get_risk_gate_read_snapshot = AsyncMock(
        return_value={
            "state": {"current_drawdown": 150.0, "trading_paused": False, "date": "2026-11-19"},
            "open_positions_count": 1,
        }
    )
    with (
        patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo),
        patch("monika.domain.ports.get_default_broker_client", return_value=None),
    ):
        live_state = await get_current_risk_state(
            session=object(),
            settings={"paper_trading": {"enabled": False, "initial_balance": 10000.0}},
        )
        assert live_state["equity_available"] is False
        assert live_state["current_equity"] is None
        assert live_state["current_drawdown_usd"] == 150.0
        assert live_state["current_drawdown_pct"] is None

        paper_state = await get_current_risk_state(
            session=object(),
            settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}},
        )
        assert paper_state["equity_available"] is True
        assert paper_state["current_equity"] == 10000.0
        assert paper_state["current_drawdown_pct"] == 1.5


@pytest.mark.asyncio
async def test_scorecard_marks_evidence_gate_skipped_requires_proposal() -> None:
    gate = RiskGate(settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}})
    sc = await gate.get_current_scorecard(session=None, symbol="EURUSD", equity=10000.0)
    assert sc["checks"]["evidence_gate"]["reason"] == "skipped_requires_proposal"
    assert sc["total_checks"] == len(sc["checks_passed"]) + len(sc["checks_failed"])


@pytest.mark.asyncio
async def test_pending_action_broker_error_latches_ambiguous_and_locks_effect_gate(tmp_path) -> None:
    mgr = PendingActionManager(base_dir=tmp_path / "pending")
    act = mgr.begin_action(symbol="EURUSD", action="buy", volume=0.1, comment="entry")
    act.timestamp = time.time() - 300.0
    mgr._atomic_write_action(act)

    broken_broker = MagicMock()
    broken_broker.get_open_positions = AsyncMock(side_effect=TimeoutError("broker timeout"))
    broken_broker.get_orders = AsyncMock(side_effect=TimeoutError("broker timeout"))
    broken_broker.get_deal_history = AsyncMock(return_value=[])

    results = await mgr.reconcile_at_boot(broken_broker)
    assert results[0]["status"] == "RECONCILED_AMBIGUOUS"
    stored = mgr.get_action(act.client_order_id)
    assert stored is not None and stored.status == PendingActionStatus.AMBIGUOUS_RECONCILE_REQUIRED
    assert mgr.has_ambiguous_actions() is True

    eg = EffectGate()
    eg.require_reconciliation("boot ambiguous marker")
    with pytest.raises(AbortRequested):
        await eg.admit(lambda: AsyncMock()())
    eg.mark_reconciled()
    assert await eg.admit(AsyncMock(return_value="ok")) == "ok"


@pytest.mark.asyncio
async def test_order_emulator_nan_tick_and_unbound_fail_closed() -> None:
    emu = ClientOrderEmulator(settings={"trading": {"trailing_stop": {"breakeven_atr_multiple": 1.0}}})
    await emu.register_position(
        ticket=99, symbol="EURUSD", direction="buy", entry_price=1.1000, current_sl=1.0900, atr=0.0050
    )
    assert await emu.on_tick(TickPriceEvent(symbol="EURUSD", bid=float("nan"), ask=1.12, last=1.12)) == []
    res = await emu.on_tick(TickPriceEvent(symbol="EURUSD", bid=1.1100, ask=1.1102, last=1.1100))
    assert len(res) == 1
    assert res[0]["success"] is False
    tracked = emu.get_tracked_position(99)
    assert tracked is not None and tracked.current_sl == 1.0900 and tracked.is_modifying is False


def test_approval_transport_hmac_rotation_and_hub_fail_closed_mandate_store() -> None:
    old_sec = b"old-secret-key-32bytes-minimum!!"
    new_sec = b"new-secret-key-32bytes-minimum!!"
    now = time.time()

    req_old = ApprovalTransport.create_request(
        token="tok_rot",
        action_type="TRADE",
        level=2,
        description="test",
        details={"lot": 0.1},
        requested_at=now,
        expires_at=now + 60.0,
        secret=old_sec,
        key_id="k1",
    )
    assert req_old.verify_integrity(secret=new_sec, previous_secret=old_sec) is True
    assert req_old.verify_integrity(secret=new_sec, previous_secret=b"wrong") is False

    hub = ApprovalHub(mandate_secret=new_sec, max_requests=10, max_steer_history=10)
    hub.issue_mandate(operator="alice", max_daily_dd_pct=4.0)
    ok_dd, msg_dd = hub.validate_mandate("EURUSD", risk_pct=1.0, current_daily_drawdown_pct=4.5)
    assert ok_dd is False and "Daily drawdown" in msg_dd

    for idx in range(25):
        hub.create_request(request_id=f"r_{idx}", ttl_seconds=60.0)
    assert len(hub._requests) <= 10


@pytest.mark.asyncio
async def test_approval_hub_corrupt_persisted_store_fails_closed() -> None:
    hub = ApprovalHub(mandate_secret=b"test-secret-0123456789abcdef0123")
    corrupt_repo = MagicMock()
    corrupt_repo.get_system_config_value = AsyncMock(return_value=json.dumps({"revoked_ids": ["m1"], "mac": "badmac"}))
    loaded = await hub.load_mandate_state(corrupt_repo)
    assert loaded is False
    assert hub._store_load_failed is True
    ok, reason = hub.validate_mandate("EURUSD", risk_pct=1.0)
    assert ok is False and "integrity failed" in reason.lower()


@pytest.mark.asyncio
async def test_d2a_ledger_tail_tamper_and_post_trade_plugins(tmp_path) -> None:
    ledger = CryptographicAuditLedger(ledger_path=tmp_path / "audit.jsonl")
    await ledger.append_async("VERDICT", {"symbol": "EURUSD", "approved": True})
    await ledger.append_async("VERDICT", {"symbol": "XAUUSD", "approved": False})
    assert ledger.verify_integrity() is True

    # Truncate ledger on disk -> O(1) tail verifier must reject immediately
    (tmp_path / "audit.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(LedgerCorruptionError):
        ledger.append("VERDICT", {"symbol": "GBPUSD"})

    seen: list[dict] = []

    class _PostObs(IPostTradeInspectionPlugin):
        metadata = PluginMetadata(
            id="w3d_post_obs",
            name="W3D Post Obs",
            version="1.0.0",
            description="Post-trade test plugin",
            category=PluginCategory.RISK_RULE,
        )

        async def inspect_post_trade(self, session, deal_data) -> None:
            seen.append(dict(deal_data))

    reg = ModularRiskRegistry.get_instance()
    reg.register_post_trade_plugin(_PostObs())
    try:
        ran = await reg.run_post_trade_inspections(None, {"symbol": "EURUSD", "ticket": 101})
        assert ran >= 1 and any(d["ticket"] == 101 for d in seen)
    finally:
        reg._post_trade_plugins.pop("w3d_post_obs", None)
