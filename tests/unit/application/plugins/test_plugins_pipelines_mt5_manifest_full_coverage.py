"""Full statement + branch coverage tests for manifest, pipelines, mt5_plugin, context, and lifecycle."""

from __future__ import annotations

import asyncio
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from monika.core.exceptions import BrokerQueryError

from monika.application import bootstrap as bootstrap_mod
from monika.application.plugins.analysis_pipelines.macro_to_asset.macro_to_asset_pipeline import (
    MacroToAssetPipeline,
)
from monika.application.plugins.analysis_pipelines.technical_scalping.scalping_pipeline import (
    TechnicalScalpingPipeline,
)
from monika.application.plugins.brokers.mt5_local.mt5_plugin import MT5LocalBrokerPlugin
from monika.application.plugins.engine.context import PluginContext
from monika.application.plugins.engine.lifecycle import (
    ReplacementCoordinator,
    ReplacementLease,
    get_plugin_storage_dir,
    get_replacement_coordinator,
    safe_dispatch_hook,
)
from monika.application.plugins.manifest import PluginManifest, load_manifest_file
from monika.core import paths as core_paths
from monika.domain.risk.trade_proposal import TradeProposal


def test_manifest_full_coverage(tmp_path: Path) -> None:
    m_list = PluginManifest(
        name="demo",
        is_core=False,
        package="demo-pkg",
        required_packages=["pydantic"],
        sha256="a" * 64,
        release_date=datetime(2025, 1, 1, tzinfo=timezone.utc).date(),
        hooks=["pre_order", "post_order"],
    )
    assert m_list.hooks == ["pre_order", "post_order"]
    assert m_list.is_core is False
    assert m_list.package == "demo-pkg"
    assert m_list.required_packages == ["pydantic"]
    assert m_list.sha256 == "a" * 64

    with pytest.raises(ValueError):
        PluginManifest(name="demo", hooks=["nonexistent_hook"])
    with pytest.raises(ValueError):
        PluginManifest(name="   ")

    validate_hooks_fn = getattr(PluginManifest, "validate_hooks")
    assert validate_hooks_fn("raw_non_dict_or_list") == "raw_non_dict_or_list"

    bad_manifest = tmp_path / "bad.yaml"
    bad_manifest.write_text("- not_a_dict\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_manifest_file(bad_manifest)


@pytest.mark.asyncio
async def test_technical_scalping_and_macro_pipelines_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    # TechnicalScalpingPipeline
    scalp = TechnicalScalpingPipeline()
    await scalp.on_register(SimpleNamespace(), SimpleNamespace())
    ok_pf, _ = await scalp.on_preflight(SimpleNamespace())
    assert ok_pf is True

    import monika.application.services.market_structure_service as ms_mod
    import monika.application.services.technical_indicator_service as ti_mod

    struct_responses: Dict[str, Any] = {
        "NON_DICT": None,
        "BAD_NUM": {"trend": "bullish", "order_blocks": [{}]},
        "BUY_SYM": {"trend": "bullish", "order_blocks": [{}]},
        "SELL_SYM": {"trend": "down", "liquidity_sweeps": [{}]},
        "NEG_SL": {"trend": "bullish", "order_blocks": [{}]},
        "NO_DIR": {"trend": "sideways"},
    }
    ind_responses: Dict[str, Any] = {
        "NON_DICT": {},
        "BAD_NUM": {"close": 0.0, "atr_14": 1.0},
        "BUY_SYM": {"close": 1.1000, "atr_14": 0.0020, "rsi_14": 35.0, "confluence_score": 82.0},
        "SELL_SYM": {"close": 1.2000, "atr_14": 0.0020, "rsi_14": 65.0},
        "NEG_SL": {"close": 1.0, "atr_14": 2.0, "rsi_14": 30.0},
        "NO_DIR": {"close": 1.1000, "atr_14": 0.0020, "rsi_14": 50.0},
    }

    class _FakeStructSvc:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def get_structure_snapshot(self, symbol: str, _tf: str) -> Any:
            if symbol == "ERR_SYM":
                raise RuntimeError("snap err")
            return struct_responses[symbol]

    class _FakeIndSvc:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def get_snapshot(self, symbol: str, _tf: str) -> Any:
            return ind_responses[symbol]

    monkeypatch.setattr(ms_mod, "MarketStructureService", _FakeStructSvc)
    monkeypatch.setattr(ti_mod, "TechnicalIndicatorService", _FakeIndSvc)

    props = await scalp.execute_analysis_cycle(
        None,
        ["NON_DICT", "BAD_NUM", "BUY_SYM", "SELL_SYM", "NEG_SL", "NO_DIR", "ERR_SYM"],
    )
    assert [p.direction for p in props] == ["BUY", "SELL"]
    assert scalp.get_pipeline_telemetry()["proposals_generated"] == 2

    # MacroToAssetPipeline
    p0 = MacroToAssetPipeline()
    assert p0.get_pipeline_telemetry()["cycles_completed"] == 0
    await p0.on_register(None, SimpleNamespace())
    await p0.on_register(SimpleNamespace(get=lambda _k: object()), SimpleNamespace())
    p0.scheduler = None
    await p0.on_register(SimpleNamespace(get=lambda _k: None), SimpleNamespace())

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "monika.application.graph.workflow", None)
        ok_fail, errs = await p0.on_preflight(SimpleNamespace())
        assert ok_fail is False and errs

    # _extract_proposals variants
    tp1 = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        lot_size=0.0,
        confluence_score=12.0,
    )
    assert MacroToAssetPipeline._extract_proposals([tp1, "ignore"]) == [tp1]
    assert MacroToAssetPipeline._extract_proposals("bad") == []
    extracted = MacroToAssetPipeline._extract_proposals(
        {
            "proposals": [tp1, "skip"],
            "actionable_trades": [
                ("bad_len",),
                ("GBPUSD", {"decision": "SELL", "current_price": 1.25, "stop_loss": 1.26, "take_profit": 1.23}),
                {"symbol": "USDJPY", "direction": "WAIT", "current_price": 150.0, "stop_loss": 149.0},
                {"symbol": "AUDUSD", "direction": "BUY", "current_price": 0.0, "stop_loss": 0.65},
            ],
        }
    )
    assert len(extracted) == 2

    # Different scheduler shapes: run_cycle, run_once(session, forced), run_once(forced), run_once(), unknown
    class _SchedCycle:
        async def run_cycle(self, _session: Any, forced: bool = False) -> Any:
            return [tp1] if forced else []

    class _SchedOnceSess:
        async def run_once(self, session: Any = None, forced: bool = False) -> Any:
            return []

    class _SchedOnceForced:
        async def run_once(self, forced: bool = False) -> Any:
            return []

    class _SchedOncePlain:
        async def run_once(self) -> Any:
            return []

    for sched in (_SchedCycle(), _SchedOnceSess(), _SchedOnceForced(), _SchedOncePlain(), object()):
        mp = MacroToAssetPipeline(scheduler=sched)
        await mp.execute_analysis_cycle(None, ["EURUSD"], forced=True)

    # Empty asset_universe without scheduler
    mp_empty = MacroToAssetPipeline()
    assert await mp_empty.execute_analysis_cycle(None, []) == []
    assert mp_empty.get_pipeline_telemetry()["scheduler_attached"] is False

    # No scheduler + asset_universe -> invokes workflow twice (reuses self.graph second time)
    import monika.application.graph.workflow as wf_mod
    import monika.application.scheduler.adhoc_proxy as adhoc_mod

    class _FakeGraph:
        async def ainvoke(self, state: dict, config: dict) -> dict:
            return {"proposals": [tp1]}

    monkeypatch.setattr(wf_mod, "build_trading_graph", lambda: _FakeGraph())
    monkeypatch.setattr(adhoc_mod, "AdHocCycleContext", lambda **kw: SimpleNamespace(**kw))
    mp_graph = MacroToAssetPipeline()
    assert len(await mp_graph.execute_analysis_cycle(None, ["EURUSD"])) == 1
    assert len(await mp_graph.execute_analysis_cycle(None, ["EURUSD"])) == 1


