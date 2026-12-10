from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.application.analysis.tools.handlers import (
    analysis_submit,
    behavioral_alert_tool,
    broker_profile_tool,
    category_loader,
    chart_bridge_tools,
    db_tools,
    execution_handlers,
    interactive_question,
    phase_transition,
    scratchpad,
    verified_snapshot,
)


@pytest.mark.asyncio
async def test_analysis_submit_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    class ExecStub:
        async def _tool_submit_asset_analysis(self, args: dict[str, object]) -> dict[str, object]:
            calls.append(("exec_asset", args))
            return {"ok": "exec_asset"}

        async def _tool_submit_fundamental_brief(self, args: dict[str, object]) -> dict[str, object]:
            calls.append(("exec_fund", args))
            return {"ok": "exec_fund"}

        async def _tool_get_fundamental_brief(self, args: dict[str, object]) -> dict[str, object]:
            calls.append(("exec_get", args))
            return {"ok": "exec_get"}

    class FakeToolExecutor:
        def __init__(self, session: object = None) -> None:
            self.session = session

        async def _tool_submit_asset_analysis(self, args: dict[str, object]) -> dict[str, object]:
            calls.append(("sess_asset", args))
            return {"ok": "sess_asset"}

        async def _tool_submit_fundamental_brief(self, args: dict[str, object]) -> dict[str, object]:
            calls.append(("sess_fund", args))
            return {"ok": "sess_fund"}

        async def _tool_get_fundamental_brief(self, args: dict[str, object]) -> dict[str, object]:
            calls.append(("sess_get", args))
            return {"ok": "sess_get"}

    import monika.application.analysis.tools.tool_executor as te_mod

    monkeypatch.setattr(te_mod, "ToolExecutor", FakeToolExecutor)

    ex = ExecStub()
    assert await analysis_submit.SubmitAssetAnalysisHandler().execute({"a": 1}, None, executor=ex) == {
        "ok": "exec_asset"
    }
    assert await analysis_submit.SubmitFundamentalBriefHandler().execute({"b": 2}, None, executor=ex) == {
        "ok": "exec_fund"
    }
    assert await analysis_submit.GetFundamentalBriefHandler().execute({"c": 3}, None, executor=ex) == {"ok": "exec_get"}

    sess = object()
    assert await analysis_submit.handle_submit_asset_analysis({"a": 1}, session=sess) == {"ok": "sess_asset"}
    assert await analysis_submit.handle_submit_fundamental_brief({"b": 2}, session=sess) == {"ok": "sess_fund"}
    assert await analysis_submit.handle_get_fundamental_brief({"c": 3}, session=sess) == {"ok": "sess_get"}

    assert "error" in await analysis_submit.handle_submit_asset_analysis({})
    assert "error" in await analysis_submit.handle_submit_fundamental_brief({})
    assert "error" in await analysis_submit.handle_get_fundamental_brief({})
    assert len(calls) == 6


@pytest.mark.asyncio
async def test_behavioral_alert_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[dict[str, object]] = []

    class StoreStub:
        async def create_behavioral_quarantine_preference(self, **kwargs: object) -> None:
            recorded.append(dict(kwargs))

    orig_store_fn = behavioral_alert_tool._store
    monkeypatch.setattr(behavioral_alert_tool, "_store", lambda: StoreStub())

    res_warn = await behavioral_alert_tool.CreateBehavioralAlertHandler().execute(
        {"alert_type": "FOMO", "action_mode": "WARN_ONLY", "quarantine_hours": 1.5},
        session=object(),
    )
    assert res_warn["quarantine_applied"] is False
    assert res_warn["quarantine_until"] is None

    res_quar = await behavioral_alert_tool.CreateBehavioralAlertHandler().execute(
        {"alert_type": "REVENGE_TRADING", "action_mode": "QUARANTINE"},
        session=object(),
    )
    assert res_quar["quarantine_applied"] is True
    assert res_quar["quarantine_until"] is not None
    assert len(recorded) == 1

    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda name, port: StoreStub())
    assert orig_store_fn() is not None


@pytest.mark.asyncio
async def test_broker_profile_tool() -> None:
    handler = broker_profile_tool.CompareBrokerSpreadProfilesHandler()
    res = await handler.execute({"symbols": ["EURUSD", "AUDCAD"]}, session=None)
    assert res["status"] == "success"
    assert len(res["comparison_results"]) == 2
    assert res["comparison_results"][1]["recommended_account_type"] == "ECN_ACCOUNT"


