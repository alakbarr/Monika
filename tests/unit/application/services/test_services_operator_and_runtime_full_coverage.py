# ==============================================================================
# File: tests/unit/application/services/test_services_operator_and_runtime_full_coverage.py
# Description: Comprehensive coverage tests for Batch 2C application services.
# ==============================================================================

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace
from typing import Any, AsyncGenerator, Dict, List, Mapping, Optional

import pytest

from monika.application.services import acp_service as acp_mod
from monika.application.services import agent_runtime_service as art_mod
from monika.application.services import cli_runtime_service as cli_mod
from monika.application.services import config_management_service as cfg_mod
from monika.application.services import log_stream_service as log_mod
from monika.application.services import onboarding_service as onb_mod
from monika.application.services import pairing_service as pair_mod
from monika.application.services import session_history_service as sh_mod
from monika.application.services import topic_binding_service as tb_mod
from monika.application.services import webhook_signal_service as wh_mod
from monika.core.container import get_container


class _FakeTxSession:
    def __init__(self) -> None:
        self.closed = False

    async def commit(self) -> None:
        return None


class _FakeOperatorStore2C:
    def __init__(self) -> None:
        self.session = _FakeTxSession()
        self.activities: list[tuple[str, str, str]] = []
        self.pnl_rows: list[tuple[Optional[float], Optional[float]]] = []
        self.conversations: list[dict[str, object]] = []
        self.messages: list[dict[str, object]] = []
        self.tui_sessions: list[dict[str, object]] = []
        self.topic_bindings: dict[tuple[int, int], str] = {}
        self.raise_on_audit = False
        self.raise_on_repair = False
        self.raise_on_cost_cache = False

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
        return {"models": True}

    def get_storage_backend(self) -> object:
        return {"backend": True}

    def get_pty_manager(self) -> object:
        return {"pty": True}

    def run_storage_repair_ledger(self) -> None:
        if self.raise_on_repair:
            raise RuntimeError("repair boom")

    async def test_database_connectivity(self, db_url: str) -> Optional[str]:
        assert isinstance(db_url, str)
        return None if "ok" in db_url else "conn error"

    def probe_broker_terminal_connection(
        self, account: str, password: str, server: str, path: str
    ) -> dict[str, object]:
        return {"connected": True, "account": account}

    def detect_subscription_provider_flags(self, env: Optional[dict[str, str]] = None) -> dict[str, bool]:
        return {"gemini": True}

    def configure_llm_rate_limiters(self, settings: Mapping[str, object]) -> None:
        return None

    async def ensure_runtime_sidecars(self, settings: Mapping[str, object]) -> None:
        return None

    async def run_mcp_stdio(self, settings: Mapping[str, object]) -> None:
        return None

    def get_mcp_dispatcher_factory(self) -> object:
        return lambda: {"dispatcher": True}

    async def persist_kill_switch_activation(
        self, *, actor: str, reason: str, tx_opener: Optional[object] = None
    ) -> None:
        return None

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        return None

    async def set_system_config_value(self, key: str, value: str, *, description: str, tx: object) -> None:
        return None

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
        self.activities.append((category, description, actor))

    def invalidate_cost_tracker_cache(self) -> None:
        if self.raise_on_cost_cache:
            raise RuntimeError("cost cache boom")

    async def list_closed_paper_trade_pnl(self, *, tx: object) -> list[tuple[Optional[float], Optional[float]]]:
        return list(self.pnl_rows)

    async def record_config_update_audit(
        self,
        *,
        actor: str,
        reason: str,
        override_audit_note: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> None:
        if self.raise_on_audit:
            raise RuntimeError("audit boom")

    def create_webhook_nonce_store(self, db_path: object) -> object:
        return {"db_path": db_path}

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
        return 77

    async def list_conversation_sessions(
        self,
        *,
        source: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        return list(self.conversations)

    async def list_session_messages(
        self, *, session_id: str, limit: int = 100, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return list(self.messages)

    async def rename_conversation_session(
        self, *, session_id: str, title: str, tx_opener: Optional[object] = None
    ) -> bool:
        return True

    async def delete_conversation_session(
        self, *, session_id: str, tx_opener: Optional[object] = None
    ) -> dict[str, object]:
        return {"existed": True, "deleted_messages": 1}

    async def list_tui_active_sessions(
        self, *, limit: int = 5, tx_opener: Optional[object] = None
    ) -> list[dict[str, object]]:
        return list(self.tui_sessions)

    async def get_topic_binding_session_id(
        self, chat_id: int, topic_id: int, *, tx_opener: Optional[object] = None
    ) -> Optional[str]:
        return self.topic_bindings.get((chat_id, topic_id))

    async def create_or_update_topic_binding(
        self,
        chat_id: int,
        topic_id: int,
        topic_name: str,
        default_session_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> str:
        self.topic_bindings[(chat_id, topic_id)] = default_session_id
        return default_session_id

    async def delete_topic_binding(self, chat_id: int, topic_id: int, *, tx_opener: Optional[object] = None) -> None:
        self.topic_bindings.pop((chat_id, topic_id), None)

    async def list_topic_bindings(self, chat_id: int, *, tx_opener: Optional[object] = None) -> list[object]:
        return [val for (cid, _), val in self.topic_bindings.items() if cid == chat_id]


class _FakeCliStore2C:
    def __init__(self) -> None:
        self.context_summary: Optional[dict[str, object]] = {"tokens": 120}

    async def create_db_backup(self, settings: Mapping[str, object], *, force: bool = True) -> dict[str, object]:
        return {"backup": "ok", "force": force}

    async def inject_tui_steer(self, *, message: str, mode: str) -> None:
        return None

    async def list_cli_activity_logs(
        self,
        *,
        lines: int = 50,
        category: Optional[str] = None,
        severity: Optional[str] = None,
        after_id: Optional[int] = None,
    ) -> list[dict[str, object]]:
        return [{"id": 1, "category": category or "sys"}]

    async def list_tui_active_sessions_summary(self, *, limit: int = 5) -> list[dict[str, object]]:
        return [{"session_id": "cli_1"}]

    async def get_daemon_status_raw(self, *, tx: object) -> dict[str, object]:
        return {"cfg_map": {"mode": "paper"}, "current_equity": 10000.0, "daily_pnl": 50.0}

    async def fetch_tui_db_snapshot_data(self, *, tx: object) -> dict[str, object]:
        return {"open_count": 1}

    def get_context_tracker_summary(self) -> Optional[dict[str, object]]:
        return self.context_summary

    async def get_latest_benchmark_results(self, *, run_id: Optional[int] = None) -> dict[str, object]:
        return {"run_id": run_id or 1}

    async def list_benchmark_runs(self, *, limit: int = 15) -> list[dict[str, object]]:
        return [{"id": 1}]

    def get_auth_provider(self) -> object:
        return {"auth": True}


class _FakeNotificationPort:
    @property
    def notifier(self) -> Any:
        return self.create_notifier()

    async def send_info(self, message: str) -> Any:
        return SimpleNamespace(delivered=True)

    async def send_markdown(self, message: str) -> Any:
        return SimpleNamespace(delivered=True)

    async def send_warning(self, message: str) -> Any:
        return SimpleNamespace(delivered=True)

    async def send_critical(self, message: str) -> Any:
        return SimpleNamespace(delivered=True)

    async def send_proposal(self, message: str, *, analysis_id: Optional[int] = None) -> Any:
        return SimpleNamespace(delivered=True)

    async def send_cycle_summary(self, summary: Mapping[str, object]) -> Any:
        return SimpleNamespace(delivered=True)

    async def flush_outbox(self) -> int:
        return 0

    def create_notifier(self) -> Any:
        return SimpleNamespace(kind="notifier")

    def get_notifier_factory(self) -> object:
        return lambda: {"notifier_cls": True}


class _FakeModelProviderPort:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def resolve_client_for_role(self, task_role: str, settings: Optional[Mapping[str, object]] = None) -> Any:
        if self.fail:
            raise RuntimeError("provider fail")
        return SimpleNamespace(model_name=f"m-{task_role}", provider_name="gemini", model=f"m-{task_role}")

    def resolve_client_with_fallback(self, task_role: str, settings: Optional[Mapping[str, object]] = None) -> Any:
        return self.resolve_client_for_role(task_role, settings)

    def create_client(self, provider: str, model: str, settings: Optional[Mapping[str, object]] = None) -> Any:
        return SimpleNamespace(model_name=model, provider_name=provider, model=model)

    def get_model_capabilities(self, model: str, *, provider: str = "") -> Any:
        return SimpleNamespace(provider=provider, model=model, context_window=32000, max_output_tokens=4096)

    def list_candidate_models(
        self, settings: Optional[Mapping[str, object]] = None, *, tier: Optional[str] = None
    ) -> list[str]:
        return ["m-default"]

    async def generate_structured_with_repair(
        self,
        task_role: str,
        prompt: str,
        *,
        system_prompt: str = "",
        required_fields: Optional[list[str]] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Any:
        return SimpleNamespace(succeeded=True, parsed={}, raw_text="{}")

    def resolve_voice_client_and_keys(self, settings: Mapping[str, object]) -> dict[str, object]:
        return {"client": None, "keys": []}


class _FakeExecutionOrderStore2C:
    @asynccontextmanager
    async def open_transaction(self) -> AsyncGenerator[object, None]:
        yield _FakeTxSession()

    @asynccontextmanager
    async def acquire_advisory_lock(self, key: str, *, tx: Optional[object] = None) -> AsyncGenerator[bool, None]:
        yield True

    def add_record(self, record: object, *, tx: Optional[object] = None) -> None:
        return None

    async def flush_tx(self, *, tx: Optional[object] = None) -> None:
        return None

    async def commit_tx(self, *, tx: Optional[object] = None, label: Optional[str] = None) -> None:
        return None

    async def rollback_tx(self, *, tx: Optional[object] = None) -> None:
        return None

    async def find_open_symbol_conflict(self, **kw: Any) -> Optional[object]:
        return None

    async def count_open_positions(self, **kw: Any) -> int:
        return 0

    async def get_latest_m15_close(self, symbol: str, **kw: Any) -> Optional[tuple[float, datetime]]:
        return None

    async def get_analysis_by_id(self, analysis_id: int, **kw: Any) -> Optional[object]:
        return None

    async def get_brief_summary(self, brief_id: int, **kw: Any) -> Optional[object]:
        return None

    async def get_paper_trade_counts(self, **kw: Any) -> Any:
        return SimpleNamespace(total=0, closed=0, wins=0)

    async def has_position_for_analysis(self, analysis_id: int, **kw: Any) -> bool:
        return False

    async def find_high_impact_events(self, currencies: Any, **kw: Any) -> list[Any]:
        return []

    async def get_latest_vix_close(self, **kw: Any) -> Optional[float]:
        return None

    async def list_open_strategy_symbols(self, strategy_id: str, **kw: Any) -> list[str]:
        return []

    async def get_config_value(self, key: str, **kw: Any) -> Optional[str]:
        return None

    async def upsert_config_value(self, key: str, value: str, **kw: Any) -> None:
        return None

    async def count_active_exposure(self, **kw: Any) -> tuple[int, int]:
        return (0, 0)

    async def mark_position_orphan_by_ticket(self, broker_ticket: int, **kw: Any) -> bool:
        return True

    async def create_position_record(self, fields: Mapping[str, object], **kw: Any) -> Optional[int]:
        return 1

    async def get_latest_h1_atr(self, symbol: str, **kw: Any) -> Optional[float]:
        return None

    async def create_trade_plan_with_legs(self, plan_fields: Any, legs_fields: Any, **kw: Any) -> Optional[int]:
        return 1

    async def save_executed_position(self, **kw: Any) -> Optional[int]:
        return 1

    async def log_execution_result(self, **kw: Any) -> None:
        return None

    async def emit_order_event(self, **kw: Any) -> None:
        return None

    async def record_slave_order_log(self, **kw: Any) -> None:
        return None

    async def get_recent_executed_analysis_ids(self, **kw: Any) -> list[int]:
        return []


@pytest.mark.asyncio
async def test_topic_session_cli_runtime_services_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    op_store = _FakeOperatorStore2C()
    cli_store = _FakeCliStore2C()
    container.register_instance("service_operator_store", op_store)
    container.register_instance("service_cli_store", cli_store)
    container.register_instance("notification_port", _FakeNotificationPort())

    try:
        tm = tb_mod.TopicManager()
        assert await tm.get_session_for_topic(100, None) is None
        assert await tm.create_topic_session(100, None) == "tg_chat_100"
        sid = await tm.create_topic_session(100, 5, "News")
        assert sid == "tg_topic_100_5"
        assert await tm.get_session_for_topic(100, 5) == sid
        assert await tm.list_topics_for_chat(100) == [sid]
        await tm.cleanup_deleted_topic(100, 5)
        assert await tm.get_session_for_topic(100, 5) is None

        op_store.conversations = [
            {"uid": "dash_1", "message_count": 3, "latest_message": "hi"},
            {"uid": "cli_2", "message_count": 2, "latest_message": "cmd"},
            {"uid": "tg_3", "message_count": 1, "latest_message": "alert"},
        ]
        op_store.messages = [{"role": "user", "content": "hello"}]
        op_store.tui_sessions = [{"uid": "cli_2"}]
        listed = await sh_mod.SessionHistoryService.list_sessions()
        assert [row["source"] for row in listed] == ["dashboard", "cli", "telegram"]
        assert len(await sh_mod.SessionHistoryService.get_session_messages(session_id="cli_2")) == 1
        assert len(await sh_mod.SessionHistoryService.list_tui_active_sessions()) == 1

        from monika.application.services.portfolio_service import PortfolioService
        from monika.application.services.trading_service import TradingService

        async def _fake_open_pos(session: Any, *, is_paper: bool = False) -> list[Any]:
            return [SimpleNamespace(is_paper=is_paper)]

        async def _fake_noop_pause(session: Any, **kw: Any) -> None:
            return None

        monkeypatch.setattr(PortfolioService, "get_open_positions", staticmethod(_fake_open_pos))
        monkeypatch.setattr(
            TradingService, "pause_trading", classmethod(lambda cls, *a, **kw: _fake_noop_pause(*a, **kw))
        )
        monkeypatch.setattr(
            TradingService, "emergency_kill", classmethod(lambda cls, *a, **kw: _fake_noop_pause(*a, **kw))
        )
        monkeypatch.setattr(
            TradingService, "resume_trading", classmethod(lambda cls, *a, **kw: _fake_noop_pause(*a, **kw))
        )

        assert (await cli_mod.CliRuntimeService.create_db_backup({}))["backup"] == "ok"
        await cli_mod.CliRuntimeService.log_activity("sys", "started")
        await cli_mod.CliRuntimeService.inject_tui_steer("check", "normal")
        assert len(await cli_mod.CliRuntimeService.get_cli_sessions(source="all")) == 3
        assert len(await cli_mod.CliRuntimeService.get_cli_sessions(source="cli")) == 3
        assert len(await cli_mod.CliRuntimeService.get_cli_logs()) == 1
        assert len(await cli_mod.CliRuntimeService.get_tui_active_sessions_summary()) == 1
        snap = await cli_mod.CliRuntimeService.get_daemon_status_snapshot()
        assert snap["current_equity"] == 10000.0
        assert cli_mod.CliRuntimeService.get_context_tracker_summary() == {"tokens": 120}
        cli_store.context_summary = None
        assert cli_mod.CliRuntimeService.get_context_tracker_summary() is None
        assert (await cli_mod.CliRuntimeService.get_latest_benchmark_results())["run_id"] == 1
        assert len(await cli_mod.CliRuntimeService.get_benchmark_runs()) == 1
        assert cli_mod.CliRuntimeService.get_auth_module() == {"auth": True}
        assert cli_mod.CliRuntimeService.get_telegram_notifier_class()() == {"notifier_cls": True}

        monkeypatch.setattr(
            cli_mod,
            "resolve_shared_risk_gate",
            lambda settings: SimpleNamespace(get_current_scorecard=lambda s: _async_val(["sc"])),
        )
        assert (await cli_mod.CliRuntimeService.get_tui_db_snapshot({}))["scorecard"] == ["sc"]
        monkeypatch.setattr(
            cli_mod, "resolve_shared_risk_gate", lambda settings: (_ for _ in ()).throw(RuntimeError("gate err"))
        )
        assert (await cli_mod.CliRuntimeService.get_tui_db_snapshot({}))["scorecard"] == []

        passed, _ = await cli_mod.CliRuntimeService.check_paper_graduation({})
        assert passed is False
        await cli_mod.CliRuntimeService.pause_trading(reason="maintenance")
        await cli_mod.CliRuntimeService.emergency_kill(reason="emergency")
        await cli_mod.CliRuntimeService.resume_trading()
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_webhook_signal_service_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    op_store = _FakeOperatorStore2C()
    container.register_instance("service_operator_store", op_store)

    try:
        assert wh_mod.create_webhook_nonce_store(tmp_path / "nonce.db") == {"db_path": tmp_path / "nonce.db"}

        monkeypatch.setattr(
            "monika.core.config.settings.load_settings",
            lambda: {"trading": {"webhook_execution_mode": "intel_only"}},
        )
        events: list[tuple[str, dict[str, Any]]] = []
        sent_props: list[str] = []

        class _Notifier:
            async def send_proposal(self, msg: str) -> None:
                sent_props.append(msg)

            async def send_info(self, msg: str) -> None:
                sent_props.append(msg)

        svc_default = wh_mod.WebhookSignalService(
            notifier_getter=lambda: _Notifier(), broadcaster=lambda e, d: events.append((e, d))
        )
        intel_res = await svc_default.handle_trade_signal({"symbol": "eurusd", "direction": "buy"}, {})
        assert intel_res["status"] == "intel_recorded" and events[-1][0] == "webhook_signal"

        with pytest.raises(ValueError):
            await svc_default.handle_trade_signal({"symbol": "", "direction": "HOLD"}, {})

        monkeypatch.setattr(
            "monika.application.analysis.event_broadcaster.emit_analysis_event_async",
            lambda e, d: _async_val(None),
        )
        svc_prop_notifier = wh_mod.WebhookSignalService(
            settings_getter=lambda: {"trading": "invalid", "paper_trading": "bad"},
            notifier_getter=lambda: _Notifier(),
            broadcaster=lambda e, d: None,
        )
        assert (await svc_prop_notifier.handle_trade_signal({"symbol": "EURUSD", "direction": "BUY"}, {}))[
            "status"
        ] == "pending_approval"

        svc_async = wh_mod.WebhookSignalService(
            settings_getter=lambda: {"trading": "invalid", "paper_trading": {"enabled": False}},
            notifier_getter=lambda: SimpleNamespace(
                send_info=lambda m: (_ for _ in ()).throw(RuntimeError("notify fail"))
            ),
        )
        prop_res = await svc_async.handle_trade_signal(
            {"symbol": "GBPUSD", "direction": "SELL", "price": 1.25, "sl": 1.26, "tp": 1.23}, {}
        )
        assert prop_res["status"] == "pending_approval"

        async def _boom_broadcast(e: str, d: dict[str, Any]) -> None:
            raise RuntimeError("bc fail")

        monkeypatch.setattr("monika.application.analysis.event_broadcaster.emit_analysis_event_async", _boom_broadcast)
        closed_tickets: list[int] = []

        class _FakeTradingCls:
            @staticmethod
            async def close_position(session: Any, *, ticket: int, actor: str) -> bool:
                closed_tickets.append(ticket)
                return True

        svc_close = wh_mod.WebhookSignalService(
            settings_getter=lambda: {"trading": {"webhook_allow_close_position": True}},
            broadcaster=lambda e, d: _async_val(None),
            notifier_getter=lambda: SimpleNamespace(),
            trading_service_cls=_FakeTradingCls,
        )
        close_res = await svc_close.handle_close_signal({"symbol": "EURUSD", "raw_payload": {"ticket": 99}}, {})
        assert close_res["status"] == "closed" and closed_tickets == [99]

        from monika.application.services.trading_service import TradingService

        monkeypatch.setattr(TradingService, "close_position", classmethod(lambda cls, *a, **kw: _async_val(False)))
        svc_close_default = wh_mod.WebhookSignalService(
            settings_getter=lambda: {"trading": {"webhook_allow_close_position": True}},
            broadcaster=lambda e, d: None,
        )
        adv_res = await svc_close_default.handle_close_signal({"symbol": "XAUUSD", "ticket": 55}, {})
        assert adv_res["status"] == "advisory"

        svc_no_close = wh_mod.WebhookSignalService(settings_getter=lambda: "not-a-dict")
        assert (await svc_no_close.handle_close_signal({}, {}))["executed"] is False

        assert (await svc_no_close.handle_generic_event({"event_type": "trade_signal"}, {}))["status"] == "delegated"
        gen = await svc_no_close.handle_generic_event({"type": "heartbeat", "ok": True}, {})
        assert gen == {"status": "logged", "event_type": "heartbeat"}

        registered: dict[str, Any] = {}
        svc_no_close.register_with_router(SimpleNamespace(register_handler=lambda k, fn: registered.__setitem__(k, fn)))
        assert set(registered) == {"trade_signal", "close_signal", "*"}
    finally:
        container.reset()


def test_pairing_service_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pair_mod.reset_pairing_manager()
    try:
        store_file = tmp_path / "nested" / "paired.json"
        mgr = pair_mod.get_pairing_manager(str(store_file))
        assert not mgr.is_user_paired("telegram", "1")
        assert mgr.get_paired_user("telegram", "1") is None
        assert mgr.unpair_user("telegram", "1") is False

        # Simulate POSIX chmod path cleanly
        chmod_calls: list[tuple[Path, int]] = []
        posix_os = SimpleNamespace(
            name="posix",
            chmod=lambda p, mode: chmod_calls.append((Path(p), mode)),
            path=os.path,
            makedirs=os.makedirs,
            replace=os.replace,
        )
        monkeypatch.setattr(pair_mod, "os", posix_os)
        msg1, otp1 = mgr.create_pairing_request("telegram", "u1", username="alice", ttl_seconds=60)
        assert otp1 and chmod_calls and chmod_calls[0][1] == 0o600
        assert "already pending" in mgr.create_pairing_request("telegram", "u1")[0].lower()

        # Expired verification
        assert "no active pairing request" in mgr.verify_pairing_code("telegram", "nobody", "1234")[1].lower()
        msg_exp, _ = mgr.create_pairing_request("discord", "u2", ttl_seconds=-10)
        assert msg_exp
        assert "expired" in mgr.verify_pairing_code("discord", "u2", "AAAA-BBBB")[1].lower()

        # Wrong attempts triggering lockout, then attempting during lockout
        assert not mgr.verify_pairing_code("telegram", "u1", "WRONG")[0]
        assert not mgr.verify_pairing_code("telegram", "u1", "WRONG")[0]
        ok_last, msg_last = mgr.verify_pairing_code("telegram", "u1", "WRONG")
        assert ok_last is False and "maximum attempts exceeded" in msg_last.lower()
        assert "temporarily locked" in mgr.create_pairing_request("telegram", "u1")[0].lower()
        assert "temporarily locked" in mgr.verify_pairing_code("telegram", "u1", otp1)[1].lower()

        # Expired lockout + existing non-expired request past 30s cooldown with attempts == 0
        now_box = [1_700_000_000.0]
        monkeypatch.setattr(pair_mod.time, "time", lambda: now_box[0])
        mgr_time = pair_mod.PairingManager(str(tmp_path / "timed" / "paired.json"))
        _, _ = mgr_time.create_pairing_request("telegram", "utime", ttl_seconds=300)
        now_box[0] += 35.0
        _, otp_renewed = mgr_time.create_pairing_request("telegram", "utime", ttl_seconds=300)
        assert otp_renewed
        for _ in range(3):
            mgr_time.verify_pairing_code("telegram", "utime", "NOPE")
        now_box[0] += 4000.0
        _, otp_unlocked = mgr_time.create_pairing_request("telegram", "utime", ttl_seconds=300)
        assert otp_unlocked

        # Pair valid user & trigger OOB challenge write error + _save_store OSError
        oob_dir = tmp_path / "oob_err" / "pairing_challenge.txt"
        oob_dir.mkdir(parents=True)
        mgr_err = pair_mod.PairingManager(str(tmp_path / "oob_err" / "paired.json"))
        _, otp2 = mgr_err.create_pairing_request("telegram", "u2")
        monkeypatch.setattr(posix_os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError("disk full")))
        ok2, _ = mgr_err.verify_pairing_code("telegram", "u2", otp2)
        assert ok2 is True
        monkeypatch.setattr(posix_os, "replace", os.replace)

        # Normal save + reload corrupt + list_paired_users filtered & unfiltered
        mgr_good = pair_mod.PairingManager(str(store_file))
        _, otp3 = mgr_good.create_pairing_request("telegram", "u3", username="bob")
        assert mgr_good.verify_pairing_code("telegram", "u3", otp3)[0] is True
        _, otp4 = mgr_good.create_pairing_request("slack", "u4")
        assert mgr_good.verify_pairing_code("slack", "u4", otp4)[0] is True
        assert len(mgr_good.list_paired_users()) == 2
        assert [u.user_id for u in mgr_good.list_paired_users(platform="telegram")] == ["u3"]
        assert mgr_good.unpair_user("slack", "u4") is True

        # Reload existing file + corrupt JSON file
        mgr_reload = pair_mod.PairingManager(str(store_file))
        assert mgr_reload.is_user_paired("telegram", "u3") is True
        corrupt_path = tmp_path / "corrupt.json"
        corrupt_path.write_text("{bad json", encoding="utf-8")
        pair_mod.PairingManager(str(corrupt_path))
    finally:
        pair_mod.reset_pairing_manager()


@pytest.mark.asyncio
async def test_log_stream_service_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    logs_dir = tmp_path / "logs"
    outside_file = tmp_path / "secret.log"
    outside_file.write_text("outside", encoding="utf-8")

    assert log_mod.parse_log_line_level("2026 [ERROR] boom") == "ERROR"
    assert log_mod.parse_log_line_level("2026 WARN slow") == "WARN"
    assert log_mod.parse_log_line_level("2026 - DEBUG - trace") == "DEBUG"
    assert log_mod.parse_log_line_level("plain line") == "INFO"

    assert log_mod.LogStreamService.list_available_logs(allowed_dir=logs_dir) == []
    logs_dir.mkdir()
    assert (await log_mod.LogStreamService.read_recent_lines(allowed_dir=logs_dir))["lines"] == []

    (logs_dir / "aaa_ignored.py").write_text("# ignored\n", encoding="utf-8")
    custom_txt = logs_dir / "custom.txt"
    custom_txt.write_text("[INFO] hello\n", encoding="utf-8")
    assert log_mod.LogStreamService.create_streamer(allowed_dir=logs_dir).log_path == custom_txt.resolve()

    inside_link = logs_dir / "alias.log"
    inside_link.symlink_to(custom_txt)
    assert log_mod.resolve_safe_log_path("alias.log", allowed_dir=logs_dir) == custom_txt.resolve()

    escape_link = logs_dir / "escape.log"
    escape_link.symlink_to(outside_file)
    with pytest.raises(PermissionError):
        log_mod.resolve_safe_log_path("escape.log", allowed_dir=logs_dir)
    with pytest.raises(PermissionError):
        log_mod.resolve_safe_log_path("../escape.log", allowed_dir=logs_dir)
    with pytest.raises(PermissionError):
        log_mod.resolve_safe_log_path(str(outside_file), allowed_dir=logs_dir)
    with pytest.raises(ValueError):
        log_mod.resolve_safe_log_path("bad.py", allowed_dir=logs_dir)

    sub_log = logs_dir / "sub" / "worker.log"
    sub_log.parent.mkdir()
    sub_log.write_text("[DEBUG] skip\n[ERROR] keep\n", encoding="utf-8")
    assert log_mod.resolve_safe_log_path("sub/worker.log", allowed_dir=logs_dir) == sub_log.resolve()

    with pytest.raises(PermissionError):
        log_mod.LogStreamer(Path("../evil.log"), enforce_logs_dir=False)
    with pytest.raises(ValueError):
        log_mod.LogStreamer(logs_dir / "bad.json", enforce_logs_dir=False)
    free_streamer = log_mod.LogStreamer(sub_log, min_level="WARNING", enforce_logs_dir=False)
    assert free_streamer.should_emit("[ERROR] e") is True and free_streamer.should_emit("[DEBUG] d") is False

    monika_log = logs_dir / "monika.log"
    long_err = "[ERROR] " + ("X" * 4200)
    monika_log.write_text(f"[DEBUG] low\n{long_err}\n", encoding="utf-8")
    recent = await log_mod.LogStreamService.read_recent_lines(min_level="WARNING", allowed_dir=logs_dir)
    assert recent["count"] == 1 and str(recent["lines"][0]["line"]).endswith("...[truncated]")
    recent_named = await log_mod.LogStreamService.read_recent_lines(filename="sub/worker.log", allowed_dir=logs_dir)
    assert recent_named["file"] == "worker.log"

    # Live tail: missing initially -> created & appended -> truncated -> stopped + CancelledError
    tail_target = logs_dir / "stream.log"
    streamer = log_mod.LogStreamService.create_streamer(filename="stream.log", min_level="INFO", allowed_dir=logs_dir)

    async def _collect_until_truncated() -> list[str]:
        collected: list[str] = []
        gen = streamer.tail(poll_interval_seconds=0.02, max_lines_per_tick=10)

        async def _driver() -> None:
            await asyncio.sleep(0.05)
            tail_target.write_text("[DEBUG] quiet\n[INFO] one\n", encoding="utf-8")
            while len(collected) < 1:
                await asyncio.sleep(0.01)
            with open(tail_target, "a", encoding="utf-8") as fh:
                fh.write("[ERROR] two\n")
            while len(collected) < 2:
                await asyncio.sleep(0.01)
            # Truncate smaller to hit current_size < position
            tail_target.write_text("[INFO] three\n", encoding="utf-8")
            while len(collected) < 3:
                await asyncio.sleep(0.01)
            streamer.stop()

        drv = asyncio.create_task(_driver())
        async for line in gen:
            collected.append(line)
        await drv
        return collected

    tailed = await asyncio.wait_for(_collect_until_truncated(), timeout=5.0)
    assert tailed == ["[INFO] one", "[ERROR] two", "[INFO] three"]

    # Second short tail on existing file with max_lines_per_tick=1 (covers _init_stat existing & cap stop)
    s_cap = log_mod.LogStreamService.create_streamer(filename="stream.log", min_level="INFO", allowed_dir=logs_dir)
    cap_lines: list[str] = []

    async def _cap_run() -> None:
        async def _append_two() -> None:
            await asyncio.sleep(0.03)
            with open(tail_target, "a", encoding="utf-8") as fh:
                fh.write("[INFO] cap1\n[INFO] cap2\n")

        t_app = asyncio.create_task(_append_two())
        async for ln in s_cap.tail(poll_interval_seconds=0.02, max_lines_per_tick=1):
            cap_lines.append(ln)
            if len(cap_lines) >= 2:
                s_cap.stop()
        await t_app

    await asyncio.wait_for(_cap_run(), timeout=5.0)
    assert cap_lines == ["[INFO] cap1", "[INFO] cap2"]

    # Trigger OSError on open("r") inside tail read chunk (lines 156-157) + CancelledError on tail
    import builtins as _builtins

    bad_read_log = logs_dir / "bad_read.log"
    orig_open = _builtins.open

    def _err_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        mode = str(args[0]) if args else str(kwargs.get("mode", "r"))
        if Path(file) == bad_read_log.resolve() and "r" in mode:
            raise OSError("cannot open")
        return orig_open(file, *args, **kwargs)

    s_err_read = log_mod.LogStreamer(bad_read_log, allowed_dir=logs_dir)
    monkeypatch.setattr(_builtins, "open", _err_open)
    gen_err = s_err_read.tail(poll_interval_seconds=0.02)
    t_cancel = asyncio.create_task(gen_err.__anext__())
    await asyncio.sleep(0.03)
    bad_read_log.write_text("[INFO] grew\n", encoding="utf-8")
    await asyncio.sleep(0.05)
    t_cancel.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_cancel
    monkeypatch.setattr(_builtins, "open", orig_open)

    # Stat OSError on tail start + chunk read
    stat_calls = 0
    orig_stat = Path.stat
    resolved_tail = tail_target.resolve()

    def _flaky_stat(self_p: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal stat_calls
        if self_p == resolved_tail:
            stat_calls += 1
            if stat_calls <= 2:
                raise OSError("stat fail")
        return orig_stat(self_p, *args, **kwargs)

    monkeypatch.setattr(log_mod.Path, "stat", _flaky_stat)
    s_stat = log_mod.LogStreamer(tail_target, allowed_dir=logs_dir)
    gen2 = s_stat.tail(poll_interval_seconds=0.02)
    t_wait = asyncio.create_task(gen2.__anext__())
    await asyncio.sleep(0.05)
    t_wait.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_wait

    # Deterministic cancellation while tail is asleep inside asyncio.sleep(5.0)
    monkeypatch.setattr(log_mod.Path, "stat", orig_stat)
    s_det = log_mod.LogStreamer(tail_target, allowed_dir=logs_dir)
    t_det = asyncio.create_task(s_det.tail(poll_interval_seconds=5.0).__anext__())
    await asyncio.sleep(0.03)
    t_det.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_det


@pytest.mark.asyncio
async def test_config_management_and_onboarding_services_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = get_container()
    op_store = _FakeOperatorStore2C()
    container.register_instance("service_operator_store", op_store)
    container.register_instance("notification_port", _FakeNotificationPort())
    cfg_mod.ConfigManagementService._write_lock = None

    try:
        # is_paper_mode_enabled matrix
        assert cfg_mod.is_paper_mode_enabled(None) is True
        assert cfg_mod.is_paper_mode_enabled({"paper_trading": False}) is False
        assert cfg_mod.is_paper_mode_enabled({"paper_trading": {"enabled": True}}) is True
        assert cfg_mod.is_paper_mode_enabled({"trading": {"paper_trading": False}}) is False
        assert cfg_mod.is_paper_mode_enabled({"trading": {"paper_trading": {"enabled": None}}}) is True

        # reload_runtime_components error + happy paths
        from monika.application.analysis.strategies.registry import StrategyRegistry
        from monika.core.config.config_manager import ConfigManager

        runtime_cfg: dict[str, Any] = {"a": 1}
        merged_cfg: dict[str, Any] = {"a": 2}
        monkeypatch.setattr(
            ConfigManager, "get_instance", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("cm boom")))
        )
        monkeypatch.setattr(
            StrategyRegistry,
            "invalidate_tier_cache",
            classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("sr boom"))),
        )
        op_store.raise_on_cost_cache = True
        assert (
            cfg_mod.ConfigManagementService.reload_runtime_components(
                merged_cfg,
                risk_parameter_reloader=SimpleNamespace(
                    check_and_reload=lambda: (_ for _ in ()).throw(RuntimeError("rel"))
                ),
                risk_gate=SimpleNamespace(update_parameters=lambda s: (_ for _ in ()).throw(RuntimeError("rg"))),
                runtime_settings=runtime_cfg,
            )
            is True
        )
        assert runtime_cfg == merged_cfg
        op_store.raise_on_cost_cache = False
        monkeypatch.setattr(
            ConfigManager,
            "get_instance",
            classmethod(lambda cls: SimpleNamespace(check_for_updates=lambda: True)),
        )
        monkeypatch.setattr(StrategyRegistry, "invalidate_tier_cache", classmethod(lambda cls: None))
        assert (
            cfg_mod.ConfigManagementService.reload_runtime_components(
                merged_cfg,
                risk_parameter_reloader=SimpleNamespace(check_and_reload=lambda: True),
                risk_gate=SimpleNamespace(update_parameters=lambda s: None),
                runtime_settings=merged_cfg,
            )
            is True
        )

        # check_paper_graduation pass & fail
        op_store.pnl_rows = [(10.0, None), (-5.0, 2.0)]
        g_pass = await cfg_mod.ConfigManagementService.check_paper_graduation(
            op_store.session,
            {"trading": {"min_paper_trades_before_live": 2, "min_paper_win_rate_pct": 50.0}},
        )
        assert g_pass.passed is True

        settings_file = tmp_path / "settings.yaml"
        monkeypatch.setattr(cfg_mod, "validate_config", lambda s: None)
        monkeypatch.setattr(
            cfg_mod.AtomicConfigWriter,
            "write",
            staticmethod(
                lambda p, d, create_backup=False: Path(p).write_text(
                    "paper_trading:\n  enabled: true\n", encoding="utf-8"
                )
            ),
        )
        monkeypatch.setattr("monika.core.config.settings.save_lkg_good_backup", lambda p: None)

        # Initial write when file missing + backup rotation pruning (> MAX_BACKUP_FILES) + unlink error
        for i in range(cfg_mod.MAX_BACKUP_FILES + 2):
            (tmp_path / f"settings.yaml.20260101_0000{i:02d}.bak").write_text("bak", encoding="utf-8")

        orig_unlink = Path.unlink

        def _err_unlink(self_p: Path, *args: Any, **kwargs: Any) -> None:
            if ".bak" in self_p.name:
                raise OSError("locked")
            orig_unlink(self_p, *args, **kwargs)

        monkeypatch.setattr(cfg_mod.Path, "unlink", _err_unlink)
        res1 = await cfg_mod.ConfigManagementService.update_settings(
            settings_path=settings_file,
            incoming_settings={"paper_trading": {"enabled": True}, "secret": "s1", "items": ["k1"]},
        )
        assert res1["paper_trading_enabled"] is True
        monkeypatch.setattr(cfg_mod.Path, "unlink", orig_unlink)

        # Non-dict YAML reload returns {} + orphaned masked secret raises ValueError
        with pytest.raises(ValueError, match="masked placeholder"):
            settings_file.write_text(
                "paper_trading: true\ntrading:\n  paper_trading: false\nitems:\n  - a\n", encoding="utf-8"
            )
            await cfg_mod.ConfigManagementService.update_settings(
                settings_path=settings_file,
                incoming_settings={"items": ["a", "********"]},
            )
        # Non-dict YAML file returns {} + additional _extract / _sync branches
        settings_file.write_text("- item\n", encoding="utf-8")
        await cfg_mod.ConfigManagementService.update_settings(
            settings_path=settings_file,
            incoming_settings={"other": 1},
        )
        await cfg_mod.ConfigManagementService.update_settings(
            settings_path=settings_file,
            incoming_settings={"trading": {"paper_trading": {}}},
        )
        await cfg_mod.ConfigManagementService.update_settings(
            settings_path=settings_file,
            incoming_settings={"paper_trading": True, "trading": "not-dict"},
        )
        await cfg_mod.ConfigManagementService.update_settings(
            settings_path=settings_file,
            incoming_settings={"paper_trading": {}, "trading": {"paper_trading": {"enabled": True}}},
        )

        # Paper graduation gate passed & blocked & override + audit log warning
        settings_file.write_text(
            "paper_trading:\n  enabled: true\nsecret: real_sec\nitems:\n  - b1\n", encoding="utf-8"
        )
        op_store.pnl_rows = [(10.0, None)] * 50
        res_grad_pass = await cfg_mod.ConfigManagementService.set_trading_mode(settings_path=settings_file, mode="live")
        assert res_grad_pass["paper_trading_enabled"] is False

        settings_file.write_text(
            "paper_trading:\n  enabled: true\nsecret: real_sec\nitems:\n  - b1\n", encoding="utf-8"
        )
        op_store.pnl_rows = []
        with pytest.raises(cfg_mod.PaperGraduationGateError):
            await cfg_mod.ConfigManagementService.set_trading_mode(
                settings_path=settings_file, mode="live", force_graduation_override=True, override_reason="bad"
            )
        with pytest.raises(ValueError):
            await cfg_mod.ConfigManagementService.set_trading_mode(settings_path=settings_file, mode="invalid")

        op_store.raise_on_audit = True
        live_res = await cfg_mod.ConfigManagementService.update_settings(
            settings_path=settings_file,
            incoming_settings={
                "paper_trading": False,
                "trading": {"paper_trading": False},
                "secret": "********",
                "items": ["********", "extra"],
            },
            force_graduation_override=True,
            override_reason="Verified paper run externally",
        )
        assert live_res["paper_trading_enabled"] is False
        op_store.raise_on_audit = False

        # OnboardingService thin wrappers + recovery + alembic + web setup
        assert onb_mod.OnboardingService.get_session() is not None
        assert [s async for s in onb_mod.OnboardingService.get_db()] == [op_store.session]
        assert onb_mod.OnboardingService.get_async_session_factory() is not None
        assert onb_mod.OnboardingService.get_write_session() is not None
        await onb_mod.OnboardingService.close_db()
        assert onb_mod.OnboardingService.get_database_models() == {"models": True}
        assert onb_mod.OnboardingService.get_pty_bridge_manager() == {"pty": True}
        assert onb_mod.OnboardingService.get_database_module() == {"backend": True}
        assert "sqlite+aiosqlite" in onb_mod.OnboardingService.build_sqlite_url(tmp_path / "a.db")
        assert await onb_mod.OnboardingService.test_database_connectivity("sqlite:///ok.db") is None
        assert onb_mod.OnboardingService.probe_mt5_connection("1", "p", "s", "x")["connected"] is True
        onb_mod.OnboardingService.configure_daemon_rate_limiters({})
        onb_mod.OnboardingService.configure_alembic_logging()
        await onb_mod.OnboardingService.ensure_daemon_sidecars({})
        monkeypatch.setattr(onb_mod, "ensure_infra_ports_registered", lambda s: None)
        await onb_mod.OnboardingService.run_mcp_stdio({})
        assert onb_mod.OnboardingService.get_mcp_dispatcher_class()() == {"dispatcher": True}
        assert onb_mod.OnboardingService.create_telegram_notifier().kind == "notifier"

        class _FakeAgent:
            def __init__(self, **kw: Any) -> None:
                self.kw = kw

        monkeypatch.setattr("monika.application.main.TradingAgent", _FakeAgent)
        assert (
            onb_mod.OnboardingService.build_trading_agent(settings={}, dry_run=True, container=container).kw["dry_run"]
            is True
        )
        monkeypatch.setattr("monika.application.agent.startup_checks.run_startup_checks", lambda s: _async_val(True))
        assert await onb_mod.OnboardingService.run_startup_checks({}) is True

        monkeypatch.setattr(
            "monika.application.agent.harness.turn_journal.get_turn_journal",
            lambda: SimpleNamespace(recover_pending_journals=lambda: {"recovered": 0}),
        )
        await onb_mod.OnboardingService.run_dashboard_startup_recovery()
        op_store.raise_on_repair = True
        await onb_mod.OnboardingService.run_dashboard_startup_recovery()
        op_store.raise_on_repair = False

        async def _fake_subproc_ok(*a: Any, **kw: Any) -> Any:
            return SimpleNamespace(returncode=0, communicate=lambda: _async_val((b"done", b"")))

        async def _fake_subproc_fail(*a: Any, **kw: Any) -> Any:
            return SimpleNamespace(returncode=2, communicate=lambda: _async_val((b"", b"bad migration")))

        monkeypatch.setattr(onb_mod.asyncio, "create_subprocess_exec", _fake_subproc_ok)
        assert await onb_mod.OnboardingService.run_alembic_upgrade(tmp_path) == (True, "done")
        monkeypatch.setattr(onb_mod.asyncio, "create_subprocess_exec", _fake_subproc_fail)
        assert await onb_mod.OnboardingService.run_alembic_upgrade() == (False, "bad migration")
        monkeypatch.setattr(
            onb_mod.asyncio, "create_subprocess_exec", lambda *a, **kw: (_ for _ in ()).throw(OSError("no exec"))
        )
        assert (await onb_mod.OnboardingService.run_alembic_upgrade())[0] is False

        monkeypatch.setattr(
            onb_mod.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout="ok\n", stderr="")
        )
        assert onb_mod.OnboardingService.run_alembic_upgrade_sync(tmp_path) == (True, "ok")
        monkeypatch.setattr(
            onb_mod.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 1, stdout="", stderr="err")
        )
        assert onb_mod.OnboardingService.run_alembic_upgrade_sync() == (False, "err")
        monkeypatch.setattr(onb_mod.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(OSError("sub boom")))
        assert onb_mod.OnboardingService.run_alembic_upgrade_sync()[0] is False

        monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path / "data")
        monkeypatch.setattr("monika.core.config.env_file_manager.EnvFileManager.update_env_values", lambda vals: None)
        monkeypatch.setattr(
            "monika.core.config.profile_applicator.ProfileApplicator.detect_available_providers",
            classmethod(lambda cls, credential_probe=None: {"gemini": True}),
        )
        monkeypatch.setattr(
            "monika.core.config.profile_applicator.ProfileApplicator.apply_profile_to_settings",
            lambda p, prof, provs: None,
        )
        monkeypatch.setenv("GEMINI_API_KEYS", "")
        monkeypatch.setenv("GEMINI_API_KEY", "")
        monkeypatch.setenv("OPENROUTER_API_KEY", "")
        web_res1 = await onb_mod.OnboardingService.submit_web_setup(
            {"db_type": "sqlite", "enable_9router": False}, settings_path=str(settings_file)
        )
        assert web_res1["db"] == "sqlite"

        async def _init_db_fail() -> None:
            raise RuntimeError("db init warn")

        monkeypatch.setattr(op_store, "init_storage", _init_db_fail)
        web_res2 = await onb_mod.OnboardingService.submit_web_setup(
            {
                "db_type": "postgres",
                "gemini_keys": "k1,k2",
                "openrouter_key": "or1",
                "mt5_account": "123",
                "mt5_path": "C:\\MT5\\terminal.exe",
                "trade_mode": "live",
                "force_graduation_override": True,
                "override_reason": "initial operator onboarding",
            },
            settings_path=str(settings_file),
        )
        assert web_res2["db"] == "postgres"
    finally:
        cfg_mod.ConfigManagementService._write_lock = None
        container.reset()