@pytest.mark.asyncio
async def test_mt5_plugin_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    p = MT5LocalBrokerPlugin()
    assert await p.connect() is False
    await p.disconnect()
    assert await p.is_connected() is False
    assert await p.ensure_connected() is False
    assert await p.get_tick("EURUSD") is None
    with pytest.raises(BrokerQueryError):
        await p.get_open_positions()
    with pytest.raises(BrokerQueryError):
        await p.get_account_info()
    assert (await p.submit_order({"symbol": "EURUSD", "volume": 0.1}))["success"] is False
    assert await p.cancel_order("cid", 1) is False
    assert await p.modify_position(1) is False
    assert (await p.close_position(1))["success"] is False
    assert (await p.close_all_positions())["success"] is False

    # Symbol spec offline fallback (known and unknown)
    spec_eu = await p.get_symbol_spec("EURUSD")
    assert spec_eu.symbol == "EURUSD"
    with pytest.raises(ValueError):
        await p.get_symbol_spec("UNKNOWN_XYZ_999")

    # Register with failing container.get fallback + working fake client
    class _FakeMT5Client:
        async def connect(self) -> bool:
            return True

        async def disconnect(self) -> None:
            return None

        async def is_connected(self) -> bool:
            return True

        async def get_current_price(self, symbol: str) -> Any:
            if symbol == "ERR":
                raise RuntimeError("tick fail")
            if symbol == "NONE":
                return None
            return {"bid": 1.1000, "ask": 1.1002, "last": 1.1001}

        async def get_symbol_info(self, sym: str) -> Any:
            if sym == "ERR":
                raise RuntimeError("spec fail")
            if sym == "GBPUSD":
                return None
            return {
                "trade_contract_size": 100000.0,
                "point": 0.01 if sym == "USDJPY" else 0.00001,
                "digits": 2 if sym == "USDJPY" else 5,
            }

        async def get_open_positions(self, _sym: Any) -> Any:
            if _sym == "ERR":
                raise RuntimeError("pos fail")
            return [
                {
                    "ticket": 11,
                    "symbol": "eurusd",
                    "type": 1,
                    "volume": 0.1,
                    "open_price": 1.1,
                    "sl": 1.11,
                    "tp": 1.09,
                    "profit": 5.0,
                }
            ]

        async def get_account_info(self) -> Any:
            return {"balance": 5000.0, "equity": 5050.0, "margin": 100.0, "margin_free": 4950.0, "leverage": 100.0}

        async def place_order(self, **kw: Any) -> Dict[str, Any]:
            return {"success": True, **kw}

        async def cancel_order(self, _t: int) -> Dict[str, Any]:
            return {"success": True}

        async def modify_position(self, **_kw: Any) -> bool:
            return True

        async def close_position(self, **_kw: Any) -> Dict[str, Any]:
            return {"success": True}

        async def close_all_positions(self, **_kw: Any) -> Dict[str, Any]:
            return {"success": True}

    fake_client = _FakeMT5Client()
    monkeypatch.setattr(
        bootstrap_mod,
        "resolve_port",
        lambda _name, _cls: SimpleNamespace(create_terminal_client=lambda _cfg: fake_client),
    )

    class _BadGetContainer:
        def get(self, _k: str) -> Any:
            raise RuntimeError("no settings")

        def register(self, _k: str, _v: Any) -> None:
            return None

    await p.on_register(_BadGetContainer(), SimpleNamespace())
    assert await p.connect() is True
    assert await p.is_connected() is True
    assert await p.ensure_connected() is True
    await p.disconnect()

    # ensure_connected method present branch
    class _EnsureClient(_FakeMT5Client):
        async def ensure_connected(self) -> bool:
            return True

    p.mt5_client = _EnsureClient()
    assert await p.ensure_connected() is True

    assert (await p.get_tick("EURUSD")).bid == 1.1
    assert await p.get_tick("NONE") is None
    assert await p.get_tick("ERR") is None

    assert (await p.get_symbol_spec("EURUSD")).pip_size == pytest.approx(0.0001)
    assert (await p.get_symbol_spec("USDJPY")).pip_size == pytest.approx(0.01)
    assert (await p.get_symbol_spec("GBPUSD")).symbol == "GBPUSD"
    with pytest.raises(ValueError):
        await p.get_symbol_spec("ERR")

    assert len(await p.get_open_positions("EURUSD")) == 1
    with pytest.raises(BrokerQueryError):
        await p.get_open_positions("ERR")
    assert (await p.get_account_info()).balance == 5000.0

    # account info None and error branches
    class _BadAccClient(_EnsureClient):
        async def get_account_info(self) -> Any:
            return None

    p.mt5_client = _BadAccClient()
    with pytest.raises(BrokerQueryError):
        await p.get_account_info()

    class _ErrAccClient(_EnsureClient):
        async def get_account_info(self) -> Any:
            raise RuntimeError("acc boom")

    p.mt5_client = _ErrAccClient()
    with pytest.raises(BrokerQueryError):
        await p.get_account_info()
    p.mt5_client = _EnsureClient()

    # submit_order input variants + fail-closed checks
    assert (await p.submit_order({"symbol": "EURUSD", "volume": True}))["success"] is False
    assert (await p.submit_order({"symbol": "EURUSD", "volume": "bad_num"}))["success"] is False
    assert (await p.submit_order({"symbol": "EURUSD", "volume": math.nan}))["success"] is False
    assert (await p.submit_order({"symbol": " ", "volume": 0.1}))["success"] is False
    assert (await p.submit_order("EURUSD", volume=0.1, direction="buy"))["success"] is True
    obj_order = SimpleNamespace(
        symbol="GBPUSD", direction="SELL", requested_volume=0.2, requested_price=1.25, sl=1.26, tp=1.23
    )
    assert (await p.submit_order(obj_order))["success"] is True

    assert await p.cancel_order("cid", ticket=None) is False
    assert await p.cancel_order("cid", ticket=12) is True
    assert await p.modify_position(12, sl=1.09, tp=1.12) is True
    assert (await p.close_position(12, lots=0.1))["success"] is True
    assert (await p.close_all_positions())["success"] is True