@pytest.mark.asyncio
async def test_category_loader_and_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.tools.composite_tools as ct_mod
    import monika.application.analysis.tools.tool_registry as tr_mod

    class FakeReg:
        def load_category(self, category: str) -> dict[str, object]:
            return {"loaded": category}

        def search_tools(self, query: str = "", limit: int = 5) -> list[dict[str, object]]:
            return [{"query": query, "limit": limit}]

        def describe_tool(self, tool_name: str) -> dict[str, object] | None:
            return {"name": tool_name} if tool_name == "known" else None

    monkeypatch.setattr(tr_mod, "ProgressiveToolRegistry", FakeReg)

    async def fake_market_ctx(executor: object, symbol: str) -> dict[str, object]:
        return {"ctx": symbol}

    async def fake_inst_data(executor: object, symbol: str, cot_code: object = None) -> dict[str, object]:
        return {"inst": symbol, "cot": cot_code}

    async def fake_macro_rates(executor: object, currencies: object = None) -> dict[str, object]:
        return {"rates": currencies}

    async def fake_macro_sent(executor: object, symbols: object = None) -> dict[str, object]:
        return {"sent": symbols}

    async def fake_macro_events(executor: object, days_ahead: int = 3, hours_back: int = 24) -> dict[str, object]:
        return {"days": days_ahead, "hours": hours_back}

    async def fake_crypto(executor: object, symbols: object = None) -> dict[str, object]:
        return {"crypto": symbols}

    async def fake_portfolio(executor: object, symbol: object = None) -> dict[str, object]:
        return {"portfolio": symbol}

    monkeypatch.setattr(ct_mod, "execute_market_context", fake_market_ctx)
    monkeypatch.setattr(ct_mod, "execute_institutional_data", fake_inst_data)
    monkeypatch.setattr(ct_mod, "execute_macro_rates", fake_macro_rates)
    monkeypatch.setattr(ct_mod, "execute_macro_sentiment", fake_macro_sent)
    monkeypatch.setattr(ct_mod, "execute_macro_events", fake_macro_events)
    monkeypatch.setattr(ct_mod, "execute_crypto_context", fake_crypto)
    monkeypatch.setattr(ct_mod, "execute_portfolio_state", fake_portfolio)

    class ExecResolved:
        symbol = "GBPUSD"

        def _resolve_symbol(self, args: dict[str, object]) -> str:
            return str(args.get("resolved", ""))

    assert await category_loader.LoadToolCategoryHandler().execute({"category": "MACRO"}, None) == {"loaded": "MACRO"}
    assert await category_loader.GetMarketContextHandler().execute({"symbol": "AUDUSD"}, None) == {"ctx": "AUDUSD"}
    assert await category_loader.GetMarketContextHandler().execute(
        {"resolved": "XAUUSD"}, None, executor=ExecResolved()
    ) == {"ctx": "XAUUSD"}
    assert await category_loader.GetMarketContextHandler().execute({}, None, executor=ExecResolved()) == {
        "ctx": "GBPUSD"
    }
    assert await category_loader.GetInstitutionalDataHandler().execute({"symbol": "NZDUSD"}, None) == {
        "inst": "NZDUSD",
        "cot": None,
    }
    assert await category_loader.GetInstitutionalDataHandler().execute(
        {"resolved": "EURUSD", "cot_code": "099"}, None, executor=ExecResolved()
    ) == {"inst": "EURUSD", "cot": "099"}
    assert await category_loader.GetInstitutionalDataHandler().execute(
        {"symbol": "USDJPY"}, None, executor=ExecResolved()
    ) == {"inst": "USDJPY", "cot": None}
    assert await category_loader.GetMacroRatesHandler().execute({"currencies": ["USD"]}, None) == {"rates": ["USD"]}
    assert await category_loader.GetMacroSentimentHandler().execute({"symbols": ["DXY"]}, None) == {"sent": ["DXY"]}
    assert await category_loader.GetMacroEventsHandler().execute({"days_ahead": 5, "hours_back": 12}, None) == {
        "days": 5,
        "hours": 12,
    }
    assert await category_loader.GetCryptoContextHandler().execute({"symbols": ["BTCUSD"]}, None) == {
        "crypto": ["BTCUSD"]
    }
    assert await category_loader.GetPortfolioStateHandler().execute({"symbol": "XAUUSD"}, None) == {
        "portfolio": "XAUUSD"
    }
    assert await category_loader.SearchToolsHandler().execute({"query": "rsi", "limit": 3}, None) == [
        {"query": "rsi", "limit": 3}
    ]
    assert await category_loader.DescribeToolHandler().execute({"tool_name": "known"}, None) == {"name": "known"}
    assert "error" in await category_loader.DescribeToolHandler().execute({"tool_name": "missing"}, None)


