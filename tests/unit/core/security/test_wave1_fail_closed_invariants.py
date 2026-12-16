"""Comprehensive fail-closed & SSOT invariants for Wave 1 remediations."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
import logging
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from httpx import ASGITransport, AsyncClient
from hypothesis import given, settings as hyp_settings, strategies as st
import pytest

from monika.application.agent.chat.action_execution import ActionExecutionComponent
from monika.application.agent.chat.pending_actions import PendingAction
from monika.application.analysis.tools.handlers.macro.sentiment_commodities import handle_get_vix
from monika.application.analysis.tools.handlers.market_data_handlers.quotes_prices import (
    handle_get_market_quote,
    handle_get_spread_snapshot,
)
from monika.application.execution.execution_service import ExecutionService
from monika.application.execution.service._emergency_kill_helpers import (
    cancel_pending_orders_before_flatten,
    disarm_sentinels_and_rearm_db_on_failure,
    verify_kill_switch_residual_positions,
)
from monika.application.execution.service.emergency_manager import EmergencyManagerComponent
from monika.application.execution.service.multi_account_adapter import MultiAccountBrokerAdapter
from monika.application.plugins.brokers.mt5_local.mt5_plugin import MT5LocalBrokerPlugin
from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard
from monika.core.config._section_resolvers import (
    is_explicit_paper_mode,
    is_live_broker_account_payload,
    resolve_mt5_config,
    resolve_mt5_magic,
)
from monika.core.config.trading_mode import resolve_trading_mode
from monika.core.exceptions import BrokerConnectionError, BrokerQueryError, BrokerUnavailableError
from monika.core.security.credential_vault import CredentialVault, SensitiveMaskingFilter
from monika.core.security.kill_switch import KillSwitchCoordinator
from monika.core.security.log_redactor import SensitiveDataFilter, redact_value_with
from monika.infrastructure.brokers.mt5_gateway_server import create_gateway_app
from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter


def test_trading_mode_ssot_conflicts_corrupt_and_dict_merges(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify resolve_trading_mode and _section_resolvers fail closed across conflicts and corrupt values."""
    spec_none = resolve_trading_mode(None)
    assert spec_none.is_paper is True and spec_none.source_section == "default_fail_closed"

    spec_dry_none = resolve_trading_mode("invalid", dry_run=True)
    assert spec_dry_none.is_paper is True and spec_dry_none.source_section == "dry_run"

    # Conflicting booleans + nested sub-dict merge + invalid numeric fallbacks
    conflict_settings = {
        "paper_trading": {
            "enabled": True,
            "initial_balance": "not_a_number",
            "streak_loss_policy": "   ",
            "streak_risk_scale_factor": True,
            "suspension_hours": "bad_int",
            "nested": {"a": 1, "keep": "x"},
        },
        "trading": {
            "paper_trading": {
                "enabled": False,
                "tp_detection_method": 123,
                "realistic_sl_tp_conflict": "",
                "max_paper_trade_holding_hours": "bad",
                "spread_realistic_multiplier": float("nan"),
                "nested": {"b": 2},
            }
        },
    }
    spec_conf = resolve_trading_mode(conflict_settings)
    assert spec_conf.is_paper is True
    assert spec_conf.had_conflict is True
    assert spec_conf.source_section == "conflict_fail_closed"
    assert spec_conf.initial_balance == Decimal("10000.0")
    assert spec_conf.explicit_initial_balance is None
    assert spec_conf.suspension_hours == 12
    assert spec_conf.extra["nested"] == {"a": 1, "keep": "x", "b": 2}
    as_dict = spec_conf.to_config_dict()
    assert as_dict["enabled"] is True
    assert as_dict["nested"] == {"a": 1, "keep": "x", "b": 2}

    # Corrupt node types and non-bool enabled fail closed
    spec_bad_enabled = resolve_trading_mode({"trading": {"paper_trading": {"enabled": "false"}}})
    assert spec_bad_enabled.is_paper is True and spec_bad_enabled.source_section == "default_fail_closed"

    spec_bad_node = resolve_trading_mode({"paper_trading": "invalid_node"})
    assert spec_bad_node.is_paper is True and spec_bad_node.source_section == "default_fail_closed"

    # Valid nested section + root bool True + valid explicit balance
    spec_tr = resolve_trading_mode({"trading": {"paper_trading": True}})
    assert spec_tr.is_paper is True and spec_tr.source_section == "trading.paper_trading"
    spec_root = resolve_trading_mode(
        {"paper_trading": True, "trading": {"paper_trading": {"initial_balance": 25000, "suspension_hours": -3}}}
    )
    assert spec_root.is_paper is True
    assert spec_root.suspension_hours == 12
    assert spec_root.explicit_initial_balance == Decimal("25000.0")

    # _section_resolvers edge branches
    assert is_explicit_paper_mode(None) is False
    assert is_explicit_paper_mode({"paper_trading": True}) is True
    assert is_live_broker_account_payload("not_a_dict") is False
    assert is_live_broker_account_payload({"is_paper": True}) is False
    assert is_live_broker_account_payload({"is_paper": False}) is True
    assert resolve_mt5_config(None) == {}
    monkeypatch.setenv("MT5_MAGIC_NUMBER", "not_an_int")
    assert resolve_mt5_magic({"trading": {"mt5": {"magic": "   "}}}, default=99) == 99


