from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import importlib
import json
import sys
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest

import monika.domain.risk.portfolio_optimizer as po_mod
from monika.domain.risk._approval_models import (
    ApprovalRequest,
    ApprovalStatus,
    BoundedMandate,
    _to_secret_bytes,
    configure_mandate_secret,
    seal_request_decision,
    verify_approval_request_binding,
)
from monika.domain.risk._mandate_manager import (
    get_active_mandate,
    list_mandates,
    load_mandate_state,
    persist_mandate_state,
    revoke_mandate,
    validate_mandate,
)
from monika.domain.risk.approval_hub import ApprovalHub
from monika.domain.risk.approval_transport import (
    ApprovalRequestPayload,
    ApprovalTransport,
    compute_hmac_sha256,
    compute_sha256_digest,
    verify_hmac_sha256,
)
from monika.domain.risk.entry_evaluator import (
    evaluate_exit_verdict,
    evaluate_slave_limits,
    run_entry_evaluation,
)
from monika.domain.risk.portfolio_optimizer import (
    PortfolioOptimizer,
    _hrp_cluster_variance,
    _hrp_hierarchical_linkage,
    _HrpClusterNode,
    compute_hrp_weights,
    correlation_distance_matrix,
    project_vector_bounded_simplex,
)
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_gate import RiskGate, RiskVerdict
from monika.domain.risk.risk_state_manager import (
    apply_parameter_update,
    build_current_scorecard,
    clear_edge_pause,
    clear_expired_override,
    dispatch_post_eval_effects,
    fetch_current_risk_state,
    pause_trading_state,
    resume_trading_state,
    sync_override_from_db,
    update_risk_state_pnl,
)


def _sizing(symbol: str = "EURUSD", direction: str = "BUY", lots: float = 0.1) -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction=direction,
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=lots,
        recommended_lots=lots,
        rr_ratio=2.0,
        is_valid=True,
    )


def test_approval_models_and_transport_100() -> None:
    try:
        with pytest.raises(ValueError, match="must not be empty"):
            _to_secret_bytes(b"")
        with pytest.raises(ValueError, match="must not be empty"):
            _to_secret_bytes("   ")
        assert _to_secret_bytes("my_secret") == b"my_secret"

        configure_mandate_secret("new_secret", previous_secret="old_secret", key_id="k2")

        req_enum = ApprovalRequest(token="t_enum", status=ApprovalStatus.APPROVED)
        assert req_enum.status == ApprovalStatus.APPROVED
        req_unknown = ApprovalRequest(token="t_unk", status="custom_pending")
        assert req_unknown.status == "custom_pending"
        non_str_status: Any = 1
        req_non_str = ApprovalRequest(token="t_ns", status=non_str_status)
        assert req_non_str.expires_at > req_non_str.requested_at

        m_explicit = BoundedMandate(
            mandate_id="m_exp",
            operator="op",
            signature="explicit_sig",
        )
        assert m_explicit.signature == "explicit_sig"

        m_empty_sig = BoundedMandate(mandate_id="m_emp", operator="op", signature="x")
        m_empty_sig.signature = ""
        assert m_empty_sig.verify_integrity() is False

        m_old = BoundedMandate(mandate_id="m_old", operator="op")
        m_old.signature = m_old.compute_signature("old_secret")
        assert m_old.verify_integrity() is True
        m_old.signature = "0" * 64
        assert m_old.verify_integrity() is False

        d_old = m_old.to_dict()
        m_round = BoundedMandate.from_dict(d_old)
        assert m_round.mandate_id == "m_old"

        req_no_dig = ApprovalRequest(token="t_nd", request_digest=None, decision_digest="dec_keep")
        assert (
            seal_request_decision(
                req_no_dig,
                approved=True,
                decided_by="op",
                decided_at=time.time(),
                reason="ok",
                secret=b"new_secret",
                previous_secret=b"old_secret",
                key_id="k2",
            )
            == "dec_keep"
        )

        # verify_approval_request_binding digest mismatch branches (310, 312)
        hub = ApprovalHub(mandate_secret="new_secret", previous_mandate_secret="old_secret", key_id="k2")
        req_bind = hub.request_approval("TRADE", 2, "Test binding")
        hub.decide(req_bind.token, True, "op", reason="go")
        orig_req_dig = req_bind.request_digest
        req_bind.request_digest = "tampered_req"
        ok_req, msg_req = verify_approval_request_binding(
            req_bind, req_bind.token, secret=b"new_secret", previous_secret=b"old_secret", key_id="k2"
        )
        assert ok_req is False and "Request digest binding mismatch" in msg_req
        req_bind.request_digest = orig_req_dig
        req_bind.decision_digest = "tampered_dec"
        ok_dec, msg_dec = verify_approval_request_binding(
            req_bind, req_bind.token, secret=b"new_secret", previous_secret=b"old_secret", key_id="k2"
        )
        assert ok_dec is False and "Decision digest binding mismatch" in msg_dec

        # approval_transport branches (89->92, 95->99)
        assert len(compute_sha256_digest(b"raw_bytes")) == 64
        with pytest.raises(ValueError, match="non-empty bytes"):
            compute_hmac_sha256("msg", b"")
        assert verify_hmac_sha256("msg", "", b"sec") is False
        mac_plain = compute_hmac_sha256("msg", b"sec", key_id="")
        assert verify_hmac_sha256("msg", mac_plain, b"sec") is True
        assert verify_hmac_sha256("msg", "k1:deadbeef", b"sec", previous_secret=None, key_id="k2") is False
        assert verify_hmac_sha256("msg", "k1:deadbeef", b"sec", previous_secret=b"prev_sec", key_id="k2") is False
        assert verify_hmac_sha256("msg", "deadbeef", b"sec", previous_secret=None, key_id=None) is False

        req_pl_exp = ApprovalRequestPayload(
            token="t",
            action_type="a",
            level=1,
            description="d",
            details={},
            requested_at=1.0,
            expires_at=2.0,
            request_digest="explicit",
        )
        assert req_pl_exp.request_digest == "explicit"

        tr_hmac = ApprovalTransport(secret=b"s1", previous_secret=b"s0", key_id="k1")
        sealed = tr_hmac.seal_request({"k": 1})
        assert tr_hmac.verify_decision({"k": 1}, sealed) is True
        tr_sha = ApprovalTransport(secret=None)
        sealed_sha = tr_sha.seal_request({"k": 1})
        assert tr_sha.verify_decision({"k": 1}, sealed_sha) is True
    finally:
        configure_mandate_secret(None, previous_secret=None, key_id="k1")