@pytest.mark.asyncio
async def test_chart_bridge_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import monika.application.analysis.tools.domain.multimodal_tools as mm_mod
    import monika.application.analysis.tools.handlers.market_data_handlers.charts as charts_mod
    import monika.application.bootstrap as boot_mod

    class BadClient:
        pass

    class GoodObjClient:
        def get_chart_objects(self, symbol: str) -> dict[str, object]:
            return {"status": "success", "symbol": symbol, "objects": ["HL1"], "count": 1}

    class FailingObjClient:
        def get_chart_objects(self, symbol: str) -> dict[str, object]:
            raise RuntimeError("mt5 down")

    monkeypatch.setattr(
        boot_mod,
        "resolve_port",
        lambda name, port: SimpleNamespace(get_broker_client=lambda: BadClient()),
    )
    res_bad = await chart_bridge_tools.handle_get_mt5_chart_objects({"symbol": "eurusd"})
    assert res_bad["count"] == 0

    res_good = await chart_bridge_tools.handle_get_mt5_chart_objects({"symbol": "xauusd"}, mt5_client=GoodObjClient())
    assert res_good["count"] == 1

    res_fail = await chart_bridge_tools.handle_get_mt5_chart_objects(
        {"symbol": "xauusd"}, executor=SimpleNamespace(mt5_client=FailingObjClient())
    )
    assert "mt5 down" in res_fail["note"]

    # Screenshot tests
    async def fake_vision(inp: object, context: object = None) -> dict[str, object]:
        return {"vision": "ok"}

    monkeypatch.setattr(mm_mod, "handle_chart_vision_analyze", fake_vision)

    res_unavail = await chart_bridge_tools.handle_capture_mt5_chart_screenshot({"symbol": "XAUUSD"})
    assert res_unavail["status"] == "unavailable"

    class EmptyPathShotClient:
        async def capture_chart_screenshot(self, **kwargs: object) -> dict[str, object]:
            return {"success": True, "filepath": ""}

    res_empty = await chart_bridge_tools.handle_capture_mt5_chart_screenshot(
        {"symbol": "XAUUSD"}, mt5_client=EmptyPathShotClient()
    )
    assert res_empty["status"] == "error"

    img_file = tmp_path / "chart.png"
    img_file.write_bytes(b"png")

    class SuccessShotClient:
        async def capture_chart_screenshot(self, **kwargs: object) -> dict[str, object]:
            return {"success": True, "filepath": str(img_file)}

    res_ok = await chart_bridge_tools.handle_capture_mt5_chart_screenshot(
        {"symbol": "XAUUSD"}, mt5_client=SuccessShotClient()
    )
    assert res_ok["status"] == "success"
    assert res_ok["vision_payload"] == {"vision": "ok"}

    class FailedShotClient:
        async def capture_chart_screenshot(self, **kwargs: object) -> dict[str, object]:
            return {"success": False, "reason": "no_gui"}

    class ExecPlotOk:
        mt5_client = FailedShotClient()

        async def execute(self, tool_name: str, args: dict[str, object]) -> dict[str, object]:
            return {"status": "success", "file_path": str(img_file)}

    res_fb_exec = await chart_bridge_tools.handle_capture_mt5_chart_screenshot(
        {"symbol": "XAUUSD"}, executor=ExecPlotOk()
    )
    assert res_fb_exec["status"] == "success"
    assert "SMC Candlestick" in res_fb_exec["message"]

    class ExecPlotRaise:
        mt5_client = FailedShotClient()

        async def execute(self, tool_name: str, args: dict[str, object]) -> dict[str, object]:
            raise RuntimeError("exec plot fail")

    async def fake_direct_plot_no_file(args: dict[str, object], **ctx: object) -> dict[str, object]:
        return {"status": "success", "file_path": str(tmp_path / "missing.png")}

    monkeypatch.setattr(charts_mod, "handle_plot_price_chart", fake_direct_plot_no_file)
    res_no_file = await chart_bridge_tools.handle_capture_mt5_chart_screenshot(
        {"symbol": "XAUUSD"}, executor=ExecPlotRaise()
    )
    assert res_no_file["status"] == "success"
    assert "missing.png" in res_no_file["file_path"]

    async def fake_direct_plot_raise(args: dict[str, object], **ctx: object) -> dict[str, object]:
        raise RuntimeError("direct plot fail")

    monkeypatch.setattr(charts_mod, "handle_plot_price_chart", fake_direct_plot_raise)
    res_both_fail = await chart_bridge_tools.handle_capture_mt5_chart_screenshot(
        {"symbol": "XAUUSD"}, mt5_client=FailedShotClient()
    )
    assert res_both_fail == {"success": False, "reason": "no_gui"}

    registered: list[object] = []
    chart_bridge_tools.register_chart_bridge_tools(registry=SimpleNamespace(register=registered.append))
    assert len(registered) == 2


@pytest.mark.asyncio
async def test_db_tools_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.config.settings as settings_mod

    class StoreStub:
        def get_table_model_map(self) -> dict[str, type]:
            return {"system_config": dict}

        def serialize_table_row(self, row: object, columns: list[str] | None = None) -> dict[str, object]:
            return {"row": str(row), "columns": columns}

        def inspect_database_schema(self, table_filter: str | None = None) -> dict[str, object]:
            return {"status": "success", "table_filter": table_filter}

        async def read_table_records(self, **kwargs: object) -> dict[str, object]:
            return {"status": "success", "table": kwargs["table_name"], "limit": kwargs["limit"]}

        async def execute_readonly_sql(self, tx: object, sql: str) -> dict[str, object]:
            return {"status": "success", "sql": sql}

        async def create_database_backup(self, settings: object, force: bool = True) -> dict[str, object]:
            if force:
                return {"success": True, "path": "backup.dump"}
            return {"status": "skipped", "skipped": True}

    orig_db_store = db_tools._store
    monkeypatch.setattr(db_tools, "_store", lambda: StoreStub())
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda name, port: StoreStub())
    assert orig_db_store() is not None
    assert db_tools.get_table_model_map() == {"system_config": dict}
    assert db_tools._serialize_row({"a": 1}, ["a"])["columns"] == ["a"]

    admin = SimpleNamespace(is_admin=True, session=object())
    non_admin = SimpleNamespace(is_admin=False, session=object())

    assert (await db_tools.InspectDatabaseSchemaHandler().execute({}, None, executor=non_admin))["is_admin"] is False
    assert (await db_tools.InspectDatabaseSchemaHandler().execute({"table_name": "risk_state"}, None, executor=admin))[
        "table_filter"
    ] == "system_config"

    assert (await db_tools.ReadDatabaseRecordsHandler().execute({"table_name": "signals"}, None, executor=non_admin))[
        "is_admin"
    ] is False
    assert (await db_tools.ReadDatabaseRecordsHandler().execute({"table_name": "signals"}, None))["status"] == "error"
    res_read = await db_tools.ReadDatabaseRecordsHandler().execute(
        {"table_name": "signals", "limit": 200}, None, executor=admin
    )
    assert res_read["table"] == "mt5_signals"
    assert res_read["limit"] == 50

    assert (await db_tools.QueryDatabaseSqlHandler().execute({"sql": "SELECT 1"}, None, executor=non_admin))[
        "is_admin"
    ] is False
    assert (await db_tools.QueryDatabaseSqlHandler().execute({"sql": ""}, None, executor=admin))["status"] == "error"
    assert (await db_tools.QueryDatabaseSqlHandler().execute({"sql": "PRAGMA table_info(x)"}, None, executor=admin))[
        "status"
    ] == "error"
    assert (await db_tools.QueryDatabaseSqlHandler().execute({"sql": "SELECT 1; DROP TABLE x"}, None, executor=admin))[
        "status"
    ] == "error"
    assert (await db_tools.QueryDatabaseSqlHandler().execute({"sql": "SELECT 1"}, None))["status"] == "error"
    res_sql_clamp = await db_tools.QueryDatabaseSqlHandler().execute(
        {"sql": "SELECT * FROM system_config LIMIT 200"}, None, executor=admin
    )
    assert "LIMIT 50" in res_sql_clamp["sql"]
    res_sql_add = await db_tools.QueryDatabaseSqlHandler().execute(
        {"sql": "SELECT * FROM system_config"}, None, executor=admin
    )
    assert res_sql_add["sql"].endswith("LIMIT 50")
    res_sql_keep = await db_tools.QueryDatabaseSqlHandler().execute(
        {"sql": "SELECT * FROM system_config LIMIT 5"}, None, executor=admin
    )
    assert res_sql_keep["sql"].endswith("LIMIT 5")

    monkeypatch.setattr(settings_mod, "load_settings", lambda: {})
    assert (await db_tools.BackupDatabaseHandler().execute({}, None, executor=non_admin))["is_admin"] is False
    assert (await db_tools.BackupDatabaseHandler().execute({"force": True}, None, executor=admin))[
        "status"
    ] == "success"
    assert (await db_tools.BackupDatabaseHandler().execute({"force": False}, None, executor=admin))[
        "status"
    ] == "skipped"

    class FailBackupStore(StoreStub):
        async def create_database_backup(self, settings: object, force: bool = True) -> dict[str, object]:
            raise RuntimeError("pg_dump missing")

    monkeypatch.setattr(db_tools, "_store", lambda: FailBackupStore())
    res_bkp_err = await db_tools.BackupDatabaseHandler().execute({}, None, executor=admin)
    assert res_bkp_err["status"] == "error"
    assert "pg_dump missing" in res_bkp_err["error"]


