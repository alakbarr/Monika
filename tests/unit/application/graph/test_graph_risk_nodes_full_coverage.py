"""100% statement and branch coverage tests for graph/nodes/risk/* sub-nodes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

import monika.application.bootstrap as bootstrap_mod
import monika.application.graph.nodes.risk.level_synthesizer as ls_mod
import monika.application.graph.nodes.risk.portfolio_synthesis as ps_mod
import monika.application.graph.nodes.risk.proposal_notifier as pn_mod
import monika.application.graph.nodes.risk.quant_arbitration as qa_mod
import monika.application.graph.nodes.risk.rejection_auditor as ra_mod
from monika.application.analysis.arbitration.signal_arbitrator import ArbitrationResult
from monika.application.analysis.strategies.base_strategy import StrategyTier


class _RiskFakeStore:
    def __init__(self) -> None:
        self.analyses: Dict[int, Any] = {}
        self.brief: Any = None
        self.briefs_by_id: Dict[int, Any] = {}
        self.vix_close: Optional[float] = 16.5
        self.price_close: Optional[float] = None
        self.hlc_bars: List[Any] = []
        self.created_id: Optional[int] = 77
        self.fail_methods: set[str] = set()
        self.commits = 0

    @asynccontextmanager
    async def open_tx(self):
        yield self

    async def commit_tx(self, *, tx: Any = None) -> None:
        self.commits += 1

    async def get_asset_analysis(self, analysis_id: int, *, tx: Any = None) -> Any:
        if "get_asset_analysis" in self.fail_methods:
            raise RuntimeError("db err")
        return self.analyses.get(int(analysis_id))

    async def find_asset_analysis_by_id(self, analysis_id: int, *, tx: Any = None) -> Any:
        if "find_asset_analysis_by_id" in self.fail_methods:
            raise RuntimeError("db err")
        return self.analyses.get(int(analysis_id))

    async def get_latest_fundamental_brief(self, as_of: Any = None, *, tx: Any = None) -> Any:
        return self.brief

    async def get_fundamental_brief_by_id(self, brief_id: int, *, tx: Any = None) -> Any:
        return self.briefs_by_id.get(int(brief_id))

    async def get_latest_vix_close(self, as_of: Any = None, *, tx: Any = None) -> Optional[float]:
        if "get_latest_vix_close" in self.fail_methods:
            raise RuntimeError("vix err")
        return self.vix_close

    async def get_latest_price_close(self, **kwargs: Any) -> Optional[float]:
        if "get_latest_price_close" in self.fail_methods:
            raise RuntimeError("price err")
        return self.price_close

    async def list_recent_hlc_bars(self, **kwargs: Any) -> List[Any]:
        if "list_recent_hlc_bars" in self.fail_methods:
            raise RuntimeError("bars err")
        return self.hlc_bars

    async def create_asset_analysis(self, **kwargs: Any) -> Any:
        ana = SimpleNamespace(
            id=self.created_id,
            symbol=kwargs.get("symbol"),
            decision=kwargs.get("decision"),
            confidence=kwargs.get("confidence"),
            risk_multiplier=kwargs.get("risk_multiplier"),
            entry_price=kwargs.get("entry_price"),
            stop_loss=kwargs.get("stop_loss"),
            take_profit=kwargs.get("take_profit"),
            decision_source=kwargs.get("decision_source"),
            source_strategy_id=kwargs.get("source_strategy_id"),
            arbitration_reason=kwargs.get("arbitration_reason"),
            indicators=None,
            entry_zone=None,
            price_at_analysis=kwargs.get("entry_price"),
            invalidation=None,
            invalidation_direction=None,
            invalidation_price=None,
        )
        if self.created_id is not None:
            self.analyses[self.created_id] = ana
        return ana


class _RiskFakeRuntime:
    def __init__(self) -> None:
        self.client: Any = None
        self.proposals: List[Dict[str, Any]] = []
        self.infos: List[str] = []
        self.fail_send = False

    def get_client_for_task(self, task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
        return self.client

    async def send_trade_proposal(self, msg: str, *, analysis_id: int) -> None:
        if self.fail_send:
            raise RuntimeError("tg fail")
        self.proposals.append({"msg": msg, "analysis_id": analysis_id})

    async def send_info(self, msg: str) -> None:
        if self.fail_send:
            raise RuntimeError("tg fail")
        self.infos.append(msg)


# ---------------------------------------------------------------------------
# rejection_auditor.py
# ---------------------------------------------------------------------------


def test_rejection_auditor_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _RiskFakeStore()
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: store)

    logged_whatif: List[Dict[str, Any]] = []
    logged_traj: List[Dict[str, Any]] = []

    import monika.application.analysis.memory.decision_log as dlog_mod
    import monika.application.benchmark.trade_trajectory_logger as traj_mod

    async def _fake_whatif(session: Any, **kwargs: Any) -> None:
        if kwargs.get("analysis_id") == 999:
            raise RuntimeError("whatif fail")
        logged_whatif.append(kwargs)

    class _FakeTrajLogger:
        def log_trajectory(self, **kwargs: Any) -> None:
            if kwargs.get("symbol") == "ERRTRAJ":
                raise RuntimeError("traj fail")
            logged_traj.append(kwargs)

    monkeypatch.setattr(dlog_mod.DecisionLogger, "log_paper_whatif", staticmethod(_fake_whatif))
    monkeypatch.setattr(traj_mod, "TradeTrajectoryLogger", _FakeTrajLogger)

    store.analyses[1] = SimpleNamespace(context_snapshot_id="ctx-1", ssvp_cds_score_at_analysis=0.2)

    async def _run() -> None:
        await ra_mod.audit_trade_rejection(store, "EURUSD", {"analysis_id": 1, "decision": "buy"}, ["reason"], "stage1")
        store.fail_methods.add("get_asset_analysis")
        await ra_mod.audit_trade_rejection(store, "GBPUSD", {"analysis_id": 999}, [], "stage2")
        await ra_mod.audit_trade_rejection(
            None,
            "ERRTRAJ",
            {"analysis_id": 1},
            ["r"],
            "stage3",
            analysis_record=SimpleNamespace(context_snapshot_id=None, ssvp_cds_score_at_analysis=None),
        )

    asyncio.run(_run())
    assert len(logged_whatif) == 1 and len(logged_traj) == 2


# ---------------------------------------------------------------------------
# portfolio_synthesis.py
# ---------------------------------------------------------------------------


def test_portfolio_synthesis_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _RiskFakeStore()
    runtime = _RiskFakeRuntime()
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: store if name == "graph_store" else runtime)

    import monika.application.analysis.prompt.prompt_compiler as pc_mod
    import monika.domain.market.dynamic_correlation as dc_mod
    import monika.domain.risk.portfolio_optimizer as po_mod

    monkeypatch.setattr(pc_mod.PromptCompiler, "compile_role_system_prompt", staticmethod(lambda s, **k: s))

    async def _fake_corr(session: Any, s1: str, s2: str):
        if s2 == "FAIL":
            raise RuntimeError("corr err")
        if s2 == "GBPUSD":
            return 0.75, "pearson"
        return 0.05, "pearson"

    monkeypatch.setattr(dc_mod, "get_rolling_correlation", _fake_corr)

    class _FakeClassifyClient:
        def __init__(self, reply: Any) -> None:
            self.reply = reply

        async def classify_json(self, **kwargs: Any) -> Any:
            if self.reply == "raise":
                raise RuntimeError("llm err")
            return self.reply

    monkeypatch.setattr(ps_mod, "audit_trade_rejection", lambda *a, **k: asyncio.sleep(0))

    async def _run() -> None:
        # get_client_for_task & get_session wrappers
        assert ps_mod.get_client_for_task("portfolio_synthesis") is None

        # Single trade fail-closed fallback (no optimizer, empty client result)
        runtime.client = _FakeClassifyClient(None)
        res_fb = await ps_mod.ai_portfolio_synthesis([("EURUSD", {"decision": "buy", "confidence": 0.7})], store, {})
        assert res_fb["recommendation"] == "reduce" and res_fb["keep"] == ["EURUSD"]

        # 3 trades + operator intel (list & string affected_symbols) + dict response with advisory weights
        store.brief = SimpleNamespace(risk_sentiment="risk_on", confidence=0.8)
        store.vix_close = 14.2
        runtime.client = _FakeClassifyClient({"recommendation": "execute_all", "keep": ["EURUSD"], "reasoning": "ok"})
        res_ok = await ps_mod.ai_portfolio_synthesis(
            [
                ("EURUSD", {"decision": "buy", "confidence": 0.8}),
                ("GBPUSD", {"decision": "buy", "confidence": 0.7}),
                ("USDJPY", {"decision": "sell", "confidence": 0.6}),
                ("FAIL", {"decision": "buy", "confidence": 0.5}),
            ],
            store,
            {},
            user_market_intel=[
                {"id": 1, "intel_type": "macro", "title": "T1", "affected_symbols": ["EURUSD"], "summary": "S1"},
                {"id": 2, "intel_type": "fx", "title": "T2", "affected_symbols": "ALL", "summary": "S2"},
            ],
        )
        assert res_ok["recommendation"] == "execute_all"

        # Non-dict truthy response skips advisory setdefault + non-converged optimizer branch + optimizer exception
        class _NonConvOpt:
            def __init__(self, *a: Any, **k: Any) -> None:
                pass

            @staticmethod
            def compute_position_return_covariance(c, d):
                return c

            def solve_risk_parity_erc(self):
                return SimpleNamespace(converged=False, weights=None)

            def solve_hrp(self):
                return SimpleNamespace(converged=False, weights=None)

        monkeypatch.setattr(po_mod, "PortfolioOptimizer", _NonConvOpt)
        runtime.client = _FakeClassifyClient({"recommendation": "execute_all", "keep": ["EURUSD"], "reasoning": "ok"})
        await ps_mod.ai_portfolio_synthesis(
            [("EURUSD", {"decision": "buy"}), ("GBPUSD", {"decision": "sell"})], store, {}
        )

        class _BadOpt:
            def __init__(self, *a: Any, **k: Any) -> None:
                raise RuntimeError("opt err")

        monkeypatch.setattr(po_mod, "PortfolioOptimizer", _BadOpt)
        runtime.client = _FakeClassifyClient(["list_res"])
        res_list = await ps_mod.ai_portfolio_synthesis(
            [("EURUSD", {"decision": "buy"}), ("GBPUSD", {"decision": "sell"})], store, {}
        )
        assert res_list == ["list_res"]

        # apply_portfolio_synthesis_reduction < 3 early exit
        short_act, short_rej = await ps_mod.apply_portfolio_synthesis_reduction(
            [("EURUSD", {})], SimpleNamespace(settings={}), {}
        )
        assert len(short_act) == 1 and short_rej == []

        # Full reduce with size_adjustments: in DB, missing DB, no analysis_id, bad float, and removed symbol
        ana_1 = SimpleNamespace(id=1, risk_multiplier=1.0)
        store.analyses = {1: ana_1}

        async def _fake_syn_reduce(*a: Any, **k: Any) -> Dict[str, Any]:
            return {
                "recommendation": "reduce",
                "keep": ["EURUSD", "GBPUSD", "AUDUSD", "NZDUSD"],
                "size_adjustments": {
                    "EURUSD": 0.5,
                    "GBPUSD": 0.6,
                    "AUDUSD": 0.7,
                    "NZDUSD": "bad",
                    "DROPPED": 0.4,
                },
            }

        monkeypatch.setattr(ps_mod, "ai_portfolio_synthesis", _fake_syn_reduce)
        kept, rej = await ps_mod.apply_portfolio_synthesis_reduction(
            [
                ("EURUSD", {"analysis_id": 1, "risk_multiplier": 1.0}),
                ("GBPUSD", {"analysis_id": 999}),
                ("AUDUSD", {}),
                ("NZDUSD", {}),
                ("DROPPED", {"analysis_id": 5}),
            ],
            SimpleNamespace(settings={}),
            {},
        )
        assert len(kept) == 4 and len(rej) == 1 and ana_1.risk_multiplier == 0.5

        # Empty size_adjustments & empty removed_trades + recommendation != reduce
        async def _fake_syn_reduce_empty(*a: Any, **k: Any) -> Dict[str, Any]:
            return {"recommendation": "reduce", "keep": ["EURUSD", "GBPUSD", "AUDUSD"], "size_adjustments": {}}

        monkeypatch.setattr(ps_mod, "ai_portfolio_synthesis", _fake_syn_reduce_empty)
        kept2, rej2 = await ps_mod.apply_portfolio_synthesis_reduction(
            [("EURUSD", {}), ("GBPUSD", {}), ("AUDUSD", {})], SimpleNamespace(settings={}), {}
        )
        assert len(kept2) == 3 and rej2 == []

        async def _fake_syn_exec_all(*a: Any, **k: Any) -> Dict[str, Any]:
            return {"recommendation": "execute_all"}

        monkeypatch.setattr(ps_mod, "ai_portfolio_synthesis", _fake_syn_exec_all)
        kept3, _ = await ps_mod.apply_portfolio_synthesis_reduction(
            [("EURUSD", {}), ("GBPUSD", {}), ("AUDUSD", {})], SimpleNamespace(settings={}), {}
        )
        assert len(kept3) == 3

        # Exception -> 0.5x damping fallback
        async def _fake_syn_err(*a: Any, **k: Any) -> Dict[str, Any]:
            raise RuntimeError("syn crash")

        monkeypatch.setattr(ps_mod, "ai_portfolio_synthesis", _fake_syn_err)
        bad_act: Any = [("EURUSD", {"risk_multiplier": 1.0}), ("GBPUSD", "non_dict"), ("AUDUSD", {})]
        damped, _ = await ps_mod.apply_portfolio_synthesis_reduction(bad_act, SimpleNamespace(settings={}), {})
        assert damped[0][1]["risk_multiplier"] == 0.5 and damped[1][1]["risk_multiplier"] == 0.5

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# level_synthesizer.py
# ---------------------------------------------------------------------------


def test_level_synthesizer_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _RiskFakeStore()
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: store)

    assert ls_mod._safe_num(None, 1.0) == 1.0
    assert ls_mod._safe_num("$1,234.50") == 1234.5
    assert ls_mod._safe_num("NaN", 2.0) == 2.0
    assert ls_mod._safe_num("bad", 3.0) == 3.0

    import monika.application.analysis.calculators.intraday_level_optimizer as opt_mod
    import monika.domain.market.instrument_identity as id_mod

    async def _run() -> None:
        sched_syn = SimpleNamespace(settings={"trading": {"risk": {"allow_synthetic_atr_fallback": True}}}, mt5=None)
        sched_strict = SimpleNamespace(
            settings={"trading": {"risk": {"allow_synthetic_atr_fallback": False}}}, mt5=None
        )

        # 1. entry resolution from entry_zone malformed JSON -> price_at_analysis -> state_asset_analyses -> mt5 -> DB close
        ana_bad_ez = SimpleNamespace(
            entry_price=None,
            entry_zone="{bad_json",
            price_at_analysis=None,
            stop_loss=None,
            take_profit=None,
            indicators="{bad_ind",
            decision="buy",
            invalidation="already_long_enough_invalidation_note",
            invalidation_direction="below",
            invalidation_price=1.0,
        )

        class _ErrMT5:
            async def get_symbol_info(self, sym: str) -> Dict[str, Any]:
                raise RuntimeError("mt5 down")

        sched_err_mt5 = SimpleNamespace(
            settings={"trading": {"risk": {"allow_synthetic_atr_fallback": False}}}, mt5=_ErrMT5()
        )
        store.fail_methods.update({"get_latest_price_close", "list_recent_hlc_bars"})

        # entry=0 -> stays 0
        e0, sl0, tp0 = await ls_mod.resolve_and_repair_levels(
            store, sched_err_mt5, "EURUSD", {"decision": "buy"}, ana=ana_bad_ez, state_asset_analyses={}
        )
        assert e0 == 0.0 and sl0 == 0.0 and tp0 == 0.0

        # Resolve from entry_zone JSON dict -> inverted SL triggers geometric inversion demote
        ana_ez_ok = SimpleNamespace(
            entry_price=None,
            entry_zone='{"price": 1.1000}',
            price_at_analysis=None,
            stop_loss=1.2000,
            take_profit=1.3000,
            decision="buy",
        )
        await ls_mod.resolve_and_repair_levels(store, sched_strict, "EURUSD", {"decision": "buy"}, ana=ana_ez_ok)
        assert ana_ez_ok.decision == "wait"

        # Resolve from price_at_analysis -> SELL with valid structural levels from optimizer
        async def _fake_opt(**kwargs: Any) -> Dict[str, Any]:
            return {"top_sl_candidates": [{"price": 1.1200}], "top_tp_candidates": [{"price": 1.0800}]}

        monkeypatch.setattr(opt_mod, "compute_optimal_levels", _fake_opt)
        ana_opt = SimpleNamespace(
            entry_price=None, entry_zone=None, price_at_analysis=1.1000, stop_loss=None, take_profit=None
        )
        r_opt: Dict[str, Any] = {"decision": "sell"}
        await ls_mod.resolve_and_repair_levels(store, sched_strict, "EURUSD", r_opt, ana=ana_opt)
        assert r_opt["stop_loss"] == 1.12 and r_opt["take_profit"] == 1.08

        # Optimizer exception + HLC bar fallback + still_invalid wait demote when BUY entry_p too low for atr
        async def _err_opt(**kwargs: Any) -> Dict[str, Any]:
            raise RuntimeError("opt fail")

        monkeypatch.setattr(opt_mod, "compute_optimal_levels", _err_opt)
        store.fail_methods.clear()
        store.price_close = 0.0001
        store.hlc_bars = [(0.001, 0.0, 0.0001), (0.001, 0.0, 0.0001)]
        r_small: Dict[str, Any] = {"decision": "buy"}
        await ls_mod.resolve_and_repair_levels(store, sched_strict, "EURUSD", r_small)
        assert r_small["decision"] == "wait"

        # Missing ATR + allow_synthetic_atr_fallback=False -> fail-closed return (entry_p, 0, 0)
        store.hlc_bars = []
        ana_no_atr = SimpleNamespace(
            entry_price=1.2, stop_loss=None, take_profit=None, indicators={"atr": 0.0}, decision="sell"
        )
        r_no_atr: Dict[str, Any] = {"decision": "sell"}
        res_no_atr = await ls_mod.resolve_and_repair_levels(store, sched_strict, "EURUSD", r_no_atr, ana=ana_no_atr)
        assert (
            res_no_atr == (1.2, 0.0, 0.0)
            and r_no_atr["synthesis_error"] == "atr_unavailable"
            and ana_no_atr.decision == "wait"
        )

        # Resolve from state_asset_analyses & synthetic ATR across Crypto, Gold, and JPY (with identity error fallback)
        monkeypatch.setattr(
            id_mod, "resolve_instrument_identity", lambda s: (_ for _ in ()).throw(RuntimeError("id err"))
        )
        r_btc: Dict[str, Any] = {"decision": "buy"}
        await ls_mod.resolve_and_repair_levels(
            store, sched_syn, "BTCUSD", r_btc, state_asset_analyses={"BTCUSD": {"entry_price": 50000.0}}
        )
        assert r_btc["stop_loss"] == 48500.0

        class _OkMT5:
            async def get_symbol_info(self, sym: str) -> Dict[str, Any]:
                return {"ask": 2000.0, "bid": 1999.0}

        sched_mt5_syn = SimpleNamespace(settings=sched_syn.settings, mt5=_OkMT5())
        r_xau: Dict[str, Any] = {"decision": "sell"}
        await ls_mod.resolve_and_repair_levels(store, sched_mt5_syn, "XAUUSD", r_xau)
        assert r_xau["entry_price"] == 1999.0 and r_xau["take_profit"] < 1999.0

        r_jpy: Dict[str, Any] = {"decision": "buy", "entry_price": 150.0}
        await ls_mod.resolve_and_repair_levels(store, sched_syn, "USDJPY", r_jpy)
        assert r_jpy["stop_loss"] < 150.0 and "Invalidates" not in r_jpy["invalidation"]

        # Additional branches in level_synthesizer: non-dict entry_zone/indicators, non-dict mt5 info, None optimizer, empty candidates, session=None, SPX fallback, point_size=0
        ana_extra = SimpleNamespace(
            entry_price=None,
            entry_zone="[1, 2]",
            price_at_analysis=None,
            stop_loss=None,
            take_profit=None,
            indicators="[1, 2]",
            decision="buy",
        )

        class _NonDictMT5:
            async def get_symbol_info(self, sym: str) -> Any:
                return ["bad"]

        store.price_close = None
        monkeypatch.setattr(opt_mod, "compute_optimal_levels", _fake_opt)

        async def _none_opt(**k: Any) -> Any:
            return None

        monkeypatch.setattr(opt_mod, "compute_optimal_levels", _none_opt)
        res_nd = await ls_mod.resolve_and_repair_levels(
            None,
            SimpleNamespace(mt5=_NonDictMT5()),
            "SPX",
            {"decision": "buy", "invalidation_direction": "below"},
            ana=ana_extra,
        )
        assert res_nd == (0.0, 0.0, 0.0)

        # Inverted with ana=None + point_size <= 0 + empty opt candidates + no ana wait + still_invalid with ana
        await ls_mod.resolve_and_repair_levels(
            store,
            sched_strict,
            "SPX",
            {"decision": "buy", "entry_price": 100.0, "stop_loss": 105.0, "take_profit": 110.0},
        )

        async def _empty_cand_opt(**k: Any) -> Dict[str, Any]:
            return {"top_sl_candidates": [], "top_tp_candidates": []}

        monkeypatch.setattr(opt_mod, "compute_optimal_levels", _empty_cand_opt)
        monkeypatch.setattr(id_mod, "resolve_instrument_identity", lambda s: SimpleNamespace(point_size=0.0))
        r_spx: Dict[str, Any] = {"decision": "buy", "entry_price": 0.0001}
        await ls_mod.resolve_and_repair_levels(
            store,
            sched_syn,
            "SPX",
            r_spx,
            ana=SimpleNamespace(
                entry_price=None,
                entry_zone=None,
                price_at_analysis=None,
                stop_loss=None,
                take_profit=None,
                indicators="{bad",
                decision="buy",
            ),
        )
        assert r_spx["decision"] == "wait"
        await ls_mod.resolve_and_repair_levels(store, sched_strict, "SPX", {"decision": "buy", "entry_price": 100.0})

        # Optimizer returns None with entry > 0, non-dict indicators JSON, session=None, scheduler without settings, list_recent_hlc_bars failure, EURUSD identity error
        monkeypatch.setattr(opt_mod, "compute_optimal_levels", _none_opt)
        r_eur_none: Dict[str, Any] = {"decision": "buy", "entry_price": 1.1}
        await ls_mod.resolve_and_repair_levels(
            None,
            SimpleNamespace(),
            "EURUSD",
            r_eur_none,
            ana=SimpleNamespace(
                entry_price=None,
                entry_zone=None,
                price_at_analysis=None,
                stop_loss=None,
                take_profit=None,
                indicators="[1, 2]",
                decision="buy",
            ),
        )
        assert r_eur_none["decision"] == "wait"

        store.fail_methods.add("list_recent_hlc_bars")
        r_bars_err: Dict[str, Any] = {"decision": "buy", "entry_price": 1.1}
        await ls_mod.resolve_and_repair_levels(store, sched_strict, "EURUSD", r_bars_err)
        assert r_bars_err["synthesis_error"] == "atr_unavailable"
        store.fail_methods.clear()

        # resolve_instrument_identity raising with EURUSD synthetic fallback hits digits=5
        monkeypatch.setattr(
            id_mod, "resolve_instrument_identity", lambda s: (_ for _ in ()).throw(RuntimeError("id err"))
        )
        r_eur_syn: Dict[str, Any] = {"decision": "buy", "entry_price": 1.1}
        await ls_mod.resolve_and_repair_levels(store, sched_syn, "EURUSD", r_eur_syn)
        assert r_eur_syn["stop_loss"] < 1.1

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# proposal_notifier.py
# ---------------------------------------------------------------------------


def test_proposal_notifier_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _RiskFakeStore()
    runtime = _RiskFakeRuntime()
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: store if name == "graph_store" else runtime)

    assert pn_mod._calculate_pip_factor("XAUUSD") == 10.0
    assert pn_mod._calculate_pip_factor("XAGUSD") == 100.0
    assert pn_mod._calculate_pip_factor("BTCUSD") == 1.0
    assert pn_mod._calculate_pip_factor("US30") == 1.0
    assert pn_mod._calculate_pip_factor("USDJPY") == 100.0
    assert pn_mod._calculate_pip_factor("EURUSD") == 10000.0

    assert pn_mod._clean_macro_narrative("") == "Macro baseline neutral across assets."
    assert pn_mod._clean_macro_narrative("# Title\n[SYSTEM]\n---") == "Title"
    assert pn_mod._clean_macro_narrative("# Head\n" + ("Word " * 50) + "End.").endswith("...")

    # _build_macro_section
    brief = SimpleNamespace(
        id=7,
        macro_regime="risk_off",
        risk_sentiment="bearish",
        currency_bias={"EUR": "bullish", "USD": "bearish", "GOLD": "bullish"},
        macro_narrative="Solid growth.",
    )
    assert "Currency Bias" in pn_mod._build_macro_section("EURUSD", brief)
    assert "Asset Bias" in pn_mod._build_macro_section("GOLD", brief)
    assert "Standalone mode" in pn_mod._build_macro_section("GOLD", None)
    brief_no_bias = SimpleNamespace(id=None, macro_regime="", risk_sentiment="", currency_bias={}, macro_narrative="")
    assert "Macro Narrative" in pn_mod._build_macro_section("SPX", brief_no_bias)

    # _build_reasoning_section (LLM + bad/good/non-str/truthy-verdict-no-dissent; Quant + None/no-doc StrategyRegistry + empty/None factors)
    ana_llm_verdict_only = SimpleNamespace(
        source_strategy_id=None,
        decision_source="llm_debate",
        rationale="R",
        debate_verdict="Consensus OK",
        debate_bear_dissent=None,
        invalidation=None,
    )
    assert "Debate Consensus" in pn_mod._build_reasoning_section(ana_llm_verdict_only)
    ana_ez_nondict = SimpleNamespace(
        decision="buy",
        confidence=0.6,
        entry_zone='["price"]',
        price_at_analysis=None,
        stop_loss=1.09,
        take_profit=1.12,
        rationale="R",
    )
    assert "TRADE PROPOSAL" in pn_mod._format_proposal_card("EURUSD", ana_ez_nondict, None)

    # _build_reasoning_section (LLM + bad/good/non-str dissent; Quant + None/no-doc StrategyRegistry + empty/None factors)
    ana_llm_nodis = SimpleNamespace(
        source_strategy_id=None,
        decision_source="llm_debate",
        rationale="R",
        debate_verdict=None,
        debate_bear_dissent=None,
        invalidation=None,
    )
    assert "Rationale:" in pn_mod._build_reasoning_section(ana_llm_nodis)
    ana_llm_dict_dis = SimpleNamespace(
        source_strategy_id=None,
        decision_source="llm_debate",
        rationale="R",
        debate_verdict="V",
        debate_bear_dissent={"x": 1},
        invalidation="Inv",
    )
    assert "Dissenting Argument" in pn_mod._build_reasoning_section(ana_llm_dict_dis)
    ana_llm_nonbear = SimpleNamespace(
        source_strategy_id=None,
        decision_source="llm_debate",
        rationale="R",
        debate_verdict=None,
        debate_bear_dissent='{"other": 1}',
        invalidation=None,
    )
    assert "Dissenting Argument" in pn_mod._build_reasoning_section(ana_llm_nonbear)

    ana_llm = SimpleNamespace(
        source_strategy_id=None,
        decision_source="llm_debate",
        rationale="Bullish setup",
        debate_verdict="Buy approved",
        debate_bear_dissent='{"bear_dissent": "Tight resistance"}',
        invalidation="Close below 1.09",
    )
    assert "Tight resistance" in pn_mod._build_reasoning_section(ana_llm)
    ana_llm_bad = SimpleNamespace(
        source_strategy_id=None,
        decision_source="llm_debate",
        rationale="Wait",
        debate_verdict=None,
        debate_bear_dissent="{not_json",
        invalidation=None,
    )
    assert "Dissenting Argument" in pn_mod._build_reasoning_section(ana_llm_bad)

    import monika.application.analysis.strategies.registry as reg_mod

    class _Strat:
        """Mean reversion doc line."""

        factor_family = "mean_rev"

    class _StratNoDoc:
        factor_family = "trend"

    monkeypatch.setattr(
        reg_mod.StrategyRegistry,
        "get",
        staticmethod(lambda sid: _Strat if sid == "ok_strat" else (_StratNoDoc if sid == "nodoc" else None)),
    )
    ana_quant_nodoc = SimpleNamespace(
        source_strategy_id="nodoc",
        decision_source="quant_nd",
        rationale="S",
        confluence_factors_json="[]",
        invalidation=None,
    )
    assert "Signal Trigger" in pn_mod._build_reasoning_section(ana_quant_nodoc)
    ana_quant_none_s = SimpleNamespace(
        source_strategy_id="miss_strat",
        decision_source="quant_m",
        rationale="S",
        confluence_factors_json=None,
        invalidation=None,
    )
    assert "Signal Trigger" in pn_mod._build_reasoning_section(ana_quant_none_s)
    ana_quant = SimpleNamespace(
        source_strategy_id="ok_strat",
        decision_source="quant_ok_strat",
        rationale="Signal fired | [Arbitrator: OK]",
        confluence_factors_json='["rsi", "fvg"]',
        invalidation="1.05",
    )
    assert "Mean reversion doc line." in pn_mod._build_reasoning_section(ana_quant)

    monkeypatch.setattr(
        reg_mod.StrategyRegistry, "get", staticmethod(lambda sid: (_ for _ in ()).throw(RuntimeError("reg err")))
    )
    ana_quant_bad = SimpleNamespace(
        source_strategy_id="err_strat",
        decision_source="quant_err",
        rationale="Sig",
        confluence_factors_json="{bad",
        invalidation=None,
    )
    assert "Arbitration Source" in pn_mod._build_reasoning_section(ana_quant_bad)

    # _format_proposal_card & _format_execution_card
    ana_card = SimpleNamespace(
        decision="buy",
        confidence=0.8,
        entry_zone='{"price": 1.1000}',
        price_at_analysis="bad_float",
        stop_loss=1.0900,
        take_profit=1.1200,
        rationale="Go",
    )
    card_prop = pn_mod._format_proposal_card("EURUSD", ana_card, brief, banner_notice="Heads up")
    assert "R:R:" in card_prop and "Heads up" in card_prop
    ana_card_bad_ez = SimpleNamespace(
        decision="sell",
        confidence=0.5,
        entry_zone='{"price": 1.1',
        price_at_analysis=None,
        stop_loss=None,
        take_profit=None,
        rationale="R",
    )
    assert "Market" not in pn_mod._format_proposal_card("EURUSD", ana_card_bad_ez, None)
    ana_card_nopx_tp = SimpleNamespace(
        decision="buy",
        confidence=0.5,
        entry_zone="market",
        price_at_analysis=1.1,
        stop_loss=1.1,
        take_profit=None,
        rationale="R",
    )
    assert "N/A" in pn_mod._format_proposal_card("EURUSD", ana_card_nopx_tp, None)
    ana_card_zero_risk = SimpleNamespace(
        decision="buy",
        confidence=0.5,
        entry_zone='{"other": 1}',
        price_at_analysis=1.1,
        stop_loss=1.1,
        take_profit=1.2,
        rationale="R",
    )
    assert "R:R:" not in pn_mod._format_proposal_card("EURUSD", ana_card_zero_risk, None)

    exec_res = SimpleNamespace(
        mt5_ticket=12345,
        executed_lots=0.1,
        executed_price=None,
        sizing=SimpleNamespace(risk_pct=1.0),
        risk_checks_passed=["c1", "c2"],
    )
    ana_exec = SimpleNamespace(
        decision="buy", confidence=0.8, price_at_analysis="bad_f", stop_loss=1.09, take_profit=1.12, rationale="Ok"
    )
    assert "Market Fill" in pn_mod._format_execution_card("EURUSD", ana_exec, brief, exec_res)
    ana_exec_nopx = SimpleNamespace(
        decision="buy", confidence=0.8, price_at_analysis=None, stop_loss=1.1, take_profit=None, rationale="Ok"
    )
    assert "Market Fill" in pn_mod._format_execution_card("EURUSD", ana_exec_nopx, brief, exec_res)
    exec_res2 = SimpleNamespace(
        mt5_ticket=1,
        executed_lots=0.1,
        executed_price=1.1,
        sizing=SimpleNamespace(risk_pct=1.0),
        risk_checks_passed=["c1"],
    )
    assert "pips" in pn_mod._format_execution_card("EURUSD", ana_exec, brief, exec_res2)
    assert "R:R:" not in pn_mod._format_execution_card(
        "EURUSD",
        ana_exec_nopx,
        brief,
        SimpleNamespace(mt5_ticket=1, executed_lots=None, executed_price=1.1, sizing=None, risk_checks_passed=None),
    )
    ana_exec_zr = SimpleNamespace(
        decision="buy", confidence=0.8, price_at_analysis=1.1, stop_loss=1.1, take_profit=1.2, rationale="Ok"
    )
    assert "R:R:" not in pn_mod._format_execution_card("EURUSD", ana_exec_zr, brief, exec_res2)

    async def _run() -> None:
        await pn_mod.send_proposal_notifications([])
        store.analyses = {10: ana_card}
        store.briefs_by_id[5] = brief
        ana_card.brief_id = 5
        await pn_mod.send_proposal_notifications(
            [("X", {}), ("MISS", {"analysis_id": 999}), ("EURUSD", {"analysis_id": 10})]
        )
        ana_card.brief_id = None
        await pn_mod.send_proposal_notifications([("EURUSD", {"analysis_id": 10})])
        assert len(runtime.proposals) == 2

        ana_exec.symbol = "EURUSD"
        ana_exec.brief_id = 5
        await pn_mod.send_execution_notification(ana_exec, exec_res2)
        ana_exec.brief_id = None
        await pn_mod.send_execution_notification(ana_exec, exec_res2)
        assert len(runtime.infos) == 2

        runtime.fail_send = True
        await pn_mod.send_proposal_notifications([("EURUSD", {"analysis_id": 10})])
        await pn_mod.send_execution_notification(ana_exec, exec_res2)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# quant_arbitration.py
# ---------------------------------------------------------------------------


def test_quant_arbitration_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _RiskFakeStore()
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: store)

    import monika.application.analysis.arbitration.signal_arbitrator as sa_mod
    import monika.application.analysis.calculators.technical_regime_calculator as trc_mod
    import monika.application.analysis.strategies.decay_monitor as dm_mod
    import monika.application.analysis.strategies.pretrade_gate as pg_mod
    import monika.application.analysis.strategies.registry as reg_mod
    import monika.domain.ports as dp_mod

    # Mode ai_only fast exit
    async def _run_ai_only() -> None:
        act, rej = await qa_mod.run_quant_arbitration(
            SimpleNamespace(settings={"trading": {"decision_mode": "ai_only"}}),
            [("EURUSD", {"decision": "buy"})],
            {},
            {},
        )
        assert act == [("EURUSD", {"decision": "buy"})] and rej == []

    asyncio.run(_run_ai_only())

    # Full matrix run
    class _FakeEvStore:
        def __init__(self, two_args: bool = True) -> None:
            self.two_args = two_args

        def is_strategy_eligible_to_trade(self, sid: str, **kwargs: Any):
            if not self.two_args and kwargs:
                raise TypeError("legacy sig")
            return sid == "s_elig", "ok"

    class _FakeDecayMon:
        def is_tradeable(self, sid: str) -> bool:
            return sid != "s_decayed"

        def is_live_ready(self, sid: str) -> bool:
            return sid == "s_live"

    async def _fake_regime(session: Any, sym: str, settings: Any) -> Any:
        if sym == "REG_ERR":
            raise RuntimeError("reg err")
        if sym == "REG_STR":
            return "trending"
        return {"regime": "trending"}

    class _FakeReg:
        @staticmethod
        async def evaluate_all(session: Any, symbol: str, settings: Any, current_regime: str = ""):
            if symbol == "EVAL_ERR":
                raise RuntimeError("eval err")
            if symbol == "NONE_SIG":
                return []
            return [
                SimpleNamespace(valid=False, direction="buy", strategy_id="s_bad"),
                SimpleNamespace(valid=True, direction="buy", strategy_id=""),
                SimpleNamespace(valid=True, direction="buy", strategy_id="s_decayed"),
                SimpleNamespace(valid=True, direction="buy", strategy_id="s_quar"),
                SimpleNamespace(valid=True, direction="buy", strategy_id="s_not_elig"),
                SimpleNamespace(
                    valid=True,
                    direction="buy",
                    strategy_id="s_elig",
                    confidence=0.8,
                    meta={"trailing_override": {"k": 1}, "macro_gate_exempt": True},
                ),
                SimpleNamespace(
                    valid=True,
                    direction="buy",
                    strategy_id="s_live",
                    confidence=0.7,
                    meta={"trailing_override": {"k": 2}},
                ),
            ]

        @staticmethod
        def get_tier(sid: str, symbol: str = "") -> StrategyTier:
            if sid == "s_quar":
                return StrategyTier.QUARANTINED
            if sid == "s_live":
                return StrategyTier.VALIDATED
            return StrategyTier.EXPERIMENTAL

    class _FakeArbitrator:
        def __init__(self, settings: Any) -> None:
            self.calls: List[str] = []

        async def arbitrate(
            self, *, session: Any, symbol: str, quant_signal: Any, llm_decision: Any, vix_level: float, regime_info: Any
        ) -> ArbitrationResult:
            self.calls.append(symbol)
            if symbol == "SUPP":
                return ArbitrationResult(
                    symbol=symbol,
                    decision="wait",
                    confidence=0.2,
                    risk_multiplier=1.0,
                    selected_source="none",
                    arbitration_reason="suppressed",
                )
            if symbol == "NONE_SIG":
                return ArbitrationResult(
                    symbol=symbol,
                    decision="avoid",
                    confidence=0.1,
                    risk_multiplier=1.0,
                    selected_source="none",
                    arbitration_reason="avoided_non_act",
                )
            if symbol == "HOLD_SIG":
                return ArbitrationResult(
                    symbol=symbol,
                    decision="hold",
                    confidence=0.5,
                    risk_multiplier=1.0,
                    selected_source="llm_hold",
                    arbitration_reason="hold_decision",
                )
            if symbol == "CONC":
                return ArbitrationResult(
                    symbol=symbol,
                    decision="buy",
                    confidence=0.85,
                    risk_multiplier=0.9,
                    selected_source="concordant",
                    arbitration_reason="concordant",
                )
            if symbol == "NO_OPT":
                return ArbitrationResult(
                    symbol=symbol,
                    decision="buy",
                    confidence=0.8,
                    risk_multiplier=0.8,
                    selected_source="quant",
                    entry_price=0.0,
                    stop_loss=0.0,
                    take_profit=0.0,
                    arbitration_reason="quant_zero_levels",
                    meta={"strategy_id": "s_live"},
                )
            if symbol == "PROMO_FAIL":
                store.created_id = None
            else:
                store.created_id = 77
            return ArbitrationResult(
                symbol=symbol,
                decision="buy",
                confidence=0.8,
                risk_multiplier=0.8,
                selected_source="quant",
                entry_price=1.10,
                stop_loss=1.09,
                take_profit=1.12,
                arbitration_reason="quant ok",
                meta={"strategy_id": "s_live", "evidence_status": "live"},
            )

    monkeypatch.setattr(trc_mod, "classify_market_regime", _fake_regime)
    monkeypatch.setattr(dm_mod, "get_strategy_decay_monitor", lambda: _FakeDecayMon())
    monkeypatch.setattr(reg_mod, "StrategyRegistry", _FakeReg)
    monkeypatch.setattr(sa_mod, "SignalArbitrator", _FakeArbitrator)
    monkeypatch.setattr(qa_mod, "resolve_and_repair_levels", lambda **k: asyncio.sleep(0))

    async def _run_full() -> None:
        # 1. With valid VIX float and dict asset_analyses containing non-dict entry + WAIT/HOLD/NO_OPT/CONC
        store.fail_methods.clear()
        store.vix_close = 18.2
        monkeypatch.setattr(dp_mod, "get_default_evidence_store", lambda: _FakeEvStore(two_args=True))
        store.analyses = {
            20: SimpleNamespace(
                id=20,
                decision="buy",
                confidence=0.8,
                risk_multiplier=1.0,
                entry_price=1.1,
                stop_loss=1.0,
                take_profit=1.2,
                decision_source="",
                arbitration_reason="",
                source_strategy_id="",
            ),
        }
        act_list: Any = [
            ("NON_DICT", "bad"),
            ("INVALID_DEC", {"decision": "weird", "success": True}),
            ("SKIP_DEC", {"decision": "skip", "success": True}),
            ("ARB_KEEP", {"decision": "buy", "arbitrated_by": "prev", "analysis_id": 1}),
            ("ARB_DROP", {"decision": "wait", "arbitrated_by": "prev", "analysis_id": 2}),
            ("SUPP", {"decision": "buy", "analysis_id": 20}),
            ("CONC", {"decision": "buy", "analysis_id": 20, "arbitration_reason": "r"}),
            ("NO_OPT", {"decision": "buy", "analysis_id": 20}),
            ("REG_ERR", {"decision": "buy", "analysis_id": 20}),
        ]
        asset_analyses_list: Any = [
            {"symbol": "", "decision": "buy"},
            "bad_item",
            {"symbol": "CONC", "decision": "buy"},
            {"symbol": "BAD_A", "decision": "unknown", "success": False},
            {"symbol": "SKIP_A", "decision": "skip"},
            {"symbol": "REG_STR", "decision": "buy", "arbitrated_by": "prev"},
            {"symbol": "EVAL_ERR", "decision": "buy"},
            {"symbol": "NONE_SIG", "decision": "wait", "reflection_filtered": "macro"},
            {"symbol": "HOLD_SIG", "decision": "wait"},
            {"symbol": "PROMO_FAIL", "decision": "wait"},
            {"symbol": "PROMO_OK", "decision": "wait"},
        ]
        filtered, rej = await qa_mod.run_quant_arbitration(
            SimpleNamespace(settings={}), act_list, asset_analyses_list, {"brief_id": 1}
        )
        assert any(s == "CONC" for s, _ in filtered)
        assert any(s == "PROMO_OK" for s, _ in filtered)
        assert any(x["symbol"] == "SUPP" for x in rej)
        assert any(x["symbol"] == "ARB_DROP" for x in rej)

        # 2. Dict asset_analyses (including scalar non-dict entry), legacy ev_store (two_args=False),
        #    orthogonal signal promotion without validated live tier, None VIX -> fail VIX, and NO_SID quant
        store.vix_close = None
        aa_dict: Dict[str, Any] = {
            "NOT_A_DICT": "scalar",
            "NONE_SIG": {"decision": "wait"},
            "PROMO_OK": {"decision": "wait"},
        }
        monkeypatch.setattr(dp_mod, "get_default_evidence_store", lambda: _FakeEvStore(two_args=False))
        orig_tier = _FakeReg.get_tier
        orig_eval = _FakeReg.evaluate_all

        async def _ortho_eval(session: Any, symbol: str, settings: Any, current_regime: str = ""):
            return [
                SimpleNamespace(
                    valid=True,
                    direction="buy",
                    strategy_id="s_elig",
                    confidence=0.85,
                    meta={"macro_gate_exempt": True},
                )
            ]

        monkeypatch.setattr(_FakeReg, "get_tier", staticmethod(lambda sid, symbol="": StrategyTier.EXPERIMENTAL))
        monkeypatch.setattr(_FakeReg, "evaluate_all", staticmethod(_ortho_eval))
        f2, _ = await qa_mod.run_quant_arbitration(
            SimpleNamespace(settings={}),
            [("DROPPED_NO_ID", {"decision": "buy"})],
            aa_dict,
            {},
        )
        assert isinstance(f2, list)

        # Also cover incubating non-actionable suppression, non-empty invalid signals (valid_sigs empty),
        # concordant with no active signal, missing decision_source, scalar asset_analyses[sym], and failed VIX query
        store.fail_methods.add("get_latest_vix_close")

        async def _inc_only(session: Any, symbol: str, settings: Any, current_regime: str = ""):
            if symbol in ("NO_VALID_SIG", "CONC_NO_SIG", "SCALAR_AA"):
                return [SimpleNamespace(valid=False, direction="buy", strategy_id="s")]
            return [SimpleNamespace(valid=True, direction="buy", strategy_id="s_elig", confidence=0.5, meta={})]

        class _EdgeArb(_FakeArbitrator):
            async def arbitrate(self, **kwargs: Any) -> ArbitrationResult:
                sym_k = kwargs["symbol"]
                if sym_k == "CONC_NO_SIG":
                    return ArbitrationResult(
                        symbol=sym_k,
                        decision="buy",
                        confidence=0.8,
                        risk_multiplier=1.0,
                        selected_source="concordant",
                        arbitration_reason="conc_no_sig",
                    )
                if sym_k == "SCALAR_AA":
                    return ArbitrationResult(
                        symbol=sym_k,
                        decision="buy",
                        confidence=0.75,
                        risk_multiplier=1.0,
                        selected_source="llm_only",
                        arbitration_reason="llm",
                    )
                return await super().arbitrate(**kwargs)

        monkeypatch.setattr(_FakeReg, "evaluate_all", staticmethod(_inc_only))
        monkeypatch.setattr(dp_mod, "get_default_evidence_store", lambda: _FakeEvStore(two_args=True))
        monkeypatch.setattr(sa_mod, "SignalArbitrator", _EdgeArb)
        f3, _ = await qa_mod.run_quant_arbitration(
            SimpleNamespace(settings={}),
            [
                ("CONC", {"decision": "buy"}),
                ("NO_VALID_SIG", {"decision": "buy"}),
                ("CONC_NO_SIG", {"decision": "buy"}),
                ("SCALAR_AA", {"decision": "buy", "confidence": 0.7, "decision_source": "", "analysis_id": 20}),
            ],
            {"INC_ONLY": {"decision": "wait"}, "SCALAR_AA": "scalar_not_dict"},
            {},
        )
        assert isinstance(f3, list)
        monkeypatch.setattr(sa_mod, "SignalArbitrator", _FakeArbitrator)
        monkeypatch.setattr(_FakeReg, "get_tier", orig_tier)
        monkeypatch.setattr(_FakeReg, "evaluate_all", orig_eval)

    asyncio.run(_run_full())
