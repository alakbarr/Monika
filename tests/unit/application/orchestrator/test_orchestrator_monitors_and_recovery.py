from __future__ import annotations

import asyncio
import signal
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import monika.core.container as bootstrap_mod
import monika.application.orchestrator.lifecycle as lifecycle_mod
import monika.application.orchestrator.monitors as monitors_mod
import monika.application.orchestrator.recovery as recovery_mod
from monika.application.orchestrator import TradingAgent
from monika.core.container import ServiceContainer
from monika.core.primitives.event_bus import EventBus


class _FakeAsyncTx:
    def __init__(self, session: object = None) -> None:
        self._session = session or SimpleNamespace()

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *_args: object) -> None:
        return None


def _settings(**overrides) -> dict:
    base = {
        "environment": "test",
        "paper_trading": {"enabled": True, "initial_balance": 10000.0},
        "trading": {
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "asset_universe": ["EURUSD"],
            "decision_mode": "hybrid",
            "schedule": {
                "tick_stream_interval_seconds": 0.01,
                "warmup_timeout_seconds": 1.0,
                "catch_up_missed_cycles": True,
                "catch_up_overdue_multiplier": 1.5,
                "analysis_cycle_hours": 8.0,
                "timezone": "Asia/Jakarta",
                "cycle_times_local": ["07:00", "15:00", "20:00"],
            },
            "risk": {"flash_crash": {"check_interval_seconds": 1}},
            "position_guardian": {"check_interval_seconds": 1},
        },
        "data_quality": {"max_brief_age_analysis_hours": 12.0},
        "observability": {"otlp": {"enabled": False}},
    }
    base.update(overrides)
    return base


def _wire_fake_orch_ports(monkeypatch: pytest.MonkeyPatch, open_positions: list | None = None):
    orch_store = MagicMock()
    orch_store.open_tx = MagicMock(side_effect=lambda: _FakeAsyncTx())
    orch_store.run_startup_repair_ledger = MagicMock(return_value={"total_repairs": 1})
    orch_store.list_open_positions_and_emit_shutdown_event = AsyncMock(return_value=open_positions or [])
    orch_store.disable_batched_telemetry = AsyncMock()
    orch_store.close_http_client_pools = AsyncMock()
    orch_store.get_latest_cycle_and_brief_timestamps = AsyncMock(
        return_value=SimpleNamespace(last_cycle_at=None, last_brief_generated_at=None)
    )
    orch_store.get_latest_news_digest_timestamp = AsyncMock(return_value=None)

    notif_port = MagicMock()
    notif_port.send_critical = AsyncMock()
    notif_port.send_info = AsyncMock()

    broker_gw = MagicMock()
    broker_gw.is_live_terminal_broker.return_value = False

    persistence_port = MagicMock()
    persistence_port.maintenance.close = AsyncMock()

    ports = {
        "orchestrator_store": orch_store,
        "notification_port": notif_port,
        "broker_gateway_port": broker_gw,
        "persistence_port": persistence_port,
    }
    orig_resolve = bootstrap_mod.resolve_port

    def _fake_resolve(key: str, iface: object = None, override: object = None):
        if override is not None:
            return override
        if key in ports:
            return ports[key]
        return orig_resolve(key, iface, override)

    monkeypatch.setattr(bootstrap_mod, "resolve_port", _fake_resolve)
    return ports