@hyp_settings(max_examples=40, deadline=None)
@given(
    root_val=st.one_of(st.booleans(), st.text(max_size=6), st.none()),
    tr_val=st.one_of(st.booleans(), st.text(max_size=6), st.none()),
    bal_val=st.one_of(
        st.none(),
        st.booleans(),
        st.floats(allow_nan=True, allow_infinity=True),
        st.text(max_size=8),
    ),
    dry_run=st.booleans(),
)
def test_hypothesis_trading_mode_always_fails_closed(root_val, tr_val, bal_val, dry_run: bool) -> None:
    """Property: resolve_trading_mode NEVER returns live mode on conflict, dry_run, or invalid flags."""
    settings_dict = {
        "paper_trading": {"enabled": root_val, "initial_balance": bal_val} if root_val is not None else None,
        "trading": {"paper_trading": {"enabled": tr_val}} if tr_val is not None else None,
    }
    spec = resolve_trading_mode(settings_dict, dry_run=dry_run)
    assert isinstance(spec.initial_balance, Decimal) and spec.initial_balance > 0
    if dry_run:
        assert spec.is_paper is True
    if root_val is True or tr_val is True:
        assert spec.is_paper is True
    if not isinstance(root_val, (bool, type(None))) or not isinstance(tr_val, (bool, type(None))):
        assert spec.is_paper is True
    if spec.explicit_initial_balance is not None:
        assert spec.explicit_initial_balance > 0