@pytest.mark.asyncio
async def test_execution_handlers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import monika.core.config.settings as settings_mod
    import monika.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_repo_root", lambda: tmp_path)
    monkeypatch.setattr(
        settings_mod, "load_settings", lambda: {"mt5": {"path": str(tmp_path / "mt5" / "terminal64.exe")}}
    )
    monkeypatch.delenv("MT5_PATH", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)

    # 1. Compile MQL5 EA
    assert (await execution_handlers.CompileMql5EaHandler().execute({}, None))["status"] == "error"

    default_ea = tmp_path / "src" / "monika" / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.mq5"
    default_ea.parent.mkdir(parents=True)
    default_ea.write_text("// ea", encoding="utf-8")

    # Avoid probing host Program Files metaeditor when checking unavailable path
    real_exists = Path.exists

    def fake_exists_no_editor(p: Path) -> bool:
        if "metaeditor" in p.name.lower():
            return False
        return real_exists(p)

    monkeypatch.setattr(Path, "exists", fake_exists_no_editor)
    res_unavail = await execution_handlers.CompileMql5EaHandler().execute({}, None)
    assert res_unavail["status"] == "unavailable"
    monkeypatch.setattr(Path, "exists", real_exists)

    bad_src = tmp_path / "missing.mq5"
    assert (await execution_handlers.CompileMql5EaHandler().execute({"source_path": str(bad_src)}, None))[
        "status"
    ] == "unavailable"

    default_ea.unlink()
    assert (await execution_handlers.CompileMql5EaHandler().execute({"source_path": str(bad_src)}, None))[
        "status"
    ] == "error"

    txt_file = tmp_path / "note.txt"
    txt_file.write_text("hi", encoding="utf-8")
    assert (await execution_handlers.CompileMql5EaHandler().execute({"source_path": str(txt_file)}, None))[
        "status"
    ] == "error"

    mt5_dir = tmp_path / "mt5"
    mt5_dir.mkdir()
    editor = mt5_dir / "metaeditor64.exe"
    editor.write_text("exe", encoding="utf-8")
    ea_src = tmp_path / "MyEA.mq5"
    ea_src.write_text("// code", encoding="utf-8")
    log_path = tmp_path / "MyEA_compile.log"
    log_path.write_text("compiled ok", encoding="utf-16-le")
    ex5_path = tmp_path / "MyEA.ex5"
    ex5_path.write_bytes(b"1234")

    async def fake_subproc_ok(cmd: list[str], timeout: int = 60) -> tuple[int, str, str]:
        return (0, "stdout", "")

    monkeypatch.setattr(settings_mod, "load_settings", lambda: {})
    assert (await execution_handlers.CompileMql5EaHandler().execute({"source_path": str(ea_src)}, None))["status"] in (
        "unavailable",
        "success",
    )
    monkeypatch.setattr(
        settings_mod, "load_settings", lambda: {"mt5": {"path": str(tmp_path / "mt5" / "terminal64.exe")}}
    )
    monkeypatch.setattr(execution_handlers, "safe_subprocess_run", fake_subproc_ok)
    log_path.unlink()
    res_comp_ok_nolog = await execution_handlers.CompileMql5EaHandler().execute({"source_path": str(ea_src)}, None)
    assert res_comp_ok_nolog["status"] == "success"
    log_path.write_text("compiled ok", encoding="utf-16-le")
    res_comp_ok = await execution_handlers.CompileMql5EaHandler().execute({"source_path": str(ea_src)}, None)
    assert res_comp_ok["status"] == "success"
    assert res_comp_ok["compiled"] is True

    # Force utf-16-le read failure -> utf-8 fallback and missing ex5 -> failed
    ex5_path.unlink()
    orig_read_text = Path.read_text

    def fake_read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self == log_path and kwargs.get("encoding") == "utf-16-le":
            raise UnicodeError("bad utf16")
        return orig_read_text(self, encoding="utf-8")

    monkeypatch.setattr(Path, "read_text", fake_read_text)
    res_comp_fail = await execution_handlers.CompileMql5EaHandler().execute({"source_path": str(ea_src)}, None)
    assert res_comp_fail["status"] == "failed"
    monkeypatch.setattr(Path, "read_text", orig_read_text)

    async def fake_subproc_err(cmd: list[str], timeout: int = 60) -> tuple[int, str, str]:
        raise RuntimeError("boom")

    monkeypatch.setattr(execution_handlers, "safe_subprocess_run", fake_subproc_err)
    assert (await execution_handlers.CompileMql5EaHandler().execute({"source_path": str(ea_src)}, None))[
        "status"
    ] == "error"

    # deploy=True delegates cleanly to BrokerEaInstallerPort.sync_and_deploy_ea
    from monika.domain.ports.onboarding_infra_port import EaCompileResultDTO, EaSyncResultDTO

    class _FakeSyncPort:
        def discover_terminals(self, **_kw: object) -> tuple[()]:
            return ()

        def install_ea(self, **_kw: object) -> None:
            return None

        def check_ea_heartbeat(self, **_kw: object) -> tuple[bool, bool]:
            return True, True

        def compile_ea_if_needed(self, **_kw: object) -> EaCompileResultDTO:
            return EaCompileResultDTO(True, False, str(ea_src), None, "", None, "", "ok")

        def sync_and_deploy_ea(self, **_kw: object) -> EaSyncResultDTO:
            return EaSyncResultDTO(
                compile_result=EaCompileResultDTO(True, False, str(ea_src), None, "abc", "ed", "0 errors", "ok"),
                terminals=(),
                any_updated=True,
                any_restarted=False,
                message="synced",
            )

    monkeypatch.setattr(execution_handlers, "resolve_port", lambda *_a: _FakeSyncPort())
    res_deploy = await execution_handlers.CompileMql5EaHandler().execute(
        {"deploy": True, "source_path": str(ea_src)}, None
    )
    assert res_deploy["status"] == "success" and res_deploy["any_updated"] is True
    monkeypatch.setattr(
        execution_handlers,
        "resolve_port",
        lambda *_a: SimpleNamespace(
            discover_terminals=lambda **_k: (),
            install_ea=lambda **_k: None,
            check_ea_heartbeat=lambda **_k: (True, True),
            compile_ea_if_needed=lambda **_k: EaCompileResultDTO(False, False, "", None, "", None, "", "fail"),
            sync_and_deploy_ea=lambda **_k: EaSyncResultDTO(None, (), False, False, "sync failed"),
        ),
    )
    res_deploy_none = await execution_handlers.CompileMql5EaHandler().execute({"deploy": True}, None)
    assert res_deploy_none["status"] == "failed"

    # 2. MT5 broker logs
    res_not_found = await execution_handlers.GetMt5BrokerLogsHandler().execute({"date": "20261124"}, None)
    assert res_not_found["status"] == "not_found"

    appdata_dir = tmp_path / "appdata"
    term_base = appdata_dir / "MetaQuotes" / "Terminal"
    (term_base / "EMPTY_INST").mkdir(parents=True)
    (term_base / "NO_FILE_INST" / "Logs").mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(appdata_dir))
    assert (await execution_handlers.GetMt5BrokerLogsHandler().execute({"date": "20261124"}, None))[
        "status"
    ] == "not_found"
    monkeypatch.setattr(settings_mod, "load_settings", lambda: {})
    assert (await execution_handlers.GetMt5BrokerLogsHandler().execute({"date": "20261124"}, None))[
        "status"
    ] == "not_found"
    monkeypatch.setattr(
        settings_mod, "load_settings", lambda: {"mt5": {"path": str(tmp_path / "mt5" / "terminal64.exe")}}
    )

    term_logs = term_base / "INST1" / "Logs"
    term_logs.mkdir(parents=True)
    log1 = term_logs / "20261124.log"
    log1.write_text("L1\nL2\nL3\n", encoding="utf-16-le")
    install_logs = mt5_dir / "Logs"
    install_logs.mkdir()
    (install_logs / "20261124.log").write_text("L4\n", encoding="utf-8")

    res_logs = await execution_handlers.GetMt5BrokerLogsHandler().execute({"date": "20261124", "lines": 2}, None)
    assert res_logs["status"] == "success"
    assert res_logs["returned_lines"] == 2

    def fake_log_read_fallback(self: Path, *args: object, **kwargs: object) -> str:
        if kwargs.get("encoding") == "utf-16-le":
            raise OSError("utf16 fail")
        return "single line"

    monkeypatch.setattr(Path, "read_text", fake_log_read_fallback)
    res_logs_fb = await execution_handlers.GetMt5BrokerLogsHandler().execute({"date": "20261124", "lines": 5}, None)
    assert res_logs_fb["returned_lines"] == 1

    def fake_log_read_crash(self: Path, *args: object, **kwargs: object) -> str:
        raise OSError("disk error")

    monkeypatch.setattr(Path, "read_text", fake_log_read_crash)
    assert (await execution_handlers.GetMt5BrokerLogsHandler().execute({"date": "20261124"}, None))["status"] == "error"
    monkeypatch.setattr(Path, "read_text", orig_read_text)

    # 3. MT5 terminal info
    monkeypatch.setattr(
        execution_handlers, "resolve_port", lambda name, port: SimpleNamespace(get_terminal_info=lambda: None)
    )
    assert (await execution_handlers.GetMt5TerminalInfoHandler().execute({}, None))["status"] == "offline"

    class AsDictTerm:
        def _asdict(self) -> dict[str, object]:
            return {"trade_allowed": True, "connected": True, "ping_last": 15000}

    monkeypatch.setattr(
        execution_handlers, "resolve_port", lambda name, port: SimpleNamespace(get_terminal_info=lambda: AsDictTerm())
    )
    res_on = await execution_handlers.GetMt5TerminalInfoHandler().execute({}, None)
    assert res_on["status"] == "online"
    assert res_on["ping_last_ms"] == 15.0

    monkeypatch.setattr(
        execution_handlers,
        "resolve_port",
        lambda name, port: SimpleNamespace(
            get_terminal_info=lambda: SimpleNamespace(trade_allowed=False, connected=False)
        ),
    )
    res_off_btn = await execution_handlers.GetMt5TerminalInfoHandler().execute({}, None)
    assert res_off_btn["algo_trading_button"] == "Merah (Mati)"

    monkeypatch.setattr(
        execution_handlers,
        "resolve_port",
        lambda name, port: SimpleNamespace(get_terminal_info=lambda: (_ for _ in ()).throw(RuntimeError("port err"))),
    )
    assert (await execution_handlers.GetMt5TerminalInfoHandler().execute({}, None))["status"] == "error"


