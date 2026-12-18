from __future__ import annotations

import asyncio
import builtins
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import psutil
import pytest

import monika.application.bootstrap as bootstrap_mod
import monika.application.orchestrator.entrypoints as entrypoints_mod
import monika.application.orchestrator.lifecycle as lifecycle_mod
from monika.application.orchestrator import (
    TradingAgent,
)
from monika.core.container import ServiceContainer


def _base_settings() -> dict:
    return {
        "environment": "test",
        "paper_trading": {"enabled": True, "initial_balance": 10000.0},
        "trading": {
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "asset_universe": ["EURUSD", "XAUUSD"],
            "decision_mode": "hybrid",
            "mt5": {"magic": 20250101},
            "schedule": {"tick_stream_interval_seconds": 0.01},
            "risk": {
                "flash_crash": {"check_interval_seconds": 1},
            },
            "position_guardian": {"check_interval_seconds": 1},
        },
        "execution": {"mt5_common_dir": ""},
    }


def _make_fake_ports():
    terminal_client = MagicMock()
    terminal_client.connect = AsyncMock(return_value=True)
    terminal_client.disconnect = AsyncMock()
    terminal_client.is_connected = AsyncMock(return_value=True)
    terminal_client.get_current_price = AsyncMock(return_value={"bid": 1.1, "ask": 1.1002, "last": 1.1001})

    hb_mgr = MagicMock()
    hb_mgr.get_watchdog.return_value = MagicMock()
    hb_mgr.run_forever = AsyncMock()
    hb_mgr.stop = AsyncMock()

    broker_adapter = MagicMock()
    broker_adapter.gateway_url = "sim://local"
    broker_adapter.ensure_connected = AsyncMock(return_value=True)
    broker_adapter.is_connected = AsyncMock(return_value=True)

    broker_gw = MagicMock()
    broker_gw.create_terminal_client.return_value = terminal_client
    broker_gw.resolve_broker.return_value = broker_adapter
    broker_gw.create_heartbeat_manager.return_value = hb_mgr
    broker_gw.is_live_terminal_broker.return_value = False

    notifier = MagicMock()
    notifier.flush_outbox_loop = AsyncMock()
    notifier.aclose = AsyncMock()
    notif_port = MagicMock()
    notif_port.create_notifier.return_value = notifier

    persistence_port = MagicMock()
    persistence_port.maintenance.initialize = AsyncMock()
    persistence_port.maintenance.close = AsyncMock()

    op_store = MagicMock()
    op_store.configure_llm_rate_limiters = MagicMock()

    orch_store = MagicMock()
    orch_store.open_tx = MagicMock()
    orch_store.run_startup_repair_ledger = MagicMock(return_value={"total_repairs": 0})
    orch_store.list_open_positions_and_emit_shutdown_event = AsyncMock(return_value=[])
    orch_store.disable_batched_telemetry = AsyncMock()
    orch_store.close_http_client_pools = AsyncMock()
    orch_store.get_latest_cycle_and_brief_timestamps = AsyncMock(
        return_value=SimpleNamespace(last_cycle_at=None, last_brief_generated_at=None)
    )
    orch_store.get_latest_news_digest_timestamp = AsyncMock(return_value=None)

    return {
        "broker_gateway_port": broker_gw,
        "notification_port": notif_port,
        "persistence_port": persistence_port,
        "service_operator_store": op_store,
        "orchestrator_store": orch_store,
    }


def _patch_ports(monkeypatch: pytest.MonkeyPatch, ports: dict[str, object]) -> None:
    import monika.core.container as container_mod

    orig_resolve = container_mod.resolve_port

    def _fake_resolve(key: str, iface: object = None, override: object = None):
        if override is not None:
            return override
        if key in ports:
            return ports[key]
        return orig_resolve(key, iface, override)

    monkeypatch.setattr(container_mod, "resolve_port", _fake_resolve)


