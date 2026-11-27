"""100% statement and branch coverage tests for graph/nodes/debate/* modules."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import importlib
import sys
from types import MappingProxyType, SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

import monika.application.bootstrap as bootstrap_mod
import monika.application.graph.nodes.debate as deb_pkg
import monika.application.graph.nodes.debate_node as debate_facade_mod
import monika.application.graph.nodes.debate.helpers as hlp_mod

bear_mod = importlib.import_module("monika.application.graph.nodes.debate.bear_dissent_node")
bull_mod = importlib.import_module("monika.application.graph.nodes.debate.bull_advocate_node")
judge_mod = importlib.import_module("monika.application.graph.nodes.debate.debate_judge_node")
reb_mod = importlib.import_module("monika.application.graph.nodes.debate.rebuttal_node")
re_mod = importlib.import_module("monika.application.graph.nodes.debate.risk_evaluator_node")
rr_mod = importlib.import_module("monika.application.graph.nodes.debate.round_robin_risk_nodes")
sub_mod = importlib.import_module("monika.application.graph.nodes.debate.subgraph")


def _patch_ports(monkeypatch: pytest.MonkeyPatch, store: Any, runtime: Any = None) -> None:
    orig_resolve = bootstrap_mod.resolve_port

    def _resolve(name: str, proto: Any, override: Any = None) -> Any:
        if override is not None:
            return override
        if name == "graph_store":
            return store
        if name == "graph_runtime_port" and runtime is not None:
            return runtime
        return orig_resolve(name, proto, override)

    monkeypatch.setattr(bootstrap_mod, "resolve_port", _resolve)


class _DebStoreNoExec:
    def __init__(self) -> None:
        self.analyses: Dict[int, Any] = {}
        self.closed_reasons: List[str] = ["sl_hit", "sl_hit", "tp_hit"]
        self.open_positions: List[Any] = []
        self.struct_levels: List[float] = []
        self.risk_state: Any = None
        self.cfg: Dict[str, str] = {}
        self.prefix_val: Optional[str] = None
        self.fail_methods: set[str] = set()
        self.transcripts: List[Dict[str, Any]] = []
        self.events: List[str] = []
        self.commits = 0

    @asynccontextmanager
    async def open_tx(self):
        yield self

    async def commit_tx(self, *, tx: Any = None) -> None:
        self.commits += 1

    async def list_recent_closed_paper_exit_reasons(self, **kwargs: Any) -> List[str]:
        return list(self.closed_reasons)

    async def list_open_positions(self, **kwargs: Any) -> List[Any]:
        return list(self.open_positions)

    async def list_structural_sl_levels(self, **kwargs: Any) -> List[float]:
        if "list_structural_sl_levels" in self.fail_methods:
            raise RuntimeError("struct err")
        return list(self.struct_levels)

    async def get_latest_risk_state_since(self, **kwargs: Any) -> Any:
        return self.risk_state

    async def get_latest_system_config_value_by_prefix(self, key: str, *, tx: Any = None) -> Optional[str]:
        if "get_latest_system_config_value_by_prefix" in self.fail_methods:
            raise RuntimeError("prefix err")
        return self.prefix_val

    async def get_system_config_value(self, key: str, *, tx: Any = None) -> Optional[str]:
        if "get_system_config_value" in self.fail_methods:
            raise RuntimeError("cfg err")
        return self.cfg.get(key)

    async def get_asset_analysis(self, analysis_id: int, *, tx: Any = None) -> Any:
        if "get_asset_analysis" in self.fail_methods:
            raise RuntimeError("get ana err")
        return self.analyses.get(int(analysis_id))

    async def emit_trading_event(self, event_type: str, **kwargs: Any) -> None:
        if "emit_trading_event" in self.fail_methods:
            raise RuntimeError("emit err")
        self.events.append(event_type)

    async def add_debate_transcript(self, **kwargs: Any) -> int:
        if "add_debate_transcript" in self.fail_methods:
            raise RuntimeError("transcript err")
        self.transcripts.append(kwargs)
        return 101


class _DebStore(_DebStoreNoExec):
    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        return None


class _DebRuntime:
    def __init__(self) -> None:
        self.clients: Dict[str, Any] = {}
        self.floor_val = 90.0
        self.fail_floor = False

    def get_client_for_task(self, task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
        return self.clients.get(task_role)

    def resolve_stale_timeout_floor(self, **kwargs: Any) -> float:
        if self.fail_floor:
            raise RuntimeError("floor err")
        return self.floor_val


# ---------------------------------------------------------------------------
# debate/helpers.py
# ---------------------------------------------------------------------------


def test_debate_helpers_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analytics.specialist_tracker as st_mod
    import monika.core.primitives.clock as clk_mod
    import monika.domain.market.dynamic_correlation as dc_mod

    store = _DebStore()
    runtime = _DebRuntime()
    _patch_ports(monkeypatch, store, runtime)
    assert set(deb_pkg.__all__) >= {"bull_advocate_node", "build_debate_subgraph"}

    now_dt = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clk_mod, "now", lambda: now_dt)

    # _extract_numbers_recursive & _is_grounded
    assert hlp_mod._extract_numbers_recursive({"id": 1, "x": (1.5, [2.0, "10.2"]), "none": None}) == [1.5, 2.0, 10.2]
    assert hlp_mod._is_grounded({}, 1.1) is False
    assert hlp_mod._is_grounded({"note": "no numbers", "id": 1}, 1.1) is False
    assert hlp_mod._is_grounded({"n": "14 20"}, 100.0) is False
    assert hlp_mod._is_grounded({"a": "1.100 5.555 6.666 7.777"}, 1.10) is False  # < 50% decimals grounded
    assert hlp_mod._is_grounded({"a": "1.100 1.110 1.120 9.000"}, 1.10) is True  # >= 50% decimals grounded
    assert hlp_mod._is_grounded({"a": "1.105"}, 0.0, reference={"ref": [0.0, 1.105]}) is True
    assert hlp_mod._is_grounded({"a": "10"}, 0.0, reference=None) is False
    assert hlp_mod._is_grounded({"a": "10 15"}, 0.0, reference=None) is True

    # _apply_deterministic_risk_clamp
    d3 = hlp_mod._apply_deterministic_risk_clamp(
        {"recommended_risk_multiplier": 1.0, "approval": True},
        {"conservative": {"veto_trade": True}, "aggressive": {"veto_trade": True}, "neutral": {"veto_trade": True}},
        None,
    )
    assert d3["approval"] is False and d3["recommended_risk_multiplier"] == 0.0

    d2_sev = hlp_mod._apply_deterministic_risk_clamp(
        {"recommended_risk_multiplier": 1.0, "approval": True},
        {"conservative": {"veto_trade": True}, "aggressive": {"veto_trade": True}},
        {"daily_pnl_pct": -99.0},
    )
    assert d2_sev["approval"] is False

    d2_norm = hlp_mod._apply_deterministic_risk_clamp(
        {"recommended_risk_multiplier": 1.0, "approval": True},
        {"conservative": {"veto_trade": True}, "aggressive": {"veto_trade": True}},
        {"daily_pnl_pct": -2.5, "portfolio_heat_pct": 4.0},
    )
    assert d2_norm["recommended_risk_multiplier"] == 0.5

    d1 = hlp_mod._apply_deterministic_risk_clamp(
        {"recommended_risk_multiplier": 1.0, "approval": True},
        {"conservative": {"veto_trade": True}},
        {"daily_pnl_pct": -3.0, "portfolio_heat_pct": 4.0},
    )
    assert d1["recommended_risk_multiplier"] == 0.5

    d0 = hlp_mod._apply_deterministic_risk_clamp({"recommended_risk_multiplier": 0.8, "approval": True}, {}, {})
    assert d0["approval"] is True

    # resolve_debate_timeout
    assert hlp_mod.resolve_debate_timeout({}, None) == 360.0
    cli = SimpleNamespace(
        model="gpt",
        thinking_level="low",
        thinking_budget=None,
        capabilities=SimpleNamespace(supports_native_thinking=True),
    )
    assert hlp_mod.resolve_debate_timeout({"llm": {"per_turn_timeout_seconds": 30.0}}, cli) == 90.0
    runtime.fail_floor = True
    assert hlp_mod.resolve_debate_timeout({"llm": {"per_turn_timeout_seconds": 30.0}}, cli) == 30.0

    # sync_facade_patches baseline vs missing facade vs patched
    orig_gen = debate_facade_mod.generate_bull_advocacy
    hlp_mod.sync_facade_patches()
    monkeypatch.setattr(debate_facade_mod, "generate_bull_advocacy", lambda *a, **k: "patched")
    hlp_mod.sync_facade_patches()
    assert bull_mod.generate_bull_advocacy is not orig_gen
    monkeypatch.setattr(debate_facade_mod, "generate_bull_advocacy", orig_gen)
    hlp_mod.sync_facade_patches()

    # Cover missing facade module branch (line 442) cleanly & restore
    saved_fac = sys.modules.pop("monika.application.graph.nodes.debate_node")
    try:
        hlp_mod.sync_facade_patches()
    finally:
        sys.modules["monika.application.graph.nodes.debate_node"] = saved_fac

    async def _run() -> None:
        async with hlp_mod.get_session():
            pass
        assert hlp_mod.get_client_for_task("debate_bull") is None
        assert await hlp_mod._get_recent_sl_streak(store, "EURUSD") == 2
        store.closed_reasons = ["sl_hit"]
        assert await hlp_mod._get_recent_sl_streak(store, "EURUSD") == 1
        store.closed_reasons = []
        assert await hlp_mod._get_recent_sl_streak(store, "EURUSD") == 0

        async def _fake_corr(session: Any, s1: str, s2: str):
            if s2 == "ERR":
                raise RuntimeError("corr err")
            if s2 == "GBPUSD":
                return 0.8, "rolling"
            return 0.2, "rolling"

        monkeypatch.setattr(dc_mod, "get_rolling_correlation", _fake_corr)
        store.open_positions = [
            SimpleNamespace(symbol="EURUSD", direction="buy", entry_price=1.10, stop_loss=1.09, volume=0.1),
            SimpleNamespace(symbol="GBPUSD", direction="sell", entry_price=1.20, stop_loss=1.21, volume=0.1),
            SimpleNamespace(symbol="LOWC", direction="buy", entry_price=1.0, stop_loss=None, volume=0.1),
            SimpleNamespace(symbol="ERR", direction="buy", entry_price=None, stop_loss=None, volume=0.1),
        ]
        corr_sum = await hlp_mod._get_correlated_exposure_summary(store, "EURUSD")
        assert len(corr_sum) == 1

        # _verify_sl_beyond_structure
        assert await hlp_mod._verify_sl_beyond_structure(store, "EURUSD", "buy", None, 1.0) is False
        store.struct_levels = [1.095]
        assert await hlp_mod._verify_sl_beyond_structure(store, "EURUSD", "buy", 1.10, 1.09, atr=0.005) is True
        assert await hlp_mod._verify_sl_beyond_structure(store, "EURUSD", "sell", 1.10, 1.11, atr=0.0) is True
        assert await hlp_mod._verify_sl_beyond_structure(store, "EURUSD", "hold", 1.10, 1.09, atr=0.005) is True
        store.struct_levels = []
        assert await hlp_mod._verify_sl_beyond_structure(store, "EURUSD", "buy", 1.10, 1.09, atr=0.005) is True
        store.fail_methods.add("list_structural_sl_levels")
        assert await hlp_mod._verify_sl_beyond_structure(store, "EURUSD", "buy", 1.10, 1.09, atr=0.005) is True
        assert await hlp_mod._verify_sl_beyond_structure(store, "EURUSD", "buy", 1.10, 1.09, atr=0.0) is True
        assert (
            await hlp_mod._verify_sl_beyond_structure(_DebStoreNoExec(), "EURUSD", "buy", 1.10, 1.09, atr=0.0) is True
        )

        # compute_actual_risk_state
        class _FakeMT5:
            def __init__(self, eq: float = 20000.0, fail: bool = False) -> None:
                self.eq = eq
                self.fail = fail

            async def get_account_info(self) -> Dict[str, Any]:
                if self.fail:
                    raise RuntimeError("acc err")
                return {"equity": self.eq}

        class _FakeSizer:
            def __init__(self, pip_sz: float = 0.0001, fail: bool = False) -> None:
                self.pip_sz = pip_sz
                self.fail = fail

            async def _get_instrument_spec_dynamic(self, session: Any, sym: str):
                if self.fail:
                    raise RuntimeError("spec err")
                return SimpleNamespace(pip_size=self.pip_sz, pip_value_per_lot=10.0)

        store.risk_state = SimpleNamespace(daily_pnl=-200.0, current_drawdown=5.0)
        monkeypatch.setattr(bootstrap_mod, "resolve_shared_position_sizer", lambda **k: _FakeSizer(0.0001))
        st1 = await hlp_mod.compute_actual_risk_state(store, {}, mt5_client=_FakeMT5(20000.0))
        assert st1["daily_pnl_pct"] == -1.0 and st1["portfolio_heat_pct"] > 0.0

        monkeypatch.setattr(bootstrap_mod, "resolve_shared_position_sizer", lambda **k: _FakeSizer(0.0))
        await hlp_mod.compute_actual_risk_state(store, {}, mt5_client=_FakeMT5(0.0))

        store.risk_state = None
        monkeypatch.setattr(bootstrap_mod, "resolve_shared_position_sizer", lambda **k: _FakeSizer(fail=True))
        st_fb = await hlp_mod.compute_actual_risk_state(store, {}, mt5_client=_FakeMT5(fail=True))
        assert st_fb["portfolio_heat_pct"] == 6.0

        # inject_coherence_and_intel
        store.prefix_val = (
            '{"timestamp": "'
            + (now_dt - timedelta(minutes=10)).replace(tzinfo=None).isoformat()
            + '", "cds_score": 0.5}'
        )
        t_in, rel = await hlp_mod.inject_coherence_and_intel(
            store,
            "EUR/USD",
            "Base thesis",
            [
                {
                    "id": 1,
                    "intel_type": "macro",
                    "title": "T1",
                    "directive": "bull",
                    "summary": "S1",
                    "affected_symbols": "EURUSD,GBPUSD",
                },
                {
                    "id": 2,
                    "intel_type": "macro",
                    "title": "T2",
                    "directive": "flat",
                    "summary": "S2",
                    "affected_symbols": ["USDJPY"],
                },
            ],
        )
        assert "CRITICAL MACRO CONTEXT ALERT" in t_in and len(rel) == 1

        store.prefix_val = '{"timestamp": "' + (now_dt - timedelta(hours=5)).isoformat() + '", "cds_score": 0.1}'
        await hlp_mod.inject_coherence_and_intel(store, "EURUSD", "T", [])
        store.prefix_val = '{"timestamp": "' + now_dt.isoformat() + '", "cds_score": 0.1}'
        await hlp_mod.inject_coherence_and_intel(store, "EURUSD", "T", [])
        store.fail_methods.add("get_latest_system_config_value_by_prefix")
        await hlp_mod.inject_coherence_and_intel(store, "EURUSD", "T", [])
        store.fail_methods.clear()

        # inject_telemetry_reliability_into_fact_sheet
        assert await hlp_mod.inject_telemetry_reliability_into_fact_sheet(store, "not_dict") == "not_dict"

        async def _ok_rel(session: Any, days_back: int = 45):
            return {"specialists": {"tech": {"accuracy_pct": 70.0, "trust_weight": 1.1, "total": 10}}}

        async def _empty_rel(session: Any, days_back: int = 45):
            return {"specialists": {}}

        monkeypatch.setattr(st_mod, "compute_specialist_reliability", _ok_rel)
        store.cfg["news_tier_calibration_directives"] = '{"directives": ["d1"]}'
        fs_ok = await hlp_mod.inject_telemetry_reliability_into_fact_sheet(store, {})
        assert "specialist_reliability" in fs_ok and fs_ok["news_calibration_directives"] == ["d1"]

        monkeypatch.setattr(st_mod, "compute_specialist_reliability", _empty_rel)
        store.cfg.clear()
        await hlp_mod.inject_telemetry_reliability_into_fact_sheet(store, {})

        monkeypatch.setattr(
            st_mod, "compute_specialist_reliability", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("rel err"))
        )
        store.fail_methods.add("get_system_config_value")
        await hlp_mod.inject_telemetry_reliability_into_fact_sheet(store, {})

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# bull_advocate_node, bear_dissent_node, rebuttal_node
# ---------------------------------------------------------------------------


def test_bull_bear_rebuttal_nodes_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.graph.team_compiler as tc_mod

    store = _DebStore()
    runtime = _DebRuntime()
    _patch_ports(monkeypatch, store, runtime)

    async def _run() -> None:
        for node_fn in (bull_mod.bull_advocate_node, bear_mod.bear_dissent_node, reb_mod.rebuttal_node):
            assert await node_fn({"actionable_trades": []}) == {}
            assert (
                await node_fn(
                    {"actionable_trades": [("EURUSD", {"analysis_id": 1})]},
                    config={
                        "configurable": {
                            "scheduler": SimpleNamespace(settings={"agent_architecture": {"enable_debate": False}})
                        }
                    },
                )
                == {}
            )

        runtime.clients["debate_bear"] = SimpleNamespace(model="m")
        store.analyses = {
            1: SimpleNamespace(
                id=1,
                decision="buy",
                rationale="Bull",
                confluence_score=8,
                confluence_factors_json='["f1"]',
                entry_zone='{"price": 1.10}',
                stop_loss=1.09,
                take_profit=1.12,
                invalidation="1.08",
                price_at_analysis=1.10,
                market_regime_at_analysis=None,
            ),
            2: SimpleNamespace(
                id=2,
                decision="sell",
                rationale="",
                confluence_score=6,
                confluence_factors_json=None,
                entry_zone=None,
                stop_loss=1.12,
                take_profit=1.08,
                invalidation=None,
                price_at_analysis=1.10,
                market_regime_at_analysis="trend",
            ),
        }

        async def _inj(session: Any, sym: str, thesis: str, intel: Any):
            return thesis, []

        async def _fs(session: Any, aid: int):
            return {"vix": 15.0} if aid == 1 else {}

        monkeypatch.setattr(bull_mod, "inject_coherence_and_intel", _inj)
        monkeypatch.setattr(bull_mod, "build_fact_sheet", _fs)
        monkeypatch.setattr(tc_mod, "resolve_desk_for_symbol", lambda s: "desk1")

        async def _desk_sw(did: str, sym: str, fs: Any, cfg: Any):
            if sym == "DESK_ERR":
                raise RuntimeError("desk err")
            return {"risk_veto": False}

        monkeypatch.setattr(tc_mod.TeamCompiler, "execute_desk_swarm", staticmethod(_desk_sw))

        bull_attempts: Dict[str, int] = {}

        async def _fake_bull(cli: Any, sym: str, orig: Any, fs: Any) -> Dict[str, Any]:
            bull_attempts[sym] = bull_attempts.get(sym, 0) + 1
            if sym == "RETRY_FAIL":
                raise RuntimeError("always fail")
            if sym == "RETRY_DEGRADED" and bull_attempts[sym] == 1:
                raise RuntimeError("try1 err")
            if sym == "RETRY_DEGRADED":
                return {"parse_error": True}
            return {"bull_thesis": "t", "strength_score": 8}

        monkeypatch.setattr(bull_mod, "generate_bull_advocacy", _fake_bull)
        res_bull = await bull_mod.bull_advocate_node(
            {
                "actionable_trades": [
                    ("NO_ID", {}),
                    ("MISS_DB", {"analysis_id": 999}),
                    ("EURUSD", {"analysis_id": 1}),
                    ("RETRY_DEGRADED", {"analysis_id": 2}),
                    ("RETRY_FAIL", {"analysis_id": 1}),
                    ("DESK_ERR", {"analysis_id": 1}),
                ],
                "desk_verdicts": {"EURUSD": {"risk_veto": False}},
            }
        )
        assert "EURUSD" in res_bull["debate_states"] and "RETRY_FAIL" not in res_bull["debate_states"]

        # Cover bull_client ALREADY configured (76->79 False)
        runtime.clients["debate_bull"] = SimpleNamespace(model="m")
        await bull_mod.bull_advocate_node({"actionable_trades": [("NO_ID", {})]})

        bear_attempts: Dict[str, int] = {}

        async def _fake_bear(cli: Any, sym: str, orig: Any, bull_c: Any, fs: Any, rebuttal: Any = None):
            bear_attempts[sym] = bear_attempts.get(sym, 0) + 1
            if sym == "BEAR_FAIL":
                raise RuntimeError("bear dead")
            if sym == "BEAR_RETRY" and bear_attempts[sym] == 1:
                raise RuntimeError("bear1")
            if sym == "BEAR_RETRY":
                return {"parse_error": True}
            return {"bear_dissent": "risk", "risk_severity": 8}

        monkeypatch.setattr(bear_mod, "generate_bear_dissent", _fake_bear)
        res_bear = await bear_mod.bear_dissent_node(
            {
                "actionable_trades": [
                    ("MISS_CTX", {}),
                    ("HIGH_DIV", {}),
                    ("WITH_REB", {}),
                    ("BEAR_RETRY", {}),
                    ("BEAR_FAIL", {}),
                ],
                "debate_states": {
                    "HIGH_DIV": {
                        "verified_bull_claim": {"strength_score": 9},
                        "original_context": {"decision": "buy"},
                        "curr_p": 1.1,
                    },
                    "WITH_REB": {
                        "verified_bull_claim": {"strength_score": 5},
                        "original_context": {"decision": "buy"},
                        "bull_rebuttal": {"rebuttal_strength": 5},
                        "curr_p": 1.1,
                    },
                    "BEAR_RETRY": {
                        "verified_bull_claim": {"strength_score": 8},
                        "original_context": {"decision": "buy"},
                        "fact_sheet": {"p": 1.1},
                        "curr_p": 1.1,
                    },
                    "BEAR_FAIL": {
                        "verified_bull_claim": {"strength_score": 8},
                        "original_context": {"decision": "buy"},
                        "curr_p": 1.1,
                    },
                },
            }
        )
        assert res_bear["debate_states"]["HIGH_DIV"]["needs_rebuttal"] is True

        async def _fake_bull_reb(*a: Any, **k: Any):
            return {"rebuttal_thesis": "bull reb", "rebuttal_strength": 6}

        async def _fake_bear_reb(*a: Any, **k: Any):
            if a[1] == "REB_ERR":
                raise RuntimeError("reb boom")
            return {"rebuttal_thesis": "bear reb", "rebuttal_strength": 7}

        monkeypatch.setattr(reb_mod, "generate_bull_rebuttal", _fake_bull_reb)
        monkeypatch.setattr(reb_mod, "generate_bear_rebuttal", _fake_bear_reb)
        runtime.clients = {"debate_bear": SimpleNamespace(model="m")}
        res_reb1 = await reb_mod.rebuttal_node(
            {
                "actionable_trades": [
                    ("NO_NEED", {}),
                    ("MISS_DATA", {}),
                    ("BUY_SYM", {}),
                    ("SELL_SYM", {}),
                    ("WAIT_SYM", {}),
                    ("REB_ERR", {}),
                ],
                "debate_states": {
                    "NO_NEED": {"needs_rebuttal": False},
                    "MISS_DATA": {"needs_rebuttal": True},
                    "BUY_SYM": {
                        "needs_rebuttal": True,
                        "verified_bull_claim": {"x": 1},
                        "bear_dissent": {"y": 1},
                        "original_context": {"decision": "buy"},
                        "fact_sheet": {"p": 1.1},
                        "curr_p": 1.1,
                    },
                    "SELL_SYM": {
                        "needs_rebuttal": True,
                        "verified_bull_claim": {"x": 1},
                        "bear_dissent": {"y": 1},
                        "original_context": {"decision": "sell"},
                        "curr_p": 1.1,
                    },
                    "WAIT_SYM": {
                        "needs_rebuttal": True,
                        "verified_bull_claim": {"x": 1},
                        "bear_dissent": {"y": 1},
                        "original_context": {"decision": "wait"},
                        "curr_p": 1.1,
                    },
                    "REB_ERR": {
                        "needs_rebuttal": True,
                        "verified_bull_claim": {"x": 1},
                        "bear_dissent": {"y": 1},
                        "original_context": {"decision": "sell"},
                        "curr_p": 1.1,
                    },
                },
            }
        )
        assert res_reb1["debate_states"]["WAIT_SYM"]["bull_rebuttal"]["ungrounded_penalty"] is True

        runtime.clients = {"debate_bull": SimpleNamespace(model="m")}
        await reb_mod.rebuttal_node({"actionable_trades": [("X", {})], "debate_states": {}})

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# debate_judge_node.py
# ---------------------------------------------------------------------------


def test_debate_judge_node_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.confluence_calculator as cc_mod
    import monika.application.analysis.memory.decision_log as dl_mod
    import monika.application.analysis.validators.confluence_verifier as cv_mod
    import monika.domain.market.instrument_identity as id_mod

    store = _DebStore()
    runtime = _DebRuntime()
    _patch_ports(monkeypatch, store, runtime)

    async def _run() -> None:
        assert await judge_mod.debate_judge_node({"actionable_trades": []}) == {}
        assert (
            await judge_mod.debate_judge_node(
                {"actionable_trades": [("A", {})]},
                config={
                    "configurable": {
                        "scheduler": SimpleNamespace(settings={"agent_architecture": {"enable_debate": False}})
                    }
                },
            )
            == {}
        )

        async def _eval_debate(
            cli: Any, sym: str, orig: Any, bull_c: Any, bear_d: Any, bull_rebuttal: Any = None, fact_sheet: Any = None
        ):
            if sym == "ERR_J":
                raise RuntimeError("judge dead")
            if sym == "RETRY_J" and orig.get("retry_once"):
                orig["retry_once"] = False
                raise RuntimeError("try1")
            if sym == "EMPTY_V":
                return {}
            if sym == "AVOID_J":
                return {"final_decision": "avoid", "reason": "bad", "risk_multiplier": 0.0}
            if sym == "WAIT_OVERRIDE_BAD":
                return {"final_decision": "buy", "risk_multiplier": 1.0}
            if sym == "WAIT_OVERRIDE_OK":
                return {"final_decision": "buy", "risk_multiplier": 0.8, "confidence": 0.72}
            if sym in ("LOW_CONF_DEMOTE", "LOW_CONF_SCORE2"):
                return {"final_decision": "sell" if sym == "LOW_CONF_DEMOTE" else "buy", "risk_multiplier": 1.0}
            if sym == "LOW_CONF_HYD":
                return {"final_decision": "buy", "risk_multiplier": 1.0}
            if sym == "ADJ_REJECT":
                return {"final_decision": "buy", "adjusted_sl": 1.08, "risk_multiplier": 1.0}
            if sym == "ADJ_SL_ONLY":
                return {"final_decision": "buy", "adjusted_sl": 1.091}
            if sym == "ADJ_PART":
                return {"final_decision": "buy", "adjusted_entry": 1.102}
            if sym == "ADJ_OK":
                return {
                    "final_decision": "buy",
                    "adjusted_entry": 1.101,
                    "adjusted_sl": 1.091,
                    "adjusted_tp": 1.121,
                    "recommended_multiplier": 0.6,
                }
            if sym == "ANA_DIFF_DEC":
                return {"final_decision": "buy", "risk_multiplier": 1.0}
            if sym in ("BRACKET_R", "BRACKET_BAD", "BRACKET_NONE"):
                return {"final_decision": "buy", "risk_multiplier": 1.0}
            if sym == "BRACKET_FB":
                return {"final_decision": "sell", "risk_multiplier": 1.0}
            return {"final_decision": "buy", "risk_multiplier": 1.0}

        async def _adj_val(session: Any, ana: Any, verdict: Dict[str, Any], settings: Any, ez: Dict[str, Any]):
            if verdict.get("adjusted_sl") == 1.08:
                return False, "sl invalid"
            return True, ""

        async def _verify_conf(session: Any, ana: Any, settings: Any):
            if ana.symbol == "WAIT_OVERRIDE_BAD":
                raise RuntimeError("verif err")
            return {"computed_score": 8}

        async def _calc_conf(**kwargs: Any):
            if kwargs["symbol"] == "LOW_CONF_DEMOTE":
                raise RuntimeError("calc err")
            if kwargs["symbol"] == "LOW_CONF_SCORE2":
                return {"computed_score": 2}
            return {"computed_score": 7}

        async def _log_whatif(**kwargs: Any):
            if kwargs["symbol"] == "AVOID_J":
                raise RuntimeError("whatif err")

        monkeypatch.setattr(judge_mod, "evaluate_debate", _eval_debate)
        monkeypatch.setattr(judge_mod, "validate_and_apply_judge_adjustments", _adj_val)
        monkeypatch.setattr(cv_mod, "verify_confluence", _verify_conf)
        monkeypatch.setattr(cc_mod, "calculate_confluence", _calc_conf)
        monkeypatch.setattr(dl_mod.DecisionLogger, "log_paper_whatif", staticmethod(_log_whatif))

        def _mk(aid: int, sym: str, **kw: Any):
            d = dict(
                id=aid,
                symbol=sym,
                decision="buy",
                confidence=0.75,
                confluence_score=8,
                risk_multiplier=1.0,
                entry_zone='{"price": 1.10}',
                price_at_analysis=1.10,
                stop_loss=1.09,
                take_profit=1.12,
                was_debate_modified=False,
                debate_bull_thesis=None,
                debate_bear_dissent=None,
                debate_verdict=None,
                debate_reason=None,
                decision_source="stage2",
                timeframe="H1",
                context_snapshot_id=1,
                ssvp_cds_score_at_analysis=0.1,
            )
            d.update(kw)
            return SimpleNamespace(**d)

        store.analyses = {
            1: _mk(1, "VETO_J"),
            2: _mk(2, "CAUT_J"),
            3: _mk(3, "ADJ_REJECT"),
            4: _mk(4, "ADJ_OK"),
            5: _mk(5, "WAIT_OVERRIDE_BAD", decision="wait", confluence_score=2),
            6: _mk(6, "WAIT_OVERRIDE_OK", decision="wait", confluence_score=2),
            7: _mk(7, "LOW_CONF_DEMOTE", decision="sell", confluence_score=2),
            8: _mk(8, "AVOID_J"),
            9: _mk(9, "PROP_FB", entry_zone=None, price_at_analysis="bad_str", stop_loss=None, take_profit=None),
            10: _mk(
                10,
                "BRACKET_FB",
                decision="sell",
                entry_zone=None,
                price_at_analysis=None,
                stop_loss=None,
                take_profit=None,
            ),
            11: _mk(11, "GEOM_INV", entry_zone=None, price_at_analysis=1.10, stop_loss=1.20, take_profit=1.05),
            12: _mk(12, "RETRY_J"),
            13: _mk(13, "PARTIAL_PROP", entry_zone=None, price_at_analysis=None, stop_loss=None, take_profit=1.12),
            14: _mk(14, "EMPTY_V"),
            15: _mk(15, "LOW_CONF_HYD", confluence_score=None),
            16: _mk(16, "ADJ_PART"),
            17: _mk(17, "ANA_DIFF_DEC", decision="sell"),
            18: _mk(18, "BRACKET_R", entry_zone=None, price_at_analysis=1.10, stop_loss=None, take_profit=None),
            19: _mk(19, "BRACKET_BAD", entry_zone=None, price_at_analysis=1.10, stop_loss=1.09, take_profit=None),
            24: _mk(24, "LOW_CONF_SCORE2", decision="buy", confluence_score=2),
            25: _mk(25, "ADJ_SL_ONLY"),
            26: _mk(26, "PART_SL", entry_zone=None, price_at_analysis=1.10, stop_loss=None, take_profit=1.12),
            27: _mk(27, "PART_TP", entry_zone=None, price_at_analysis=1.10, stop_loss=1.09, take_profit=None),
            28: _mk(28, "BRACKET_NONE", entry_zone=None, price_at_analysis=1.10, stop_loss=1.09, take_profit=None),
        }

        def _d(bull_extra=None, bear_extra=None, orig_extra=None, desk_v=None, fs_extra=None):
            b = {"bull_thesis": "b", "strength_score": 7}
            if bull_extra:
                b.update(bull_extra)
            r = {"bear_dissent": "r", "risk_severity": 4}
            if bear_extra:
                r.update(bear_extra)
            o = {"decision": "buy", "rationale": "rat"}
            if orig_extra:
                o.update(orig_extra)
            res: Dict[str, Any] = {
                "verified_bull_claim": b,
                "bear_dissent": r,
                "original_context": o,
                "fact_sheet": fs_extra or {},
            }
            if desk_v:
                res["desk_specialist_verdict"] = desk_v
            return res

        trades = [
            ("MISS_BULL", {"analysis_id": 1}),
            ("MISS_BEAR", {"analysis_id": 1}),
            ("MISS_CTX", {"analysis_id": 1}),
            ("DEG_BULL", {"analysis_id": 1}),
            ("DEG_BEAR", {"analysis_id": 1}),
            ("ERR_J", {"analysis_id": 1}),
            ("MISS_ANA", {"analysis_id": 999}),
            ("EMPTY_V", {"analysis_id": 14}),
            ("VETO_J", {"analysis_id": 1}),
            ("CAUT_J", {"analysis_id": 2}),
            ("ADJ_REJECT", {"analysis_id": 3}),
            ("ADJ_SL_ONLY", {"analysis_id": 25}),
            ("ADJ_PART", MappingProxyType({"analysis_id": 16})),
            ("ADJ_OK", {"analysis_id": 4}),
            ("WAIT_OVERRIDE_BAD", MappingProxyType({"analysis_id": 5})),
            ("WAIT_OVERRIDE_OK", {"analysis_id": 6}),
            ("LOW_CONF_DEMOTE", {"analysis_id": 7}),
            ("LOW_CONF_SCORE2", {"analysis_id": 24}),
            ("LOW_CONF_HYD", {"analysis_id": 15, "precomputed_confluence": {"LOW_CONF_HYD": {"buy_score": 2}}}),
            ("AVOID_J", MappingProxyType({"analysis_id": 8})),
            ("PROP_FB", {"analysis_id": 9}),
            ("PART_SL", {"analysis_id": 26}),
            ("PART_TP", {"analysis_id": 27}),
            (
                "BRACKET_FB",
                {
                    "analysis_id": 10,
                    "bracket_options": {"short_option_b": {"entry": 1.10, "stop_loss": 1.12, "take_profit": 1.07}},
                },
            ),
            (
                "BRACKET_R",
                {
                    "analysis_id": 18,
                    "bracket_options": {"other": 1},
                    "long_option_a": {"stop_loss": 1.09, "take_profit": 1.12},
                },
            ),
            (
                "BRACKET_BAD",
                {"analysis_id": 19, "bracket_options": {"long_option_a": {"stop_loss": 1.20, "take_profit": 1.05}}},
            ),
            ("BRACKET_NONE", {"analysis_id": 28}),
            ("GEOM_INV", MappingProxyType({"analysis_id": 11})),
            ("RETRY_J", {"analysis_id": 12}),
            ("PARTIAL_PROP", {"analysis_id": 13}),
            ("ANA_DIFF_DEC", {"analysis_id": 17}),
        ]
        deb_states = {
            "MISS_BULL": {"bear_dissent": {"x": 1}, "original_context": {"decision": "buy"}},
            "MISS_BEAR": {"verified_bull_claim": {"x": 1}, "original_context": {"decision": "buy"}},
            "MISS_CTX": {"verified_bull_claim": {"x": 1}, "bear_dissent": {"x": 1}},
            "DEG_BULL": _d(bull_extra={"degraded_fallback": True}),
            "DEG_BEAR": _d(bear_extra={"degraded_fallback": True}),
            "ERR_J": _d(),
            "MISS_ANA": _d(),
            "EMPTY_V": _d(),
            "VETO_J": _d(desk_v={"risk_veto": True, "veto_reasons": ["hard"]}),
            "CAUT_J": _d(desk_v={"caution_flag": True, "veto_reasons": ["caut"]}),
            "ADJ_REJECT": _d(),
            "ADJ_SL_ONLY": _d(),
            "ADJ_PART": _d(),
            "ADJ_OK": _d(),
            "WAIT_OVERRIDE_BAD": _d(orig_extra={"decision": "wait"}),
            "WAIT_OVERRIDE_OK": _d(orig_extra={"decision": "wait"}),
            "LOW_CONF_DEMOTE": _d(orig_extra={"decision": "sell"}),
            "LOW_CONF_SCORE2": _d(),
            "LOW_CONF_HYD": _d(),
            "AVOID_J": _d(),
            "PROP_FB": _d(bull_extra={"proposed_entry": 1.10, "proposed_sl": 1.09, "proposed_tp": 1.12}),
            "PART_SL": _d(bull_extra={"proposed_sl": 1.09, "proposed_tp": 1.05}),
            "PART_TP": _d(bull_extra={"proposed_tp": 1.13}),
            "BRACKET_FB": _d(orig_extra={"decision": "sell"}),
            "BRACKET_R": _d(),
            "BRACKET_BAD": {**_d(), "verified_bull_claim": "not_dict"},
            "BRACKET_NONE": _d(),
            "GEOM_INV": _d(),
            "RETRY_J": _d(orig_extra={"retry_once": True}),
            "PARTIAL_PROP": _d(bull_extra={"proposed_sl": 1.09, "proposed_tp": 1.13}),
            "ANA_DIFF_DEC": _d(),
        }
        store.fail_methods.update({"emit_trading_event", "add_debate_transcript"})
        res_j = await judge_mod.debate_judge_node({"actionable_trades": trades, "debate_states": deb_states})
        assert "VETO_J" in res_j["summary"]["debate_rejected"]

        # Test no-execute store path (266-270 + 267->272 + 269->272), revert on unanimous disagreement, point_size=0 (561->573), JPY/XAU fallback (566, 572)
        no_ex_store = _DebStoreNoExec()
        no_ex_store.analyses = {
            20: _mk(20, "EURJPY", decision="wait", confluence_score=2),
            21: _mk(21, "XAUUSD", decision="buy", confluence_score=2),
            22: _mk(22, "EURUSD", decision="buy", confluence_score=7, entry_zone=None, price_at_analysis=1.10),
            23: _mk(
                23,
                "USDJPY",
                decision="buy",
                confluence_score=7,
                entry_zone=None,
                price_at_analysis=150.0,
                stop_loss=149.0,
                take_profit=152.0,
            ),
            29: _mk(29, "MISS_PRE", decision="wait", confluence_score=2),
            30: _mk(30, "NO_PRE", decision="wait", confluence_score=2),
        }
        _patch_ports(monkeypatch, no_ex_store, runtime)
        monkeypatch.setattr(id_mod, "resolve_instrument_identity", lambda s: SimpleNamespace(point_size=0.0))
        res_j2 = await judge_mod.debate_judge_node(
            {
                "actionable_trades": [
                    ("EURJPY", {"analysis_id": 20}),
                    ("XAUUSD", {"analysis_id": 21}),
                    ("EURUSD", {"analysis_id": 22}),
                    ("MISS_PRE", {"analysis_id": 29}),
                    ("NO_PRE", {"analysis_id": 30}),
                ],
                "debate_states": {
                    "EURJPY": _d(
                        orig_extra={"decision": "wait"},
                        fs_extra={"specialist_consensus": {"unanimous_agreement": True, "consensus_direction": "sell"}},
                    ),
                    "XAUUSD": _d(),
                    "EURUSD": _d(),
                    "MISS_PRE": _d(orig_extra={"decision": "wait"}),
                    "NO_PRE": _d(orig_extra={"decision": "wait"}),
                },
                "precomputed_confluence": {
                    "EURJPY": {"buy_score": 6},
                    "XAUUSD": {"buy_score": 7},
                    "MISS_PRE": "scalar",
                },
            }
        )
        assert res_j2["investment_verdicts"]["EURJPY"]["final_decision"] == "wait"

        monkeypatch.setattr(
            id_mod, "resolve_instrument_identity", lambda s: (_ for _ in ()).throw(RuntimeError("id err"))
        )
        await judge_mod.debate_judge_node(
            {
                "actionable_trades": [
                    ("USDJPY", {"analysis_id": 23}),
                    ("EURUSD", {"analysis_id": 22}),
                    ("XAUUSD", {"analysis_id": 21}),
                ],
                "debate_states": {"USDJPY": _d(), "EURUSD": _d(), "XAUUSD": _d()},
                "precomputed_confluence": {"XAUUSD": {"buy_score": 7}},
            }
        )

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# risk_evaluator_node.py & round_robin_risk_nodes.py
# ---------------------------------------------------------------------------


def test_risk_evaluator_and_round_robin_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.debate.deterministic_risk as det_mod
    import monika.application.analysis.debate.exact_decimal_math as edm_mod
    import monika.application.analysis.debate.multi_persona_risk_llm as mpr_mod
    import monika.application.analysis.memory.decision_log as dl_mod

    store = _DebStore()
    runtime = _DebRuntime()
    _patch_ports(monkeypatch, store, runtime)

    async def _noop_whatif(**kwargs: Any):
        return None

    monkeypatch.setattr(dl_mod.DecisionLogger, "log_paper_whatif", staticmethod(_noop_whatif))

    async def _run() -> None:
        async with re_mod.get_session():
            pass
        assert re_mod.get_client_for_task("risk_gate_conservative") is None
        res_e = await re_mod.risk_evaluator_node({"actionable_trades": []})
        assert res_e["actionable_trades"] == []
        res_pre = await re_mod.risk_evaluator_node(
            {"actionable_trades": [("A", {})], "portfolio_decisions": {"A": {"approval": True}}}
        )
        assert res_pre["portfolio_decisions"]["A"]["approval"] is True
        assert (
            await re_mod.risk_evaluator_node(
                {"actionable_trades": [("A", {})]},
                config={
                    "configurable": {
                        "scheduler": SimpleNamespace(settings={"agent_architecture": {"enable_debate": False}})
                    }
                },
            )
            == {}
        )

        store.analyses = {
            1: SimpleNamespace(
                id=1,
                decision="buy",
                confluence_score=8,
                priced_in_score=2,
                entry_zone='{"price": 1.10}',
                price_at_analysis=1.10,
                stop_loss=1.09,
                take_profit=1.12,
                context_snapshot_id=1,
                ssvp_cds_score_at_analysis=0.1,
                rationale="R",
            ),
            2: SimpleNamespace(
                id=2,
                decision="sell",
                confluence_score=7,
                priced_in_score=2,
                entry_zone=None,
                price_at_analysis=1.10,
                stop_loss=1.10,
                take_profit=1.08,
                context_snapshot_id=1,
                ssvp_cds_score_at_analysis=0.1,
                rationale="R",
            ),
            3: SimpleNamespace(
                id=3,
                decision="buy",
                confluence_score=7,
                priced_in_score=2,
                entry_zone=None,
                price_at_analysis=None,
                stop_loss=None,
                take_profit=None,
                context_snapshot_id=1,
                ssvp_cds_score_at_analysis=0.1,
                rationale="R",
            ),
        }
        monkeypatch.setattr(edm_mod, "exact_rr_ratio", lambda *a: (_ for _ in ()).throw(RuntimeError("dec err")))
        monkeypatch.setattr(re_mod, "analyze_risk_conservative", lambda ctx: {"veto_trade": False})
        monkeypatch.setattr(re_mod, "analyze_risk_aggressive", lambda ctx, min_rr_ratio=1.5: {"veto_trade": False})
        monkeypatch.setattr(re_mod, "analyze_risk_neutral", lambda ctx, min_rr_ratio=1.5: {"veto_trade": False})
        monkeypatch.setattr(
            re_mod,
            "make_portfolio_decision_deterministic",
            lambda rd: {"approval": True, "recommended_risk_multiplier": 1.0},
        )
        res_det = await re_mod.risk_evaluator_node(
            {
                "actionable_trades": [
                    ("EURUSD", {"analysis_id": 1}),
                    ("ZERO_SL", {"analysis_id": 2}),
                    ("NO_PX", {"analysis_id": 3}),
                    ("MISS", {"analysis_id": 999}),
                ],
                "debate_states": {"EURUSD": {"fact_sheet": {"atr_14_h4": 0.005}, "rel_intel": [{"id": 1}]}},
                "investment_verdicts": {"EURUSD": {"final_decision": "buy", "risk_multiplier": 1.0}},
                "summary": {"debate_rejected": ["OLD", "MISS"]},
            }
        )
        assert len(res_det["actionable_trades"]) == 3

        async def _llm_cons(c, s, ctx):
            return {"veto_trade": True}

        async def _llm_agg(c, s, ctx):
            return {"veto_trade": True}

        async def _llm_neu(c, s, ctx):
            return {"veto_trade": True}

        async def _llm_pm(c, s, rd, ars):
            if s == "NONE_PM":
                return {}
            return {"approval": False, "reason": "rejected"}

        monkeypatch.setattr(re_mod, "analyze_risk_conservative_llm", _llm_cons)
        monkeypatch.setattr(re_mod, "analyze_risk_aggressive_llm", _llm_agg)
        monkeypatch.setattr(re_mod, "analyze_risk_neutral_llm", _llm_neu)
        monkeypatch.setattr(re_mod, "make_portfolio_decision", _llm_pm)

        res_llm_rej = await re_mod.risk_evaluator_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 1}), ("GBPUSD", {"analysis_id": 2})]},
            config={
                "configurable": {
                    "scheduler": SimpleNamespace(settings={"agent_architecture": {"deterministic_risk_gate": False}})
                }
            },
        )
        assert res_llm_rej["actionable_trades"] == []

        async def _raise_ana(*a, **k):
            raise RuntimeError("boom")

        monkeypatch.setattr(re_mod, "_verify_sl_beyond_structure", _raise_ana)
        res_llm_err = await re_mod.risk_evaluator_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 1})]},
            config={
                "configurable": {
                    "scheduler": SimpleNamespace(settings={"agent_architecture": {"deterministic_risk_gate": False}})
                }
            },
        )
        assert res_llm_err["actionable_trades"] == []

        # Round-robin nodes
        async with rr_mod.get_session():
            pass
        assert rr_mod.get_client_for_task("risk_gate_conservative") is None
        for rfn in (
            rr_mod.conservative_risk_node,
            rr_mod.aggressive_risk_node,
            rr_mod.neutral_risk_node,
            rr_mod.portfolio_judge_node,
        ):
            assert isinstance(await rfn({"actionable_trades": []}), dict)

        monkeypatch.setattr(
            rr_mod, "analyze_risk_conservative", lambda ctx: {"veto_trade": False, "concerns": [], "approval": True}
        )
        monkeypatch.setattr(rr_mod, "analyze_risk_aggressive", lambda ctx, min_rr_ratio=1.5: {"veto_trade": False})
        monkeypatch.setattr(rr_mod, "analyze_risk_neutral", lambda ctx, min_rr_ratio=1.5: {"veto_trade": False})
        monkeypatch.setattr(
            rr_mod,
            "make_portfolio_decision_deterministic",
            lambda rd: {"approval": True, "recommended_risk_multiplier": 1.0},
        )

        st_rr: Dict[str, Any] = {
            "actionable_trades": [
                ("EURUSD", {"analysis_id": 1}),
                ("ZERO_SL", {"analysis_id": 2}),
                ("NO_PX", {"analysis_id": 3}),
                ("MISS", {"analysis_id": 999}),
            ],
            "debate_states": {"EURUSD": {"rel_intel": [{"id": 1}], "fact_sheet": {"atr_14_h4": 0.005}}},
            "investment_verdicts": {"EURUSD": {"final_decision": "buy"}},
        }
        st_rr.update(await rr_mod.conservative_risk_node(st_rr))
        st_rr.update(await rr_mod.aggressive_risk_node(st_rr))
        st_rr.update(await rr_mod.neutral_risk_node(st_rr))
        pj_ok = await rr_mod.portfolio_judge_node(st_rr)
        assert [s for s, _ in pj_ok["actionable_trades"]] == ["EURUSD", "ZERO_SL", "NO_PX"]

        async def _batch_non_dict(c, s, ctx):
            return "batch_scalar"

        async def _batch_full(c, s, ctx):
            return {"conservative": {"c": 1}, "aggressive": {"a": 1}, "neutral": {"n": 1}}

        async def _batch_err(c, s, ctx):
            raise RuntimeError("batch err")

        monkeypatch.setattr(mpr_mod, "analyze_risk_multi_persona_llm", _batch_full)
        sched_llm = SimpleNamespace(settings={"agent_architecture": {"deterministic_risk_gate": False}})
        st_batch = await rr_mod.conservative_risk_node(
            {
                "actionable_trades": [("EURUSD", {"analysis_id": 1})],
                "_cached_actual_risk_state": {"daily_pnl_pct": 0.0},
            },
            config={"configurable": {"scheduler": sched_llm}},
        )
        await rr_mod.aggressive_risk_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 1})], **st_batch},
            config={"configurable": {"scheduler": sched_llm}},
        )
        await rr_mod.neutral_risk_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 1})], **st_batch},
            config={"configurable": {"scheduler": sched_llm}},
        )

        monkeypatch.setattr(mpr_mod, "analyze_risk_multi_persona_llm", _batch_non_dict)
        await rr_mod.conservative_risk_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 1})]}, config={"configurable": {"scheduler": sched_llm}}
        )
        monkeypatch.setattr(mpr_mod, "analyze_risk_multi_persona_llm", _batch_err)
        monkeypatch.setattr(rr_mod, "analyze_risk_conservative_llm", _llm_cons)
        monkeypatch.setattr(rr_mod, "analyze_risk_aggressive_llm", _llm_agg)
        monkeypatch.setattr(rr_mod, "analyze_risk_neutral_llm", _llm_neu)
        monkeypatch.setattr(rr_mod, "make_portfolio_decision", _llm_pm)
        await rr_mod.conservative_risk_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 1})]}, config={"configurable": {"scheduler": sched_llm}}
        )
        await rr_mod.aggressive_risk_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 1}), ("MISS", {"analysis_id": 999})]},
            config={"configurable": {"scheduler": sched_llm}},
        )
        await rr_mod.neutral_risk_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 1}), ("MISS", {"analysis_id": 999})]},
            config={"configurable": {"scheduler": sched_llm}},
        )
        pj_rej = await rr_mod.portfolio_judge_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 1})]}, config={"configurable": {"scheduler": sched_llm}}
        )
        assert pj_rej["actionable_trades"] == []

        monkeypatch.setattr(rr_mod, "_build_strict_context", _raise_ana)
        for rfn in (
            rr_mod.conservative_risk_node,
            rr_mod.aggressive_risk_node,
            rr_mod.neutral_risk_node,
            rr_mod.portfolio_judge_node,
        ):
            await rfn({"actionable_trades": [("EURUSD", {"analysis_id": 1})]})

        monkeypatch.setattr(edm_mod, "exact_rr_ratio", lambda e, s, t: 2.0)
        assert callable(det_mod.analyze_risk_conservative)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# subgraph.py & DebateOrchestrator
# ---------------------------------------------------------------------------


def test_debate_subgraph_and_orchestrator_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.tools.tool_executor as te_mod

    store = _DebStore()
    runtime = _DebRuntime()
    _patch_ports(monkeypatch, store, runtime)
    assert sub_mod.get_client_for_task("debate_bull") is None

    assert sub_mod.should_continue_debate({"actionable_trades": []}) == "END"
    assert (
        sub_mod.should_continue_debate(
            {
                "actionable_trades": [("A", {})],
                "debate_states": {"A": {"needs_rebuttal": True, "turn": 1, "max_rounds": 2}},
            }
        )
        == "rebuttal"
    )
    assert (
        sub_mod.should_continue_debate(
            {"actionable_trades": [("A", {})], "debate_states": {"A": {"needs_rebuttal": False}}}
        )
        == "debate_judge"
    )

    step = [0]

    async def _n_bull(st: Any, cfg: Any = None):
        return {"debate_states": {"A": {"turn": 1}}}

    async def _n_bear(st: Any, cfg: Any = None):
        step[0] += 1
        return {"debate_states": {"A": {"needs_rebuttal": step[0] == 1, "turn": step[0], "max_rounds": 2}}}

    async def _n_reb(st: Any, cfg: Any = None):
        return {"debate_states": {"A": {"needs_rebuttal": False, "turn": 2, "max_rounds": 2}}}

    async def _n_judge_empty(st: Any, cfg: Any = None):
        return {"actionable_trades": []}

    async def _n_judge_keep(st: Any, cfg: Any = None):
        return {"actionable_trades": [("A", {})]}

    async def _n_ok(st: Any, cfg: Any = None):
        return {}

    monkeypatch.setattr(sub_mod, "bull_advocate_node", _n_bull)
    monkeypatch.setattr(sub_mod, "bear_dissent_node", _n_bear)
    monkeypatch.setattr(sub_mod, "rebuttal_node", _n_reb)
    monkeypatch.setattr(sub_mod, "debate_judge_node", _n_judge_empty)
    monkeypatch.setattr(sub_mod, "conservative_risk_node", _n_ok)
    monkeypatch.setattr(sub_mod, "aggressive_risk_node", _n_ok)
    monkeypatch.setattr(sub_mod, "neutral_risk_node", _n_ok)
    monkeypatch.setattr(sub_mod, "portfolio_judge_node", _n_ok)

    g1 = sub_mod.build_debate_subgraph()
    assert asyncio.run(g1.ainvoke({"actionable_trades": [("A", {})]}))["actionable_trades"] == []

    step[0] = 0
    monkeypatch.setattr(sub_mod, "debate_judge_node", _n_judge_keep)
    g2 = sub_mod.build_debate_subgraph(node_wrapper=lambda n, fn: fn)
    assert asyncio.run(g2.ainvoke({"actionable_trades": [("A", {})]}))["actionable_trades"] == [("A", {})]

    async def _run_orch() -> None:
        orch = sub_mod.DebateOrchestrator(settings={"agent_architecture": {"debate_rounds": "bad"}})
        r_miss = await orch.run_symbol_debate("EUR/USD", {"decision": "LONG", "vix": "bad"})
        assert r_miss["decision"] == "WAIT"

        class _JevCli:
            async def classify_json(self, **kwargs: Any) -> Dict[str, Any]:
                return {"consensus_reached": True, "dominant_stance": "BULLISH", "debate_quality": 4}

        runtime.clients = {
            "debate_bull": SimpleNamespace(m=1),
            "debate_bear": SimpleNamespace(m=2),
            "debate_judge": SimpleNamespace(m=3),
            "decision_debate_evaluator": _JevCli(),
        }

        async def _o_bull(**kwargs: Any):
            return {"bull_thesis": "Price 1.10", "strength_score": 9.0}

        async def _o_bear(**kwargs: Any):
            return {"bear_dissent": "Price 1.10", "risk_severity": 9.0}

        async def _o_bull_reb(**kwargs: Any):
            return {"rebuttal_thesis": "br", "rebuttal_strength": "bad"}

        async def _o_bear_reb(**kwargs: Any):
            return {"rebuttal_thesis": "rr", "rebuttal_strength": "bad"}

        async def _o_judge(**kwargs: Any):
            return {
                "final_decision": "buy",
                "confidence": 0.85,
                "rationale": "ok",
                "confluence_score": 8,
                "risk_multiplier": 1.0,
            }

        monkeypatch.setattr(sub_mod, "generate_bull_advocacy", _o_bull)
        monkeypatch.setattr(sub_mod, "generate_bear_dissent", _o_bear)
        monkeypatch.setattr(sub_mod, "generate_bull_rebuttal", _o_bull_reb)
        monkeypatch.setattr(sub_mod, "generate_bear_rebuttal", _o_bear_reb)
        monkeypatch.setattr(sub_mod, "evaluate_debate", _o_judge)
        monkeypatch.setattr(te_mod, "ToolExecutor", lambda s, cfg: SimpleNamespace())

        r_full = await orch.run_symbol_debate(
            "EUR/USD",
            {
                "decision": "SHORT",
                "raw_data": {"get_price_history_H4": {"bars": [{"close": 1.10}]}, "vix": 20.0},
            },
            session=store,
        )
        assert r_full["decision"] == "BUY" and r_full["decision_evaluation"]["consensus_reached"] is True

        # Round 1 invalid strength/severity float WITH valid current_price=1.10 -> 242-243, 249-250
        # AND WITHOUT current_price/ref_sheet -> 263-264, 267-268! Also JEV empty {} (374->382) & JEV absent (353->382)
        async def _bad_r1_bull(**kwargs: Any):
            return {"thesis": "t", "strength_score": "bad"}

        async def _bad_r1_bear(**kwargs: Any):
            return {"counter_thesis": "c", "risk_severity": "bad"}

        async def _err_reb(**kwargs: Any):
            raise RuntimeError("reb err")

        monkeypatch.setattr(sub_mod, "generate_bull_advocacy", _bad_r1_bull)
        monkeypatch.setattr(sub_mod, "generate_bear_dissent", _bad_r1_bear)
        monkeypatch.setattr(sub_mod, "generate_bull_rebuttal", _err_reb)
        monkeypatch.setattr(sub_mod, "generate_bear_rebuttal", _err_reb)
        monkeypatch.setattr(te_mod, "ToolExecutor", lambda s, cfg: (_ for _ in ()).throw(RuntimeError("te err")))
        runtime.clients["decision_debate_evaluator"] = SimpleNamespace(
            classify_json=lambda **k: asyncio.sleep(0, result={})
        )
        store.fail_methods.add("add_debate_transcript")
        orch2 = sub_mod.DebateOrchestrator(settings={"agent_architecture": {"debate_rounds": 2}})
        r_bad_r1 = await orch2.run_symbol_debate("GBPUSD", {"current_price": 1.10}, session=store)
        assert r_bad_r1["decision"] == "BUY"

        runtime.clients.pop("decision_debate_evaluator", None)
        await orch2.run_symbol_debate("GBPUSD", {"current_price": "bad"}, session=None)

        runtime.clients["decision_debate_evaluator"] = SimpleNamespace(
            classify_json=lambda **k: (_ for _ in ()).throw(RuntimeError("jev"))
        )

        # Grounded round 1 -> divergence > 0.40 -> round 2 exceptions
        async def _high_b(**kwargs: Any):
            return {"bull_thesis": "1.10", "strength_score": 9}

        async def _high_r(**kwargs: Any):
            return {"bear_dissent": "1.10", "risk_severity": 9}

        monkeypatch.setattr(sub_mod, "generate_bull_advocacy", _high_b)
        monkeypatch.setattr(sub_mod, "generate_bear_dissent", _high_r)
        r_r2_err = await orch2.run_symbol_debate("GBPUSD", {"current_price": 1.10}, session=None)
        assert len(r_r2_err["transcript"]) == 3

        # Non-exception parse_error rebuttals + already-grounded round 2 rebuttals (293->306, 294->302, 306->319, 307->315)
        async def _ok_gr_reb(**kwargs: Any):
            return {"rebuttal_thesis": "grounded 1.10", "rebuttal_strength": 7}

        async def _pe_reb(**kwargs: Any):
            return {"parse_error": True}

        monkeypatch.setattr(sub_mod, "generate_bull_rebuttal", _ok_gr_reb)
        monkeypatch.setattr(sub_mod, "generate_bear_rebuttal", _pe_reb)
        await orch2.run_symbol_debate("GBPUSD", {"current_price": 1.10}, session=None)

        monkeypatch.setattr(sub_mod, "generate_bull_rebuttal", _pe_reb)
        monkeypatch.setattr(sub_mod, "generate_bear_rebuttal", _ok_gr_reb)
        await orch2.run_symbol_debate("GBPUSD", {"current_price": 1.10}, session=None)

        class _CancJev:
            def classify_json(self, **kwargs: Any):
                raise asyncio.CancelledError()

        runtime.clients["decision_debate_evaluator"] = _CancJev()
        with pytest.raises(asyncio.CancelledError):
            await orch2.run_symbol_debate("GBPUSD", {"decision": "WAIT"})

    asyncio.run(_run_orch())

    monkeypatch.setitem(sys.modules, "langgraph.graph", None)
    monkeypatch.setitem(sys.modules, "langgraph.checkpoint.memory", None)
    reloaded = importlib.reload(sub_mod)
    with pytest.raises(RuntimeError):
        reloaded.build_debate_subgraph()
    monkeypatch.undo()
    importlib.reload(sub_mod)


def test_debate_remaining_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.confluence_calculator as cc_mod
    import monika.application.analysis.memory.decision_log as dl_mod
    import monika.application.analysis.validators.confluence_verifier as cv_mod

    store = _DebStore()
    runtime = _DebRuntime()
    _patch_ports(monkeypatch, store, runtime)

    # helpers.py 236-237: portfolio_heat_pct > 3.0 while multiplier > 0.5
    clamp_res = hlp_mod._apply_deterministic_risk_clamp(
        {"recommended_risk_multiplier": 1.0, "approval": True},
        {},
        {"daily_pnl_pct": 0.0, "portfolio_heat_pct": 4.0},
    )
    assert clamp_res["recommended_risk_multiplier"] == 0.5

    async def _run() -> None:
        # helpers.py 307->328: drift_val is None
        store.prefix_val = None
        await hlp_mod.inject_coherence_and_intel(store, "EURUSD", "Base", [])

        # debate_judge_node.py MappingProxyType branches (211->213, 216->219, 290->292, 298->301, 364->367, 370->372, 490->497, 535->538)
        async def _eval_mp(
            cli: Any, sym: str, orig: Any, b: Any, d: Any, bull_rebuttal: Any = None, fact_sheet: Any = None
        ):
            if sym == "ADJ_MP":
                return {"final_decision": "buy", "adjusted_sl": 1.091, "adjusted_tp": 1.121}
            if sym == "WO_MP":
                return {"final_decision": "buy", "risk_multiplier": 0.8}
            return {"final_decision": "buy", "risk_multiplier": 1.0}

        async def _adj_ok(s: Any, ana: Any, v: Any, cfg: Any, ez: Any):
            return True, ""

        async def _ver_ok(s: Any, ana: Any, cfg: Any):
            return {"computed_score": 8}

        async def _calc_var(**kw: Any):
            return {"computed_score": 2 if kw["symbol"] == "SC2_MP" else 7}

        monkeypatch.setattr(judge_mod, "evaluate_debate", _eval_mp)
        monkeypatch.setattr(judge_mod, "validate_and_apply_judge_adjustments", _adj_ok)
        monkeypatch.setattr(cv_mod, "verify_confluence", _ver_ok)
        monkeypatch.setattr(cc_mod, "calculate_confluence", _calc_var)
        monkeypatch.setattr(dl_mod.DecisionLogger, "log_paper_whatif", staticmethod(lambda *a, **k: asyncio.sleep(0)))

        def _m(aid: int, sym: str, **kw: Any):
            base = dict(
                id=aid,
                symbol=sym,
                decision="buy",
                confidence=0.75,
                confluence_score=8,
                risk_multiplier=1.0,
                entry_zone='{"price": 1.10}',
                price_at_analysis=1.10,
                stop_loss=1.09,
                take_profit=1.12,
                was_debate_modified=False,
                debate_bull_thesis=None,
                debate_bear_dissent=None,
                debate_verdict=None,
                debate_reason=None,
                decision_source="stage2",
                timeframe="H1",
                context_snapshot_id=1,
                ssvp_cds_score_at_analysis=0.1,
            )
            base.update(kw)
            return SimpleNamespace(**base)

        store.analyses = {
            1: _m(1, "ADJ_MP"),
            2: _m(2, "WO_MP", decision="wait", confluence_score=2),
            3: _m(3, "SC2_MP", confluence_score=2),
            4: _m(4, "HYD_MP", confluence_score=None),
            5: _m(5, "PFB_MP", entry_zone=None, price_at_analysis=None, stop_loss=None, take_profit=None),
            6: _m(6, "BFB_MP", entry_zone=None, price_at_analysis=None, stop_loss=None, take_profit=None),
        }

        def _ds(bull_kw=None, orig_dec: str = "buy"):
            bull = {"bull_thesis": "b", "strength_score": 7}
            if bull_kw:
                bull.update(bull_kw)
            return {
                "verified_bull_claim": bull,
                "bear_dissent": {"bear_dissent": "r", "risk_severity": 4},
                "original_context": {"decision": orig_dec, "rationale": "rat"},
                "fact_sheet": {},
            }

        res = await judge_mod.debate_judge_node(
            {
                "actionable_trades": [
                    ("ADJ_MP", MappingProxyType({"analysis_id": 1})),
                    ("WO_MP", MappingProxyType({"analysis_id": 2})),
                    ("SC2_MP", MappingProxyType({"analysis_id": 3})),
                    ("HYD_MP", MappingProxyType({"analysis_id": 4})),
                    ("PFB_MP", MappingProxyType({"analysis_id": 5})),
                    ("BFB_MP", MappingProxyType({"analysis_id": 6})),
                ],
                "debate_states": {
                    "ADJ_MP": _ds(),
                    "WO_MP": _ds(orig_dec="wait"),
                    "SC2_MP": _ds(),
                    "HYD_MP": _ds(),
                    "PFB_MP": _ds(bull_kw={"proposed_entry": 1.10, "proposed_sl": 1.09, "proposed_tp": 1.12}),
                    "BFB_MP": {
                        **_ds(),
                        "fact_sheet": {
                            "bracket_options": {
                                "long_option_a": {"entry": 1.10, "stop_loss": 1.09, "take_profit": 1.12}
                            }
                        },
                    },
                },
            }
        )
        assert "ADJ_MP" in res["summary"]["debate_approved"]

    asyncio.run(_run())