@pytest.mark.asyncio
async def test_interactive_question_hub_and_handler() -> None:
    interactive_question.InteractiveQuestionHub.reset()
    hub = interactive_question.InteractiveQuestionHub.get_instance()
    assert hub.submit_answer("unknown", "x") is False

    waiter = interactive_question.TimedQuestionWait(max_queue_size=2)
    ev1 = waiter.register("q1")
    ev2 = waiter.register("q2")
    ev2.set()
    waiter.register("q3")
    assert ev1.is_set()
    waiter.register("q4")
    assert waiter.resolve_answer("q4", "B") is True
    assert await waiter.await_answer("q4", timeout_seconds=1.0) == (True, "B")
    assert await waiter.await_answer("q_timeout", timeout_seconds=0.01, fallback="DEF") == (False, "DEF")

    assert (await interactive_question.handle_ask_question())["status"] == "error"

    model_input = interactive_question.AskQuestionInput(
        questions=[interactive_question.SingleQuestionSpec(question="Pick?", options=["A", "B (Recommended)"])]
    )
    res_model = await interactive_question.handle_ask_question(model_input)
    assert res_model["questions"][0]["recommended"] == "B (Recommended)"

    res_list = await interactive_question.handle_ask_question(
        [{"question": "Q1", "options": ["Opt1"]}, "not_a_dict"],
        question_id="q_custom",
        wait_timeout_seconds=0.01,
        waiter=waiter,
    )
    assert res_list["status"] == "timed_out_default"
    assert res_list["selected_answer"] == "Opt1"

    assert (await interactive_question.handle_ask_question({"question": "D?", "options": []}))["questions"][0][
        "recommended"
    ] is None
    assert (await interactive_question.handle_ask_question(questions=[{"question": "K1", "options": ["X"]}]))[
        "question_count"
    ] == 1
    assert (await interactive_question.handle_ask_question(questions_list=[{"question": "K2", "options": ["Y"]}]))[
        "question_count"
    ] == 1

    # Answered before timeout
    async def resolve_soon() -> None:
        await asyncio.sleep(0.01)
        hub.submit_answer("q_ans", "Yes")

    task = asyncio.create_task(resolve_soon())
    res_ans = await interactive_question.handle_ask_question(
        question="Confirm?",
        options=["Yes", "No"],
        question_id="q_ans",
        wait_timeout_seconds=1.0,
    )
    await task
    assert res_ans["status"] == "answered"
    assert res_ans["selected_answer"] == "Yes"
    interactive_question.InteractiveQuestionHub.reset()