@pytest.mark.asyncio
async def test_entrypoints_db_and_startup_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = _make_fake_ports()
    _patch_ports(monkeypatch, ports)

    await entrypoints_mod.init_db()
    ports["persistence_port"].maintenance.initialize.assert_awaited_once()
    await entrypoints_mod.close_db()
    await lifecycle_mod.close_db()
    assert ports["persistence_port"].maintenance.close.await_count == 2

    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///tmp.db")
    ok_sqlite_live = await entrypoints_mod.run_startup_checks({"paper_trading": {"enabled": False}})
    assert ok_sqlite_live is False

    delegate_mock = AsyncMock(return_value=True)
    monkeypatch.setattr(entrypoints_mod, "run_startup_checks", entrypoints_mod.run_startup_checks)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://localhost/db")
    # Also exercise SQLite allowed when paper trading is enabled
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///tmp.db")
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(entrypoints_mod.__dict__, "_delegate_startup_checks", delegate_mock)
        assert await entrypoints_mod.run_startup_checks({"paper_trading": {"enabled": True}}) is True
    delegate_mock.assert_awaited_once()


def test_entrypoints_pid_lock_lifecycle(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    pid_path = tmp_path / "nested" / "trading_agent.pid"
    monkeypatch.setattr(entrypoints_mod, "PID_FILE", str(pid_path))

    # 1. Acquire when PID file missing
    assert entrypoints_mod.acquire_single_instance_lock() is True
    assert pid_path.read_text(encoding="utf-8").strip() == str(os.getpid())

    # 2. Release removes file when owned by current PID
    entrypoints_mod.release_single_instance_lock()
    assert not pid_path.exists()

    # 3. Release ignores non-matching PID or missing file
    entrypoints_mod.release_single_instance_lock()
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text("999999", encoding="utf-8")
    entrypoints_mod.release_single_instance_lock()
    assert pid_path.exists()

    # 4. Existing empty / non-integer PID file is tolerated and replaced
    pid_path.write_text("", encoding="utf-8")
    assert entrypoints_mod.acquire_single_instance_lock() is True
    pid_path.write_text("not-a-pid", encoding="utf-8")
    assert entrypoints_mod.acquire_single_instance_lock() is True

    # 5. Same PID in file acquires cleanly
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    assert entrypoints_mod.acquire_single_instance_lock() is True

    # 6. Foreign dead PID / NoSuchProcess / non-python process acquires cleanly
    pid_path.write_text("424242", encoding="utf-8")
    monkeypatch.setattr(psutil, "pid_exists", lambda _pid: False)
    assert entrypoints_mod.acquire_single_instance_lock() is True

    pid_path.write_text("424243", encoding="utf-8")
    monkeypatch.setattr(psutil, "pid_exists", lambda _pid: True)
    monkeypatch.setattr(psutil, "Process", MagicMock(side_effect=psutil.NoSuchProcess(424243)))
    assert entrypoints_mod.acquire_single_instance_lock() is True

    pid_path.write_text("424244", encoding="utf-8")
    other_proc = MagicMock()
    other_proc.is_running.return_value = True
    other_proc.name.return_value = "notepad.exe"
    monkeypatch.setattr(psutil, "Process", MagicMock(return_value=other_proc))
    assert entrypoints_mod.acquire_single_instance_lock() is True

    # 7. Active foreign python process blocks lock
    pid_path.write_text("424245", encoding="utf-8")
    py_proc = MagicMock()
    py_proc.is_running.return_value = True
    py_proc.name.return_value = "python.exe"
    monkeypatch.setattr(psutil, "Process", MagicMock(return_value=py_proc))
    assert entrypoints_mod.acquire_single_instance_lock() is False

    # 8. Release swallows OSError when reading fails
    monkeypatch.setattr(os.path, "exists", lambda _p: True)
    monkeypatch.setattr(builtins, "open", MagicMock(side_effect=OSError("disk error")))
    entrypoints_mod.release_single_instance_lock()
    assert entrypoints_mod.acquire_single_instance_lock() is False


@pytest.mark.asyncio
async def test_entrypoints_amain_and_main_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.main as app_main

    ports = _make_fake_ports()
    _patch_ports(monkeypatch, ports)

    container = ServiceContainer()
    container.register("settings", _base_settings())

    monkeypatch.setattr(sys, "argv", ["monika", "--dry-run"])
    monkeypatch.setattr(app_main, "init_process_runtime", lambda: None)
    monkeypatch.setattr(bootstrap_mod, "get_registered_interface_overrides", lambda is_dry_run=False: {"k": is_dry_run})
    monkeypatch.setattr(bootstrap_mod, "bootstrap_application", lambda overrides=None, settings=None: container)

    # 1. Lock denied exits with 75
    monkeypatch.setattr(entrypoints_mod, "acquire_single_instance_lock", lambda: False)
    with pytest.raises(SystemExit) as exc_lock:
        await entrypoints_mod._amain()
    assert exc_lock.value.code == 75

    # 2. Startup check failure closes DB and exits 1
    monkeypatch.setattr(entrypoints_mod, "acquire_single_instance_lock", lambda: True)
    monkeypatch.setattr(entrypoints_mod, "init_db", AsyncMock())
    close_db_mock = AsyncMock()
    monkeypatch.setattr(entrypoints_mod, "close_db", close_db_mock)
    monkeypatch.setattr(entrypoints_mod, "run_startup_checks", AsyncMock(return_value=False))
    with pytest.raises(SystemExit) as exc_chk:
        await entrypoints_mod._amain()
    assert exc_chk.value.code == 1
    close_db_mock.assert_awaited_once()

    # 3. Normal _amain completes start() with dry_run=False and _shutdown_completed=False vs True
    monkeypatch.setattr(sys, "argv", ["monika"])
    monkeypatch.setattr(entrypoints_mod, "run_startup_checks", AsyncMock(return_value=True))
    start_mock = AsyncMock()
    monkeypatch.setattr(TradingAgent, "start", start_mock)
    close_db_mock.reset_mock()
    await entrypoints_mod._amain()
    assert start_mock.await_count == 1
    assert close_db_mock.await_count == 1

    async def _complete_start(self_agent):
        self_agent._shutdown_completed = True

    monkeypatch.setattr(TradingAgent, "start", _complete_start)
    close_db_mock.reset_mock()
    await entrypoints_mod._amain()
    assert close_db_mock.await_count == 0

    # 4. Synchronous main() paths
    monkeypatch.setattr(entrypoints_mod, "configure_event_loop", lambda: {})
    monkeypatch.setattr(entrypoints_mod, "release_single_instance_lock", lambda: None)
    monkeypatch.setattr(entrypoints_mod, "mark_clean_shutdown", lambda: None)
    monkeypatch.setattr(entrypoints_mod, "get_emergency_exit_code", lambda: 0)
    monkeypatch.setattr(entrypoints_mod, "_EMERGENCY_EXIT_CODE", None)

    monkeypatch.setattr(entrypoints_mod.asyncio, "run", lambda coro, **_kw: coro.close())
    with pytest.raises(SystemExit) as exc_ok:
        entrypoints_mod.main()
    assert exc_ok.value.code == 0

    monkeypatch.setattr(entrypoints_mod, "get_emergency_exit_code", lambda: 9)
    with pytest.raises(SystemExit) as exc_emerg:
        entrypoints_mod.main()
    assert exc_emerg.value.code == 9

    monkeypatch.setattr(entrypoints_mod, "get_emergency_exit_code", lambda: 0)

    def _raise_kb(coro, **_kw):
        coro.close()
        raise KeyboardInterrupt()

    monkeypatch.setattr(entrypoints_mod.asyncio, "run", _raise_kb)
    with pytest.raises(SystemExit) as exc_kb:
        entrypoints_mod.main()
    assert exc_kb.value.code == 0

    def _raise_sysexit(code):
        def _inner(coro, **_kw):
            coro.close()
            raise SystemExit(code)

        return _inner

    monkeypatch.setattr(entrypoints_mod.asyncio, "run", _raise_sysexit("str-code"))
    with pytest.raises(SystemExit) as exc_se0:
        entrypoints_mod.main()
    assert exc_se0.value.code == 0

    monkeypatch.setattr(entrypoints_mod.asyncio, "run", _raise_sysexit(3))
    with pytest.raises(SystemExit) as exc_se3:
        entrypoints_mod.main()
    assert exc_se3.value.code == 3

    def _raise_boom(coro, **_kw):
        coro.close()
        raise RuntimeError("boom")

    monkeypatch.setattr(entrypoints_mod.asyncio, "run", _raise_boom)
    monkeypatch.setattr(entrypoints_mod, "get_emergency_exit_code", lambda: 4)
    with pytest.raises(SystemExit) as exc_boom_e:
        entrypoints_mod.main()
    assert exc_boom_e.value.code == 4

    monkeypatch.setattr(entrypoints_mod, "get_emergency_exit_code", lambda: None)
    with pytest.raises(SystemExit) as exc_boom_1:
        entrypoints_mod.main()
    assert exc_boom_1.value.code == 1


@pytest.mark.asyncio
async def test_agent_builder_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = _make_fake_ports()
    _patch_ports(monkeypatch, ports)

    # Exercise TradingAgent default container path (line 156) and bootstrap_application fallback
    settings = _base_settings()
    bootstrap_container = ServiceContainer()
    monkeypatch.setattr(
        bootstrap_mod, "bootstrap_application", lambda settings=None, overrides=None: bootstrap_container
    )

    agent_default = TradingAgent(settings, dry_run=True)
    assert agent_default.container is not None
    # Force bootstrap fallback inside _init_components
    agent_default.container = None
    with pytest.MonkeyPatch.context() as mp:
        # Empty container -> constructs everything from scratch & tests exception/fallback paths
        agent_default._init_components()
        assert agent_default.execution_service is not None
        assert agent_default.position_supervisor is not None

        # Fire registered supervisor callbacks
        pos_sup = agent_default.position_supervisor
        evals = getattr(pos_sup, "_evaluators", {})
        if "position_guardian" in evals and agent_default.position_guardian is not None:
            monkeypatch.setattr(agent_default.position_guardian, "check_and_protect", AsyncMock())
            await evals["position_guardian"]([{"symbol": "EURUSD"}], {"balance": 10000})
            await evals["position_guardian"]([{"symbol": "EURUSD"}], {"balance": 10000})
            await evals["position_guardian"]([], {"balance": 10000})
        if "trailing_stop_manager" in evals and agent_default.trailing_stop_manager is not None:
            tsm = agent_default.trailing_stop_manager
            monkeypatch.setattr(tsm.state_cache, "is_fresh", lambda: False)
            monkeypatch.setattr(tsm.state_cache, "ensure_fresh", AsyncMock())
            tsm.order_emulator = MagicMock()
            tsm.order_emulator.get_all_tracked.return_value = [{"id": 1}]
            tsm.order_emulator.sync_positions = AsyncMock()
            monkeypatch.setattr(tsm, "run_once", AsyncMock())
            await evals["trailing_stop_manager"]([], {})
            await evals["trailing_stop_manager"]([{"symbol": "EUR/USD"}, {"bad": 1}, "x"], {})
            tsm.run_once.assert_awaited_once()

    # Exercise EventBus handlers, ConfigManager callbacks, pre-populated container, and factory branches
    pre_c = ServiceContainer()
    task_reg = MagicMock()
    ev_bus = MagicMock()
    subscribed_handlers = []

    def _capture_sub(evt_cls, fn, priority=0):
        subscribed_handlers.append((evt_cls, fn, priority))

    ev_bus.subscribe.side_effect = _capture_sub
    mt5_cli = MagicMock()
    mt5_cli._broker_utc_offset_seconds = 3600
    pre_exec = MagicMock()
    pre_exec.risk_gate = MagicMock()
    pre_exec.gate = MagicMock()
    pre_exec.trigger_circuit_breaker = AsyncMock()
    pre_exec.modify_position_sl_tp = AsyncMock()
    pre_fc = MagicMock()
    pre_tg = MagicMock()

    pre_c.register_instance("settings", _base_settings())
    pre_c.register_instance("task_registry", task_reg)
    pre_c.register_instance("event_bus", ev_bus)
    pre_c.register_instance("mt5_client", mt5_cli)
    pre_c.register_instance("broker_adapter", ports["broker_gateway_port"].resolve_broker({}))
    pre_c.register_instance("position_sizer", MagicMock())
    pre_c.register_instance("risk_gate", pre_exec.risk_gate)
    pre_c.register_instance("execution_service", pre_exec)
    pre_c.register_instance("flash_crash_detector", pre_fc)
    pre_c.register_instance("telegram_bot", pre_tg)

    agent2 = TradingAgent(_base_settings(), dry_run=False, container=pre_c)
    # Remove shutdown_event & _recovery_complete branches also covered:
    del agent2._recovery_complete
    pre_c.register_instance("shutdown_event", agent2.shutdown_event)
    agent2._recovery_complete = agent2.shutdown_event  # restore simple event for scheduler constructors
    agent2._init_components()
    assert agent2.telegram_bot is pre_tg

    # Invoke EventBus callbacks registered in _init_components
    for evt_cls, fn, _prio in subscribed_handlers:
        name = getattr(evt_cls, "__name__", "")
        if name == "OrderStateChangedEvent":
            await fn(SimpleNamespace(new_state="closed", symbol="EURUSD"))
            await fn(SimpleNamespace(to_state="open", symbol="XAUUSD"))
        elif name == "TickPriceEvent" and getattr(fn, "__name__", "") == "_on_ring_buffer_tick":
            from datetime import datetime, timezone

            await fn(
                SimpleNamespace(
                    symbol="EURUSD",
                    bid=1.1,
                    ask=1.1002,
                    last=1.1001,
                    timestamp=datetime.now(timezone.utc),
                )
            )
        elif name == "CircuitBreakerEvent":
            await fn(SimpleNamespace(component="EA", reason="magic", is_active=True))
            pre_exec.trigger_circuit_breaker.side_effect = RuntimeError("cb err")
            await fn(SimpleNamespace(component="EA", reason="magic", is_active=True))
            pre_exec.trigger_circuit_breaker.side_effect = None
            # Paper mode suppresses MQL5_EA_Bridge active pause, allows recovery
            prev_dry = agent2.dry_run
            agent2.dry_run = True
            await fn(SimpleNamespace(component="MQL5_EA_Bridge", reason="stale", is_active=True))
            await fn(SimpleNamespace(component="MQL5_EA_Bridge", reason="recovered", is_active=False))
            agent2.dry_run = prev_dry
            # Symbol-scoped flash crash quarantine requires >=3 distinct symbols in 60s before global quorum escalation
            await fn(
                SimpleNamespace(
                    component="flash_crash:US100", reason="move", scope="symbol", symbol="US100", is_active=True
                )
            )
            await fn(
                SimpleNamespace(
                    component="flash_crash:US500", reason="move", scope="symbol", symbol="US500", is_active=True
                )
            )
            await fn(
                SimpleNamespace(
                    component="flash_crash:XAUUSD", reason="move", scope="symbol", symbol="XAUUSD", is_active=True
                )
            )
            # Prune stale window entries + exec=None branch
            import time as _t

            real_mono = _t.monotonic
            _t.monotonic = lambda: real_mono() + 120.0
            try:
                await fn(
                    SimpleNamespace(
                        component="flash_crash:US30", reason="ok", scope="symbol", symbol="US30", is_active=False
                    )
                )
            finally:
                _t.monotonic = real_mono
            prev_ex = agent2.execution_service
            agent2.execution_service = None
            await fn(SimpleNamespace(component="EA", reason="noop", is_active=True))
            agent2.execution_service = prev_ex
        elif name == "RiskBreachEvent":
            await fn(SimpleNamespace(breach_type="DD", severity="critical", details="x"))
            pre_exec.trigger_circuit_breaker.side_effect = RuntimeError("rb err")
            await fn(SimpleNamespace(breach_type="DD", severity="emergency", details="x"))
            pre_exec.trigger_circuit_breaker.side_effect = None

    # Exercise PromptSectionRegistry injected callback & ConfigManager callbacks
    from monika.application.analysis.prompt.prompt_section_registry import get_prompt_section_registry

    psr = get_prompt_section_registry()
    if "harness_domain_lessons" in psr._sections:
        sec_fn = psr._sections["harness_domain_lessons"].provider
        assert isinstance(sec_fn({"domain": "TRADING"}), str)
        prev_hs = agent2.harness_service
        agent2.harness_service = None
        assert sec_fn(None) == ""
        agent2.harness_service = prev_hs

    # ConfigManager subscriptions
    if agent2.config_manager is not None:
        agent2.config_manager.publish("risk", {"max_risk": 1.0})
        pre_exec.risk_gate.update_parameters.side_effect = RuntimeError("bad cfg")
        agent2.config_manager.publish("risk", {"max_risk": 1.0})
        agent2.config_manager.publish("scheduler", {"analysis_cycle_hours": "4"})
        agent2.config_manager.publish("scheduler", {"analysis_cycle_hours": "-1"})
        agent2.config_manager.publish("scheduler", {})
        agent2.config_manager.publish("scheduler", {"analysis_cycle_hours": "bad"})
        agent2.config_manager.publish("all", _base_settings())
        assert mt5_cli._broker_utc_offset_seconds is None
        agent2.config_manager.publish("all", "not-a-dict")
        # Cover cycle_scheduler without update_schedule & update_schedule present & execution_service=None & mt5_client=None
        cs_with_upd = SimpleNamespace(update_schedule=MagicMock())
        agent2.cycle_scheduler = cs_with_upd
        agent2.config_manager.publish("scheduler", {"analysis_cycle_hours": "5"})
        cs_with_upd.update_schedule.assert_called_once_with(cycle_hours=5.0)
        agent2.cycle_scheduler = SimpleNamespace(cycle_hours=8.0)
        agent2.config_manager.publish("scheduler", {"analysis_cycle_hours": "6"})
        assert agent2.cycle_scheduler.cycle_hours == 6.0
        agent2.cycle_scheduler = None
        agent2.config_manager.publish("scheduler", {"analysis_cycle_hours": "6"})
        agent2.mt5_client = None
        agent2.config_manager.publish("all", _base_settings())
        agent2.config_manager.publish("scraping", {"min_browser_free_ram_mb": 350})
        ports["agent_runtime_ops_port"] = SimpleNamespace(
            configure_browser_runtime=MagicMock(side_effect=RuntimeError("no ops"))
        )
        try:
            agent2.config_manager.publish("scraping", {"min_browser_free_ram_mb": 350})
        finally:
            ports.pop("agent_runtime_ops_port", None)
        pre_exec.risk_gate = None
        # Also trigger _on_config_risk_update when rg was falsy at subscription time
        c_norg = ServiceContainer()
        fake_exec_norg = SimpleNamespace(dry_run=True, risk_gate=None, gate=None, modify_position_sl_tp=AsyncMock())
        c_norg.register_instance("execution_service", fake_exec_norg)
        with pytest.MonkeyPatch.context() as mp_rg:
            mp_rg.setattr(bootstrap_mod, "resolve_shared_risk_gate", lambda **_kw: None)
            agent_norg = TradingAgent(_base_settings(), dry_run=True, container=c_norg)
            agent_norg._init_components()
            agent_norg.config_manager.publish("risk", {"max_risk": 1.0})

    # Exercise exception branches during optional component setup in builder.py
    c3 = ServiceContainer()
    ports["broker_gateway_port"].resolve_broker.return_value = None
    c3.register_instance("telegram_bot_factory", MagicMock(side_effect=RuntimeError("tg fail")))
    monkeypatch.setattr(bootstrap_mod, "resolve_shared_risk_gate", lambda **_kw: None)

    import monika.application.scheduler.position_supervisor as ps_mod
    import monika.application.plugins.engine.engine as pe_mod
    import monika.application.scheduler.unified_cron_engine as uc_mod
    import monika.application.agent.monitors.process_guardian as pg_mod

    # Force shared risk_gate / execution_service None risk_gate branch inside scoped monkeypatch
    fake_exec = SimpleNamespace(dry_run=True, risk_gate=None, gate=None, modify_position_sl_tp=AsyncMock())
    c3.register_instance("execution_service", fake_exec)
    agent3 = TradingAgent(_base_settings(), dry_run=True, container=c3)
    with pytest.MonkeyPatch.context() as mp_exc:
        mp_exc.setattr(ps_mod, "PositionSupervisor", MagicMock(side_effect=RuntimeError("ps fail")))
        mp_exc.setattr(pe_mod, "PluginEngine", MagicMock(side_effect=RuntimeError("pe fail")))
        mp_exc.setattr(uc_mod, "get_unified_cron_engine", MagicMock(side_effect=RuntimeError("uc fail")))
        mp_exc.setattr(pg_mod, "GuardianSupervisor", MagicMock(side_effect=RuntimeError("pg fail")))
        agent3._init_components()
    assert agent3.risk_parameter_reloader is None
    assert agent3.guardian_supervisor is None
    assert agent3.position_supervisor is None

    # Cover telegram_bot_factory success path + fresh container without settings (587->588)
    c4 = ServiceContainer()
    c4.register_instance("telegram_bot_factory", lambda **_kw: SimpleNamespace(_activity_log=None, task_registry=None))
    c4.register_instance("recovery_complete_event", asyncio.Event())
    agent4 = TradingAgent(_base_settings(), dry_run=True, container=c4)
    agent4._init_components()
    assert agent4.telegram_bot is not None

    # Exercise event_bus=None and non-callable handlers + execution_service=None + harness error
    import monika.application.analysis.recursive_harness.service as rh_mod

    c5 = ServiceContainer()
    c5.register_instance("event_bus", None)
    monkeypatch.setattr(bootstrap_mod, "resolve_shared_execution_service", lambda **_kw: None)
    monkeypatch.setattr(rh_mod, "get_harness_service", MagicMock(side_effect=RuntimeError("rh fail")))
    agent5 = TradingAgent(_base_settings(), dry_run=True, container=c5)
    agent5._init_components()
    assert agent5.event_bus is None
    assert agent5.execution_service is None

    # Cover empty/filled OrderStateChangedEvent, non-on_tick components, and empty trailing/guardian hooks
    c6 = ServiceContainer()
    sub6 = []
    bus6 = SimpleNamespace(subscribe=lambda cls, fn, priority=0: sub6.append((cls, fn)))
    c6.register_instance("event_bus", bus6)
    c6.register_instance("flash_crash_detector", SimpleNamespace())
    monkeypatch.setattr(
        bootstrap_mod,
        "resolve_shared_execution_service",
        lambda **_kw: SimpleNamespace(
            dry_run=True, risk_gate=MagicMock(), gate=None, modify_position_sl_tp=AsyncMock()
        ),
    )
    monkeypatch.setattr(rh_mod, "get_harness_service", MagicMock(side_effect=RuntimeError("rh fail")))
    import monika.application.scheduler.position_guardian as pg_sched_mod
    import monika.application.scheduler.trailing_stop_manager as tsm_sched_mod

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pg_sched_mod, "PositionGuardian", lambda *_a, **_kw: SimpleNamespace())
        mp.setattr(tsm_sched_mod, "TrailingStopManager", lambda *_a, **_kw: SimpleNamespace())
        agent6 = TradingAgent(_base_settings(), dry_run=True, container=c6)
        agent6._init_components()
    for evt_cls, fn in sub6:
        name = getattr(evt_cls, "__name__", "")
        if name == "OrderStateChangedEvent":
            await fn(SimpleNamespace(new_state="filled", symbol="EURUSD"))
            await fn(SimpleNamespace(new_state="partial", symbol=""))
        elif name == "RiskBreachEvent":
            await fn(SimpleNamespace(breach_type="WARN", severity="low", details="ok"))
        elif name == "CircuitBreakerEvent":
            await fn(SimpleNamespace(component="EA", reason="clear", is_active=False))

    # Exercise CircuitBreakerEvent(is_active=True) & RiskBreachEvent(critical) when execution_service becomes None
    c7 = ServiceContainer()
    sub7 = []
    c7.register_instance("event_bus", SimpleNamespace(subscribe=lambda cls, fn, priority=0: sub7.append((cls, fn))))
    c7.register_instance(
        "execution_service", SimpleNamespace(dry_run=True, risk_gate=None, gate=None, modify_position_sl_tp=AsyncMock())
    )
    agent7 = TradingAgent(_base_settings(), dry_run=True, container=c7)
    agent7._init_components()
    agent7.execution_service = None
    for evt_cls, fn in sub7:
        name = getattr(evt_cls, "__name__", "")
        if name == "CircuitBreakerEvent":
            await fn(SimpleNamespace(component="EA", reason="trip", is_active=True))
        elif name == "RiskBreachEvent":
            await fn(SimpleNamespace(breach_type="DD", severity="critical", details="x"))

    # Cover trailing_stop evaluator branches when state_cache is fresh and order_emulator empty
    c8 = ServiceContainer()
    monkeypatch.setattr(bootstrap_mod, "resolve_shared_risk_gate", lambda **_kw: MagicMock())
    monkeypatch.setattr(
        bootstrap_mod,
        "resolve_shared_execution_service",
        lambda **_kw: SimpleNamespace(dry_run=True, risk_gate=None, gate=None, modify_position_sl_tp=AsyncMock()),
    )
    agent8 = TradingAgent(_base_settings(), dry_run=True, container=c8)
    agent8._init_components()
    evals8 = getattr(agent8.position_supervisor, "_evaluators", {})
    if "trailing_stop_manager" in evals8 and agent8.trailing_stop_manager is not None:
        tsm8 = agent8.trailing_stop_manager
        monkeypatch.setattr(tsm8.state_cache, "is_fresh", lambda: True)
        tsm8.state_cache.update_snapshot(open_symbols=set())
        tsm8.order_emulator = None
        await evals8["trailing_stop_manager"]([], {})
        tsm8.order_emulator = MagicMock()
        tsm8.order_emulator.get_all_tracked.return_value = []
        await evals8["trailing_stop_manager"]([], {})
        # Cover builder.py:307->314 (empty pos while state_cache has open_symbols -> run_once())
        monkeypatch.setattr(tsm8, "run_once", AsyncMock())
        tsm8.state_cache.update_snapshot(open_symbols={"EURUSD"})
        await evals8["trailing_stop_manager"]([], {})
        tsm8.run_once.assert_awaited_once()
        # Immediate repeat with unchanged count is throttled within 30s cadence
        await evals8["trailing_stop_manager"]([], {})
        tsm8.run_once.assert_awaited_once()
        # In-flight single-flight guard skips overlapping concurrent call
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _slow_run_once(**_kw):
            entered.set()
            await release.wait()

        monkeypatch.setattr(tsm8, "run_once", _slow_run_once)
        t_first = asyncio.create_task(evals8["trailing_stop_manager"]([{"symbol": "EURUSD"}, {"symbol": "XAUUSD"}], {}))
        await asyncio.wait_for(entered.wait(), timeout=1.0)
        await evals8["trailing_stop_manager"]([{"symbol": "EURUSD"}, {"symbol": "XAUUSD"}, {"symbol": "US500"}], {})
        release.set()
        await t_first
        # Verify recovery_event was wired into PositionSupervisor
        assert agent8.position_supervisor is not None
        assert agent8.position_supervisor._recovery_event is agent8._recovery_complete