def test_kill_switch_coordinator_fsync_and_error_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify KillSwitchCoordinator fsync persistence, fail-closed OSError probing, and partial disarm errors."""
    import monika.core.security.kill_switch as ks_mod

    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)

    estop_ok, disk_ok = KillSwitchCoordinator.arm_local_sentinels(reason="ks_sync", actor="pytest", fsync=True)
    assert estop_ok is True and disk_ok is True
    snap = KillSwitchCoordinator.is_local_kill_active()
    assert snap.is_active is True and snap.estop_active is True and snap.disk_flag_active is True

    disarm_res = KillSwitchCoordinator.disarm_local_sentinels()
    assert disarm_res.success is True and disarm_res.still_active is False

    # OSError when os.replace fails + tmp cleanup OSError + arm_estop failure
    with monkeypatch.context() as mp:
        mp.setattr(ks_mod, "arm_estop", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("estop locked")))
        mp.setattr("os.replace", lambda *_a: (_ for _ in ()).throw(OSError("replace denied")))
        orig_unlink = Path.unlink

        def _failing_tmp_unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == "kill_switch.flag.tmp":
                raise OSError("cleanup locked")
            orig_unlink(self, missing_ok=missing_ok)

        mp.setattr(Path, "unlink", _failing_tmp_unlink)
        e2, d2 = KillSwitchCoordinator.arm_local_sentinels(reason="fail", actor="pytest", fsync=False)
        assert e2 is False and d2 is False

    # Probe OSError -> fails closed
    with monkeypatch.context() as mp:
        mp.setattr(ks_mod, "is_estop_active", lambda: False)
        orig_exists = Path.exists

        def _failing_exists(self: Path) -> bool:
            if self.name == "kill_switch.flag":
                raise OSError("disk unreachable")
            return orig_exists(self)

        mp.setattr(Path, "exists", _failing_exists)
        snap_err = KillSwitchCoordinator.is_local_kill_active()
        assert (
            snap_err.is_active is True
            and snap_err.disk_flag_active is True
            and "disk unreachable" in (snap_err.error or "")
        )

    # Disarm when disarm_estop raises or estop stays active without IO error
    with monkeypatch.context() as mp:
        mp.setattr(ks_mod, "disarm_estop", lambda: (_ for _ in ()).throw(RuntimeError("estop immutable")))
        bad_disarm = KillSwitchCoordinator.disarm_local_sentinels()
        assert bad_disarm.success is False and "estop immutable" in (bad_disarm.error or "")

    with monkeypatch.context() as mp:
        mp.setattr(ks_mod, "disarm_estop", lambda: None)
        mp.setattr(
            KillSwitchCoordinator,
            "is_local_kill_active",
            classmethod(
                lambda _cls: SimpleNamespace(estop_active=True, disk_flag_active=False, is_active=True, error=None)
            ),
        )
        still_res = KillSwitchCoordinator.disarm_local_sentinels()
        assert still_res.success is False and "remains active" in (still_res.error or "")


def test_log_redactors_fail_closed_and_recursive_masking(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify SensitiveDataFilter and SensitiveMaskingFilter scrub nested objects and fail closed on error."""
    import monika.core.security.log_redactor as lr_mod

    vault_inst = CredentialVault()
    vault_inst.register_secret("SuperSecretValue99")
    flt_mask = SensitiveMaskingFilter(vault_instance=vault_inst)
    rec = logging.LogRecord(
        name="t",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Token sk-ant-1234567890abcdefghij",
        args=({"password": "raw_password", "nested": ["SuperSecretValue99"]},),
        exc_info=None,
    )
    rec.exc_text = "Trace with SuperSecretValue99"
    rec.stack_info = "Stack with SuperSecretValue99"
    assert flt_mask.filter(rec) is True
    assert "SuperSecretValue99" not in str(rec.args)
    assert "SuperSecretValue99" not in (rec.exc_text or "")
    assert "SuperSecretValue99" not in (rec.stack_info or "")

    # SensitiveDataFilter outer exception -> fail-closed overwrite
    flt_data = SensitiveDataFilter()
    monkeypatch.setattr(lr_mod, "redact_sensitive_text", lambda _s: (_ for _ in ()).throw(RuntimeError("regex boom")))
    rec_bad = logging.LogRecord(
        name="t",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="RAW_SECRET_ABC",
        args=("arg_secret",),
        exc_info=None,
    )
    assert flt_data.filter(rec_bad) is True
    assert rec_bad.msg == "[REDACTED: log filter error]"
    assert rec_bad.args == ()
    assert redact_value_with(123, lambda s: s) == 123