@pytest.mark.asyncio
async def test_phase_transition_and_scratchpad(monkeypatch: pytest.MonkeyPatch) -> None:
    res_phase = await phase_transition.TransitionAnalysisPhaseHandler().execute(
        {"target_phase": 3, "rationale": "ready"}, session=None
    )
    assert res_phase["target_phase"] == 3

    from monika.application.analysis.memory.working_scratchpad import WorkingScratchpad

    monkeypatch.setattr(WorkingScratchpad, "update_scratchpad", lambda sym, args: {"sym": sym})
    monkeypatch.setattr(WorkingScratchpad, "read_scratchpad", lambda sym: {"sym": sym})
    monkeypatch.setattr(WorkingScratchpad, "get_summary_text", lambda sym: f"summary:{sym}")

    exec_resolved = SimpleNamespace(_resolve_symbol=lambda a: "EURUSD", symbol="USDJPY")
    assert (await scratchpad.UpdateScratchpadHandler().execute({}, None, executor=exec_resolved))["scratchpad"] == {
        "sym": "EURUSD"
    }

    exec_empty = SimpleNamespace(_resolve_symbol=lambda a: "", symbol="USDJPY")
    assert (await scratchpad.ReadScratchpadHandler().execute({}, None, executor=exec_empty))["symbol"] == "USDJPY"
    assert (await scratchpad.ReadScratchpadHandler().execute({}, None))["symbol"] == "DEFAULT"