@pytest.mark.asyncio
async def test_context_and_lifecycle_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Minimal engine lacking optional methods -> fallback paths
    bare_ctx = PluginContext("bare", SimpleNamespace())
    assert bare_ctx.manifest is None and bare_ctx.config == {} and bare_ctx.state == {}
    assert bare_ctx.logger.name.endswith("bare")
    assert bare_ctx.container is None and bare_ctx.event_bus is None and bare_ctx.task_registry is None
    bare_ctx.set_config("k", 123)
    assert bare_ctx.get_config("k") == 123
    assert bare_ctx.has_plugin("other") is False
    bare_disposer = bare_ctx.register_hook("h", lambda: None)
    assert bare_disposer() is None
    assert bare_ctx.register_tool("t", lambda: None) is False
    assert bare_ctx.register_system_prompt_section("sec", "body", position="system_append") is False
    assert bare_ctx.register_command("cmd", lambda _a: None) is False
    assert bare_ctx.register_cli_command("cli", "help", lambda _p: None) is False
    assert bare_ctx.emit("ev") == 0

    # Full engine mock covering success/False registration, spawn_task, call_mcp, storage_dir, teardown
    calls: List[str] = []
    full_engine = SimpleNamespace(
        container=SimpleNamespace(),
        event_bus=SimpleNamespace(),
        task_registry=SimpleNamespace(),
        plugins={"other": SimpleNamespace(is_enabled=True)},
        register_hook=lambda h, cb, priority=0, plugin_id="": lambda: calls.append("unhook"),
        register_tool_from_plugin=lambda **kw: kw["name"] == "ok_tool",
        unregister_tool_from_plugin=lambda n: calls.append(f"untool:{n}"),
        register_prompt_section=lambda **kw: kw["section_id"] == "ok_sec",
        unregister_prompt_section=lambda sid: calls.append(f"unsec:{sid}"),
        register_command=lambda name, *_a: name == "ok-cmd",
        unregister_command=lambda name: calls.append(f"uncmd:{name}"),
        register_cli_command=lambda *_a: True,
        emit_plugin_event=lambda *_a: 2,
    )
    ctx = PluginContext("demo_ctx", full_engine, manifest={"id": "demo_ctx"}, config={"a": 1})
    assert ctx.has_plugin("other") is True
    assert ctx.register_tool("ok_tool", lambda: None) is True
    assert ctx.register_tool("fail_tool", lambda: None) is False
    assert ctx.register_system_prompt_section("ok_sec", "txt", position="system_append") is True
    assert ctx.register_system_prompt_section("fail_sec", "txt", position="system_append") is False
    assert ctx.register_command("ok-cmd", lambda _a: None) is True
    assert ctx.register_command("fail-cmd", lambda _a: None) is False
    assert ctx.register_cli_command("sub", "help", lambda: None) is True
    assert ctx.emit("evt", {"x": 1}) == 2

    with pytest.raises(TypeError):
        ctx.spawn_task("not_a_coro")

    async def _sleep_forever() -> None:
        await asyncio.sleep(10)

    async def _instant_done() -> str:
        return "done"

    t_live = ctx.spawn_task(_sleep_forever())
    t_done = ctx.spawn_task(_instant_done())
    await t_done

    async def _async_disp() -> None:
        calls.append("async_disp")

    def _bad_disp() -> None:
        raise RuntimeError("disp fail")

    ctx.on_unload(_async_disp)
    ctx.on_unload(_bad_disp)

    monkeypatch.setattr(core_paths, "get_data_dir", lambda: tmp_path / "data")
    assert ctx.get_storage_dir().exists()
    assert get_plugin_storage_dir("!!!", base_dir=tmp_path / "pbase").name == "default_plugin"

    # Boundary escape fallback on get_plugin_storage_dir via public Path.resolve returning outside dir
    orig_resolve = Path.resolve
    escape_dir = tmp_path / "outside"
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda self: escape_dir if self.name == "evil" else orig_resolve(self),
    )
    assert get_plugin_storage_dir("evil", base_dir=tmp_path / "pbase").name == "safe_fallback"
    monkeypatch.setattr(Path, "resolve", orig_resolve)

    # call_mcp success & failure
    async def _fake_call_mcp(*_a: Any, **_kw: Any) -> Dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda *_a: SimpleNamespace(call_mcp_tool=_fake_call_mcp))
    assert (await ctx.call_mcp("srv", "tool"))["ok"] is True
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda *_a: (_ for _ in ()).throw(RuntimeError("no mcp")))
    assert (await ctx.call_mcp("srv", "tool"))["ok"] is False

    await ctx.teardown()
    await asyncio.sleep(0)
    assert t_live.cancelled() or t_live.done()
    assert "async_disp" in calls

    # ReplacementCoordinator + safe_dispatch_hook
    coord = ReplacementCoordinator()
    assert coord.is_draining("comp1") is False

    # Lease with manual unlock inside context checks `if lock.locked():` False branch
    async with coord.acquire_lease("comp_rel") as lease:
        assert lease.is_valid is True
        coord._locks["comp_rel"].release()

    # stop_fn / drain / on_stop / no stop & start_fn / on_start (0-arg, args, async, exception)
    assert (
        await coord.replace_component(
            "c1", object(), object(), stop_fn=lambda _o: asyncio.sleep(0), start_fn=lambda _n: asyncio.sleep(0)
        )
    )[0] is True

    class _DrainOld:
        async def drain(self) -> None:
            return None

    class _OnStopOld:
        async def on_stop(self) -> None:
            return None

    class _Start0:
        async def on_start(self) -> None:
            return None

    class _StartArgs:
        context = SimpleNamespace(container=SimpleNamespace(), task_registry=SimpleNamespace())

        async def on_start(self, _container: Any, _tr: Any) -> None:
            return None

    assert (await coord.replace_component("c2", _DrainOld(), _Start0()))[0] is True
    assert (await coord.replace_component("c3", _OnStopOld(), _StartArgs()))[0] is True

    class _SyncOldDrain:
        def drain(self) -> None:
            return None

    class _SyncOldStop:
        def on_stop(self) -> None:
            return None

    class _SyncStart0:
        def on_start(self) -> None:
            return None

    class _SyncStartArgs:
        context = None

        def on_start(self, _container: Any) -> None:
            return None

    assert (
        await coord.replace_component(
            "c_s1", _SyncOldDrain(), _SyncStart0(), stop_fn=lambda _o: None, start_fn=lambda _n: None
        )
    )[0] is True
    assert (await coord.replace_component("c_s2", _SyncOldDrain(), _SyncStart0()))[0] is True
    assert (await coord.replace_component("c_s3", _SyncOldStop(), _SyncStartArgs()))[0] is True
    assert (await coord.replace_component("c_s4", object(), object()))[0] is True
    assert (
        await coord.replace_component(
            "c4", object(), object(), stop_fn=lambda _o: (_ for _ in ()).throw(RuntimeError("stop err"))
        )
    )[0] is False

    assert await safe_dispatch_hook(lambda x: x + 1, 5) == 6
    assert get_replacement_coordinator() is not None