@pytest.mark.asyncio
async def test_lifecycle_signal_handlers_start_and_shutdown(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.paths as core_paths

    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(lifecycle_mod, "mark_clean_shutdown", lambda: None)
    monkeypatch.setattr(lifecycle_mod, "set_emergency_exit_code", lambda _code: None)
    ports = _wire_fake_orch_ports(
        monkeypatch,
        open_positions=[
            SimpleNamespace(ticket=11, symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, sl=1.09, tp=1.12)
        ],
    )

    # 1. _register_signals paths
    agent = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    registered: dict[object, object] = {}
    monkeypatch.setattr(signal, "signal", lambda sig, fn: registered.setdefault(sig, fn))
    monkeypatch.setattr(signal, "SIGHUP", 99, raising=False)

    fake_loop = MagicMock()
    fake_loop.is_closed.return_value = False
    fake_loop.add_signal_handler.side_effect = NotImplementedError()
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: fake_loop)
    agent._register_signals()
    sigint_cb = registered[signal.SIGINT]
    sigint_cb(signal.SIGINT, None)
    assert fake_loop.call_soon_threadsafe.called
    fake_loop.is_closed.return_value = True
    sigint_cb(signal.SIGINT, None)
    assert agent.shutdown_event.is_set()
    agent.shutdown_event.clear()
    fake_loop.is_closed.return_value = False
    fake_loop.call_soon_threadsafe.side_effect = RuntimeError("closed")
    sigint_cb(signal.SIGINT, None)
    assert agent.shutdown_event.is_set()

    import monika.core.config.settings as cfg_settings

    sighup_cb = registered[99]
    agent.risk_parameter_reloader = MagicMock()
    rg_mock = MagicMock()
    agent.execution_service = SimpleNamespace(risk_gate=rg_mock)
    monkeypatch.setattr(cfg_settings, "load_all_config", lambda: {"reloaded": True})
    sighup_cb(99, None)
    assert agent.settings == {"reloaded": True}
    rg_mock.update_parameters.assert_called_once()

    monkeypatch.setattr(cfg_settings, "load_all_config", MagicMock(side_effect=RuntimeError("bad yaml")))
    sighup_cb(99, None)

    real_loop = asyncio.get_running_loop()
    monkeypatch.setattr(asyncio, "get_running_loop", MagicMock(side_effect=RuntimeError("no loop")))
    agent._register_signals()

    monkeypatch.setattr(asyncio, "get_running_loop", lambda: real_loop)
    loop_handlers: list[object] = []
    monkeypatch.setattr(real_loop, "add_signal_handler", lambda _sig, cb: loop_handlers.append(cb))
    agent._register_signals()
    assert len(loop_handlers) >= 1

    # SIGHUP=None branch + no-SIGHUP branch + no-reloader/no-risk_gate SIGHUP handler
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(signal, "SIGHUP", None, raising=False)
        agent._register_signals()
    with pytest.MonkeyPatch.context() as mp:
        mp.delattr(signal, "SIGHUP", raising=False)
        agent._register_signals()

    agent_plain = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    reg_plain: dict[object, object] = {}
    monkeypatch.setattr(signal, "signal", lambda sig, fn: reg_plain.setdefault(sig, fn))
    monkeypatch.setattr(asyncio, "get_running_loop", MagicMock(side_effect=RuntimeError("no loop")))
    agent_plain._register_signals()
    monkeypatch.setattr(cfg_settings, "load_all_config", lambda: {"plain": True})
    reg_plain[99](99, None)
    assert agent_plain.settings == {"plain": True}
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: real_loop)

    # 2. start() abort paths & dry_run=True error resilience
    import monika.application.agent.harness.turn_journal as tj_mod
    import monika.application.agent.monitors.startup_watchdog as sw_mod
    import monika.application.governance.run_manifest as rm_mod
    import monika.core.primitives.turn_marker as tm_mod
    import monika.core.telemetry.tracing.otlp_exporter as otlp_mod

    monkeypatch.setattr(sw_mod, "global_startup_watchdog", MagicMock())
    monkeypatch.setattr(
        otlp_mod,
        "global_otlp_exporter",
        MagicMock(
            configure=MagicMock(side_effect=RuntimeError("x")), shutdown=MagicMock(side_effect=RuntimeError("y"))
        ),
    )

    async def _quick_init():
        return None

    bad_stdout = SimpleNamespace(encoding="ascii", reconfigure=MagicMock(side_effect=RuntimeError("enc")))
    monkeypatch.setattr(sys, "stdout", bad_stdout)
    agent2 = TradingAgent(_settings(paper_trading={"enabled": False}), dry_run=False, container=ServiceContainer())
    agent2.dry_run = False
    monkeypatch.setattr(agent2, "_register_signals", lambda: None)
    monkeypatch.setattr(agent2, "_init_components", lambda: None)
    monkeypatch.setattr(agent2, "_post_restart_recovery", _quick_init)
    monkeypatch.setattr(sw_mod, "run_cold_start_preflight", AsyncMock(return_value={"ready": False}))
    await agent2.start()
    assert agent2.shutdown_event.is_set()

    agent3 = TradingAgent(_settings(paper_trading={"enabled": False}), dry_run=False, container=ServiceContainer())
    agent3.dry_run = False
    monkeypatch.setattr(agent3, "_register_signals", lambda: None)
    monkeypatch.setattr(agent3, "_init_components", lambda: None)
    monkeypatch.setattr(agent3, "_post_restart_recovery", _quick_init)
    monkeypatch.setattr(sw_mod, "run_cold_start_preflight", AsyncMock(side_effect=RuntimeError("pf err")))
    await agent3.start()
    assert agent3.shutdown_event.is_set()

    # 3. Full start() (all optional subsystems + task_registry register + pending task cancel + _shutdown)
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(encoding="utf-8", reconfigure=MagicMock()))
    monkeypatch.setattr(
        tj_mod,
        "get_turn_journal",
        lambda: SimpleNamespace(recover_pending_journals=lambda: {"broker_reconciliation_required": True}),
    )
    monkeypatch.setattr(
        tm_mod,
        "TurnMarkerManager",
        lambda: SimpleNamespace(
            check_interrupted=lambda: SimpleNamespace(task_type="cycle", session_id="s1", symbol="EURUSD", attempts=2)
        ),
    )
    monkeypatch.setattr(rm_mod.RunManifestGenerator, "generate", MagicMock(side_effect=RuntimeError("no git")))
    monkeypatch.setattr(
        sw_mod,
        "run_cold_start_preflight",
        AsyncMock(return_value={"ready": True, "broker_ping": True, "positions_reconciled": True}),
    )

    never_ev = asyncio.Event()

    async def _never_ending():
        await never_ev.wait()

    def _stub_bg_loops(target_agent: TradingAgent) -> None:
        for attr in (
            "_post_restart_recovery",
            "_run_dashboard",
            "_run_position_sync_loop",
            "_run_position_guardian_loop",
            "_run_mt5_health_monitor",
            "_run_friday_close_monitor",
            "_run_flash_crash_detector",
            "_run_tick_stream_loop",
            "_run_floating_drawdown_monitor",
            "_run_margin_monitor",
            "_run_paper_trade_monitor",
            "_run_db_health_check",
            "_run_cache_reaper_loop",
            "_run_memory_supervisor",
            "_run_scraper_loop",
            "_run_whatif_resolver",
            "_run_micro_playbook_compiler_loop",
            "_run_skill_curator_loop",
        ):
            monkeypatch.setattr(target_agent, attr, _quick_init)

    agent4 = TradingAgent(_settings(observability={"otlp": "invalid"}), dry_run=True, container=ServiceContainer())
    monkeypatch.setattr(agent4, "_register_signals", lambda: None)

    def _populate_agent4():
        async def _done_soon():
            return None

        agent4.task_registry = MagicMock()
        agent4.task_registry.register.side_effect = [RuntimeError("reg fail")] + [MagicMock() for _ in range(50)]
        agent4.task_registry.create_asyncio_task.side_effect = lambda _d: asyncio.create_task(_done_soon())
        agent4.market_data_scheduler = SimpleNamespace(start=_done_soon, stop=AsyncMock(), _stop_event=asyncio.Event())
        agent4.macro_data_scheduler = SimpleNamespace(start=_done_soon, stop=lambda: _done_soon())
        agent4.edge_strategy_runner = SimpleNamespace(
            start=_done_soon, stop=MagicMock(side_effect=RuntimeError("stop err"))
        )
        agent4.cycle_scheduler = SimpleNamespace(
            start=_done_soon, run_scheduled_reports_loop=_done_soon, aclose=AsyncMock()
        )
        agent4.news_watcher = SimpleNamespace(start=_done_soon, aclose=lambda: _done_soon())
        agent4.digest_slice_scheduler = SimpleNamespace(start=_done_soon, aclose=lambda: None)
        agent4.macro_brief_scheduler = SimpleNamespace(start=_done_soon, aclose=lambda: None)
        agent4.active_calendar_poller = SimpleNamespace(start=_done_soon)
        agent4.post_release_analyzer = SimpleNamespace(start=_done_soon)
        agent4.trigger_checker = SimpleNamespace(start=_done_soon)
        agent4.position_exit_reviewer = SimpleNamespace(start=_done_soon)
        agent4.heartbeat_mgr = SimpleNamespace(run_forever=_done_soon)
        agent4.ea_watchdog = SimpleNamespace(run_forever=_done_soon)
        agent4.order_reconciler = None
        agent4.position_supervisor = None
        agent4.trailing_stop_manager = SimpleNamespace(start=_done_soon)
        agent4.notifier = SimpleNamespace(flush_outbox_loop=_done_soon)
        agent4.risk_parameter_reloader = SimpleNamespace(watch_and_reload=AsyncMock())
        agent4.alpha_discovery_scheduler = SimpleNamespace(start=_done_soon)
        agent4.strategy_synthesis_scheduler = SimpleNamespace(start=_done_soon)
        agent4.background_review_engine = SimpleNamespace(run=_done_soon)
        agent4.playbook_curator = SimpleNamespace(start=_done_soon)
        agent4.universal_cron = SimpleNamespace(start=MagicMock(), stop=MagicMock())
        agent4.config_manager = SimpleNamespace(start_watcher=_done_soon)
        agent4.telegram_bot = SimpleNamespace(
            start=_never_ending, stop=lambda: _done_soon(), send_notification=AsyncMock()
        )
        agent4.plugin_engine = SimpleNamespace(
            initialize=AsyncMock(side_effect=RuntimeError("plug")),
            start=AsyncMock(),
            emit_hook=AsyncMock(side_effect=RuntimeError("hook")),
            stop=AsyncMock(),
        )
        agent4.guardian_supervisor = SimpleNamespace(
            start=MagicMock(side_effect=RuntimeError("gs")), stop=MagicMock(side_effect=RuntimeError("gs stop"))
        )
        agent4.event_bus = SimpleNamespace(stop_workers=MagicMock(side_effect=RuntimeError("eb err")))
        agent4.mt5_client = SimpleNamespace(
            connect=AsyncMock(return_value=True), disconnect=AsyncMock(side_effect=RuntimeError("disc"))
        )
        agent4.execution_service = SimpleNamespace(
            broker_adapter=SimpleNamespace(ensure_connected=AsyncMock(return_value=False))
        )

    monkeypatch.setattr(agent4, "_init_components", _populate_agent4)
    _stub_bg_loops(agent4)

    orig_wait = asyncio.wait

    async def _fast_wait(fs, timeout=None, **kw):
        if timeout == 10.0:
            pending_list = list(fs)
            return set(), set(pending_list)
        return await orig_wait(fs, timeout=0.01, **kw)

    monkeypatch.setattr(asyncio, "wait", _fast_wait)
    monkeypatch.setattr(lifecycle_mod.asyncio, "sleep", AsyncMock())
    pending_bg = asyncio.create_task(_never_ending())
    agent4._background_tasks.add(pending_bg)

    async def _stop_after_tick(tgt: TradingAgent):
        for _ in range(10):
            if getattr(tgt, "_tasks", None):
                break
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        await tgt.stop()

    stopper4 = asyncio.create_task(_stop_after_tick(agent4))
    await agent4.start()
    await stopper4
    assert (tmp_path / "last_shutdown_snapshot.json").is_file()

    # 4. Second start() run covering custom_adapter connected, RunManifest ok, order_reconciler, position_supervisor,
    #    dry_run preflight error pass-through, task_registry=None, pending worker cancel, universal_cron without loop, and _shutdown error paths
    monkeypatch.setattr(
        rm_mod.RunManifestGenerator,
        "generate",
        MagicMock(
            return_value=SimpleNamespace(
                manifest_id="a" * 32, git_commit_hash="abc", registered_strategies=["s"], active_skills=["k"]
            )
        ),
    )
    monkeypatch.setattr(sw_mod, "run_cold_start_preflight", AsyncMock(side_effect=RuntimeError("dry ok")))
    monkeypatch.setattr(tj_mod, "get_turn_journal", MagicMock(side_effect=RuntimeError("tj err")))

    agent5 = TradingAgent(
        _settings(trading={**_settings()["trading"], "decision_mode": "ai_only"}),
        dry_run=True,
        container=ServiceContainer(),
    )
    monkeypatch.setattr(agent5, "_register_signals", lambda: None)

    async def _slow_runner():
        await asyncio.Event().wait()

    def _populate_agent5():
        async def _done_soon():
            return None

        agent5.task_registry = None
        agent5.order_reconciler = SimpleNamespace(start=_done_soon, stop=AsyncMock())
        agent5.position_supervisor = SimpleNamespace(start=_done_soon, stop=AsyncMock())
        agent5.notifier = SimpleNamespace()  # no flush_outbox_loop
        agent5.universal_cron = SimpleNamespace(start=MagicMock(), stop=MagicMock())
        agent5.guardian_supervisor = SimpleNamespace(start=MagicMock(), stop=MagicMock())
        agent5.event_bus = SimpleNamespace(stop_workers=MagicMock())
        agent5.plugin_engine = SimpleNamespace(
            initialize=AsyncMock(),
            start=AsyncMock(),
            emit_hook=AsyncMock(),
            stop=AsyncMock(side_effect=RuntimeError("pe")),
        )
        agent5.telegram_bot = SimpleNamespace(
            start=_slow_runner, stop=AsyncMock(), send_notification=AsyncMock(side_effect=RuntimeError("tg"))
        )
        agent5.execution_service = SimpleNamespace(
            broker_adapter=SimpleNamespace(ensure_connected=AsyncMock(return_value=True))
        )

    monkeypatch.setattr(agent5, "_init_components", _populate_agent5)
    _stub_bg_loops(agent5)

    ports["orchestrator_store"].list_open_positions_and_emit_shutdown_event = AsyncMock(return_value=[])
    ports["orchestrator_store"].disable_batched_telemetry = AsyncMock(side_effect=RuntimeError("tel"))
    ports["orchestrator_store"].close_http_client_pools = AsyncMock(side_effect=RuntimeError("http"))
    ports["persistence_port"].maintenance.close = AsyncMock(side_effect=RuntimeError("db"))

    # Make universal_cron loop check raise RuntimeError once while keeping real async run
    orig_get_loop = asyncio.get_running_loop
    call_idx = {"n": 0}

    def _sometimes_no_loop():
        import inspect

        frame = inspect.currentframe()
        caller_line = frame.f_back.f_lineno if frame and frame.f_back else 0
        if caller_line == 511:
            raise RuntimeError("no running loop")
        call_idx["n"] += 1
        return orig_get_loop()

    stopper5 = asyncio.create_task(_stop_after_tick(agent5))
    with pytest.MonkeyPatch.context() as mp:
        # Only intercept inside start() universal_cron section via fake universal_cron or get_running_loop
        agent5_start = agent5.start
        mp.setattr(lifecycle_mod.asyncio, "get_running_loop", _sometimes_no_loop)
        await agent5_start()
    await stopper5

    # 5. Minimal None-components start() + mt5_client.connect() True/False/Error + _shutdown clean & error paths
    agent6 = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    monkeypatch.setattr(agent6, "_register_signals", lambda: None)
    monkeypatch.setattr(agent6, "_init_components", lambda: None)
    _stub_bg_loops(agent6)
    agent6.mt5_client = SimpleNamespace(connect=AsyncMock(return_value=False), disconnect=AsyncMock())
    monkeypatch.setattr(sw_mod, "run_cold_start_preflight", AsyncMock(return_value={"ready": True}))
    ports["orchestrator_store"].list_open_positions_and_emit_shutdown_event = AsyncMock(
        return_value=[
            SimpleNamespace(ticket=1, symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, sl=1.0, tp=1.2)
        ]
    )
    stopper6 = asyncio.create_task(_stop_after_tick(agent6))
    await agent6.start()
    await stopper6

    # mt5_client.connect() returns True & plugin_engine clears _recovery_task before appending
    agent6.shutdown_event.clear()
    agent6.mt5_client = SimpleNamespace(connect=AsyncMock(return_value=True), disconnect=AsyncMock())
    agent6.plugin_engine = SimpleNamespace(
        initialize=AsyncMock(),
        start=AsyncMock(),
        emit_hook=AsyncMock(side_effect=lambda *_a, **_kw: setattr(agent6, "_recovery_task", None)),
        stop=AsyncMock(),
    )
    stopper6b = asyncio.create_task(_stop_after_tick(agent6))
    await agent6.start()
    await stopper6b

    # mt5_client.connect() raises + pending _tasks + _activity_log error + telegram stop raises + _tg_task wait timeout
    agent6.shutdown_event.clear()
    agent6.mt5_client = SimpleNamespace(connect=AsyncMock(side_effect=RuntimeError("mt5 down")), disconnect=AsyncMock())
    agent6.plugin_engine = None
    stopper7 = asyncio.create_task(_stop_after_tick(agent6))
    await agent6.start()
    await stopper7

    agent6.telegram_bot = SimpleNamespace(
        stop=AsyncMock(side_effect=RuntimeError("tg stop err")),
        send_notification=AsyncMock(side_effect=RuntimeError("tg err")),
    )
    agent6._activity_log = SimpleNamespace(system=AsyncMock(side_effect=RuntimeError("log err")))
    pending_t = asyncio.create_task(asyncio.Event().wait())
    agent6._tasks = [pending_t]
    agent6._background_tasks = {pending_t}
    agent6._tg_task = asyncio.create_task(asyncio.Event().wait())
    with pytest.MonkeyPatch.context() as mp_wf:
        mp_wf.setattr(lifecycle_mod.asyncio, "wait_for", AsyncMock(side_effect=asyncio.TimeoutError()))
        await agent6._shutdown()

    agent6.telegram_bot = SimpleNamespace(stop=lambda: None, send_notification=AsyncMock())
    agent6._tasks = []
    agent6._background_tasks = set()
    agent6._tg_task = asyncio.create_task(asyncio.Event().wait())
    await agent6._shutdown()

    # Outer cancellation during _tg_task shutdown propagates CancelledError
    tg_started = asyncio.Event()
    tg_entered_cleanup = asyncio.Event()
    tg_release_cleanup = asyncio.Event()

    async def _slow_tg_shutdown() -> None:
        tg_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            tg_entered_cleanup.set()
            await tg_release_cleanup.wait()
            raise

    agent6._tg_task = asyncio.create_task(_slow_tg_shutdown())
    await asyncio.wait_for(tg_started.wait(), timeout=1.0)
    shutdown_task = asyncio.create_task(agent6._shutdown())
    await asyncio.wait_for(tg_entered_cleanup.wait(), timeout=2.0)
    shutdown_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await shutdown_task
    tg_release_cleanup.set()
    await asyncio.gather(agent6._tg_task, return_exceptions=True)

    # Cover lifecycle.py:482-490 pending task cancellation after _shutdown
    agent_p = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    monkeypatch.setattr(agent_p, "_register_signals", lambda: None)
    _stub_bg_loops(agent_p)
    pending_ev = asyncio.Event()

    async def _stay_pending():
        try:
            await pending_ev.wait()
        except asyncio.CancelledError:
            raise

    monkeypatch.setattr(
        agent_p, "_init_components", lambda: setattr(agent_p, "telegram_bot", SimpleNamespace(start=_stay_pending))
    )
    monkeypatch.setattr(agent_p, "_shutdown", AsyncMock())
    monkeypatch.setattr(lifecycle_mod.asyncio, "wait", _fast_wait)
    stopper_p = asyncio.create_task(_stop_after_tick(agent_p))
    await agent_p.start()
    await stopper_p

    agent6.telegram_bot = SimpleNamespace(send_notification=AsyncMock())
    await agent6._send_startup_notification()
    agent6.telegram_bot = SimpleNamespace(send_notification=AsyncMock(side_effect=RuntimeError("notif err")))
    await agent6._send_startup_notification()
    agent6.telegram_bot = None
    await agent6._send_startup_notification()