@pytest.mark.asyncio
async def test_verified_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.services.technical_indicator_service as tis_mod

    handler = verified_snapshot.VerifiedMarketSnapshotHandler(settings={})
    assert "error" in await handler.execute({}, None)

    now = datetime.now(timezone.utc)
    bar_obj = SimpleNamespace(timestamp=now, open=1.1, high=1.2, low=1.0, close=1.15, volume=None)
    sr_obj = SimpleNamespace(zone_type="support", price_high=1.12, price_low=1.10, strength=0.9, timeframe="H1")

    class StoreStub:
        def __init__(self, bar: object, sr_fail: bool = False) -> None:
            self._bar = bar
            self._sr_fail = sr_fail

        async def get_latest_ohlcv_bar(self, **kwargs: object) -> object:
            return self._bar

        async def list_sr_zones(self, **kwargs: object) -> list[object]:
            if self._sr_fail:
                raise RuntimeError("sr err")
            return [sr_obj]

    class RuntimeStub:
        def __init__(
            self, stale: bool = False, tick: dict[str, object] | None = None, client_err: bool = False
        ) -> None:
            self._stale = stale
            self._tick = tick
            self._client_err = client_err

        def validate_ohlcv_freshness(self, *args: object, **kwargs: object) -> None:
            if self._stale:
                raise ValueError("stale bar")

        def get_broker_client(self) -> object:
            if self._client_err:
                raise RuntimeError("client boom")

            tick_val = self._tick

            class Client:
                _connected = tick_val is not None

                async def get_current_price(self, symbol: str) -> dict[str, object] | None:
                    return tick_val

            return Client()

    class CalcOk:
        def __init__(self, session: object, settings: object) -> None:
            pass

        async def get_snapshot(self, symbol: str, timeframe: str) -> dict[str, object]:
            return {"rsi": 55.0}

    class CalcEmpty:
        def __init__(self, session: object, settings: object) -> None:
            pass

        async def get_snapshot(self, symbol: str, timeframe: str) -> dict[str, object]:
            return {}

    class CalcFail:
        def __init__(self, session: object, settings: object) -> None:
            pass

        async def get_snapshot(self, symbol: str, timeframe: str) -> dict[str, object]:
            raise RuntimeError("calc boom")

    orig_market_store = verified_snapshot._market_store
    orig_runtime_port = verified_snapshot._runtime_port
    monkeypatch.setattr(verified_snapshot, "_market_store", lambda: StoreStub(bar_obj))
    monkeypatch.setattr(verified_snapshot, "_runtime_port", lambda: RuntimeStub(stale=False))
    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", CalcOk)

    res_fresh = await handler.execute({}, None, executor=SimpleNamespace(symbol="EUR/USD", settings={}))
    assert res_fresh["status"] == "VERIFIED_GROUND_TRUTH"
    assert res_fresh["indicators"] == {"rsi": 55.0}
    assert len(res_fresh["support_resistance"]) == 1

    # Stale + fail_closed=True
    monkeypatch.setattr(verified_snapshot, "_runtime_port", lambda: RuntimeStub(stale=True))
    res_stale = await handler.execute({"symbol": "XAUUSD", "fail_closed": True}, None)
    assert res_stale["status"] == "STALE_DATA_REJECTED"

    # No bar -> MT5 tick fallback + calc empty + sr fail
    monkeypatch.setattr(verified_snapshot, "_market_store", lambda: StoreStub(None, sr_fail=True))
    monkeypatch.setattr(verified_snapshot, "_runtime_port", lambda: RuntimeStub(tick={"bid": 2000.0, "ask": 2001.0}))
    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", CalcEmpty)
    res_tick = await handler.execute({"symbol": "XAUUSD"}, None)
    assert res_tick["last_bar"]["timeframe"] == "TICK"
    assert res_tick["last_bar"]["mid"] == 2000.5

    # No bar + disconnected client + fail_closed=False
    monkeypatch.setattr(verified_snapshot, "_runtime_port", lambda: RuntimeStub(tick=None))
    res_disconn = await handler.execute({"symbol": "XAUUSD", "fail_closed": False}, None)
    assert res_disconn["is_stale"] is True

    # No bar + connected client returning empty tick
    class EmptyTickRuntime(RuntimeStub):
        def get_broker_client(self) -> object:
            class Client:
                _connected = True

                async def get_current_price(self, symbol: str) -> None:
                    return None

            return Client()

    monkeypatch.setattr(verified_snapshot, "_runtime_port", lambda: EmptyTickRuntime())
    res_empty_tick = await handler.execute({"symbol": "XAUUSD"}, None)
    assert res_empty_tick["last_bar"] is None

    # No bar + client crash + fail_closed -> DATA_UNAVAILABLE_REJECTED
    monkeypatch.setattr(verified_snapshot, "_runtime_port", lambda: RuntimeStub(client_err=True))
    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", CalcFail)
    res_unavail = await handler.execute({"symbol": "XAUUSD", "fail_closed": True}, None)
    assert res_unavail["status"] == "DATA_UNAVAILABLE_REJECTED"

    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, port: StoreStub(None) if name == "tool_market_store" else RuntimeStub(),
    )
    assert orig_market_store() is not None
    assert orig_runtime_port() is not None