@pytest.mark.asyncio
async def test_mandate_manager_and_approval_hub_100() -> None:
    # Sync loop error path in _schedule_mandate_persist
    hub_sync = ApprovalHub(mandate_secret="sec_main", previous_mandate_secret="sec_prev", key_id="k1")

    class _SetRepo:
        def __init__(self) -> None:
            self.store: dict[str, str] = {}

        async def set(self, k: str, v: str) -> None:
            self.store[k] = v

        async def get(self, k: str) -> str | None:
            return self.store.get(k)

    class _CfgRepo:
        def __init__(self) -> None:
            self.store: dict[str, str] = {}

        async def set_system_config_value(self, k: str, v: str, session=None) -> None:
            self.store[k] = v

        async def get_system_config_value(self, k: str, default=None, session=None) -> str | None:
            return self.store.get(k, default)

    repo_set = _SetRepo()
    repo_cfg = _CfgRepo()
    hub_sync.bind_mandate_repository(repo_set)
    with patch("monika.domain.risk.approval_hub.asyncio.get_running_loop", side_effect=RuntimeError("no loop")):
        hub_sync._schedule_mandate_persist()

    # Eviction paths: non-pending evicted first, then oldest pending when all pending (min max_requests=10)
    hub_ev = ApprovalHub(max_requests=10, mandate_secret="sec_main")
    hub_ev.request_approval("LOW", 0, "auto")
    for idx in range(9):
        hub_ev.request_approval(f"HIGH{idx}", 2, f"p{idx}")
    hub_ev.request_approval("HIGH_EXTRA", 2, "extra")
    assert len(hub_ev._requests) == 10

    hub_ev2 = ApprovalHub(max_requests=10, mandate_secret="sec_main")
    r_p1 = hub_ev2.request_approval("H0", 2, "p0")
    r_p2 = hub_ev2.request_approval("H1", 2, "p1")
    for idx in range(2, 10):
        hub_ev2.request_approval(f"H{idx}", 2, f"p{idx}")
    hub_ev2.request_approval("H_EXTRA", 2, "extra")
    assert r_p1.token not in hub_ev2._requests and r_p2.token in hub_ev2._requests

    # _effective_secrets override, listeners, get_request_status, mark_expired, mark_resolved
    assert hub_ev2._effective_secrets("custom")[0] == b"custom"

    seen_events: list[str] = []

    def _sync_listener(ev: str, _data: dict) -> None:
        seen_events.append(ev)

    hub_ev2.register_listener(_sync_listener)
    hub_ev2.register_listener(_sync_listener)
    assert hub_ev2.has_active_listeners is True
    await hub_ev2._emit_event("test.ev", {"x": 1})
    assert seen_events == ["test.ev"]

    assert hub_ev2.get_request_status("missing") is None
    assert hub_ev2.get_request_status(r_p2.token) == ApprovalStatus.PENDING
    assert hub_ev2.mark_expired("missing") is False
    r_p3 = hub_ev2.request_approval("H4", 2, "p4")
    assert hub_ev2.mark_expired(r_p3.token, reason="timed out") is True
    assert hub_ev2.mark_expired(r_p3.token, reason="second") is True
    assert hub_ev2.mark_resolved("missing", "approved") is False
    assert hub_ev2.mark_resolved(r_p3.token, "approved", operator="alice", reason="ok") is True
    r_p4 = hub_ev2.request_approval("H5", 2, "p5")
    assert hub_ev2.mark_resolved(r_p4.token, ApprovalStatus.REJECTED) is True

    # await_decision: concurrent waiters reusing existing_fut + non-pending status on TimeoutError
    r_wait = hub_ev2.request_approval("TRADE", 2, "wait test", ttl_seconds=2.0)

    async def _resolve_soon() -> None:
        await asyncio.sleep(0.02)
        hub_ev2.decide(r_wait.token, True, "op", reason="done")

    t_res = asyncio.create_task(_resolve_soon())
    res_a, res_b = await asyncio.gather(
        hub_ev2.await_decision(r_wait.token, timeout_seconds=1.0),
        hub_ev2.await_decision(r_wait.token, timeout_seconds=1.0),
    )
    await t_res
    assert res_a[0] is True and res_b[0] is True

    r_to = hub_ev2.request_approval("TRADE", 2, "timeout non-pending", ttl_seconds=2.0)
    await_task = asyncio.create_task(hub_ev2.await_decision(r_to.token, timeout_seconds=0.04))
    await asyncio.sleep(0.01)
    r_to.status = ApprovalStatus.REJECTED
    ok_to, msg_to = await await_task
    assert ok_to is False and "timed out" in msg_to

    # _mandate_manager compliance & persistence paths
    hub_m = ApprovalHub(mandate_secret="sec_main", previous_mandate_secret="sec_prev", key_id="k1")
    hub_m.bind_mandate_repository(repo_set)
    m_obj = hub_m.issue_mandate(operator="op", max_risk_pct=2.0, max_leverage=30.0)
    await asyncio.gather(*list(hub_m._persist_tasks), return_exceptions=True)

    assert (await asyncio.to_thread(lambda: validate_mandate(hub_m, "EURUSD", float("nan"))))[0] is False
    assert validate_mandate(hub_m, "EURUSD", 1.0, leverage=0.0)[0] is False
    assert validate_mandate(hub_m, "EURUSD", 1.0, current_daily_drawdown_pct=float("nan"))[0] is False
    assert validate_mandate(hub_m, "EURUSD", 1.0, leverage=100.0)[0] is False

    m_obj.status = "paused"
    m_obj.signature = m_obj.compute_signature(b"sec_main")
    assert "not active" in validate_mandate(hub_m, "EURUSD", 1.0)[1]

    m_obj.status = "revoked"
    hub_m._active_mandate_id = None
    assert "has been revoked" in validate_mandate(hub_m, "EURUSD", 1.0)[1]

    hub_m._active_mandate_id = m_obj.mandate_id
    assert get_active_mandate(hub_m, m_obj.mandate_id) is None
    m_exp = hub_m.issue_mandate(operator="op", ttl_days=1.0)
    m_exp.expires_at = time.time() - 10.0
    m_exp.status = "expired"
    assert get_active_mandate(hub_m, m_exp.mandate_id) is None

    m_other = hub_m.issue_mandate(operator="op")
    m_stale = hub_m.issue_mandate(operator="op")
    hub_m._revoked_mandate_ids.add(m_other.mandate_id)
    assert any(x.status == "revoked" for x in list_mandates(hub_m))
    ok_rev, _ = revoke_mandate(hub_m, m_other.mandate_id, operator="admin", reason="dup")
    assert ok_rev is True and hub_m._active_mandate_id == m_stale.mandate_id

    await persist_mandate_state(hub_m, None)
    await persist_mandate_state(hub_m, object())  # 261->exit
    await persist_mandate_state(hub_m, repo_cfg)  # 260
    await persist_mandate_state(hub_m, repo_set)
    assert await load_mandate_state(hub_m, None) is True
    assert await load_mandate_state(hub_m, object()) is True
    assert await load_mandate_state(hub_m, repo_cfg) is True
    assert await load_mandate_state(hub_m, repo_set) is True

    # previous_secret verification path in load_mandate_state (296, 307->310, 303->310)
    prev_rev_payload = json.dumps(
        {
            "revoked_ids": ["old_m"],
            "meta": {},
            "mac": hub_m._compute_revocation_mac({"old_m"}, b"sec_prev"),
        }
    )
    prev_mandate_d = m_stale.to_dict()
    m_tmp = BoundedMandate.from_dict(prev_mandate_d)
    prev_mandate_d["signature"] = m_tmp.compute_signature(b"sec_prev")
    repo_prev = SimpleNamespace(
        get_system_config_value=AsyncMock(side_effect=[prev_rev_payload, json.dumps(prev_mandate_d)]),
    )
    assert await load_mandate_state(hub_m, repo_prev) is True

    repo_null_act = SimpleNamespace(
        get=AsyncMock(side_effect=["", " null "]),
    )
    assert await load_mandate_state(hub_m, repo_null_act) is True

    repo_bad1 = SimpleNamespace(get=AsyncMock(side_effect=['{"revoked_ids": "bad"}', "null"]))
    assert await load_mandate_state(hub_m, repo_bad1) is False

    repo_bad2 = SimpleNamespace(get=AsyncMock(side_effect=["", "123"]))
    assert await load_mandate_state(hub_m, repo_bad2) is False

    tampered_dict = m_stale.to_dict()
    tampered_dict["signature"] = "0" * 64
    repo_bad3 = SimpleNamespace(get=AsyncMock(side_effect=["", json.dumps(tampered_dict)]))
    assert await load_mandate_state(hub_m, repo_bad3) is False