@pytest.mark.asyncio
async def test_monitors_all_loops_covered(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = _wire_fake_orch_ports(monkeypatch)
    agent = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent._warmup_complete.set()

    async def _fast_wait_for(coro, timeout=None):
        if asyncio.iscoroutine(coro):
            coro.close()
        if timeout not in (180.0, 300):
            agent.shutdown_event.set()
        raise asyncio.TimeoutError()

    # 1. Tick stream loop branches: poller_thread alive, poller_task alive, disconnected, empty/bad quotes, outer error
    agent.mt5_client = SimpleNamespace(
        _tick_poller_thread=SimpleNamespace(is_alive=lambda: True),
        _poller_task=None,
        is_connected=AsyncMock(return_value=True),
        get_current_price=AsyncMock(return_value={"bid": 1.1, "ask": 1.1002, "last": 1.1001}),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_tick_stream_loop()

    agent.event_bus = EventBus()
    agent.position_state_cache = SimpleNamespace(open_symbols=["", "EURUSD", "XAUUSD"])
    agent.mt5_client = SimpleNamespace(
        _tick_poller_thread=None,
        _poller_task=SimpleNamespace(done=lambda: False),
        is_connected=AsyncMock(return_value=True),
        get_current_price=AsyncMock(return_value={"bid": 1.1, "ask": 1.1002, "last": 1.1001}),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_tick_stream_loop()

    # Disconnected branch & outer exception branch
    agent.mt5_client = SimpleNamespace(
        _tick_poller_thread=None,
        _poller_task=SimpleNamespace(done=lambda: True),
        is_connected=AsyncMock(return_value=False),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_tick_stream_loop()

    agent.mt5_client = SimpleNamespace(
        _tick_poller_thread=None,
        _poller_task=SimpleNamespace(done=lambda: True),
        is_connected=AsyncMock(side_effect=RuntimeError("conn boom")),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_tick_stream_loop()

    # Real polling -> valid quote, zero quote, None quote, cleared client, exception, open_symbols=None
    agent.position_state_cache = SimpleNamespace(open_symbols=None)
    with pytest.MonkeyPatch.context() as mp:
        agent.mt5_client = SimpleNamespace(
            _tick_poller_thread=None,
            _poller_task=SimpleNamespace(done=lambda: True),
            is_connected=AsyncMock(return_value=True),
            get_current_price=AsyncMock(side_effect=[{"bid": 0.0, "ask": 0.0, "last": 0.0}]),
        )
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_tick_stream_loop()

    agent.position_state_cache = SimpleNamespace(open_symbols=["", "EURUSD", "GBPUSD", "USDJPY", "XAUUSD"])
    calls = {"n": 0}

    async def _quote_variants(sym):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"bid": 1.1, "ask": 1.1002, "last": 1.1001}
        if calls["n"] == 2:
            raise RuntimeError("quote err")
        if calls["n"] == 3:
            agent.mt5_client = None
            return None
        await asyncio.sleep(0)
        return None

    agent.mt5_client = SimpleNamespace(
        _tick_poller_thread=None,
        _poller_task=SimpleNamespace(done=lambda: True),
        is_connected=AsyncMock(return_value=True),
        get_current_price=_quote_variants,
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_tick_stream_loop()

    # 2. Flash crash detector (with/without _recovery_complete & detector), WhatIf resolver (wait returns vs timeout)
    agent.flash_crash_detector = SimpleNamespace(check=AsyncMock(side_effect=RuntimeError("fc err")))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_flash_crash_detector()
    agent.flash_crash_detector = None
    prev_rec = agent._recovery_complete
    del agent._recovery_complete
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_flash_crash_detector()
    agent._recovery_complete = prev_rec

    import monika.application.analysis.memory.outcome_linker as ol_mod
    import monika.application.analysis.memory.playbook_lifecycle_orchestrator as plo_mod
    import monika.application.analysis.memory.skill_evolution as se_mod

    monkeypatch.setattr(
        ol_mod,
        "OutcomeLinker",
        lambda: SimpleNamespace(process_paper_whatifs=AsyncMock(side_effect=RuntimeError("wi"))),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_whatif_resolver()

    async def _return_ok(coro, timeout=None):
        if asyncio.iscoroutine(coro):
            coro.close()
        return True

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _return_ok)
        agent.shutdown_event.clear()
        await agent._run_whatif_resolver()

    # MicroPlaybookCompiler: non-empty, empty, and error
    monkeypatch.setattr(
        se_mod,
        "MicroPlaybookCompiler",
        lambda _s: SimpleNamespace(evaluate_and_compile=AsyncMock(return_value=["pb1"])),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_micro_playbook_compiler_loop()

    monkeypatch.setattr(
        se_mod,
        "MicroPlaybookCompiler",
        lambda _s: SimpleNamespace(evaluate_and_compile=AsyncMock(side_effect=RuntimeError("mp"))),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_micro_playbook_compiler_loop()

    monkeypatch.setattr(
        se_mod, "MicroPlaybookCompiler", lambda _s: SimpleNamespace(evaluate_and_compile=AsyncMock(return_value=[]))
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_micro_playbook_compiler_loop()

    # SkillCurator: success and error
    curator_inst = SimpleNamespace(run_curation_cycle=AsyncMock(side_effect=[{"ok": 1}, RuntimeError("sc err")]))
    monkeypatch.setattr(plo_mod, "PlaybookLifecycleOrchestrator", lambda _s: curator_inst)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_skill_curator_loop()
        agent.shutdown_event.clear()
        await agent._run_skill_curator_loop()

    # 3. _run_dashboard & _run_position_sync_loop
    agent.container = ServiceContainer()
    await agent._run_dashboard()
    called_dash = []
    agent.container.register_instance("dashboard_runner", lambda _a: called_dash.append("sync"))
    await agent._run_dashboard()

    async def _async_dash(_a):
        called_dash.append("async")

    agent.container.register_instance("dashboard_runner", _async_dash)
    await agent._run_dashboard()
    assert called_dash == ["sync", "async"]

    agent.order_reconciler = SimpleNamespace(is_running=True)
    await agent._run_position_sync_loop()
    agent.order_reconciler = None
    agent.execution_service = None
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_position_sync_loop()
    agent.execution_service = SimpleNamespace(sync_positions=AsyncMock(side_effect=RuntimeError("sync err")))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_position_sync_loop()

    # 4. _run_mt5_health_monitor: health_checker=None -> broker_adapter variants, mt5_client, None, send_info err, outer err
    agent.mt5_health_checker = MagicMock()
    agent.mt5_health_checker.is_healthy = AsyncMock(side_effect=[False, False, True])
    agent.market_data_scheduler = SimpleNamespace(sync_now=AsyncMock())
    del agent._background_tasks
    ports["notification_port"].send_info = AsyncMock(side_effect=RuntimeError("info err"))
    sleep_calls = {"n": 0}

    async def _three_sleeps(coro, timeout=None):
        if hasattr(coro, "close"):
            coro.close()
        sleep_calls["n"] += 1
        if sleep_calls["n"] >= 3:
            agent.shutdown_event.set()
            return
        raise asyncio.TimeoutError

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _three_sleeps)
        agent.shutdown_event.clear()
        await agent._run_mt5_health_monitor()
        await asyncio.sleep(0)
        if hasattr(agent, "_background_tasks") and agent._background_tasks:
            await asyncio.gather(*agent._background_tasks, return_exceptions=True)
    ports["notification_port"].send_critical.assert_awaited()

    # Reconnect with mt5_health_checker=None, market_data_scheduler present, _background_tasks present, send_info succeeds
    agent.mt5_health_checker = None
    agent.market_data_scheduler = SimpleNamespace(sync_now=AsyncMock())
    agent._background_tasks = set()
    agent.execution_service = None
    agent.mt5_client = SimpleNamespace(is_connected=AsyncMock(side_effect=[False, True]))
    ports["notification_port"].send_info = AsyncMock()
    s2 = {"n": 0}

    async def _two_sleeps2(coro, timeout=None):
        if hasattr(coro, "close"):
            coro.close()
        s2["n"] += 1
        if s2["n"] >= 2:
            agent.shutdown_event.set()
            return
        raise asyncio.TimeoutError

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _two_sleeps2)
        agent.shutdown_event.clear()
        await agent._run_mt5_health_monitor()
        await asyncio.sleep(0)
        if agent._background_tasks:
            await asyncio.gather(*agent._background_tasks, return_exceptions=True)

    # Reconnect when market_data_scheduler is None (336->342)
    agent.market_data_scheduler = None
    agent.mt5_client = SimpleNamespace(is_connected=AsyncMock(side_effect=[False, True]))
    s3 = {"n": 0}

    async def _two_sleeps3(coro, timeout=None):
        if hasattr(coro, "close"):
            coro.close()
        s3["n"] += 1
        if s3["n"] >= 2:
            agent.shutdown_event.set()
            return
        raise asyncio.TimeoutError

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _two_sleeps3)
        agent.shutdown_event.clear()
        await agent._run_mt5_health_monitor()

    agent.mt5_health_checker = None
    agent.mt5_client = None

    async def _one_wait_stop(coro, timeout=None):
        if hasattr(coro, "close"):
            coro.close()
        agent.shutdown_event.set()
        raise asyncio.TimeoutError

    for adapter_obj in (
        SimpleNamespace(ensure_connected=AsyncMock(return_value=True)),
        SimpleNamespace(is_connected=AsyncMock(return_value=True)),
        SimpleNamespace(),
    ):
        agent.execution_service = SimpleNamespace(broker_adapter=adapter_obj)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(monitors_mod.asyncio, "wait_for", _one_wait_stop)
            agent.shutdown_event.clear()
            await agent._run_mt5_health_monitor()

    agent.execution_service = None
    agent.mt5_client = SimpleNamespace(is_connected=AsyncMock(side_effect=[True, RuntimeError("hm err")]))
    for _ in range(2):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(monitors_mod.asyncio, "wait_for", _one_wait_stop)
            agent.shutdown_event.clear()
            await agent._run_mt5_health_monitor()
    agent.mt5_client = None
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _one_wait_stop)
        agent.shutdown_event.clear()
        await agent._run_mt5_health_monitor()

    # 5. _run_friday_close_monitor & _run_position_guardian_loop (all branches)
    fake_friday = datetime(2026, 11, 20, 20, 30, tzinfo=timezone.utc)
    fake_monday = datetime(2026, 11, 23, 10, 0, tzinfo=timezone.utc)
    agent.position_guardian = SimpleNamespace(
        check_friday_close_protection=AsyncMock(),
        check_and_protect=AsyncMock(side_effect=RuntimeError("pg err")),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod, "datetime", SimpleNamespace(now=lambda tz=None: fake_friday))
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_friday_close_monitor()
        agent.shutdown_event.clear()
        await agent._run_position_guardian_loop()
    agent.position_guardian.check_friday_close_protection.assert_awaited_once()

    # Non-friday + missing _recovery_complete + position_guardian=None
    agent.position_guardian = None
    prev_rec2 = agent._recovery_complete
    del agent._recovery_complete
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod, "datetime", SimpleNamespace(now=lambda tz=None: fake_monday))
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_friday_close_monitor()
        agent.shutdown_event.clear()
        await agent._run_position_guardian_loop()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod, "datetime", SimpleNamespace(now=lambda tz=None: fake_friday))
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_friday_close_monitor()
    agent._recovery_complete = prev_rec2

    # 6. Delegated monitors, _run_cache_reaper_loop, _run_memory_supervisor
    import monika.application.agent.monitors as am_mod
    import monika.application.agent.monitors.memory_supervisor as ms_mod
    import monika.application.agent.readonly_replay_cache as rrc_mod

    for fn_name in (
        "run_paper_trade_monitor",
        "run_floating_drawdown_monitor",
        "run_margin_monitor",
        "run_db_health_check",
        "run_scraper_loop",
    ):
        monkeypatch.setattr(am_mod, fn_name, AsyncMock())
    await agent._run_paper_trade_monitor()
    await agent._run_floating_drawdown_monitor()
    await agent._run_margin_monitor()
    await agent._run_db_health_check()
    await agent._run_scraper_loop()

    agent.risk_parameter_reloader = None
    await agent._run_risk_parameter_reloader()
    agent.risk_parameter_reloader = SimpleNamespace(watch_and_reload=AsyncMock())
    await agent._run_risk_parameter_reloader()

    monkeypatch.setattr(rrc_mod.ReadOnlyReplayCache, "get_instance", lambda: SimpleNamespace(reap_expired=lambda: 2))
    agent.event_bus = SimpleNamespace(clean_finished_tasks=lambda: 3)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_cache_reaper_loop()

    monkeypatch.setattr(rrc_mod.ReadOnlyReplayCache, "get_instance", lambda: SimpleNamespace(reap_expired=lambda: 0))
    agent.event_bus = SimpleNamespace(clean_finished_tasks=lambda: 0)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_cache_reaper_loop()

    agent.event_bus = None
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_cache_reaper_loop()

    monkeypatch.setattr(rrc_mod.ReadOnlyReplayCache, "get_instance", MagicMock(side_effect=RuntimeError("reap err")))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_for)
        agent.shutdown_event.clear()
        await agent._run_cache_reaper_loop()

    monkeypatch.setattr(ms_mod, "run_memory_supervisor", AsyncMock())
    agent.settings["memory_supervisor"] = {"enabled": False}
    await agent._run_memory_supervisor()
    agent.settings["memory_supervisor"] = {}
    await agent._run_memory_supervisor()
    ms_mod.run_memory_supervisor.assert_awaited_once()


@pytest.mark.asyncio
async def test_recovery_publish_consent_and_post_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = _wire_fake_orch_ports(monkeypatch)
    agent = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())

    # 1. publish_tick without/with EventBus
    await agent.publish_tick("eurusd", 1.1, 1.1002)
    agent.event_bus = EventBus()
    await agent.publish_tick("eurusd", 1.1, 1.1002)

    # 2. request_fallback_consent: all branches
    async def _approve_tg(_prompt, ev, res):
        res["approved"] = True
        res["always"] = True
        ev.set()

    agent.telegram_bot = SimpleNamespace(request_fallback_consent=_approve_tg, send_notification=AsyncMock())
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert await agent.request_fallback_consent("fallback?") is True
    assert agent._fallback_always_approved is True

    # Shutdown set branch
    agent.shutdown_event.set()
    assert await agent.request_fallback_consent("shutdown?") is False
    agent.shutdown_event.clear()

    # Timeout branch (with and without telegram_bot)
    orig_wait = asyncio.wait

    async def _timeout_wait(fs, timeout=None, **kw):
        for t in fs:
            if not t.done():
                t.cancel()
        await asyncio.gather(*fs, return_exceptions=True)
        return set(), set(fs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod.asyncio, "wait", _timeout_wait)
        del agent._background_tasks
        assert await agent.request_fallback_consent("timeout tg?") is False
        agent.telegram_bot = None
        assert await agent.request_fallback_consent("timeout no tg?") is False

    # POSIX select interactive branches: 1, 2, 3, EOF, exception
    agent.telegram_bot = None
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(recovery_mod.asyncio, "wait", orig_wait)
    for seq_lines, expected in (
        (["x\n", "1\n"], True),
        (["2\n"], True),
        (["3\n"], False),
    ):
        it = iter(seq_lines)
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True, readline=lambda: next(it, "")))
        select_calls = {"n": 0}

        def _fake_select(r, w, x, t):
            select_calls["n"] += 1
            if select_calls["n"] == 1:
                return ([], [], [])
            return (r, [], [])

        monkeypatch.setitem(sys.modules, "select", SimpleNamespace(select=_fake_select))
        assert await agent.request_fallback_consent("posix?") is expected

    # POSIX EOF and readline exception holding until shutdown/timeout
    async def _wait_via_tg_fast(fs, timeout=None, **kw):
        return await orig_wait(fs, timeout=0.05, **kw)

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True, readline=lambda: ""))
    monkeypatch.setitem(sys.modules, "select", SimpleNamespace(select=lambda r, w, x, t: (r, [], [])))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod.asyncio, "wait", _wait_via_tg_fast)
        assert await agent.request_fallback_consent("eof?") is False

    monkeypatch.setattr(
        sys, "stdin", SimpleNamespace(isatty=lambda: True, readline=MagicMock(side_effect=RuntimeError("io")))
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod.asyncio, "wait", _wait_via_tg_fast)
        assert await agent.request_fallback_consent("err?") is False

    # win32 msvcrt interactive branches: kbhit=False, '1', '2', '3', exception, CLI notify on telegram_bot
    monkeypatch.setattr(sys, "platform", "win32")
    agent.telegram_bot = SimpleNamespace(
        request_fallback_consent=lambda *_a: asyncio.sleep(86400),
        send_notification=AsyncMock(),
    )
    for seq_chars, expected in (
        (["1", "\r"], True),
        (["x", "\r", "2", "\r"], True),
        (["3", "\r"], False),
    ):
        ch_it = iter(seq_chars)
        kb_n = {"n": 0}

        def _kbhit():
            kb_n["n"] += 1
            return kb_n["n"] > 1

        monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(kbhit=_kbhit, getwche=lambda: next(ch_it, "\r")))
        assert await agent.request_fallback_consent("win32?") is expected

    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(kbhit=MagicMock(side_effect=RuntimeError("kb")), getwche=lambda: "")
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod.asyncio, "wait", _wait_via_tg_fast)
        assert await agent.request_fallback_consent("win32 err?") is False

    # 3. _post_restart_recovery broker wait, degraded mode, broker_adapter checks, catch-up variants, news digest, fatal error
    monkeypatch.setattr(recovery_mod.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(
        "monika.application.orchestrator.startup_choreography.wait_cancellable_event",
        AsyncMock(return_value=True),
    )

    # (a) Wait loop -> shutdown_event.wait succeeds -> early return
    agent = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent.mt5_client = SimpleNamespace(is_connected=AsyncMock(return_value=False))

    async def _set_shutdown_wait(coro, timeout=None):
        if asyncio.iscoroutine(coro):
            coro.close()
        agent.shutdown_event.set()
        return True

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod.asyncio, "wait_for", _set_shutdown_wait)
        await agent._post_restart_recovery()
    assert not agent._recovery_complete.is_set()

    # (b) shutdown_ev=None during broker wait + broker_adapter ensure_connected/is_connected + telegram err on degraded
    agent = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent.execution_service = SimpleNamespace(
        _restore_executed_ids_from_db=AsyncMock(),
        broker_adapter=SimpleNamespace(is_connected=AsyncMock(return_value=False)),
        sync_positions=AsyncMock(),
        reconcile_inflight_orders=AsyncMock(return_value={"total": 0}),
    )
    agent.telegram_bot = SimpleNamespace(send_notification=AsyncMock(side_effect=RuntimeError("tg down")))
    agent.shutdown_event = None
    await agent._post_restart_recovery()
    assert agent._mt5_degraded is True

    # (c) broker_adapter.ensure_connected -> True + PAM no ambiguous + friday missing guardian + market_data_scheduler error + catchup false
    agent = TradingAgent(
        _settings(
            trading={
                **_settings()["trading"],
                "schedule": {**_settings()["trading"]["schedule"], "catch_up_missed_cycles": False},
            }
        ),
        dry_run=True,
        container=ServiceContainer(),
    )
    agent.execution_service = SimpleNamespace(
        _restore_executed_ids_from_db=AsyncMock(),
        broker_adapter=SimpleNamespace(ensure_connected=AsyncMock(return_value=True)),
        mt5=SimpleNamespace(get_open_positions=AsyncMock(side_effect=RuntimeError("pos err"))),
        sync_positions=AsyncMock(),
        reconcile_inflight_orders=AsyncMock(side_effect=RuntimeError("rec err")),
    )
    agent.mt5_client = SimpleNamespace(
        pending_action_manager=SimpleNamespace(reconcile_at_boot=AsyncMock(side_effect=RuntimeError("pam err")))
    )
    agent.position_guardian = None
    agent.market_data_scheduler = SimpleNamespace(sync_now=AsyncMock(side_effect=RuntimeError("mds err")))
    agent.telegram_bot = SimpleNamespace(send_notification=AsyncMock(side_effect=RuntimeError("tg err")))
    ports["orchestrator_store"].get_latest_news_digest_timestamp = AsyncMock(
        return_value=datetime(2026, 11, 20, 20, 30)  # naive timestamp > 4h stale
    )
    import monika.application.analysis.prefetch.news_digest as nd_mod

    monkeypatch.setattr(
        nd_mod,
        "NewsDigestProcessor",
        lambda _s: SimpleNamespace(create_news_digest=AsyncMock(side_effect=RuntimeError("nd err"))),
    )
    fake_fri = datetime(2026, 11, 20, 21, 0, tzinfo=timezone.utc)
    del agent._warmup_complete
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod, "datetime", SimpleNamespace(now=lambda tz=None: fake_fri))
        await agent._post_restart_recovery()

    # (d) Catch-up edge variants:
    # - last_cycle_at=None with fresh brief (brief_expired=False)
    # - covered cycle + expired brief (brief_age > max_brief_age)
    # - covered cycle + valid brief -> "Tidak perlu catch-up"
    # - parse_time_list error fallback: hours_since_last > effective_threshold vs brief_expired vs never run
    import monika.application.analysis.strategies.decay_monitor as dm_mod

    monkeypatch.setattr(
        dm_mod,
        "get_strategy_decay_monitor",
        lambda: SimpleNamespace(load_from_db=AsyncMock(side_effect=RuntimeError("dm"))),
    )

    for ts_snap, cycle_times in (
        (SimpleNamespace(last_cycle_at=None, last_brief_generated_at=fake_fri), ["07:00"]),
        (
            SimpleNamespace(
                last_cycle_at=fake_fri - timedelta(minutes=10), last_brief_generated_at=fake_fri - timedelta(hours=20)
            ),
            ["07:00", "20:00"],
        ),
        (
            SimpleNamespace(last_cycle_at=fake_fri - timedelta(minutes=10), last_brief_generated_at=fake_fri),
            ["07:00", "20:00"],
        ),
        (
            SimpleNamespace(
                last_cycle_at=datetime(2026, 11, 18, 0, 0), last_brief_generated_at=datetime(2026, 11, 18, 0, 0)
            ),
            ["bad"],
        ),
        (
            SimpleNamespace(
                last_cycle_at=fake_fri - timedelta(hours=1), last_brief_generated_at=datetime(2026, 11, 18, 0, 0)
            ),
            ["bad"],
        ),
        (SimpleNamespace(last_cycle_at=None, last_brief_generated_at=fake_fri), ["bad"]),
    ):
        agent_v = TradingAgent(
            _settings(
                trading={
                    **_settings()["trading"],
                    "schedule": {**_settings()["trading"]["schedule"], "cycle_times_local": cycle_times},
                }
            ),
            dry_run=True,
            container=ServiceContainer(),
        )
        agent_v.position_guardian = SimpleNamespace(
            check_friday_close_protection=AsyncMock(side_effect=RuntimeError("fri err"))
        )
        agent_v.cycle_scheduler = SimpleNamespace(run_once=AsyncMock())
        ports["orchestrator_store"].get_latest_cycle_and_brief_timestamps = AsyncMock(return_value=ts_snap)
        ports["orchestrator_store"].get_latest_news_digest_timestamp = AsyncMock(return_value=fake_fri)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(recovery_mod, "datetime", SimpleNamespace(now=lambda tz=None: fake_fri))
            await agent_v._post_restart_recovery()
            await asyncio.sleep(0)

    # Outer catch-up exception & outer fatal exception setting shutdown_event
    agent_fatal = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    ports["orchestrator_store"].get_latest_cycle_and_brief_timestamps = AsyncMock(
        side_effect=RuntimeError("catchup boom")
    )
    await agent_fatal._post_restart_recovery()

    # Full connected recovery covering lines 263-272, 287-291, 303-304, 331-359, 372-374, 400-402, 502-514, 521-525, 574
    agent_full = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent_full.flash_crash_detector = SimpleNamespace(
        ensure_blocks_loaded=AsyncMock(side_effect=RuntimeError("fc err"))
    )
    pam_amb = SimpleNamespace(
        reconcile_at_boot=AsyncMock(return_value=[{"status": "RECONCILED_AMBIGUOUS"}]),
        has_ambiguous_actions=lambda: True,
    )
    eg_req = SimpleNamespace(require_reconciliation=MagicMock())
    agent_full.mt5_client = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        pending_action_manager=pam_amb,
        get_open_positions=AsyncMock(return_value=[1, 2]),
    )
    agent_full.execution_service = SimpleNamespace(
        _restore_executed_ids_from_db=AsyncMock(side_effect=RuntimeError("restore err")),
        broker_adapter=SimpleNamespace(kind="no_conn_methods"),
        mt5=agent_full.mt5_client,
        sync_positions=AsyncMock(side_effect=[RuntimeError("sync1"), None]),
        reconcile_inflight_orders=AsyncMock(return_value={"total": 2}),
        effect_gate=eg_req,
    )
    agent_full.position_guardian = SimpleNamespace(
        check_friday_close_protection=AsyncMock(return_value={"positions_alerted": 1})
    )
    agent_full.market_data_scheduler = SimpleNamespace(sync_now=AsyncMock())
    agent_full.cycle_scheduler = SimpleNamespace(run_once=AsyncMock())
    agent_full.telegram_bot = SimpleNamespace(send_notification=AsyncMock())
    ports["orchestrator_store"].get_latest_cycle_and_brief_timestamps = AsyncMock(
        return_value=SimpleNamespace(
            last_cycle_at=fake_fri - timedelta(hours=30),
            last_brief_generated_at=fake_fri,
        )
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod, "datetime", SimpleNamespace(now=lambda tz=None: fake_fri))
        await agent_full._post_restart_recovery()
        await asyncio.sleep(0)
    eg_req.require_reconciliation.assert_called_once()
    agent_full.position_guardian.check_friday_close_protection.assert_awaited_once()

    # Cover wait_for TimeoutError in broker wait loop, empty PAM, sync_now TimeoutError, and brief_age=None
    agent_w = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent_w.mt5_client = None
    agent_w.execution_service = SimpleNamespace(
        _restore_executed_ids_from_db=AsyncMock(),
        broker_adapter=SimpleNamespace(is_connected=AsyncMock(side_effect=[False, True, True])),
        sync_positions=AsyncMock(side_effect=[RuntimeError("s1"), RuntimeError("s2"), RuntimeError("s3")]),
        reconcile_inflight_orders=AsyncMock(return_value={"total": 0}),
    )
    agent_w.position_guardian = SimpleNamespace(
        check_friday_close_protection=AsyncMock(return_value={"positions_alerted": 0})
    )
    agent_w.market_data_scheduler = SimpleNamespace(sync_now=AsyncMock(side_effect=asyncio.TimeoutError()))
    ports["orchestrator_store"].get_latest_cycle_and_brief_timestamps = AsyncMock(
        return_value=SimpleNamespace(last_cycle_at=fake_fri - timedelta(minutes=10), last_brief_generated_at=None)
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod, "datetime", SimpleNamespace(now=lambda tz=None: fake_fri))
        orig_wf_rec = recovery_mod.asyncio.wait_for

        async def _wf_rec(coro, timeout=None):
            if timeout == 1.0:
                return await orig_wf_rec(coro, timeout=timeout)
            if asyncio.iscoroutine(coro):
                coro.close()
            raise asyncio.TimeoutError()

        mp.setattr(recovery_mod.asyncio, "wait_for", _wf_rec)
        await agent_w._post_restart_recovery()

    # Cover PAM OK status with has_ambiguous_actions=False + ambiguous with effect_gate=None
    for boot_res, has_amb, eff_gate in (
        ([{"status": "OK"}], False, None),
        ([{"status": "RECONCILED_AMBIGUOUS"}], True, None),
    ):
        agent_pam = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
        agent_pam.mt5_client = SimpleNamespace(
            is_connected=AsyncMock(return_value=True),
            pending_action_manager=SimpleNamespace(
                reconcile_at_boot=AsyncMock(return_value=boot_res),
                has_ambiguous_actions=lambda flag=has_amb: flag,
            ),
        )
        agent_pam.execution_service = SimpleNamespace(
            _restore_executed_ids_from_db=AsyncMock(),
            broker_adapter=None,
            sync_positions=AsyncMock(),
            reconcile_inflight_orders=AsyncMock(return_value={"total": 0}),
            effect_gate=eff_gate,
        )
        ports["orchestrator_store"].get_latest_cycle_and_brief_timestamps = AsyncMock(
            return_value=SimpleNamespace(
                last_cycle_at=fake_fri - timedelta(minutes=10), last_brief_generated_at=fake_fri
            )
        )
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(recovery_mod, "datetime", SimpleNamespace(now=lambda tz=None: fake_fri))
            await agent_pam._post_restart_recovery()

    # Cover empty pending in request_fallback_consent + win32 msvcrt idle exit + POSIX select loop exit
    import threading as _th

    agent_c = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    win_entered = _th.Event()
    posix_entered = _th.Event()
    cli_threads: list[_th.Thread] = []

    async def _tracked_to_thread(fn, *a, **kw):
        loop = asyncio.get_running_loop()
        fut = loop.create_future()

        def _runner() -> None:
            try:
                res = fn(*a, **kw)
                loop.call_soon_threadsafe(lambda: not fut.done() and fut.set_result(res))
            except BaseException as exc:
                loop.call_soon_threadsafe(lambda exc=exc: not fut.done() and fut.set_exception(exc))

        t = _th.Thread(target=_runner)
        cli_threads.append(t)
        t.start()
        return await fut

    monkeypatch.setattr(recovery_mod.asyncio, "to_thread", _tracked_to_thread)
    monkeypatch.setattr(sys, "platform", "win32")

    def _win_kbhit() -> bool:
        win_entered.set()
        return False

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(kbhit=_win_kbhit, getwche=lambda: ""))

    async def _fast_tg(_p, ev, res):
        entered = win_entered if sys.platform == "win32" else posix_entered
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        res["approved"] = True
        ev.set()

    agent_c.telegram_bot = SimpleNamespace(request_fallback_consent=_fast_tg, send_notification=AsyncMock())
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    with pytest.MonkeyPatch.context() as mp:
        import time as _t

        mp.setattr(_t, "sleep", lambda _s: _th.Event().wait(0.005))
        assert await agent_c.request_fallback_consent("win idle?") is True
        for t in cli_threads:
            t.join(timeout=2.0)

    monkeypatch.setattr(sys, "platform", "linux")

    def _posix_select(r, w, x, t):
        posix_entered.set()
        return [], [], []

    monkeypatch.setitem(sys.modules, "select", SimpleNamespace(select=_posix_select))
    assert await agent_c.request_fallback_consent("posix idle?") is True
    for t in cli_threads:
        t.join(timeout=2.0)

    # Cover empty `pending` after wait without unawaited coroutine warnings
    async def _empty_pending_wait(fs, timeout=None, **kw):
        for t in fs:
            if not t.done():
                t.cancel()
        await asyncio.gather(*fs, return_exceptions=True)
        return set(), set()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod.asyncio, "wait", _empty_pending_wait)
        assert await agent_c.request_fallback_consent("empty pending?") is False

    agent_deg_notg = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent_deg_notg.telegram_bot = None
    agent_deg_notg.execution_service = None
    agent_deg_notg.mt5_client = None
    # Force _check_broker_connected False via mt5_client
    agent_deg_notg.mt5_client = SimpleNamespace(is_connected=AsyncMock(return_value=False))
    agent_deg_notg.shutdown_event = None
    await agent_deg_notg._post_restart_recovery()

    # Cover brief valid on parse_time_list error (521->525) & valid cycle with no brief (514 covered above)
    agent_ok_fb = TradingAgent(
        _settings(
            trading={
                **_settings()["trading"],
                "schedule": {**_settings()["trading"]["schedule"], "cycle_times_local": ["bad"]},
            }
        ),
        dry_run=True,
        container=ServiceContainer(),
    )
    ports["orchestrator_store"].get_latest_cycle_and_brief_timestamps = AsyncMock(
        return_value=SimpleNamespace(last_cycle_at=fake_fri - timedelta(hours=1), last_brief_generated_at=fake_fri)
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery_mod, "datetime", SimpleNamespace(now=lambda tz=None: fake_fri))
        await agent_ok_fb._post_restart_recovery()

    agent_boom = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent_boom._recovery_complete = SimpleNamespace(set=MagicMock(side_effect=RuntimeError("fatal recovery")))
    await agent_boom._post_restart_recovery()
    assert agent_boom.shutdown_event.is_set()

    agent_boom2 = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent_boom2.shutdown_event = None
    agent_boom2._recovery_complete = SimpleNamespace(set=MagicMock(side_effect=RuntimeError("fatal no ev")))
    await agent_boom2._post_restart_recovery()

    # TickStream numeric timestamp + regression + active MT5 health relogin backoff/recovery
    agent_ts = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent_ts.event_bus = EventBus()
    published_ts: list[dict[str, object]] = []
    agent_ts.publish_tick = AsyncMock(side_effect=lambda **kw: published_ts.append(kw))
    now_dt = datetime.now(timezone.utc)
    now_epoch = now_dt.timestamp()
    ts_iter = iter(
        [
            {"bid": 1.0, "ask": 1.0002, "last": 1.0001, "time": (now_dt - timedelta(days=5)).replace(tzinfo=None)},
            {"bid": 1.05, "ask": 1.0502, "last": 1.0501, "time": now_dt},
            {"bid": 1.1, "ask": 1.1002, "last": 1.1001, "time": now_epoch - 10.0},
            {"bid": 1.2, "ask": 1.2002, "last": 1.2001, "time": now_epoch - 30.0},
        ]
    )

    async def _fast_wait_once(_ev, timeout=None):
        _ev.close()
        agent_ts.shutdown_event.set()
        raise asyncio.TimeoutError

    agent_ts.mt5_client = SimpleNamespace(
        _tick_poller_thread=None,
        _poller_task=SimpleNamespace(done=lambda: True),
        is_connected=AsyncMock(return_value=True),
        get_current_price=AsyncMock(side_effect=lambda _s: next(ts_iter)),
    )
    agent_ts.position_state_cache = SimpleNamespace(open_symbols=["EURUSD", "GBPUSD", "EURUSD", "EURUSD"])
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _fast_wait_once)
        agent_ts.shutdown_event.clear()
        await agent_ts._run_tick_stream_loop()
    assert len(published_ts) == 1

    # Active MT5 health relogin with backoff then success (1st try fail, 2nd fail->backoff skip 3rd, 4th succeeds)
    agent_hm = TradingAgent(_settings(), dry_run=True, container=ServiceContainer())
    agent_hm.execution_service = None
    agent_hm.market_data_scheduler = None
    agent_hm.mt5_health_checker = None
    agent_hm.mt5_client = SimpleNamespace(
        is_connected=AsyncMock(side_effect=[False, False, False, False]),
        ensure_connected=AsyncMock(side_effect=[False, False, True]),
    )
    hm_sleeps = {"n": 0}

    async def _hm_sleep(coro, timeout=None):
        if hasattr(coro, "close"):
            coro.close()
        hm_sleeps["n"] += 1
        if hm_sleeps["n"] >= 4:
            agent_hm.shutdown_event.set()
        raise asyncio.TimeoutError

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(monitors_mod.asyncio, "wait_for", _hm_sleep)
        agent_hm.shutdown_event.clear()
        await agent_hm._run_mt5_health_monitor()
    assert agent_hm.mt5_client.ensure_connected.await_count == 3