@pytest.mark.asyncio
async def test_chunk1_edge_gaps(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import monika.application.analysis.tools.handlers.execution_handlers as eh_mod
    import monika.application.analysis.tools.handlers.skills_tools as sk_mod
    import monika.application.analysis.tools.handlers.system_info as si_mod
    import monika.application.analysis.tools.handlers.timesfm as tfm_mod
    import monika.core.config.settings as settings_mod

    # 1. execution_handlers:125->133 (APPDATA exists but MetaQuotes/Terminal does not)
    empty_app = tmp_path / "empty_appdata"
    empty_app.mkdir()
    monkeypatch.setenv("APPDATA", str(empty_app))
    monkeypatch.delenv("MT5_PATH", raising=False)
    monkeypatch.setattr(settings_mod, "load_settings", lambda: {})
    assert (await eh_mod.handle_get_mt5_broker_logs({"date": "20261124"}))["status"] == "not_found"

    # 2. skills_tools:48-49, 58->63, 118, 120->122
    fake_rt = SimpleNamespace(
        hub=SimpleNamespace(
            get_skill=lambda n: SimpleNamespace(description="", path=None) if n == "hub_skill" else None
        ),
        get_skill_catalog=lambda domain_profile=None: [{"name": "sk1"}],
        get_usage_stats=lambda: {"sk1": 2},
        view_skill_with_usage=lambda **kw: None,
    )
    monkeypatch.setattr(sk_mod, "get_skills_runtime", lambda: fake_rt)
    monkeypatch.setattr(sk_mod, "list_skills", lambda: ["sk1", "other"])
    monkeypatch.setattr(sk_mod, "load_skill", lambda n: (_ for _ in ()).throw(RuntimeError("no skill")))
    assert "Playbook" in sk_mod._extract_summary("missing_sk")
    res_ls = await sk_mod.handle_skills_list({"domain_profile": "trading"})
    assert len(res_ls["skills"]) == 1
    assert len((await sk_mod.handle_skills_list())["skills"]) == 2

    monkeypatch.setattr(sk_mod, "load_skill", lambda n: "# Title\nbody")
    monkeypatch.setattr(sk_mod, "get_skill_metadata", lambda n: {})
    monkeypatch.setattr(sk_mod, "_resolve_skill_dir", lambda n: tmp_path / "nonexistent_dir")
    assert (await sk_mod.handle_skill_view({"skill_name": "hub_skill"}))["status"] == "success"

    # 3. timesfm:96->103, 110->117 (q50 is None and quantiles is empty)
    async def _fake_tfm(**kw: object) -> dict[str, object]:
        return {"quantiles": {}, "quantile_skew": 0.0}

    monkeypatch.setattr(
        tfm_mod,
        "resolve_port",
        lambda *a: SimpleNamespace(get_or_generate_timesfm_forecast=_fake_tfm),
    )
    res_tfm = await tfm_mod.handle_get_timesfm_forecast({"symbol": "EURUSD"}, session=object())
    assert res_tfm["trend"] == "NEUTRAL"
    assert res_tfm["alpha_analysis"] is None

    # 4. system_info gaps (68->81, 74->76, 86->94, 89->94, 379->368, 399->401, 637->643, 713->703, 725->732)
    class SiStoreNaive:
        async def get_system_config_value(self, key: str, tx: object = None) -> str | None:
            if key == "mt5_real_risk_state":
                return '{"connected": true, "updated_at": "2026-11-24T00:00:00"}'
            return None

        async def get_latest_risk_state(self, **kw: object) -> None:
            return None

        async def get_latest_fundamental_brief(self, **kw: object) -> None:
            return None

        async def list_recent_error_logs(self, **kw: object) -> list[object]:
            return []

    monkeypatch.setattr(si_mod, "_market_store", lambda: SiStoreNaive())
    monkeypatch.setattr(
        si_mod,
        "_runtime_port",
        lambda: SimpleNamespace(get_broker_terminal_info=lambda **kw: SimpleNamespace(connected=True)),
    )
    res_h1 = await si_mod.handle_get_system_health({}, session=object())
    assert "mt5_bridge_connected" in res_h1

    monkeypatch.setattr(si_mod, "_runtime_port", lambda: SimpleNamespace(get_broker_terminal_info=lambda **kw: None))
    assert (await si_mod.handle_get_system_health({}, session=object()))["mt5_terminal_connected"] is False

    # update_config_parameter below min & nested non-dict overwrite
    import monika.core.config.atomic_writer as acw_mod

    monkeypatch.setattr(acw_mod.AtomicConfigWriter, "update_setting", lambda self, k, v: True)
    ex_s = SimpleNamespace(settings={"risk": "bad_str"})
    res_min = await si_mod.handle_update_config_parameter(
        {"key": "risk.max_daily_drawdown_pct", "value": -1.0}, executor=ex_s
    )
    assert res_min["status"] == "REJECTED"
    res_nest = await si_mod.handle_update_config_parameter(
        {"key": "risk.max_daily_drawdown_pct", "value": 5.0}, executor=ex_s
    )
    assert res_nest["status"] == "SUCCESS"

    # ImageGrab returns None
    import PIL.ImageGrab as ig_mod

    monkeypatch.setattr(ig_mod, "grab", lambda **kw: None)
    res_cap = await si_mod.handle_capture_terminal_screenshot({"output_dir": str(tmp_path)})
    assert isinstance(res_cap, dict)

    # get_latency_breakdown scalar and non-numeric + t_info without ping_last
    monkeypatch.setattr(
        si_mod,
        "_runtime_port",
        lambda: SimpleNamespace(get_broker_terminal_info=lambda **kw: SimpleNamespace(connected=True)),
    )
    res_lat = await si_mod.handle_get_latency_breakdown({}, phase_latencies={"s1": 12.5, "s2": "bad"})
    assert res_lat["stages"]["s1"]["p50_ms"] == 12.5

    # system_info remaining branches: updated_at aware (74->76), mt5_cfg_val=None (68->81), dict settings (399->401)
    class SiStoreAware:
        async def get_system_config_value(self, key: str, tx: object = None) -> str | None:
            return '{"connected": true, "updated_at": "2026-11-24T00:00:00+00:00"}'

        async def get_latest_risk_state(self, **kw: object) -> None:
            return None

        async def get_latest_fundamental_brief(self, **kw: object) -> None:
            return None

        async def list_recent_error_logs(self, **kw: object) -> list[object]:
            return []

    monkeypatch.setattr(si_mod, "_market_store", lambda: SiStoreAware())
    assert "mt5_bridge_connected" in await si_mod.handle_get_system_health({}, session=object())
    monkeypatch.setattr(
        si_mod,
        "_market_store",
        lambda: SimpleNamespace(
            get_system_config_value=lambda *a, **kw: _async_c1(None),
            get_latest_risk_state=lambda **kw: _async_c1(None),
            get_latest_fundamental_brief=lambda **kw: _async_c1(None),
            list_recent_error_logs=lambda **kw: _async_c1([]),
        ),
    )
    assert (await si_mod.handle_get_system_health({}, session=object()))["mt5_bridge_connected"] is False
    ex_dict = SimpleNamespace(settings={"risk": {"max_daily_drawdown_pct": 3.0}})
    assert (
        await si_mod.handle_update_config_parameter(
            {"key": "risk.max_daily_drawdown_pct", "value": 4.0}, executor=ex_dict
        )
    )["status"] == "SUCCESS"


async def _async_c1(val: object) -> object:
    return val