@pytest.mark.asyncio
async def test_agent_runtime_and_acp_services_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    container = get_container()
    prov = _FakeModelProviderPort(fail=False)
    container.register_instance("model_provider_port", prov)
    container.register_instance("execution_order_store", _FakeExecutionOrderStore2C())

    try:
        from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop

        monkeypatch.setattr(art_mod, "load_settings", lambda: {"loaded": True})
        assert art_mod.AgentRuntimeFacade.resolve_llm_client("coding_agent").model_name == "m-coding_agent"
        def_loop = art_mod.AgentRuntimeFacade.create_acp_default_loop()
        assert def_loop.domain_profile == "coding"

        # Fake prompt compiler, chat router, tool registry, and UnifiedAgentLoop.run_loop
        compiled_stub = SimpleNamespace(
            system_prompt="SYS", apply_to_messages=lambda h, task_text="": [*h, {"role": "user", "content": task_text}]
        )
        monkeypatch.setattr(art_mod, "compile_four_block_prompt", lambda **kw: compiled_stub)
        monkeypatch.setattr(
            art_mod.ChatToolRouter, "route_tools_for_query", lambda self, q, **kw: [{"name": "read_file"}]
        )
        monkeypatch.setattr(
            art_mod.unified_tool_registry,
            "get_tool",
            lambda name: SimpleNamespace(get_openai_schema=lambda: {"name": name}) if name == "read_file" else None,
        )
        monkeypatch.setattr(
            art_mod.unified_tool_registry,
            "dispatch",
            lambda name, args, context=None, session=None: _async_val(f"ok:{name}"),
        )

        @dataclass
        class _LoopResObj:
            final_text: str
            input_tokens: int = 3
            output_tokens: int = 4
            cached_tokens: int = 1
            proposed_action: Any = None

        async def _fake_run_loop(self: Any, **kw: Any) -> Any:
            if kw.get("stage_name") == "acp_ide" and hasattr(self.tool_executor, "get_tool_schema"):
                assert self.tool_executor.get_tool_schema("read_file") == {"name": "read_file"}
                blocked = await self.tool_executor.execute("place_order", {})
                assert "[BLOCKED]" in blocked
                allowed = await self.tool_executor.execute("read_file", {})
                assert allowed == "ok:read_file"
            if kw.get("on_text_delta"):
                await kw["on_text_delta"]("")
                await kw["on_text_delta"]("delta1")
            return _LoopResObj(
                final_text="obj_reply", proposed_action=SimpleNamespace(symbol="EURUSD", direction="BUY")
            )

        monkeypatch.setattr(UnifiedAgentLoop, "run_loop", _fake_run_loop)
        reply1 = await art_mod.AgentRuntimeFacade.run_acp_turn(
            unified_loop=def_loop,
            prompt="check code",
            workspace_cwd=str(tmp_path),
            prior_history=[],
            settings={},
            plan_mode=True,
            enable_permission_prompts=True,
            approval_callback=lambda *a: _async_val(True),
        )
        assert reply1 == "obj_reply"

        # Now test llm_client resolution failure + custom unified_loop (non-UnifiedAgentLoop) returning dict
        prov.fail = True
        custom_loop = SimpleNamespace(
            llm_client=SimpleNamespace(model_name="m_pre", provider_name="p_pre"),
            tool_executor=SimpleNamespace(),
            run_loop=lambda **kw: _async_val({"final_text": "dict_reply"}),
        )
        custom_loop_fail = SimpleNamespace(
            llm_client=None,
            tool_executor=SimpleNamespace(),
            run_loop=lambda **kw: _async_val({"final_text": "dict_reply"}),
        )
        await art_mod.AgentRuntimeFacade.run_acp_turn(
            unified_loop=custom_loop_fail,
            prompt="hello",
            workspace_cwd=str(tmp_path),
            prior_history=[],
            settings={},
            enable_permission_prompts=False,
        )
        reply2 = await art_mod.AgentRuntimeFacade.run_acp_turn(
            unified_loop=custom_loop,
            prompt="hello",
            workspace_cwd=str(tmp_path),
            prior_history=[],
            settings={},
            enable_permission_prompts=False,
        )
        assert reply2 == "dict_reply"

        # run_gateway_unified_turn across requested_tier & pending action variations
        agent_hits: list[str] = []

        class _FakeGatewayAgent:
            settings = {"ok": True}
            is_admin = True
            _last_intercepted_pending = SimpleNamespace(description="close #1")

            def _resolve_domain_intent(
                self, text: str, *, explicit_domain: Optional[str] = None, plan_mode: bool = False
            ) -> tuple[str, str]:
                return ("trading", "chat_default")

            def get_domain_client(self, role: str, *, plan_mode: bool = False) -> Any:
                return SimpleNamespace(model=f"gw-{role}", provider_name="openai")

            def _instrument_executor(self, tool_exec: Any) -> None:
                agent_hits.append("instrumented")

        for tier in ("tier_lite", "tier_deep", "tier_medium"):
            text_gw, usage_gw = await art_mod.AgentRuntimeFacade.run_gateway_unified_turn(
                agent=_FakeGatewayAgent(),
                session_id="gw1",
                user_text="analyze eurusd",
                metadata={
                    "requested_tier": tier,
                    "messages": [{"role": "system", "content": "note"}, {"role": "user", "content": "hi"}],
                    "tools": [{"name": "custom_tool"}],
                },
            )
            assert "[Action Proposed]:" in text_gw and usage_gw["total_tokens"] == 7

        agent_minimal = SimpleNamespace(
            _resolve_domain_intent=lambda txt, **kw: ("coding", "coding_agent"),
            get_domain_client=lambda role, **kw: SimpleNamespace(model="c1", provider_name="gemini"),
        )
        monkeypatch.setattr(
            UnifiedAgentLoop,
            "run_loop",
            lambda self, **kw: _async_val(
                {"final_text": "plain", "input_tokens": 2, "output_tokens": 3, "cached_tokens": 0}
            ),
        )
        txt_min, usage_min = await art_mod.AgentRuntimeFacade.run_gateway_unified_turn(
            agent=agent_minimal,
            session_id="gw2",
            user_text="hi",
            metadata={"messages": "not-list", "explicit_domain": "coding", "plan_mode": True},
        )
        assert txt_min == "plain" and usage_min["total_tokens"] == 5

        # AcpServer comprehensive protocol, auth lockout, cwd confinement, permissions, cancellation, & run_acp_stdio
        class _WatchStdout(io.StringIO):
            def __init__(self) -> None:
                super().__init__()
                self.turn_done = threading.Event()
                self.seen_perm_req_id: Optional[str] = None
                self.auto_reply_perm = False
                self.server_ref: Any = None

            def write(self, s: str) -> int:
                n = super().write(s)
                for ln in s.splitlines():
                    if not ln.strip():
                        continue
                    obj = json.loads(ln)
                    if obj.get("method") == "request_permission":
                        self.seen_perm_req_id = obj.get("id")
                        if self.auto_reply_perm and self.server_ref is not None:
                            threading.Thread(
                                target=self.server_ref.handle_message,
                                args=(
                                    json.dumps(
                                        {"jsonrpc": "2.0", "id": obj.get("id"), "result": {"decision": "allow_once"}}
                                    ),
                                ),
                                daemon=True,
                            ).start()
                    if obj.get("method") == "turn_complete":
                        self.turn_done.set()
                return n

        fake_out = _WatchStdout()
        monkeypatch.setattr(sys, "stdout", fake_out)
        monkeypatch.setenv("ACP_AUTH_TOKEN", "secret-acp")
        monkeypatch.delenv("DASHBOARD_API_KEY", raising=False)
        monkeypatch.setattr(acp_mod, "MAX_ACP_SESSIONS", 2)
        monkeypatch.setattr(acp_mod, "MAX_ACP_PROMPT_CHARS", 20)

        with acp_mod.AcpServer(workspace_root=tmp_path) as srv:
            fake_out.server_ref = srv
            # Unauthorized checks + parse errors
            srv.handle_message("   ")
            srv.handle_message("{bad")
            srv.handle_message("[1, 2]")
            srv.handle_message('{"jsonrpc": "2.0", "id": 1}')
            srv.handle_message('{"jsonrpc": "2.0", "id": 2, "method": "initialize"}')
            for m in ("new_session", "load_session", "prompt", "cancel", "permission_response", "unknown_method"):
                srv.handle_message(json.dumps({"jsonrpc": "2.0", "id": 3, "method": m}))

            # Lockout after MAX_AUTH_FAILURES then valid auth
            for _ in range(acp_mod.MAX_AUTH_FAILURES):
                srv.handle_message('{"jsonrpc":"2.0","id":4,"method":"authenticate","params":{"token":"wrong"}}')
            srv.handle_message('{"jsonrpc":"2.0","id":5,"method":"authenticate","params":{"token":"wrong"}}')
            # Simulate lockout expiry cleanly to allow valid authentication
            monkeypatch.setattr(acp_mod.time, "monotonic", lambda: 10**9)
            srv.handle_message('{"jsonrpc":"2.0","id":6,"method":"authenticate","params":{"token":"secret-acp"}}')
            assert srv.is_authenticated is True

            # CWD confinement: default, OSError on expanduser, escaping root, FIFO session eviction
            sub_ws = tmp_path / "sub_ws"
            sub_ws.mkdir()
            srv.handle_message('{"jsonrpc":"2.0","id":7,"method":"new_session","params":{"session_id":"s1"}}')
            srv.handle_message(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 8,
                        "method": "new_session",
                        "params": {"session_id": "s2", "cwd": str(sub_ws)},
                    }
                )
            )
            srv.handle_message('{"jsonrpc":"2.0","id":9,"method":"new_session","params":{"session_id":"s3"}}')
            srv.handle_message(
                json.dumps(
                    {"jsonrpc": "2.0", "id": 10, "method": "new_session", "params": {"cwd": str(tmp_path.parent)}}
                )
            )

            orig_exp = acp_mod.Path.expanduser
            monkeypatch.setattr(acp_mod.Path, "expanduser", lambda p: (_ for _ in ()).throw(OSError("bad path")))
            srv.handle_message('{"jsonrpc":"2.0","id":11,"method":"new_session","params":{"cwd":"~"}}')
            monkeypatch.setattr(acp_mod.Path, "expanduser", orig_exp)

            srv.handle_message('{"jsonrpc":"2.0","id":12,"method":"load_session"}')
            srv.handle_message('{"jsonrpc":"2.0","id":13,"method":"load_session","params":{"session_id":"s1"}}')
            srv.handle_message('{"jsonrpc":"2.0","id":14,"method":"load_session","params":{"session_id":"s2"}}')

            # Prompt validation + default echo worker
            srv.handle_message(
                '{"jsonrpc":"2.0","id":15,"method":"prompt","params":{"session_id":"s2","prompt":"' + ("a" * 25) + '"}}'
            )
            fake_out.turn_done.clear()
            srv.handle_message(
                '{"jsonrpc":"2.0","id":16,"method":"prompt","params":{"session_id":"s2","prompt":"echo me"}}'
            )
            assert fake_out.turn_done.wait(timeout=5.0)

            # Custom agent_runner raising -> error notification
            fake_out.turn_done.clear()
            srv.agent_runner = lambda *a: (_ for _ in ()).throw(RuntimeError("runner boom"))
            srv.handle_message(
                '{"jsonrpc":"2.0","id":17,"method":"prompt","params":{"session_id":"s2","prompt":"fail"}}'
            )
            assert fake_out.turn_done.wait(timeout=5.0)

            # Pre-cancelled + overlap cancel
            gate_start = threading.Event()
            gate_release = threading.Event()

            def _blocking_runner(sid: str, p: str, notify: Any) -> None:
                gate_start.set()
                gate_release.wait(timeout=2.0)

            fake_out.turn_done.clear()
            srv.agent_runner = _blocking_runner
            srv.handle_message(
                '{"jsonrpc":"2.0","id":18,"method":"prompt","params":{"session_id":"s2","prompt":"first"}}'
            )
            assert gate_start.wait(timeout=2.0)
            srv.handle_message('{"jsonrpc":"2.0","id":19,"method":"cancel","params":{"session_id":"s2"}}')
            srv.handle_message(
                '{"jsonrpc":"2.0","id":20,"method":"prompt","params":{"session_id":"s2","prompt":"second"}}'
            )
            gate_release.set()
            assert fake_out.turn_done.wait(timeout=5.0)

            # request_permission: timeout, client error, allow_once, non-dict result
            assert srv.request_permission("s2", "read_file", {}, timeout=0.01) is False

            def _respond_after_req(payload: Any, err: Any = None) -> None:
                if isinstance(payload, dict) and payload.get("method") == "permission_response":
                    srv.handle_message(json.dumps(payload))
                else:
                    req_id = fake_out.seen_perm_req_id
                    if err is not None:
                        srv.handle_message(json.dumps({"jsonrpc": "2.0", "id": req_id, "error": err}))
                    else:
                        srv.handle_message(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": payload}))

            t_err = threading.Timer(0.02, lambda: _respond_after_req(None, err={"code": -1, "message": "denied"}))
            t_err.start()
            assert srv.request_permission("s2", "read_file", {}, timeout=2.0) is False
            t_err.join()

            t_ok = threading.Timer(
                0.02,
                lambda: _respond_after_req(
                    {
                        "method": "permission_response",
                        "id": 99,
                        "params": {"permission_id": fake_out.seen_perm_req_id, "decision": "allow_once"},
                    }
                ),
            )
            t_ok.start()
            assert srv.request_permission("s2", "read_file", {}, timeout=2.0) is True
            t_ok.join()

            t_bool = threading.Timer(0.02, lambda: _respond_after_req(True))
            t_bool.start()
            assert srv.request_permission("s2", "read_file", {}, timeout=2.0) is True
            t_bool.join()

            # Invalid non-dict params, cancel when idle, unknown client response, no-perm_id notification
            srv.handle_message('{"jsonrpc":"2.0","id":31,"method":"initialize","params":["bad"]}')
            srv.handle_message('{"jsonrpc":"2.0","id":32,"method":"cancel","params":{"session_id":"idle"}}')
            srv.handle_message('{"jsonrpc":"2.0","id":"untracked","result":{"ok":true}}')
            srv.handle_message('{"jsonrpc":"2.0","method":"permission_response","params":{}}')

            # Queue pre-cancelled worker in 1-worker AcpServer (hits cancel_event.is_set() early exit lines 310-311)
            q_start = threading.Event()
            q_release = threading.Event()
            monkeypatch.setattr(acp_mod, "MAX_ACP_WORKERS", 1)
            with acp_mod.AcpServer(workspace_root=tmp_path) as srv1:
                srv1.is_authenticated = True
                srv1.agent_runner = lambda sid, p, n: (q_start.set(), q_release.wait(timeout=2.0))[1]
                srv1.handle_message(
                    '{"jsonrpc":"2.0","id":40,"method":"prompt","params":{"session_id":"sq","prompt":"run1"}}'
                )
                assert q_start.wait(timeout=2.0)
                fake_out.turn_done.clear()
                srv1.handle_message(
                    '{"jsonrpc":"2.0","id":41,"method":"prompt","params":{"session_id":"sq","prompt":"queued"}}'
                )
                srv1.handle_message('{"jsonrpc":"2.0","id":42,"method":"cancel","params":{"session_id":"sq"}}')
                q_release.set()
                assert fake_out.turn_done.wait(timeout=5.0)
            monkeypatch.setattr(acp_mod, "MAX_ACP_WORKERS", 4)

            # unified_loop turn inside AcpServer (with deltas + approval callback False + empty final_reply)
            fake_out.auto_reply_perm = True
            srv.agent_runner = None
            srv.unified_loop = def_loop
            monkeypatch.setattr(
                acp_mod.AgentRuntimeFacade,
                "run_acp_turn",
                classmethod(lambda cls, **kw: _run_acp_stub(kw)),
            )
            fake_out.turn_done.clear()
            srv.handle_message(
                '{"jsonrpc":"2.0","id":21,"method":"prompt","params":{"session_id":"s2","prompt":"unified1"}}'
            )
            assert fake_out.turn_done.wait(timeout=5.0)

            srv.enable_permission_prompts = False
            monkeypatch.setattr(
                acp_mod.AgentRuntimeFacade,
                "run_acp_turn",
                classmethod(lambda cls, **kw: _run_acp_stub_no_delta(kw)),
            )
            fake_out.turn_done.clear()
            srv.handle_message(
                '{"jsonrpc":"2.0","id":22,"method":"prompt","params":{"session_id":"s2","prompt":"unified2"}}'
            )
            assert fake_out.turn_done.wait(timeout=5.0)

            # Executor submit failure when newer turn already replaced _active_turn_locks (branch 301->303)
            orig_submit = acp_mod.ThreadPoolExecutor.submit
            raced = [False]

            def _racy_submit(self_ex: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
                if not raced[0] and len(args) >= 1 and args[0] == "srace":
                    raced[0] = True
                    srv.handle_message(
                        '{"jsonrpc":"2.0","id":999,"method":"prompt","params":{"session_id":"srace","prompt":"inner"}}'
                    )
                    raise RuntimeError("outer submit failed after inner")
                return orig_submit(self_ex, fn, *args, **kwargs)

            monkeypatch.setattr(acp_mod.ThreadPoolExecutor, "submit", _racy_submit)
            srv.handle_message(
                '{"jsonrpc":"2.0","id":221,"method":"prompt","params":{"session_id":"srace","prompt":"outer"}}'
            )
            monkeypatch.setattr(acp_mod.ThreadPoolExecutor, "submit", orig_submit)

            # Executor shutdown error path on prompt submit
            srv.shutdown()
            srv.handle_message(
                '{"jsonrpc":"2.0","id":23,"method":"prompt","params":{"session_id":"s2","prompt":"after shutdown"}}'
            )

        # run_acp_stdio + run_stdio_loop (require_auth=False & require_auth=True)
        monkeypatch.delenv("ACP_AUTH_TOKEN", raising=False)
        monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {"loaded": True})
        monkeypatch.setattr(
            acp_mod.AgentRuntimeFacade, "create_acp_default_loop", staticmethod(lambda s: SimpleNamespace())
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO('{"jsonrpc":"2.0","id":30,"method":"initialize"}\n'))
        assert acp_mod.run_acp_stdio(workspace_root=tmp_path, require_auth=False) == 0
        monkeypatch.setattr(sys, "stdin", io.StringIO('{"jsonrpc":"2.0","id":31,"method":"initialize"}\n'))
        assert acp_mod.run_acp_stdio(workspace_root=tmp_path, require_auth=True) == 0
    finally:
        container.reset()


async def _async_val(val: Any) -> Any:
    return val


async def _run_acp_stub(kw: Dict[str, Any]) -> str:
    if kw.get("on_text_delta"):
        await kw["on_text_delta"]("")
        await kw["on_text_delta"]("streamed")
    if kw.get("approval_callback"):
        assert await kw["approval_callback"]("c0", "read_file", {}) is True
    return "streamed"


async def _run_acp_stub_no_delta(kw: Dict[str, Any]) -> str:
    if kw.get("approval_callback"):
        await kw["approval_callback"]("c1", "read_file", {})
    return ""
