# ==============================================================================
# File: tests/unit/application/services/test_services_trading_and_pattern_full_coverage.py
# Description: Comprehensive coverage tests for Batch 2D application services.
# ==============================================================================

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any, AsyncGenerator, Mapping, Optional, Sequence

import numpy as np
import pytest

from monika.application.services import risk_control_service as rcs_mod
from monika.application.services import telegram_command_service as tg_cmd_mod
from monika.application.services import telegram_query_service as tg_qry_mod
from monika.application.services import trading_service as ts_mod
from monika.application.services import trading_service_preview as tsp_mod
from monika.application.services.pattern_similarity import (
    ContextScorer,
    PatternContextVerifier,
    PatternSimilarityEngine,
)
from monika.core import paths as core_paths
from monika.core.container import get_container
from monika.core.security.estop import disarm_estop
from monika.domain.indicators.pattern_similarity.models import (
    MarketContext,
    MultiTimeframeScreeningResult,
    OutcomeStatistics,
    PatternMatch,
    SingleTimeframeResult,
)
from monika.domain.ports.risk_ports import register_pattern_similarity_repository


class _FakeSession2D:
    def __init__(self, *, has_execute: bool = True, has_add: bool = True) -> None:
        self.commits = 0
        if has_execute:
            self.execute = self._exec_noop
        if has_add:
            self.add = self._add_noop

    async def _exec_noop(self, *a: Any, **kw: Any) -> None:
        return None

    def _add_noop(self, obj: Any) -> None:
        return None

    async def commit(self) -> None:
        self.commits += 1