@pytest.mark.asyncio
async def test_broker_and_gateway_fail_closed_contracts() -> None:
    """Verify BrokerQueryError propagation on None/error broker responses and gateway HTTP 503 mapping."""
    err_obj = BrokerQueryError("ipc down", details={"op": "positions"})
    assert isinstance(err_obj, BrokerUnavailableError)
    assert isinstance(err_obj, BrokerConnectionError)
    assert "ipc down" in str(err_obj)
    assert err_obj.to_dict()["error"] == "BrokerQueryError"

    # MT5LiveAdapter history + None/empty payloads + re-raise BrokerQueryError
    mt5_stub = SimpleNamespace(
        get_deal_history=AsyncMock(return_value=[{"ticket": 1}]),
        get_order_history=AsyncMock(return_value=[{"ticket": 2}]),
        get_open_positions=AsyncMock(return_value=None),
        get_account_info=AsyncMock(return_value={}),
    )
    adapter = MT5LiveAdapter(mt5_client=mt5_stub, dry_run=False)
    assert await adapter.get_deal_history() == [{"ticket": 1}]
    assert await adapter.get_order_history() == [{"ticket": 2}]
    mt5_stub.get_deal_history = AsyncMock(side_effect=RuntimeError("deals down"))
    mt5_stub.get_order_history = AsyncMock(side_effect=RuntimeError("hist down"))
    with pytest.raises(BrokerQueryError):
        await adapter.get_deal_history()
    with pytest.raises(BrokerQueryError):
        await adapter.get_order_history()
    with pytest.raises(BrokerQueryError):
        await adapter.get_open_positions()
    with pytest.raises(BrokerQueryError):
        await adapter.get_positions()
    with pytest.raises(BrokerQueryError):
        await adapter.get_account_info()

    # Adapter with no history methods returns [] cleanly when live, and dry_run returns [] immediately
    min_adapter = MT5LiveAdapter(mt5_client=SimpleNamespace(), dry_run=False)
    assert await min_adapter.get_deal_history() == []
    assert await min_adapter.get_order_history() == []
    dry_adapter = MT5LiveAdapter(mt5_client=SimpleNamespace(), dry_run=True)
    assert await dry_adapter.get_deal_history() == []
    assert await dry_adapter.get_order_history() == []

    # Direct BrokerQueryError re-raise branch
    mt5_direct_q = SimpleNamespace(
        get_open_positions=AsyncMock(side_effect=BrokerQueryError("direct err")),
        get_account_info=AsyncMock(side_effect=BrokerQueryError("acct direct")),
    )
    adapter_dq = MT5LiveAdapter(mt5_client=mt5_direct_q, dry_run=False)
    with pytest.raises(BrokerQueryError, match="direct err"):
        await adapter_dq.get_open_positions()
    with pytest.raises(BrokerQueryError, match="direct err"):
        await adapter_dq.get_positions()
    with pytest.raises(BrokerQueryError, match="acct direct"):
        await adapter_dq.get_account_info()

    # MT5LocalBrokerPlugin returning None on get_open_positions
    plugin = MT5LocalBrokerPlugin()
    plugin.mt5_client = SimpleNamespace(get_open_positions=AsyncMock(return_value=None))
    with pytest.raises(BrokerQueryError):
        await plugin.get_open_positions()

    # FastAPI gateway maps BrokerConnectionError / BrokerQueryError -> HTTP 503
    gw_broker = MagicMock()
    gw_broker.get_positions = AsyncMock(side_effect=BrokerQueryError("terminal ipc offline"))
    app = create_gateway_app(gw_broker, auth_token="super-secret-gateway-token-123456")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/positions", headers={"Authorization": "Bearer super-secret-gateway-token-123456"})
        assert resp.status_code == 503


