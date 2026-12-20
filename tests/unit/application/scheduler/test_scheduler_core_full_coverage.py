"""Comprehensive unit coverage for scheduler core: adhoc_proxy, wall_clock, cycle_scheduler, and graph_cycle_scheduler."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import datetime, time as dtime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Mapping, Optional

import pytest

from monika.application.scheduler import (
    _cycle_maintenance,
    _cycle_reporting,
    _graph_cycle_helpers,
    _graph_cycle_maintenance,
    graph_cycle_scheduler,
    wall_clock,
)
from monika.application.scheduler.adhoc_proxy import AdHocCycleContext, AdHocSchedulerProxy
from monika.application.scheduler.cycle_scheduler import CycleScheduler
from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
from monika.core.container import get_container
from monika.domain.ports.llm_runtime_port import (
    CondensedObservation,
    ContextUsageSnapshot,
    CreditBalanceReport,
    EmbeddingVector,
)
from monika.domain.ports.model_provider_port import ModelCapabilitySpec, StructuredGenerationResult
from monika.domain.ports.notification_port import NotificationDeliveryResult


class _FakeTx:
    def __init__(self) -> None:
        self.committed = 0
        self.added: list[Any] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.committed += 1

    async def flush(self) -> None:
        return None


class _FakeCycleStore:
    def __init__(self) -> None:
        self.tx = _FakeTx()
        self.open_tx_error: Optional[Exception] = None
        self.activity_logs: list[tuple[str, str, str]] = []
        self.configs: dict[str, Any] = {}
        self.budget_paused = False
        self.rolling_cost: dict[str, object] = {"projected_monthly": 0.0}
        self.closed_paper_trades: list[Any] = []
        self.closed_paper_error: Optional[Exception] = None
        self.vix: Any = None
        self.indicators: dict[str, Any] = {}
        self.open_positions: list[Any] = []
        self.trade_outcomes: list[Any] = []
        self.high_impact_events: list[Any] = []
        self.cycle_performances: list[Any] = []
        self.recent_analyses: list[Any] = []
        self.has_recent_actionable = False
        self.has_recent_actionable_err: Optional[Exception] = None
        self.m15_bar_count = 0
        self.pending_gt: list[Any] = []
        self.bars_in_window: dict[str, list[Any]] = {}
        self.missing_gt_papers: list[tuple[Any, Any]] = []
        self.brief: Any = None
        self.backup_result: dict[str, object] = {"success": True, "backup_file": "bkp.db"}
        self.cleanup_error: Optional[Exception] = None
        self.post_cleanup_error: Optional[Exception] = None
        self.user_intel_cleanup: tuple[list[Any], list[Any]] = ([], [])
        self.emitted_events: list[tuple[str, Mapping[str, object]]] = []
        self.emit_error: Optional[Exception] = None
        self.log_cost_val = 0.01
        self.log_cost_error: Optional[Exception] = None
        self.drift_keys: list[str] = []
        self.drift_keys_error: Optional[Exception] = None
        self.added_cycle_perfs: list[Mapping[str, object]] = []

    @asynccontextmanager
    async def open_tx(self, *, read_only: bool = False):
        if self.open_tx_error is not None:
            raise self.open_tx_error
        yield self.tx

    async def commit_tx(self, *, tx: object) -> None:
        self.tx.committed += 1

    def add_activity_log(self, *, category: str, description: str, actor: str, tx: object) -> None:
        self.activity_logs.append((category, description, actor))

    async def is_budget_paused(self, *, settings: Mapping[str, object], force_recheck: bool = True, tx: object) -> bool:
        return self.budget_paused

    async def get_rolling_7day_cost(self, *, tx: object) -> dict[str, object]:
        return dict(self.rolling_cost)

    async def log_cycle_cost(
        self,
        *,
        stage1_in: int,
        stage1_out: int,
        stage2_in: int,
        stage2_out: int,
        settings: Mapping[str, object],
        cycle_id: Optional[str],
        tx: object,
    ) -> float:
        if self.log_cost_error is not None:
            raise self.log_cost_error
        return self.log_cost_val

    async def emit_trading_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None:
        if self.emit_error is not None:
            raise self.emit_error
        self.emitted_events.append((event_type, payload))

    async def get_system_config_row(self, *, key: str, tx: object) -> Optional[object]:
        val = self.configs.get(key)
        if val is None:
            return None
        return val if hasattr(val, "value") else SimpleNamespace(key=key, value=val)

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        val = self.configs.get(key)
        if val is None:
            return None
        return val.value if hasattr(val, "value") else str(val)

    async def upsert_system_config(self, *, key: str, value: str, tx: object, commit: bool = True) -> None:
        existing = self.configs.get(key)
        if hasattr(existing, "value"):
            existing.value = value
        else:
            self.configs[key] = SimpleNamespace(key=key, value=value)

    async def list_system_configs_by_prefix(self, *, prefix: str, tx: object) -> list[object]:
        out: list[object] = []
        for k, v in self.configs.items():
            if k.startswith(prefix):
                out.append(v if hasattr(v, "value") else SimpleNamespace(key=k, value=v))
        return out

    async def list_system_config_keys_like(self, *, pattern: str, tx: object) -> list[str]:
        if self.drift_keys_error is not None:
            raise self.drift_keys_error
        return list(self.drift_keys)

    async def list_closed_paper_trades(
        self,
        *,
        symbol: Optional[str] = None,
        exit_reasons: Optional[list[str]] = None,
        since: Optional[datetime] = None,
        limit: Optional[int] = None,
        order_desc: bool = False,
        tx: object,
    ) -> list[object]:
        if self.closed_paper_error is not None:
            raise self.closed_paper_error
        rows = self.closed_paper_trades
        if symbol is not None:
            rows = [r for r in rows if getattr(r, "symbol", None) == symbol]
        return list(rows[:limit] if limit else rows)

    async def get_latest_vix(self, *, tx: object) -> Optional[object]:
        return self.vix

    async def get_latest_indicator(
        self, *, symbol: str, timeframe: str, indicator_name: str, tx: object
    ) -> Optional[object]:
        return self.indicators.get(symbol)

    async def list_open_positions(self, *, is_paper: Optional[bool] = None, tx: object) -> list[object]:
        return list(self.open_positions)

    async def list_trade_outcomes_since(self, *, since: datetime, tx: object) -> list[object]:
        return list(self.trade_outcomes)

    async def list_high_impact_events(self, *, start: datetime, end: datetime, tx: object) -> list[object]:
        return list(self.high_impact_events)

    async def list_cycle_performances(
        self, *, since: datetime, limit: Optional[int] = None, tx: object
    ) -> list[object]:
        return list(self.cycle_performances)

    def add_cycle_performance(self, *, record: Mapping[str, object], tx: object) -> None:
        self.added_cycle_perfs.append(record)

    async def list_recent_actionable_analyses(self, *, limit: int = 3, tx: object) -> list[object]:
        return list(self.recent_analyses[:limit])

    async def has_recent_actionable_analysis(self, *, since: datetime, tx: object) -> bool:
        if self.has_recent_actionable_err is not None:
            raise self.has_recent_actionable_err
        return self.has_recent_actionable

    async def count_price_bars_since(self, *, timeframe: str, since: datetime, tx: object) -> int:
        if self.m15_bar_count < 0:
            raise RuntimeError("count error")
        return self.m15_bar_count

    async def list_pending_ground_truth_analyses(self, *, cutoff: datetime, tx: object) -> list[object]:
        return list(self.pending_gt)

    async def list_price_bars_in_window(
        self, *, symbol: str, timeframes: list[str], start: datetime, end: datetime, tx: object
    ) -> list[object]:
        return list(self.bars_in_window.get(symbol, []))

    async def list_closed_papers_with_missing_ground_truth(self, *, tx: object) -> list[tuple[object, object]]:
        return list(self.missing_gt_papers)

    async def get_latest_fundamental_brief(self, *, tx: object) -> Optional[object]:
        return self.brief

    async def create_database_backup(self, *, settings: Mapping[str, object]) -> dict[str, object]:
        if isinstance(self.backup_result.get("raise"), Exception):
            raise self.backup_result["raise"]
        return dict(self.backup_result)

    async def cleanup_old_records(self, *, settings: Mapping[str, object], tx: object) -> None:
        if self.cleanup_error is not None:
            raise self.cleanup_error

    async def run_post_cleanup_maintenance(self) -> None:
        if self.post_cleanup_error is not None:
            raise self.post_cleanup_error

    async def list_active_user_intel_for_cleanup(
        self, *, now: datetime, tx: object
    ) -> tuple[list[object], list[object]]:
        return self.user_intel_cleanup


class _FakeCacheWarmer:
    def __init__(self) -> None:
        self.cancelled = False
        self.raise_on_cancel = False
        self.raise_on_warm = False
        self.warm_calls: list[str] = []

    def schedule_warm(self, **kwargs: Any) -> bool:
        if self.raise_on_warm:
            raise RuntimeError("warm boom")
        self.warm_calls.append(kwargs["session_id"])
        return True

    def cancel_all(self) -> None:
        if self.raise_on_cancel:
            raise RuntimeError("cancel boom")
        self.cancelled = True


class _FakeLlmRuntime:
    def __init__(self) -> None:
        self.warmer = _FakeCacheWarmer()
        self.rate_usage: dict[str, object] = {
            "active_providers": ["gemini"],
            "slots": {
                "Gemini Flash": {"used": 1, "max_rpd": 100},
                "Gemini Lite": {"used": 2, "max_rpd": 200},
            },
        }
        self.rate_usage_error: Optional[Exception] = None
        self.timesfm_error: Optional[Exception] = None
        self.checkpoint_error: Optional[Exception] = None
        self.reset_error: Optional[Exception] = None

    async def generate_embedding(
        self,
        text: str,
        *,
        model: Optional[str] = None,
        settings: Optional[Mapping[str, object]] = None,
        output_dimensionality: Optional[int] = 768,
    ) -> Optional[EmbeddingVector]:
        return None

    async def get_credit_balance_report(self) -> CreditBalanceReport:
        return CreditBalanceReport()

    async def condense_tool_observation(
        self,
        tool_name: str,
        raw_output: str,
        *,
        symbol: Optional[str] = None,
        session_id: Optional[str] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> CondensedObservation:
        return CondensedObservation(content=raw_output, original_chars=len(raw_output), condensed_chars=len(raw_output))

    def get_context_usage(self) -> ContextUsageSnapshot:
        return ContextUsageSnapshot(0, 1000, 0.0, 0.0, False)

    def reset_context_tracker(self, *, cycle_id: str) -> None:
        if self.reset_error is not None:
            raise self.reset_error

    def create_cache_warmer(self, settings: Mapping[str, object]) -> object:
        return self.warmer

    def create_graph_checkpoint_saver(self, db_path: str) -> object:
        if self.checkpoint_error is not None:
            raise self.checkpoint_error
        return SimpleNamespace(conn=None)

    async def get_llm_quota_usage(self, *, tx: object) -> dict[str, object]:
        if self.rate_usage_error is not None:
            raise self.rate_usage_error
        return self.rate_usage

    async def run_timesfm_universe_forecasts(
        self,
        *,
        settings: Mapping[str, object],
        symbols: list[str],
        tx: object,
        timeframe: str = "H1",
        horizon_steps: int = 24,
        respect_cache_ttl_hours: Optional[float] = None,
        context_length: Optional[int] = None,
    ) -> None:
        del context_length
        if self.timesfm_error is not None:
            raise self.timesfm_error


class _FakeNotificationPort:
    def __init__(self) -> None:
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.markdowns: list[str] = []
        self.criticals: list[str] = []
        self.warn_error: Optional[Exception] = None
        self.crit_error: Optional[Exception] = None

    @property
    def notifier(self) -> Any:
        return self

    async def send_info(self, message: str) -> NotificationDeliveryResult:
        self.infos.append(message)
        return NotificationDeliveryResult(delivered=True)

    async def send_markdown(self, message: str) -> NotificationDeliveryResult:
        self.markdowns.append(message)
        return NotificationDeliveryResult(delivered=True)

    async def send_warning(self, message: str) -> NotificationDeliveryResult:
        if self.warn_error is not None:
            raise self.warn_error
        self.warnings.append(message)
        return NotificationDeliveryResult(delivered=True)

    async def send_critical(self, message: str) -> NotificationDeliveryResult:
        if self.crit_error is not None:
            raise self.crit_error
        self.criticals.append(message)
        return NotificationDeliveryResult(delivered=True)

    async def send_proposal(self, message: str, *, analysis_id: Optional[int] = None) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_cycle_summary(self, summary: Mapping[str, object]) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def flush_outbox(self) -> int:
        return 0

    def create_notifier(self) -> Any:
        return self

    def get_notifier_factory(self) -> object:
        return type(self)


class _FakeModelProvider:
    def __init__(self, client: Any = None) -> None:
        self.client = client

    def resolve_client_for_role(self, task_role: str, settings: Optional[Mapping[str, object]] = None) -> Any:
        if isinstance(self.client, Exception):
            raise self.client
        return self.client

    def resolve_client_with_fallback(self, task_role: str, settings: Optional[Mapping[str, object]] = None) -> Any:
        return self.client

    def create_client(self, provider: str, model: str, settings: Optional[Mapping[str, object]] = None) -> Any:
        return self.client

    def get_model_capabilities(self, model: str, *, provider: str = "") -> ModelCapabilitySpec:
        return ModelCapabilitySpec(
            provider=provider or "fake", model=model, context_window=8192, max_output_tokens=1024
        )

    def list_candidate_models(
        self, settings: Optional[Mapping[str, object]] = None, *, tier: Optional[str] = None
    ) -> list[str]:
        return ["fake-model"]

    async def generate_structured_with_repair(
        self,
        task_role: str,
        prompt: str,
        *,
        system_prompt: str = "",
        required_fields: Optional[list[str]] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> StructuredGenerationResult:
        return StructuredGenerationResult(succeeded=True, parsed={})

    def resolve_voice_client_and_keys(self, settings: Mapping[str, object]) -> dict[str, object]:
        return {}


@pytest.fixture
def core_ports():
    c = get_container()
    store = _FakeCycleStore()
    llm_rt = _FakeLlmRuntime()
    notif = _FakeNotificationPort()
    provider = _FakeModelProvider()
    c.register_instance("scheduler_cycle_store", store)
    c.register_instance("llm_runtime_port", llm_rt)
    c.register_instance("notification_port", notif)
    c.register_instance("model_provider_port", provider)
    return SimpleNamespace(store=store, llm_rt=llm_rt, notif=notif, provider=provider, container=c)


def test_adhoc_proxy_uses_existing_or_bootstrapped_container(monkeypatch):
    import monika.core.container as bootstrap_mod
    from monika.core.container import ServiceContainer

    c = get_container()
    c.register_instance("execution_service", SimpleNamespace(tag="exec"))
    c.register_instance("risk_gate", SimpleNamespace(tag="rg"))
    c.register_instance("mt5_client", SimpleNamespace(tag="mt5"))
    c.register("dry_run", True)

    ctx = AdHocCycleContext(settings={"trading": {}}, symbols=["EURUSD"], dry_run=True)
    assert ctx.container is c
    assert ctx.execution_service.tag == "exec"
    assert ctx.risk_gate.tag == "rg"
    assert ctx.mt5.tag == "mt5"
    assert ctx.fundamental_stage is not None
    assert ctx.per_asset_stage is not None
    assert ctx.paper_tracker is not None
    ctx.record_stage1_failure(RuntimeError("boom"))
    assert AdHocSchedulerProxy is AdHocCycleContext

    ServiceContainer.reset()
    bootstrapped = SimpleNamespace(
        get=lambda k, d=None: {"mt5_client": "m2", "risk_gate": "r2", "execution_service": "e2"}.get(k, d)
    )
    monkeypatch.setattr(bootstrap_mod, "bootstrap_application", lambda settings, overrides: bootstrapped)
    ctx2 = AdHocCycleContext(settings={"paper_trading": {"enabled": False}}, dry_run=False)
    assert ctx2.mt5 == "m2"
    assert ctx2.risk_gate == "r2"
    assert ctx2.execution_service == "e2"

    ctx_explicit = AdHocCycleContext(
        settings={"trading": {}},
        symbols=[],
        mt5_client=SimpleNamespace(),
        execution_service=SimpleNamespace(),
        risk_gate=SimpleNamespace(),
    )
    assert ctx_explicit.container is None


@pytest.mark.asyncio
async def test_wall_clock_edge_cases_and_sleep(monkeypatch):
    with pytest.raises(ValueError, match="Timezone name cannot be empty"):
        wall_clock.get_tzinfo("   ")

    import zoneinfo

    monkeypatch.setattr(zoneinfo, "ZoneInfo", lambda _name: (_ for _ in ()).throw(RuntimeError("no tzdata")))
    assert wall_clock.get_tzinfo("UTC+7").utcoffset(None) == timedelta(hours=7)
    with pytest.raises(ValueError, match="Unknown or unavailable timezone"):
        wall_clock.get_tzinfo("Mars/Olympus")

    with pytest.raises(ValueError, match="Invalid HH:MM"):
        wall_clock.parse_time_list(["1200"])
    with pytest.raises(ValueError, match="Time out of range"):
        wall_clock.parse_time_list(["25:00"])
    with pytest.raises(ValueError, match="Minimal satu jam"):
        wall_clock.parse_time_list([])

    naive_now = datetime(2026, 8, 19, 5, 0, 0)
    nxt = wall_clock.next_occurrence([dtime(14, 0)], "UTC", now_utc=naive_now)
    prv = wall_clock.previous_occurrence([dtime(4, 0)], "UTC", now_utc=naive_now)
    assert nxt.tzinfo == timezone.utc and prv.tzinfo == timezone.utc

    # sleep_until_next with shutdown_event timeout & cancellation (naive clock.now first)
    calls = iter([datetime(2026, 8, 19, 10, 0, 0), datetime(2026, 8, 19, 10, 0, 0, tzinfo=timezone.utc)])
    monkeypatch.setattr(wall_clock.clock, "now", lambda: next(calls))
    monkeypatch.setattr(
        wall_clock, "next_occurrence", lambda *a, **kw: datetime(2026, 8, 19, 10, 0, 1, tzinfo=timezone.utc)
    )

    async def _fast_wait_for(coro, timeout):
        coro.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(asyncio, "wait_for", _fast_wait_for)
    ev = asyncio.Event()
    res_target = await wall_clock.sleep_until_next([dtime(10, 1)], "UTC", label="t1", shutdown_event=ev)
    assert res_target == datetime(2026, 8, 19, 10, 0, 1, tzinfo=timezone.utc)

    # shutdown_event=None branch -> asyncio.sleep
    slept: list[float] = []

    async def _fake_sleep(sec: float) -> None:
        slept.append(sec)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(wall_clock.clock, "now", lambda: datetime(2026, 8, 19, 10, 0, 0, tzinfo=timezone.utc))
    await wall_clock.sleep_until_next([dtime(10, 1)], "UTC", label="t2", shutdown_event=None)
    assert slept == [1.0]

    # wait_seconds == 0 branch
    monkeypatch.setattr(wall_clock.clock, "now", lambda: datetime(2026, 8, 19, 10, 0, 2, tzinfo=timezone.utc))
    res_zero = await wall_clock.sleep_until_next([dtime(10, 1)], "UTC", label="t3", shutdown_event=None)
    assert res_zero.second == 1


@pytest.mark.asyncio
async def test_cycle_scheduler_helpers_properties_and_times(core_ports, monkeypatch):
    from monika.application.scheduler import cycle_scheduler as cs_mod

    assert cs_mod._to_float(5) == 5.0
    assert cs_mod._to_float(True, 9.0) == 9.0
    assert cs_mod._to_float("3.5") == 3.5
    assert cs_mod._to_float("bad", 2.0) == 2.0
    assert cs_mod._to_float(None, 4.0) == 4.0

    sched = CycleScheduler(settings={"trading": {"asset_universe": ["EURUSD"]}})
    assert sched.fundamental_stage is not None
    assert sched.per_asset_stage is not None
    assert sched.paper_tracker is not None
    mt5_obj = SimpleNamespace(is_demo_account=False)
    sched.mt5 = mt5_obj
    assert sched.mt5 is mt5_obj
    rg_obj = SimpleNamespace()
    sched.risk_gate = rg_obj
    assert sched.risk_gate is rg_obj
    ex_obj = SimpleNamespace()
    sched.execution_service = ex_obj
    assert sched.execution_service is ex_obj
    assert sched.record_stage1_failure() == 1
    assert sched.stage1_consecutive_failures == 1
    assert sched.max_stage1_failures_before_alert == 2
    sched.reset_stage1_failures()
    assert sched.stage1_consecutive_failures == 0

    assert CycleScheduler._default_times_from_interval("bad") == ["07:00", "15:00", "20:00"]
    assert CycleScheduler._default_times_from_interval(0) == ["07:00", "15:00", "20:00"]
    assert CycleScheduler._default_times_from_interval(6.0) == ["00:00", "06:00", "12:00", "18:00"]

    core_ports.store.vix = SimpleNamespace(close=40.0)
    core_ports.store.indicators["EURUSD"] = SimpleNamespace(value_json=json.dumps({"adx": 10}))
    skip, reason = await sched.should_skip_full_cycle()
    assert (skip, reason) == (False, "")

    core_ports.store.vix = None
    core_ports.store.indicators["EURUSD"] = SimpleNamespace(value_json="15")
    assert await sched.should_skip_full_cycle() == (False, "")
    core_ports.store.indicators.pop("EURUSD", None)
    assert await sched.should_skip_full_cycle() == (False, "")

    await sched._handle_weekend_positions()
    await sched._update_analysis_ground_truth()

    # _get_symbol_paper_stats branches
    core_ports.store.closed_paper_trades = [SimpleNamespace(symbol="EURUSD", exit_reason="tp_hit")] * 3
    st_small = await sched._get_symbol_paper_stats(core_ports.store.tx, "EURUSD")
    assert st_small == {"sufficient": False, "trades": 3}

    core_ports.store.closed_paper_trades = [SimpleNamespace(symbol="EURUSD", exit_reason="sl_hit")] * 8
    st_blk = await sched._get_symbol_paper_stats(core_ports.store.tx, "EURUSD")
    assert st_blk["blocked"] is True

    core_ports.store.closed_paper_error = RuntimeError("db err")
    assert await sched._get_symbol_paper_stats(core_ports.store.tx, "EURUSD") == {"sufficient": False, "trades": 0}

    # schedule_cache_warm branches
    assert sched.schedule_cache_warm("s1", 100, 0.1, 0.2, lambda: asyncio.sleep(0)) is True
    assert core_ports.llm_rt.warmer.warm_calls == ["s1"]

    core_ports.llm_rt.warmer.raise_on_warm = True
    assert sched.schedule_cache_warm("s2", 100, 0.1, 0.2, lambda: asyncio.sleep(0)) is False

    sched.settings = SimpleNamespace(trading=None)
    core_ports.llm_rt.warmer.raise_on_warm = False
    assert sched.schedule_cache_warm("s3", 100, 0.1, 0.2, lambda: asyncio.sleep(0)) is True

    sched.settings = {"trading": {"kill_switch_active": True}}
    assert sched.schedule_cache_warm("s4", 100, 0.1, 0.2, lambda: asyncio.sleep(0)) is False

    sched.cache_warmer = None
    assert sched.schedule_cache_warm("s5", 100, 0.1, 0.2, lambda: asyncio.sleep(0)) is False

    # stop & log error branches
    sched.cache_warmer = core_ports.llm_rt.warmer
    core_ports.llm_rt.warmer.raise_on_cancel = True
    sched.stop()
    core_ports.llm_rt.warmer.raise_on_cancel = False
    sched.stop()
    assert core_ports.llm_rt.warmer.cancelled is True
    sched.cache_warmer = None
    sched.stop()

    await sched.log(core_ports.store.tx, "hello")
    assert len(core_ports.store.activity_logs) == 1
    core_ports.store.add_activity_log = lambda **kw: (_ for _ in ()).throw(RuntimeError("log err"))
    await sched._log(core_ports.store.tx, "fail")
    await sched._log_summary({"ok": True})

    with pytest.raises(NotImplementedError):
        await sched.run_once()
    monkeypatch.setattr(_cycle_reporting, "run_daily_calibrations", lambda _s: _noop_coro())
    monkeypatch.setattr(_cycle_maintenance, "refresh_data_sources", lambda _s: _const_coro({"refreshed": True}))
    monkeypatch.setattr(_cycle_maintenance, "safe_run_once", lambda _s: _noop_coro())
    await sched._run_daily_calibrations()
    assert await sched._refresh_data_sources() == {"refreshed": True}
    await sched._safe_run_once()


@pytest.mark.asyncio
async def test_cycle_scheduler_pre_cycle_setup_and_loops(core_ports, monkeypatch):
    import monika.application.analytics.edge_tracker as edge_mod
    import monika.application.analytics.paper_tracker as pt_mod
    import monika.application.analysis.tools.tool_executor as te_mod
    import monika.application.validation.data_validator as dv_mod
    from monika.application.scheduler import cycle_scheduler as cs_mod

    monkeypatch.setattr(asyncio, "sleep", lambda _s: _noop_coro())
    monkeypatch.setattr(
        te_mod,
        "ToolExecutor",
        lambda *_a, **_k: SimpleNamespace(_cleanup_stale_caches=lambda: _noop_coro()),
    )
    monkeypatch.setattr(
        dv_mod,
        "validate_data_freshness",
        lambda *_a, **_k: _const_coro({"ready": False, "errors": ["stale"]}),
    )

    core_ports.store.budget_paused = True
    core_ports.store.rolling_cost = {"projected_monthly": 99999.0}
    core_ports.llm_rt.timesfm_error = RuntimeError("tfm boom")

    stats_seq = iter(
        [
            {"total_trades": 55, "win_rate_pct": 10.0},
            {"total_trades": 55, "win_rate_pct": 10.0},
            {"total_trades": 55, "win_rate_pct": 10.0},
            {"total_trades": 55, "win_rate_pct": 80.0},
            {"total_trades": 2, "win_rate_pct": 10.0},
            {"total_trades": 2, "win_rate_pct": 10.0},
            {"total_trades": 55, "win_rate_pct": 80.0},
            {"total_trades": 55, "win_rate_pct": 80.0},
        ]
    )

    class _StubPT:
        def __init__(self, *a, **kw) -> None:
            pass

        async def get_statistics(self, session, strategy_ids=None):
            return next(stats_seq)

    monkeypatch.setattr(pt_mod, "PaperTracker", _StubPT)
    monkeypatch.setattr(
        edge_mod,
        "compute_edge_status",
        lambda _s: _const_coro(
            {"status": "no_edge", "total_trades": 55, "win_rate": 30, "ci_lower": 20, "ci_upper": 40}
        ),
    )

    # Mock weekday to Monday (0) first, then Saturday (5)
    class _MondayDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 17, 10, 0, tzinfo=tz or timezone.utc)

    class _SatDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 22, 10, 0, tzinfo=tz or timezone.utc)

    monkeypatch.setattr(cs_mod, "datetime", _MondayDt)
    sched = CycleScheduler(
        settings={
            "trading": {
                "auto_execute": True,
                "strategy_profile": "hybrid_optimal",
                "asset_universe": ["EURUSD"],
            },
            "cost_tracking": {"monthly_budget_usd": 10.0},
        },
        dry_run=False,
    )
    # 1) blocked_cfg None -> upsert true + EdgeGate suppress
    res1 = await sched._pre_cycle_setup(forced=False)
    assert res1["effective_auto_execute"] is False

    # 1b) blocked_cfg exists with value="false" -> set value="true" & commit
    core_ports.store.configs["auto_execute_paper_blocked"] = SimpleNamespace(key="a", value="false")
    res1b = await sched._pre_cycle_setup(forced=False)
    assert core_ports.store.configs["auto_execute_paper_blocked"].value == "true"
    assert res1b["effective_auto_execute"] is False

    # 1c) already blocked_cfg value="true" -> stays blocked without re-writing
    res1c = await sched._pre_cycle_setup(forced=False)
    assert res1c["effective_auto_execute"] is False

    # 2) blocked_cfg exists -> update false when MT5 demo
    sched._mt5 = SimpleNamespace(is_demo_account=True, account="demo1")
    core_ports.store.configs["auto_execute_paper_blocked"] = SimpleNamespace(key="a", value="true")
    monkeypatch.setattr(dv_mod, "validate_data_freshness", lambda *_a, **_k: _const_coro({"ready": True, "errors": []}))
    res2 = await sched._pre_cycle_setup(forced=False)
    assert res2["effective_auto_execute"] is False  # suppressed by EdgeGate no_edge after unblock
    assert core_ports.store.configs["auto_execute_paper_blocked"].value == "false"

    # 3) paper_trades < min with non-dry_run and auto_execute=True -> suppressed
    sched._mt5 = None
    core_ports.store.configs["auto_execute_paper_blocked"] = SimpleNamespace(key="a", value="true")
    monkeypatch.setattr(
        edge_mod,
        "compute_edge_status",
        lambda _s: _const_coro({"status": "positive_edge", "total_trades": 55}),
    )
    res3 = await sched._pre_cycle_setup(forced=False)
    assert res3["effective_auto_execute"] is False

    # 3b) dry_run=True and auto_execute=False with paper_trades < min
    sched.dry_run = True
    sched.settings["trading"]["auto_execute"] = False
    res3b = await sched._pre_cycle_setup(forced=False)
    assert res3b["effective_auto_execute"] is False

    # 3c) healthy trades/wr with is_blocked=False and positive_edge -> 309->314 False & 319->326 False
    core_ports.store.configs.pop("auto_execute_paper_blocked", None)
    res3c = await sched._pre_cycle_setup(forced=False)
    assert res3c["effective_auto_execute"] is False
    sched.dry_run = False
    sched.settings["trading"]["auto_execute"] = True

    # 4) blocked=true, paper_wr >= min & paper_trades >= min -> unblocked + weekend crypto override + edge error
    sched.settings["trading"]["strategy_profile"] = "ai_only"
    sched.settings["trading"]["asset_universe"] = ["EURUSD", "BTCUSD"]
    sched.asset_universe = ["EURUSD", "BTCUSD"]
    core_ports.store.configs["auto_execute_paper_blocked"] = SimpleNamespace(key="a", value="true")
    monkeypatch.setattr(cs_mod, "datetime", _SatDt)
    monkeypatch.setattr(edge_mod, "compute_edge_status", lambda _s: _err_coro(RuntimeError("edge err")))
    res4 = await sched._pre_cycle_setup(forced=False)
    assert res4["weekend_symbols_override"] == ["BTCUSD"]
    assert res4["effective_auto_execute"] is True

    # 5) Weekend with no 24/7 assets -> should_skip + ToolExecutor & budget errors
    sched.settings["trading"]["asset_universe"] = ["EURUSD"]
    sched.asset_universe = ["EURUSD"]
    monkeypatch.setattr(
        te_mod,
        "ToolExecutor",
        lambda *_a, **_k: SimpleNamespace(_cleanup_stale_caches=lambda: _err_coro(RuntimeError("te err"))),
    )
    monkeypatch.setattr(core_ports.store, "is_budget_paused", lambda **_k: _err_coro(RuntimeError("budget tx fail")))

    class _FailPT:
        def __init__(self, *a, **kw) -> None:
            pass

        async def get_statistics(self, session, strategy_ids=None):
            raise RuntimeError("pt err")

    monkeypatch.setattr(pt_mod, "PaperTracker", _FailPT)
    res5 = await sched._pre_cycle_setup(forced=False)
    assert res5["should_skip"] is True
    assert res5["skip_reason"] == "market_closed_weekend"
    assert res5["effective_auto_execute"] is False

    # 6) start() and run_scheduled_reports_loop()
    core_ports.store.open_tx_error = None
    monkeypatch.setattr(cs_mod, "datetime", _MondayDt)
    sched2 = CycleScheduler(
        settings={"trading": {"schedule": {"run_immediately_on_first_start": True, "weekly_report_weekday": 0}}}
    )
    safe_calls = 0

    async def _fake_safe_run():
        nonlocal safe_calls
        safe_calls += 1
        if safe_calls >= 2:
            sched2.stop()

    monkeypatch.setattr(sched2, "_safe_run_once", _fake_safe_run)
    monkeypatch.setattr(
        wall_clock,
        "sleep_until_next",
        lambda *_a, **_k: _const_coro(datetime(2026, 8, 17, 7, 0, tzinfo=timezone.utc)),
    )
    await sched2.start()
    assert safe_calls == 2

    # run_immediately_on_first_start=False and stop during sleep
    sched3 = CycleScheduler(settings={"trading": {"schedule": {"run_immediately_on_first_start": False}}})

    async def _stop_on_sleep(*_a, **_k):
        sched3.stop()
        return datetime(2026, 8, 17, 7, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(wall_clock, "sleep_until_next", _stop_on_sleep)
    await sched3.start()
    assert sched3._running is False

    # run_scheduled_reports_loop: non-weekly weekday -> loop exits normally when stopped in callback + sleep-stop break
    import monika.core.config.settings as settings_mod

    sched4 = CycleScheduler(settings={"trading": {"schedule": {"weekly_report_weekday": 1}}})
    loop_iter = 0

    async def _report_sleep(*_a, **_k):
        nonlocal loop_iter
        loop_iter += 1
        return datetime(2026, 8, 17, 8, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(wall_clock, "sleep_until_next", _report_sleep)
    monkeypatch.setattr(
        settings_mod,
        "load_settings",
        lambda: (
            (_ for _ in ()).throw(RuntimeError("reload fail"))
            if loop_iter == 0
            else {"trading": {"schedule": {"weekly_report_weekday": 0}}}
        ),
    )
    monkeypatch.setattr(sched4, "_send_daily_report", lambda: _err_coro(RuntimeError("daily")))
    monkeypatch.setattr(
        sched4,
        "_run_daily_calibrations",
        lambda: (
            (sched4.stop(), _err_coro(RuntimeError("cal")))[1] if loop_iter >= 2 else _err_coro(RuntimeError("cal"))
        ),
    )
    monkeypatch.setattr(sched4, "_send_weekly_edge_assessment", lambda: _err_coro(RuntimeError("wk")))
    await sched4.run_scheduled_reports_loop()
    assert loop_iter == 2

    # Stop during sleep_until_next -> hits break inside loop
    sched5 = CycleScheduler(settings={"trading": {"schedule": {"weekly_report_weekday": 0}}})
    monkeypatch.setattr(settings_mod, "load_settings", lambda: {"trading": {"schedule": {}}})

    async def _sleep_and_stop(*_a, **_k):
        sched5.stop()
        return datetime(2026, 8, 17, 8, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(wall_clock, "sleep_until_next", _sleep_and_stop)
    await sched5.run_scheduled_reports_loop()
    assert sched5._reports_running is False


@pytest.mark.asyncio
async def test_cycle_maintenance_weekend_gt_and_safe_run(core_ports, monkeypatch):
    from zoneinfo import ZoneInfo
    import monika.core.config.settings as settings_mod

    class _FakeExec:
        def __init__(self, fail=False) -> None:
            self.fail = fail
            self.closed: list[int] = []
            self.modified: list[tuple[int, float]] = []

        async def close_position_by_ticket(self, ticket, requested_by="", reason=""):
            if self.fail:
                raise RuntimeError("close fail")
            self.closed.append(ticket)

        async def modify_position_sl_tp(self, ticket, sl=None, tp=None, requested_by=""):
            if self.fail:
                raise RuntimeError("mod fail")
            self.modified.append((ticket, sl))

    # Non-Friday early return
    class _WedDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 19, 15, 0, tzinfo=tz or timezone.utc)

    monkeypatch.setattr(_cycle_maintenance, "datetime", _WedDt)
    sched = CycleScheduler(settings={"trading": {"weekend_management": {"enabled": True}}})
    assert await _cycle_maintenance.handle_weekend_positions(sched) == {}

    # Friday 15:00 ET
    class _Fri15ET(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 21, 15, 0, tzinfo=ZoneInfo("America/New_York"))

    monkeypatch.setattr(_cycle_maintenance, "datetime", _Fri15ET)
    sched_dis = CycleScheduler(settings={"trading": {"weekend_management": {"enabled": False}}})
    assert await _cycle_maintenance.handle_weekend_positions(sched_dis) == {}

    # Empty positions_at_risk
    core_ports.store.open_positions = [
        SimpleNamespace(symbol="BTCUSD", direction="buy", volume=0.1, entry_price=1, mt5_ticket=1)
    ]
    assert await _cycle_maintenance.handle_weekend_positions(sched) == {"positions_checked": 0}

    # close_positions strategy (success + fail)
    pos_eur = SimpleNamespace(
        symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, sl=1.0, tp=1.2, mt5_ticket=10
    )
    core_ports.store.open_positions = [pos_eur]
    exec_ok = _FakeExec()
    sched_cp = CycleScheduler(
        settings={"trading": {"weekend_management": {"strategy": "close_positions"}}},
        execution_service=exec_ok,
    )
    res_cp = await _cycle_maintenance.handle_weekend_positions(sched_cp)
    assert res_cp == {"positions_alerted": 1, "strategy": "close_positions"}
    assert exec_ok.closed == [10]

    sched_cp._execution_service = _FakeExec(fail=True)
    await _cycle_maintenance.handle_weekend_positions(sched_cp)
    core_ports.store.open_positions = [
        SimpleNamespace(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, sl=1.0, tp=1.2, mt5_ticket=None)
    ]
    await _cycle_maintenance.handle_weekend_positions(sched_cp)

    # close_if_profitable: > threshold (buy & sell), >0.1 (breakeven), <=0.1 (leave open), missing curr / no ticket
    pos_sell = SimpleNamespace(
        symbol="GBPUSD", direction="sell", volume=0.2, entry_price=1.2000, sl=1.21, tp=1.18, mt5_ticket=11
    )
    pos_be = SimpleNamespace(
        symbol="USDJPY", direction="buy", volume=0.1, entry_price=100.0, sl=99.0, tp=102.0, mt5_ticket=12
    )
    pos_loss = SimpleNamespace(
        symbol="AUDUSD", direction="buy", volume=0.1, entry_price=1.0, sl=0.9, tp=1.1, mt5_ticket=13
    )
    pos_notkt = SimpleNamespace(
        symbol="NZDUSD", direction="buy", volume=0.1, entry_price=1.0, sl=0.9, tp=1.1, mt5_ticket=None
    )
    pos_nocurr = SimpleNamespace(
        symbol="USDCAD", direction="buy", volume=0.1, entry_price=1.0, sl=0.9, tp=1.1, mt5_ticket=14
    )
    pos_unmatched = SimpleNamespace(
        symbol="USDCHF", direction="buy", volume=0.1, entry_price=1.0, sl=0.9, tp=1.1, mt5_ticket=999
    )
    core_ports.store.open_positions = [pos_eur, pos_sell, pos_be, pos_loss, pos_notkt, pos_nocurr, pos_unmatched]

    class _FakeMt5:
        async def get_open_positions(self):
            return [
                {"ticket": 10, "price_current": 1.15},  # +4.5% buy -> close
                {"ticket": 11, "price_current": 1.18},  # +1.67% sell -> close
                {"ticket": 12, "price_current": 100.2},  # +0.2% -> BE
                {"ticket": 13, "price_current": 0.99},  # loss -> leave open
                {"ticket": 14, "price_current": None},  # missing curr
            ]

    exec_prof = _FakeExec()
    sched_prof = CycleScheduler(
        settings={"trading": {"weekend_management": {"strategy": "close_if_profitable", "profit_threshold_pct": 0.5}}},
        mt5_client=_FakeMt5(),
        execution_service=exec_prof,
    )
    res_prof = await _cycle_maintenance.handle_weekend_positions(sched_prof)
    assert res_prof["strategy"] == "close_if_profitable"
    assert exec_prof.closed == [10, 11]
    assert exec_prof.modified == [(12, 100.0)]

    # close_if_profitable with failing close_position_by_ticket & failing modify_position_sl_tp
    sched_prof._execution_service = _FakeExec(fail=True)
    core_ports.store.open_positions = [pos_eur, pos_be]
    await _cycle_maintenance.handle_weekend_positions(sched_prof)
    # close_if_profitable with failing mt5
    sched_prof._mt5 = SimpleNamespace(get_open_positions=lambda: _err_coro(RuntimeError("mt5 err")))
    core_ports.store.open_positions = [pos_eur]
    await _cycle_maintenance.handle_weekend_positions(sched_prof)

    # alert_only + send_warning failing
    sched_alert = CycleScheduler(settings={"trading": {"weekend_management": {"strategy": "alert_only"}}})
    core_ports.notif.warn_error = RuntimeError("tg err")
    res_al = await _cycle_maintenance.handle_weekend_positions(sched_alert)
    assert res_al["strategy"] == "alert_only"
    core_ports.notif.warn_error = None

    # refresh_data_sources
    sched_ref = CycleScheduler(
        settings={}, macro_data_scheduler=SimpleNamespace(refresh_macro_data=lambda: _const_coro({"ok": 1}))
    )
    assert await _cycle_maintenance.refresh_data_sources(sched_ref) == {"ok": 1}
    import monika.application.scheduler.macro_data_scheduler as mds_mod

    monkeypatch.setattr(
        mds_mod, "MacroDataScheduler", lambda _s: SimpleNamespace(refresh_macro_data=lambda: _const_coro({"ok": 2}))
    )
    sched_ref.macro_data_scheduler = None
    assert await _cycle_maintenance.refresh_data_sources(sched_ref) == {"ok": 2}

    # update_analysis_ground_truth
    now_gt = datetime(2026, 8, 21, 15, 0, tzinfo=timezone.utc)
    a_no_px = SimpleNamespace(price_at_analysis=None)
    a_due = SimpleNamespace(
        symbol="EURUSD",
        price_at_analysis=1.1000,
        generated_at=now_gt - timedelta(hours=30),
        decision="buy",
        direction_correct_4h=None,
        direction_correct_24h=None,
    )
    a_none_bars = SimpleNamespace(
        symbol="GBPUSD",
        price_at_analysis=1.25,
        generated_at=(now_gt - timedelta(hours=26)).replace(tzinfo=None),
        decision="sell",
        direction_correct_4h=None,
        direction_correct_24h=None,
    )
    a_already = SimpleNamespace(
        symbol="EURUSD",
        price_at_analysis=1.1,
        generated_at=now_gt - timedelta(hours=5),
        decision="buy",
        direction_correct_4h=True,
        direction_correct_24h=None,
    )
    core_ports.store.pending_gt = [a_no_px, a_due, a_none_bars, a_already]
    core_ports.store.bars_in_window = {
        "EURUSD": [
            None,
            SimpleNamespace(timestamp=(now_gt - timedelta(hours=26)).replace(tzinfo=None), close=1.1100),
            SimpleNamespace(timestamp=now_gt - timedelta(hours=6), close=1.1200),
        ]
    }
    p1 = SimpleNamespace(exit_reason="tp_hit", exit_price=1.12)
    an1 = SimpleNamespace(
        direction_correct_4h=None, direction_correct_24h=None, price_4h_after=None, price_24h_after=None
    )
    an2 = SimpleNamespace(
        direction_correct_4h=True, direction_correct_24h=False, price_4h_after=1.1, price_24h_after=1.0
    )
    core_ports.store.missing_gt_papers = [(p1, an1), (p1, an2), (p1, None)]
    await _cycle_maintenance.update_analysis_ground_truth(sched_ref)
    assert a_due.direction_correct_4h is True
    assert a_due.direction_correct_24h is True
    assert an1.direction_correct_4h is True and an1.direction_correct_24h is True

    # safe_run_once (config reload, backup true/false/err, missing optional attrs, run_once crash logging)
    sched_min = SimpleNamespace(
        settings={"trading": {"asset_universe": ["EURUSD"]}, "database": {"backup": {"enabled": False}}},
        asset_universe=["EURUSD"],
        cycle_hours=8.0,
        timezone_name="UTC",
        cycle_times_local=["07:00"],
        daily_report_time_local="08:00",
        weekly_report_day=5,
        _default_times_from_interval=CycleScheduler._default_times_from_interval,
        run_once=lambda: _noop_coro(),
        _log=lambda *_a, **_k: _noop_coro(),
    )
    monkeypatch.setattr(
        settings_mod,
        "load_settings",
        lambda: {"trading": {"asset_universe": ["EURUSD"]}, "database": {"backup": {"enabled": False}}},
    )
    await _cycle_maintenance.safe_run_once(sched_min)

    sched_safe = CycleScheduler(
        settings={"trading": {"asset_universe": ["EURUSD"]}},
        execution_service=SimpleNamespace(settings={}),
        risk_gate=SimpleNamespace(settings={}),
    )
    new_cfg = {
        "trading": {
            "asset_universe": ["XAUUSD"],
            "schedule": {
                "analysis_cycle_hours": 4.0,
                "timezone": "UTC",
                "cycle_times_local": ["01:00", "13:00"],
                "daily_report_time_local": "09:00",
                "weekly_report_weekday": 2,
            },
        },
        "database": {"backup": {"enabled": True}},
    }
    monkeypatch.setattr(settings_mod, "load_settings", lambda: new_cfg)
    monkeypatch.setattr(sched_safe, "run_once", lambda: _noop_coro())
    await _cycle_maintenance.safe_run_once(sched_safe)
    assert sched_safe.asset_universe == ["XAUUSD"]
    assert sched_safe.weekly_report_day == 2

    # Recent _last_backup skips backup; then reset & backup returns success=False, then backup raises & run_once crashes
    await _cycle_maintenance.safe_run_once(sched_safe)
    delattr(sched_safe, "_last_backup")
    core_ports.store.backup_result = {"success": False}
    await _cycle_maintenance.safe_run_once(sched_safe)

    delattr(sched_safe, "_last_backup")
    core_ports.store.backup_result = {"raise": RuntimeError("bkp fail")}
    monkeypatch.setattr(sched_safe, "run_once", lambda: _err_coro(RuntimeError("cycle crash")))
    await _cycle_maintenance.safe_run_once(sched_safe)
    assert any("CYCLE CRASHED" in desc for _, desc, _ in core_ports.store.activity_logs)


@pytest.mark.asyncio
async def test_cycle_reporting_daily_calibrations_weekly_and_daily(core_ports, monkeypatch):
    import monika.application.analytics.adversarial_outcome_tracker as adv_mod
    import monika.application.analytics.agent_performance_monitor as apm_mod
    import monika.application.analytics.analysis_tracker as at_mod
    import monika.application.analytics.cds_outcome_tracker as cds_out_mod
    import monika.application.analytics.edge_tracker as edge_mod
    import monika.application.analytics.news_classification_tracker as nct_mod
    import monika.application.analytics.paper_tracker as pt_mod
    import monika.application.analytics.specialist_tracker as spec_mod
    import monika.application.analytics.strategy_edge_tracker as set_mod
    import monika.application.analysis.memory.lesson_consolidator as lc_mod
    import monika.application.analysis.memory.memory_compressor as mc_mod
    import monika.application.calibration.cds_threshold_calibrator as ctc_mod
    import monika.application.calibration.confidence_calibrator as cc_mod
    import monika.application.calibration.prescreen_calibrator as pc_mod
    import monika.application.protocol.coherence_flag_tracker as cft_mod
    import monika.core.telemetry.reporting.tearsheet_generator as tg_mod

    sched = CycleScheduler(settings={"trading": {"asset_universe": ["EURUSD", "XAUUSD"]}})

    # 1. run_daily_calibrations happy path (cfg=None, then old naive cfg, then recent cfg, then errors)
    monkeypatch.setattr(set_mod, "apply_disable_flags", lambda *_a: _const_coro(["strat1"]))
    monkeypatch.setattr(
        ctc_mod,
        "run_calibration_if_due",
        lambda *_a: _const_coro({"status": "calibrated", "recommendations": {"a": 1}}),
    )
    monkeypatch.setattr(cds_out_mod, "auto_calibrate_cds_threshold", lambda *_a: _const_coro((7.5, "ok")))
    monkeypatch.setattr(
        adv_mod,
        "compute_adversarial_check_correlation",
        lambda *_a: _const_coro(
            {"status": "analyzed", "recommendation": "widen", "is_predictive": False, "flagged_total": 12}
        ),
    )
    monkeypatch.setattr(
        nct_mod,
        "compute_news_classification_calibration",
        lambda *_a: _const_coro({"over_classification_suspected": True, "by_impact": {}}),
    )
    monkeypatch.setattr(cc_mod, "apply_calibration_correction", lambda *_a: _noop_coro())
    monkeypatch.setattr(lc_mod, "consolidate_lessons_to_playbook", lambda *_a: _const_coro("content"))
    monkeypatch.setattr(lc_mod, "auto_promote_high_confidence_rules", lambda *_a: _const_coro([1]))
    await _cycle_reporting.run_daily_calibrations(sched)
    assert "news_auto_tighten" in core_ports.store.configs

    # Old naive cfg -> updates existing cfg; recent cfg skips; false branches for empty results
    old_naive = (datetime.now(timezone.utc) - timedelta(days=10)).replace(tzinfo=None).isoformat()
    core_ports.store.configs["lesson_consolidation_last_run"] = SimpleNamespace(key="k", value=old_naive)
    monkeypatch.setattr(cc_mod, "apply_calibration_correction", lambda *_a: _err_coro(ImportError("no impl")))
    await _cycle_reporting.run_daily_calibrations(sched)

    # Empty / non-triggered return paths + recent cfg skipping lesson consolidation
    monkeypatch.setattr(set_mod, "apply_disable_flags", lambda *_a: _const_coro([]))
    monkeypatch.setattr(ctc_mod, "run_calibration_if_due", lambda *_a: _const_coro({"status": "skipped"}))
    monkeypatch.setattr(
        adv_mod,
        "compute_adversarial_check_correlation",
        lambda *_a: _const_coro({"status": "analyzed", "is_predictive": True, "flagged_total": 12}),
    )
    monkeypatch.setattr(
        nct_mod,
        "compute_news_classification_calibration",
        lambda *_a: _const_coro({"over_classification_suspected": False}),
    )
    await _cycle_reporting.run_daily_calibrations(sched)

    # Non-analyzed adv + consolidate returns empty + delete cfg so error path hits lines 119-120
    core_ports.store.configs["lesson_consolidation_last_run"] = SimpleNamespace(key="k", value=old_naive)
    monkeypatch.setattr(
        adv_mod, "compute_adversarial_check_correlation", lambda *_a: _const_coro({"status": "insufficient"})
    )
    monkeypatch.setattr(lc_mod, "consolidate_lessons_to_playbook", lambda *_a: _const_coro(None))
    monkeypatch.setattr(lc_mod, "auto_promote_high_confidence_rules", lambda *_a: _const_coro([]))
    await _cycle_reporting.run_daily_calibrations(sched)

    # Error path for every sub-block + generic Exception on confidence calibrator
    core_ports.store.configs.pop("lesson_consolidation_last_run", None)
    monkeypatch.setattr(set_mod, "apply_disable_flags", lambda *_a: _err_coro(RuntimeError("e0")))
    monkeypatch.setattr(ctc_mod, "run_calibration_if_due", lambda *_a: _err_coro(RuntimeError("e1")))
    monkeypatch.setattr(cds_out_mod, "auto_calibrate_cds_threshold", lambda *_a: _err_coro(RuntimeError("e2")))
    monkeypatch.setattr(adv_mod, "compute_adversarial_check_correlation", lambda *_a: _err_coro(RuntimeError("e3")))
    monkeypatch.setattr(nct_mod, "compute_news_classification_calibration", lambda *_a: _err_coro(RuntimeError("e4")))
    monkeypatch.setattr(cc_mod, "apply_calibration_correction", lambda *_a: _err_coro(RuntimeError("e5")))
    monkeypatch.setattr(lc_mod, "consolidate_lessons_to_playbook", lambda *_a: _err_coro(RuntimeError("e6")))
    await _cycle_reporting.run_daily_calibrations(sched)

    core_ports.store.open_tx_error = RuntimeError("outer tx fail")
    await _cycle_reporting.run_daily_calibrations(sched)
    core_ports.store.open_tx_error = None

    # 2. send_weekly_edge_assessment (rich + fallback + outer error)
    monkeypatch.setattr(
        at_mod, "get_direction_accuracy_report", lambda *_a: _const_coro({"direction_accuracy_4h": 62.0})
    )
    monkeypatch.setattr(at_mod, "compute_factor_effectiveness", lambda *_a: _const_coro({"smc": {"win_rate": 70}}))
    monkeypatch.setattr(
        sched._paper_tracker, "get_statistics", lambda *_a: _const_coro({"win_rate_pct": 55, "total_trades": 20})
    )
    monkeypatch.setattr(
        edge_mod,
        "compute_edge_status",
        lambda *_a: _const_coro(
            {"status": "uncertain", "z_score": 0.5, "ci_lower": 40, "ci_upper": 60, "action": "Hold"}
        ),
    )
    monkeypatch.setattr(at_mod, "analyze_debate_impact", lambda *_a: _const_coro({"judge_alignment_pct": 80}))
    monkeypatch.setattr(
        cft_mod,
        "compute_coherence_override_impact",
        lambda *_a: _const_coro({"insufficient_data": False, "recommendation": "Keep"}),
    )
    monkeypatch.setattr(mc_mod, "compress_agent_memory", lambda *_a: _noop_coro())
    monkeypatch.setattr(spec_mod, "check_specialist_model_quality", lambda *_a: _const_coro({"alerts": ["Low acc"]}))
    core_ports.store.closed_paper_trades = [SimpleNamespace(pnl_pct=1.0), SimpleNamespace(pnl_pct=-0.5)]
    monkeypatch.setattr(
        tg_mod.QuantTearsheetGenerator,
        "generate_from_trades",
        lambda _t: SimpleNamespace(
            annualized_sharpe=1.5,
            annualized_sortino=2.0,
            calmar_ratio=1.1,
            max_drawdown_pct=3.0,
            max_drawdown_duration_days=2.0,
            daily_std_pct=0.5,
            profit_factor=1.8,
            payoff_ratio=1.5,
            expectancy_r=0.4,
            expectancy_usd=25.0,
        ),
    )
    core_ports.provider.client = SimpleNamespace(generate_text=lambda *_a, **_k: _const_coro("Exec summary"))
    await _cycle_reporting.send_weekly_edge_assessment(sched)
    assert len(core_ports.notif.markdowns) == 1

    # Fallback branches in weekly report
    core_ports.store.closed_paper_error = RuntimeError("paper err")
    monkeypatch.setattr(at_mod, "get_direction_accuracy_report", lambda *_a: _const_coro({}))
    monkeypatch.setattr(at_mod, "compute_factor_effectiveness", lambda *_a: _const_coro({}))
    monkeypatch.setattr(at_mod, "analyze_debate_impact", lambda *_a: _const_coro({}))
    monkeypatch.setattr(edge_mod, "compute_edge_status", lambda *_a: _const_coro({"status": "insufficient_data"}))
    core_ports.provider.client = SimpleNamespace(generate_text=lambda *_a, **_k: _const_coro("   "))
    await _cycle_reporting.send_weekly_edge_assessment(sched)
    core_ports.provider.client = RuntimeError("llm down")
    await _cycle_reporting.send_weekly_edge_assessment(sched)

    core_ports.store.closed_paper_error = None
    monkeypatch.setattr(
        tg_mod.QuantTearsheetGenerator,
        "generate_from_trades",
        lambda _t: (_ for _ in ()).throw(RuntimeError("ts fail")),
    )
    await _cycle_reporting.send_weekly_edge_assessment(sched)

    core_ports.store.open_tx_error = RuntimeError("weekly outer err")
    await _cycle_reporting.send_weekly_edge_assessment(sched)
    core_ports.store.open_tx_error = None

    # 3. send_daily_report (rich path covering all branches)
    now_r = datetime.now(timezone.utc)
    core_ports.store.trade_outcomes = [SimpleNamespace(pnl_usd=100.0), SimpleNamespace(pnl_usd=-20.0)]
    core_ports.store.open_positions = [
        SimpleNamespace(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, sl=1.0)
    ]
    core_ports.store.high_impact_events = [
        SimpleNamespace(event_time=now_r, currency="USD", event_name="NFP"),
        SimpleNamespace(event_time=None, currency="EUR", event_name="ECB"),
    ]
    core_ports.store.vix = SimpleNamespace(close=32.0)
    core_ports.store.rolling_cost = {"projected_monthly": 99999.0}
    core_ports.store.closed_paper_trades = [
        SimpleNamespace(exit_reason="tp_hit", pnl_pct=1.0),
        SimpleNamespace(exit_reason="sl_hit", pnl_pct=-0.5),
        SimpleNamespace(exit_reason="tp_hit", pnl_pct=0.8),
    ]
    core_ports.store.cycle_performances = [SimpleNamespace(assets_analyzed=3, assets_skipped=1)]
    core_ports.store.recent_analyses = [SimpleNamespace(symbol="EURUSD", decision="buy", confidence=0.8)]
    core_ports.store.m15_bar_count = 42
    core_ports.store.configs["news_tier_calibration_directives"] = json.dumps(
        {
            "directives": ["HIGH tier tightened after over-classification audit."],
            "computed_at": "2026-11-12T01:00:15.011713+00:00",
        }
    )

    monkeypatch.setattr(
        pt_mod,
        "PaperTracker",
        lambda *_a: SimpleNamespace(
            get_statistics=lambda *_x: _const_coro(
                {
                    "total_trades": 5,
                    "win_rate_pct": 30.0,
                    "avg_pnl_pct": -0.1,
                    "total_pnl_pct": -0.5,
                    "by_symbol": {"EURUSD": {"trades": 4, "win_rate": 25.0}},
                }
            )
        ),
    )
    monkeypatch.setattr(
        at_mod,
        "get_confluence_calibration_status",
        lambda *_a: _const_coro(
            {
                "insufficient_data": False,
                "recommendation": "RAISE",
                "current_threshold": 6,
                "optimal_threshold_from_data": 7,
            }
        ),
    )
    monkeypatch.setattr(
        at_mod,
        "compute_analysis_quality_report",
        lambda *_a, **_k: _const_coro(
            {"total_outcomes": 6, "overall_win_rate": 30, "by_symbol": {"EURUSD": {"total": 4, "win_rate": 25}}}
        ),
    )
    monkeypatch.setattr(
        pc_mod,
        "compute_prescreen_skip_quality",
        lambda *_a: _const_coro({"insufficient_data": False, "false_skip_rate": 40.0}),
    )
    monkeypatch.setattr(
        at_mod,
        "detect_score_inflation",
        lambda *_a, **_k: _const_coro(
            {
                "insufficient_data": False,
                "alert": True,
                "direction": "INFLATING",
                "drift": 2.5,
                "first_half_avg_score": 6.0,
                "second_half_avg_score": 8.5,
            }
        ),
    )
    monkeypatch.setattr(
        apm_mod,
        "compute_agent_accuracy_report",
        lambda *_a, **_k: _const_coro(
            {
                "stage1_bias_accuracy": {
                    "total_checked": 12,
                    "overall": 55.0,
                    "interpretation": "OK",
                    "by_currency": {"USD": {"accuracy": 40, "total": 6}, "EUR": {"accuracy": 70, "total": 6}},
                }
            }
        ),
    )
    monkeypatch.setattr(
        at_mod,
        "compute_model_source_performance",
        lambda *_a, **_k: _const_coro(
            {
                "by_source": {
                    "sonnet": {"win_rate": 30, "wins": 3, "total_closed": 10},
                    "haiku": {"win_rate": 55, "wins": 5, "total_closed": 9},
                }
            }
        ),
    )
    monkeypatch.setattr(apm_mod, "get_currency_confidence_ceiling", lambda *_a, **_k: _const_coro({"USD": 0.75}))
    core_ports.provider.client = SimpleNamespace(generate_text=lambda *_a, **_k: _const_coro("Daily exec"))
    monkeypatch.setattr(
        tg_mod.QuantTearsheetGenerator,
        "generate_from_trades",
        lambda _t: SimpleNamespace(
            annualized_sharpe=1.2,
            annualized_sortino=1.4,
            max_drawdown_pct=2.0,
            profit_factor=1.5,
            expectancy_r=0.3,
            expectancy_usd=15.0,
        ),
    )
    await _cycle_reporting.send_daily_report(sched)
    assert len(core_ports.notif.infos) == 1
    first_daily = core_ports.notif.infos[0]
    assert "Prescreen Skip" in first_daily
    assert "Haiku" not in first_daily
    assert "12 Nov 2026" in first_daily
    assert "<blockquote expandable>" in first_daily
    assert "┌" in first_daily

    # Second pass: VIX defensive / normal, DEFLATING, error fallbacks, empty analyses, 0 M15 bars
    sched._mt5 = SimpleNamespace()
    sched.cycle_times_local = ["bad"]
    core_ports.store.vix = SimpleNamespace(close=27.0)
    core_ports.store.recent_analyses = []
    core_ports.store.m15_bar_count = 0
    core_ports.store.rolling_cost = {"raise": True}  # forces _to_float / error branch
    core_ports.store.get_rolling_7day_cost = lambda **kw: _err_coro(RuntimeError("cost err"))
    core_ports.llm_rt.rate_usage_error = RuntimeError("rate err")
    monkeypatch.setattr(pt_mod, "PaperTracker", lambda *_a: (_ for _ in ()).throw(RuntimeError("pt fail")))
    monkeypatch.setattr(at_mod, "get_confluence_calibration_status", lambda *_a: _err_coro(RuntimeError("cal err")))
    monkeypatch.setattr(at_mod, "compute_analysis_quality_report", lambda *_a, **_k: _err_coro(RuntimeError("aq err")))
    monkeypatch.setattr(pc_mod, "compute_prescreen_skip_quality", lambda *_a: _err_coro(RuntimeError("ps err")))
    monkeypatch.setattr(
        at_mod,
        "detect_score_inflation",
        lambda *_a, **_k: _const_coro(
            {
                "insufficient_data": False,
                "alert": True,
                "direction": "DEFLATING",
                "drift": -1.5,
                "first_half_avg_score": 8.0,
                "second_half_avg_score": 6.5,
            }
        ),
    )
    monkeypatch.setattr(apm_mod, "compute_agent_accuracy_report", lambda *_a, **_k: _err_coro(RuntimeError("apm err")))
    monkeypatch.setattr(at_mod, "compute_model_source_performance", lambda *_a, **_k: _err_coro(RuntimeError("ms err")))
    monkeypatch.setattr(apm_mod, "get_currency_confidence_ceiling", lambda *_a, **_k: _err_coro(RuntimeError("cc err")))
    core_ports.provider.client = SimpleNamespace()  # not _TextGenerator
    await _cycle_reporting.send_daily_report(sched)

    # Third pass: VIX normal (<25), m15 count error, inflation check error, LLM error, tearsheet error, MAINTAIN calib
    core_ports.llm_rt.rate_usage_error = None
    core_ports.llm_rt.rate_usage = {"active_providers": ["anthropic", "openrouter"], "slots": {"bad": "ignored"}}
    core_ports.store.vix = SimpleNamespace(close=15.0)
    core_ports.store.m15_bar_count = -1
    core_ports.store.configs["news_tier_calibration_directives"] = "{}"
    monkeypatch.setattr(
        tg_mod.QuantTearsheetGenerator,
        "generate_from_trades",
        lambda _t: (_ for _ in ()).throw(RuntimeError("ts daily fail")),
    )
    monkeypatch.setattr(
        at_mod,
        "get_confluence_calibration_status",
        lambda *_a: _const_coro({"insufficient_data": False, "recommendation": "MAINTAIN"}),
    )
    monkeypatch.setattr(
        at_mod,
        "compute_analysis_quality_report",
        lambda *_a, **_k: _const_coro(
            {"total_outcomes": 6, "overall_win_rate": 70, "by_symbol": {"EURUSD": {"total": 4, "win_rate": 70}}}
        ),
    )
    monkeypatch.setattr(pc_mod, "compute_prescreen_skip_quality", lambda *_a: _const_coro({"insufficient_data": True}))
    monkeypatch.setattr(
        pt_mod,
        "PaperTracker",
        lambda *_a: SimpleNamespace(
            get_statistics=lambda *_x: _const_coro(
                {"total_trades": 5, "win_rate_pct": 55.0, "by_symbol": {"EURUSD": {"trades": 1}}}
            )
        ),
    )
    monkeypatch.setattr(
        at_mod,
        "detect_score_inflation",
        lambda *_a, **_k: _const_coro({"insufficient_data": False, "alert": True, "direction": "FLAT", "drift": 0.0}),
    )
    core_ports.provider.client = RuntimeError("prov err")
    await _cycle_reporting.send_daily_report(sched)

    # Fourth pass: PaperTracker inner by_symbol exception + inflation error + insufficient calibration data + 0 closed
    core_ports.llm_rt.rate_usage = {"active_providers": [], "slots": None}
    core_ports.store.trade_outcomes = []
    core_ports.store.configs["news_tier_calibration_directives"] = json.dumps({"USD": "strict"})
    sched.asset_universe = []
    monkeypatch.setattr(
        at_mod, "get_confluence_calibration_status", lambda *_a: _const_coro({"insufficient_data": True})
    )
    monkeypatch.setattr(
        pt_mod,
        "PaperTracker",
        lambda *_a: SimpleNamespace(
            get_statistics=lambda *_x: _const_coro({"total_trades": 5, "win_rate_pct": 40.0, "by_symbol": 123})
        ),
    )
    monkeypatch.setattr(at_mod, "detect_score_inflation", lambda *_a, **_k: _err_coro(RuntimeError("inf err")))
    await _cycle_reporting.send_daily_report(sched)
    assert "N/A (0 closed)" in core_ports.notif.infos[-1]
    assert "+$0.00" in core_ports.notif.infos[-1]
    assert "0/1 (" not in core_ports.notif.infos[-1]

    # Outer error
    core_ports.store.open_tx_error = RuntimeError("daily outer err")
    await _cycle_reporting.send_daily_report(sched)


@pytest.mark.asyncio
async def test_graph_cycle_scheduler_helpers_and_maintenance(core_ports, monkeypatch, tmp_path):
    import monika.application.agent.turn_lease_manager as lease_mod
    import monika.application.analytics.edge_tracker as edge_mod
    import monika.application.analysis.memory.chronicle_writer as cw_mod
    import monika.application.analysis.memory.memory_lifecycle_gc as gc_mod
    import monika.application.analytics.paper_tracker as pt_mod
    import monika.application.analytics.trade_autopsy as ta_mod
    import monika.application.analysis.event_broadcaster as eb_mod
    import monika.application.analysis.memory.lesson_consolidator as lc_mod
    import monika.application.analysis.recursive_harness.service as rhs_mod
    import monika.application.benchmark.prompt_evolution as pe_mod
    import monika.application.calibration.confidence_calibrator as cc_mod
    import monika.application.graph.reactive_graph as rg_mod
    import monika.application.plugins.engine.hooks as hooks_mod
    import monika.core.telemetry.report_writer as rw_mod

    monkeypatch.setattr(
        graph_cycle_scheduler,
        "build_trading_graph",
        lambda db_url="", checkpointer=None: SimpleNamespace(checkpointer=checkpointer, astream=None),
    )

    # Non-win32 init + stop + aclose
    monkeypatch.setattr(sys, "platform", "linux")
    sched_lin = GraphCycleScheduler(settings={"trading": {"asset_universe": ["EURUSD"]}})
    assert sched_lin._checkpointer_ready is False
    closed_calls: list[str] = []

    async def _async_close():
        closed_calls.append("async")

    sched_lin.graph.checkpointer = SimpleNamespace(conn=SimpleNamespace(close=_async_close))
    sched_lin.stop()
    await asyncio.sleep(0)
    await sched_lin.aclose()
    assert "async" in closed_calls

    sched_lin.graph.checkpointer = SimpleNamespace(conn=SimpleNamespace(close=lambda: closed_calls.append("sync")))
    await sched_lin.aclose()
    assert "sync" in closed_calls

    sched_lin.graph.checkpointer = SimpleNamespace(
        conn=SimpleNamespace(close=lambda: (_ for _ in ()).throw(RuntimeError("aclose err")))
    )
    await sched_lin.aclose()

    sched_lin.graph.checkpointer = None
    sched_lin.stop()
    await sched_lin.aclose()
    sched_lin.graph.checkpointer = SimpleNamespace(conn=None)
    sched_lin.stop()
    await sched_lin.aclose()

    # Win32 init
    monkeypatch.setattr(sys, "platform", "win32")
    sched = GraphCycleScheduler(settings={"trading": {"asset_universe": ["EURUSD", "GBPUSD"]}})
    assert sched._checkpointer_ready is True

    # ensure_checkpointer_setup branches
    monkeypatch.setattr(asyncio, "sleep", lambda _s: _noop_coro())
    await sched._ensure_checkpointer_setup()  # already ready -> early return
    sched._checkpointer_ready = False
    sched.graph.checkpointer = SimpleNamespace(_needs_setup=False)
    await sched._ensure_checkpointer_setup()
    assert sched._checkpointer_ready is True

    # Attempt 1 succeeds without conn attribute
    sched._checkpointer_ready = False
    sched.graph.checkpointer = SimpleNamespace(_needs_setup=True, setup=lambda: _noop_coro())
    await sched._ensure_checkpointer_setup()
    assert sched._checkpointer_ready is True

    # Attempt 1 succeeds with conn.open
    opened = []
    cp_ok = SimpleNamespace(
        _needs_setup=True,
        conn=SimpleNamespace(open=lambda: _append_coro(opened, "open"), close=lambda: _noop_coro()),
        setup=lambda: _noop_coro(),
    )
    sched._checkpointer_ready = False
    sched.graph.checkpointer = cp_ok
    await sched._ensure_checkpointer_setup()
    assert opened == ["open"] and cp_ok._needs_setup is False

    # 3x TimeoutError -> fallback SqliteCheckpointSaver -> send_warning error
    cp_to = SimpleNamespace(
        _needs_setup=True,
        conn=SimpleNamespace(
            open=lambda: _err_coro(asyncio.TimeoutError()), close=lambda: _err_coro(RuntimeError("c"))
        ),
        setup=lambda: _noop_coro(),
    )
    sched._checkpointer_ready = False
    sched.graph.checkpointer = cp_to
    core_ports.notif.warn_error = RuntimeError("warn err")
    await _graph_cycle_helpers.ensure_checkpointer_setup(sched)
    assert sched._checkpointer_ready is True

    # 3x TimeoutError without conn attr + clear checkpointer on 3rd attempt
    to_tries = 0

    async def _to_clear_cp():
        nonlocal to_tries
        to_tries += 1
        if to_tries == 3:
            sched.graph.checkpointer = None
        raise asyncio.TimeoutError()

    sched._checkpointer_ready = False
    sched.graph.checkpointer = SimpleNamespace(_needs_setup=True, setup=_to_clear_cp)
    await _graph_cycle_helpers.ensure_checkpointer_setup(sched)

    # 3x TimeoutError with conn=None
    sched._checkpointer_ready = False
    sched.graph.checkpointer = SimpleNamespace(
        _needs_setup=True, conn=None, setup=lambda: _err_coro(asyncio.TimeoutError())
    )
    await _graph_cycle_helpers.ensure_checkpointer_setup(sched)

    # 3x Exception without conn attr / clear checkpointer + SqliteCheckpointSaver fails -> MemorySaver fallback
    ex_tries = 0

    async def _ex_clear_cp():
        nonlocal ex_tries
        ex_tries += 1
        if ex_tries == 3:
            sched.graph.checkpointer = None
        raise RuntimeError("ex setup")

    sched._checkpointer_ready = False
    sched.graph.checkpointer = SimpleNamespace(_needs_setup=True, conn=None, setup=_ex_clear_cp)
    core_ports.notif.warn_error = None
    await _graph_cycle_helpers.ensure_checkpointer_setup(sched)

    sched._checkpointer_ready = False
    sched.graph.checkpointer = SimpleNamespace(
        _needs_setup=True, conn=None, setup=lambda: _err_coro(RuntimeError("no conn ex"))
    )
    await _graph_cycle_helpers.ensure_checkpointer_setup(sched)

    cp_ex = SimpleNamespace(
        _needs_setup=True,
        conn=SimpleNamespace(
            open=lambda: _err_coro(RuntimeError("pg down")), close=lambda: _err_coro(RuntimeError("c"))
        ),
        setup=lambda: _noop_coro(),
    )
    sched._checkpointer_ready = False
    sched.graph.checkpointer = cp_ex
    core_ports.llm_rt.checkpoint_error = RuntimeError("sqlite fail")
    await _graph_cycle_helpers.ensure_checkpointer_setup(sched)
    assert type(sched.graph.checkpointer).__name__ in ("MemorySaver", "InMemorySaver")

    sched._checkpointer_ready = False
    sched.graph.checkpointer = cp_ex
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "langgraph.checkpoint.memory", None)
        await _graph_cycle_helpers.ensure_checkpointer_setup(sched)
    core_ports.llm_rt.checkpoint_error = None

    # update_adaptive_thresholds_realtime (2 batches so limit=30 sees all S0 trades)
    old_naive = (datetime.now(timezone.utc) - timedelta(hours=60)).replace(tzinfo=None).isoformat()
    old_aware = (datetime.now(timezone.utc) - timedelta(hours=60)).isoformat()
    fresh_aware = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    core_ports.store.configs["adaptive_threshold_EURUSD"] = SimpleNamespace(
        key="adaptive_threshold_EURUSD", value=json.dumps({"adjustment": 2, "set_at": old_naive})
    )
    core_ports.store.configs["adaptive_threshold_GBPUSD"] = SimpleNamespace(
        key="adaptive_threshold_GBPUSD", value=json.dumps({"adjustment": 0, "set_at": old_aware})
    )
    core_ports.store.configs["adaptive_threshold_USDJPY"] = SimpleNamespace(
        key="adaptive_threshold_USDJPY", value=json.dumps({"adjustment": 1, "set_at": fresh_aware})
    )
    core_ports.store.configs["adaptive_threshold_NOSET"] = SimpleNamespace(
        key="adaptive_threshold_NOSET", value=json.dumps({"adjustment": 1})
    )
    core_ports.store.configs["adaptive_threshold_BAD"] = SimpleNamespace(key="adaptive_threshold_BAD", value="{bad")
    core_ports.store.closed_paper_trades = (
        [SimpleNamespace(symbol="S4", exit_reason="sl_hit")] * 4
        + [SimpleNamespace(symbol="S3", exit_reason="sl_hit")] * 8
        + [SimpleNamespace(symbol="S2", exit_reason="sl_hit")] * 4
        + [SimpleNamespace(symbol="S2", exit_reason="tp_hit")] * 2
        + [SimpleNamespace(symbol="S1", exit_reason="sl_hit")] * 3
        + [SimpleNamespace(symbol="S1", exit_reason="tp_hit")] * 2
    )
    await sched._update_adaptive_thresholds_realtime(core_ports.store.tx, [])
    core_ports.store.closed_paper_trades = (
        [SimpleNamespace(symbol="S0", exit_reason="tp_hit")] * 6
        + [SimpleNamespace(symbol="S0", exit_reason="sl_hit")] * 4
        + [SimpleNamespace(symbol="SM", exit_reason="tp_hit")] * 3
        + [SimpleNamespace(symbol="SM", exit_reason="sl_hit")] * 3
    )
    await sched._update_adaptive_thresholds_realtime(core_ports.store.tx, [])
    assert json.loads(core_ports.store.configs["adaptive_threshold_S3"].value)["adjustment"] == 3
    assert json.loads(core_ports.store.configs["adaptive_threshold_S0"].value)["adjustment"] == 0
    core_ports.store.closed_paper_error = RuntimeError("rt err")
    await sched._update_adaptive_thresholds_realtime(core_ports.store.tx, [])
    core_ports.store.closed_paper_error = None

    # Session trigger branches
    sched.settings = {"trading": {"schedule": {"session_trigger_enabled": False}, "asset_universe": ["EURUSD"]}}
    assert await sched._should_run_session_trigger() == (False, "session_trigger_disabled_by_config")

    sched.settings["trading"]["schedule"]["session_trigger_enabled"] = True

    class _SunDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 23, 10, 0, tzinfo=tz or timezone.utc)

    monkeypatch.setattr(graph_cycle_scheduler, "datetime", _SunDt)
    assert await sched._should_run_session_trigger() == (False, "weekend")

    # Weekday 2026-08-19 (Wednesday), 00:05 UTC -> 09:05 Tokyo (asian_open)
    class _TokyoDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 19, 0, 5, tzinfo=tz or timezone.utc)

    monkeypatch.setattr(graph_cycle_scheduler, "datetime", _TokyoDt)
    # no brief
    assert await sched._should_run_session_trigger() == (False, "no_brief_available")
    # brief too old
    core_ports.store.brief = SimpleNamespace(generated_at=datetime(2026, 8, 18, 0, 0))
    ok_old, reason_old = await sched._should_run_session_trigger()
    assert not ok_old and reason_old.startswith("brief_too_old_")
    # valid brief -> run_session_trigger -> executed
    core_ports.store.brief = SimpleNamespace(generated_at=datetime(2026, 8, 18, 22, 0, tzinfo=timezone.utc))
    assert await sched._should_run_session_trigger() == (True, "asian_open")

    # all symbols leased during run_session_trigger
    fake_lease = SimpleNamespace(
        acquire_lease=lambda *_a, **_k: _const_coro(False),
        release_lease=lambda *_a, **_k: _noop_coro(),
    )
    monkeypatch.setattr(lease_mod.SymbolTurnLeaseManager, "get_instance", classmethod(lambda cls: fake_lease))
    assert await sched.run_session_trigger() == {"status": "skipped", "reason": "all_symbols_leased"}

    # lease acquired -> no actionable trade (hold) -> covers 328->352
    fake_lease_ok = SimpleNamespace(
        acquire_lease=lambda *_a, **_k: _const_coro(True),
        release_lease=lambda *_a, **_k: _noop_coro(),
    )
    monkeypatch.setattr(lease_mod.SymbolTurnLeaseManager, "get_instance", classmethod(lambda cls: fake_lease_ok))
    sched._per_asset = SimpleNamespace(run_all=lambda **_k: _const_coro({"EURUSD": {"decision": "hold"}}))
    res_hold = await sched.run_session_trigger()
    assert res_hold["status"] == "executed" and res_hold["actionable"] == 0

    # lease acquired -> actionable trade -> reactive graph raises (non-fatal)
    core_ports.store.configs.clear()
    sched._per_asset = SimpleNamespace(
        run_all=lambda **_k: _const_coro({"EURUSD": {"decision": "buy", "analysis_id": 9}})
    )
    monkeypatch.setattr(
        rg_mod, "get_reactive_graph", lambda: SimpleNamespace(ainvoke=lambda *_a, **_k: _err_coro(RuntimeError("rg")))
    )
    res_trig = await sched.run_session_trigger()
    assert res_trig["status"] == "executed" and res_trig["actionable"] == 1
    assert await sched._should_run_session_trigger() == (False, "asian_open_already_triggered_today")

    # per_asset raises in run_session_trigger
    core_ports.store.configs.clear()
    sched._per_asset = SimpleNamespace(run_all=lambda **_k: _err_coro(RuntimeError("pa fail")))
    res_trig_err = await sched.run_session_trigger()
    assert res_trig_err["status"] == "error"

    # not_session_open + run_session_trigger early skip return
    class _OffHourDt(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 19, 18, 0, tzinfo=tz or timezone.utc)

    monkeypatch.setattr(graph_cycle_scheduler, "datetime", _OffHourDt)
    assert await sched._should_run_session_trigger() == (False, "not_session_open")
    assert await sched.run_session_trigger() == {"status": "skipped", "reason": "not_session_open"}
    monkeypatch.setattr(graph_cycle_scheduler, "datetime", datetime)

    # run_once branches: quant_profile skip, lock skip, pre_cycle skip, all_symbols_leased, full stream + housekeeping
    sched.settings = {"trading": {"decision_mode": "quant_profile", "asset_universe": ["EURUSD"]}}
    assert (await sched.run_once(forced=False))["reason"] == "decision_mode_quant_profile"

    sched.settings = {"trading": {"decision_mode": "ai_only", "asset_universe": ["EURUSD"], "auto_execute": False}}
    rec_ev = asyncio.Event()
    sched_wait = GraphCycleScheduler(settings=sched.settings, recovery_event=rec_ev)

    async def _timeout_wait_for(coro, timeout):
        coro.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(asyncio, "wait_for", _timeout_wait_for)
    monkeypatch.setattr(
        sched_wait, "_pre_cycle_setup", lambda forced=False: _const_coro({"should_skip": True, "skip_reason": "closed"})
    )
    assert (await sched_wait.run_once(forced=False))["reason"] == "closed"

    # cycle_lock locked
    async with sched._cycle_lock:
        assert (await sched.run_once(forced=True))["reason"] == "cycle_already_running"

    # Full run_once covering error branches, astream merge types, housekeeping, and lease release failure
    sched._last_pattern_check = datetime.now(timezone.utc) - timedelta(hours=20)
    monkeypatch.setattr(
        sched,
        "_pre_cycle_setup",
        lambda forced=False: _const_coro(
            {"should_skip": False, "weekend_symbols_override": None, "effective_auto_execute": True}
        ),
    )
    monkeypatch.setattr(sched, "_handle_weekend_positions", lambda: _const_coro({}))
    monkeypatch.setattr(sched, "_update_analysis_ground_truth", lambda: _err_coro(RuntimeError("gt")))
    monkeypatch.setattr(
        edge_mod,
        "compute_edge_status",
        lambda _s: _const_coro(
            {
                "status": "no_edge",
                "total_trades": 60,
                "win_rate": 25,
                "breakeven_win_rate_pct": 50,
                "ci_lower": 15,
                "ci_upper": 35,
                "action": "Stop",
            }
        ),
    )
    core_ports.notif.crit_error = RuntimeError("crit err")
    monkeypatch.setattr(
        ta_mod,
        "summarize_recent_patterns",
        lambda *_a, **_k: _const_coro({"has_critical_patterns": True, "summary": "Bad"}),
    )
    monkeypatch.setattr(eb_mod, "emit_analysis_event", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("eb")))
    core_ports.store.emit_error = RuntimeError("emit err")
    core_ports.store.configs["prior_cycle_state"] = "{bad"

    async def _stream_events(_state, config=None):
        yield "non_dict_event"
        yield {"node_skip": "non_dict_output"}
        yield {
            "n1": {
                "summary": {"fundamental": {"input_tokens": 10, "output_tokens": 5}},
                "errors": ["e1"],
                "stale_assets": ["EURUSD"],
                "should_pause": True,
                "approved_trades": [
                    {"symbol": "EURUSD", "direction": "buy"},
                    ("GBPUSD", {"direction": "sell"}),
                    ("XAUUSD", SimpleNamespace(direction="buy")),
                ],
                "asset_analyses": {
                    "A": {"decision": "wait", "rationale": "SSVP block"},
                    "B": {"decision": "wait", "rationale": "SSVP block"},
                    "C": {"decision": "wait", "rationale": "SSVP block"},
                },
            }
        }
        raise RuntimeError("stream boom")

    sched.graph = SimpleNamespace(checkpointer=None, astream=_stream_events)
    monkeypatch.setattr(
        lease_mod.SymbolTurnLeaseManager,
        "get_instance",
        classmethod(
            lambda cls: SimpleNamespace(
                acquire_lease=lambda *_a, **_k: _const_coro(True),
                release_lease=lambda *_a, **_k: _err_coro(RuntimeError("rel err")),
            )
        ),
    )
    monkeypatch.setattr(
        cc_mod,
        "compute_confidence_calibration",
        lambda _s: _const_coro({"confidence_is_calibrated": False, "total_analyzed": 35, "recommendation": "Fix"}),
    )
    monkeypatch.setattr(
        cw_mod,
        "ChronicleWriter",
        lambda _s: SimpleNamespace(
            maintain_chronicle_lifecycle=lambda _sess: _const_coro({"status": "success", "stats": {}})
        ),
    )
    monkeypatch.setattr(
        gc_mod,
        "DatabaseMemoryGCAdapter",
        lambda: SimpleNamespace(
            run_database_gc=lambda _sess: _const_coro(
                SimpleNamespace(
                    run_at="now",
                    total_scanned=1,
                    active_retained=1,
                    dormant_flagged=0,
                    archived_evicted=0,
                    tokens_recovered_est=0,
                )
            )
        ),
    )
    monkeypatch.setattr(
        rw_mod, "ReportWriter", lambda: SimpleNamespace(write_cycle_report_async=lambda *_a: _noop_coro())
    )
    monkeypatch.setattr(hooks_mod, "get_plugin_manager", lambda: SimpleNamespace(emit=lambda *_a, **_k: _noop_coro()))
    core_ports.store.drift_keys = ["context_drift_EURUSD_20260819"]
    core_ports.store.user_intel_cleanup = (
        [SimpleNamespace(is_active=True, consumed_at=None, consumed_by_cycle_id=None)],
        [SimpleNamespace(is_active=True)],
    )
    import monika.core.primitives.clock as _clock_mod

    with _clock_mod.simulated_clock(datetime(2026, 6, 3, 14, 0, tzinfo=timezone.utc)):
        summary_res = await sched.run_once(forced=False)
    assert "elapsed_total_s" in summary_res

    # Additional _graph_cycle_maintenance branch sweep
    core_ports.store.emit_error = None
    core_ports.store.log_cost_error = RuntimeError("cost err")
    core_ports.store.cleanup_error = RuntimeError("clean err")
    core_ports.store.rolling_cost = {"projected_monthly": "bad"}
    sched.settings = {"trading": {"asset_universe": ["EURUSD"]}, "cost_tracking": {"monthly_budget_usd": 10}}
    await _graph_cycle_maintenance.run_post_cycle_housekeeping(
        sched,
        {
            "summary": {
                "api_cost_usd": None,
                "per_asset": {
                    "S1": {"decision": "buy"},
                    "S2": {"decision": "skip", "skipped_by_cooldown": True},
                    "S3": {"decision": "skip", "skipped_by_prescreen": True},
                    "S4": {"decision": "skip", "skipped_by_data_quality": True},
                    "S5": {"decision": "skip", "skipped_by_weekend_guard": True},
                    "S6": {"decision": "skip", "skipped_by_brief_staleness": True},
                    "S7": {"decision": "skip", "skipped_no_brief": True},
                    "S8": {"decision": "skip"},
                    "S9": {"decision": "error", "error": "boom"},
                    "S10": "not_dict",
                },
            },
            "approved_trades": [],
            "errors": [],
        },
        {},
        datetime.now(timezone.utc),
        1.2,
        "cid",
        {"consecutive_wait_count": 5},
    )
    assert any(k == "prior_cycle_state" for k in core_ports.store.configs)

    # check_system_health_trend >=5 cycles high skip rate + warning err
    monkeypatch.setattr(
        pt_mod,
        "PaperTracker",
        lambda _s: SimpleNamespace(check_and_alert_winrate=lambda *_a, **_k: _err_coro(RuntimeError("wr"))),
    )
    core_ports.store.cycle_performances = [SimpleNamespace(assets_analyzed=1, assets_skipped=9)] * 5
    core_ports.notif.warn_error = RuntimeError("w")
    await sched._check_system_health_trend(core_ports.store.tx)

    # run_weekend_harness_recursion & run_prompt_evolution_cycle
    sched.settings = {"trading": {"asset_universe": ["EURUSD", "GBPUSD"]}}
    monkeypatch.setattr(
        rhs_mod,
        "get_harness_service",
        lambda settings=None: SimpleNamespace(
            run_recursion_cycle_async=lambda domain, **_k: (
                _err_coro(RuntimeError("h fail"))
                if "GBPUSD" in domain
                else _const_coro(
                    SimpleNamespace(
                        run_id="r1",
                        selection=SimpleNamespace(chosen_candidate_id="c1", composite_score=9.0),
                        composition=SimpleNamespace(was_modified=True),
                    )
                )
            )
        ),
    )
    wh_res = await sched.run_weekend_harness_recursion()
    assert "EURUSD" in wh_res and "GBPUSD" not in wh_res

    class _FakeGepa:
        def __init__(self, _s) -> None:
            self.evolver = SimpleNamespace(verify_invariant_compliance=lambda p, role_category="": ("bad" not in p, []))
            self.return_none = False

        async def evaluate_and_evolve(self, session=None, force=False, evaluator_fn=None):
            assert evaluator_fn("bad prompt", []) == 0.0
            assert evaluator_fn("good prompt", []) > 0
            assert evaluator_fn("good prompt", ["skip"]) > 0
            score = evaluator_fn("good prompt", [{"pnl_pct": 1.0}, "skip"])
            assert score > 0
            if self.return_none:
                return None
            self.return_none = True
            return {"generation": 2, "tokens": 100, "score": score}

    gepa_inst = _FakeGepa(sched.settings)
    monkeypatch.setattr(pe_mod, "GEPAEvolutionRunner", lambda _s: gepa_inst)
    ev_res = await sched.run_prompt_evolution_cycle(force=True)
    assert ev_res and ev_res["generation"] == 2
    assert await sched.run_prompt_evolution_cycle(force=False) is None

    # Second GraphCycleScheduler run_once sweep for remaining graph_cycle_scheduler + _graph_cycle_maintenance branches
    core_ports.store.emit_error = None
    core_ports.store.log_cost_error = None
    core_ports.store.cleanup_error = None
    core_ports.store.open_tx_error = None
    core_ports.store.configs["prior_cycle_state"] = json.dumps({"consecutive_wait_count": 2})
    core_ports.store.configs["lesson_consolidation_last_run"] = SimpleNamespace(
        key="lesson_consolidation_last_run",
        value=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
    )

    sched_b = GraphCycleScheduler(
        settings={"trading": {"decision_mode": "ai_only", "asset_universe": ["EURUSD", "BTCUSD"], "auto_execute": True}}
    )
    rec_ev_ok = asyncio.Event()
    sched_b._recovery_complete_event = rec_ev_ok

    async def _ok_wait_for(coro, timeout):
        rec_ev_ok.set()
        return await coro

    monkeypatch.setattr(asyncio, "wait_for", _ok_wait_for)
    monkeypatch.setattr(
        sched_b,
        "_pre_cycle_setup",
        lambda forced=False: _const_coro(
            {"should_skip": False, "weekend_symbols_override": None, "effective_auto_execute": True}
        ),
    )
    monkeypatch.setattr(
        edge_mod,
        "compute_edge_status",
        lambda _s: _const_coro({"status": "positive_edge", "total_trades": 60}),
    )
    monkeypatch.setattr(
        ta_mod, "summarize_recent_patterns", lambda *_a, **_k: _const_coro({"has_critical_patterns": False})
    )
    monkeypatch.setattr(eb_mod, "emit_analysis_event", lambda *_a, **_k: None)

    import monika.core.primitives.clock as clock_mod
    import monika.application.validation.data_validator as dv_mod

    monkeypatch.setattr(clock_mod, "now", lambda: datetime(2026, 8, 22, 12, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(dv_mod, "is_forex_market_closed", lambda _dt: True)
    monkeypatch.setattr(dv_mod, "is_crypto_symbol", lambda s: s == "BTCUSD")

    lease_calls = iter([False])
    monkeypatch.setattr(
        lease_mod.SymbolTurnLeaseManager,
        "get_instance",
        classmethod(
            lambda cls: SimpleNamespace(
                acquire_lease=lambda sym, **_k: _const_coro(next(lease_calls, False)),
                release_lease=lambda *_a, **_k: _noop_coro(),
            )
        ),
    )
    res_all_leased = await sched_b.run_once(forced=False)
    assert res_all_leased == {"status": "skipped", "reason": "all_symbols_leased"}

    # Fresh cycle without _last_pattern_check -> forced=True, edge error, summarize error, prior_cycle empty, partial lease, clean stream & non-dict asset_analyses
    sched_c = GraphCycleScheduler(
        settings={"trading": {"decision_mode": "ai_only", "asset_universe": ["EURUSD", "BTCUSD"], "auto_execute": True}}
    )
    sched_c._last_pattern_check = datetime.now(timezone.utc) - timedelta(hours=20)
    core_ports.store.configs.pop("prior_cycle_state", None)
    core_ports.store.drift_keys = []
    core_ports.store.user_intel_cleanup = ([], [])
    monkeypatch.setattr(
        sched_c,
        "_pre_cycle_setup",
        lambda forced=False: _const_coro(
            {"should_skip": False, "weekend_symbols_override": None, "effective_auto_execute": True}
        ),
    )
    monkeypatch.setattr(edge_mod, "compute_edge_status", lambda _s: _err_coro(RuntimeError("edge e")))
    monkeypatch.setattr(ta_mod, "summarize_recent_patterns", lambda *_a, **_k: _err_coro(RuntimeError("pat e")))
    monkeypatch.setattr(
        lease_mod.SymbolTurnLeaseManager,
        "get_instance",
        classmethod(
            lambda cls: SimpleNamespace(
                acquire_lease=lambda sym, **_k: _const_coro(sym == "EURUSD"),
                release_lease=lambda *_a, **_k: _noop_coro(),
            )
        ),
    )

    async def _stream_ok(_state, config=None):
        yield {
            "n1": {
                "summary": {"api_cost_usd": 0.25, "per_asset": {"EURUSD": {"decision": "custom"}}},
                "approved_trades": ["raw_item", ("GBPUSD", SimpleNamespace(no_dir=1))],
                "asset_analyses": {"EURUSD": "not_dict_triggers_433"},
            }
        }

    sched_c.graph = SimpleNamespace(checkpointer=None, astream=_stream_ok)
    monkeypatch.setattr(
        cc_mod,
        "compute_confidence_calibration",
        lambda _s: _const_coro({"confidence_is_calibrated": True, "total_analyzed": 40}),
    )
    monkeypatch.setattr(
        cw_mod,
        "ChronicleWriter",
        lambda _s: SimpleNamespace(maintain_chronicle_lifecycle=lambda _sess: _const_coro({"status": "skipped"})),
    )
    monkeypatch.setattr(core_ports.store, "run_post_cleanup_maintenance", lambda: _err_coro(RuntimeError("maint fail")))
    monkeypatch.setattr(sched_c, "run_memory_lifecycle_gc", lambda: _err_coro(RuntimeError("gc fail")))
    monkeypatch.setattr(sched_c, "cleanup_user_market_intel", lambda _c: _err_coro(RuntimeError("umi fail")))
    monkeypatch.setattr(
        rw_mod,
        "ReportWriter",
        lambda: SimpleNamespace(write_cycle_report_async=lambda *_a: _err_coro(RuntimeError("rw fail"))),
    )
    monkeypatch.setattr(
        hooks_mod,
        "get_plugin_manager",
        lambda: SimpleNamespace(emit=lambda *_a, **_k: _err_coro(RuntimeError("hook fail"))),
    )
    core_ports.store.rolling_cost = {"projected_monthly": 1.0}
    res_c = await sched_c.run_once(forced=True)
    assert "elapsed_total_s" in res_c

    # Cover remaining _graph_cycle_maintenance error/decay/health branches
    core_ports.store.rolling_cost = {"projected_monthly": 99999.0}
    monkeypatch.setattr(cc_mod, "compute_confidence_calibration", lambda _s: _err_coro(RuntimeError("cal err")))
    monkeypatch.setattr(
        cw_mod,
        "ChronicleWriter",
        lambda _s: SimpleNamespace(maintain_chronicle_lifecycle=lambda _sess: _err_coro(RuntimeError("chron err"))),
    )
    monkeypatch.setattr(
        core_ports.store, "list_system_config_keys_like", lambda **_k: _err_coro(RuntimeError("drift err"))
    )
    monkeypatch.setattr(core_ports.store, "has_recent_actionable_analysis", lambda **_k: _const_coro(True))
    orig_upsert = core_ports.store.upsert_system_config
    monkeypatch.setattr(
        core_ports.store,
        "upsert_system_config",
        lambda **kw: _err_coro(RuntimeError("up fail")) if kw.get("key") == "prior_cycle_state" else orig_upsert(**kw),
    )
    core_ports.store.configs["lesson_consolidation_last_run"] = SimpleNamespace(
        key="lesson_consolidation_last_run",
        value=(datetime.now(timezone.utc) - timedelta(days=10)).replace(tzinfo=None).isoformat(),
    )
    monkeypatch.setattr(lc_mod, "consolidate_lessons_to_playbook", lambda *_a: _const_coro("new playbook"))
    monkeypatch.setattr(lc_mod, "auto_promote_high_confidence_rules", lambda *_a: _const_coro([1]))
    await _graph_cycle_maintenance.run_post_cycle_housekeeping(
        sched_c,
        {
            "summary": {"api_cost_usd": 0.1, "per_asset": {"EURUSD": {"decision": "wait"}}},
            "approved_trades": [],
            "errors": [],
        },
        {},
        datetime.now(timezone.utc),
        0.5,
        "c2",
        {},
    )
    # _persist_cross_cycle_state: consecutive_wait >= 5 & not has_analysis_errors + has_recent raises + no-commit lesson branch
    monkeypatch.setattr(core_ports.store, "upsert_system_config", orig_upsert)
    monkeypatch.setattr(
        core_ports.store, "has_recent_actionable_analysis", lambda **_k: _err_coro(RuntimeError("recent err"))
    )
    await _graph_cycle_maintenance._persist_cross_cycle_state(
        sched_c, {"summary": {"per_asset": {"EURUSD": {"decision": "wait"}}}}, {"consecutive_wait_count": 4}
    )
    monkeypatch.setattr(
        core_ports.store, "add_cycle_performance", lambda **_k: (_ for _ in ()).throw(RuntimeError("perf err"))
    )
    await _graph_cycle_maintenance._record_cycle_performance(
        sched_c, {"summary": {"per_asset": {}}}, {}, datetime.now(timezone.utc), 0.1, "c3"
    )

    # _run_lesson_consolidation_if_due: no prior cfg + empty result + exception
    core_ports.store.configs.pop("lesson_consolidation_last_run", None)
    monkeypatch.setattr(lc_mod, "consolidate_lessons_to_playbook", lambda *_a: _const_coro(""))
    monkeypatch.setattr(lc_mod, "auto_promote_high_confidence_rules", lambda *_a: _const_coro([]))
    await _graph_cycle_maintenance._run_lesson_consolidation_if_due(sched_c)
    monkeypatch.setattr(lc_mod, "consolidate_lessons_to_playbook", lambda *_a: _const_coro("pb"))
    await _graph_cycle_maintenance._run_lesson_consolidation_if_due(sched_c)
    monkeypatch.setattr(lc_mod, "consolidate_lessons_to_playbook", lambda *_a: _err_coro(RuntimeError("lc err")))
    await _graph_cycle_maintenance._run_lesson_consolidation_if_due(sched_c)

    # check_system_health_trend: < 30% skip with 0-total item + all-0-total list
    core_ports.store.cycle_performances = [
        SimpleNamespace(assets_analyzed=0, assets_skipped=0),
        SimpleNamespace(assets_analyzed=8, assets_skipped=2),
        SimpleNamespace(assets_analyzed=8, assets_skipped=2),
        SimpleNamespace(assets_analyzed=8, assets_skipped=2),
        SimpleNamespace(assets_analyzed=8, assets_skipped=2),
    ]
    await _graph_cycle_maintenance.check_system_health_trend(sched_c, core_ports.store.tx)
    core_ports.store.cycle_performances = [SimpleNamespace(assets_analyzed=0, assets_skipped=0)] * 5
    await _graph_cycle_maintenance.check_system_health_trend(sched_c, core_ports.store.tx)

    # Asset analyses non-empty (< 3 SSVP) + should_pause=False + SSVP=1
    sched_d = GraphCycleScheduler(
        settings={"trading": {"decision_mode": "ai_only", "asset_universe": ["EURUSD"], "auto_execute": False}}
    )
    monkeypatch.setattr(
        sched_d,
        "_pre_cycle_setup",
        lambda forced=False: _const_coro(
            {"should_skip": False, "weekend_symbols_override": None, "effective_auto_execute": False}
        ),
    )
    monkeypatch.setattr(clock_mod, "now", lambda: datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(dv_mod, "is_forex_market_closed", lambda _dt: False)
    monkeypatch.setattr(
        lease_mod.SymbolTurnLeaseManager,
        "get_instance",
        classmethod(
            lambda cls: SimpleNamespace(
                acquire_lease=lambda *_a, **_k: _const_coro(True), release_lease=lambda *_a, **_k: _noop_coro()
            )
        ),
    )

    async def _stream_few_ssvp(_state, config=None):
        yield {"n1": {"asset_analyses": {"EURUSD": {"decision": "wait", "rationale": "SSVP"}}, "should_pause": False}}

    sched_d.graph = SimpleNamespace(checkpointer=None, astream=_stream_few_ssvp)
    res_d = await sched_d.run_once(forced=False)
    assert "elapsed_total_s" in res_d

    sched_d._last_pattern_check = datetime.now(timezone.utc) - timedelta(hours=20)
    monkeypatch.setattr(
        ta_mod, "summarize_recent_patterns", lambda *_a, **_k: _const_coro({"has_critical_patterns": False})
    )

    async def _stream_empty_aa(_state, config=None):
        yield {"n1": {"asset_analyses": {}, "should_pause": False}}

    sched_d.graph = SimpleNamespace(checkpointer=None, astream=_stream_empty_aa)
    await sched_d.run_once(forced=False)

    # run_session_trigger_loop completes full range(60) once (`144->143`)
    sleep_ticks = 0

    async def _fast_loop_sleep(_sec: float) -> None:
        nonlocal sleep_ticks
        sleep_ticks += 1
        if sleep_ticks > 60:
            sched_d._session_trigger_running = False

    monkeypatch.setattr(asyncio, "sleep", _fast_loop_sleep)
    await sched_d.run_session_trigger_loop()
    assert sleep_ticks == 61

    # stop() with loop.is_running() == False and checkpointer attr raising (`99->exit, 103-104`)
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: SimpleNamespace(is_running=lambda: False))
    sched_d.graph = SimpleNamespace(checkpointer=SimpleNamespace(conn=SimpleNamespace(close=lambda: None)))
    sched_d.stop()

    class _BadGraph:
        @property
        def checkpointer(self):
            raise RuntimeError("bad cp")

    sched_d.graph = _BadGraph()
    sched_d.stop()


def test_graph_cycle_scheduler_sync_stop_no_event_loop(monkeypatch):
    monkeypatch.setattr(
        graph_cycle_scheduler,
        "build_trading_graph",
        lambda db_url="", checkpointer=None: SimpleNamespace(checkpointer=checkpointer, astream=None),
    )
    monkeypatch.setattr(sys, "platform", "linux")
    sched = GraphCycleScheduler(settings={"trading": {"asset_universe": ["EURUSD"]}})
    sched.graph.checkpointer = SimpleNamespace(conn=SimpleNamespace(close=lambda: None))
    sched.stop()
    assert sched._running is False


async def _noop_coro() -> None:
    return None


async def _const_coro(val: Any) -> Any:
    return val


async def _err_coro(exc: Exception) -> Any:
    raise exc


async def _append_coro(lst: list[Any], val: Any) -> None:
    lst.append(val)