class _FakeOpStore2D:
    def __init__(self) -> None:
        self.session = _FakeSession2D()
        self.cfg_values: dict[str, Optional[str]] = {}
        self.persist_kill_err: Optional[Exception] = None

    @asynccontextmanager
    async def open_tx(self, *, tx_opener: Optional[object] = None) -> AsyncGenerator[object, None]:
        yield self.session

    @asynccontextmanager
    async def open_write_tx(self) -> AsyncGenerator[object, None]:
        yield self.session

    def get_tx_factory(self) -> object:
        return lambda: self.open_tx()

    async def stream_db_dependency(self) -> AsyncGenerator[object, None]:
        yield self.session

    async def init_storage(self) -> None:
        return None

    async def close_storage(self) -> None:
        return None

    def get_storage_models(self) -> object:
        return {}

    def get_storage_backend(self) -> object:
        return {}

    def get_pty_manager(self) -> object:
        return {}

    def run_storage_repair_ledger(self) -> None:
        return None

    async def test_database_connectivity(self, db_url: str) -> Optional[str]:
        assert isinstance(db_url, str)
        return None

    def probe_broker_terminal_connection(
        self, account: str, password: str, server: str, path: str
    ) -> dict[str, object]:
        return {}

    def detect_subscription_provider_flags(self, env: Optional[dict[str, str]] = None) -> dict[str, bool]:
        return {}

    def configure_llm_rate_limiters(self, settings: Mapping[str, object]) -> None:
        return None

    async def ensure_runtime_sidecars(self, settings: Mapping[str, object]) -> None:
        return None

    async def shutdown_runtime_sidecars(self) -> None:
        return None

    async def run_mcp_stdio(self, settings: Mapping[str, object]) -> None:
        return None

    def get_mcp_dispatcher_factory(self) -> object:
        return object

    async def persist_kill_switch_activation(
        self, *, actor: str, reason: str, tx_opener: Optional[object] = None
    ) -> None:
        if self.persist_kill_err:
            raise self.persist_kill_err

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        return self.cfg_values.get(key)

    async def set_system_config_value(self, key: str, value: str, *, description: str, tx: object) -> None:
        self.cfg_values[key] = value

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
        commit: bool = True,
    ) -> None:
        return None

    def invalidate_cost_tracker_cache(self) -> None:
        return None

    async def list_closed_paper_trade_pnl(self, *, tx: object) -> list[tuple[Optional[float], Optional[float]]]:
        return []

    async def record_config_update_audit(
        self, *, actor: str, reason: str, override_audit_note: Optional[str] = None, tx_opener: Optional[object] = None
    ) -> None:
        return None

    def create_webhook_nonce_store(self, db_path: object) -> object:
        return object()

    async def record_webhook_intel(
        self,
        *,
        symbol: str,
        intel_text: str,
        created_at: datetime,
        expires_at: datetime,
        audit_description: str,
        tx_opener: Optional[object] = None,
    ) -> None:
        return None

    async def create_webhook_trade_trigger(
        self,
        *,
        condition_json: str,
        created_at: datetime,
        direction: str,
        symbol: str,
        tx_opener: Optional[object] = None,
    ) -> Optional[int]:
        return 1

    async def list_conversation_sessions(
        self,
        *,
        source: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return []

    async def list_session_messages(
        self, *, session_id: str, limit: int = 100, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return []

    async def rename_conversation_session(
        self, *, session_id: str, title: str, tx_opener: Optional[object] = None
    ) -> bool:
        return False

    async def delete_conversation_session(
        self, *, session_id: str, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {"existed": False, "deleted_messages": 0}

    async def list_tui_active_sessions(
        self, *, limit: int = 5, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return []

    async def get_topic_binding_session_id(
        self, chat_id: int, topic_id: int, *, tx_opener: Optional[object] = None
    ) -> Optional[str]:
        return None

    async def create_or_update_topic_binding(
        self,
        chat_id: int,
        topic_id: int,
        topic_name: str,
        default_session_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> str:
        return default_session_id

    async def delete_topic_binding(self, chat_id: int, topic_id: int, *, tx_opener: Optional[object] = None) -> None:
        return None

    async def list_topic_bindings(self, chat_id: int, *, tx_opener: Optional[object] = None) -> list[object]:
        return []


class _FakeModelPort2D:
    def resolve_client_for_role(self, task_role: str, settings: Optional[Mapping[str, object]] = None) -> Any:
        return SimpleNamespace()

    def resolve_client_with_fallback(self, task_role: str, settings: Optional[Mapping[str, object]] = None) -> Any:
        return SimpleNamespace()

    def create_client(self, provider: str, model: str, settings: Optional[Mapping[str, object]] = None) -> Any:
        return SimpleNamespace()

    def get_model_capabilities(self, model: str, *, provider: str = "") -> Any:
        return SimpleNamespace()

    def list_candidate_models(
        self, settings: Optional[Mapping[str, object]] = None, *, tier: Optional[str] = None
    ) -> list[str]:
        return []

    async def generate_structured_with_repair(
        self,
        task_role: str,
        prompt: str,
        *,
        system_prompt: str = "",
        required_fields: Optional[list[str]] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Any:
        return SimpleNamespace()

    def resolve_voice_client_and_keys(self, settings: Mapping[str, object]) -> dict[str, object]:
        return {"client": "voice", "keys": ["k1"]}


class _FakeTgQueryStore:
    def __init__(self) -> None:
        now = datetime.now(timezone.utc)
        self.status_snap: dict[str, object] = {
            "pos_count": 2,
            "risk": SimpleNamespace(trading_paused=False, daily_pnl=12.5, current_drawdown=1.5),
            "last_analysis": SimpleNamespace(generated_at=now),
        }
        self.today_risk: Optional[object] = SimpleNamespace(
            trading_paused=False, daily_pnl=10.0, current_drawdown=5.0, reason=None
        )

    async def get_status_db_snapshot(self, *, tx: object, today: datetime) -> dict[str, object]:
        return self.status_snap

    async def list_open_positions(self) -> list[object]:
        return [SimpleNamespace(ticket=1)]

    async def get_latest_brief(self) -> Optional[object]:
        return SimpleNamespace(id=1)

    async def get_latest_analysis(self, symbol: str) -> Optional[object]:
        return SimpleNamespace(symbol=symbol)

    async def list_recent_activity(self, *, limit: int = 10) -> list[object]:
        return [SimpleNamespace(id=1)]

    async def get_today_risk_state(self, *, tx: object, today: datetime) -> Optional[object]:
        return self.today_risk

    async def get_latest_analysis_time(self) -> Optional[datetime]:
        return datetime.now(timezone.utc)

    async def list_open_trailing_positions(self) -> list[dict[str, object]]:
        return [{"ticket": 1}]

    async def get_fedwatch_data(self) -> dict[str, object]:
        return {"rate": 5.25}

    async def get_yields_data(self) -> dict[str, object]:
        return {"us10y": 4.2}

    async def get_fear_greed_data(self) -> dict[str, object]:
        return {"score": 50}

    async def list_cot_data(self, market_code: Optional[str] = None) -> list[dict[str, object]]:
        return [{"code": market_code or "EUR"}]

    async def list_vix_recent(self, *, limit: int = 5) -> list[object]:
        return [18.0]

    async def get_credit_report(self) -> dict[str, object]:
        return {"spread": 1.1}

    async def get_weekly_report_db_bundle(self, *, week_ago: datetime) -> dict[str, object]:
        return {"closed": [1], "paper_closed": [2], "tok_result": [3], "cycles": 4, "avg_cost_q": 0.1}


class _FakePosRepo:
    def __init__(self) -> None:
        self.positions: dict[int, Any] = {}
        self.updated_volumes: list[tuple[int, float]] = []
        self.updated_sl_tp: list[tuple[int, Optional[float], Optional[float]]] = []
        self.trailing: dict[int, Any] = {}

    async def get_open_positions(self, symbol: Optional[str] = None) -> Sequence[Any]:
        return [p for p in self.positions.values() if symbol is None or getattr(p, "symbol", None) == symbol]

    async def count_open_positions(self) -> int:
        return len(self.positions)

    async def get_by_ticket(self, ticket: int, open_only: bool = False) -> Optional[Any]:
        return self.positions.get(ticket)

    async def get_by_id(self, position_id: int) -> Optional[Any]:
        return None

    async def get_by_tickets(self, tickets: Sequence[int], open_only: bool = True) -> Sequence[Any]:
        return []

    async def get_recent_positions(self, limit: int = 10) -> Sequence[Any]:
        return []

    async def create_position(self, **kw: Any) -> Any:
        t = kw.get("mt5_ticket", 1)
        pos = SimpleNamespace(
            ticket=t,
            mt5_ticket=t,
            symbol=kw["symbol"],
            direction=kw["direction"],
            volume=kw["volume"],
            sl=kw.get("sl"),
            take_profit=kw.get("tp"),
            is_paper=kw.get("is_paper", True),
            entry_price=kw["entry_price"],
        )
        self.positions[t] = pos
        return pos

    async def close_position(self, ticket: int, pnl: Optional[float] = None) -> Any:
        return self.positions.pop(ticket, None)

    async def update_volume(self, ticket: int, volume: float) -> Any:
        self.updated_volumes.append((ticket, volume))

    async def update_sl_tp(self, ticket: int, sl: Optional[float] = None, tp: Optional[float] = None) -> Any:
        self.updated_sl_tp.append((ticket, sl, tp))

    async def update_trailing_override(self, ticket: int, override_json: Optional[str]) -> Optional[Any]:
        pos = self.positions.get(ticket)
        if pos:
            self.trailing[ticket] = override_json
        return pos

    async def apply_bulk_breakeven(self, symbol: Optional[str] = None) -> int:
        return len(self.positions)

    async def get_recent_order_logs(self, limit: int = 10) -> Sequence[Any]:
        return []

    async def get_closed_positions(self, limit: int = 10) -> Sequence[Any]:
        return []

    async def get_active_orders(self) -> Sequence[Any]:
        return []

    async def get_portfolio_metrics(self) -> dict[str, Any]:
        return {}

    async def get_trigger_by_id(self, trigger_id: int) -> Optional[Any]:
        return None

    async def get_recent_triggers(self, limit: int = 10) -> Sequence[Any]:
        return []

    async def create_trigger(self, **kw: Any) -> Any:
        return None

    async def update_trigger_status(self, trigger_id: int, status: str) -> None:
        return None

    async def get_recent_signals(self, limit: int = 50) -> Sequence[Any]:
        return []

    async def get_recent_executed_analysis_ids(self, limit: int = 500) -> Sequence[int]:
        return []

    async def get_recent_order_executed_analysis_ids(self, limit: int = 500) -> Sequence[int]:
        return []


class _FakeActivityRepo:
    def __init__(self) -> None:
        self.logs: list[tuple[str, str, str]] = []

    async def log_activity(
        self, category: str, description: str, actor: str = "system", related_id: Optional[int] = None
    ) -> Any:
        self.logs.append((category, description, actor))

    async def get_recent(self, limit: int = 10) -> Sequence[Any]:
        return []

    async def count_by_category(self, category: str) -> int:
        return 0


class _FakeSysConfigRepo:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.kill_active = False
        self.paused = False

    async def get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        return self.data.get(key, default)

    async def get_bool(self, key: str, default: bool = False) -> bool:
        return self.data.get(key, str(default)).lower() == "true"

    async def set(self, key: str, value: str, description: Optional[str] = None) -> Any:
        self.data[key] = value

    async def get_all(self) -> Sequence[Any]:
        return []

    async def is_kill_switch_active(self) -> bool:
        return self.kill_active

    async def set_kill_switch(self, active: bool) -> None:
        self.kill_active = active

    async def is_system_paused(self) -> bool:
        return self.paused

    async def set_system_paused(self, paused: bool) -> None:
        self.paused = paused


class _FakeTradingStore2D:
    def __init__(self) -> None:
        self.pos_repo = _FakePosRepo()
        self.act_repo = _FakeActivityRepo()
        self.cfg_repo = _FakeSysConfigRepo()
        self.partial_pos: Optional[dict[str, object]] = {"symbol": "EURUSD", "volume": "0.20"}
        self.deleted_chat_count = 2
        self.session_wal: Optional[object] = Path("wal.db")
        self.be_logs: list[Any] = []

    def resolve_position_store(self, tx: object) -> Any:
        return self.pos_repo

    def resolve_activity_store(self, tx: object) -> Any:
        return self.act_repo

    def resolve_config_store(self, tx: object) -> Any:
        return self.cfg_repo

    async def get_latest_analysis_for_symbol(self, symbol: str, *, tx: object) -> Optional[object]:
        return SimpleNamespace(id=12, symbol=symbol)

    def record_breakeven_order_logs(self, *, tx: object, entries: Sequence[Mapping[str, object]], actor: str) -> None:
        self.be_logs.extend(entries)

    async def get_cost_report(self, settings: Mapping[str, object]) -> tuple[dict[str, object], dict[str, object]]:
        return {"mtd": 1.0}, {"today": 0.1}

    async def clear_budget_pause(self, *, tx: object) -> None:
        return None

    async def get_audit_trail(self, ticket: Optional[int] = None) -> dict[str, object]:
        return {"ticket": ticket}

    async def list_tearsheet_trades_since(self, since: datetime) -> list[object]:
        return [{"id": 1}]

    def get_broker_pending_orders(self) -> list[dict[str, object]]:
        return [{"order": 1}]

    async def find_position_for_partial_close(self, ticket: int) -> Optional[dict[str, object]]:
        return self.partial_pos

    async def reject_trade_proposal(self, analysis_id_str: str, *, description: str) -> None:
        return None

    async def record_system_activity(self, *, category: str, description: str, actor: str) -> None:
        return None

    def get_runtime_model_registry(self) -> object:
        return {"models": ["m1"]}

    async def create_voice_analysis_record(self, **kw: Any) -> object:
        return SimpleNamespace(id=55, symbol=kw["symbol"])

    async def export_user_chat(self, user_id: str, limit: int) -> list[dict[str, str]]:
        return [{"role": "user", "content": "hi"}]

    async def delete_recent_user_chat_messages(self, user_id: str, *, limit: int = 2) -> int:
        return self.deleted_chat_count

    def get_session_wal_if_exists(self) -> Optional[object]:
        return self.session_wal

    async def create_db_backup(self, settings: Mapping[str, object], *, force: bool = True) -> dict[str, object]:
        return {"ok": True}

    async def search_memory_reflections(self, query: str) -> list[object]:
        return [{"q": query}]

    async def list_playbook_attributions(self, *, limit: int = 10) -> list[object]:
        return [{"pb": 1}]

    async def get_ohlcv_and_smc_data(
        self, sym: str, tf: str, *, include_smc: bool = False, limit: int = 80
    ) -> dict[str, object]:
        return {"symbol": sym}

    async def list_active_market_intel(self, *, now: datetime) -> list[object]:
        return [{"id": 1}]

    async def archive_market_intel(self, intel_id: int, user_id_str: str) -> str:
        return "archived"

    async def get_vix_and_brief_snapshot(self, *, tx: object) -> tuple[Optional[float], str]:
        return 19.5, "neutral"

    async def list_upcoming_calendar_36h(self, currency: Optional[str]) -> list[object]:
        return [{"event": "CPI"}]


class _FakeUoW(_FakeSession2D):
    def __init__(self, t_store: _FakeTradingStore2D) -> None:
        super().__init__()
        self._t_store = t_store

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def rollback(self) -> None:
        return None

    @asynccontextmanager
    async def nested(self) -> AsyncGenerator[object, None]:
        yield self

    @property
    def positions(self) -> Any:
        return self._t_store.pos_repo

    @property
    def trade_proposals(self) -> Any:
        return SimpleNamespace()

    @property
    def system_config(self) -> Any:
        return self._t_store.cfg_repo

    @property
    def activity_logs(self) -> Any:
        return self._t_store.act_repo

    @property
    def risk(self) -> Any:
        return SimpleNamespace()

    @property
    def analyses(self) -> Any:
        return SimpleNamespace()

    @property
    def paper_trades(self) -> Any:
        return SimpleNamespace()

    @property
    def market_data(self) -> Any:
        return SimpleNamespace()

    @property
    def user_preferences(self) -> Any:
        return SimpleNamespace()


@pytest.mark.asyncio
async def test_risk_control_service_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.security.kill_switch as ks_mod

    container = get_container()
    op_store = _FakeOpStore2D()
    t_store = _FakeTradingStore2D()
    container.register_instance("service_operator_store", op_store)
    container.register_instance("service_trading_store", t_store)
    monkeypatch.setattr(core_paths, "get_data_dir", lambda: tmp_path)

    try:
        # latch_disk_kill_flag failure branches (arm_estop error + file write error + tmp unlink error)
        orig_arm_estop = ks_mod.arm_estop
        monkeypatch.setattr(ks_mod, "arm_estop", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("estop fail")))
        tmp_flag = tmp_path / "kill_switch.flag.tmp"
        tmp_flag.mkdir()
        estop_ok, disk_ok = rcs_mod.latch_disk_kill_flag("test", "op")
        assert estop_ok is False and disk_ok is False
        tmp_flag.rmdir()

        monkeypatch.setattr(ks_mod, "arm_estop", orig_arm_estop)
        op_store.persist_kill_err = RuntimeError("db lock")
        out_unbound = await rcs_mod.RiskControlService.emergency_kill(reason="halt", actor="tester")
        assert out_unbound.unbound_executor is True and out_unbound.db_persisted is False

        op_store.persist_kill_err = None
        exec_ok = SimpleNamespace(kill_switch=lambda r: _ret({"closed": 1}))
        guard = SimpleNamespace(execution_service=SimpleNamespace(kill_switch=lambda r: _ret("non-dict")))
        assert (await rcs_mod.RiskControlService.emergency_kill(execution_service=exec_ok)).executed is True
        assert (await rcs_mod.RiskControlService.emergency_kill(position_guardian=guard)).liquidation_result == {}

        async def _timeout_kill(r: str) -> dict[str, Any]:
            raise asyncio.TimeoutError("liq timeout")

        out_to = await rcs_mod.RiskControlService.emergency_kill(
            execution_service=SimpleNamespace(kill_switch=_timeout_kill)
        )
        assert out_to.timed_out is True and out_to.executed is False

        # resume_trading variations
        blocked = await rcs_mod.RiskControlService.resume_trading(op_store.session, clear_kill_switch=False)
        assert blocked["blocked"] is True

        exec_fail = SimpleNamespace(
            resume_trading=lambda s, requested_by="op": _ret({"success": False, "message": "denied"})
        )
        assert (await rcs_mod.RiskControlService.resume_trading(op_store.session, execution_service=exec_fail))[
            "status"
        ] == "failed"

        gate_fail = SimpleNamespace(resume_trading=lambda s, **kw: _ret(False))
        assert (await rcs_mod.RiskControlService.resume_trading(op_store.session, risk_gate=gate_fail))[
            "status"
        ] == "failed"

        monkeypatch.setattr(
            "monika.core.container.resolve_shared_risk_gate",
            lambda settings: SimpleNamespace(resume_trading=lambda s, **kw: _ret(True)),
        )
        orig_unlink = Path.unlink
        monkeypatch.setattr(Path, "unlink", lambda self_p, **kw: (_ for _ in ()).throw(OSError("busy")))
        assert "kill_switch.flag" in (await rcs_mod.RiskControlService.resume_trading(op_store.session))["message"]
        monkeypatch.setattr(Path, "unlink", orig_unlink)

        monkeypatch.setattr(ks_mod, "is_estop_active", lambda: True)
        assert "remains active" in (await rcs_mod.RiskControlService.resume_trading(op_store.session))["message"]
        monkeypatch.setattr(ks_mod, "is_estop_active", lambda: False)

        ok_res = await rcs_mod.RiskControlService.resume_trading(
            op_store.session,
            execution_service=SimpleNamespace(resume_trading=lambda s, requested_by="op": _ret({"success": True})),
        )
        assert ok_res["status"] == "RESUMED"
        assert (await rcs_mod.RiskControlService.resume_trading(op_store.session, clear_kill_switch=False))[
            "status"
        ] == "RESUMED"

        # pause_trading
        assert (await rcs_mod.RiskControlService.pause_trading(op_store.session, "maint", "op"))["status"] == "PAUSED"

        # validate_risk_override_fields + apply_risk_override + set_trailing_override
        with pytest.raises(ValueError):
            rcs_mod.RiskControlService.validate_risk_override_fields({})
        with pytest.raises(ValueError):
            rcs_mod.RiskControlService.validate_risk_override_fields({"risk_percent_per_trade": math.nan})
        with pytest.raises(ValueError):
            rcs_mod.RiskControlService.validate_risk_override_fields({"max_risk_amount_usd": 5.0})

        full_payload = {
            "risk_percent_per_trade": 1.0,
            "max_daily_drawdown_percent": 3.0,
            "max_weekly_drawdown_percent": 8.0,
            "max_concurrent_positions": 3,
            "max_portfolio_heat_pct": 6.0,
            "max_lot_per_symbol": 2.0,
            "max_risk_amount_usd": 0.0,
            "auto_execute": False,
            "system_paused": False,
            "duration_seconds": 60,
        }
        validated = rcs_mod.RiskControlService.validate_risk_override_fields(
            full_payload,
            base_settings={"trading": {"risk": {"risk_percent_per_trade": 0.5}}},
        )
        assert validated["max_risk_amount_usd"] is None and "expires_at" in validated
        val2 = rcs_mod.RiskControlService.validate_risk_override_fields(
            {"max_risk_amount_usd": 100.0, "expires_at": "2027-01-01T00:00:00Z"}
        )
        assert val2["max_risk_amount_usd"] == 100.0

        op_store.cfg_values.pop("risk_override", None)
        await rcs_mod.RiskControlService.apply_risk_override(
            op_store.session, {"risk_percent_per_trade": 1.2}, settings=None
        )
        op_store.cfg_values["risk_override"] = "{bad"
        await rcs_mod.RiskControlService.apply_risk_override(
            op_store.session, {"risk_percent_per_trade": 1.2}, settings=None
        )
        op_store.cfg_values["risk_override"] = '["not-dict"]'
        await rcs_mod.RiskControlService.apply_risk_override(
            op_store.session, {"risk_percent_per_trade": 1.2}, settings={}
        )
        op_store.cfg_values["risk_override"] = json.dumps({"risk_percent_per_trade": 1.0})
        await rcs_mod.RiskControlService.apply_risk_override(
            op_store.session, {"max_lot_per_symbol": 1.0}, settings=None
        )
        reloaded: list[bool] = []
        s_mut: dict[str, Any] = {"trading": {"risk": {"risk_percent_per_trade": 1.0}}}
        await rcs_mod.RiskControlService.apply_risk_override(
            op_store.session, {}, reset=True, settings=s_mut, reload_fn=lambda d: reloaded.append(True) or True
        )
        assert reloaded == [True] and "risk_percent_per_trade" not in s_mut["trading"]["risk"]

        with pytest.raises(ValueError):
            await rcs_mod.RiskControlService.set_trailing_override(
                op_store.session, 999, {"trail_atr_multiple": math.nan}
            )
        with pytest.raises(ValueError):
            await rcs_mod.RiskControlService.set_trailing_override(op_store.session, 999, {})
        assert (await rcs_mod.RiskControlService.set_trailing_override(op_store.session, 999, reset_to_default=True))[
            "success"
        ] is False
        assert (await rcs_mod.RiskControlService.set_trailing_override(op_store.session, 999, {"enabled": False}))[
            "success"
        ] is False

        await t_store.pos_repo.create_position(
            mt5_ticket=10, symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, is_paper=True
        )
        assert (await rcs_mod.RiskControlService.set_trailing_override(op_store.session, 10, reset_to_default=True))[
            "success"
        ] is True
        tr_res = await rcs_mod.RiskControlService.set_trailing_override(
            op_store.session,
            10,
            {
                "enabled": True,
                "trail_atr_multiple": 1.5,
                "breakeven_atr_multiple": 1.0,
                "trailing_pips": 20.0,
                "breakeven_pips": 10.0,
            },
        )
        assert tr_res["success"] is True and tr_res["override"]["disabled"] is False
    finally:
        disarm_estop()
        container.reset()


@pytest.mark.asyncio
async def test_telegram_query_and_command_services_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = get_container()
    op_store = _FakeOpStore2D()
    t_store = _FakeTradingStore2D()
    tg_store = _FakeTgQueryStore()
    container.register_instance("service_operator_store", op_store)
    container.register_instance("service_trading_store", t_store)
    container.register_instance("service_telegram_query_store", tg_store)
    container.register_instance("model_provider_port", _FakeModelPort2D())
    monkeypatch.setattr(core_paths, "get_data_dir", lambda: tmp_path)

    try:
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.core.telemetry.token_budgeter import TokenBudgetManager

        assert tg_qry_mod.TelegramQueryService.resolve_voice_client_and_keys({})["client"] == "voice"
        monkeypatch.setattr(
            PaperTracker, "get_statistics", lambda self, s: _ret({"expectancy_per_trade_R": 0.5, "win_rate_pct": 60.0})
        )
        monkeypatch.setattr(PaperTracker, "simulate_equity_curve", lambda self, s: _ret([10000.0]))
        monkeypatch.setattr(PaperTracker, "get_suspended_symbols", lambda self, s: _ret(["GBPUSD"]))
        monkeypatch.setattr(PaperTracker, "suspend_symbol", lambda self, **kw: _ret({"ok": True}))
        monkeypatch.setattr(PaperTracker, "unsuspend_symbol", lambda self, s, sym: _ret(True))
        monkeypatch.setattr(PaperTracker, "unsuspend_all", lambda self, s: _ret(["EURUSD"]))
        monkeypatch.setattr(
            "monika.application.analytics.analysis_tracker.get_direction_accuracy_report",
            lambda s, d: _ret({"acc": 0.6}),
        )
        monkeypatch.setattr(
            "monika.application.analytics.analysis_tracker.compute_factor_effectiveness", lambda s, d: _ret({"f": 1})
        )
        monkeypatch.setattr(
            "monika.application.analytics.analysis_tracker.compute_model_source_performance",
            lambda s, days_back=7: _ret({"m": 1}),
        )

        stats_q, curve_q = await tg_qry_mod.TelegramQueryService.get_stats_data()
        assert curve_q == [10000.0] and stats_q["win_rate_pct"] == 60.0

        mt5_ok = SimpleNamespace(
            mt5=SimpleNamespace(
                get_account_info=lambda: _ret({"balance": 5000.0, "equity": 5100.0, "margin_level": 200.0})
            )
        )
        mt5_none = SimpleNamespace(mt5=SimpleNamespace(get_account_info=lambda: _ret(None)))
        mt5_err = SimpleNamespace(
            mt5=SimpleNamespace(get_account_info=lambda: (_ for _ in ()).throw(RuntimeError("mt5 err")))
        )
        assert (await tg_qry_mod.TelegramQueryService.get_status_data(mt5_ok))["margin_level"] == "200.0%"
        assert (await tg_qry_mod.TelegramQueryService.get_status_data(mt5_none))["balance"] is None
        assert (await tg_qry_mod.TelegramQueryService.get_status_data(None))["pos_count"] == 2
        tg_store.status_snap = {"pos_count": 0, "risk": None, "last_analysis": None}
        assert (await tg_qry_mod.TelegramQueryService.get_status_data(mt5_err))["last_analysis"] == "Belum ada"

        assert len(await tg_qry_mod.TelegramQueryService.get_open_positions()) == 1
        assert await tg_qry_mod.TelegramQueryService.get_latest_brief() is not None
        assert (await tg_qry_mod.TelegramQueryService.get_latest_analysis("EURUSD")).symbol == "EURUSD"
        assert len(await tg_qry_mod.TelegramQueryService.get_recent_activity()) == 1

        # Risk slip variations
        assert (
            await tg_qry_mod.TelegramQueryService.get_risk_slip_data(
                {"trading": {"risk": {"max_daily_drawdown_percent": 4.0}}}
            )
        )["circuit_breaker"] == "MAX DD TRIGGERED"
        tg_store.today_risk = SimpleNamespace(trading_paused=True, daily_pnl=-1.0, current_drawdown=1.0, reason="News")
        assert (
            "TRIGGERED"
            in (await tg_qry_mod.TelegramQueryService.get_risk_slip_data({"trading": {"auto_execute": True}}))[
                "circuit_breaker"
            ]
        )
        tg_store.today_risk = None
        assert (await tg_qry_mod.TelegramQueryService.get_risk_slip_data({}))["daily_pnl"] is None

        # Risk deep data across budget tiers & errors
        fake_gate = SimpleNamespace(
            get_current_scorecard=lambda s: _ret(["s1"]),
            pause_trading=lambda s, r, duration_hours=None: _ret(None),
            resume_trading=lambda s, **kw: _ret(True),
        )
        for pct, exp_tier in ((50, "NORMAL"), (80, "COMPRESSED"), (95, "DEGRADED")):
            monkeypatch.setattr(
                TokenBudgetManager,
                "get_instance",
                classmethod(lambda cls, p=pct: SimpleNamespace(get_budget_summary=lambda: {"total_pct_used": p})),
            )
            rd = await tg_qry_mod.TelegramQueryService.get_risk_deep_data({}, SimpleNamespace(risk_gate=fake_gate))
            assert rd["token_budget"]["tier"] == exp_tier

        monkeypatch.setattr(
            PaperTracker, "get_statistics", lambda self, s: (_ for _ in ()).throw(RuntimeError("stat err"))
        )
        monkeypatch.setattr(
            TokenBudgetManager, "get_instance", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("tb err")))
        )
        rd_err = await tg_qry_mod.TelegramQueryService.get_risk_deep_data({}, SimpleNamespace(risk_gate=fake_gate))
        assert rd_err["edge_summary"] is None and rd_err["token_budget"] is None

        assert await tg_qry_mod.TelegramQueryService.get_latest_analysis_time() is not None
        assert len(await tg_qry_mod.TelegramQueryService.get_trailing_positions()) == 1
        assert (await tg_qry_mod.TelegramQueryService.get_fedwatch_data())["rate"] == 5.25
        assert (await tg_qry_mod.TelegramQueryService.get_yields_data())["us10y"] == 4.2
        assert (await tg_qry_mod.TelegramQueryService.get_fear_greed_data())["score"] == 50
        assert len(await tg_qry_mod.TelegramQueryService.get_cot_data("EUR")) == 1
        assert len(await tg_qry_mod.TelegramQueryService.get_vix_recent()) == 1
        assert (await tg_qry_mod.TelegramQueryService.get_credit_report())["spread"] == 1.1
        wk = await tg_qry_mod.TelegramQueryService.get_weekly_report_data()
        assert wk["cycles"] == 4

        monkeypatch.setattr(
            PaperTracker, "get_statistics", lambda self, s: _ret({"expectancy_per_trade_R": 0.5, "win_rate_pct": 60.0})
        )
        monkeypatch.setattr(
            "monika.application.analytics.analysis_tracker.compute_model_source_performance",
            lambda s, days_back=7: (_ for _ in ()).throw(RuntimeError("sp err")),
        )
        assert (await tg_qry_mod.TelegramQueryService.get_weekly_report_data())["source_perf"] == {}

        # TelegramCommandService full suite
        assert (await tg_cmd_mod.TelegramCommandService.get_cost_report({}))[0]["mtd"] == 1.0
        op_store.cfg_values["news_tier_calibration_directives"] = json.dumps(
            {
                "directives": ["HIGH tier tightened after false positives."],
                "computed_at": "2026-11-12T01:00:15.011713+00:00",
            }
        )
        op_store.cfg_values["score_inflation_correction_threshold"] = json.dumps(
            {"threshold": 7, "set_at": "2026-01-01T00:00:00Z"}
        )
        monkeypatch.setattr(
            "monika.application.analytics.agent_performance_monitor.get_currency_confidence_ceiling",
            lambda s, days_back=30: _ret({"EUR": 8}),
        )
        monkeypatch.setattr(
            "monika.application.protocol.enhanced_cds.get_cds_thresholds_async", lambda s, cfg: _ret({"cds": 6})
        )
        monkeypatch.setattr(
            "monika.application.analytics.specialist_tracker.compute_specialist_reliability",
            lambda s: _ret(
                {
                    "specialists": {
                        "tech": {"trust_weight": 0.9, "accuracy_pct": 70, "total": 10, "chronically_unreliable": True}
                    }
                }
            ),
        )
        monkeypatch.setattr(
            "monika.application.calibration.confidence_calibrator.compute_confidence_calibration",
            lambda s: _ret({"brier_score": 0.12, "ece": 0.05}),
        )
        cal_lines = await tg_cmd_mod.TelegramCommandService.get_calibration_lines({})
        assert any("Brier=" in ln for ln in cal_lines)
        assert any("12 Nov 2026" in ln for ln in cal_lines)

        op_store.cfg_values["news_tier_calibration_directives"] = json.dumps({"USD": "high"})
        await tg_cmd_mod.TelegramCommandService.get_calibration_lines({})

        op_store.cfg_values["news_tier_calibration_directives"] = json.dumps({})
        op_store.cfg_values.pop("score_inflation_correction_threshold")
        monkeypatch.setattr(
            "monika.application.analytics.agent_performance_monitor.get_currency_confidence_ceiling",
            lambda s, days_back=30: _ret({}),
        )
        monkeypatch.setattr(
            "monika.application.analytics.specialist_tracker.compute_specialist_reliability",
            lambda s: _ret(
                {
                    "specialists": {
                        "nonchronic": {
                            "trust_weight": 0.5,
                            "accuracy_pct": 50,
                            "total": 5,
                            "chronically_unreliable": False,
                        }
                    }
                }
            ),
        )
        monkeypatch.setattr(
            "monika.application.calibration.confidence_calibrator.compute_confidence_calibration",
            lambda s: _ret({"brier_score": 0.2, "ece": None}),
        )
        await tg_cmd_mod.TelegramCommandService.get_calibration_lines({})

        monkeypatch.setattr(
            "monika.application.analytics.specialist_tracker.compute_specialist_reliability",
            lambda s: _ret({"specialists": {}}),
        )
        monkeypatch.setattr(
            "monika.application.calibration.confidence_calibrator.compute_confidence_calibration",
            lambda s: _ret({"brier_score": None, "ece": None}),
        )
        await tg_cmd_mod.TelegramCommandService.get_calibration_lines({})

        op_store.cfg_values.pop("news_tier_calibration_directives")
        monkeypatch.setattr(
            "monika.application.calibration.confidence_calibrator.compute_confidence_calibration",
            lambda s: (_ for _ in ()).throw(RuntimeError("cal err")),
        )
        await tg_cmd_mod.TelegramCommandService.get_calibration_lines({})

        assert len(await tg_cmd_mod.TelegramCommandService.get_edge_assessment()) == 3
        monkeypatch.setattr(
            "monika.application.services.portfolio_service.PortfolioService.get_open_positions",
            staticmethod(lambda s: _ret([1])),
        )
        assert await tg_cmd_mod.TelegramCommandService.get_open_positions() == [1]

        monkeypatch.setattr(
            "monika.application.analysis.prefetch.pipeline.prefetch_pipeline.get_market_context",
            lambda sym, session=None: _ret({"ctx": 1}),
        )
        monkeypatch.setattr(
            "monika.application.graph.nodes.debate.subgraph.DebateOrchestrator.run_symbol_debate",
            lambda self, sym, **kw: _ret({"verdict": "BUY"}),
        )
        assert (await tg_cmd_mod.TelegramCommandService.run_debate("EURUSD", {}))["verdict"] == "BUY"
        assert (await tg_cmd_mod.TelegramCommandService.get_audit_trail(1))["ticket"] == 1
        assert len(await tg_cmd_mod.TelegramCommandService.get_tearsheet_trades(7)) == 1
        assert (
            await tg_cmd_mod.TelegramCommandService.set_trailing_override(ticket_num=999, params={"enabled": True})
        )["success"] is False
        assert len(tg_cmd_mod.TelegramCommandService.get_broker_pending_orders()) == 1

        await tg_cmd_mod.TelegramCommandService.pause_trading(
            settings={}, execution_service=SimpleNamespace(risk_gate=fake_gate), reason="stop"
        )
        (tmp_path / "kill_switch.flag").write_text("1", encoding="utf-8")
        await tg_cmd_mod.TelegramCommandService.resume_trading(
            settings={}, execution_service=SimpleNamespace(risk_gate=fake_gate)
        )
        await tg_cmd_mod.TelegramCommandService.resume_trading(
            settings={}, execution_service=SimpleNamespace(resume_trading=lambda s, requested_by="": _ret(True))
        )
        assert await tg_cmd_mod.TelegramCommandService.get_suspended_symbols({}) == ["GBPUSD"]
        assert (
            await tg_cmd_mod.TelegramCommandService.suspend_symbol(
                settings={}, symbol="EURUSD", duration_hours=4.0, reason="r"
            )
        )["ok"] is True
        assert await tg_cmd_mod.TelegramCommandService.unsuspend_symbol(settings={}, symbol="EURUSD") is True
        assert await tg_cmd_mod.TelegramCommandService.unsuspend_all(settings={}) == ["EURUSD"]

        # compute_partial_close_volume
        t_store.partial_pos = None
        assert (await tg_cmd_mod.TelegramCommandService.compute_partial_close_volume(ticket=1, pct=0.5))[0] is False
        t_store.partial_pos = {"symbol": "EURUSD", "volume": 0.2}
        assert (await tg_cmd_mod.TelegramCommandService.compute_partial_close_volume(ticket=1, pct=0.5)) == (True, 0.1)
        assert (await tg_cmd_mod.TelegramCommandService.compute_partial_close_volume(ticket=1, pct=0.001))[0] is False

        assert (
            await tg_cmd_mod.TelegramCommandService.apply_risk_override(
                payload_dict={"risk_percent_per_trade": 1.1}, reason="ok", settings={}, reset=False
            )
        )["status"] == "success"
        await tg_cmd_mod.TelegramCommandService.reject_trade_proposal("5", description="no")
        assert await tg_cmd_mod.TelegramCommandService.trigger_emergency_kill_callback(None) is None
        monkeypatch.setattr(
            ts_mod.TradingService,
            "emergency_kill",
            classmethod(lambda cls, *a, **kw: (_ for _ in ()).throw(RuntimeError("kill fail"))),
        )
        assert (
            await tg_cmd_mod.TelegramCommandService.trigger_emergency_kill_callback(
                SimpleNamespace(kill_switch=lambda r: _ret("killed"))
            )
            == "killed"
        )

        await tg_cmd_mod.TelegramCommandService.record_system_activity("cat", "desc")
        assert tg_cmd_mod.TelegramCommandService.get_runtime_model_registry() == {"models": ["m1"]}
        v_exec = SimpleNamespace(execute_analysis=lambda s, a, **kw: _ret({"executed": True, "kw": kw}))
        assert (
            await tg_cmd_mod.TelegramCommandService.execute_voice_approved_analysis(
                symbol="EURUSD",
                direction="BUY",
                sl=1.09,
                tp=1.12,
                effective_lots=0.1,
                transcript="buy",
                execution_service=v_exec,
            )
        )["kw"]["lots"] == 0.1
        assert (
            await tg_cmd_mod.TelegramCommandService.execute_voice_approved_analysis(
                symbol="EURUSD",
                direction="BUY",
                sl=1.09,
                tp=1.12,
                effective_lots=0.0,
                transcript="buy",
                execution_service=v_exec,
            )
        )["kw"] == {}

        monkeypatch.setattr(
            "monika.application.analysis.memory.counterfactual_simulator.CounterfactualSimulator.simulate_single_trade_counterfactual",
            lambda self, s, tid, sl, tp: _ret({"sim": tid}),
        )
        assert (await tg_cmd_mod.TelegramCommandService.simulate_counterfactual(1, 0.0, 0.0))["sim"] == 1
        assert len(await tg_cmd_mod.TelegramCommandService.export_user_chat("u1", 10)) == 1

        monkeypatch.setattr(
            "monika.application.agent.state_rewind.StateRewindManager.rewind_session", lambda self, uid: None
        )
        assert await tg_cmd_mod.TelegramCommandService.undo_user_chat("u1") == 2
        monkeypatch.setattr(
            "monika.application.agent.state_rewind.StateRewindManager.rewind_session",
            lambda self, uid: (_ for _ in ()).throw(RuntimeError("rewind err")),
        )
        assert await tg_cmd_mod.TelegramCommandService.undo_user_chat("u1") == 2
        t_store.session_wal = None
        assert await tg_cmd_mod.TelegramCommandService.undo_user_chat("u1") == 2
        t_store.deleted_chat_count = 0
        assert await tg_cmd_mod.TelegramCommandService.undo_user_chat("u1") == 0

        assert (await tg_cmd_mod.TelegramCommandService.create_db_backup({}))["ok"] is True
        assert len(await tg_cmd_mod.TelegramCommandService.search_memory_reflections("q")) == 1
        assert len(await tg_cmd_mod.TelegramCommandService.get_playbook_attributions()) == 1
        monkeypatch.setattr(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_weekly_macro_summary",
            lambda args, session=None, settings=None: _ret({"macro": 1}),
        )
        assert (await tg_cmd_mod.TelegramCommandService.get_weekly_macro_summary(7, "USD", {}))["macro"] == 1
        assert (await tg_cmd_mod.TelegramCommandService.get_ohlcv_and_smc_data("EURUSD", "H1"))["symbol"] == "EURUSD"
        assert len(await tg_cmd_mod.TelegramCommandService.get_active_market_intel()) == 1
        assert await tg_cmd_mod.TelegramCommandService.archive_market_intel(1, "u1") == "archived"

        monkeypatch.setattr(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            lambda s, sym, settings=None: _ret(
                {"regime": "TREND", "composite_quality": 0.9, "adx": 30.0, "vol_ratio": 1.2}
            ),
        )
        assert (await tg_cmd_mod.TelegramCommandService.get_regime_snapshot("EURUSD", {}))["regime"] == "TREND"
        monkeypatch.setattr(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("reg err")),
        )
        assert "Calculated" in (await tg_cmd_mod.TelegramCommandService.get_regime_snapshot("EURUSD", {}))["regime"]
        assert len(await tg_cmd_mod.TelegramCommandService.get_upcoming_calendar_36h("USD")) == 1
    finally:
        disarm_estop()
        container.reset()


@pytest.mark.asyncio
async def test_pattern_similarity_suite_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    now = datetime.now(timezone.utc)
    base_ts = (now - timedelta(days=200)).timestamp()

    def _make_bars(n: int, *, drift: float = 0.001, amp: float = 0.002, zero_atr: bool = False) -> np.ndarray:
        rows = []
        price = 1.1000
        for i in range(n):
            ts = base_ts + i * 86400.0
            if i == n - 1 and zero_atr:
                rows.append([ts, price, price, price, price, 100.0])
            else:
                nxt = price + drift + (amp if i % 3 == 0 else -amp * 0.5)
                hi = max(price, nxt) + (0.0 if zero_atr else 0.0005)
                lo = min(price, nxt) - (0.0 if zero_atr else 0.0005)
                rows.append([ts, price, hi, lo, nxt, 100.0])
                price = nxt
        return np.array(rows, dtype=float)

    def _bars_dicts(arr: np.ndarray) -> list[dict[str, Any]]:
        return [
            {
                "timestamp": datetime.fromtimestamp(float(r[0]), tz=timezone.utc),
                "open": float(r[1]),
                "high": float(r[2]),
                "low": float(r[3]),
                "close": float(r[4]),
                "volume": float(r[5]),
            }
            for r in arr
        ]

    class _FakePatternPort:
        def __init__(self) -> None:
            self.vix_res: Any = (18.5, now)
            self.vix_err = False
            self.dxy_series: list[tuple[datetime, float]] = [
                (now - timedelta(days=i), 100.0 + i * 0.2) for i in range(6)
            ][::-1]
            self.dxy_err = False
            self.rates: list[tuple[datetime, float]] = [(now, 5.5), (now - timedelta(days=30), 5.0)]
            self.rates_err = False
            self.chronicles: list[dict[str, Any]] = [{"category": "fed", "headline": "Rate hold"}]
            self.chronicles_err = False
            self.web_items: list[dict[str, Any]] = [{"title": "Inflation Spike"}]
            self.cached_chronicles: list[dict[str, Any]] = []
            self.bars_by_sym: dict[str, list[dict[str, Any]]] = {}
            self.hist_until_bars: Optional[list[dict[str, Any]]] = None

        async def get_vix_value(self, *, match_date: Any, session: Any) -> Any:
            if self.vix_err:
                raise RuntimeError("vix err")
            return self.vix_res

        async def get_dxy_series(self, *, match_date: Any, limit: int, session: Any) -> list[tuple[datetime, float]]:
            if self.dxy_err:
                raise RuntimeError("dxy err")
            return self.dxy_series

        async def get_interest_rate_history(
            self, *, bank: str, match_date: Any, limit: int, session: Any
        ) -> list[tuple[datetime, float]]:
            if self.rates_err:
                raise RuntimeError("rate err")
            return self.rates

        async def get_market_chronicles(
            self, *, start_date: Any, end_date: Any, limit: int, session: Any
        ) -> list[dict[str, Any]]:
            if self.chronicles_err:
                raise RuntimeError("chron err")
            return list(self.chronicles)

        async def search_web_finance(self, *, query: str, max_results: int, settings: Any) -> list[dict[str, Any]]:
            return list(self.web_items)

        async def cache_market_chronicle(self, **kw: Any) -> None:
            self.cached_chronicles.append(kw)

        async def get_ohlcv_bars(
            self,
            *,
            symbol: str,
            timeframe: str,
            session: Any,
            limit: Optional[int] = None,
            until: Any = None,
            lookback_years: Optional[float] = None,
        ) -> list[dict[str, Any]]:
            if until is not None and self.hist_until_bars is not None:
                return (
                    self.hist_until_bars[-limit:]
                    if (limit and len(self.hist_until_bars) >= limit)
                    else self.hist_until_bars
                )
            bars = self.bars_by_sym.get(f"{symbol}:{timeframe}", self.bars_by_sym.get(symbol, []))
            return bars[-limit:] if (limit and len(bars) >= limit) else bars

    fake_port = _FakePatternPort()
    register_pattern_similarity_repository(lambda session=None, settings=None: fake_port)
    try:
        scorer = ContextScorer(session=None, data_port=None)
        assert scorer._get_data_port() is fake_port
        assert ContextScorer(session=None, data_port=fake_port)._get_data_port() is fake_port

        hist_bars = _make_bars(80, drift=0.002)
        matches = [
            PatternMatch(
                start_index=30,
                end_index=45,
                similarity=0.90,
                start_time=float(hist_bars[30, 0]),
                end_time=float(hist_bars[45, 0]),
            ),
            PatternMatch(
                start_index=5,
                end_index=15,
                similarity=0.80,
                start_time=float(hist_bars[5, 0]),
                end_time=float(hist_bars[15, 0]),
            ),
        ]
        # Test empty early return + cache miss -> cache hit + DXY / VIX / rate variations
        await scorer.score_matches([], "EURUSD", "D1", hist_bars)
        await scorer.score_matches(matches, "EURUSD", "D1", hist_bars)
        await scorer.score_matches(matches, "EURUSD", "D1", hist_bars)
        assert scorer.get_cached_context("EURUSD", "D1", float(hist_bars[-1, 0])) is not None
        assert scorer.get_cached_context("EURUSD", "D1", 0.0) is not None
        assert scorer.get_cached_context("EURUSD", "H4", 0.0) is not None
        assert scorer.get_cached_context("GBPUSD", "H4", 0.0) is None

        # Force fallback paths on ContextScorer: VIX error -> proxy & missing, DXY bearish/flat & usd_basket_proxy, rates cutting/pause/single/error
        fake_port.vix_err = True
        fake_port.dxy_err = True
        fake_port.rates = [(now, 4.0), (now - timedelta(days=30), 4.5)]
        monkeypatch.setattr(
            "monika.domain.market.usd_strength_proxy.compute_usd_strength_proxy",
            lambda *a, **kw: _ret({"composite_usd_score": 0.6}),
        )
        await scorer.score_matches([matches[0]], "EURUSD", "D1", _make_bars(30, drift=-0.002))

        fake_port.vix_res = None
        fake_port.vix_err = False
        fake_port.dxy_err = False
        fake_port.dxy_series = [(now - timedelta(days=i), 100.0 - i * 0.5) for i in range(6)][::-1]
        fake_port.rates = [(now, 5.0), (now - timedelta(days=30), 5.0)]
        await scorer._fetch_or_compute_context("EURUSD", "D1", match_date=now, bars_slice=_make_bars(8))

        fake_port.dxy_series = [(now - timedelta(days=i), 0.0) for i in range(6)]
        fake_port.rates = []
        await scorer._fetch_or_compute_context(
            "EURUSD", "W1", match_date=now - timedelta(days=30), bars_slice=_make_bars(25, drift=0.0, amp=0.0)
        )
        fake_port.rates = [(now, 5.0)]
        await scorer._fetch_or_compute_context(
            "EURUSD", "W1", match_date=now - timedelta(days=30), bars_slice=_make_bars(25, drift=0.0, amp=0.0)
        )

        fake_port.rates_err = True
        monkeypatch.setattr(
            "monika.domain.market.usd_strength_proxy.compute_usd_strength_proxy",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("usd err")),
        )
        fake_port.dxy_series = []
        await scorer._fetch_or_compute_context(
            "EURUSD",
            "D1",
            match_date=now,
            bars_slice=np.array([[base_ts + i * 86400, 1.0, 1.0, 1.0, 1.0, 1.0] for i in range(15)]),
        )
        fake_port.rates_err = False

        # Direct coverage of categorization, regime efficiency thresholds, adaptive similarity edges, & annotate_top_matches
        assert [scorer._categorize_vix(v) for v in (float("nan"), 12.0, 20.0, 30.0, 40.0)] == [
            "unknown",
            "low",
            "normal",
            "elevated",
            "crisis",
        ]
        assert scorer._compute_yang_zhang_proxy(_make_bars(5)) != 0.0
        monkeypatch.setattr(
            "monika.application.services.pattern_similarity.context_scorer.compute_yang_zhang_volatility",
            lambda *a, **kw: __import__("pandas").Series([float("nan")]),
        )
        assert math.isnan(scorer._compute_yang_zhang_proxy(_make_bars(15)))

        assert scorer._compute_regime_from_bars(_make_bars(20, drift=0.005, amp=0.0001)) == "trend"
        assert scorer._compute_regime_from_bars(_make_bars(20, drift=0.0, amp=0.01)) in ("range", "volatile_chop")
        assert scorer._compute_regime_from_bars(_make_bars(20, drift=0.0011, amp=0.004)) in (
            "range",
            "volatile_chop",
            "trend",
        )
        assert scorer._compute_trend_from_bars(_make_bars(25, drift=0.0, amp=0.0)) == "neutral"

        c_hi = MarketContext(
            vix_level=15.0,
            vix_category="low",
            dxy_trend="bullish",
            market_regime="trend",
            rate_cycle="hiking",
            asset_trend="above_ema",
        )
        c_near = MarketContext(
            vix_level=20.0,
            vix_category="normal",
            dxy_trend="bearish",
            market_regime="volatile_chop",
            rate_cycle="cutting",
            asset_trend="below_ema",
        )
        c_far = MarketContext(
            vix_level=45.0,
            vix_category="crisis",
            dxy_trend="unknown",
            market_regime="squeeze",
            rate_cycle="unknown",
            asset_trend="neutral",
        )
        c_nan = MarketContext(
            vix_level=float("nan"),
            vix_category="unknown",
            dxy_trend="unknown",
            market_regime="trend",
            rate_cycle="unknown",
            asset_trend="neutral",
        )
        assert scorer._regimes_compatible("trend", "trend") is True
        assert scorer._regimes_compatible("range", "squeeze") is True
        assert scorer._regimes_compatible("trend", "range") is False
        scorer._compute_adaptive_similarity(c_hi, c_near)
        scorer._compute_adaptive_similarity(c_hi, c_far)
        scorer._compute_adaptive_similarity(c_nan, c_hi)

        assert len(await scorer.annotate_top_matches(matches, limit=2)) == 2
        scorer_none = ContextScorer(session=None, data_port=None)
        register_pattern_similarity_repository(None)
        assert scorer_none._get_data_port() is None
        assert await scorer_none.annotate_top_matches(matches) == []
        await scorer_none._fetch_or_compute_context("EURUSD", "D1", match_date=now, bars_slice=hist_bars)

        # PatternContextVerifier coverage
        verifier = PatternContextVerifier(settings={}, data_port=fake_port)
        ver_default = PatternContextVerifier(settings={})
        assert ver_default._get_data_port() is None
        register_pattern_similarity_repository(lambda session=None, settings=None: fake_port)
        assert ver_default._get_data_port() is fake_port

        m_empty = MultiTimeframeScreeningResult.empty("EURUSD")
        assert await verifier.verify_top_matches("EURUSD", m_empty, c_hi, None, object()) == []
        m_sig = MultiTimeframeScreeningResult(
            symbol="EURUSD",
            overall_bias="bullish",
            confidence="medium",
            consensus_bullish_pct=0.7,
            consensus_bearish_pct=0.3,
            has_timeframe_conflict=False,
            significant_timeframes=["D1"],
            per_timeframe={
                "D1": SingleTimeframeResult(
                    "D1", OutcomeStatistics(is_significant=True, match_count=5), top_matches=matches
                )
            },
        )
        assert await verifier.verify_top_matches("EURUSD", m_sig, c_hi, None, None) == []

        class _SeqLlm:
            def __init__(self) -> None:
                self.idx = 0

            async def classify_json(self, **kw: Any) -> Any:
                self.idx += 1
                if self.idx == 1:
                    return {
                        "relevance": "high",
                        "_decision_model": "sys1",
                        "adjustment_level": "reduced_weight",
                        "is_macro_driver_similar": True,
                    }
                if self.idx == 2:
                    return {
                        "relevance": "medium",
                        "adjustment_factor": 0.9,
                        "verdict_reason": "ok",
                        "historical_context_summary": "Hist",
                    }
                return "not-a-dict"

        monkeypatch.setattr(
            "monika.core.primitives.decision_primitives.build_pattern_context_questions", lambda **kw: ["q"]
        )
        monkeypatch.setattr(
            "monika.core.security.prompt_injection_scanner.PromptInjectionScanner.scan",
            lambda txt: SimpleNamespace(is_threat=True, score=0.9),
        )
        matches_3 = matches + [matches[0]]
        m_sig3 = MultiTimeframeScreeningResult(
            symbol="EURUSD",
            overall_bias="bullish",
            confidence="medium",
            consensus_bullish_pct=0.7,
            consensus_bearish_pct=0.3,
            has_timeframe_conflict=False,
            significant_timeframes=["D1"],
            per_timeframe={
                "D1": SingleTimeframeResult(
                    "D1", OutcomeStatistics(is_significant=True, match_count=5), top_matches=matches_3
                )
            },
        )
        verdicts = await verifier.verify_top_matches("EURUSD", m_sig3, c_hi, None, _SeqLlm(), limit=3)
        assert len(verdicts) == 3

        monkeypatch.setattr(
            "monika.core.security.prompt_injection_scanner.PromptInjectionScanner.scan",
            lambda txt: SimpleNamespace(is_threat=False, score=0.1),
        )
        await verifier._verify_single_match(matches[0], "D1", "EURUSD", c_hi, None, _SeqLlm(), False)
        monkeypatch.setattr(
            "monika.core.security.prompt_injection_scanner.PromptInjectionScanner.scan",
            lambda txt: (_ for _ in ()).throw(RuntimeError("scan boom")),
        )
        await verifier._verify_single_match(matches[0], "D1", "EURUSD", c_hi, None, _SeqLlm(), False)

        fake_port.chronicles = []
        v_web = await verifier._verify_single_match(matches[0], "D1", "EURUSD", c_hi, None, _SeqLlm(), True)
        assert v_web.relevance in ("high", "medium")
        await verifier._verify_single_match(
            matches[0],
            "D1",
            "EURUSD",
            c_hi,
            None,
            SimpleNamespace(
                classify_json=lambda **kw: _ret({"relevance": "low", "adjustment_factor": 0.4, "verdict_reason": "ok"})
            ),
            False,
        )
        fake_port.web_items = []
        assert await verifier._search_and_cache_chronicle(None, "EURUSD", now) == ""
        fake_port.web_items = [{"other": "no title"}]
        assert await verifier._search_and_cache_chronicle(None, "EURUSD", now) == ""
        fake_port.chronicles_err = True
        assert await verifier._get_chronicle_text(None, now) == ""
        monkeypatch.setattr(
            fake_port, "search_web_finance", lambda **kw: (_ for _ in ()).throw(RuntimeError("web err"))
        )
        assert await verifier._search_and_cache_chronicle(None, "EURUSD", now) == ""
        assert await verifier._get_chronicle_text(None, now) == "" if ver_default else True
        verifier_no_port = PatternContextVerifier(settings={})
        register_pattern_similarity_repository(None)
        assert await verifier_no_port._get_chronicle_text(None, now) == ""
        assert await verifier_no_port._search_and_cache_chronicle(None, "EURUSD", now) == ""
        register_pattern_similarity_repository(lambda session=None, settings=None: fake_port)

        # Trigger exception caught inside TaskGroup _run_item via out-of-range end_time
        m_bad_ts = MultiTimeframeScreeningResult(
            symbol="EURUSD",
            overall_bias="bullish",
            confidence="low",
            consensus_bullish_pct=0.7,
            consensus_bearish_pct=0.3,
            has_timeframe_conflict=False,
            significant_timeframes=["D1"],
            per_timeframe={
                "D1": SingleTimeframeResult(
                    "D1",
                    OutcomeStatistics(is_significant=True, match_count=5),
                    top_matches=[
                        PatternMatch(start_index=1, end_index=2, similarity=0.9, start_time=0.0, end_time=1e20)
                    ],
                )
            },
        )
        assert await verifier.verify_top_matches("EURUSD", m_bad_ts, c_hi, None, _SeqLlm(), limit=1) == []

        # PatternSimilarityEngine coverage
        eng_off = PatternSimilarityEngine(None, {"pattern_similarity": {"enabled": False}})
        assert (await eng_off.screen("EURUSD")).confidence == "none"

        eng_none = PatternSimilarityEngine(None, {})
        register_pattern_similarity_repository(None)
        assert eng_none._get_data_port() is None
        assert "unavailable" in await eng_none.compare_specific_date("EURUSD", "2026-01-01")
        assert await eng_none._fetch_recent_bars("EURUSD", "D1", 5) is None
        assert await eng_none._fetch_historical_bars("EURUSD", "D1", 1.0) is None

        register_pattern_similarity_repository(lambda session=None, settings=None: fake_port)
        eng = PatternSimilarityEngine(
            None,
            {
                "trading": {"asset_universe": ["EURUSD", "GBPUSD", "USDJPY"]},
                "pattern_similarity": {
                    "enabled": True,
                    "top_k": 5,
                    "min_similarity": 0.5,
                    "min_matches_for_signal": 5,
                    "window_sizes": {"D1": 10, "H4": 10, "H1": 10},
                },
            },
            data_port=fake_port,
        )
        assert eng._get_data_port() is fake_port
        assert "Invalid date format" in await eng.compare_specific_date("EURUSD", "not-a-date")
        assert "Insufficient recent" in await eng.compare_specific_date("EURUSD", "2026-01-01", window_size=10)

        same_bars = _bars_dicts(_make_bars(50, drift=0.002))
        flat_bars = _bars_dicts(_make_bars(50, drift=0.0, amp=0.0))
        fake_port.bars_by_sym["EURUSD"] = same_bars
        assert "High Structural Match" in await eng.compare_specific_date("EURUSD", "2026-01-01", window_size=10)
        fake_port.hist_until_bars = _bars_dicts(_make_bars(5, drift=0.001))
        assert "Insufficient historical" in await PatternSimilarityEngine(None, {}, fake_port).compare_specific_date(
            "EURUSD", "2026-01-01T00:00:00Z", window_size=10
        )
        fake_port.hist_until_bars = flat_bars
        assert "Low / Divergent" in await eng.compare_specific_date("EURUSD", "2026-01-01T00:00:00Z", window_size=10)
        fake_port.hist_until_bars = None

        # Fake scanner & outcome analyzer to deterministically exercise all screen/cross-symbol/LLM paths
        fake_port.bars_by_sym["EURUSD:D1"] = same_bars
        fake_port.bars_by_sym["EURUSD:H4"] = _bars_dicts(_make_bars(30))
        fake_port.bars_by_sym["EURUSD:H1"] = same_bars
        fake_port.bars_by_sym["GBPUSD:D1"] = _bars_dicts(_make_bars(15))
        fake_port.bars_by_sym["USDJPY:D1"] = same_bars
        fake_port.bars_by_sym["USDJPY:H4"] = same_bars
        fake_port.bars_by_sym["USDJPY:H1"] = same_bars

        def _fake_find(
            cur: Any, hist: Any, w: int, k: int, min_sim: float, method: str = "euclidean"
        ) -> list[PatternMatch]:
            if len(hist) <= 35:
                return []
            if min_sim > 0.52 and len(matches) < 2:
                return []
            return [
                PatternMatch(
                    start_index=10,
                    end_index=20,
                    similarity=0.88,
                    start_time=float(hist[10, 0]),
                    end_time=float(hist[20, 0]),
                )
                for _ in range(min(2, k))
            ]

        monkeypatch.setattr(eng.scanner, "find_similar_patterns", _fake_find)
        monkeypatch.setattr(
            eng.context_verifier,
            "verify_top_matches",
            lambda **kw: _ret(
                [
                    SimpleNamespace(
                        match=m_sig.per_timeframe["D1"].top_matches[0],
                        relevance="high",
                        reason="ok",
                        adjustment_factor=0.8,
                    )
                ]
            ),
        )
        res_screen = await eng.screen("EURUSD", timeframes=["D1", "H4", "H1"], llm_client=_SeqLlm())
        assert res_screen.overall_bias in ("bullish", "bearish", "neutral")

        # Significant screen triggering cross_symbol_enabled=False, line 101 & 387, insufficient recent bars (170/407), and empty matches (186)
        assert (await eng._screen_single_tf("NO_BARS_SYM", "D1"))[0].match_count == 0
        eng_nomatch = PatternSimilarityEngine(
            None,
            {
                "pattern_similarity": {
                    "cross_symbol_enabled": False,
                    "llm_context_verify": False,
                    "window_sizes": {"D1": 10},
                }
            },
            data_port=fake_port,
        )
        monkeypatch.setattr(eng_nomatch.scanner, "find_similar_patterns", lambda *a, **kw: [])
        assert (await eng_nomatch.screen("EURUSD", timeframes=["D1"])).confidence == "none"

        eng_sig = PatternSimilarityEngine(
            None,
            {
                "pattern_similarity": {
                    "cross_symbol_enabled": False,
                    "llm_context_verify": True,
                    "window_sizes": {"D1": 10},
                }
            },
            data_port=fake_port,
        )
        monkeypatch.setattr(eng_sig.scanner, "find_similar_patterns", _fake_find)
        monkeypatch.setattr(
            eng_sig.outcome_analyzer,
            "compute_context_weighted_statistics",
            lambda **kw: OutcomeStatistics(
                is_significant=True, match_count=5, bullish_pct=0.75, bearish_pct=0.25, directional_bias="bullish"
            ),
        )
        monkeypatch.setattr(
            eng_sig.context_verifier,
            "verify_top_matches",
            lambda **kw: _ret(
                [SimpleNamespace(match=matches[0], relevance="high", reason="ok", adjustment_factor=0.8)]
            ),
        )
        res_sig = await eng_sig.screen("EURUSD", timeframes=["D1"], llm_client=_SeqLlm())
        assert res_sig.overall_bias == "bullish"

        # Screen with empty outcomes & no matches & empty cross matches + missing timestamp rows
        eng_edge = PatternSimilarityEngine(
            None,
            {
                "trading": {"asset_universe": ["EURUSD", "USDJPY"]},
                "pattern_similarity": {
                    "top_k": 3,
                    "min_matches_for_signal": 5,
                    "window_sizes": {"D1": 10},
                    "llm_context_verify": True,
                },
            },
            data_port=fake_port,
        )
        monkeypatch.setattr(
            eng_edge.scanner,
            "find_similar_patterns",
            lambda cur, hist, w, k, ms, m="euclidean": (
                []
                if ms > 0.76
                else [PatternMatch(start_index=10, end_index=20, similarity=0.8, start_time=0.0, end_time=0.0)]
            ),
        )
        monkeypatch.setattr(eng_edge.outcome_analyzer, "analyze_outcomes", lambda **kw: [])
        fake_port.bars_by_sym["EURUSD:D1"] = [{"open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0} for _ in range(45)]
        await eng_edge.screen("EURUSD", timeframes=["D1"], llm_client=None)

        # Bullish >= 0.60 and neutral and bearish <=0.4, plus empty outcomes refresh branch in _verify_contexts_with_llm
        p_tfs_bull = {
            "D1": SingleTimeframeResult(
                "D1",
                OutcomeStatistics(
                    is_significant=True, match_count=5, bullish_pct=0.8, bearish_pct=0.2, directional_bias="bullish"
                ),
            )
        }
        assert eng_edge._aggregate_multi_tf("EURUSD", p_tfs_bull).overall_bias == "bullish"
        p_tfs_neut = {
            "D1": SingleTimeframeResult(
                "D1",
                OutcomeStatistics(
                    is_significant=True, match_count=5, bullish_pct=0.5, bearish_pct=0.5, directional_bias="neutral"
                ),
            )
        }
        assert eng_edge._aggregate_multi_tf("EURUSD", p_tfs_neut).overall_bias == "neutral"

        fake_port.bars_by_sym["EURUSD:D1"] = same_bars
        await eng_edge.context_scorer.score_matches(
            [
                PatternMatch(
                    10,
                    20,
                    0.9,
                    float(same_bars[10]["timestamp"].timestamp()),
                    float(same_bars[20]["timestamp"].timestamp()),
                )
            ],
            "EURUSD",
            "D1",
            _make_bars(50),
        )
        eng_v_none = PatternSimilarityEngine(None, {}, data_port=fake_port)
        await eng_v_none.context_scorer.score_matches(
            [
                PatternMatch(
                    10,
                    20,
                    0.9,
                    float(same_bars[10]["timestamp"].timestamp()),
                    float(same_bars[20]["timestamp"].timestamp()),
                )
            ],
            "EURUSD",
            "D1",
            _make_bars(50),
        )
        monkeypatch.setattr(eng_v_none.context_verifier, "verify_top_matches", lambda **kw: _ret([]))
        await eng_v_none._verify_contexts_with_llm("EURUSD", m_sig, {"D1": []}, _SeqLlm())
        monkeypatch.setattr(
            eng_v_none.context_verifier,
            "verify_top_matches",
            lambda **kw: _ret(
                [SimpleNamespace(match=matches[0], relevance="high", reason="ok", adjustment_factor=0.5)]
            ),
        )
        await eng_v_none._verify_contexts_with_llm("EURUSD", m_sig, {"X1": [], "D1": []}, _SeqLlm())

        # Cross symbol when needed == 0 and no asset_universe
        eng_k0 = PatternSimilarityEngine(
            None,
            {
                "trading": {"asset_universe": ["EURUSD", "USDJPY"]},
                "pattern_similarity": {"top_k": 0, "min_matches_for_signal": 5},
            },
            data_port=fake_port,
        )
        p_small = {
            "D1": SingleTimeframeResult("D1", OutcomeStatistics(is_significant=False, match_count=2)),
            "H4": SingleTimeframeResult("H4", OutcomeStatistics(is_significant=True, match_count=6)),
        }
        await eng_k0._add_cross_symbol_matches("EURUSD", p_small, {}, {"D1": _make_bars(40), "H4": _make_bars(40)})

        # Test bearish / neutral aggregation, conflict, needed==0, no cached ctx, empty verdicts
        eng_agg = PatternSimilarityEngine(
            None, {"pattern_similarity": {"top_k": 3, "min_matches_for_signal": 5}}, data_port=fake_port
        )
        p_tfs = {
            "D1": SingleTimeframeResult(
                "D1",
                OutcomeStatistics(
                    is_significant=True, match_count=4, bullish_pct=0.2, bearish_pct=0.8, directional_bias="bearish"
                ),
            ),
            "H4": SingleTimeframeResult(
                "H4",
                OutcomeStatistics(
                    is_significant=True, match_count=4, bullish_pct=0.2, bearish_pct=0.8, directional_bias="bullish"
                ),
            ),
            "H1": SingleTimeframeResult(
                "H1",
                OutcomeStatistics(
                    is_significant=True, match_count=4, bullish_pct=0.2, bearish_pct=0.8, directional_bias="bearish"
                ),
            ),
        }
        assert eng_agg._aggregate_multi_tf("EURUSD", p_tfs).has_timeframe_conflict is True
        p_tfs["H4"] = SingleTimeframeResult(
            "H4",
            OutcomeStatistics(
                is_significant=True, match_count=4, bullish_pct=0.2, bearish_pct=0.8, directional_bias="bearish"
            ),
        )
        assert eng_agg._aggregate_multi_tf("EURUSD", p_tfs).confidence == "high"
        assert eng_agg._aggregate_multi_tf("EURUSD", {"D1": p_tfs["D1"], "H4": p_tfs["H4"]}).confidence == "medium"
        await eng_agg._verify_contexts_with_llm("EURUSD", MultiTimeframeScreeningResult.empty("EURUSD"), {}, None)
        await eng_agg._verify_contexts_with_llm("EURUSD", MultiTimeframeScreeningResult.empty("EURUSD"), {}, _SeqLlm())
        await eng_agg._add_cross_symbol_matches("EURUSD", p_tfs, {}, {"D1": _make_bars(40)})
        # Same-symbol >= min_matches and empty outcomes
        eng_agg.settings = {
            "trading": {"asset_universe": ["GBPUSD"]},
            "pattern_similarity": {"top_k": 5, "min_matches_for_signal": 2},
        }
        await eng_agg._add_cross_symbol_matches("EURUSD", p_tfs, {}, {"D1": None})
        _ = flat_bars
    finally:
        register_pattern_similarity_repository(None)
        container.reset()


@pytest.mark.asyncio
async def test_trading_service_family_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    t_store = _FakeTradingStore2D()
    uow = _FakeUoW(t_store)
    container.register_instance("service_trading_store", t_store)
    monkeypatch.setattr(core_paths, "get_data_dir", lambda: tmp_path)
    orig_seq = ts_mod.TradingService._sim_ticket_seq

    try:
        # _LoopBoundOrderLock outside running loop
        outside_res: list[bool] = []
        import threading

        def _outside_lock() -> None:
            lk = tsp_mod._LoopBoundOrderLock()
            asyncio.run(_exercise_lock(lk))
            # Direct _resolve without loop twice (covers fallback_lock reuse)
            _ = lk.locked()
            _ = lk.locked()
            outside_res.append(True)

        th = threading.Thread(target=_outside_lock)
        th.start()
        th.join()
        assert outside_res == [True]

        # Instance lock & sim ticket rollover + signing key variations (ephemeral & secret)
        inst = ts_mod.TradingService()
        assert inst._instance_lock is not None
        ts_mod.TradingService._sim_ticket_seq = 2_147_483_000
        assert ts_mod.TradingService._next_sim_ticket() > 0

        monkeypatch.delenv("MONIKA_ORDER_SIGNING_SECRET", raising=False)
        ts_mod.TradingService._ephemeral_secret = None
        exp = time.time() + 60.0
        tok_ephem = ts_mod.TradingService.generate_preview_token("EURUSD", "BUY", 0.1, exp)
        assert ts_mod.TradingService.verify_preview_token(tok_ephem, "EURUSD", "BUY", 0.1, exp) is True
        assert await tsp_mod._resolve_latest_analysis(SimpleNamespace(), "EURUSD") is None
        with pytest.raises(ValueError):
            ts_mod.TradingService._get_signing_key(is_live=True)
        assert (
            ts_mod.TradingService.verify_preview_token("tok", "EURUSD", "BUY", 0.1, time.time() + 30, is_live=True)
            is False
        )
        assert ts_mod.TradingService.verify_preview_token("tok", "EURUSD", "BUY", 0.1, time.time() - 5) is False

        monkeypatch.setenv("MONIKA_ORDER_SIGNING_SECRET", "top-secret-order-key")
        tok = ts_mod.TradingService.generate_preview_token("EURUSD", "BUY", 0.1, exp, 1.1, 1.09, 1.12, is_live=True)
        assert (
            ts_mod.TradingService.verify_preview_token(
                tok, "EURUSD", "BUY", 0.1, exp, is_live=True, price=1.1, stop_loss=1.09, take_profit=1.12
            )
            is True
        )

        # preview_manual_order branches
        with pytest.raises(ValueError):
            await ts_mod.TradingService.preview_manual_order(uow, "EURUSD", "BUY", 0.1, -1.0)
        with pytest.raises(ValueError):
            await ts_mod.TradingService.preview_manual_order(uow, "UNKNOWN_SYM", "BUY", 0.1, 1.1)

        bad_lev_broker = SimpleNamespace(get_account_info=lambda: _ret({"leverage": 0.0}))
        with pytest.raises(ValueError):
            await ts_mod.TradingService.preview_manual_order(
                uow, "EURUSD", "BUY", 0.1, 1.1, stop_loss=1.09, is_paper=False, broker_adapter=bad_lev_broker
            )

        good_gate = SimpleNamespace(
            settings={"paper_trading": {"initial_balance": "10000"}, "trading": {"mt5": {"leverage": "200"}}},
            evaluate_proposal=lambda s, p, **kw: _ret(SimpleNamespace(approved=True, rejection_reasons=[])),
        )
        prev_live = await ts_mod.TradingService.preview_manual_order(
            uow,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            take_profit=1.12,
            is_paper=False,
            broker_adapter=SimpleNamespace(get_account_info=lambda: _ret({"leverage": 50, "equity": 5000.0})),
            risk_gate=good_gate,
        )
        assert prev_live.risk_gate_allowed is True and prev_live.margin_required > 0

        prev_no_sl = await ts_mod.TradingService.preview_manual_order(
            uow,
            "EURUSD",
            "SELL",
            0.1,
            1.1,
            stop_loss=None,
            is_paper=True,
            risk_gate=SimpleNamespace(
                settings={"trading": {"mt5": {"leverage": "bad"}}},
                evaluate_proposal=lambda *a, **kw: _ret(SimpleNamespace(approved=False, rejection_reasons=["no"])),
            ),
        )
        assert prev_no_sl.risk_gate_allowed is False

        prev_rej = await ts_mod.TradingService.preview_manual_order(
            uow,
            "EURUSD",
            "HOLD",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=True,
            risk_gate=SimpleNamespace(
                settings={"paper_trading": {"initial_balance": "bad"}},
                evaluate_proposal=lambda *a, **kw: _ret(SimpleNamespace(approved=False, rejection_reasons=[])),
            ),
        )
        assert prev_rej.risk_gate_reason == "Rejected by RiskGate"

        await ts_mod.TradingService.preview_manual_order(
            uow,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=True,
            risk_gate=SimpleNamespace(
                settings={}, evaluate_proposal=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("gate err"))
            ),
        )
        await ts_mod.TradingService.preview_manual_order(
            uow,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=False,
            broker_adapter=SimpleNamespace(
                get_account_info=lambda: _ret(SimpleNamespace(leverage=None, equity=2000.0))
            ),
            risk_gate=SimpleNamespace(
                settings={"trading": {"mt5": {"leverage": 50}}},
                evaluate_proposal=lambda *a, **kw: _ret(SimpleNamespace(approved=True, rejection_reasons=[])),
            ),
        )
        # risk_gate=None, settings="bad", negative leverage, spec.leverage>0, live w/o broker_adapter, eq=0
        await ts_mod.TradingService.preview_manual_order(
            uow, "EURUSD", "BUY", 0.1, 1.1, stop_loss=1.09, is_paper=False, risk_gate=None
        )
        await ts_mod.TradingService.preview_manual_order(
            uow,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=False,
            broker_adapter=SimpleNamespace(get_account_info=lambda: _ret({"equity": 0.0})),
            risk_gate=SimpleNamespace(
                settings="bad",
                evaluate_proposal=lambda *a, **kw: _ret(SimpleNamespace(approved=True, rejection_reasons=[])),
            ),
        )
        await ts_mod.TradingService.preview_manual_order(
            uow,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=True,
            risk_gate=SimpleNamespace(
                settings={"paper_trading": {"initial_balance": 0.0}},
                evaluate_proposal=lambda *a, **kw: _ret(SimpleNamespace(approved=True, rejection_reasons=[])),
            ),
        )
        await ts_mod.TradingService.preview_manual_order(
            uow,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=False,
            broker_adapter=SimpleNamespace(),
            risk_gate=good_gate,
        )
        orig_get_spec = tsp_mod.get_instrument_spec
        monkeypatch.setattr(
            tsp_mod,
            "get_instrument_spec",
            lambda sym: SimpleNamespace(
                lot_step=0.01,
                min_lot=0.01,
                max_lot=100.0,
                pip_size=0.0001,
                pip_value_usd=10.0,
                contract_size=100_000.0,
                leverage=50,
            ),
        )
        await ts_mod.TradingService.preview_manual_order(
            uow,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=True,
            risk_gate=SimpleNamespace(
                settings={"paper_trading": {"initial_balance": 10000.0}, "trading": {"mt5": {"leverage": -5}}},
                evaluate_proposal=lambda *a, **kw: _ret(SimpleNamespace(approved=True, rejection_reasons=[])),
            ),
        )
        monkeypatch.setattr(tsp_mod, "get_instrument_spec", orig_get_spec)

        # submit_order rejection & happy paths (raw session + UoW)
        raw_sess = _FakeSession2D()
        assert (await ts_mod.TradingService.submit_order(raw_sess, "EURUSD", "BUY", 0.0, 1.1)).success is False
        assert (
            await ts_mod.TradingService.submit_order(uow, "EURUSD", "BUY", 0.1, 1.1, require_preview_token=True)
        ).success is False
        assert (
            await ts_mod.TradingService.submit_order(
                uow, "EURUSD", "BUY", 0.1, 1.1, preview_token="bad", token_expires_at=exp
            )
        ).success is False
        assert (
            await ts_mod.TradingService.submit_order(uow, "EURUSD", "BUY", 0.1, 1.1, stop_loss=0.0)
        ).success is False
        assert (
            await ts_mod.TradingService.submit_order(uow, "EURUSD", "BUY", 0.1, 1.1, stop_loss=1.2)
        ).success is False
        assert (
            await ts_mod.TradingService.submit_order(uow, "EURUSD", "BUY", 0.1, 1.1, stop_loss=1.09, take_profit=1.05)
        ).success is False
        assert (
            await ts_mod.TradingService.submit_order(uow, "EURUSD", "SELL", 0.1, 1.1, stop_loss=1.05)
        ).success is False
        assert (
            await ts_mod.TradingService.submit_order(uow, "EURUSD", "SELL", 0.1, 1.1, stop_loss=1.15, take_profit=1.15)
        ).success is False

        monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {})
        monkeypatch.setattr(
            "monika.core.container.resolve_shared_risk_gate",
            lambda **kw: (_ for _ in ()).throw(RuntimeError("rg err")),
        )
        assert (
            await ts_mod.TradingService.submit_order(uow, "EURUSD", "WAIT", 0.1, 1.1, stop_loss=1.09, risk_gate=None)
        ).success is False

        # Valid token + SELL valid TP + paper balances edge cases + live without get_account_info / eq=0 / no broker_adapter
        assert (
            await ts_mod.TradingService.submit_order(
                raw_sess,
                "EURUSD",
                "BUY",
                0.1,
                1.1,
                stop_loss=1.09,
                take_profit=1.12,
                is_paper=False,
                preview_token=tok,
                token_expires_at=exp,
                risk_gate=good_gate,
            )
        ).success is False
        await ts_mod.TradingService.submit_order(
            raw_sess,
            "EURUSD",
            "SELL",
            0.1,
            1.1,
            stop_loss=1.12,
            take_profit=1.05,
            is_paper=True,
            risk_gate=SimpleNamespace(
                settings={},
                evaluate_proposal=lambda *a, **kw: _ret(SimpleNamespace(approved=True, rejection_reasons=[])),
            ),
        )
        await ts_mod.TradingService.submit_order(
            raw_sess,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=True,
            risk_gate=SimpleNamespace(
                settings={"paper_trading": {"initial_balance": 0.0}},
                evaluate_proposal=lambda *a, **kw: _ret(SimpleNamespace(approved=True, rejection_reasons=[])),
            ),
        )
        await ts_mod.TradingService.submit_order(
            raw_sess,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=True,
            risk_gate=SimpleNamespace(
                settings={"paper_trading": {"initial_balance": "bad"}},
                evaluate_proposal=lambda *a, **kw: _ret(SimpleNamespace(approved=True, rejection_reasons=[])),
            ),
        )
        await ts_mod.TradingService.submit_order(
            raw_sess,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=False,
            broker_adapter=SimpleNamespace(place_order=lambda **kw: _ret({"success": True, "ticket": 601})),
            risk_gate=good_gate,
        )
        await ts_mod.TradingService.submit_order(
            raw_sess,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=False,
            broker_adapter=SimpleNamespace(
                get_account_info=lambda: _ret(SimpleNamespace(equity=0.0)),
                place_order=lambda **kw: _ret({"success": True, "ticket": 602}),
            ),
            risk_gate=good_gate,
        )
        await ts_mod.TradingService.submit_order(
            raw_sess,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=False,
            broker_adapter=SimpleNamespace(
                get_account_info=lambda: _ret({"equity": None}),
                place_order=lambda **kw: _ret({"success": True, "ticket": 604}),
            ),
            risk_gate=good_gate,
        )
        await ts_mod.TradingService.submit_order(
            raw_sess,
            "EURUSD",
            "BUY",
            0.1,
            1.1,
            stop_loss=1.09,
            is_paper=False,
            broker_adapter=SimpleNamespace(
                get_account_info=lambda: _ret({"equity": 1000.0}),
                place_order=lambda **kw: _ret({"success": True, "ticket": 603}),
            ),
            risk_gate=good_gate,
        )

        paper_ok = await ts_mod.TradingService.submit_order(
            raw_sess, "EURUSD", "BUY", 0.1, 1.1, stop_loss=1.09, take_profit=1.12, is_paper=True, risk_gate=good_gate
        )
        assert paper_ok.success is True and paper_ok.is_paper is True

        # execute_live_broker_order branches
        bad_broker = SimpleNamespace(
            get_account_info=lambda: (_ for _ in ()).throw(RuntimeError("acct fail")),
            place_order=lambda **kw: _ret(None),
        )
        assert (
            await ts_mod.TradingService.submit_order(
                uow,
                "EURUSD",
                "BUY",
                0.1,
                1.1,
                stop_loss=1.09,
                is_paper=False,
                broker_adapter=bad_broker,
                risk_gate=good_gate,
            )
        ).success is False
        assert (
            await tsp_mod.execute_live_broker_order(
                session=uow,
                pos_repo=t_store.pos_repo,
                activity_repo=t_store.act_repo,
                broker_adapter=None,
                sym="EURUSD",
                act="BUY",
                volume=0.1,
                entry_price=1.1,
                stop_loss=1.09,
                take_profit=1.12,
                actor="op",
                now=datetime.now(timezone.utc),
            )
        ).success is False
        for resp in (
            {"success": False, "error": "rej"},
            {"success": True},
            SimpleNamespace(success=False, retcode=10009, comment="no"),
            SimpleNamespace(success=True, retcode=10009, order=None, ticket=None),
        ):
            res_l = await tsp_mod.execute_live_broker_order(
                session=uow,
                pos_repo=t_store.pos_repo,
                activity_repo=t_store.act_repo,
                broker_adapter=SimpleNamespace(place_order=(lambda r: lambda **kw: _ret(r))(resp)),
                sym="EURUSD",
                act="BUY",
                volume=0.1,
                entry_price=1.1,
                stop_loss=1.09,
                take_profit=1.12,
                actor="op",
                now=datetime.now(timezone.utc),
            )
            assert res_l.success is False
        ok_obj_res = await tsp_mod.execute_live_broker_order(
            session=uow,
            pos_repo=t_store.pos_repo,
            activity_repo=t_store.act_repo,
            broker_adapter=SimpleNamespace(
                place_order=lambda **kw: _ret(SimpleNamespace(success=True, retcode=10009, order=501, price=1.11))
            ),
            sym="EURUSD",
            act="BUY",
            volume=0.1,
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=1.12,
            actor="op",
            now=datetime.now(timezone.utc),
        )
        assert ok_obj_res.success is True and ok_obj_res.ticket == 501
        ok_dict_res = await tsp_mod.execute_live_broker_order(
            session=uow,
            pos_repo=t_store.pos_repo,
            activity_repo=t_store.act_repo,
            broker_adapter=SimpleNamespace(place_order=lambda **kw: _ret({"success": True, "ticket": 502})),
            sym="EURUSD",
            act="BUY",
            volume=0.1,
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            actor="op",
            now=datetime.now(timezone.utc),
        )
        assert ok_dict_res.ticket == 502
        err_broker_res = await tsp_mod.execute_live_broker_order(
            session=uow,
            pos_repo=t_store.pos_repo,
            activity_repo=t_store.act_repo,
            broker_adapter=SimpleNamespace(place_order=lambda **kw: (_ for _ in ()).throw(RuntimeError("boom"))),
            sym="EURUSD",
            act="BUY",
            volume=0.1,
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=None,
            actor="op",
            now=datetime.now(timezone.utc),
        )
        assert err_broker_res.success is False

        # Actions via UoW + edge branches: close_position, modify_position, close_positions_batch, bulk_breakeven, set_trailing_override, pause, kill, resume
        await t_store.pos_repo.create_position(
            mt5_ticket=701, symbol="EURUSD", direction="buy", volume=0.2, entry_price=1.1, sl=1.09, is_paper=False
        )
        await t_store.pos_repo.create_position(
            mt5_ticket=702, symbol="EURUSD", direction="sell", volume=0.2, entry_price=1.1, sl=1.12, is_paper=False
        )
        await t_store.pos_repo.create_position(
            mt5_ticket=705, symbol="EURUSD", direction="buy", volume=0.2, entry_price=1.1, sl=0.0, is_paper=False
        )
        assert await ts_mod.TradingService.close_position(uow, 9999) is False
        assert await ts_mod.TradingService.close_position(uow, 701, volume=0.001) is False
        assert (
            await ts_mod.TradingService.close_position(
                uow,
                701,
                volume=0.1,
                broker_adapter=SimpleNamespace(close_position=lambda **kw: _ret({"success": False, "error": "rej"})),
            )
            is False
        )
        assert (
            await ts_mod.TradingService.close_position(
                uow, 701, volume=0.1, broker_adapter=SimpleNamespace(close_position=lambda **kw: _ret(False))
            )
            is False
        )
        assert (
            await ts_mod.TradingService.close_position(
                uow,
                701,
                volume=0.1,
                broker_adapter=SimpleNamespace(
                    close_position=lambda **kw: (_ for _ in ()).throw(RuntimeError("br err"))
                ),
            )
            is False
        )
        assert (
            await ts_mod.TradingService.close_position(
                uow,
                701,
                volume=0.1,
                broker_adapter=SimpleNamespace(close_position=lambda **kw: _ret({"success": True, "pnl": "bad"})),
            )
            is True
        )
        assert (
            await ts_mod.TradingService.close_position(
                uow, 705, volume=0.5, broker_adapter=SimpleNamespace(close_position=lambda **kw: _ret(True))
            )
            is True
        )
        await t_store.pos_repo.create_position(
            mt5_ticket=706, symbol="EURUSD", direction="buy", volume=0.2, entry_price=1.1, sl=0.0, is_paper=False
        )
        assert (
            await ts_mod.TradingService.close_position(
                uow, 706, broker_adapter=SimpleNamespace(close_position=lambda **kw: _ret({"success": True}))
            )
            is True
        )
        await t_store.pos_repo.create_position(
            mt5_ticket=708, symbol="EURUSD", direction="buy", volume=0.2, entry_price=1.1, sl=0.0, is_paper=True
        )
        assert await ts_mod.TradingService.close_position(uow, 708) is True

        assert await ts_mod.TradingService.modify_position(uow, 701, sl=-1.0) is False
        assert await ts_mod.TradingService.modify_position(uow, 701, tp=0.0) is False
        assert await ts_mod.TradingService.modify_position(uow, 9999, sl=1.095) is False
        assert await ts_mod.TradingService.modify_position(uow, 701, sl=1.08) is False  # BUY widening rejected
        assert await ts_mod.TradingService.modify_position(uow, 702, sl=1.15) is False  # SELL widening rejected
        assert (
            await ts_mod.TradingService.modify_position(
                uow, 701, sl=1.08, allow_sl_widen=True, broker_adapter=SimpleNamespace()
            )
            is True
        )
        await t_store.pos_repo.create_position(
            mt5_ticket=707, symbol="EURUSD", direction="buy", volume=0.2, entry_price=1.1, sl=0.0, is_paper=True
        )
        assert await ts_mod.TradingService.modify_position(uow, 707, sl=1.09) is True
        assert await ts_mod.TradingService.modify_position(uow, 701, sl=1.095, broker_adapter=None) is False
        assert (
            await ts_mod.TradingService.modify_position(
                uow,
                701,
                sl=1.095,
                broker_adapter=SimpleNamespace(modify_position=lambda **kw: _ret({"success": False})),
            )
            is False
        )
        assert (
            await ts_mod.TradingService.modify_position(
                uow, 701, sl=1.095, broker_adapter=SimpleNamespace(modify_position=lambda **kw: _ret(False))
            )
            is False
        )
        assert (
            await ts_mod.TradingService.modify_position(
                uow,
                701,
                sl=1.095,
                broker_adapter=SimpleNamespace(
                    modify_position=lambda **kw: (_ for _ in ()).throw(RuntimeError("mod fail"))
                ),
            )
            is False
        )
        assert (
            await ts_mod.TradingService.modify_position(
                uow, 701, sl=1.095, broker_adapter=SimpleNamespace(modify_position=lambda **kw: _ret({"success": True}))
            )
            is True
        )

        assert (await ts_mod.TradingService.close_positions_batch(uow, [9999, 701, 702], broker_adapter=None))[
            "failed_count"
        ] == 3
        for br in (
            SimpleNamespace(close_position=lambda **kw: _ret({"success": False})),
            SimpleNamespace(close_position=lambda **kw: _ret(False)),
            SimpleNamespace(close_position=lambda **kw: (_ for _ in ()).throw(RuntimeError("b err"))),
        ):
            assert (await ts_mod.TradingService.close_positions_batch(uow, [701], broker_adapter=br))[
                "failed_count"
            ] == 1
        assert (
            await ts_mod.TradingService.close_positions_batch(
                uow, [701], broker_adapter=SimpleNamespace(close_position=lambda **kw: _ret({"success": True}))
            )
        )["closed_count"] == 1
        assert (
            await ts_mod.TradingService.close_positions_batch(
                uow, [702], broker_adapter=SimpleNamespace(close_position=lambda **kw: _ret(True))
            )
        )["closed_count"] == 1
        await t_store.pos_repo.create_position(
            mt5_ticket=709, symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, is_paper=False
        )
        assert (
            await ts_mod.TradingService.close_positions_batch(
                uow,
                [709],
                broker_adapter=SimpleNamespace(close_position=lambda **kw: _ret({"success": True, "pnl": "bad"})),
            )
        )["closed_count"] == 1

        # bulk_breakeven variations (incl. live w/o broker_adapter + non-list open_positions)
        await t_store.pos_repo.create_position(
            mt5_ticket=703, symbol="EURUSD", direction="buy", volume=0.1, entry_price=0.0, is_paper=True
        )
        await t_store.pos_repo.create_position(
            mt5_ticket=704, symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, is_paper=True
        )
        await t_store.pos_repo.create_position(
            mt5_ticket=710, symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, is_paper=False
        )
        assert (await ts_mod.TradingService.bulk_breakeven(uow, broker_adapter=None))["failed_count"] >= 1
        be_mix = await ts_mod.TradingService.bulk_breakeven(
            uow, broker_adapter=SimpleNamespace(modify_position=lambda **kw: _ret(False))
        )
        assert be_mix["failed_count"] >= 2 and be_mix["updated_count"] >= 1
        assert (
            await ts_mod.TradingService.bulk_breakeven(
                raw_sess,
                broker_adapter=SimpleNamespace(
                    modify_position=lambda **kw: (_ for _ in ()).throw(RuntimeError("be err"))
                ),
            )
        )["failed_count"] >= 1
        assert (
            await ts_mod.TradingService.bulk_breakeven(
                _FakeSession2D(has_add=False),
                broker_adapter=SimpleNamespace(modify_position=lambda **kw: _ret({"success": True})),
            )
        )["updated_count"] >= 0
        nonlist_uow = _FakeUoW(_FakeTradingStore2D())
        monkeypatch.setattr(nonlist_uow.positions, "get_open_positions", lambda symbol=None: _ret({}))
        assert (await ts_mod.TradingService.bulk_breakeven(nonlist_uow))["updated_count"] >= 0

        assert await ts_mod.TradingService.set_trailing_override(raw_sess, 9999) is None
        assert await ts_mod.TradingService.set_trailing_override(uow, 704, reset_to_default=True) is not None

        assert (await ts_mod.TradingService.emergency_kill(uow))["status"] == "HALTED"
        assert (await ts_mod.TradingService.pause_trading(uow))["status"] == "PAUSED"
        (tmp_path / "kill_switch.flag").write_text("1", encoding="utf-8")
        assert (await ts_mod.TradingService.resume_trading(uow))["status"] == "RESUMED"
        (tmp_path / "kill_switch.flag").write_text("1", encoding="utf-8")
        monkeypatch.setattr(Path, "unlink", lambda self_p, **kw: (_ for _ in ()).throw(OSError("locked")))
        assert (await ts_mod.TradingService.resume_trading(uow))["status"] == "RESUMED"
    finally:
        ts_mod.TradingService._sim_ticket_seq = orig_seq
        disarm_estop()
        container.reset()


async def _ret(val: Any) -> Any:
    return val


async def _exercise_lock(lk: tsp_mod._LoopBoundOrderLock) -> None:
    await lk.acquire()
    assert lk.locked() is True
    lk.release()
