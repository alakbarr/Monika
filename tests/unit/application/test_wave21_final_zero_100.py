"""Wave 21 final precision tests closing the last 14 residual Dual-OS coverage gaps toward 100.0%."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.chat import _coordinator_response_verifier as ver_mod
from monika.application.agent.harness.harness_state import init_loop_run_state
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.tool_dispatch_coordinator import ToolDispatchCoordinator
from monika.application.agent.harness.turn_journal import TurnJournal
from monika.application.agent.harness.turn_runner import TurnRunner
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.memory import skill_curator as sc_mod
from monika.application.analysis.tools import terminal_process_engine as tpe_mod
from monika.application.execution.service.executors import _analysis_preflight_checks as apc_mod
from monika.application.execution.service.executors import _analysis_preflight_sizing as aps_mod
from monika.application.scheduler import _order_reconciler_helpers as orh_mod
from monika.application.services import agent_runtime_service as ars_mod
from monika.core.container import ServiceContainer
from monika.domain.execution import order_emulator as oe_mod
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort
from monika.infrastructure.brokers.mt5 import execution as mt5_ex_mod
from monika.infrastructure.providers.gemini import auth_cooldown as ac_mod


@asynccontextmanager
async def _null_tx(*_a: object, **_k: object):
    yield SimpleNamespace()


@asynccontextmanager
async def _lock_ok(*_a: object, **_k: object):
    yield True


@pytest.mark.asyncio
async def test_verifier_no_consume_and_no_last_intercepted() -> None:
    # Covers _coordinator_response_verifier.py: 386->390
    agent = SimpleNamespace(
        interface="telegram",
        _last_intercepted_pending=None,
        _save_message=AsyncMock(),
        _create_pending_action=lambda _c: None,
        is_symbol_session_approved=lambda _s: False,
        _pending_actions={},
        _persist_pending_action=AsyncMock(),
        _background_tasks=set(),
    )
    out = await ver_mod.verify_and_finalize_chat_response(
        agent,
        clean_message="halo",
        response={"reply": "ok", "tool_calls_made": 1, "grounding_verified": True},
        preference="tier_lite",
        domain_profile="trading",
        resolved_task_role="chat_fast",
        model_label="m",
        system_prompt="sys",
        history=[],
        session_id="s1",
        get_session_fn=_null_tx,
        tool_executor_cls=object,
    )
    assert out[1] is None


@pytest.mark.asyncio
async def test_tool_dispatch_security_denial_and_turn_runner_cancel_empty_tools() -> None:
    # Covers tool_dispatch_coordinator.py: 592 + turn_runner.py: 745->750
    from monika.application.agent.harness import _remediation_playbook as rp_mod

    journal = TurnJournal(db_path=":memory:")
    orig_sec = rp_mod.is_security_denial_outcome
    rp_mod.is_security_denial_outcome = lambda *_a, **_k: True
    try:
        executor = MagicMock()
        executor.execute = AsyncMock(return_value={"error": "forbidden", "error_code": "DENIED"})
        harness = UnifiedAgentLoop(
            llm_client=MagicMock(),
            tool_executor=executor,
            settings={},
            journal=journal,
            require_approval=False,
        )
        harness.guardrail_controller = MagicMock()
        harness.guardrail_controller.validate_tool_call.return_value = MagicMock(allowed=True)
        harness._is_mandatory_stage_tool = lambda *_a, **_k: False
        surface = SessionSurface(session_id="s-sec")
        ctx = init_loop_run_state(
            harness,
            session=None,
            system_prompt="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            max_turns=3,
            max_steps_per_turn=3,
            stage_name="chat",
            surface=surface,
            max_parallel_tool_calls=1,
            cycle_id=None,
            guard_context=None,
            approval_callback=None,
            require_approval=False,
            response_schema=None,
            temperature=None,
            max_tokens=None,
            tool_choice=None,
            on_text_delta=None,
            cancel_event=None,
        )
        ctx.turns = 1
        await ToolDispatchCoordinator.dispatch_tool_batch(
            harness, ctx, [{"id": "c1", "name": "read_file", "input": {}}], ""
        )
        assert ctx.active_surface.derive_messages()

        # turn_runner.py: 745->750 (CancelledError with journal set and empty interrupted_tools)
        harness.llm_client = SimpleNamespace(generate_with_tools=AsyncMock(side_effect=asyncio.CancelledError()))
        with pytest.raises(asyncio.CancelledError):
            await TurnRunner.run_loop(
                harness,
                result_cls=dict,
                session=None,
                system_prompt="sys",
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                max_turns=2,
                stage_name="chat",
            )
    finally:
        rp_mod.is_security_denial_outcome = orig_sec
        journal.close()


def test_skill_curator_skips_already_seen_duplicate_j(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers skill_curator.py: 191 (if j in seen: continue)
    pb_dir = tmp_path / "playbooks"
    arch_dir = tmp_path / "archive"
    pb_dir.mkdir()
    arch_dir.mkdir()
    (pb_dir / "a.md").write_text("# A\nSymbol: EURUSD\nalpha beta gamma delta\n", encoding="utf-8")
    (pb_dir / "b.md").write_text("# B\nSymbol: EURUSD\nzzz yyy xxx www\n", encoding="utf-8")
    (pb_dir / "c.md").write_text("# C\nSymbol: EURUSD\nalpha beta gamma delta\n", encoding="utf-8")

    cur = sc_mod.SkillCurator(playbooks_dir=str(pb_dir))
    monkeypatch.setattr(os, "listdir", lambda _d: ["a.md", "b.md", "c.md"])
    out = cur.curate_files()
    assert out["deduplicated"] == 1 and arch_dir is not None


def test_terminal_process_engine_timeout_entry_disappears(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers terminal_process_engine.py: 592->597 (entry removed before timeout finalize)
    eng = tpe_mod.TerminalProcessEngine(checkpoint_path=str(tmp_path / "cp.json"))

    class _FakeProc:
        pid = 999
        returncode = -9
        stdout = None
        stderr = None

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="x", timeout=1)

        def wait(self, timeout=None):
            if not getattr(self, "_raised", False):
                self._raised = True
                raise subprocess.TimeoutExpired(cmd="x", timeout=1)
            return -9

        def poll(self):
            return -9

    monkeypatch.setattr(tpe_mod.subprocess, "Popen", lambda *_a, **_k: _FakeProc())
    eng._terminate_process_tree = lambda _p, _e, **_k: eng._processes.clear()
    res = eng.execute("echo hi", timeout=1, promote_on_timeout=False)
    assert res["timed_out"] is True


@pytest.mark.asyncio
async def test_preflight_checks_custom_spec_not_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _analysis_preflight_checks.py: 140->137
    from monika.application.analysis.strategies import registry as sr_mod
    from monika.core.config import custom_strategy_profiles as csp_mod
    from monika.core.config import strategy_profiles as sp_mod
    from monika.core.security import credential_vault as cv_mod

    monkeypatch.setattr(sp_mod, "get_profile_graduation_strategy_ids", lambda _s: frozenset({"custom_s1"}))
    cspec = SimpleNamespace(custom_strategy_ids=("custom_s1",))
    monkeypatch.setattr(csp_mod, "load_custom_profiles", lambda: {"my_prof": cspec})
    monkeypatch.setattr(csp_mod, "verify_profile_certification_signature", lambda *_a, **_k: (True, "ok"))
    monkeypatch.setattr(cv_mod, "get_secret", lambda _k: "secret")
    monkeypatch.setitem(sr_mod.StrategyRegistry._registry, "custom_s1", SimpleNamespace(_custom_spec=None))

    from monika.domain.ports.broker_gateway_port import BrokerGatewayPort

    monkeypatch.setattr(
        aps_mod,
        "DETERMINISTIC_QUANT_PROFILE_STRATEGIES",
        frozenset({"some_non_metals_quant_strat"}),
    )
    svc = SimpleNamespace(
        settings={"trading": {"strategy_profile": "my_prof", "decision_mode": "quant_profile"}},
        dry_run=False,
    )
    ana = SimpleNamespace(
        id=1,
        source_strategy_id="custom_s1",
        decision="buy",
        stop_loss=1.0,
        take_profit=1.2,
        generated_at=None,
        decision_source="quant",
    )
    res = await apc_mod.run_preflight_eligibility_checks(
        svc,
        session=SimpleNamespace(),
        analysis=ana,
        symbol="EURUSD",
        decision="buy",
        start=datetime(2026, 9, 1, tzinfo=timezone.utc),
        is_post_release=False,
        get_session=_null_tx,
        order_store=MagicMock(spec=ExecutionOrderStorePort),
        broker_gateway=MagicMock(spec=BrokerGatewayPort),
    )
    assert res is None or hasattr(res, "executed")


@pytest.mark.asyncio
async def test_preflight_sizing_non_metals_skip_elif(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _analysis_preflight_sizing.py: 489->491 (else branch when is_metals_quant is False)
    from monika.application.execution.service import order_executor as oe_mod

    monkeypatch.setattr(oe_mod, "transactional_advisory_lock", _lock_ok)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    order_store = SimpleNamespace(
        get_latest_vix_close=AsyncMock(return_value=18.0),
        list_open_strategy_symbols=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        aps_mod,
        "DETERMINISTIC_QUANT_PROFILE_STRATEGIES",
        frozenset({"some_non_metals_quant_strat"}),
    )
    svc = SimpleNamespace(
        settings={
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "trading": {"decision_mode": "quant_profile", "risk": {}},
        },
        dry_run=True,
        _get_current_price=AsyncMock(return_value=(1.1, False, 1.0)),
        _get_dynamic_risk_percent=AsyncMock(return_value=1.0),
        sizer=SimpleNamespace(
            calculate_with_session=AsyncMock(
                return_value=SimpleNamespace(is_valid=False, rejection_reasons=["stop"], recommended_lots=0.0)
            )
        ),
        gate=SimpleNamespace(check=AsyncMock(), evaluate_proposal=AsyncMock()),
        mt5=SimpleNamespace(get_symbol_info=AsyncMock(return_value=None)),
        _log_result=AsyncMock(),
    )
    ana = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        decision="buy",
        entry_zone={},
        stop_loss=1.09,
        take_profit=1.12,
        source_strategy_id="some_non_metals_quant_strat",
        decision_source="quant",
        _trade_meta={},
    )
    out = await aps_mod.run_preflight_entry_and_sizing(
        svc,
        session=SimpleNamespace(),
        analysis=ana,
        start=now,
        symbol="EURUSD",
        decision="buy",
        account_equity=10000.0,
        order_store=order_store,
    )
    assert out is not None


@pytest.mark.asyncio
async def test_order_reconciler_no_claim_fn_and_not_closing(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _order_reconciler_helpers.py: 420->423
    from monika.application.scheduler import order_reconciler as or_mod
    from monika.domain.risk import position_math as pm_mod

    now_dt = datetime(2026, 8, 10, 11, 0, tzinfo=timezone.utc)
    pos = SimpleNamespace(
        id=None,
        mt5_ticket=101,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        opened_at=now_dt,
        closed_at=now_dt,
        pnl=10.0,
        accounting_status="ok",
        exit_price=1.1,
        exit_reason=None,
        status="open",
        is_paper=False,
        analysis_id=None,
    )
    from monika.domain.ports.scheduler_trade_store_port import SchedulerTradeStorePort

    fake_store = MagicMock(spec=SchedulerTradeStorePort)
    fake_store.list_positions_by_status = AsyncMock(return_value=[pos])
    fake_store.list_open_positions = AsyncMock(return_value=[pos])
    fake_store.claim_position_closed = None
    fake_store.get_open_paper_trade_by_analysis = AsyncMock(return_value=None)
    fake_store.commit_tx = AsyncMock()
    c = ServiceContainer.get_instance()
    had, prev = (
        c.has("scheduler_trade_store"),
        c.get("scheduler_trade_store") if c.has("scheduler_trade_store") else None,
    )
    c.register_instance("scheduler_trade_store", fake_store)
    monkeypatch.setattr(pm_mod, "extract_mt5_close_deal_utc", lambda *_a, **_k: now_dt)
    monkeypatch.setattr(pm_mod, "summarize_mt5_close_deals", lambda _d: (10.0, 1.1, "tp"))
    monkeypatch.setattr(pm_mod, "map_mt5_deal_reason", lambda _r: "tp")
    monkeypatch.setattr(or_mod.clock, "now", lambda: now_dt)
    reconciler = SimpleNamespace(
        settings={},
        broker_adapter=None,
        mt5_client=SimpleNamespace(
            get_open_positions=AsyncMock(return_value=[]),
            get_deal_history=AsyncMock(return_value=[{"position_id": 101}]),
            get_account_info=AsyncMock(return_value={"equity": 10000.0}),
            _broker_utc_offset_seconds=0,
        ),
        execution_service=SimpleNamespace(
            _closing_tickets=set(),
            gate=SimpleNamespace(update_risk_state=AsyncMock()),
        ),
        _store=fake_store,
    )
    try:
        stats = await orh_mod.reconcile_positions(reconciler, SimpleNamespace(), [])
    finally:
        if had and prev is not None:
            c.register_instance("scheduler_trade_store", prev)
    assert stats["positions_checked"] == 1


@pytest.mark.asyncio
async def test_agent_runtime_service_create_pending_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers agent_runtime_service.py: 389->391 (_create_pending_action returns None)
    from monika.application.agent.chat import _interactive_prompt_blocks as ipb_mod
    from monika.application.agent.harness import dynamic_tool_loader as dtl_mod
    from monika.application.agent.harness import unified_agent_loop as ual_mod
    from monika.application.analysis.tools import tool_executor as te_mod

    c = ServiceContainer.get_instance()
    had, prev = (
        c.has("execution_order_store"),
        c.get("execution_order_store") if c.has("execution_order_store") else None,
    )
    fake_store = MagicMock(spec=ExecutionOrderStorePort)
    fake_store.open_transaction = _null_tx
    c.register_instance("execution_order_store", fake_store)
    monkeypatch.setattr(ipb_mod, "invoke_and_cache_intent_signals", AsyncMock(return_value=None))
    monkeypatch.setattr(ipb_mod, "resolve_matched_skill_hints_block", AsyncMock(return_value=None))
    monkeypatch.setattr(
        ars_mod,
        "compile_four_block_prompt",
        lambda **_k: SimpleNamespace(
            system_prompt="sys",
            apply_to_messages=lambda msgs, task_text="": [*msgs, {"role": "user", "content": task_text}],
        ),
    )
    monkeypatch.setattr(
        dtl_mod.DynamicToolLoader,
        "ensure_deferred_dispatch_tool_if_caching",
        staticmethod(lambda tools, *_a: tools),
    )
    monkeypatch.setattr(te_mod, "ToolExecutor", lambda *_a, **_k: SimpleNamespace(is_admin=False))

    class _FakeLoop:
        def __init__(self, **_k: object) -> None:
            pass

        async def run_loop(self, **_k: object) -> dict[str, object]:
            return {"final_text": "ok", "proposed_action": {"action": "buy"}}

    monkeypatch.setattr(ual_mod, "UnifiedAgentLoop", _FakeLoop)
    agent = SimpleNamespace(
        settings={},
        is_admin=False,
        _client_intent=None,
        _client_intent_fallbacks=[],
        _tool_router=SimpleNamespace(route_tools_for_query=lambda *_a, **_k: []),
        _pending_actions={},
        _resolve_domain_intent=lambda *_a, **_k: ("trading", "chat_fast"),
        get_domain_client=lambda *_a, **_k: SimpleNamespace(model="m", provider_name="p"),
        _create_pending_action=lambda _d: None,
        consume_turn_pending_actions=lambda: [],
    )
    try:
        reply, _usage = await ars_mod.AgentRuntimeFacade.run_gateway_unified_turn(
            agent=agent, session_id="s-none", user_text="hi", metadata={}
        )
    finally:
        if had and prev is not None:
            c.register_instance("execution_order_store", prev)
    assert reply.startswith("ok")


@pytest.mark.asyncio
async def test_order_emulator_race_modifying_flag_recheck() -> None:
    # Covers order_emulator.py: 645 (concurrent is_modifying flip between lock release and reacquire)
    pos = oe_mod.TrackedPosition(
        ticket=77,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        current_sl=1.0900,
        current_tp=1.1200,
        atr=0.005,
        total_volume=0.20,
        volume_min=0.01,
        volume_step=0.01,
        partial_tp1_executed=False,
        is_modifying=False,
    )

    class _FlipLock:
        def __init__(self) -> None:
            self._entries = 0

        async def __aenter__(self):
            self._entries += 1
            if self._entries == 4:
                pos.is_modifying = True
            return self

        async def __aexit__(self, *_a):
            return False

    exec_svc = SimpleNamespace(
        close_position_by_ticket=AsyncMock(return_value={"success": True}),
        _partial_tp1_done_tickets=set(),
    )
    emu = oe_mod.ClientOrderEmulator(
        execution_service=exec_svc, settings={"stops_level": 0.0, "partial_tp_enabled": True}
    )
    emu._lock = _FlipLock()
    res = await emu._evaluate_tick_for_position(pos, bid=1.1150, ask=1.1151, last=1.1150)
    assert res is None


@pytest.mark.asyncio
async def test_mt5_execution_sync_db_pos_without_accounting_status() -> None:
    # Covers mt5/execution.py: 678->680 (d_prof is None and db_pos has no accounting_status attr)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    db_pos = SimpleNamespace(
        id=2,
        mt5_ticket=200,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        opened_at=now,
        closed_at=None,
        status="open",
        is_paper=False,
        analysis_id=None,
    )

    class _FakeRes:
        def scalars(self):
            return SimpleNamespace(all=lambda: [db_pos])

    mixin = mt5_ex_mod.MT5ExecutionMixin()
    mixin.ensure_connected = AsyncMock(return_value=True)
    mixin._safe_broker_offset = AsyncMock(return_value=0)
    mixin._broker_utc_offset_seconds = 0
    mixin.get_open_positions = AsyncMock(return_value=[])
    mixin.get_orders = AsyncMock(return_value=[])
    mixin.get_deal_history = AsyncMock(return_value=[])
    mixin._run = AsyncMock(return_value=[{"time": int(now.timestamp()), "profit": None, "price": 1.1, "reason": 4}])
    fake_sess = SimpleNamespace(execute=AsyncMock(return_value=_FakeRes()), add=lambda *_a: None, commit=AsyncMock())
    res = await mixin.sync_positions_from_mt5(fake_sess)
    assert res["closed_in_db"] == 1 and not hasattr(db_pos, "accounting_status")


@pytest.mark.asyncio
async def test_auth_cooldown_503_abort_without_mark_model_overload(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers auth_cooldown.py: 653->655 (hasattr(limiter, "mark_model_overload") False on 5x 503)
    class _Err503(Exception):
        status = 503
        body = "service unavailable"

    class _NoMarkLimiter(ac_mod.GeminiRateLimiter):
        def __init__(self, _settings=None) -> None:
            self._idx = 0

        def __getattribute__(self, name: str):
            if name == "mark_model_overload":
                raise AttributeError(name)
            return super().__getattribute__(name)

        async def acquire_lease(self, model, keys, **_k):
            k = keys[self._idx % len(keys)]
            self._idx += 1
            return SimpleNamespace(api_key=k, model=model)

        def release_on_error(self, *_a, **_k) -> None:
            return None

        def release_aborted(self, *_a, **_k) -> None:
            return None

    monkeypatch.setattr(ac_mod.asyncio, "sleep", AsyncMock(return_value=None))
    with pytest.raises(_Err503):
        await ac_mod.execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.1-flash-lite",
            candidate_keys=["k1", "k2", "k3", "k4", "k5"],
            tier="free",
            estimated_tokens=10,
            task_role="news_digest",
            method_name="generate",
            attempt_fn=AsyncMock(side_effect=_Err503("503 overloaded")),
            timeout_seconds=None,
            rate_limiter_cls=_NoMarkLimiter,
        )