@pytest.mark.asyncio
async def test_entry_evaluator_and_risk_state_manager_100(db_session) -> None:
    gate = RiskGate(
        settings={"trading": {"risk": {"max_daily_drawdown_percent": 4.0}, "paper_trading": {"enabled": False}}},
        mt5_client=SimpleNamespace(get_account_info=AsyncMock(return_value={"equity": 10000.0})),
    )

    v_bad_live = await run_entry_evaluation(
        gate, db_session, "EURUSD", "BUY", _sizing(), account_equity="bad", is_paper=False, is_backtest=False
    )
    assert v_bad_live.approved is False and "live_equity_unavailable" in v_bad_live.checks_failed

    async def _bad_close_coro() -> tuple[bool, str]:
        try:
            await asyncio.sleep(10)
            return True, ""
        finally:
            raise RuntimeError("close failed")

    started_coro = _bad_close_coro()
    started_coro.send(None)

    gate_no_reg = RiskGate(
        settings={"trading": {"paper_trading": {"enabled": True}}},
    )
    gate_no_reg.modular_risk_registry = None
    with patch(
        "monika.domain.risk.entry_evaluator.build_entry_checks",
        return_value=[("not_coro", object()), ("failing_coro", started_coro)],
    ):
        v_ev = await run_entry_evaluation(
            gate_no_reg, None, "EURUSD", "BUY", _sizing(), account_equity=10000.0, is_backtest=True
        )
        assert v_ev.approved is False

    assert evaluate_exit_verdict("EURUSD", "bad", 1.0).approved is False

    gate_ks = RiskGate(settings={}, is_kill_switch_active=lambda: True)
    assert (await evaluate_slave_limits(gate_ks, "a1", "EURUSD", 0.1))[0] is False

    fc_q = SimpleNamespace(is_symbol_quarantined=lambda _s: True, is_symbol_blocked=lambda _s: False)
    gate_fc_q = RiskGate(settings={}, flash_crash_detector=fc_q)
    assert (await evaluate_slave_limits(gate_fc_q, "a1", "EURUSD", 0.1))[0] is False

    fc_b = SimpleNamespace(is_symbol_quarantined=lambda _s: False, is_symbol_blocked=lambda _s: True)
    gate_fc_b = RiskGate(settings={}, flash_crash_detector=fc_b)
    assert (await evaluate_slave_limits(gate_fc_b, "a1", "EURUSD", 0.1))[0] is False

    fc_ok = SimpleNamespace(is_symbol_quarantined=lambda _s: False, is_symbol_blocked=lambda _s: False)
    gate_fc_ok = RiskGate(settings={}, flash_crash_detector=fc_ok)
    assert (await evaluate_slave_limits(gate_fc_ok, "a1", "EURUSD", 0.1, slave_info=None))[0] is True

    assert (await evaluate_slave_limits(gate, "a1", "EURUSD", "bad"))[0] is False
    assert (await evaluate_slave_limits(gate, "a1", "EURUSD", -0.1))[0] is False
    assert (await evaluate_slave_limits(gate, "a1", "EURUSD", 150.0))[0] is False
    assert (await evaluate_slave_limits(gate, "a1", "EURUSD", 0.1, slave_info={"free_margin": 0.0}))[0] is False
    assert (await evaluate_slave_limits(gate, "a1", "EURUSD", 0.1, slave_info={"free_margin": "bad"}))[0] is False
    assert (await evaluate_slave_limits(gate, "a1", "EURUSD", 0.1, slave_info={"margin_free": 5000.0}))[0] is True

    # risk_state_manager branches (62->65, 98->100, 119->121, 140->142, 197->207, 228->233, 237->256, 290->295, 372->375, 414..556)
    apply_parameter_update(gate, {"trading": {"risk": "invalid"}})
    gate_cfg = RiskGate(settings={"trading": {"risk": {"max_daily_drawdown_percent": 4.0}}})
    apply_parameter_update(
        gate_cfg,
        {
            "ttl_seconds": 100.0,
            "max_daily_drawdown_percent": 3.5,
            "max_weekly_drawdown_pct": 12.0,
            "max_portfolio_heat_pct": 5.0,
            "max_concurrent_positions": 4,
            "max_daily_trades": 5,
            "us_equity_max_concurrent": 6,
            "metals_max_concurrent": 1,
            "metals_risk_multiplier": 0.7,
            "slot_decay_weights": [1.0, 0.5],
            "risk_per_trade_pct": 0.8,
            "correlation_limit": 2,
            "news_window_minutes": 10,
            "correlation_threshold": 0.7,
        },
    )
    # Second ttl update hits already-populated _risk_override_baseline (62->65)
    apply_parameter_update(gate_cfg, {"ttl_seconds": 50.0, "max_daily_drawdown_percent": 3.0})
    assert clear_expired_override(gate_cfg, now_ts=time.time() - 10.0) is False

    # Non-dict settings branches (98->100, 119->121) + dict settings restore (120)
    assert clear_expired_override(gate_cfg, now_ts=time.time() + 1000.0) is True
    apply_parameter_update(gate_cfg, {"ttl_seconds": 50.0, "max_daily_drawdown_percent": 3.0})
    saved_settings = gate_cfg.settings
    gate_cfg.settings = None
    apply_parameter_update(gate_cfg, {"max_daily_drawdown_percent": 3.2})
    assert clear_expired_override(gate_cfg, now_ts=time.time() + 1000.0) is True
    gate_cfg.settings = saved_settings

    gate_cfg._risk_override_expires_at = 1.0
    gate_cfg._risk_override_baseline = {}
    assert clear_expired_override(gate_cfg, now_ts=10.0) is True

    gate_sync_none = RiskGate(settings={})
    with patch.object(gate_sync_none, "data_provider", return_value=None):
        await sync_override_from_db(gate_sync_none, None)

    for cfg_val in (
        None,
        "not_a_dict_or_json",
        '"just_a_string"',
        json.dumps({"expires_at": time.time() - 10.0, "max_daily_drawdown_percent": 2.0}),
        json.dumps({"expires_at": time.time() + 100.0, "max_daily_drawdown_percent": 2.5}),
    ):
        repo_sync = SimpleNamespace(
            get_system_config_value=AsyncMock(return_value=cfg_val),
            get_and_clear_risk_override=AsyncMock(return_value=None),
        )
        gate_s = RiskGate(settings={}, data_provider=repo_sync)
        await sync_override_from_db(gate_s, None)

    # Expired sync_override without get_and_clear_risk_override (140->142)
    repo_sync_noclr = SimpleNamespace(
        get_system_config_value=AsyncMock(
            return_value=json.dumps({"expires_at": time.time() - 10.0, "max_daily_drawdown_percent": 2.0})
        ),
    )
    await sync_override_from_db(RiskGate(settings={}, data_provider=repo_sync_noclr), None)

    verdict_ok = RiskVerdict(approved=True, symbol="EURUSD", proposed_lots=0.1, checks_passed=["ok"], checks_failed=[])
    for ledger_obj in (
        SimpleNamespace(append_async=AsyncMock()),
        SimpleNamespace(append_record=MagicMock()),
        SimpleNamespace(append_async=AsyncMock(side_effect=RuntimeError("ledger fail"))),
        SimpleNamespace(),  # 228->233
    ):
        gate_post = RiskGate(
            settings={},
            collaborators=SimpleNamespace(audit_ledger=ledger_obj),
            data_provider=SimpleNamespace(record_auto_unpause=AsyncMock(side_effect=RuntimeError("unpause err"))),
        )
        gate_post._pending_auto_unpause = {"risk_state_id": 1}
        await dispatch_post_eval_effects(gate_post, None, "EURUSD", "BUY", _sizing(), verdict_ok)

    # 197->207 & 237->256
    gate_post_none = RiskGate(settings={}, collaborators=SimpleNamespace(audit_ledger=None))
    gate_post_none._pending_auto_unpause = {"risk_state_id": 1}
    with (
        patch.object(gate_post_none, "data_provider", return_value=None),
        patch("monika.domain.ports.get_default_audit_ledger", return_value=None),
        patch("monika.domain.ports.get_default_event_publisher", return_value=None),
    ):
        await dispatch_post_eval_effects(gate_post_none, None, "EURUSD", "BUY", _sizing(), verdict_ok)

    with patch.object(gate_sync_none, "data_provider", return_value=None):
        with pytest.raises(RuntimeError, match="unavailable"):
            await update_risk_state_pnl(gate_sync_none, None, -10.0)
        with pytest.raises(RuntimeError, match="unavailable"):
            await pause_trading_state(gate_sync_none, None, "r")
        with pytest.raises(RuntimeError, match="unavailable"):
            await clear_edge_pause(gate_sync_none, None)
        with pytest.raises(RuntimeError, match="unavailable"):
            await resume_trading_state(gate_sync_none, None)

    repo_ops = SimpleNamespace(
        apply_risk_state_pnl_delta=AsyncMock(
            return_value={"daily_pnl": -10.0, "current_drawdown": -10.0, "newly_paused": False}
        ),
        set_trading_paused=AsyncMock(),
        get_system_config_value=AsyncMock(return_value=None),
        get_risk_gate_read_snapshot=AsyncMock(return_value={"state": None, "open_positions_count": 0}),
    )
    gate_ops = RiskGate(settings={}, data_provider=repo_ops)
    no_commit_sess = SimpleNamespace()
    await update_risk_state_pnl(gate_ops, no_commit_sess, -10.0, equity=10000.0)

    # newly_paused=True with notifier=None (290->295)
    repo_pause_hit = SimpleNamespace(
        apply_risk_state_pnl_delta=AsyncMock(
            return_value={"daily_pnl": -500.0, "current_drawdown": -500.0, "newly_paused": True, "reason": "dd"}
        )
    )
    with patch("monika.domain.ports.get_default_notifier", return_value=None):
        await update_risk_state_pnl(
            RiskGate(settings={}, data_provider=repo_pause_hit), no_commit_sess, -500.0, 10000.0
        )

    await pause_trading_state(gate_ops, no_commit_sess, "manual")

    gate_cb_err = RiskGate(
        settings={}, data_provider=repo_ops, is_kill_switch_active=lambda: (_ for _ in ()).throw(RuntimeError("cb err"))
    )
    with pytest.raises(PermissionError, match="Emergency halt"):
        await resume_trading_state(gate_cb_err, no_commit_sess, allow_clear_emergency=False)

    cleared = []
    gate_clear = RiskGate(
        settings={},
        data_provider=repo_ops,
        clear_kill_switch_callback=lambda: cleared.append(True),
    )
    with patch("monika.domain.ports.get_default_suspended_symbols_provider", return_value=None):
        await resume_trading_state(gate_clear, no_commit_sess, allow_clear_emergency=True, clear_disk_flag=True)
        await resume_trading_state(
            gate_clear, no_commit_sess, allow_clear_emergency=True, clear_disk_flag=False
        )  # 372->375
    assert cleared == [True]

    sc_provider = SimpleNamespace(
        count_daily_positions_and_paper_trades=AsyncMock(return_value=0),
        get_pause_and_kill_status=AsyncMock(return_value={"pause_configs": [], "risk_state": None}),
        get_recent_vix=AsyncMock(return_value=15.0),
        get_system_config_value=AsyncMock(return_value=None),
        get_user_preference=AsyncMock(return_value=None),
        get_open_positions=AsyncMock(return_value=[]),
        get_open_positions_detailed=AsyncMock(return_value=[]),
        get_latest_risk_state=AsyncMock(return_value=None),
        get_economic_calendar_events=AsyncMock(return_value=[]),
        get_recent_price_bars=AsyncMock(return_value=[]),
        get_macro_regime_inputs=AsyncMock(
            return_value={"dxy_val": 100.0, "real_yield_val": 1.0, "nominal_yield_val": 3.0}
        ),
        get_latest_timesfm_forecast=AsyncMock(return_value=None),
        get_daily_ohlcv_volumes=AsyncMock(return_value=[]),
        get_series_points=AsyncMock(return_value=[]),
        get_symbol_closes=AsyncMock(return_value={}),
        get_loss_streak=AsyncMock(return_value=0),
        get_recent_stop_losses=AsyncMock(return_value=0),
        get_conflicting_order=AsyncMock(return_value=None),
    )
    for mt5_client, is_p, sym_s, eq_arg in (
        (
            SimpleNamespace(
                get_account_info=AsyncMock(return_value={"is_cent_account": True, "normalized_equity": 5000.0})
            ),
            False,
            "XAUUSD",
            None,
        ),
        (SimpleNamespace(get_account_info=AsyncMock(side_effect=RuntimeError("timeout"))), False, "XAUUSD", None),
        (SimpleNamespace(get_account_info=AsyncMock(return_value="bad")), False, "USDJPY", None),  # 422->429, 432
        (SimpleNamespace(get_account_info=AsyncMock(return_value={"equity": -1.0})), False, "EURUSD", None),  # 424->429
        (None, True, "EURUSD", None),  # 417
        (None, False, "EURUSD", None),  # 418->429
        (None, False, "EURUSD", -5.0),  # 414->429
    ):
        gate_sc = RiskGate(
            settings={"trading": {"paper_trading": {"enabled": is_p}}},
            mt5_client=mt5_client,
            data_provider=sc_provider,
        )
        sc = await build_current_scorecard(gate_sc, None, symbol=sym_s, equity=eq_arg)
        assert sc["total_checks"] >= 20

    repo_snap_err = SimpleNamespace(get_risk_gate_read_snapshot=AsyncMock(side_effect=RuntimeError("db down")))
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo_snap_err):
        with pytest.raises(RuntimeError, match="db down"):
            await fetch_current_risk_state(session=no_commit_sess, settings={})

    repo_snap_ok = SimpleNamespace(
        get_risk_gate_read_snapshot=AsyncMock(return_value={"state": None, "open_positions_count": 0})
    )
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo_snap_ok):
        for broker_ret in ("not_dict", {"equity": None}, {"equity": -5.0}):
            with patch(
                "monika.domain.ports.get_default_broker_client",
                return_value=SimpleNamespace(get_account_info=AsyncMock(return_value=broker_ret)),
            ):
                st_zero_bal = await fetch_current_risk_state(
                    session=no_commit_sess,
                    settings={"paper_trading": {"enabled": True, "initial_balance": 0.0}},
                )
                assert st_zero_bal["current_equity"] is None


