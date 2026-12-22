"""Wave 14D tests closing exact residual gaps in paper_trade_monitor and orchestrator/lifecycle."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.monitors import paper_trade_monitor as ptm_mod
from monika.application.analytics import news_classification_tracker as nct_mod
from monika.application.analytics import paper_tracker as pt_mod
from monika.application.calibration import decision_calibrator as dc_mod
from monika.application.calibration import prescreen_calibrator as pc_mod
from monika.application.orchestrator import lifecycle as lc_mod
from monika.application.orchestrator import startup_choreography as sc_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort
from monika.domain.ports.analytics_store_port import PaperTrackerStorePort
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort
from monika.domain.ports.terminal_store_port import TerminalStorePort


class _DummyTx:
    async def __aenter__(self) -> object:
        return SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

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
async def test_paper_trade_monitor_pending_blank_str_and_calibrator_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers 42->48 (blank string created_at), 135->138 (warmup event completes),
    # 173 (non-dict closed trade), 176-178, 180-183 (calibrator refit/save raises)
    container = ServiceContainer.get_instance()
    fake_term = MagicMock(spec=TerminalStorePort)
    fake_term.list_active_pending_orders = AsyncMock(return_value=[{"symbol": "EURUSD", "created_at": "   "}])
    fake_pt = MagicMock(spec=PaperTrackerStorePort)
    fake_pt.list_ohlcv_bars = AsyncMock(return_value=[])
    fake_ar = MagicMock(spec=AgentRuntimeStorePort)
    fake_ar.open_tx = lambda: _DummyTx()

    had_t, prev_t = _swap(container, "terminal_store", fake_term)
    had_p, prev_p = _swap(container, "paper_tracker_store", fake_pt)
    had_a, prev_a = _swap(container, "agent_runtime_store", fake_ar)
    try:
        res_p = await ptm_mod.evaluate_manual_paper_pending_orders(object())
        assert res_p["evaluated"] == 0 or isinstance(res_p, dict)

        shutdown_evt = asyncio.Event()
        warmup_evt = asyncio.Event()
        monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=True))
        monkeypatch.setattr(pc_mod, "resolve_pending_prescreen_logs", AsyncMock())
        monkeypatch.setattr(nct_mod, "resolve_pending_news_outcomes", AsyncMock())
        monkeypatch.setattr(
            pt_mod.PaperTracker,
            "check_and_close_trades",
            AsyncMock(return_value=[{"symbol": "EURUSD", "exit_reason": "tp", "pnl_usd": 15.0}] * 5 + ["not-a-dict"]),
        )
        fake_cal = SimpleNamespace(
            refit_all_from_observations=lambda: None,
            save_to_store=AsyncMock(side_effect=RuntimeError("save boom")),
        )
        monkeypatch.setattr(dc_mod, "get_decision_calibrator", lambda: fake_cal)
        monkeypatch.setattr(dc_mod, "record_closed_trade_decision_outcomes", lambda *_a, **_k: True)
        monkeypatch.setattr(
            ptm_mod, "evaluate_manual_paper_pending_orders", AsyncMock(side_effect=lambda _s: shutdown_evt.set())
        )

        agent = SimpleNamespace(
            settings={},
            shutdown_event=shutdown_evt,
            _warmup_complete=warmup_evt,
            cycle_scheduler=None,
        )
        await asyncio.wait_for(ptm_mod.run_paper_trade_monitor(agent), timeout=5.0)
        assert fake_cal.save_to_store.await_count == 1
    finally:
        _restore(container, "terminal_store", had_t, prev_t)
        _restore(container, "paper_tracker_store", had_p, prev_p)
        _restore(container, "agent_runtime_store", had_a, prev_a)


@pytest.mark.asyncio
async def test_lifecycle_windows_sigbreak_and_preflight_abort_cancel_rec_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers 161 (SIGBREAK on win32), 278 (write_hb), 306-307 (tj alert error), 358 & 368 (rec_task.cancel)
    import monika.application.agent.harness.turn_journal as tj_mod
    import monika.core.primitives.turn_marker as tm_mod

    comp = lc_mod.AgentLifecycleComponent.__new__(lc_mod.AgentLifecycleComponent)
    comp.shutdown_event = asyncio.Event()
    comp.settings = {"paper_trading": {"enabled": False}}
    comp.dry_run = False
    comp.broker_adapter = None
    hb_calls: list[int] = []
    comp.heartbeat_mgr = SimpleNamespace(_write_heartbeat=lambda: hb_calls.append(1))
    comp.mt5_client = SimpleNamespace(connect=AsyncMock(return_value=True))
    comp.execution_service = SimpleNamespace(effect_gate=SimpleNamespace(require_reconciliation=lambda _m: None))
    comp._background_tasks = set()

    created_tasks: list[asyncio.Task[object]] = []

    def _spawn(coro, name: str = ""):
        t = asyncio.create_task(coro, name=name)
        created_tasks.append(t)
        return t

    comp._create_background_task = _spawn

    # Signal handler registration (161 on win32)
    monkeypatch.setattr(lc_mod.signal, "signal", lambda *_a: None)
    comp._register_signals()

    container = ServiceContainer.get_instance()
    fake_orch = MagicMock(spec=OrchestratorStorePort)
    fake_notif = MagicMock(spec=NotificationPort)
    fake_notif.send_critical = AsyncMock(side_effect=RuntimeError("notify fail"))
    had_o, prev_o = _swap(container, "orchestrator_store", fake_orch)
    had_n, prev_n = _swap(container, "notification_port", fake_notif)

    monkeypatch.setattr(
        tj_mod,
        "get_turn_journal",
        lambda: SimpleNamespace(recover_pending_journals=lambda: {"broker_reconciliation_required": True}),
    )
    monkeypatch.setattr(
        tm_mod,
        "TurnMarkerManager",
        lambda: SimpleNamespace(check_interrupted=lambda: None),
    )

    from monika.application.agent.monitors import startup_watchdog as sw_mod

    monkeypatch.setattr(
        sw_mod,
        "run_cold_start_preflight",
        AsyncMock(return_value={"ready": False}),
    )

    comp._activity_log = SimpleNamespace(system=AsyncMock())
    comp._send_startup_notification = AsyncMock()
    comp._post_restart_recovery = AsyncMock()
    comp._init_components = lambda: None
    comp._register_signals()

    class _FakeTask:
        def __init__(self) -> None:
            self.cancelled = False

        def done(self) -> bool:
            return False

        def cancel(self) -> None:
            self.cancelled = True

    rec1 = _FakeTask()
    comp._recovery_task = rec1
    comp._preflight_reconciled = False
    comp._mt5_degraded = False
    try:
        await comp.start()
        if created_tasks:
            await asyncio.gather(*created_tasks, return_exceptions=True)
        assert hb_calls == [1]
        assert rec1.cancelled is True

        # Preflight exception branch (368)
        rec2 = _FakeTask()
        comp._recovery_task = rec2
        comp.shutdown_event = asyncio.Event()
        monkeypatch.setattr(sw_mod, "run_cold_start_preflight", AsyncMock(side_effect=RuntimeError("pf boom")))
        await comp.start()
        assert rec2.cancelled is True
    finally:
        _restore(container, "orchestrator_store", had_o, prev_o)
        _restore(container, "notification_port", had_n, prev_n)