@pytest.mark.asyncio
async def test_execution_chat_market_and_protocol_fail_closed(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify execution verification failure, partial close query failure, VIX/spread fail-closed, and brief DB penalty."""
    # 1. MultiAccountBrokerAdapter master account failure skips slave replication fail-closed
    master_fail_acc = SimpleNamespace(
        submit_order=AsyncMock(return_value={"success": True, "ticket": 100}),
        get_account_info=AsyncMock(side_effect=BrokerQueryError("master acc down")),
    )
    slave_sub = SimpleNamespace(submit_order=AsyncMock())
    ma = MultiAccountBrokerAdapter(master_adapter=master_fail_acc, slaves={"s1": slave_sub})
    res_ma = await ma.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
    assert res_ma["success"] is True
    assert "Master account query failed" in res_ma["slaves_replicated"]["s1"]["error"]
    slave_sub.submit_order.assert_not_awaited()

    # 2. EmergencyManager.close_positions_batch fails closed on BrokerQueryError
    em = EmergencyManagerComponent()
    em.settings = {"paper_trading": {"enabled": False}}
    em.dry_run = False
    em.broker_adapter = SimpleNamespace(get_open_positions=AsyncMock(side_effect=BrokerQueryError("pos down")))
    res_batch = await em.close_positions_batch()
    assert res_batch["success"] is False and "Broker position query failed" in res_batch["error"]

    # 3. EmergencyManager.kill_switch marks liquidation_verified=False when post-close verify raises
    import monika.application.execution.service.emergency_manager as em_mod
    import monika.infrastructure.database.db as db_mod

    @asynccontextmanager
    async def _db_ctx(*_args, **_kwargs):
        yield db_session

    with monkeypatch.context() as mp:
        mp.setattr(db_mod, "get_session", _db_ctx)
        mp.setattr(em_mod, "get_session", _db_ctx)
        mp.setattr(
            em_mod,
            "AgentNotifier",
            lambda: SimpleNamespace(send_critical=AsyncMock(side_effect=RuntimeError("tg down"))),
        )
        mp.setattr(asyncio, "sleep", AsyncMock())
        em_ks = ExecutionService(
            settings={"paper_trading": {"enabled": False}},
            mt5_client=SimpleNamespace(),
            dry_run=False,
        )
        em_ks.broker_adapter = SimpleNamespace(
            get_orders=AsyncMock(return_value=[]),
            close_all_positions=AsyncMock(return_value={"closed": 0, "failed": 1, "total": 1, "errors": ["err"]}),
            get_open_positions=AsyncMock(side_effect=BrokerQueryError("verify ipc fail")),
        )
        ks_res = await em_ks.kill_switch("test_verify_fail")
        assert ks_res["liquidation_verified"] is False
        assert "verify ipc fail" in ks_res["verification_error"]

    # 4. ActionExecutionComponent partial_close_and_breakeven reports query failure cleanly
    class _DummyChat(ActionExecutionComponent):
        def __init__(self, exec_svc):
            self.execution_service = exec_svc
            self.settings = {}

    svc_pc = SimpleNamespace(
        close_position_by_ticket=AsyncMock(return_value={"success": True, "profit": 12.5}),
        mt5=SimpleNamespace(get_open_positions=AsyncMock(side_effect=BrokerQueryError("mt5 down"))),
    )
    import monika.application.agent.chat.action_execution as ae_mod

    @asynccontextmanager
    async def _pc_sess():
        yield MagicMock()

    monkeypatch.setattr(ae_mod, "get_session", _pc_sess)
    monkeypatch.setattr(
        ae_mod,
        "_get_chat_store",
        lambda: SimpleNamespace(get_position_entry_price_by_ticket=AsyncMock(return_value=None)),
    )
    out_pc = await _DummyChat(svc_pc)._execute_action(
        PendingAction("id1", "partial_close_and_breakeven", {"ticket": 42, "volume": 0.1}, "desc")
    )
    assert "Partial close of 0.1 lots on #42 succeeded" in out_pc and "mt5 down" in out_pc

    # 5. VIX fails closed on bool/NaN/non-positive close
    import monika.application.analysis.tools.handlers.macro.sentiment_commodities as sc_mod

    for bad_close in (True, float("nan"), 0.0):
        monkeypatch.setattr(
            sc_mod,
            "_market_store",
            lambda bc=bad_close: SimpleNamespace(
                list_vix_data=AsyncMock(return_value=[SimpleNamespace(close=bc, date=datetime(2026, 5, 1, tzinfo=UTC))])
            ),
        )
        vix_res = await handle_get_vix({}, session=object())
        assert vix_res["sentiment"] == "unknown"
        assert vix_res["latest"] is None
        assert "error" in vix_res and vix_res["warning"] is not None

    # 6. Spread snapshot & quote emit raw_spread_price, use spread_pip_unit, and fail closed when offline
    import monika.application.analysis.tools.handlers.market_data_handlers.quotes_prices as qp_mod

    monkeypatch.setattr(
        qp_mod,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_client=lambda _s: SimpleNamespace(
                get_current_price=AsyncMock(return_value={"bid": 2500.0, "ask": 2500.3})
            )
        ),
    )
    snap_ok = await handle_get_spread_snapshot({"symbols": ["XAUUSD"]}, settings={})
    xau_snap = snap_ok["spreads"]["XAUUSD"]
    assert xau_snap["raw_spread_price"] == pytest.approx(0.3)
    assert xau_snap["current_spread_pips"] == 3.0
    assert xau_snap["spread_status"] == "normal"

    quote_ok = await handle_get_market_quote({"symbol": "XAUUSD"}, settings={})
    assert quote_ok["raw_spread_price"] == pytest.approx(0.3)
    assert quote_ok["spread_pips"] == 3.0

    # Crossed/invalid bid-ask quote inside spread snapshot must fail closed to invalid_quote
    monkeypatch.setattr(
        qp_mod,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_client=lambda _s: SimpleNamespace(
                get_current_price=AsyncMock(return_value={"bid": -1.0, "ask": 0.0})
            )
        ),
    )
    snap_bad = await handle_get_spread_snapshot({"symbols": ["EURUSD"]}, settings={})
    assert snap_bad["spreads"]["EURUSD"]["spread_status"] == "invalid_quote"
    assert snap_bad["spreads"]["EURUSD"]["current_spread_pips"] is None

    monkeypatch.setattr(
        qp_mod,
        "_runtime_port",
        lambda: SimpleNamespace(get_broker_client=lambda _s: None),
    )
    snap_off = await handle_get_spread_snapshot({"symbols": ["EURUSD"]}, settings={})
    assert snap_off["spreads"]["EURUSD"]["spread_status"] == "unavailable"
    assert snap_off["spreads"]["EURUSD"]["current_spread_pips"] is None

    # 7. BriefContaminationGuard flags DB history failure fail-closed
    stub_store = SimpleNamespace(
        list_recent_briefs_since=AsyncMock(side_effect=RuntimeError("briefs table locked")),
        list_recent_dxy_closes=AsyncMock(return_value=[]),
        get_latest_vix_sample=AsyncMock(return_value=None),
    )
    safe, issues, score = await BriefContaminationGuard.validate_brief_integrity(
        None,
        {"currency_bias": {"USD": "neutral"}, "risk_sentiment": "mixed", "confidence": 0.8},
        store=stub_store,
    )
    assert safe is False
    assert score >= 0.50
    assert any("Sticky-currency check unavailable" in i for i in issues)

    # 8. Emergency kill helpers fallback & re-arm edge branches
    log_dummy = logging.getLogger("test.kill_helpers")
    res_skip = {"total": 0, "failed": 0}
    await verify_kill_switch_residual_positions(
        adapter=None,
        mt5_client=None,
        settings={},
        result=res_skip,
        max_retries=1,
        notifier_cls=MagicMock,
        resolve_magic_fn=lambda _s: 20250101,
        logger=log_dummy,
    )
    assert "liquidation_verified" not in res_skip

    res_mt5 = {"total": 1, "failed": 0}
    await verify_kill_switch_residual_positions(
        adapter=None,
        mt5_client=SimpleNamespace(get_open_positions=AsyncMock(return_value=[])),
        settings={},
        result=res_mt5,
        max_retries=1,
        notifier_cls=MagicMock,
        resolve_magic_fn=lambda _s: 20250101,
        logger=log_dummy,
    )
    assert res_mt5["liquidation_verified"] is True

    @asynccontextmanager
    async def _rearm_sess():
        yield db_session

    with monkeypatch.context() as mp:
        mp.setattr(
            KillSwitchCoordinator,
            "disarm_local_sentinels",
            classmethod(lambda _cls: SimpleNamespace(success=False, error="locked")),
        )
        ok_store = SimpleNamespace(upsert_config_value=AsyncMock())
        r_rearm = await disarm_sentinels_and_rearm_db_on_failure(
            session=None,
            order_store=ok_store,
            requested_by="op",
            get_session_fn=_rearm_sess,
            safe_commit_fn=AsyncMock(),
            logger=log_dummy,
        )
        assert r_rearm["success"] is False and "locked" in r_rearm["message"]
        ok_store.upsert_config_value.assert_awaited_once()

        bad_store = SimpleNamespace(upsert_config_value=AsyncMock(side_effect=RuntimeError("rearm err")))
        r_rearm_err = await disarm_sentinels_and_rearm_db_on_failure(
            session=None,
            order_store=bad_store,
            requested_by="op",
            get_session_fn=_rearm_sess,
            safe_commit_fn=AsyncMock(),
            logger=log_dummy,
        )
        assert r_rearm_err["success"] is False

    await cancel_pending_orders_before_flatten(
        adapter=SimpleNamespace(get_orders=AsyncMock(side_effect=RuntimeError("ord boom")), cancel_order=AsyncMock()),
        mt5_client=SimpleNamespace(cancel_all_pending_orders=AsyncMock(side_effect=RuntimeError("mt5 cancel boom"))),
        logger=log_dummy,
    )
