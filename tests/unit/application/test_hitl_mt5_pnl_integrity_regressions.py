"""Regression & behavioral tests for HITL presentation TTL, early yield, keepalive, MT5 read tools, and PnL parity."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.chat.pending_actions import (
    PendingAction,
    mark_and_collect_pending_actions,
    resolve_pending_ttl_seconds,
)
from monika.application.agent.harness.harness_state import init_loop_run_state
from monika.application.agent.harness.tool_dispatch_coordinator import ToolDispatchCoordinator
from monika.application.agent.harness.tool_scheduler import ToolCallOutcome
from monika.application.agent.harness.turn_response_guards import TurnResponseGuards
from monika.application.analysis.tools.handlers import execution_handlers, position_mgmt
from monika.application.analysis.tools.handlers.trade_intel import performance as ti_perf
from monika.application.analysis.tools.kernel.code_execution_rpc import DEFAULT_SANDBOX_TOOLS
from monika.application.analysis.tools.tool_guardrails import DATA_READ_TOOLS
from monika.application.analysis.tools.unified_registry import TRADING_TOOLSET
from monika.core.config._schemas_platform import HitlConfig
from monika.core.config.schemas import TradingAgentConfig
from monika.core.streaming.streaming_lease import StreamWriterLeaseCoordinator, keepalive_stream_lease
from monika.infrastructure.brokers.mt5 import order_ops
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter


def test_hitl_config_defaults_bounds_and_settings_example_yaml() -> None:
    import yaml

    cfg = HitlConfig()
    assert cfg.pending_action_ttl_seconds == 300
    assert cfg.pending_trade_ttl_seconds == 120
    assert cfg.max_unpresented_age_seconds == 1800

    example_path = Path(__file__).resolve().parents[3] / "config" / "settings.example.yaml"
    raw = yaml.safe_load(example_path.read_text(encoding="utf-8"))
    validated = TradingAgentConfig.model_validate(raw)
    assert validated.hitl is not None
    assert validated.hitl.pending_action_ttl_seconds == 300
    assert validated.hitl.pending_trade_ttl_seconds == 120


def test_pending_action_presentation_anchored_ttl_lifecycle() -> None:
    now_utc = datetime.now(timezone.utc)
    # Created 250 seconds before presentation: under old 90s created_at TTL this died mid-turn!
    pa_ops = PendingAction(
        "ops1",
        "execute_terminal_command",
        {"command": "echo hi"},
        "Run shell",
        ttl_seconds=300,
        max_pending_age_seconds=1800,
        created_at=now_utc - timedelta(seconds=250),
    )
    assert pa_ops.presented_at is None
    assert pa_ops.is_expired() is False

    # UI presents buttons now -> TTL clock starts from presented_at
    presented_ts = datetime.now(timezone.utc)
    pa_ops.mark_presented(now=presented_ts)
    assert pa_ops.presented_at == presented_ts
    assert pa_ops.is_expired() is False

    # Roundtrip serialization preserves ttl & presented_at
    restored = PendingAction.from_dict(pa_ops.to_dict())
    assert restored.ttl_seconds == 300
    assert restored.max_pending_age_seconds == 1800
    assert restored.presented_at == presented_ts

    # Force expiry strictly past presented_at + ttl
    restored.mark_presented(now=datetime.now(timezone.utc) - timedelta(seconds=305))
    assert restored.is_expired() is True


@pytest.mark.asyncio
async def test_mark_and_collect_pending_actions_multi_proposal_and_mock_safety() -> None:
    p1 = PendingAction("a1", "place_order", {"symbol": "XAUUSD"}, "Buy Gold", ttl_seconds=120)
    p2 = PendingAction("a2", "file_write", {"path": "x.py"}, "Write file", ttl_seconds=300)
    marked_ids: list[str] = []

    class _AgentStub:
        def pop_extra_pending_actions(self):
            return [p2]

        async def mark_pending_presented(self, action_id: str) -> None:
            marked_ids.append(action_id)

    pairs = await mark_and_collect_pending_actions(_AgentStub(), p1)
    assert [(item.action_id, ttl) for item, ttl in pairs] == [("a1", 120), ("a2", 300)]
    assert marked_ids == ["a1", "a2"]
    assert resolve_pending_ttl_seconds(SimpleNamespace(ttl_seconds=True)) == 300


@pytest.mark.asyncio
async def test_keepalive_stream_lease_extends_short_lease_across_long_turn() -> None:
    coord = StreamWriterLeaseCoordinator()
    async with coord.acquire_lease("tg:long", owner="test", timeout_sec=1.0, duration_sec=0.16) as lease:
        async with keepalive_stream_lease(lease, interval_sec=0.05):
            await asyncio.sleep(0.32)
            assert lease.is_valid is True
    # Invalid / None handles exit cleanly
    async with keepalive_stream_lease(None, interval_sec=0.05):
        pass


@pytest.mark.asyncio
async def test_propose_action_snapshots_entry_price_and_strips_equity(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_client = SimpleNamespace(get_current_price=AsyncMock(return_value={"bid": 2650.0, "ask": 2650.5}))
    monkeypatch.setattr(
        position_mgmt,
        "_runtime",
        lambda: SimpleNamespace(get_broker_client=lambda _s=None: fake_client),
    )
    res_buy = await position_mgmt.handle_propose_action(
        {
            "action_type": "place_order",
            "params": {"symbol": "XAUUSD", "direction": "buy", "account_equity": 999999.0},
        },
        session=None,
    )
    assert res_buy["params"]["entry_price"] == pytest.approx(2650.5)
    assert res_buy["params"]["_proposed_price_snapshot"] == pytest.approx(2650.5)
    assert "account_equity" not in res_buy["params"]

    # Missing quote marks _entry_snapshot_missing=True fail-closed
    monkeypatch.setattr(
        position_mgmt,
        "_runtime",
        lambda: SimpleNamespace(get_broker_client=lambda _s=None: None),
    )
    res_miss = await position_mgmt.handle_propose_action(
        {"action_type": "place_order", "params": {"symbol": "EURUSD", "direction": "sell"}},
        session=None,
    )
    assert res_miss["params"]["_entry_snapshot_missing"] is True


@pytest.mark.asyncio
async def test_tool_dispatch_early_yield_on_pending_operator_approval_and_synthesis() -> None:
    outcome_ok = ToolCallOutcome(
        call_id="tc1",
        name="terminal",
        content=json.dumps({"status": "pending_operator_approval", "action_id": "abc12345"}),
        is_error=False,
    )
    assert ToolDispatchCoordinator._outcomes_have_pending_approval([outcome_ok]) is True
    assert (
        ToolDispatchCoordinator._outcomes_have_pending_approval(
            [ToolCallOutcome(call_id="tc2", name="terminal", content="pending_operator_approval", is_error=True)]
        )
        is False
    )

    class _HarnessStub:
        domain_profile = "coding"
        task_role = "coding"
        tool_executor = None
        guard_context: dict[str, object] = {"interactive_chat": True}
        stall_guard = SimpleNamespace(reset=lambda: None)
        empty_response_guard = SimpleNamespace(reset=lambda: None)
        settings: dict[str, object] = {}
        max_parallel_tool_calls = 4
        approval_callback = None
        require_approval = None

        def get_mandatory_tool_for_stage(self, _stage: str) -> None:
            return None

        def _seed_surface_initial_events(self, _surf, _sys, _msgs) -> None:
            pass

        async def _invoke_llm_step(self, msgs, tools, sys_prompt):
            assert tools == []  # Strictly tool-less synthesis!
            return {"content": "Silakan konfirmasi Proposal #abc12345 untuk menjalankan command."}

        def _normalize_llm_response(self, resp):
            return (None, resp["content"], None, 10, 12, 0, 0)

    harness_stub = _HarnessStub()
    ctx = init_loop_run_state(
        harness=harness_stub,
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "jalankan ls"}],
        tools=[],
        max_turns=10,
        max_steps_per_turn=30,
        stage_name="chat",
        surface=None,
        max_parallel_tool_calls=None,
        cycle_id=None,
        guard_context={"interactive_chat": True},
        approval_callback=None,
        require_approval=None,
        response_schema=None,
        temperature=None,
        max_tokens=None,
        tool_choice=None,
        on_text_delta=None,
        cancel_event=None,
        loop_executor=None,
    )
    ctx.turns = 1
    ctx.total_steps = 1
    ok, reason, s_in, s_out, _, _ = await TurnResponseGuards.try_interactive_final_synthesis(
        harness_stub,
        ctx,
        "sys",
        30.0,
        9999999999.0,
        loop_completed_cleanly=False,
        termination_reason="pending_operator_approval",
        error_msg=None,
    )
    assert ok is True
    assert reason == "pending_operator_approval"
    assert "abc12345" in (ctx.final_text or "")
    assert (s_in, s_out) == (10, 12)
    final_reason, final_err = TurnResponseGuards.finalize_unfinished_reason(
        harness_stub, ctx, False, "pending_operator_approval", None
    )
    assert final_reason == "pending_operator_approval" and final_err is None


@pytest.mark.asyncio
async def test_mt5_logs_utf16_no_bom_ea_logs_filtering_and_redaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import monika.core.config.settings as settings_mod

    data_root = tmp_path / "mt5_portable"
    term_logs = data_root / "Logs"
    ea_logs = data_root / "MQL5" / "Logs"
    term_logs.mkdir(parents=True)
    ea_logs.mkdir(parents=True)

    today_str = datetime.now().strftime("%Y%m%d")
    # UTF-16-LE WITH BOM + secret password token to test BOM strip + redaction
    (term_logs / f"{today_str}.log").write_bytes(
        b"\xff\xfe" + "Authorized XAUUSD password=Secret123\nIgnored line\n".encode("utf-16-le")
    )
    # UTF-16-BE WITH BOM in MQL5/Logs
    (ea_logs / f"{today_str}.log").write_bytes(b"\xfe\xff" + "EA order XAUUSD #5030319 placed\n".encode("utf-16-be"))

    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.delenv("MT5_PATH", raising=False)
    monkeypatch.setattr(settings_mod, "load_settings", lambda: {"mt5": {"enabled": True}})
    monkeypatch.setattr(
        execution_handlers,
        "resolve_port",
        lambda _n, _p: SimpleNamespace(get_terminal_info=lambda: SimpleNamespace(data_path=str(data_root))),
    )
    assert data_root in execution_handlers._collect_mt5_data_roots({"mt5": {"path": str(tmp_path / "mt5.exe")}})
    monkeypatch.setattr(
        execution_handlers,
        "resolve_port",
        lambda _n, _p: SimpleNamespace(
            get_terminal_info=lambda: SimpleNamespace(
                path=str(tmp_path / "other"), data_path=str(tmp_path / "other_dp")
            )
        ),
    )
    assert (tmp_path / "other_dp") not in execution_handlers._collect_mt5_data_roots(
        {"mt5": {"path": str(tmp_path / "mt5.exe"), "data_path": str(data_root)}}
    )
    monkeypatch.setattr(
        execution_handlers,
        "resolve_port",
        lambda _n, _p: SimpleNamespace(get_terminal_info=lambda: SimpleNamespace(data_path=str(data_root))),
    )

    res = await execution_handlers.GetMt5BrokerLogsHandler().execute(
        {"symbol": "XAUUSD", "lines": 20},
        session=None,
    )
    assert res["status"] == "success"
    assert res["returned_lines"] == 2
    joined = "\n".join(res["logs"])
    assert "Secret123" not in joined
    assert "[REDACTED]" in joined or "***" in joined
    assert "[terminal]" in joined and "[ea]" in joined


@pytest.mark.asyncio
async def test_mt5_deal_and_order_history_tools_sandbox_allowlist_and_adapters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Verify read-only classification & PTC sandbox exposure
    for tool_name in ("get_mt5_deal_history", "get_mt5_order_history", "get_mt5_broker_logs", "get_mt5_terminal_info"):
        assert tool_name in DATA_READ_TOOLS
        assert tool_name in TRADING_TOOLSET
        assert tool_name in DEFAULT_SANDBOX_TOOLS

    # Offline fail-closed
    monkeypatch.setattr(execution_handlers, "_resolve_mt5_broker_client", lambda _s=None: None)
    assert (await execution_handlers.handle_get_mt5_deal_history({}))["status"] == "broker_unavailable"
    assert (await execution_handlers.handle_get_mt5_order_history({}))["status"] == "broker_unavailable"

    # SimulatedBrokerAdapter records deal_history on close_position
    sim = SimulatedBrokerAdapter(default_spread_pips=0.5, atr_slippage_pips=0.0, fill_latency_ms=0.0)
    sim.set_tick("EURUSD", bid=1.1000, ask=1.1002)
    opened = await sim.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "stop_loss": 1.0950})
    assert opened["success"] is True
    sim.set_tick("EURUSD", bid=1.1020, ask=1.1022)
    closed = await sim.close_position(opened["ticket"])
    assert closed["success"] is True
    sim_deals = await sim.get_deal_history(symbol="EURUSD")
    assert len(sim_deals) == 1 and sim_deals[0]["symbol"] == "EURUSD"

    # Online handler queries + summary
    monkeypatch.setattr(execution_handlers, "_resolve_mt5_broker_client", lambda _s=None: sim)
    deal_res = await execution_handlers.handle_get_mt5_deal_history({"symbol": "EURUSD", "days_back": 7})
    assert deal_res["status"] == "success"
    assert deal_res["count"] == 1
    assert "net_profit_usd" in deal_res["summary"]

    order_res = await execution_handlers.handle_get_mt5_order_history({"symbol": "EURUSD"})
    assert order_res["status"] == "success"

    # Low-level order_ops normalizers convert broker time -> UTC cleanly
    raw_deal = SimpleNamespace(
        ticket=10,
        order=11,
        position_id=12,
        symbol="JP225",
        type=0,
        entry=1,
        volume=1.0,
        price=61554.0,
        profit=420.5,
        commission=-2.0,
        swap=-1.0,
        fee=0.0,
        reason=5,
        magic=123,
        comment="tp exit",
        time=1733184000 + 7200,
    )
    norm_deal = order_ops._normalize_mt5_deal_dict(raw_deal, offset_s=7200)
    assert norm_deal["reason_label"] == "tp"
    assert norm_deal["entry_label"] == "out"
    assert norm_deal["time"].startswith("2024-12-03T00:00:00+00:00")
    raw_ord = SimpleNamespace(
        ticket=20,
        position_id=12,
        symbol="JP225",
        type=0,
        state=4,
        volume_initial=1.0,
        time_setup=1733184000 + 7200,
        time_done=0,
    )
    norm_ord = order_ops._normalize_mt5_order_dict(raw_ord, offset_s=7200)
    assert norm_ord["time_setup"].startswith("2024-12-03T00:00:00+00:00")
    assert norm_ord["time_done"] is None


@pytest.mark.asyncio
async def test_performance_handlers_merge_live_and_paper_and_report_unreconciled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc)
    paper_row = SimpleNamespace(
        id=1,
        analysis_id=501,
        mt5_ticket=None,
        symbol="US500",
        direction="buy",
        entry_price=7400.0,
        exit_price=7420.0,
        stop_loss=7380.0,
        take_profit=7440.0,
        lot_size=0.5,
        status="closed",
        exit_reason="tp_hit",
        accounting_status="ok",
        pnl_usd=None,
        pnl_pct=0.5,
        holding_hours=2.0,
        opened_at=now - timedelta(hours=3),
        closed_at=now - timedelta(hours=1),
    )
    live_pos = SimpleNamespace(
        id=20,
        mt5_ticket=2097919498,
        symbol="BTCUSD",
        direction="buy",
        volume=1.03,
        entry_price=81231.75,
        exit_price=None,
        sl=80422.3,
        tp=82841.95,
        status="closed",
        pnl=None,
        accounting_status="unreconciled_missing_deal",
        opened_at=now - timedelta(days=5),
        closed_at=now - timedelta(days=2),
    )

    class _StoreStub:
        async def list_paper_trade_history(self, **_kw):
            return [paper_row]

        async def list_paper_positions_by_analysis_ids(self, **_kw):
            return [SimpleNamespace(analysis_id=501, pnl=150.0)]

        async def list_position_history(self, **_kw):
            return [live_pos]

        async def list_trade_outcomes_by_position_ids(self, **_kw):
            return [
                SimpleNamespace(
                    position_id=20,
                    exit_price=82500.0,
                    exit_reason="tp_hit",
                    pnl_usd=1306.0,
                    holding_hours=48.0,
                )
            ]

        async def aggregate_closed_position_pnl(self, *, is_paper: bool, **_kw):
            return (150.0, 2, 1) if is_paper else (0.0, 1, 0)

        async def count_unreconciled_closed_positions(self, *, is_paper: bool, **_kw):
            return 0 if is_paper else 1

    monkeypatch.setattr(ti_perf, "_store", lambda: _StoreStub())
    hist = await ti_perf.handle_get_trade_history({}, session=object())
    assert hist["count"] == 2
    by_mode = {t["mode"]: t for t in hist["trades"]}
    assert by_mode["paper"]["pnl_usd"] == pytest.approx(150.0)
    assert by_mode["live"]["pnl_usd"] == pytest.approx(1306.0)
    assert by_mode["live"]["exit_price"] == pytest.approx(82500.0)

    pnl_sum = await ti_perf.handle_get_pnl_summary({}, session=object())
    assert pnl_sum["status"] == "success"
    assert pnl_sum["summary"]["all_time"]["real"]["unreconciled_trades"] == 1
    assert pnl_sum["summary"]["all_time"]["real"]["verified_trades"] == 0


@pytest.mark.asyncio
async def test_additional_hitl_mt5_expenses_and_emergency_accounting_branches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Cover remaining edge branches across HITL actions, keepalive, MT5 tools, WS turn, and emergency accounting."""
    from monika.application.agent.chat.action_state import ActionStateComponent
    from monika.application.agent.chat.coordinator import ChatAgent
    from monika.application.execution.service._emergency_paper_close import (
        apply_live_ticket_close_accounting,
        apply_paper_close_accounting,
        compute_paper_record_close_metrics,
        utc_hours_between,
    )
    from monika.interfaces.dashboard.routes.ws.agent_chat_turn import run_chat_turn_impl

    # 1. PendingAction presented_at in init, ttl_seconds override, and non-list extra pendings
    now = datetime.now(timezone.utc)
    pa_init_pres = PendingAction(
        "p_pres",
        "place_order",
        {"symbol": "EURUSD"},
        "Buy",
        ttl_seconds=120,
        presented_at=now,
    )
    assert pa_init_pres.expires_at == now + timedelta(seconds=120)
    pa_init_pres.mark_presented(now=now, ttl_seconds=90)
    assert pa_init_pres.ttl_seconds == 90

    pairs_nonlist = await mark_and_collect_pending_actions(
        SimpleNamespace(pop_extra_pending_actions=lambda: "not-a-list", mark_pending_presented=lambda _aid: None),
        pa_init_pres,
    )
    assert pairs_nonlist == [(pa_init_pres, 90)]
    pa_sync_mark = PendingAction("p_sync", "file_write", {}, "Write")
    assert (
        await mark_and_collect_pending_actions(SimpleNamespace(mark_pending_presented=lambda _aid: None), pa_sync_mark)
    ) == [(pa_sync_mark, 300)]
    assert await mark_and_collect_pending_actions(SimpleNamespace(), None) == []

    # 2. ActionStateComponent mark_pending_presented + _resolve_hitl_ttls + _entry_snapshot_missing execution guard
    from contextlib import asynccontextmanager
    from monika.application.agent.chat import action_execution as ae_mod

    agent = ChatAgent({"hitl": {"pending_trade_ttl_seconds": 120, "pending_action_ttl_seconds": 300}}, 1, is_admin=True)
    monkeypatch.setattr(agent, "_persist_pending_action", AsyncMock())
    monkeypatch.setattr(agent, "get_pending_action", AsyncMock(side_effect=[None, pa_init_pres]))
    assert await agent.mark_pending_presented("missing") is None
    assert await agent.mark_pending_presented("p_pres") is pa_init_pres
    assert agent._resolve_hitl_ttls("place_order") == (120, 1800)
    created_trade = agent._create_pending_action(
        {
            "action_type": "place_order",
            "params": {"symbol": "EURUSD", "direction": "buy", "stop_loss": 1.09, "take_profit": 1.12},
        }
    )
    assert created_trade is not None and created_trade.ttl_seconds == 120
    created_hitl = agent._create_pending_action(
        {"action_type": "hitl_tool_execution", "params": {"tool_name": "terminal", "args": {"command": "ls"}}}
    )
    assert created_hitl is not None and created_hitl.ttl_seconds == 300

    @asynccontextmanager
    async def _fake_ae_sess():
        yield object()

    class _FakeToolExec:
        def __init__(self, _sess, **_kw):
            pass

        async def _validate_manual_order_structural(self, **_kw):
            return []

        async def execute(self, name, _args):
            return {"atr_14": 0.001} if name == "get_atr" else {}

    monkeypatch.setattr(ae_mod, "get_session", _fake_ae_sess)
    monkeypatch.setattr("monika.application.analysis.tools.tool_executor.ToolExecutor", _FakeToolExec)

    pa_miss_snap = PendingAction(
        "m1",
        "place_order",
        {"symbol": "EURUSD", "direction": "buy", "_entry_snapshot_missing": True},
        "Buy EURUSD",
    )
    fake_svc = SimpleNamespace(
        _get_current_price=AsyncMock(return_value=(1.1, False, None)),
    )
    agent.execution_service = fake_svc
    res_miss = await agent._execute_action(pa_miss_snap)
    assert "Tidak ada snapshot harga entry terverifikasi" in res_miss

    # 3. keepalive_stream_lease with invalid/released/fast-exit lease
    coord = StreamWriterLeaseCoordinator()
    async with keepalive_stream_lease(SimpleNamespace(is_valid="invalid-bool"), interval_sec=0.02):
        pass
    async with coord.acquire_lease("tg:fast", owner="t", timeout_sec=1.0, duration_sec=0.5) as h_fast:
        async with keepalive_stream_lease(h_fast, interval_sec=5.0):
            await asyncio.sleep(0.01)
    async with coord.acquire_lease("tg:release", owner="t", timeout_sec=1.0, duration_sec=0.5) as h:
        async with keepalive_stream_lease(h, interval_sec=0.04):
            await asyncio.sleep(0.01)
            h._is_released = True
            await asyncio.sleep(0.06)

    # 4. execution_handlers extra branches (UTF-8 BOM, UTF-8 OSError, port resolution, UTC fallback, pattern filter, spill, Gateway fallback)
    utf8_bom_file = tmp_path / "Logs" / "20261202.log"
    utf8_bom_file.parent.mkdir(parents=True)
    utf8_bom_file.write_bytes(b"\xef\xbb\xbf" + b"alpha XAUUSD line\n\n" * 400)
    assert execution_handlers._detect_log_encoding(utf8_bom_file) == "utf-8-sig"
    plain_utf8 = tmp_path / "plain_err.log"
    plain_utf8.write_text("hi", encoding="utf-8")
    orig_read_text = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("utf8 crash")))
    with pytest.raises(OSError):
        execution_handlers._read_decoded_text_file(plain_utf8)
    monkeypatch.setattr(Path, "read_text", orig_read_text)

    assert execution_handlers._parse_iso_utc("") is None
    assert execution_handlers._parse_iso_utc("   ") is None
    assert execution_handlers._parse_iso_utc(datetime(2026, 12, 3, 1, 0)) is not None
    assert execution_handlers._parse_iso_utc("2026-12-03T01:00:00Z") is not None
    assert execution_handlers._parse_iso_utc("not-a-date") is None
    assert execution_handlers._parse_iso_utc(12345) is None

    orig_res_port = execution_handlers.resolve_port
    monkeypatch.setattr(
        execution_handlers,
        "resolve_port",
        lambda name, _p: (
            SimpleNamespace(get_broker_client=lambda _s=None: "live_client")
            if name == "tool_trade_intel_runtime_port"
            else (_ for _ in ()).throw(RuntimeError("no port"))
        ),
    )
    assert execution_handlers._resolve_mt5_broker_client({}) == "live_client"
    monkeypatch.setattr(
        execution_handlers,
        "resolve_port",
        lambda name, _p: (
            SimpleNamespace(get_broker_client=lambda *_a: None)
            if name == "tool_trade_intel_runtime_port"
            else SimpleNamespace(get_broker_client=lambda: "fallback_client")
        ),
    )
    assert execution_handlers._resolve_mt5_broker_client({}) == "fallback_client"
    monkeypatch.setattr(execution_handlers, "resolve_port", lambda *_a: (_ for _ in ()).throw(RuntimeError("no port")))
    assert execution_handlers._resolve_mt5_broker_client({}) is None

    appdata_base = tmp_path / "appdata"
    (appdata_base / "MetaQuotes" / "Terminal" / "not_a_dir.txt").parent.mkdir(parents=True)
    (appdata_base / "MetaQuotes" / "Terminal" / "not_a_dir.txt").write_text("x", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(appdata_base))
    monkeypatch.setenv("MT5_PATH", str(tmp_path / "terminal64.exe"))
    today_log = tmp_path / "Logs" / f"{datetime.now(timezone.utc).astimezone().strftime('%Y%m%d')}.log"
    today_log.write_text("first line\n\nalpha XAUUSD today\n", encoding="utf-8")
    assert execution_handlers._collect_mt5_data_roots({"mt5": {}})
    res_today = await execution_handlers.handle_get_mt5_broker_logs({"source": "terminal", "pattern": "alpha"})
    assert res_today["status"] == "success"

    monkeypatch.setattr(
        execution_handlers,
        "resolve_port",
        lambda _n, _p: SimpleNamespace(get_terminal_info=lambda: SimpleNamespace(data_path=str(tmp_path))),
    )
    monkeypatch.setattr(
        execution_handlers,
        "truncate_and_spill_output",
        lambda text, **_kw: ("preview\n--- [OUTPUT TRUNCATED: spilled to tmp] ---", True),
    )
    res_big_logs = await execution_handlers.handle_get_mt5_broker_logs(
        {"lines": "bad", "source": "bad", "date": "20261202", "pattern": "alpha"}
    )
    assert res_big_logs["status"] == "success" and res_big_logs["spill_info"] == "spilled to tmp"

    # Deal & order handlers: disconnected, connection error, GatewayPort fallback, non-dict deal + bad profit + spill
    disc_client = SimpleNamespace(ensure_connected=AsyncMock(return_value=False))
    monkeypatch.setattr(execution_handlers, "_resolve_mt5_broker_client", lambda _s=None: disc_client)
    assert (await execution_handlers.handle_get_mt5_deal_history({}))["status"] == "broker_unavailable"
    assert (await execution_handlers.handle_get_mt5_order_history({}))["status"] == "broker_unavailable"

    err_client = SimpleNamespace(ensure_connected=AsyncMock(side_effect=RuntimeError("conn boom")))
    monkeypatch.setattr(execution_handlers, "_resolve_mt5_broker_client", lambda _s=None: err_client)
    assert (await execution_handlers.handle_get_mt5_deal_history({}))["status"] == "error"
    assert (await execution_handlers.handle_get_mt5_order_history({}))["status"] == "error"

    gw_stub = SimpleNamespace(
        fetch_terminal_deal_history=AsyncMock(
            return_value=[
                {"profit": "bad", "commission": 0.0, "swap": 0.0, "fee": 0.0, "comment": "x" * 9500},
                "raw_deal_obj",
            ]
        ),
        fetch_terminal_order_history=AsyncMock(return_value=[{"ticket": 11, "comment": "api_key=abc"}, "raw_ord_obj"]),
    )
    monkeypatch.setattr(execution_handlers, "_resolve_mt5_broker_client", lambda _s=None: SimpleNamespace())
    monkeypatch.setattr(execution_handlers, "resolve_port", lambda *_a: gw_stub)
    dh = await execution_handlers.GetMt5DealHistoryHandler().execute({"days_back": "bad", "limit": "bad"}, None)
    oh = await execution_handlers.GetMt5OrderHistoryHandler().execute({"days_back": "bad", "limit": "bad"}, None)
    assert dh["status"] == "success" and dh["spill_info"] == "spilled to tmp"
    assert oh["status"] == "success" and oh["count"] == 2

    # Query exception error branches
    boom_client = SimpleNamespace(
        get_deal_history=AsyncMock(side_effect=RuntimeError("deal err")),
        get_order_history=AsyncMock(side_effect=RuntimeError("order err")),
    )
    monkeypatch.setattr(execution_handlers, "_resolve_mt5_broker_client", lambda _s=None: boom_client)
    assert (await execution_handlers.handle_get_mt5_deal_history({}))["status"] == "error"
    assert (await execution_handlers.handle_get_mt5_order_history({}))["status"] == "error"
    monkeypatch.setattr(
        execution_handlers,
        "_resolve_mt5_broker_client",
        lambda _s=None: SimpleNamespace(get_deal_history=AsyncMock(return_value=[{"ticket": 1}, {"ticket": 2}])),
    )
    monkeypatch.setattr(
        execution_handlers,
        "truncate_and_spill_output",
        lambda text, **_kw: ("not-marked", False),
    )
    dh_nospill = await execution_handlers.handle_get_mt5_deal_history({"limit": 1})
    assert dh_nospill["spill_info"] is None
    monkeypatch.setattr(execution_handlers, "resolve_port", orig_res_port)

    # 5. _emergency_paper_close & performance unrealized_pnl / exception fallbacks
    spec = SimpleNamespace(lot_step=0.01, min_lot=0.01, pip_size=0.0001, pip_value_per_lot=10.0)
    pos_part = SimpleNamespace(direction="buy", entry_price=1.1000, volume=0.20, pnl=0.0, status="open")
    is_p, part_pnl = apply_paper_close_accounting(
        db_pos=pos_part, exit_price=1.1010, requested_by="bot", closed_at=now, volume=0.10, spec=spec
    )
    assert is_p is True and part_pnl == pytest.approx(10.0) and pos_part.volume == pytest.approx(0.10)
    pos_no_spec = SimpleNamespace(
        direction="buy", entry_price=1.1000, volume=0.20, pnl=None, status="open", exit_price=None
    )
    assert apply_paper_close_accounting(
        db_pos=pos_no_spec,
        exit_price=None,
        requested_by="bot",
        closed_at=now,
        volume=0.10,
        spec=SimpleNamespace(lot_step=0.01, min_lot=0.01, pip_size=None, pip_value_per_lot=None),
    ) == (True, None)
    assert apply_paper_close_accounting(
        db_pos=pos_no_spec, exit_price=None, requested_by="bot", closed_at=now, volume=None, spec=spec
    ) == (False, None)
    assert utc_hours_between(None, None) == 0.0
    assert utc_hours_between(datetime(2026, 12, 3, 2, 0), datetime(2026, 12, 3, 1, 0)) == pytest.approx(1.0)

    pt_rec = SimpleNamespace(
        direction="sell",
        entry_price=1.2000,
        initial_stop_loss=1.2100,
        stop_loss=None,
        initial_risk_pct=1.0,
        risk_pct=None,
        pnl_pct=None,
        status="open",
        closed_at=None,
        exit_price=None,
        accounting_status=None,
        exit_reason=None,
        holding_hours=None,
    )
    usd_pt = compute_paper_record_close_metrics(
        paper=pt_rec,
        db_pos=pos_part,
        exit_price=1.1950,
        requested_by="ops",
        closed_at=now,
        holding_hours=1.5,
        spec=spec,
        initial_balance=10000.0,
    )
    assert usd_pt == pytest.approx(50.0)
    pt_buy = SimpleNamespace(
        direction="buy",
        entry_price=1.2000,
        initial_stop_loss=1.1900,
        stop_loss=None,
        initial_risk_pct=1.0,
        risk_pct=None,
        pnl_pct=None,
        status="open",
        closed_at=None,
        exit_price=None,
        accounting_status=None,
        exit_reason=None,
        holding_hours=None,
    )
    assert compute_paper_record_close_metrics(
        paper=pt_buy,
        db_pos=pos_part,
        exit_price=1.2050,
        requested_by="ops",
        closed_at=now,
        holding_hours=1.5,
        spec=spec,
        initial_balance=10000.0,
    ) == pytest.approx(50.0)

    live_part = SimpleNamespace(volume=0.5, pnl=None, status="open")
    assert (
        await apply_live_ticket_close_accounting(
            db_pos=live_part,
            ticket=1,
            result={"profit": 5.0},
            close_lots=0.2,
            reason="part",
            mt5_client=None,
            spec=spec,
            summarize_deals_fn=lambda _d: (None, None, None),
            logger=SimpleNamespace(debug=lambda *_a: None),
        )
        is True
    )
    live_deal_ok = SimpleNamespace(volume=0.5, pnl=None, status="open", exit_price=None, exit_reason=None)
    assert (
        await apply_live_ticket_close_accounting(
            db_pos=live_deal_ok,
            ticket=3,
            result={"profit": None, "price": None},
            close_lots=None,
            reason="manual",
            mt5_client=SimpleNamespace(get_deal_history=AsyncMock(return_value=[{"profit": 42.0, "price": 1.23}])),
            spec=spec,
            summarize_deals_fn=lambda _d: (42.0, 1.23, 3),
            logger=SimpleNamespace(debug=lambda *_a: None),
        )
        is False
    )
    assert live_deal_ok.pnl == pytest.approx(42.0) and live_deal_ok.exit_price == pytest.approx(1.23)
    live_deal_none = SimpleNamespace(volume=0.5, pnl=None, status="open", exit_price=None, exit_reason=None)
    assert (
        await apply_live_ticket_close_accounting(
            db_pos=live_deal_none,
            ticket=5,
            result={"profit": None, "price": 1.20},
            close_lots=None,
            reason="manual",
            mt5_client=SimpleNamespace(get_deal_history=AsyncMock(return_value=[])),
            spec=spec,
            summarize_deals_fn=lambda _d: (None, None, None),
            logger=SimpleNamespace(debug=lambda *_a: None),
        )
        is False
    )
    assert live_deal_none.exit_price == pytest.approx(1.20)
    live_miss = SimpleNamespace(
        volume=0.5, pnl=None, status="open", accounting_status=None, exit_price=None, exit_reason=None
    )
    assert (
        await apply_live_ticket_close_accounting(
            db_pos=live_miss,
            ticket=2,
            result={"profit": None, "price": None},
            close_lots=None,
            reason="manual",
            mt5_client=SimpleNamespace(get_deal_history=AsyncMock(side_effect=RuntimeError("boom"))),
            spec=spec,
            summarize_deals_fn=lambda _d: (None, None, None),
            logger=SimpleNamespace(debug=lambda *_a: None),
        )
        is False
    )
    assert live_miss.accounting_status == "unreconciled_missing_deal"
    live_miss_no_attr = SimpleNamespace(volume=0.5, pnl=None, status="open", exit_price=None, exit_reason=None)
    await apply_live_ticket_close_accounting(
        db_pos=live_miss_no_attr,
        ticket=4,
        result={"profit": None, "price": None},
        close_lots=None,
        reason="manual",
        mt5_client=None,
        spec=spec,
        summarize_deals_fn=lambda _d: (None, None, None),
        logger=SimpleNamespace(debug=lambda *_a: None),
    )

    # performance.py exception fallbacks + unrealized_pnl + naive holding hours + paper isolated expenses
    class _ExcStore:
        async def list_paper_trade_history(self, **_kw):
            return [
                SimpleNamespace(
                    id=1,
                    analysis_id=88,
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.1,
                    stop_loss=1.0,
                    take_profit=1.2,
                    status="closed",
                    pnl_pct=1.0,
                    opened_at=now,
                    closed_at=now,
                )
            ]

        async def list_paper_positions_by_analysis_ids(self, **_kw):
            raise RuntimeError("pp fail")

        async def list_position_history(self, **_kw):
            return [
                SimpleNamespace(
                    id=5,
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.1,
                    status="closed",
                    pnl=None,
                    unrealized_pnl=12.0,
                    opened_at=datetime(2026, 12, 3, 0, 0),
                    closed_at=datetime(2026, 12, 3, 2, 0),
                    exit_reason=None,
                ),
                SimpleNamespace(
                    id=6,
                    symbol="GBPUSD",
                    direction="sell",
                    entry_price=1.2,
                    status="closed",
                    pnl=10.0,
                    opened_at=None,
                    closed_at=now,
                    exit_reason="tp_hit",
                ),
            ]

        async def list_trade_outcomes_by_position_ids(self, **_kw):
            raise RuntimeError("out fail")

        async def get_paper_trade_by_id(self, **_kw):
            return SimpleNamespace(
                id=1, symbol="EURUSD", direction="buy", entry_price=1.1, analysis_id=88, opened_at=now, closed_at=now
            )

        async def get_position_by_id_or_ticket(self, **_kw):
            return None

        async def get_latest_decision_reflection(self, **_kw):
            return None

    monkeypatch.setattr(ti_perf, "_store", lambda: _ExcStore())
    h_exc = await ti_perf.handle_get_trade_history({}, session=object())
    assert h_exc["count"] == 3
    assert h_exc["trades"][1]["pnl_usd"] == pytest.approx(12.0)
    det_exc = await ti_perf.handle_get_trade_details({"trade_id": 1}, session=object())
    assert det_exc["mode"] == "paper"
    exp_paper = await ti_perf.handle_get_broker_expenses_summary(
        {}, session=object(), executor=SimpleNamespace(settings={"paper_trading": {"enabled": True}})
    )
    assert exp_paper["mode"] == "paper_trading"
    monkeypatch.setattr(ti_perf, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda _s=None: None))
    exp_unavail = await ti_perf.handle_get_broker_expenses_summary(
        {"mode": "live"}, session=object(), executor=SimpleNamespace(settings={})
    )
    assert exp_unavail["status"] == "broker_unavailable"

    # 6. agent_chat_turn invalid stream_lease branch
    ws_fake = SimpleNamespace(send_json=AsyncMock())

    class _ExpiredLeaseAgent:
        async def handle(self, _text, **_kw):
            return "ok", None

    # Release lease via expired coordinator timing during turn -> covers is_valid=False before heartbeat
    async def _short_lease_turn():
        old_coord = StreamWriterLeaseCoordinator()
        monkeypatch.setattr(
            "monika.interfaces.dashboard.routes.ws.agent_chat_turn.get_stream_lease_coordinator", lambda: old_coord
        )

        async def _slow_handle(_txt, **_kw):
            for l_rec in list(old_coord._active_leases.values()):
                l_rec.expires_at = 0.0
            return "done", None

        ag = SimpleNamespace(handle=_slow_handle)
        await run_chat_turn_impl(ws_fake, ag, "s_exp", "hi", [])

    await _short_lease_turn()
    assert any(c.args[0].get("type") == "complete" for c in ws_fake.send_json.await_args_list)