def test_portfolio_optimizer_100() -> None:
    syms = ["EURUSD", "GBPUSD", "AUDUSD", "USDCAD"]
    cov4 = np.array(
        [
            [0.04, 0.02, 0.01, 0.0],
            [0.02, 0.05, 0.01, 0.0],
            [0.01, 0.01, 0.03, 0.0],
            [0.0, 0.0, 0.0, 0.02],
        ]
    )
    ret4 = np.array([0.10, 0.12, 0.08, 0.06])
    opt = po_mod.PortfolioOptimizer(syms, cov4, ret4)

    # 36-38, 278-287: scipy ImportError fallback + mean_variance fallback under reload
    with patch.dict(sys.modules, {"scipy.optimize": None}):
        importlib.reload(po_mod)
        assert po_mod._HAS_SCIPY is False
        opt_no_sp = po_mod.PortfolioOptimizer(syms, cov4, ret4)
        mv = opt_no_sp.solve_mean_variance()
        assert np.isclose(sum(mv.weights.values()), 1.0, atol=1e-2)
        assert opt_no_sp.solve_hrp().converged is True
    importlib.reload(po_mod)
    opt = po_mod.PortfolioOptimizer(syms, cov4, ret4)
    assert po_mod.PortfolioOptimizer(
        ["A", "B"], np.zeros((2, 2)), np.array([0.05, 0.05])
    ).solve_mean_variance().converged in (True, False)

    # 71->81: binary search exhausting 60 iterations
    proj = project_vector_bounded_simplex(np.array([1e22, 0.0]), np.array([0.8, 0.8]))
    assert np.isclose(np.sum(proj), 1.0)

    # 129: compute_position_return_covariance non-2D
    assert po_mod.PortfolioOptimizer.compute_position_return_covariance(np.array([1.0]), [1.0]).ndim == 1

    # 200-201, 206-220, 216->211: ERC pure numpy fallback + zero-diagonal asset
    with patch("monika.core.native.rust_bridge.solve_risk_parity_f64", side_effect=RuntimeError("no rust")):
        erc = opt.solve_risk_parity_erc()
        assert erc.converged is True
        opt_zdiag = po_mod.PortfolioOptimizer(["A", "B"], np.array([[0.0, 0.0], [0.0, 0.04]]), np.array([0.05, 0.08]))
        assert opt_zdiag.solve_risk_parity_erc().converged is True

    # solve_turnover_aware pure-NumPy & metals shortfall & group cap redistribution (363->366, 370-395, 378, 418-441)
    opt_metals = po_mod.PortfolioOptimizer(
        ["XAUUSD", "XAGUSD"],
        np.array([[0.04, 0.01], [0.01, 0.05]]),
        np.array([0.1, 0.1]),
    )
    with patch("monika.core.native.rust_bridge.solve_turnover_aware_f64", return_value=None):
        res_m = opt_metals.solve_turnover_aware(
            prev_weights=np.array([0.5, 0.5]),
            group_map={"XAUUSD": "METALS", "XAGUSD": "METALS"},
            group_caps={"METALS": 0.25},
        )
        assert res_m.method == "turnover_aware"

    opt_mix = po_mod.PortfolioOptimizer(
        ["EURUSD", "GBPUSD", "XAUUSD"],
        np.array([[0.04, 0.02, 0.0], [0.02, 0.05, 0.0], [0.0, 0.0, 0.03]]),
        np.array([0.15, 0.14, 0.02]),
    )
    with patch("monika.core.native.rust_bridge.solve_turnover_aware_f64", side_effect=RuntimeError("no rust")):
        res_mix = opt_mix.solve_turnover_aware(
            prev_weights={"EURUSD": 0.6, "GBPUSD": 0.35, "XAUUSD": 0.05},
            max_weight=0.5,
            group_caps={"USD_MAJORS": 0.60, "METALS": 0.25, "ENERGY": 0.20},  # ENERGY has empty idx -> 378
        )
        assert res_mix.method == "turnover_aware"
        res_tight = opt_mix.solve_turnover_aware(
            prev_weights=np.array([0.45, 0.45, 0.10]),
            max_weight=0.20,
            group_caps={"USD_MAJORS": 0.30, "METALS": 0.25},
        )
        assert res_tight.method == "turnover_aware"

    assert po_mod.PortfolioOptimizer([], np.zeros((0, 0))).solve_hrp().converged is False
    assert po_mod.PortfolioOptimizer(["A"], np.array([[0.04]]), np.array([0.05])).solve_hrp().weights == {"A": 1.0}
    res_hrp = opt.solve_hrp()
    assert res_hrp.converged is True

    opt_zero = po_mod.PortfolioOptimizer(["A", "B", "C"], np.zeros((3, 3)), np.array([0.01, 0.02, 0.03]))
    assert opt_zero.solve_hrp().converged is True
    assert po_mod._hrp_cluster_variance(np.full((2, 2), float("nan")), [0, 1]) == 0.0
    assert po_mod._hrp_cluster_variance(np.array([[-1.0, 0.0], [0.0, -1.0]]), [0, 1]) == 0.0
    with patch("monika.domain.risk.portfolio_optimizer.np.sum", return_value=0.0):
        assert po_mod._hrp_cluster_variance(np.eye(2), [0, 1]) >= 0.0
        assert opt_zero.solve_hrp().converged is True

    assert po_mod.PortfolioOptimizer.hrp(pd.DataFrame()).converged is False
    assert po_mod.PortfolioOptimizer.hrp(pd.DataFrame({"EURUSD": [0.01, -0.01]})).weights == {"EURUSD": 1.0}
    assert po_mod.PortfolioOptimizer.hrp(pd.DataFrame({"EURUSD": [0.01], "GBPUSD": [0.02]})).converged is True
    df_hrp = pd.DataFrame(
        {"EURUSD": [0.01, -0.02, 0.03], "GBPUSD": [0.02, -0.01, 0.01], "USDJPY": [-0.01, 0.02, -0.02]}
    )
    assert po_mod.compute_hrp_weights(df_hrp).sum() == pytest.approx(1.0, abs=1e-4)
    assert po_mod.compute_hrp_weights(pd.DataFrame()).empty

    assert po_mod.correlation_distance_matrix(np.eye(2)).shape == (2, 2)
    root_nan = po_mod._hrp_hierarchical_linkage(np.full((3, 3), float("nan")))
    assert len(po_mod._hrp_quasi_diag_order(root_nan)) == 3
    # Non-finite pairwise distance in later iteration hits best_i == -1 fallback (634)
    root_huge = _hrp_hierarchical_linkage(
        np.array([[0.0, 1.7e308, 1.7e308], [1.7e308, 0.0, 1.7e308], [1.7e308, 1.7e308, 0.0]])
    )
    assert len(po_mod._hrp_quasi_diag_order(root_huge)) == 3
    leaf_only = _HrpClusterNode(0, leaf_id=0)
    assert leaf_only.is_leaf() is True and po_mod._hrp_quasi_diag_order(leaf_only) == [0]
    left_only = _HrpClusterNode(98, leaf_id=None, left=leaf_only, right=None)
    right_only = _HrpClusterNode(99, leaf_id=None, left=None, right=leaf_only)
    assert po_mod._hrp_quasi_diag_order(left_only) == [0]
    assert po_mod._hrp_quasi_diag_order(right_only) == [0]
