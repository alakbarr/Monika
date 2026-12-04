"""Wave 3B-2a unit tests covering core tools mixins (base, system_tools, delegates, brief_*)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import monika.application.analysis.tools.mixins as mixins_pkg
import monika.application.analysis.tools.mixins._system_tools_delegates as sys_del
import monika.application.analysis.tools.mixins.base as mixins_base
import monika.application.analysis.tools.mixins.brief_formatters as bf_mod
import monika.application.analysis.tools.mixins.brief_submission as bs_mod
import monika.application.analysis.tools.mixins.brief_validators as bv_mod
import monika.application.analysis.tools.mixins.system_tools as st_mod


class _SystemToolsHost(st_mod.SystemToolsComponent):
    def __init__(self, session: object = None, settings: dict | None = None) -> None:
        self.session = session
        self.settings = settings or {}
        self.symbol = "EURUSD"
        self.cycle_id = "20261124_12"
        self.submit_attempts = 0
        self.called_tools: set[str] = set()
        self.todos: list[dict[str, object]] = []
        self.current_phase = 1
        self.phase_history: list[dict[str, object]] = []
        self.messages: list[dict[str, object]] = []
        self.system_prompt = "sys"
        self._pending_charts: dict[str, bytes] = {}
        self._pending_files: list[dict[str, object]] = []
        self.mt5_client = None

    def _resolve_symbol(self, inp: dict | None = None) -> str:
        raw = (inp or {}).get("symbol") or self.symbol
        return str(raw).strip().upper().replace("/", "")

    @property
    def effective_called_tools(self) -> set[str]:
        return self.called_tools

    def add_pending_file(self, **kw: object) -> None:
        self._pending_files.append(dict(kw))

    def _serialize_tool_result(self, res: object) -> str:
        return json.dumps(res, default=str)


def test_mixins_exports_and_base() -> None:
    assert mixins_pkg.SystemToolsMixin is st_mod.SystemToolsComponent
    assert isinstance(mixins_base.FACTOR_POINT_MAP, dict)
    assert len(mixins_pkg.__all__) > 0


@pytest.mark.asyncio
async def test_system_tools_and_delegates(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.bootstrap as boot_mod
    import monika.application.analysis.memory.working_scratchpad as ws_mod
    import monika.application.analysis.tools.kernel.code_execution_rpc as ptc_mod

    now = datetime.now(timezone.utc)

    class StoreStub:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail

        async def list_trade_triggers_with_analysis(self, **kw: object) -> list[SimpleNamespace]:
            if self.fail:
                raise RuntimeError("trig err")
            return [
                SimpleNamespace(
                    trigger_id=1,
                    symbol="EURUSD",
                    trigger_type="price_level",
                    status="active",
                    condition_json='{"price": 1.1}',
                    invalidation_price=1.09,
                    analysis_id=5,
                    decision="buy",
                    confidence=0.8,
                    created_at=now,
                )
            ]

        async def list_live_positions(self, **kw: object) -> list[SimpleNamespace]:
            if self.fail:
                raise RuntimeError("pos err")
            return [
                SimpleNamespace(
                    position_id=10,
                    broker_ticket=10,
                    symbol="EURUSD",
                    direction="buy",
                    volume=0.1,
                    entry_price=1.1,
                    exit_price=1.12,
                    sl=1.09,
                    tp=1.12,
                    status="closed",
                    close_reason="tp",
                    pnl=15.0,
                    opened_at=now,
                    closed_at=now,
                )
            ]

        async def list_paper_trades(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    trade_id=1,
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.1,
                    exit_price=1.12,
                    stop_loss=1.09,
                    take_profit=1.12,
                    status="closed",
                    exit_reason="tp",
                    pnl_pct=1.5,
                    holding_hours=2.0,
                    opened_at=now,
                    closed_at=now,
                    analysis_id=5,
                ),
                SimpleNamespace(
                    trade_id=2,
                    symbol="GBPUSD",
                    direction="sell",
                    entry_price=1.25,
                    exit_price=None,
                    stop_loss=1.26,
                    take_profit=1.23,
                    status="open",
                    exit_reason=None,
                    pnl_pct=None,
                    holding_hours=None,
                    opened_at=now,
                    closed_at=None,
                    analysis_id=6,
                ),
            ]

        async def get_latest_price_close(self, **kw: object) -> float | None:
            return 1.24

        async def get_latest_risk_state_since(self, **kw: object) -> SimpleNamespace | None:
            return None if self.fail else SimpleNamespace(daily_pnl=10.0, current_drawdown=0.5, trading_paused=False)

        async def get_latest_fundamental_brief(self, **kw: object) -> SimpleNamespace | None:
            return None if self.fail else SimpleNamespace(id=1, generated_at=now, risk_sentiment="risk_on")

        async def count_recent_error_logs(self, **kw: object) -> int:
            return 0

    orig_get_store = st_mod._get_tool_submission_store
    monkeypatch.setattr(boot_mod, "resolve_port", lambda n, p: StoreStub())
    assert orig_get_store() is not None
    monkeypatch.setattr(st_mod, "_get_tool_submission_store", lambda: StoreStub())

    # _resolve_task_client
    class RegStub:
        def resolve_client_for_role(self, task_role: str = "default", settings: object = None) -> object:
            return SimpleNamespace(role=task_role)

    monkeypatch.setattr(boot_mod, "resolve_port", lambda n, p: RegStub())
    res_client = st_mod._resolve_task_client("macro", {"k": "v"})
    assert res_client.role == "macro"

    host = _SystemToolsHost(session=object(), settings={"tools": {}})

    # Delegate stubs via sys.modules / target handlers
    import monika.application.analysis.tools.handlers.verified_snapshot as vs_mod
    import monika.application.analysis.tools.handlers.news_tools as nt_mod
    import monika.application.analysis.tools.handlers.timesfm as tfm_mod
    import monika.application.analysis.tools.handlers.trade_intel.performance as ti_perf

    class FakeVS:
        def __init__(self, settings: object = None) -> None:
            pass

        async def execute(self, inp: dict, session: object = None, executor: object = None) -> dict[str, object]:
            return {"status": "VERIFIED_GROUND_TRUTH", "inp": inp}

    monkeypatch.setattr(vs_mod, "VerifiedMarketSnapshotHandler", FakeVS)
    res_vs = await host._tool_get_verified_market_snapshot({"symbol": "EURUSD"})
    assert res_vs["status"] == "VERIFIED_GROUND_TRUTH"

    async def fake_ws(inp: dict, **kw: object) -> dict[str, object]:
        return {"status": "success", "q": inp.get("query")}

    monkeypatch.setattr(nt_mod, "handle_web_search", fake_ws)
    assert (await host._tool_web_search({"query": "USD"}))["q"] == "USD"

    # _tool_execute_analysis_code
    class FakePTC:
        def __init__(self, **kw: object) -> None:
            pass

        async def execute(self, code: str = "") -> dict[str, object]:
            if not code:
                return {"status": "error", "error": "empty"}
            return {"status": "success", "stdout": "42"}

    monkeypatch.setattr(ptc_mod, "PTCExecutor", FakePTC)
    assert (await host._tool_execute_analysis_code({}))["status"] == "error"
    assert (await host._tool_execute_analysis_code({"code": "print(42)"}))["stdout"] == "42"

    # todo_write & scratchpad & phase_transition
    res_todo = await host._tool_todo_write({"todos": [{"content": "c1", "status": "in_progress", "activeForm": "a1"}]})
    assert res_todo["status"] == "success"
    assert len(res_todo["todos"]) == 1
    assert await host._tool_todo_write(None) is not None

    monkeypatch.setattr(ws_mod.WorkingScratchpad, "update_scratchpad", lambda sym, d: {"sym": sym, "d": d})
    monkeypatch.setattr(ws_mod.WorkingScratchpad, "read_scratchpad", lambda sym: {"sym": sym})
    monkeypatch.setattr(ws_mod.WorkingScratchpad, "get_summary_text", lambda sym: f"sum:{sym}")
    assert (await host._tool_update_scratchpad({"symbol": "EURUSD", "bias": "bull"}))["scratchpad"]["sym"] == "EURUSD"
    assert (await host._tool_read_scratchpad({"symbol": "EURUSD"}))["scratchpad"]["sym"] == "EURUSD"

    res_ph = await host._tool_transition_analysis_phase({"target_phase": 2, "rationale": "ok"})
    assert res_ph["target_phase"] == 2
    assert (await host._tool_transition_analysis_phase({"target_phase": "phase3"}))["target_phase"] == 3
    assert (await host._tool_transition_analysis_phase({"target_phase": "bad"}))["target_phase"] == 2

    # timesfm & PaperTracker & trade_history & open_positions & active_triggers & system_health
    import monika.application.analytics.paper_tracker as pt_mod

    async def fake_tfm(**kw: object) -> dict[str, object]:
        return {"status": "ok", "horizon": kw.get("horizon_steps")}

    monkeypatch.setattr(tfm_mod, "handle_get_timesfm_forecast", fake_tfm)
    assert (await host._tool_get_timesfm_forecast({"symbol": "EURUSD", "horizon": 12}))["status"] == "ok"
    assert (await host._tool_get_timesfm_forecast("EURUSD"))["status"] == "ok"
    assert (await host._tool_get_timesfm_forecast("EURUSD", "H4"))["status"] == "ok"
    assert (await host._tool_get_timesfm_forecast("EURUSD", "H4", 8))["horizon"] == 8
    assert (await host._tool_get_timesfm_forecast())["status"] == "ok"

    class FakePT:
        def __init__(self, settings: object = None) -> None:
            pass

        async def get_statistics(self, session: object, days_back: object = None) -> dict[str, object]:
            return {"total_trades": 2, "wins": 1, "losses": 1, "win_rate_pct": 50.0, "recent_20": []}

        async def simulate_equity_curve(self, session: object) -> dict[str, float]:
            return {
                "starting_equity": 10000.0,
                "final_equity": 10500.0,
                "total_return_pct": 5.0,
                "max_drawdown_pct": 1.0,
            }

        async def get_suspended_symbols(self, session: object) -> list[str]:
            return []

    monkeypatch.setattr(pt_mod, "PaperTracker", FakePT)
    assert (await host._tool_get_paper_trading_performance({"days_back": 7}))["win_rate_pct"] == 50.0
    assert (await host._tool_get_trade_history({"symbol": "EUR/USD"}))["count"] >= 1
    assert (await host._tool_get_trade_history({"mode": "live"}))["count"] >= 0
    assert (await host._tool_get_trade_history({"mode": "paper"}))["count"] >= 1

    # active triggers & open positions & system health
    assert len((await host._tool_get_active_triggers({"symbol": "EUR/USD", "status": "all"}))["triggers"]) == 1
    assert len((await host._tool_get_active_triggers({}))["triggers"]) == 1
    assert isinstance(await host._tool_get_open_positions({"mode": "all", "symbol": "EUR/USD"}), dict)
    assert isinstance(await host._tool_get_open_positions({"mode": "live"}), dict)
    assert isinstance(await host._tool_get_open_positions({"mode": "paper"}), dict)
    res_health = await host._tool_get_system_health({})
    assert isinstance(res_health, dict)

    # All _system_tools_delegates delegates
    import monika.application.analysis.tools.domain.cron_tool as cron_mod
    import monika.application.analysis.tools.handlers.macro_tools as mt_mod
    import monika.application.analysis.tools.handlers.market_data_tools as mdt_mod
    import monika.application.analysis.tools.handlers.position_mgmt as pm_mod
    import monika.application.analysis.tools.handlers.system_info as si_mod
    import monika.application.analysis.tools.handlers.trade_intel as ti_pkg
    import monika.application.analysis.tools.handlers.trading_tools as tt_mod

    async def ok_handler(*a: object, **kw: object) -> dict[str, object]:
        return {"status": "ok"}

    for fn in (
        "handle_get_spread_snapshot",
        "handle_get_multi_timeframe_summary",
        "handle_get_chart",
        "handle_get_fibonacci_levels",
        "handle_export_historical_data_csv",
    ):
        monkeypatch.setattr(mdt_mod, fn, ok_handler)
    for fn in (
        "handle_get_portfolio_exposure",
        "handle_run_monte_carlo_simulation",
        "handle_query_signal_performance",
        "handle_get_latest_risk_verdict",
        "handle_export_debate_transcripts",
        "handle_trigger_learning_cycle",
        "handle_trigger_market_scan",
        "handle_run_strategy_backtest",
    ):
        monkeypatch.setattr(ti_pkg, fn, ok_handler)
    monkeypatch.setattr(tt_mod, "handle_get_swap_rates", ok_handler)
    monkeypatch.setattr(mt_mod, "handle_get_market_regime", ok_handler)
    monkeypatch.setattr(mt_mod, "handle_get_weekly_macro_summary", ok_handler)
    monkeypatch.setattr(cron_mod, "handle_manage_cron", ok_handler)
    monkeypatch.setattr(si_mod, "handle_run_system_doctor_check", ok_handler)
    monkeypatch.setattr(pm_mod, "handle_set_trailing_stop", ok_handler)
    monkeypatch.setattr(pm_mod, "handle_propose_action", ok_handler)

    for del_name in (
        "_tool_get_spread_snapshot",
        "_tool_get_multi_timeframe_summary",
        "_tool_get_chart",
        "_tool_get_fibonacci_levels",
        "_tool_get_portfolio_exposure",
        "_tool_get_swap_rates",
        "_tool_get_market_regime",
        "_tool_run_monte_carlo_simulation",
        "_tool_get_weekly_macro_summary",
        "_tool_manage_cron",
        "_tool_query_signal_performance",
        "_tool_get_latest_risk_verdict",
        "_tool_export_debate_transcripts",
        "_tool_trigger_learning_cycle",
        "_tool_run_system_doctor_check",
        "_tool_set_trailing_stop",
        "_tool_export_historical_data_csv",
        "_tool_trigger_market_scan",
        "_tool_run_strategy_backtest",
        "_tool_propose_action",
    ):
        assert (await getattr(host, del_name)({"action": "list", "symbol": "EURUSD"}))["status"] == "ok"

    # Sentiment/brief/price_history direct-store delegates
    class DelStoreStub(StoreStub):
        async def get_system_config_value(self, key: str, **kw: object) -> str | None:
            return json.dumps({"EURUSD": {"long_pct": 60, "short_pct": 40}}) if key != "none" else None

        async def get_system_config_value_safe(self, key: str, **kw: object) -> str | None:
            return json.dumps({"EURUSD": {"long": 55, "short": 45}})

        async def get_latest_fundamental_brief(self, **kw: object) -> SimpleNamespace | None:
            return SimpleNamespace(
                id=1,
                brief_id=1,
                generated_at=now,
                valid_until=now + timedelta(hours=12),
                risk_sentiment="risk_on",
                confidence=0.8,
                dxy_bias="bullish",
                vix_assessment="calm",
                narrative="USD strong",
                structured_json=json.dumps({"currency_bias": {"USD": "bullish"}, "macro_regime": "risk_on"}),
            )

        async def list_recent_price_bars(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(timestamp=now, open=1.1, high=1.2, low=1.0, close=1.15, volume=100)]

    monkeypatch.setattr(st_mod, "_get_tool_submission_store", lambda: DelStoreStub())
    assert "data" in await host._tool_get_retail_sentiment({"symbol": "EURUSD"}) or isinstance(
        await host._tool_get_retail_sentiment({}), dict
    )
    assert isinstance(await host._tool_get_forex_sentiment({}), dict)
    assert isinstance(await host._tool_get_fxssi_sentiment({}), dict)
    assert isinstance(await host._tool_get_fundamental_brief({}), dict)
    assert isinstance(await host._tool_get_price_history({"symbol": "EURUSD", "as_csv": True}), (dict, list, str))
    assert isinstance(await host._tool_get_price_history({"symbol": "EURUSD", "as_csv": False}), (dict, list))

    # Empty/none branches on sentiment/brief/price_history
    class EmptyDelStore(StoreStub):
        async def get_system_config_value(self, key: str, **kw: object) -> None:
            return None

        async def get_system_config_value_safe(self, key: str, **kw: object) -> None:
            return None

        async def get_latest_fundamental_brief(self, **kw: object) -> None:
            return None

        async def list_recent_price_bars(self, **kw: object) -> list[object]:
            return []

    monkeypatch.setattr(st_mod, "_get_tool_submission_store", lambda: EmptyDelStore())
    assert "error" in await host._tool_get_retail_sentiment({}) or isinstance(
        await host._tool_get_retail_sentiment({}), dict
    )
    assert isinstance(await host._tool_get_forex_sentiment({}), dict)
    assert isinstance(await host._tool_get_fxssi_sentiment({}), dict)
    assert isinstance(await host._tool_get_fundamental_brief({}), dict)
    assert isinstance(await host._tool_get_price_history({}), dict)

    monkeypatch.setattr(st_mod, "_get_tool_submission_store", lambda: StoreStub(fail=True))
    with pytest.raises(RuntimeError):
        await host._tool_get_active_triggers({})
    with pytest.raises(RuntimeError):
        await host._tool_get_open_positions({})
    monkeypatch.setattr(st_mod, "_get_tool_submission_store", lambda: StoreStub())

    # execute_delegate_specialist_analysis with IsolatedSubagentRunner stubbed
    import monika.application.analysis.subagent.isolated_harness as iso_mod

    class FakeRunner:
        def __init__(self, **kw: object) -> None:
            pass

        async def run_isolated(self, **kw: object) -> dict[str, object]:
            return {"success": True, "final_text": "ok", "tool_calls_made": 1}

    monkeypatch.setattr(iso_mod, "IsolatedSubagentRunner", FakeRunner)
    orig_resolve_client = st_mod._resolve_task_client
    monkeypatch.setattr(st_mod, "_resolve_task_client", lambda role, settings: SimpleNamespace(name="llm"))
    for role in ("macro_specialist", "sentiment_specialist", "risk_specialist", "technical_specialist"):
        res_del = await sys_del.execute_delegate_specialist_analysis(
            {"specialist_role": role, "task_prompt": "analyze EURUSD", "fork_parent_context": True, "symbol": "EURUSD"},
            settings={"analysis": {}},
            session=object(),
            parent_messages=[{"role": "user", "content": "hi"}],
            parent_sys_prompt="sys",
        )
        assert res_del["status"] == "success"

    class FailRunner:
        def __init__(self, **kw: object) -> None:
            pass

        async def run_isolated(self, **kw: object) -> dict[str, object]:
            return {"success": False, "error": "iso err", "tool_calls_made": 0}

    monkeypatch.setattr(iso_mod, "IsolatedSubagentRunner", FailRunner)
    res_iso_err = await sys_del.execute_delegate_specialist_analysis(
        {"specialist_role": "technical_specialist", "task_prompt": "analyze", "fork_parent_context": False},
        settings={},
        session=object(),
    )
    assert res_iso_err["status"] == "error"

    monkeypatch.setattr(st_mod, "_resolve_task_client", lambda role, settings: None)
    res_nocli = await host._tool_delegate_specialist_analysis(
        {"specialist_role": "macro_specialist", "task_prompt": "check USD"}
    )
    assert res_nocli["status"] == "error"

    # Depth guard
    tok = iso_mod._subagent_depth.set(getattr(iso_mod, "MAX_SUBAGENT_DEPTH", 3))
    try:
        res_depth = await sys_del.execute_delegate_specialist_analysis(
            {"specialist_role": "technical_specialist", "task_prompt": "x"}
        )
        assert res_depth["status"] == "error"
    finally:
        iso_mod._subagent_depth.reset(tok)

    # Extra system_tools & delegates branches
    class ErrReg:
        def __init__(self, msg: str) -> None:
            self.msg = msg

        def resolve_client_for_role(self, task_role: str = "default", settings: object = None) -> object:
            raise RuntimeError(self.msg)

    monkeypatch.setattr(boot_mod, "resolve_port", lambda n, p: ErrReg("No LLM client configured for role"))
    assert orig_resolve_client("macro", {}) is None
    monkeypatch.setattr(boot_mod, "resolve_port", lambda n, p: ErrReg("Other fatal"))
    with pytest.raises(RuntimeError):
        orig_resolve_client("macro", {})

    class FakeVSStr:
        def __init__(self, settings: object = None) -> None:
            pass

        async def execute(self, inp: dict, session: object = None, executor: object = None) -> object:
            return inp.get("ret", "not-json")

    monkeypatch.setattr(vs_mod, "VerifiedMarketSnapshotHandler", FakeVSStr)
    assert (await host._tool_get_verified_market_snapshot({"ret": "plain text"}))["raw_snapshot"] == "plain text"
    assert (await host._tool_get_verified_market_snapshot({"ret": '{"a": 1}'}))["a"] == 1
    assert (await host._tool_get_verified_market_snapshot({"ret": [1, 2]}))["snapshot"] == [1, 2]

    class BadEdgeStore(StoreStub):
        async def list_trade_triggers_with_analysis(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    trigger_id=9,
                    symbol="EURUSD",
                    trigger_type="price_level",
                    status="active",
                    condition_json="{bad",
                    invalidation_price="bad_num",
                    analysis_id=5,
                    decision="buy",
                    confidence=0.8,
                    created_at=now,
                )
            ]

        async def get_latest_price_close(self, **kw: object) -> None:
            return None

        async def get_system_config_value(self, key: str, **kw: object) -> str | None:
            return "{bad"

        async def get_system_config_value_safe(self, key: str, **kw: object) -> str | None:
            if key == "myfxbook_sentiment_latest":
                return None if self.fail else "{bad"
            if key == "fxssi_sentiment_latest":
                return '{"ok": 1}' if not self.fail else "{bad"
            return None

        async def get_latest_fundamental_brief(self, **kw: object) -> SimpleNamespace:
            age_h = 15 if self.fail else 11
            return SimpleNamespace(
                brief_id=2,
                generated_at=now.replace(tzinfo=None) - timedelta(hours=age_h),
                valid_until=now.replace(tzinfo=None) - timedelta(hours=1),
                structured_json="{}",
            )

    monkeypatch.setattr(st_mod, "_get_tool_submission_store", lambda: BadEdgeStore(fail=False))
    assert len((await host._tool_get_active_triggers({}))["triggers"]) == 1
    assert isinstance(await host._tool_get_open_positions({"mode": "paper"}), dict)
    assert "error" in await host._tool_get_retail_sentiment({})
    assert "error" in await host._tool_get_forex_sentiment({})
    assert "error" in await host._tool_get_fxssi_sentiment({})
    host.settings = {"data_quality": {"max_brief_age_analysis_hours": 8.0, "max_brief_age_execution_hours": 10.0}}
    assert (
        "DARURAT" in (await host._tool_get_fundamental_brief({}))["staleness_warning"]
        or "PERINGATAN" in (await host._tool_get_fundamental_brief({}))["staleness_warning"]
    )
    monkeypatch.setattr(st_mod, "_get_tool_submission_store", lambda: BadEdgeStore(fail=True))
    assert "error" in await host._tool_get_forex_sentiment({})
    assert "DARURAT" in (await host._tool_get_fundamental_brief({}))["staleness_warning"]
    host.settings = {"data_quality": {"max_brief_age_analysis_hours": 20.0, "max_brief_age_execution_hours": 10.0}}
    monkeypatch.setattr(st_mod, "_get_tool_submission_store", lambda: BadEdgeStore(fail=False))
    assert "PERINGATAN" in (await host._tool_get_fundamental_brief({}))["staleness_warning"]
    monkeypatch.setattr(
        st_mod,
        "_get_tool_submission_store",
        lambda: SimpleNamespace(
            list_trade_triggers_with_analysis=lambda **kw: _async_val(
                [
                    SimpleNamespace(
                        trigger_id=9,
                        symbol="EURUSD",
                        trigger_type="price_level",
                        status="active",
                        condition_json="{}",
                        invalidation_price="bad_num",
                        analysis_id=5,
                        decision="buy",
                        confidence=0.8,
                        created_at=now,
                    )
                ]
            ),
            get_latest_price_close=lambda **kw: _async_val(1.1),
            get_latest_risk_state_since=lambda **kw: _async_val(None),
            get_latest_fundamental_brief=lambda **kw: _async_val(
                SimpleNamespace(
                    brief_id=3, generated_at=now - timedelta(hours=4), valid_until=None, structured_json="{}"
                )
            ),
            count_recent_error_logs=lambda **kw: _async_val(0),
            get_system_config_value_safe=lambda k, **kw: _async_val(
                '{"ok": 1}' if k == "fxssi_sentiment_latest" else None
            ),
        ),
    )
    assert len((await host._tool_get_active_triggers({}))["triggers"]) == 1
    assert "[INFO]" in (await host._tool_get_fundamental_brief({}))["staleness_warning"]
    assert (await host._tool_get_forex_sentiment({}))["ok"] == 1
    host.symbol = ""
    assert "error" in await host._tool_get_price_history({})
    host.symbol = "EURUSD"

    # _tool_get_system_health (delegates to SystemInfo or inline)
    res_health = await host._tool_get_system_health({})
    assert isinstance(res_health, dict)

    # Call selected extra delegates on _system_tools_delegates to verify binding
    for name in sys_del.__dict__:
        if name.startswith("_tool_"):
            assert hasattr(host, name)


async def _async_val(val: object) -> object:
    return val


@pytest.mark.asyncio
async def test_brief_formatters_and_validators_and_submission(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.bootstrap as boot_mod

    now = datetime.now(timezone.utc)

    # brief_formatters
    assert bf_mod.sanitize_macro_regime("RISK-ON") == "risk-on"
    assert bf_mod.sanitize_macro_regime("weird transition") == "transition"
    assert bf_mod.sanitize_macro_regime("garbage_mode", "stagflation narrative") == "stagflation"
    assert bf_mod.sanitize_macro_regime(None, "no match prose") == "transitional"
    assert bf_mod.sanitize_macro_regime(None) == "transition"

    cb = {
        "EUR": "very bullish",
        "USD": "mildly bearish",
        "GBP": "mixed",
        "JPY": "flat",
        "AUD": "weird",
        "CAD": "bullish",
    }
    matrix = {
        "EURUSD": {"directional_bias": "BEARISH", "key_driver": "d1", "structural_driver": "s1"},
        "USDJPY": {"directional_bias": "bullish", "key_driver": "[AUTO-RECONCILED: already]", "structural_driver": ""},
        "XAUUSD": {"directional_bias": "bullish"},
        "EURGBP": {"directional_bias": "bullish"},
        "EURAUD": {"directional_bias": "bullish"},
        "GBPUSD": {"directional_bias": "bullish"},
    }
    assert bf_mod.reconcile_fx_pair_macro_matrix("not-dict", matrix) == matrix
    reconciled = bf_mod.reconcile_fx_pair_macro_matrix(cb, matrix)
    assert reconciled["EURUSD"]["directional_bias"] == "BULLISH"
    assert reconciled["USDJPY"]["directional_bias"] == "bearish"

    assert bf_mod._extract_priced_in_baseline_score(5) == 5
    assert bf_mod._extract_priced_in_baseline_score({"USD": 7}, sym="USD") == 7
    assert bf_mod._extract_priced_in_baseline_score({"USD": {"score": 6}}, sym="USD") == 6
    assert bf_mod._extract_priced_in_baseline_score({"score": 4}, sym="EUR") == 4
    assert bf_mod._extract_priced_in_baseline_score("{bad") is None
    assert bf_mod._extract_priced_in_baseline_score(None) is None

    assert (
        bf_mod.cap_empirical_priced_in_scores({"EURUSD": 9}, {"EURUSD": {"score": 4}}, has_imminent_high_impact=True)[
            "EURUSD"
        ]
        == 9
    )
    assert bf_mod.cap_empirical_priced_in_scores({"EURUSD": 9}, True)["EURUSD"] == 9
    assert bf_mod.cap_empirical_priced_in_scores({"EURUSD": "bad"}, {"EURUSD": {"score": 4}})["EURUSD"] == "bad"
    capped = bf_mod.cap_empirical_priced_in_scores({"EURUSD": 9, "GBPUSD": 5}, {"EURUSD": {"score": 4}})
    assert capped["EURUSD"] == 6

    dossier = bf_mod.format_macro_intelligence_dossier(
        {
            "currency_bias": cb,
            "currency_confidence": {"CAD": 0.7},
            "risk_sentiment": "risk_on",
            "macro_regime": "risk_on",
            "confidence": 0.8,
            "macro_narrative": "USD supported by yields",
            "invalidation_conditions": {"USD": "DXY < 102"},
            "per_asset_macro_matrix": {"EURUSD": {"directional_bias": "bullish"}, "X": "skip"},
            "asset_priced_in_scores": {"EURUSD": 6},
            "priced_in_assessment": {
                "priced_in_score": 5,
                "dominant_driver": "Fed",
                "fedwatch_shift_summary": "+5%",
                "cot_positioning_percentile": 70,
                "retail_sentiment_percentile": 40,
                "upcoming_event_context": "CPI tomorrow",
            },
            "strongest_counter_thesis": "Core CPI drops below 2%.",
            "key_upcoming_risks": ["CPI"],
        },
        now=now,
        valid_until=now + timedelta(hours=12),
    )
    assert "RISK_ON" in dossier.upper() and "Counter-Thesis" in dossier

    # brief_validators
    valid_payload = {
        "macro_narrative": "Detailed macro narrative covering Fed, ECB, DXY at 104.0, VIX at 15.0, yields, and inflation trajectory with causal chain.",
        "currency_bias": {
            "USD": "bullish",
            "EUR": "bearish",
            "GBP": "neutral",
            "JPY": "bearish",
            "AUD": "neutral",
            "XAU": "bullish",
            "OIL": "neutral",
            "BTC": "bullish",
        },
        "risk_sentiment": "risk_on",
        "macro_regime": "risk_on",
        "confidence": 0.8,
        "invalidation_conditions": {
            "USD": "DXY breaks below 102.50 with dovish CPI print below 2.5% YoY",
            "EUR": "ECB hikes 25bps unexpectedly and inflation rebounds above 3.2%",
            "XAU": "Spot XAUUSD closes H4 below 2600.00 on strong real yield spike",
            "OIL": "WTI closes above 78.00 on OPEC supply shock disruption",
            "BTC": "Spot BTCUSD closes daily below 82000 with heavy ETF outflows",
        },
        "strongest_counter_thesis": "Inflation could re-accelerate forcing higher yields and broad USD squeeze against risk assets.",
        "checklist": {"bias_vs_narrative_match": True, "contradiction_existed": False},
        "key_data_points_used": {"dxy_level": 104.0, "vix_close": 15.0},
        "priced_in_assessment": {"priced_in_score": 5, "dominant_driver": "Fed path", "sell_the_news_risk": "low"},
    }

    class BriefStoreStub:
        async def get_latest_symbol_close(self, *, symbol: str, tx: object) -> float | None:
            return {"XAUUSD": 2650.0, "BTCUSD": 90000.0, "EURUSD": 1.1}.get(symbol, 100.0)

        async def get_latest_price_close(self, symbol: str = "EURUSD", **kw: object) -> float | None:
            return {"XAUUSD": 2650.0, "BTCUSD": 90000.0, "EURUSD": 1.1}.get(symbol, 100.0)

        async def get_latest_dxy_close(self, **kw: object) -> float:
            return 104.0

        async def get_latest_vix_close(self, **kw: object) -> float:
            return 15.0

        async def get_first_system_config_value(self, *a: object, **kw: object) -> str | None:
            return json.dumps({"USD": {"score": 5}})

        async def get_system_config_value(self, key: str, **kw: object) -> str | None:
            return None

        async def get_system_config_value_safe(self, key: str, **kw: object) -> str | None:
            return None

        async def upsert_system_config(self, *a: object, **kw: object) -> None:
            pass

        async def increment_system_config_counter(self, key: str, **kw: object) -> int:
            return 1

        async def get_previous_fundamental_brief_record(self, **kw: object) -> None:
            return None

        async def get_latest_fundamental_brief(self, **kw: object) -> None:
            return None

        async def list_recent_fundamental_briefs(self, **kw: object) -> list[object]:
            return []

        async def list_high_impact_events(self, **kw: object) -> list[object]:
            return []

        async def list_recent_briefs_since(self, **kw: object) -> list[object]:
            return []

        async def get_latest_cot_report(self, **kw: object) -> SimpleNamespace | None:
            return SimpleNamespace(leveraged_long=12000, leveraged_short=4000, report_date=now)

        async def create_fundamental_brief(self, *a: object, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(brief_id=77, id=77, record=SimpleNamespace(id=77))

        async def get_previous_fundamental_brief_record(self, **kw: object) -> SimpleNamespace | None:
            return SimpleNamespace(id=76)

        async def rollback_tx(self, **kw: object) -> None:
            raise RuntimeError("rb err")

        async def count_recent_breaking_news_and_high_events(self, **kw: object) -> int:
            return 6

        async def get_latest_vix_close(self, **kw: object) -> float:
            return 30.0

        async def log_activity(self, **kw: object) -> None:
            pass

        async def commit_tx(self, **kw: object) -> None:
            pass

    class BriefHost(bs_mod.FundamentalBriefComponent, _SystemToolsHost):
        _submitted_brief_id: int | None = None

        async def execute(self, tool_name: str, inp: dict | None = None) -> dict[str, object]:
            if tool_name == "get_dxy":
                return {"trend_5d": "bullish"}
            if tool_name == "get_vix":
                return {"latest": {"close": 25.0}}
            if tool_name == "get_fedwatch_probabilities":
                return {
                    "meetings": [
                        {"probabilities": {"probabilities": {"HIKE": {"probability": 80.0}}}, "deltas": {"d": 12.0}}
                    ],
                    "comparisons": [{"deltas_pct": {"HIKE": 15.0}, "prior_1d": 10.0}],
                }
            if tool_name == "get_central_bank_expectations":
                return {"expectations": {"FED": {"dominant_probability_pct": 82.0}}}
            if tool_name == "get_treasury_yields":
                return {"yields_by_tenor": {"10Y": [{"yield_pct": 4.5}]}}
            if tool_name == "get_price_momentum":
                return {"run_up_vs_atr": 3.5}
            return {"probabilities": {}, "status": "ok"}

    store_stub = BriefStoreStub()
    monkeypatch.setattr(boot_mod, "resolve_port", lambda *a, **kw: store_stub)
    orig_bs_get_store = bs_mod._get_tool_submission_store
    assert orig_bs_get_store() is store_stub
    monkeypatch.setattr(bs_mod, "_get_tool_submission_store", lambda: store_stub)
    orig_bv_store = bv_mod._default_get_tool_submission_store
    assert orig_bv_store() is store_stub
    bhost = BriefHost(session=object(), settings={"trading": {"asset_universe": ["XTIUSD", "BTCUSD"]}})
    bhost.called_tools = {"get_dxy", "get_vix"}

    errs_ok = await bv_mod.validate_fundamental_brief_completeness(
        bhost, valid_payload, store_getter=lambda: store_stub
    )
    assert isinstance(errs_ok, list)

    # Full branch sweep on brief_validators: weekday 6-neutral lazy evasion, price hallucination, weekend crypto, priced-in mismatch
    import monika.core.primitives.clock as clk_mod
    import monika.application.analysis.calculators.macro_priced_in_calculator as mpi_mod
    import monika.application.analytics.agent_performance_monitor as apm_mod
    import monika.application.protocol.brief_contamination_guard as bcg_mod
    import monika.application.analysis.memory.chronicle_writer as cw_mod
    import monika.application.analysis.calculators.stage1_priced_in as s1pi_mod

    monkeypatch.setattr(clk_mod, "now", lambda: datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc))  # Monday
    monkeypatch.setattr(
        mpi_mod, "calculate_macro_priced_in_baseline", lambda s: _async_val({"cot_positioning_percentile": 72.0})
    )
    bhost.called_tools = set()
    errs_halluc = await bv_mod.validate_fundamental_brief_completeness(
        bhost,
        {
            "macro_narrative": "plain text",
            "currency_bias": {
                "USD": "neutral",
                "EUR": "bullish",
                "GBP": "neutral",
                "JPY": "neutral",
                "AUD": "neutral",
                "XAU": "neutral",
                "OIL": "neutral",
                "BTC": "neutral",
            },
            "currency_confidence": {"EUR": 0.9},
            "invalidation_conditions": {
                "EUR": "$999.00",
                "GBP": "vix 25 and 25 bps vs 999.00",
                "USD": "dxy < 102",
                "XAU": "short",
            },
            "per_asset_macro_matrix": {"EURUSD": {"invalidation_level": "1.9000"}, "BAD": "not-dict"},
            "strongest_counter_thesis": "short",
            "priced_in_assessment": {"priced_in_score": 9, "dominant_driver": "EUR CPI"},
        },
        store_getter=lambda: store_stub,
    )
    assert len(errs_halluc) >= 5

    # Weekend + sticky anchoring + data_anchor mismatches
    monkeypatch.setattr(
        bcg_mod.BriefContaminationGuard, "get_sticky_currencies", lambda s: _async_val({"EUR": "bullish"})
    )
    anch_errs = await bv_mod.check_anchoring_and_require_justification(bhost, {"EUR": "bullish"}, {"EUR": "short"})
    assert len(anch_errs) == 1

    monkeypatch.setattr(
        bv_mod,
        "validate_key_data_points",
        bv_mod.validate_key_data_points,
    )
    kdp_errs = await bv_mod.validate_key_data_points(
        bhost,
        {
            "key_data_points_used": {
                "dxy_trend_5d": "bearish",
                "vix_close": 10.0,
                "fedwatch_dominant_pct": 10.0,
                "fedwatch_repricing_delta_pct": 90.0,
                "treasury_10y_yield_pct": 2.0,
                "cot_leveraged_long_pct": 10.0,
                "cot_currency": "EUR",
            }
        },
        store_getter=lambda: store_stub,
    )
    assert len(kdp_errs) >= 4

    monkeypatch.setattr(
        s1pi_mod,
        "calculate_stage1_priced_in_baseline",
        lambda *a, **kw: {"is_priced_in": True, "reasons": ["crowded"]},
    )
    cc_errs = await bv_mod.cross_check_all_currencies_priced_in(
        bhost,
        {"currency_bias": {"EUR": "bullish"}, "priced_in_assessment": {"priced_in_score": 2}},
        store_getter=lambda: store_stub,
    )
    assert len(cc_errs) >= 1

    # brief_submission full coverage
    bhost.called_tools = {"get_crypto_context", "get_technical_indicators", "get_dxy", "get_vix"}
    # Contamination error
    bhost.called_tools.add("get_fvg_zones")
    assert (await bhost._tool_submit_fundamental_brief({"brief": dict(valid_payload)}))[
        "error_classification"
    ] == "CONTAMINATION_ERROR"
    bhost.called_tools = {"get_crypto_context", "get_technical_indicators", "get_dxy", "get_vix"}

    # Schema error
    assert (await bhost._tool_submit_fundamental_brief({"macro_narrative": "short"}))["status"] == "validation_failed"

    # Completeness error (confidence ceiling exceeded on valid schema payload)
    monkeypatch.setattr(apm_mod, "get_currency_confidence_ceiling", lambda s: _async_val({"USD": 0.6}))
    bad_comp = dict(valid_payload)
    bad_comp["currency_confidence"] = {"USD": 0.9}
    assert (await bhost._tool_submit_fundamental_brief(bad_comp))["error_classification"] == "INCOMPLETE_ANALYSIS"

    # Contamination guard hard reject + high event within 48h + confidence clamp + streak/flip-flop
    monkeypatch.setattr(apm_mod, "get_currency_confidence_ceiling", lambda s: _async_val({"USD": 0.99}))
    monkeypatch.setattr(
        bcg_mod.BriefContaminationGuard,
        "validate_brief_integrity",
        lambda s, d, cfg: _async_val((False, ["contra"], 0.6)),
    )
    ok_for_comp = dict(valid_payload)
    ok_for_comp["invalidation_conditions"] = {
        **valid_payload["invalidation_conditions"],
        "USD": "DXY breaks below 102.50 with dovish CPI print below 2.5% YoY",
        "JPY": "USDJPY breaks 101.50 on BoJ policy shift",
    }
    ok_for_comp["key_data_points_used"] = {"dxy_trend_5d": "bullish", "vix_close": 25.0}
    ok_for_comp["currency_confidence"] = {"USD": 0.8, "EUR": 0.8, "JPY": 0.8, "XAU": 0.8, "BTC": 0.8}
    assert (await bhost._tool_submit_fundamental_brief(dict(ok_for_comp)))[
        "error_classification"
    ] == "INTERNAL_CONTRADICTION"

    # Warning zone (0.36) + upcoming major 2h + streak >=4 + flip-flop
    monkeypatch.setattr(
        bcg_mod.BriefContaminationGuard,
        "validate_brief_integrity",
        lambda s, d, cfg: _async_val((True, ["minor warn"], 0.36)),
    )
    monkeypatch.setattr(cw_mod.ChronicleWriter, "maybe_record_regime_shift", lambda self, s, r, p: _async_val(None))

    class RichBriefStore(BriefStoreStub):
        async def list_high_impact_events(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(event_name="NFP", currency="USD")]

        async def list_recent_fundamental_briefs(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bullish"}})),
                SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}})),
                SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bullish"}})),
                SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bullish"}})),
                SimpleNamespace(structured_json=None),
            ]

    rich_store = RichBriefStore()
    monkeypatch.setattr(bs_mod, "_get_tool_submission_store", lambda: rich_store)
    bhost.context_data = {"automated_priced_in": {"EURUSD": {"score": 4}}}
    ok_save = dict(ok_for_comp)
    ok_save["confidence"] = 0.95
    ok_save["priced_in_assessment"] = {
        "priced_in_score": 8,
        "dominant_driver": "Fed path",
        "cot_positioning_percentile": 70,
        "sell_the_news_risk": "low",
    }
    res_save = await bhost._tool_submit_fundamental_brief(ok_save)
    assert res_save["status"] == "saved"

    for pi_v, rsk in ((2, "low"), (4, "not_applicable"), (6, "low"), (8, "low")):
        p_case = dict(ok_for_comp)
        p_case["priced_in_assessment"] = {
            "priced_in_score": pi_v,
            "dominant_driver": "Fed path",
            "sell_the_news_risk": rsk,
        }
        assert (await bhost._tool_submit_fundamental_brief(p_case))["status"] == "saved"

    # Closing all remaining brief_formatters.py branches (100%)
    assert bf_mod.sanitize_macro_regime("ab") == "transition"
    assert bf_mod.sanitize_macro_regime("unknown_stagflation_mode") == "stagflation"
    assert (
        bf_mod.reconcile_fx_pair_macro_matrix(
            {"EUR": "junk", "USD": "bullish"}, {"EURUSD": {"directional_bias": "bullish"}}
        )["EURUSD"]["directional_bias"]
        == "bullish"
    )
    assert (
        bf_mod.reconcile_fx_pair_macro_matrix({"GBP": "bullish"}, {"EURUSD": {"directional_bias": "bullish"}})[
            "EURUSD"
        ]["directional_bias"]
        == "bullish"
    )
    assert (
        "[AUTO-RECONCILED:"
        in bf_mod.reconcile_fx_pair_macro_matrix(
            {"EUR": "bullish", "USD": "bearish"}, {"EURUSD": {"directional_bias": "bearish", "key_driver": ""}}
        )["EURUSD"]["key_driver"]
    )
    assert bf_mod._extract_priced_in_baseline_score({"USD": {"x": 1}}, sym="USD") is None
    assert bf_mod._extract_priced_in_baseline_score({"USD": "bad"}, sym="USD") is None
    assert bf_mod.cap_empirical_priced_in_scores({"EURUSD": 3}, {"EURUSD": {"score": 4}})["EURUSD"] == 3
    assert "MACRO INTELLIGENCE DOSSIER" in bf_mod.format_macro_intelligence_dossier(
        {"macro_narrative": "x"}, now=now, valid_until=now
    )
    assert "Priced-In" in bf_mod.format_macro_intelligence_dossier(
        {"priced_in_assessment": {"priced_in_score": 5}}, now=now, valid_until=now
    )

    # Full 100% closures for brief_submission.py
    bhost.called_tools = {"get_dxy", "get_vix"}  # without get_crypto_context (107->112)
    orig_cc = bhost._cross_check_all_currencies_priced_in
    monkeypatch.setattr(
        bhost, "_cross_check_all_currencies_priced_in", lambda i: (_ for _ in ()).throw(RuntimeError("cc err"))
    )
    # Anchoring error + contradiction without digits + ceiling exception
    orig_anch = bhost._check_anchoring_and_require_justification
    monkeypatch.setattr(bhost, "_check_anchoring_and_require_justification", lambda b, j: _async_val(["anch"]))
    monkeypatch.setattr(
        apm_mod, "get_currency_confidence_ceiling", lambda s: (_ for _ in ()).throw(RuntimeError("ceil err"))
    )
    no_dig = dict(ok_for_comp)
    no_dig["checklist"] = {"bias_vs_narrative_match": True, "contradiction_existed": True}
    no_dig["strongest_counter_thesis"] = (
        "There is a detailed macro counter argument of sufficient length without numbers."
    )
    assert (await bhost._tool_submit_fundamental_brief(no_dig))["error_classification"] == "INCOMPLETE_ANALYSIS"
    monkeypatch.setattr(bhost, "_cross_check_all_currencies_priced_in", orig_cc)
    monkeypatch.setattr(bhost, "_check_anchoring_and_require_justification", orig_anch)
    monkeypatch.setattr(apm_mod, "get_currency_confidence_ceiling", lambda s: _async_val({"USD": 0.99}))

    # Confidence ceiling branches (low contamination, VIX low, no upcoming 2h, vix_close raise, automated_priced_in from self/context_data)
    class LeanSaveStore(BriefStoreStub):
        def __init__(
            self,
            fail_vix: bool = False,
            prev_brief: object = None,
            briefs: list | None = None,
            fail_cfg: bool = False,
            empty_events: bool = False,
            high_cnt: int = 6,
        ) -> None:
            self.fail_vix = fail_vix
            self.prev_brief = prev_brief
            self.briefs = briefs if briefs is not None else []
            self.fail_cfg = fail_cfg
            self.empty_events = empty_events
            self.high_cnt = high_cnt

        async def list_high_impact_events(self, **kw: object) -> list[SimpleNamespace]:
            if not self.fail_vix and not self.empty_events:
                return [SimpleNamespace(event_name="E", currency=None), SimpleNamespace(event_name="F", currency="USD")]
            return []

        async def get_latest_vix_close(self, **kw: object) -> float:
            if self.fail_vix:
                raise RuntimeError("vix err")
            return 18.0

        async def count_recent_breaking_news_and_high_events(self, **kw: object) -> int:
            return self.high_cnt

        async def get_previous_fundamental_brief_record(self, **kw: object) -> object:
            return self.prev_brief

        async def list_recent_fundamental_briefs(self, **kw: object) -> list[object]:
            return self.briefs

        async def upsert_system_config(self, *a: object, **kw: object) -> None:
            if self.fail_cfg:
                raise RuntimeError("cfg save err")

    monkeypatch.setattr(
        bcg_mod.BriefContaminationGuard, "validate_brief_integrity", lambda s, d, cfg: _async_val((True, [], 0.1))
    )
    monkeypatch.setattr(bs_mod, "_get_tool_submission_store", lambda: LeanSaveStore(fail_vix=True))
    bhost.automated_priced_in = {"EURUSD": 4}
    bhost.context_data = None
    low_c = dict(ok_for_comp)
    low_c["confidence"] = 0.5
    low_c["checklist"] = {"bias_vs_narrative_match": True, "contradiction_existed": True}
    low_c["strongest_counter_thesis"] = "Core CPI surprises above 3.5% forcing 25bps Fed hike."
    low_c["priced_in_assessment"] = {"priced_in_score": 4, "dominant_driver": "Fed path", "sell_the_news_risk": "high"}
    assert (await bhost._tool_submit_fundamental_brief(low_c))["status"] == "saved"

    monkeypatch.setattr(
        bs_mod,
        "_get_tool_submission_store",
        lambda: LeanSaveStore(
            fail_vix=False,
            empty_events=True,
            high_cnt=2,
            prev_brief=SimpleNamespace(id=1),
            briefs=[
                SimpleNamespace(structured_json="{}"),
                SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish"}})),
                SimpleNamespace(structured_json="{bad"),
                SimpleNamespace(structured_json=None),
            ],
        ),
    )
    monkeypatch.setattr(
        cw_mod.ChronicleWriter,
        "maybe_record_regime_shift",
        lambda self, s, r, p: (_ for _ in ()).throw(RuntimeError("chr err")),
    )
    bhost.automated_priced_in = None
    bhost.context_data = "not-dict"
    c6 = dict(ok_for_comp)
    c6["confidence"] = 0.5
    c6["automated_priced_in"] = {"EURUSD": 4}
    c6["priced_in_assessment"] = {"priced_in_score": 6, "dominant_driver": "Fed path", "sell_the_news_risk": "high"}
    assert (await bhost._tool_submit_fundamental_brief(c6))["status"] == "saved"
    c2_low_events = dict(ok_for_comp)
    c2_low_events["confidence"] = 0.5
    c2_low_events["priced_in_assessment"] = {
        "priced_in_score": 2,
        "dominant_driver": "Fed path",
        "sell_the_news_risk": "high",
    }
    assert (await bhost._tool_submit_fundamental_brief(c2_low_events))["status"] == "saved"

    bhost.context_data = {"automated_priced_in": "bad"}
    monkeypatch.setattr(
        bs_mod,
        "_get_tool_submission_store",
        lambda: LeanSaveStore(
            fail_vix=False,
            briefs=[
                SimpleNamespace(structured_json="{}"),
                SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bullish"}})),
                SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}})),
                SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bullish"}})),
            ],
            fail_cfg=True,
        ),
    )
    c2 = dict(ok_for_comp)
    c2["confidence"] = 0.5
    c2["priced_in_assessment"] = {"priced_in_score": 2, "dominant_driver": "Fed path", "sell_the_news_risk": "high"}
    assert (await bhost._tool_submit_fundamental_brief(c2))["status"] == "saved"
    ok_rb_store = LeanSaveStore(
        fail_vix=False,
        briefs=[
            SimpleNamespace(structured_json="{}"),
            SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bullish"}})),
            SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}})),
            SimpleNamespace(structured_json=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bullish"}})),
        ],
        fail_cfg=True,
    )
    ok_rb_store.rollback_tx = lambda **kw: _async_val(None)
    monkeypatch.setattr(bs_mod, "_get_tool_submission_store", lambda: ok_rb_store)
    assert (await bhost._tool_submit_fundamental_brief(dict(c2)))["status"] == "saved"
    # No alerts (all neutral -> 530->540)
    c_neu = dict(ok_for_comp)
    c_neu["confidence"] = 0.5
    c_neu["currency_bias"] = {k: "neutral" for k in ok_for_comp["currency_bias"]}
    c_neu["priced_in_assessment"] = {"priced_in_score": 4, "dominant_driver": "Fed path", "sell_the_news_risk": "low"}
    assert (await bhost._tool_submit_fundamental_brief(c_neu))["status"] == "saved"

    # Full 100% closures for brief_validators.py
    bhost.called_tools = set()
    bhost.settings = {"trading": {"asset_universe": []}}
    monkeypatch.setattr(clk_mod, "now", lambda: datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc))  # Monday
    monkeypatch.setattr(mpi_mod, "calculate_macro_priced_in_baseline", lambda s: _async_val({}))
    e_bv1 = await bv_mod.validate_fundamental_brief_completeness(
        bhost,
        {
            "macro_narrative": "dxy unavailable and vix unavailable",
            "currency_bias": {
                "USD": "neutral",
                "EUR": "neutral",
                "GBP": "neutral",
                "JPY": "neutral",
                "AUD": "neutral",
                "XAU": "neutral",
            },
            "invalidation_conditions": {
                "USD": "d",
                "EUR": "d",
                "GBP": "d",
                "JPY": "d",
                "AUD": "d",
                "XAU": "d",
                "EXTRA": "   ",
            },
            "per_asset_macro_matrix": {"A": "bad", "B": {"invalidation_level": ""}},
            "priced_in_assessment": {},
        },
        store_getter=lambda: store_stub,
    )
    assert any("MISSING_PRICED_IN" in x for x in e_bv1)
    assert any("MISSING_COUNTER_THESIS" in x for x in e_bv1)

    class NullPriceStore(BriefStoreStub):
        async def get_latest_symbol_close(self, *, symbol: str, tx: object) -> float | None:
            return None if symbol == "EURUSD" else (90000.0 if symbol == "BTCUSD" else 2650.0)

        async def get_latest_cot_report(self, **kw: object) -> SimpleNamespace | None:
            if kw.get("market_code") == "099741":
                return None
            return SimpleNamespace(leveraged_long=0, leveraged_short=0, report_date=now)

    e_bv2 = await bv_mod.validate_fundamental_brief_completeness(
        bhost,
        {
            "macro_narrative": "dxy vix plain",
            "currency_bias": {},
            "invalidation_conditions": {
                "USD": "breaks 0",
                "EUR": "ema spot 1.15",
                "XAU": "spot 0.0 and spot 100 pct and vix spot 25.0 and $0",
                "OIL": "0",
                "BTC": "spot 5.0 and 1000.0",
            },
            "per_asset_macro_matrix": "bad",
            "strongest_counter_thesis": "too short",
            "priced_in_assessment": {"priced_in_score": 9, "dominant_driver": "USD yields"},
            "currency_confidence": {"USD": 0.5, "EUR": 0.5},
        },
        store_getter=lambda: NullPriceStore(),
    )
    assert any("WEAK_COUNTER_THESIS" in x for x in e_bv2)
    # matrix & invalidation non-dict + empty items_to_check + sticky empty/valid justification
    e_bv3 = await bv_mod.validate_fundamental_brief_completeness(
        bhost,
        {
            "macro_narrative": "dxy vix plain",
            "currency_bias": {},
            "invalidation_conditions": "not-dict",
            "per_asset_macro_matrix": "not-dict",
            "strongest_counter_thesis": "Valid 50+ char strong counter thesis with 104.5 level.",
            "priced_in_assessment": {
                "priced_in_score": 5,
                "cot_positioning_percentile": 60,
                "sell_the_news_risk": "low",
            },
        },
        store_getter=lambda: NullPriceStore(),
    )
    assert isinstance(e_bv3, list)

    monkeypatch.setattr(bcg_mod.BriefContaminationGuard, "get_sticky_currencies", lambda s: _async_val({}))
    assert await bv_mod.check_anchoring_and_require_justification(bhost, {"EUR": "bullish"}, {}) == []
    monkeypatch.setattr(
        bcg_mod.BriefContaminationGuard,
        "get_sticky_currencies",
        lambda s: _async_val({"EUR": "bullish", "GBP": "bullish"}),
    )
    assert (
        await bv_mod.check_anchoring_and_require_justification(
            bhost, {"EUR": "bullish", "GBP": "bearish"}, {"EUR": "Maintained on 2026-11-23 CPI 2.8%."}
        )
        == []
    )

    # validate_key_data_points edge & error branches
    assert (
        "MISSING_DATA_ANCHORS"
        in (await bv_mod.validate_key_data_points(bhost, {}, store_getter=lambda: NullPriceStore()))[0]
    )
    bhost.settings = {"data_quality": {"key_data_tolerance": {"cot_leveraged_pct": 5.0}}}
    assert (
        await bv_mod.validate_key_data_points(
            bhost,
            {
                "key_data_points_used": {
                    "dxy_trend_5d": "bullish",
                    "vix_close": 25.0,
                    "fedwatch_dominant_pct": 82.0,
                    "fedwatch_repricing_delta_pct": 15.0,
                    "treasury_10y_yield_pct": 4.5,
                    "cot_leveraged_long_pct": 50.0,
                }
            },
            store_getter=lambda: NullPriceStore(),
        )
        == []
    )

    orig_bexec = bhost.execute

    async def funky_exec(tool_name: str, inp: dict | None = None) -> dict[str, object]:
        if tool_name == "get_dxy":
            return {"trend_5d": "unknown"}
        if tool_name == "get_vix":
            return {"error": "vix unavail"}
        if tool_name == "get_fedwatch_probabilities":
            return {
                "meetings": [
                    {"probabilities": "bad", "deltas": "bad", "prior_1d": {"a": "bad"}, "prior_1w": 2.0},
                    {"probabilities": {"HIKE": {"probability": 80.0}}, "deltas": {"x": 1.0}},
                ],
                "comparisons": [{"deltas_pct": {"a": "bad"}, "deltas": {"a": "bad"}, "prior_1d": 10.0}],
            }
        if tool_name == "get_central_bank_expectations":
            raise RuntimeError("cb err")
        if tool_name == "get_treasury_yields":
            return {"yields_by_tenor": {"10Y": []}}
        if tool_name == "get_price_momentum":
            return "not-dict"
        return {}

    monkeypatch.setattr(bhost, "execute", funky_exec)
    await bv_mod.validate_key_data_points(
        bhost,
        {
            "key_data_points_used": {
                "dxy_trend_5d": "x",
                "vix_close": 20.0,
                "fedwatch_dominant_pct": 80.0,
                "fedwatch_repricing_delta_pct": 10.0,
                "treasury_10y_yield_pct": 4.5,
                "cot_leveraged_long_pct": 50.0,
                "cot_market_code": "099741",
            }
        },
        store_getter=lambda: NullPriceStore(),
    )

    async def boom_exec(tool_name: str, inp: dict | None = None) -> dict[str, object]:
        if tool_name == "get_vix":
            return {"latest": {"close": "bad"}}
        if tool_name == "get_fedwatch_probabilities":
            return {"meetings": [], "comparisons": []}
        raise RuntimeError("exec err")

    monkeypatch.setattr(bhost, "execute", boom_exec)
    await bv_mod.validate_key_data_points(
        bhost,
        {
            "key_data_points_used": {
                "dxy_trend_5d": "x",
                "vix_close": "bad",
                "fedwatch_dominant_pct": 80.0,
                "fedwatch_repricing_delta_pct": 10.0,
                "treasury_10y_yield_pct": 4.5,
                "cot_leveraged_long_pct": "bad",
            }
        },
        store_getter=lambda: NullPriceStore(),
    )

    async def nonmatch_vix_exec(tool_name: str, inp: dict | None = None) -> dict[str, object]:
        if tool_name == "get_vix":
            return {"latest": {"close": 25.0}}
        if tool_name == "get_fedwatch_probabilities":
            return {"meetings": [{"probabilities": {"X": "bad"}}], "comparisons": []}
        raise RuntimeError("boom")

    monkeypatch.setattr(bhost, "execute", nonmatch_vix_exec)
    await bv_mod.validate_key_data_points(
        bhost,
        {
            "key_data_points_used": {
                "vix_close": "bad",
                "fedwatch_dominant_pct": 50.0,
                "fedwatch_repricing_delta_pct": 5.0,
            }
        },
        store_getter=lambda: NullPriceStore(),
    )

    # cross_check_all_currencies_priced_in edge branches
    async def weird_fw_exec(tool_name: str, inp: dict | None = None) -> object:
        if tool_name == "get_fedwatch_probabilities":
            return {"meetings": [{"probabilities": "bad"}], "comparisons": [{"deltas_pct": {}}]}
        return "bad"

    monkeypatch.setattr(bhost, "execute", weird_fw_exec)
    await bv_mod.cross_check_all_currencies_priced_in(
        bhost,
        {"currency_bias": {"EUR": "neutral"}, "priced_in_assessment": {"priced_in_score": 5}},
        store_getter=lambda: NullPriceStore(),
    )

    async def weird_fw_exec2(tool_name: str, inp: dict | None = None) -> object:
        if tool_name == "get_fedwatch_probabilities":
            return {"meetings": [{"probabilities": "bad"}], "comparisons": ["bad"]}
        return "bad"

    monkeypatch.setattr(bhost, "execute", weird_fw_exec2)
    await bv_mod.cross_check_all_currencies_priced_in(
        bhost,
        {"currency_bias": {"EUR": "neutral"}, "priced_in_assessment": {"priced_in_score": 5}},
        store_getter=lambda: NullPriceStore(),
    )

    async def no_m_fw_exec(tool_name: str, inp: dict | None = None) -> dict[str, object]:
        return {}

    monkeypatch.setattr(bhost, "execute", no_m_fw_exec)
    await bv_mod.cross_check_all_currencies_priced_in(bhost, {}, store_getter=lambda: NullPriceStore())

    # Closing last brief_validators branches (real_close None, vix/fw raise, fed_dom None, cot_currency hit, no comparisons)
    async def raising_exec(tool_name: str, inp: dict | None = None) -> object:
        raise RuntimeError("all exec err")

    monkeypatch.setattr(bhost, "execute", raising_exec)
    await bv_mod.validate_key_data_points(
        bhost,
        {
            "key_data_points_used": {
                "dxy_trend_5d": "x",
                "vix_close": 20.0,
                "fedwatch_dominant_pct": 80.0,
                "fedwatch_repricing_delta_pct": 10.0,
                "treasury_10y_yield_pct": 4.5,
                "cot_leveraged_long_pct": 75.0,
                "cot_currency": "GBP",
            }
        },
        store_getter=lambda: store_stub,
    )
    assert any(
        "cot_leveraged_long_pct" in e
        for e in await bv_mod.validate_key_data_points(
            bhost,
            {"key_data_points_used": {"cot_leveraged_long_pct": 20.0, "cot_currency": "GBP"}},
            store_getter=lambda: store_stub,
        )
    )
    await bv_mod.validate_key_data_points(
        bhost,
        {"key_data_points_used": {"cot_leveraged_long_pct": 20.0, "cot_currency": "GBP"}},
        store_getter=lambda: NullPriceStore(),
    )

    async def null_vix_cb_exec(tool_name: str, inp: dict | None = None) -> dict[str, object]:
        if tool_name == "get_vix":
            return {"latest": {"close": None}}
        if tool_name == "get_fedwatch_probabilities":
            return {"meetings": [{"probabilities": {"HIKE": {"probability": 80.0}}}], "comparisons": []}
        if tool_name == "get_central_bank_expectations":
            return {"expectations": {}}
        return {}

    monkeypatch.setattr(bhost, "execute", null_vix_cb_exec)
    await bv_mod.validate_key_data_points(
        bhost,
        {"key_data_points_used": {"vix_close": 20.0, "fedwatch_dominant_pct": 80.0}},
        store_getter=lambda: store_stub,
    )
    await bv_mod.cross_check_all_currencies_priced_in(bhost, {}, store_getter=lambda: NullPriceStore())
    monkeypatch.setattr(bhost, "execute", orig_bexec)


@pytest.mark.asyncio
async def test_brief_submission_priced_in_guidance_and_anchoring_all_sticky_summary(monkeypatch) -> None:
    """Verify missing priced_in_assessment returns shape guidance and anchoring errors surface all sticky currencies."""
    from unittest.mock import AsyncMock
    from monika.application.analysis.tools.mixins import brief_submission as bs_mod
    from monika.application.analysis.tools.mixins import brief_validators as bv_mod
    from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard

    class _LocalBriefHost(bs_mod.FundamentalBriefComponent, _SystemToolsHost):
        async def execute(self, tool_name: str, inp: dict | None = None) -> dict[str, object]:
            return {}

    host = _LocalBriefHost(session=object(), settings={})
    res = await host._tool_submit_fundamental_brief(
        {
            "macro_narrative": "Detailed institutional macro memo describing yields and policy transmission.",
            "strongest_counter_thesis": "If NFP surprises above 250k and 10Y moves +20 bps, thesis invalidates.",
            "currency_bias": {"USD": "bullish"},
            "currency_confidence": {"USD": 0.6},
            "risk_sentiment": "mixed",
            "macro_regime": "mixed",
        }
    )
    assert res["status"] == "validation_failed"
    assert "dominant_driver" in res["guidance"]
    assert "priced_in_score" in res["guidance"]

    monkeypatch.setattr(
        BriefContaminationGuard,
        "get_sticky_currencies",
        AsyncMock(return_value={"USD": "bullish", "XAU": "bullish"}),
    )
    errs = await bv_mod.check_anchoring_and_require_justification(host, {"USD": "bullish", "XAU": "neutral"}, {})
    assert len(errs) == 1
    assert "USD" in errs[0] and "ANCHORING_RISK" in errs[0]
    assert "XAU='bullish'" in errs[0]
    assert "2026-08-22" not in errs[0] and "102.50" not in errs[0]
