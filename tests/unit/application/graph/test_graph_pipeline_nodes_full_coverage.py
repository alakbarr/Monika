"""100% statement and branch coverage tests for graph/nodes pipeline modules."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

import monika.core.container as bootstrap_mod
import monika.application.graph.nodes.data_node as data_mod
import monika.application.graph.nodes.debate_node as debate_facade_mod
import monika.application.graph.nodes.execution_node as exec_mod
import monika.application.graph.nodes.fundamental_node as fund_mod
import monika.application.graph.nodes.per_asset_node as pa_mod
import monika.application.graph.nodes.plan_refinement_node as pr_mod
import monika.application.graph.nodes.reflection_node as refl_mod
import monika.application.graph.nodes.risk_gate_node as rg_mod
from monika.application.analysis.strategies.base_strategy import StrategyTier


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


class _PipeStore:
    def __init__(self) -> None:
        self.cfg: Dict[str, str] = {}
        self.analyses: Dict[int, Any] = {}
        self.briefs: List[Any] = []
        self.latest_brief: Any = None
        self.cal_fetch_time: Optional[datetime] = None
        self.future_cov = True
        self.swing_count = 1
        self.vix_close: Optional[float] = 16.0
        self.dxy_closes: List[float] = [100.0, 100.0, 100.0, 100.0, 100.0]
        self.user_intel: List[Dict[str, Any]] = []
        self.open_positions: List[Any] = []
        self.open_pos_count = 0
        self.fail_methods: set[str] = set()
        self.upserts: List[tuple[str, str]] = []
        self.events: List[str] = []
        self.commits = 0
        self.rollbacks = 0
        self.flushes = 0

    @asynccontextmanager
    async def open_tx(self):
        yield self

    async def commit_tx(self, *, tx: Any = None) -> None:
        self.commits += 1

    async def commit(self) -> None:
        self.commits += 1

    async def rollback_tx(self, *, tx: Any = None) -> None:
        if "rollback_tx" in self.fail_methods:
            raise RuntimeError("rb fail")
        self.rollbacks += 1

    async def flush_tx(self, *, tx: Any = None) -> None:
        self.flushes += 1

    async def get_system_config_value(self, key: str, *, tx: Any = None) -> Optional[str]:
        if "get_system_config_value" in self.fail_methods:
            raise RuntimeError("cfg err")
        return self.cfg.get(key)

    async def upsert_system_config(self, key: str, val: str, *, tx: Any = None, commit: bool = False) -> None:
        if "upsert_system_config" in self.fail_methods:
            raise RuntimeError("upsert err")
        self.upserts.append((key, val))
        self.cfg[key] = val

    async def get_latest_calendar_fetch_time(self, *, as_of: Any = None, tx: Any = None) -> Optional[datetime]:
        if "get_latest_calendar_fetch_time" in self.fail_methods:
            raise RuntimeError("cal err")
        return self.cal_fetch_time

    async def has_calendar_coverage(self, **kwargs: Any) -> bool:
        return self.future_cov

    async def count_swing_points(self, **kwargs: Any) -> int:
        return self.swing_count

    async def get_latest_vix_close(self, **kwargs: Any) -> Optional[float]:
        if "get_latest_vix_close" in self.fail_methods:
            raise RuntimeError("vix err")
        return self.vix_close

    async def list_recent_dxy_closes(self, **kwargs: Any) -> List[float]:
        return list(self.dxy_closes)

    async def list_active_user_market_intel(self, **kwargs: Any) -> List[Dict[str, Any]]:
        if "list_active_user_market_intel" in self.fail_methods:
            raise RuntimeError("intel err")
        return list(self.user_intel)

    async def emit_trading_event(self, event_type: str, **kwargs: Any) -> None:
        if "emit_trading_event" in self.fail_methods:
            raise RuntimeError("emit err")
        self.events.append(event_type)

    async def get_latest_fundamental_brief(self, as_of: Any = None, offset: int = 0, *, tx: Any = None) -> Any:
        if "get_latest_fundamental_brief" in self.fail_methods:
            raise RuntimeError("brief err")
        if self.briefs and offset < len(self.briefs):
            return self.briefs[offset]
        return self.latest_brief

    async def list_open_positions(self, *, tx: Any = None) -> List[Any]:
        if "list_open_positions" in self.fail_methods:
            raise RuntimeError("open pos err")
        return list(self.open_positions)

    async def count_open_positions(self, *, tx: Any = None) -> int:
        return self.open_pos_count

    async def get_asset_analysis(self, analysis_id: int, *, tx: Any = None) -> Any:
        if "get_asset_analysis" in self.fail_methods:
            raise RuntimeError("get ana err")
        return self.analyses.get(int(analysis_id))

    async def find_asset_analysis_by_id(self, analysis_id: int, *, tx: Any = None) -> Any:
        return self.analyses.get(int(analysis_id))

    async def log_cycle_cost(self, **kwargs: Any) -> float:
        if "log_cycle_cost" in self.fail_methods:
            raise RuntimeError("cost err")
        return 0.42


class _PipeRuntime:
    def __init__(self) -> None:
        self.warnings: List[str] = []
        self.criticals: List[str] = []
        self.infos: List[str] = []
        self.proposals: List[Any] = []
        self.clients: Dict[str, Any] = {}
        self.fail_notify = False

    async def send_warning(self, msg: str) -> None:
        if self.fail_notify:
            raise RuntimeError("warn fail")
        self.warnings.append(msg)

    async def send_critical(self, msg: str) -> None:
        if self.fail_notify:
            raise RuntimeError("crit fail")
        self.criticals.append(msg)

    async def send_info(self, msg: str) -> None:
        if self.fail_notify:
            raise RuntimeError("info fail")
        self.infos.append(msg)

    async def send_trade_proposal(self, msg: str, *, analysis_id: int) -> None:
        if self.fail_notify:
            raise RuntimeError("prop fail")
        self.proposals.append((msg, analysis_id))

    def get_client_for_task(self, task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
        return self.clients.get(task_role)


# ---------------------------------------------------------------------------
# data_node.py
# ---------------------------------------------------------------------------


def test_data_node_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.economic_surprise as es_mod
    import monika.application.analysis.prefetch.macro_preprocessor as mp_mod
    import monika.application.analysis.prefetch.news_digest as nd_mod
    import monika.application.analytics.analysis_tracker as at_mod
    import monika.application.analytics.performance_reviewer as pr_rev_mod
    import monika.application.scheduler.adhoc_proxy as ah_mod
    import monika.application.services.market_structure_service as ms_mod
    import monika.application.services.technical_indicator_service as ti_mod
    import monika.application.validation.data_validator as dv_mod
    import monika.core.primitives.clock as clk_mod

    store = _PipeStore()
    runtime = _PipeRuntime()
    _patch_ports(monkeypatch, store, runtime)
    fixed_now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clk_mod, "now", lambda: fixed_now)

    async def _run() -> None:
        # 1. Scheduler missing (non-ad-hoc)
        res_nosched = await data_mod.fetch_data_node({"summary": {}}, config={})
        assert res_nosched["should_pause"] is True

        class _SurpriseState:
            count = 0

        async def _surprise_ok(session: Any) -> int:
            return _SurpriseState.count

        monkeypatch.setattr(es_mod, "compute_surprise_scores", _surprise_ok)

        class _FakeNewsProc:
            anomaly = False
            digest_val: Any = None
            fail = False

            def __init__(self, settings: Any) -> None:
                pass

            async def classify_unscored_news(self, session: Any, hours_back: int = 8) -> int:
                if self.fail:
                    raise RuntimeError("news err")
                return 3

            async def create_news_digest(self, session: Any, hours_back: int = 12) -> Any:
                return self.digest_val

        async def _fake_health(session: Any) -> Dict[str, Any]:
            return {"anomaly_alert": _FakeNewsProc.anomaly, "breaking_rate_pct": 85.0}

        monkeypatch.setattr(nd_mod, "NewsDigestProcessor", _FakeNewsProc)
        monkeypatch.setattr(nd_mod, "get_classification_health_report", _fake_health)

        class _FakeIndCalc:
            fail = False

            def __init__(self, session: Any, cfg: Any) -> None:
                pass

            async def compute_all_symbols(self, symbols: Any, tfs: Any) -> Dict[str, Any]:
                if self.fail:
                    raise RuntimeError("ind err")
                return {"EURUSD/H1": 10}

            async def compute_and_save(self, sym: str, tf: str) -> None:
                if self.fail:
                    raise RuntimeError("ind rec err")

        class _FakeStructSvc:
            fail = False

            def __init__(self, session: Any, cfg: Any) -> None:
                pass

            async def analyze_all(self, symbols: Any, tfs: Any) -> Dict[str, Any]:
                if self.fail:
                    raise RuntimeError("struct err")
                return {"EURUSD": {"H1": 5}}

        class _FakeMacroPre:
            fail = False

            def __init__(self, settings: Any) -> None:
                pass

            async def run_all_and_save(self, session: Any, univ: Any, tfs: Any) -> None:
                if self.fail:
                    raise RuntimeError("macro err")

        fund_regen_val = [False]
        fund_content_val: List[Any] = [None]
        weekly_content_val: List[Any] = [None]

        async def _fund_regen(session: Any):
            return fund_regen_val[0], "due"

        async def _fund_review(session: Any):
            return fund_content_val[0]

        async def _weekly(session: Any, settings: Any):
            return weekly_content_val[0]

        async def _no_inflation(session: Any, days_back: int = 14):
            return {"insufficient_data": True, "alert": False}

        async def _noop_overrides(session: Any):
            return None

        val_queue: List[Dict[str, Any]] = []

        async def _fake_val(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            if val_queue:
                return val_queue.pop(0)
            return {"errors": [], "warnings": []}

        monkeypatch.setattr(ti_mod, "TechnicalIndicatorService", _FakeIndCalc)
        monkeypatch.setattr(ms_mod, "MarketStructureService", _FakeStructSvc)
        monkeypatch.setattr(mp_mod, "MacroPreprocessor", _FakeMacroPre)
        monkeypatch.setattr(pr_rev_mod, "should_regenerate_fundamental_notes", _fund_regen)
        monkeypatch.setattr(pr_rev_mod, "generate_fundamental_performance_review", _fund_review)
        monkeypatch.setattr(pr_rev_mod, "generate_weekly_review", _weekly)
        monkeypatch.setattr(at_mod, "detect_score_inflation", _no_inflation)
        monkeypatch.setattr(at_mod, "compute_and_persist_factor_point_overrides", _noop_overrides)
        monkeypatch.setattr(dv_mod, "validate_data_freshness", _fake_val)

        class _AdHocStub:
            def __init__(self, settings: Any = None, symbols: Any = None) -> None:
                self.settings = settings or {}
                self.asset_universe = symbols or ["EURUSD"]
                self.mt5_timeframes = ["H1"]
                self._mt5 = None

        monkeypatch.setattr(ah_mod, "AdHocSchedulerProxy", _AdHocStub)

        # Ad-hoc full pass: vix=None (covers 511->540, 548->561) & short dxy (covers 562->569)
        store.vix_close = None
        store.dxy_closes = [100.0]
        res_adhoc = await data_mod.fetch_data_node(
            {"summary": {"is_ad_hoc": True}, "cycle_id": "c-adhoc"},
            config=SimpleNamespace(configurable={"settings": {"data_quality": {}}}),
        )
        assert res_adhoc["should_pause"] is False and res_adhoc["market_regime"] == "normal"

        # 2. Heavy error paths
        class _SyncSched:
            def __init__(self) -> None:
                self.settings: Dict[str, Any] = {
                    "data_quality": {"require_macro_data": False},
                    "trading": {"risk": {"vix_thresholds": {"pause": 40.0}}},
                }
                self.asset_universe = ["EURUSD"]
                self.mt5_timeframes = ["H1"]
                self._mt5 = None
                self._paper_tracker = None

            def _refresh_data_sources(self) -> Dict[str, Any]:
                return {"sync": True}

        async def _surprise_err(session: Any) -> int:
            raise RuntimeError("sur err")

        monkeypatch.setattr(es_mod, "compute_surprise_scores", _surprise_err)
        store.cfg["last_calendar_fetch_at"] = "not-iso"
        store.fail_methods.update(
            {
                "get_latest_calendar_fetch_time",
                "list_active_user_market_intel",
                "emit_trading_event",
                "get_latest_vix_close",
            }
        )
        _FakeNewsProc.fail = True
        _FakeIndCalc.fail = True
        _FakeStructSvc.fail = True
        _FakeMacroPre.fail = True

        async def _inf_err(session: Any, days_back: int = 14):
            raise RuntimeError("inf err")

        async def _ovr_err(session: Any):
            raise RuntimeError("ovr err")

        monkeypatch.setattr(at_mod, "detect_score_inflation", _inf_err)
        monkeypatch.setattr(at_mod, "compute_and_persist_factor_point_overrides", _ovr_err)

        class _ErrMT5:
            async def fetch_and_save_all(self, *args: Any, **kwargs: Any) -> Dict[str, int]:
                raise RuntimeError("mt5 down")

        sched_err = _SyncSched()
        sched_err._mt5 = _ErrMT5()
        val_queue.append({"errors": ["EURUSD/D1 Indicator is stale"], "warnings": ["w1"]})
        res_errs = await data_mod.fetch_data_node({"summary": {}}, config={"configurable": {"scheduler": sched_err}})
        assert res_errs["summary"]["indicators"]["error"] == "ind err"

        # 3. Recovery + VIX halt >= 40 + fund_regen=True with fund_content=None (285->290)
        store.fail_methods.clear()
        _FakeNewsProc.fail = False
        _FakeNewsProc.anomaly = True
        _FakeNewsProc.digest_val = "digest"
        _SurpriseState.count = 4
        monkeypatch.setattr(es_mod, "compute_surprise_scores", _surprise_ok)
        _FakeIndCalc.fail = False
        _FakeStructSvc.fail = False
        _FakeMacroPre.fail = False
        runtime.fail_notify = True

        store.cfg["last_calendar_fetch_at"] = (fixed_now - timedelta(hours=10)).replace(tzinfo=None).isoformat()
        store.future_cov = False

        class _OkMT5:
            def __init__(self, refetch_fail: bool = False, zero_refetch: bool = False) -> None:
                self.calls = 0
                self.refetch_fail = refetch_fail
                self.zero_refetch = zero_refetch

            async def fetch_and_save_all(
                self, session: Any, symbols: Any, timeframes: Any, count: int = 100
            ) -> Dict[str, int]:
                self.calls += 1
                if self.calls == 1:
                    return {f"{s}/{tf}": 0 for s in symbols for tf in timeframes}
                if self.refetch_fail:
                    raise RuntimeError("refetch err")
                if self.zero_refetch:
                    return {f"{s}/{tf}": 0 for s in symbols for tf in timeframes}
                return {f"{s}/{tf}": 5 for s in symbols for tf in timeframes}

        class _OkTracker:
            def __init__(self, regen: bool = False, err: bool = False) -> None:
                self.regen = regen
                self.err = err

            async def should_regenerate_performance_notes(self, session: Any):
                if self.err:
                    raise RuntimeError("trk err")
                return self.regen, "weekly"

            async def get_statistics(self, session: Any) -> Dict[str, Any]:
                return {"total_trades": 9}

        class _AsyncSched:
            def __init__(self, tfs: List[str], tracker: Any, mt5: Any, macro_req: bool = False) -> None:
                self.settings: Dict[str, Any] = {
                    "data_quality": {"require_macro_data": macro_req},
                    "trading": {"risk": {"vix_thresholds": {"pause": 40.0}}},
                }
                self.asset_universe = ["EURUSD", "GBPUSD"]
                self.mt5_timeframes = tfs
                self._paper_tracker = tracker
                self._mt5 = mt5

            async def _refresh_data_sources(self) -> Dict[str, Any]:
                return {"async": True}

        fund_regen_val[0] = True
        fund_content_val[0] = None

        async def _ok_inflation(session: Any, days_back: int = 14):
            return {
                "insufficient_data": False,
                "alert": True,
                "direction": "INFLATING",
                "drift": 3.0,
                "second_half_avg_score": 11.0,
            }

        monkeypatch.setattr(at_mod, "detect_score_inflation", _ok_inflation)
        monkeypatch.setattr(at_mod, "compute_and_persist_factor_point_overrides", _noop_overrides)

        store.vix_close = 42.0
        val_queue.extend(
            [
                {
                    "errors": [
                        "EURUSD/H1 OHLCV stale",
                        "EURUSD/H1 Indicator stale",
                        "EURUSD/H1 other_type stale",
                        "BAD_FORMAT",
                    ],
                    "warnings": [],
                },
                {"errors": ["EURUSD/H1 still_stale"], "warnings": []},
            ]
        )
        sched_halt = _AsyncSched(["H1", "M15"], _OkTracker(regen=False), _OkMT5(), macro_req=True)
        res_halt = await data_mod.fetch_data_node({"summary": {}}, config={"configurable": {"scheduler": sched_halt}})
        assert res_halt["should_pause"] is True and res_halt["summary"]["vix_halt"]["triggered"] is True

        # 4. weekly_regen=True with weekly_content=None (299->311) + all-stale send_critical err (486-487) + extreme_risk_off (VIX 36) + zero refetch (406->401)
        store.vix_close = 36.0
        fund_content_val[0] = "fund ok"
        weekly_content_val[0] = None
        store.cfg["news_auto_tighten"] = "1"
        store.future_cov = True
        store.swing_count = 0
        store.user_intel = [{"id": 1}]
        _FakeNewsProc.anomaly = False
        val_queue.append(
            {
                "errors": ["EURUSD/H1 OHLCV stale", "GBPUSD/D1 OHLCV stale", "global macro feed stale"],
                "warnings": [],
            }
        )
        sched_ex_none = _AsyncSched(["H1"], _OkTracker(regen=True), _OkMT5(zero_refetch=True), macro_req=True)
        res_ext = await data_mod.fetch_data_node({"summary": {}}, config={"configurable": {"scheduler": sched_ex_none}})
        assert res_ext["market_regime"] == "extreme_risk_off" and res_ext["should_pause"] is True

        # 5. weekly_content truthy + runtime.fail_notify=False + risk_on_complacent + dxy move + indicator init fail (429-430)
        runtime.fail_notify = False
        weekly_content_val[0] = "weekly ok"
        store.cfg.pop("last_calendar_fetch_at", None)
        store.cal_fetch_time = fixed_now - timedelta(hours=1)
        store.vix_close = 11.0
        store.dxy_closes = [105.0, 104.0, 103.0, 102.0, 100.0]

        async def _non_inf(session: Any, days_back: int = 14):
            return {"insufficient_data": False, "alert": True, "direction": "STABLE", "drift": 1.0}

        monkeypatch.setattr(at_mod, "detect_score_inflation", _non_inf)
        val_queue.extend(
            [
                {"errors": ["EURUSD/H1 OHLCV stale"], "warnings": []},
                {"errors": ["EURUSD/H1 OHLCV stale"], "warnings": []},
            ]
        )
        sched_comp = _AsyncSched(["H1"], _OkTracker(regen=True), _OkMT5(refetch_fail=True), macro_req=False)
        res_comp = await data_mod.fetch_data_node({"summary": {}}, config={"configurable": {"scheduler": sched_comp}})
        assert res_comp["market_regime"] == "risk_on_complacent" and res_comp["stale_assets"] == ["EURUSD"]

        # DXY extreme move (VIX 20.0) + risk_off all stale (29.0) + ind init err
        store.vix_close = 20.0
        res_dxy = await data_mod.fetch_data_node(
            {"summary": {}},
            config={
                "configurable": {"scheduler": _AsyncSched(["H1"], _OkTracker(err=True), _OkMT5(refetch_fail=True))}
            },
        )
        assert res_dxy["market_regime"] == "dxy_extreme_move"

        store.vix_close = 29.0
        store.dxy_closes = [100.0, 100.0, 100.0, 100.0, 100.0]

        def _boom_ind(*a: Any, **k: Any):
            raise RuntimeError("init err")

        monkeypatch.setattr(ti_mod, "TechnicalIndicatorService", _boom_ind)
        val_queue.append(
            {
                "errors": [
                    "EURUSD/W1 Indicator is stale",
                    "GBPUSD/H1 OHLCV is stale",
                    "EURUSD/H1 Indicator is stale",
                ],
                "warnings": [],
            }
        )
        sched_ro = _AsyncSched(["H1"], _OkTracker(regen=False), _OkMT5(zero_refetch=True), macro_req=False)
        res_ro = await data_mod.fetch_data_node({"summary": {}}, config={"configurable": {"scheduler": sched_ro}})
        assert res_ro["market_regime"] == "risk_off" and res_ro["should_pause"] is True

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# fundamental_node.py
# ---------------------------------------------------------------------------


def test_fundamental_node_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.protocol.ssvp_coordinator as ssvp_mod

    assert fund_mod.normalize_bias("hawkish strong") == "bullish"
    assert fund_mod.normalize_bias("dovish weak") == "bearish"
    assert fund_mod.normalize_bias("") == "neutral"

    store = _PipeStore()
    runtime = _PipeRuntime()
    _patch_ports(monkeypatch, store, runtime)

    async def _run() -> None:
        # 1. No scheduler
        assert (await fund_mod.fundamental_analysis_node({"summary": {}}, config={}))["should_pause"] is True

        # 2. Smart skip with log_fn and without log_fn (64->67)
        logs: List[str] = []

        async def _skip_yes():
            return True, "fresh_brief"

        async def _log_ok(s: Any, msg: str):
            logs.append(msg)

        sched_skip_nolog = SimpleNamespace(should_skip_full_cycle=_skip_yes)
        assert (
            await fund_mod.fundamental_analysis_node(
                {"summary": {}}, config={"configurable": {"scheduler": sched_skip_nolog}}
            )
        )["should_pause"] is True
        sched_skip = SimpleNamespace(should_skip_full_cycle=_skip_yes, log=_log_ok)
        res_skip = await fund_mod.fundamental_analysis_node(
            {"summary": {}}, config={"configurable": {"scheduler": sched_skip}}
        )
        assert res_skip["should_pause"] is True and len(logs) == 1

        # 3. Missing fundamental_stage -> 3 retries with backoff=0 -> send_critical err + log_cycle_cost err
        async def _skip_no():
            return False, ""

        runtime.fail_notify = True
        store.fail_methods.add("log_cycle_cost")
        sched_nof = SimpleNamespace(
            settings={},
            should_skip_full_cycle=_skip_no,
            max_stage1_failures_before_alert=1,
        )
        res_nof = await fund_mod.fundamental_analysis_node(
            {"summary": {}, "retry_backoff_seconds": 0.0},
            config={"configurable": {"scheduler": sched_nof}},
        )
        assert res_nof["should_pause"] is True and res_nof["fundamental_retry_count"] == 1

        # 4. Permanent exception + permanent result dict + transient fail
        class _AuthErrStage:
            async def run(self, *a: Any, **k: Any) -> Dict[str, Any]:
                raise RuntimeError("AuthenticationError: bad key")

        rec_calls = [0]

        def _rec_fail() -> int:
            rec_calls[0] += 1
            return rec_calls[0]

        runtime.fail_notify = False
        store.fail_methods.discard("log_cycle_cost")
        sched_perm_exc = SimpleNamespace(
            settings={},
            should_skip_full_cycle=_skip_no,
            fundamental_stage=_AuthErrStage(),
            record_stage1_failure=_rec_fail,
            max_stage1_failures_before_alert=5,
        )
        res_pe = await fund_mod.fundamental_analysis_node(
            {"summary": {}, "retry_backoff_seconds": 0.0, "weekend_symbols_override": ["BTCUSD"]},
            config={"configurable": {"scheduler": sched_perm_exc}},
        )
        assert res_pe["fundamental_retry_count"] == 99

        class _AuthDictStage:
            async def run(self, *a: Any, **k: Any) -> Dict[str, Any]:
                return {"success": False, "error": "invalid_api_key"}

        sched_perm_exc.fundamental_stage = _AuthDictStage()
        res_pd = await fund_mod.fundamental_analysis_node(
            {"summary": {}}, config={"configurable": {"scheduler": sched_perm_exc}}
        )
        assert res_pd["fundamental_retry_count"] == 99

        class _TempFailStage:
            async def run(self, *a: Any, **k: Any) -> Dict[str, Any]:
                return {"success": False, "error": "rate_limit", "input_tokens": 5, "output_tokens": 2}

        sched_perm_exc.fundamental_stage = _TempFailStage()
        sched_perm_exc.max_stage1_failures_before_alert = 1
        res_tf = await fund_mod.fundamental_analysis_node(
            {"summary": {}, "retry_backoff_seconds": 0.0},
            config={"configurable": {"scheduler": sched_perm_exc}},
        )
        assert res_tf["summary"]["api_cost_usd"] == 0.42

        # 5. Success path covering ALL shift branches (263, 265, 286->306, 237->306) & SSVP brief branches
        class _OkStage:
            def __init__(self, brief_id: Any = None) -> None:
                self.brief_id = brief_id

            async def run(self, *a: Any, **k: Any) -> Dict[str, Any]:
                return {"success": True, "brief_id": self.brief_id}

        reset_calls = [0]

        def _reset_fn() -> None:
            reset_calls[0] += 1

        new_b = SimpleNamespace(
            id=55,
            confidence=None,
            risk_sentiment="",
            structured_json='{"macro_regime": "risk_on", "vix_level": 14.0, "confidence": 0.77, '
            '"currency_bias": {"USD": "bearish", "EUR": "bearish", "JPY": "bullish", "OIL": "bullish"}}',
        )
        prev_b = SimpleNamespace(
            id=54,
            structured_json='{"currency_bias": {"USD": "bullish", "EUR": "bullish", "JPY": "bearish", "OIL": "bearish"}}',
        )
        store.briefs = [new_b, prev_b]
        store.latest_brief = new_b
        store.open_positions = [
            SimpleNamespace(symbol="EURUSD", direction="buy", broker_ticket=1),  # BUY EUR reversed->bearish (263)
            SimpleNamespace(symbol="USDJPY", direction="buy", broker_ticket=2),  # BUY JPY reversed->bullish (265)
            SimpleNamespace(symbol="EURUSD", direction="sell", broker_ticket=3),  # SELL USD reversed->bearish
            SimpleNamespace(symbol="USDCHF", direction="buy", broker_ticket=4),  # unlisted
            SimpleNamespace(symbol="USDJPY", direction="hold", broker_ticket=5),  # non buy/sell
            SimpleNamespace(symbol="XTIUSD", direction="sell", broker_ticket=6),  # XTI OIL->bullish SELL base
        ]

        class _FakeSSVP:
            proceed = False
            cds = 0.85
            msg = "high cds"
            ctx_err = False

            def __init__(self, settings: Any) -> None:
                pass

            async def check_pre_stage2_sync(self, s: Any, cfg: Any):
                return self.proceed, self.cds, self.msg

            async def compute_per_symbol_contexts(self, s: Any, bd: Any, univ: Any) -> Dict[str, Any]:
                if self.ctx_err:
                    raise RuntimeError("ctx err")
                return {"EURUSD": "bullish"}

        monkeypatch.setattr(ssvp_mod, "SSVPCoordinator", _FakeSSVP)

        sched_ok = SimpleNamespace(
            settings={},
            asset_universe=["EURUSD"],
            should_skip_full_cycle=_skip_no,
            fundamental_stage=_OkStage(brief_id=None),
            reset_stage1_failures=_reset_fn,
        )
        res_ok1 = await fund_mod.fundamental_analysis_node(
            {"summary": {}, "ssvp_retry_count": 0},
            config={"configurable": {"scheduler": sched_ok}},
        )
        assert res_ok1["ssvp_blocked"] is True and res_ok1["brief_id"] == 55 and reset_calls[0] == 1

        # Reversals non-empty, affected_positions empty (286->306); brief_id=99 (321->323); no reset fn/attr (207->211); bad json ctx
        store.open_positions = [SimpleNamespace(symbol="AUDUSD", direction="buy", broker_ticket=8)]
        _FakeSSVP.proceed = True
        _FakeSSVP.ctx_err = True
        _FakeSSVP.msg = ""
        sched_ok2 = SimpleNamespace(settings={}, asset_universe=["EURUSD"], fundamental_stage=_OkStage(brief_id=99))
        await fund_mod.fundamental_analysis_node(
            {"summary": {}, "ssvp_retry_count": 2}, config={"configurable": {"scheduler": sched_ok2}}
        )

        # Identical biases -> reversals empty (237->306); brief.confidence present (337->339); brief.structured_json=None (326->345)
        same_b = SimpleNamespace(id=56, confidence=0.65, risk_sentiment="calm", structured_json=None)
        store.briefs = [
            SimpleNamespace(
                id=56, confidence=0.65, risk_sentiment="calm", structured_json='{"currency_bias": {"USD": "bullish"}}'
            ),
            SimpleNamespace(id=55, structured_json='{"currency_bias": {"USD": "bullish"}}'),
        ]
        store.latest_brief = same_b
        sched_ok3 = SimpleNamespace(
            settings={}, asset_universe=["EURUSD"], fundamental_stage=_OkStage(), _stage1_consecutive_failures=2
        )
        await fund_mod.fundamental_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_ok3}})
        assert sched_ok3._stage1_consecutive_failures == 0

        # Shift detection exception via list_open_positions + latest_brief=None (320->345) + valid brief with structured_json & confidence != None
        store.briefs = [new_b, prev_b]
        store.latest_brief = None
        store.fail_methods.add("list_open_positions")
        await fund_mod.fundamental_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_ok3}})

        store.briefs = []
        store.latest_brief = SimpleNamespace(
            id=57, confidence=0.7, risk_sentiment="normal", structured_json='{"currency_bias": {}}'
        )
        await fund_mod.fundamental_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_ok2}})

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# per_asset_node.py
# ---------------------------------------------------------------------------


def test_per_asset_node_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.subagent.adhoc_manager as ah_mgr_mod
    import monika.application.protocol.context_snapshot as cs_mod
    import monika.application.protocol.ssvp_coordinator as ssvp_mod
    import monika.core.primitives.clock as clk_mod

    store = _PipeStore()
    runtime = _PipeRuntime()
    _patch_ports(monkeypatch, store, runtime)

    async def _run() -> None:
        # 1. No scheduler
        assert (await pa_mod.per_asset_analysis_node({"summary": {}}, config={}))["asset_analyses"] == {}

        # 2. Outside active hours (overnight window start=22, end=6; now=10 UTC weekday) with no asian/crypto eligible
        monkeypatch.setattr(clk_mod, "now", lambda: datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc))
        store.open_pos_count = 0
        sched_skip = SimpleNamespace(
            settings={
                "trading": {
                    "auto_execute": True,
                    "auto_execute_active_hours_utc_start": 22,
                    "auto_execute_active_hours_utc_end": 6,
                }
            },
            asset_universe=["EURUSD"],
        )
        res_skip = await pa_mod.per_asset_analysis_node(
            {"summary": {}}, config={"configurable": {"scheduler": sched_skip}}
        )
        assert res_skip["summary"]["per_asset"]["skipped"] is True

        store.open_pos_count = 1
        store.open_positions = [SimpleNamespace(symbol="EURUSD")]
        await pa_mod.per_asset_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_skip}})

        # 3. Normal window outside & Asian session + open_count == 0 (101->104)
        monkeypatch.setattr(clk_mod, "now", lambda: datetime(2026, 6, 1, 2, 0, tzinfo=timezone.utc))
        store.open_pos_count = 0

        class _FakeTracker:
            async def check_and_suspend_poor_performers(self, session: Any, cfg: Any) -> None:
                return None

            async def get_suspended_symbols(self, session: Any) -> List[str]:
                return ["USDJPY"]

        class _SyncTracker:
            def check_and_suspend_poor_performers(self, session: Any, cfg: Any) -> None:
                return None

            def get_suspended_symbols(self, session: Any) -> Any:
                return "not_list"

        class _EmptyTracker:
            pass

        class _FakeStage2:
            def __init__(self, out: Any, is_async: bool = True) -> None:
                self.out = out
                self.is_async = is_async

            def run_all(self, **kwargs: Any) -> Any:
                if self.is_async:

                    async def _go():
                        return self.out

                    return _go()
                return self.out

        class _FakeSSVP2:
            err = False
            supp: List[str] = ["EURUSD"]

            def __init__(self, settings: Any) -> None:
                pass

            async def compute_post_stage2_sync(self, s: Any, pa: Dict[str, Any]):
                if self.err:
                    raise RuntimeError("ssvp2 err")
                return pa, self.supp

        class _FakeAdhocMgr:
            err = False

            def get_latest_verdict(self, sym: str) -> Any:
                if self.err:
                    raise RuntimeError("adhoc err")
                if sym == "HALT_SYM":
                    return SimpleNamespace(
                        anomaly_detected=True,
                        recommendation="halt",
                        findings="bad spread",
                        to_dict=lambda: {"rec": "halt"},
                    )
                if sym == "RED_SYM":
                    return SimpleNamespace(
                        anomaly_detected=True,
                        recommendation="reduce_risk",
                        findings="vol",
                        to_dict=lambda: {"rec": "red"},
                    )
                if sym == "OBS_SYM":
                    return SimpleNamespace(
                        anomaly_detected=True,
                        recommendation="monitor",
                        findings="watch",
                        to_dict=lambda: {"rec": "mon"},
                    )
                if sym == "OK_SYM":
                    return SimpleNamespace(
                        anomaly_detected=False, recommendation="none", findings="", to_dict=lambda: {"rec": "ok"}
                    )
                return None

        async def _split_warn(s: Any, cs: Any) -> Optional[str]:
            return "split mismatch"

        monkeypatch.setattr(ssvp_mod, "SSVPCoordinator", _FakeSSVP2)
        monkeypatch.setattr(ah_mgr_mod, "get_adhoc_manager", lambda settings=None: _FakeAdhocMgr())
        monkeypatch.setattr(cs_mod, "detect_context_version_split", _split_warn)

        pa_payload = {
            "HALT_SYM": {"decision": "buy", "analysis_id": 1, "skipped_by_cooldown": False},
            "RED_SYM": {"decision": "buy", "analysis_id": 2, "risk_multiplier": 1.0},
            "OBS_SYM": {"decision": "error", "error": "crash1"},
            "OK_SYM": {"decision": "wait", "candidate_for_debate": True, "analysis_id": 3},
            "ERR2": {"decision": "wait", "success": False, "error": "crash2"},
            "COOL": {"decision": "skip", "skipped_by_cooldown": True},
        }
        runtime.fail_notify = True
        store.fail_methods.add("upsert_system_config")
        sched_full = SimpleNamespace(
            settings={
                "trading": {
                    "auto_execute": True,
                    "auto_execute_active_hours_utc_start": 10,
                    "auto_execute_active_hours_utc_end": 22,
                    "paper_trading": {"streak_loss_policy": "enforce"},
                }
            },
            asset_universe=["USDJPY", "EURUSD", "HALT_SYM"],
            _paper_tracker=_FakeTracker(),
            _per_asset=_FakeStage2(pa_payload, is_async=True),
        )
        res_full = await pa_mod.per_asset_analysis_node(
            {"summary": {}, "ssvp_reconciliation_context": "ctx"},
            config={"configurable": {"scheduler": sched_full, "forced": True}},
        )
        assert res_full["asset_analyses"]["RED_SYM"]["risk_multiplier"] == 0.5

        # 4. Sync tracker non-list (63->66), non-auto warn_and_scale with empty suspended (133->142), non-dict stage2, SSVP+adhoc err (217-218), stage2 without run_all (151->178)
        runtime.fail_notify = False
        store.fail_methods.clear()
        _FakeSSVP2.err = True
        _FakeSSVP2.supp = []
        monkeypatch.setattr(
            ah_mgr_mod, "get_adhoc_manager", lambda settings=None: (_ for _ in ()).throw(RuntimeError("adhoc err"))
        )
        monkeypatch.setattr(
            cs_mod,
            "detect_context_version_split",
            lambda s, c: (_ for _ in ()).throw(RuntimeError("split err")),
        )
        sched_sync = SimpleNamespace(
            settings={
                "trading": {
                    "auto_execute": False,
                    "auto_execute_active_hours_utc_start": 0,
                    "auto_execute_active_hours_utc_end": 23,
                    "paper_trading": {"streak_loss_policy": "warn_and_scale"},
                }
            },
            asset_universe=["USDJPY", "EURUSD"],
            _paper_tracker=_SyncTracker(),
            _per_asset=_FakeStage2("not_a_dict", is_async=False),
        )
        await pa_mod.per_asset_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_sync}})

        # Tracker with suspended + warn_and_scale + stage2 without run_all (151->178)
        sched_sync._paper_tracker.get_suspended_symbols = lambda s: ["USDJPY"]
        sched_sync._per_asset = SimpleNamespace()
        await pa_mod.per_asset_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_sync}})

        # Empty tracker (54->58, 59->66) + non-zero open_pos_count outside hours Asian eligible
        store.open_pos_count = 1
        sched_empty_tr = SimpleNamespace(
            settings={
                "trading": {
                    "auto_execute": True,
                    "auto_execute_active_hours_utc_start": 10,
                    "auto_execute_active_hours_utc_end": 22,
                }
            },
            asset_universe=["BTCUSD"],
            _paper_tracker=_EmptyTracker(),
            _per_asset=_FakeStage2({"BTCUSD": {"decision": "buy", "analysis_id": 1}}, is_async=False),
        )
        await pa_mod.per_asset_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_empty_tr}})

        # 5. Weekend & warning send ok & split None & split warn with empty vs non-empty actionable
        monkeypatch.setattr(clk_mod, "now", lambda: datetime(2026, 5, 30, 14, 0, tzinfo=timezone.utc))
        _FakeSSVP2.err = False
        monkeypatch.setattr(ah_mgr_mod, "get_adhoc_manager", lambda settings=None: _FakeAdhocMgr())
        monkeypatch.setattr(cs_mod, "detect_context_version_split", lambda s, c: asyncio.sleep(0, result=None))
        sched_w = SimpleNamespace(
            settings={"trading": {"auto_execute": False, "paper_trading": {"streak_loss_policy": "strict"}}},
            asset_universe=["EURUSD"],
            _per_asset=_FakeStage2({"ERR1": {"decision": "error", "error": "timeout"}}, is_async=False),
        )
        assert (await pa_mod.per_asset_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_w}}))[
            "actionable_trades"
        ] == []

        sched_w._per_asset = _FakeStage2(
            {
                "BUY1": {"decision": "buy", "analysis_id": 10},
                "E1": {"decision": "error", "error": "boom1"},
                "E2": {"decision": "error", "error": "boom2"},
            },
            is_async=False,
        )
        monkeypatch.setattr(cs_mod, "detect_context_version_split", _split_warn)
        await pa_mod.per_asset_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_w}})
        sched_w._per_asset = _FakeStage2({"W1": {"decision": "wait"}}, is_async=False)
        await pa_mod.per_asset_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_w}})

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# plan_refinement_node.py
# ---------------------------------------------------------------------------


def test_plan_refinement_node_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.graph.nodes.risk.level_synthesizer as ls_mod

    assert pr_mod._is_reason_negotiable("calendar proximity block") is False
    assert pr_mod._is_reason_negotiable("tight sl geometry") is True
    assert pr_mod._is_reason_negotiable("unrecognized random text") is False

    store = _PipeStore()
    _patch_ports(monkeypatch, store)

    async def _ok_repair(**kwargs: Any):
        return 1.105, 1.095, 1.125

    async def _bad_repair(**kwargs: Any):
        return 0.0, 0.0, 0.0

    async def _err_repair(**kwargs: Any):
        raise RuntimeError("rep err")

    class _FakeSizer:
        risk_percent = 1.0

        def __init__(self, lots: float = 0.25, fail: bool = False) -> None:
            self.lots = lots
            self.fail = fail

        async def calculate_with_session(self, **kwargs: Any):
            if self.fail:
                raise RuntimeError("sizer boom")
            return SimpleNamespace(recommended_lots=self.lots)

    async def _run() -> None:
        r_lim = await pr_mod.plan_refinement_node(
            {"refinement_count": 2, "rejection_feedback": {"rejected_items": [{"symbol": "A"}]}}
        )
        assert r_lim["is_negotiable_rejection"] is False
        r_empty = await pr_mod.plan_refinement_node({"refinement_count": 0, "rejection_feedback": {}})
        assert r_empty["actionable_trades"] == []

        ana_db = SimpleNamespace(
            stop_loss=1.09, take_profit=1.12, risk_multiplier=1.0, was_debate_modified=False, execution_notes=""
        )
        store.analyses = {10: ana_db}
        monkeypatch.setattr(ls_mod, "resolve_and_repair_levels", _ok_repair)
        items = [
            {"symbol": "NONNEG", "trade": {"decision": "buy"}, "reasons": ["high-impact news"]},
            {
                "symbol": "DRIFT_BUY_BAD",
                "trade": {"decision": "buy", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.12},
                "reasons": ["entry drift"],
                "current_price": 1.08,
            },
            {
                "symbol": "DRIFT_SELL_BAD",
                "trade": {"decision": "sell", "entry_price": 1.10, "stop_loss": 1.11, "take_profit": 1.08},
                "reasons": ["entry drift"],
                "current_price": 1.12,
            },
            {
                "symbol": "NO_EQ",
                "trade": {"decision": "buy", "entry_price": 1.10, "stop_loss": 1.09, "take_profit": 1.12},
                "reasons": ["lot sizing"],
            },
            {
                "symbol": "NO_LIVE_PX",
                "trade": {
                    "decision": "buy",
                    "entry_price": 1.10,
                    "stop_loss": 1.09,
                    "take_profit": 1.12,
                    "account_equity": 10000.0,
                },
                "reasons": ["drift"],
                "current_price": 0,
            },
            {
                "symbol": "OK_ALL",
                "trade": {
                    "analysis_id": 10,
                    "decision": "buy",
                    "entry_price": 1.10,
                    "stop_loss": 1.09,
                    "take_profit": 1.12,
                    "account_equity": 10000.0,
                },
                "reasons": ["heat sl drift"],
                "current_price": 1.106,
            },
            {
                "symbol": "OK_MISS_DB",
                "trade": {
                    "analysis_id": 999,
                    "decision": "buy",
                    "entry_price": 1.10,
                    "stop_loss": 1.09,
                    "take_profit": 1.12,
                    "account_equity": 10000.0,
                },
                "reasons": ["sizing"],
            },
            {
                "symbol": "OK_NO_AID",
                "trade": {
                    "decision": "buy",
                    "entry_price": 1.10,
                    "stop_loss": 1.09,
                    "take_profit": 1.12,
                    "account_equity": 10000.0,
                },
                "reasons": ["sizing"],
            },
        ]
        res_ok = await pr_mod.plan_refinement_node(
            {"refinement_count": 0, "rejection_feedback": {"rejected_items": items}, "asset_analyses": {}},
            config={"configurable": {"position_sizer": _FakeSizer(lots=0.5)}},
        )
        assert [s for s, _ in res_ok["actionable_trades"]] == ["OK_ALL", "OK_MISS_DB", "OK_NO_AID"]

        monkeypatch.setattr(ls_mod, "resolve_and_repair_levels", _bad_repair)
        await pr_mod.plan_refinement_node(
            {
                "rejection_feedback": {
                    "rejected_items": [{"symbol": "A", "trade": {"decision": "buy"}, "reasons": ["sl"]}]
                }
            },
            config={"configurable": {"position_sizer": _FakeSizer(lots=0.5)}},
        )
        monkeypatch.setattr(ls_mod, "resolve_and_repair_levels", _err_repair)
        await pr_mod.plan_refinement_node(
            {
                "rejection_feedback": {
                    "rejected_items": [{"symbol": "A", "trade": {"decision": "buy"}, "reasons": ["cone"]}]
                }
            },
            config={"configurable": {"position_sizer": _FakeSizer(lots=0.5)}},
        )
        await pr_mod.plan_refinement_node(
            {
                "account_equity": 10000.0,
                "rejection_feedback": {
                    "rejected_items": [{"symbol": "B", "trade": {"decision": "buy"}, "reasons": ["lot"]}]
                },
            },
            config={"configurable": {"position_sizer": _FakeSizer(lots=0.0)}},
        )
        await pr_mod.plan_refinement_node(
            {
                "account_equity": 10000.0,
                "rejection_feedback": {
                    "rejected_items": [{"symbol": "B", "trade": {"decision": "buy"}, "reasons": ["lot"]}]
                },
            },
            config={"configurable": {"position_sizer": _FakeSizer(fail=True)}},
        )
        store.fail_methods.add("get_asset_analysis")
        await pr_mod.plan_refinement_node(
            {
                "account_equity": 10000.0,
                "rejection_feedback": {
                    "rejected_items": [
                        {"symbol": "B", "trade": {"decision": "buy", "analysis_id": 10}, "reasons": ["lot"]}
                    ]
                },
            },
            config={"configurable": {"position_sizer": _FakeSizer(lots=0.25)}},
        )

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# reflection_node.py
# ---------------------------------------------------------------------------


def test_reflection_node_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.protocol.context_coherence as cc_mod

    store = _PipeStore()
    _patch_ports(monkeypatch, store)

    async def _run() -> None:
        assert await refl_mod.reflection_node({"summary": {}, "actionable_trades": []}) == {"summary": {}}

        # 1. Mixed macro inconsistent + consistent, US30 unknown, dynamic 6-char CHFJPY buy (187),
        #    cross-pair contradictions, cap exceeded, inflation, VIX >= 38 (> 1 trade)
        store.latest_brief = SimpleNamespace(structured_json='{"currency_bias": {"EUR": "bullish", "USD": "bearish"}}')
        store.vix_close = 40.0
        monkeypatch.setattr(
            cc_mod,
            "compute_cross_pair_contradictions",
            lambda ad: [
                {"description": "usd strong", "recommended_filter": "USD_STRONG", "weak_usd_symbols": ["WEAK1"]},
                {"description": "usd weak", "recommended_filter": "USD_WEAK", "strong_usd_symbols": ["STRONG1"]},
                {"description": "other", "recommended_filter": "NONE"},
            ],
        )
        trades = [
            ("EURUSD", {"decision": "buy", "confidence": 0.9, "confluence_score": 11}),
            ("AUDUSD", {"decision": "buy", "confidence": 0.85, "confluence_score": 11}),
            ("GBPUSD", {"decision": "buy", "confidence": 0.8, "confluence_score": 11}),
            ("NZDUSD", {"decision": "buy", "confidence": 0.75, "confluence_score": 11}),
            ("EURGBP", {"decision": "sell", "confidence": 0.7}),
            ("US30", {"decision": "buy", "confidence": 0.6}),
            ("CHFJPY", {"decision": "buy", "confidence": 0.5}),
            ("HOLD1", {"decision": "wait", "confidence": 0.45}),
            ("WEAK1", {"decision": "buy", "confidence": 0.4}),
            ("STRONG1", {"decision": "sell", "confidence": 0.3}),
        ]
        raw_aa = {
            "EURUSD": {"decision": "buy"},
            "AUDUSD": {"decision": "buy"},
            "WAIT_SYM": {"decision": "wait"},
            "SCALAR": "scalar_val",
        }
        r1 = await refl_mod.reflection_node({"summary": {}, "actionable_trades": trades, "asset_analyses": raw_aa})
        assert len(r1["actionable_trades"]) == 1 and r1["asset_analyses"]["AUDUSD"]["reflection_filtered"] is True

        # Single trade under VIX >= 38 (256->270) + ALL macro consistent (124->134)
        r1b = await refl_mod.reflection_node(
            {"summary": {}, "actionable_trades": [("EURUSD", {"decision": "buy", "confidence": 0.9})]}
        )
        assert len(r1b["actionable_trades"]) == 1

        # 2. ALL macro inconsistent + VIX=28 (25 <= VIX < 38) with 3 uncapped trades (262->270, 265-267) + base > 2 cap
        store.vix_close = 28.0
        monkeypatch.setattr(
            cc_mod,
            "compute_cross_pair_contradictions",
            lambda ad: (_ for _ in ()).throw(RuntimeError("cc err")),
        )
        all_inc = [
            ("EURUSD", {"decision": "sell", "confidence": 0.9, "confluence_score": 5}),
            ("EURGBP", {"decision": "sell", "confidence": 0.8, "confluence_score": 5}),
            ("EURJPY", {"decision": "sell", "confidence": 0.7, "confluence_score": 5}),
            ("BTCUSD", {"decision": "sell", "confidence": 0.65, "confluence_score": 5}),
        ]
        r2 = await refl_mod.reflection_node(
            {"summary": {}, "actionable_trades": all_inc, "asset_analyses": ["not_a_dict"]}
        )
        assert r2["summary"]["reflection_all_macro_inconsistent"] is True and len(r2["actionable_trades"]) == 2

        # 3. DB brief=None (64->134) + VIX=None (< 3 trades -> 264->270) + brief raises
        store.latest_brief = None
        store.vix_close = None
        r3 = await refl_mod.reflection_node({"summary": {}, "actionable_trades": [("EURUSD", {"decision": "buy"})]})
        assert len(r3["actionable_trades"]) == 1

        store.latest_brief = SimpleNamespace(structured_json='{"currency_bias": {}}')
        store.fail_methods.add("get_latest_vix_close")
        await refl_mod.reflection_node({"summary": {}, "actionable_trades": [("EURUSD", {"decision": "buy"})]})

        store.fail_methods.add("get_latest_fundamental_brief")
        await refl_mod.reflection_node({"summary": {}, "actionable_trades": [("EURUSD", {"decision": "buy"})]})

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# debate_node.py facade
# ---------------------------------------------------------------------------


def test_debate_facade_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _PipeStore()
    runtime = _PipeRuntime()
    _patch_ports(monkeypatch, store, runtime)

    async def _run() -> None:
        async with debate_facade_mod.get_session():
            pass
        assert debate_facade_mod.get_client_for_task("debate_bull") is None
        assert await debate_facade_mod.debate_node({"actionable_trades": []}) == {}
        assert (
            await debate_facade_mod.debate_node(
                {"actionable_trades": [("A", {})]},
                config={
                    "configurable": {
                        "scheduler": SimpleNamespace(settings={"agent_architecture": {"enable_debate": False}})
                    }
                },
            )
            == {}
        )

        async def _bull(st: Any, cfg: Any = None):
            return {"debate_states": {"A": {"needs_rebuttal": False}}}

        async def _bear(st: Any, cfg: Any = None):
            return {"debate_states": st.get("debate_states", {})}

        async def _reb(st: Any, cfg: Any = None):
            return {"debate_states": {"A": {"rebutted": True}}}

        async def _judge(st: Any, cfg: Any = None):
            return {"investment_verdicts": {"A": {"final_decision": "buy"}}}

        async def _risk(st: Any, cfg: Any = None):
            return {"portfolio_decisions": {"A": {"approval": True}}, "actionable_trades": st["actionable_trades"]}

        monkeypatch.setattr(debate_facade_mod, "bull_advocate_node", _bull)
        monkeypatch.setattr(debate_facade_mod, "bear_dissent_node", _bear)
        monkeypatch.setattr(debate_facade_mod, "rebuttal_node", _reb)
        monkeypatch.setattr(debate_facade_mod, "debate_judge_node", _judge)
        monkeypatch.setattr(debate_facade_mod, "risk_evaluator_node", _risk)

        res_noreb = await debate_facade_mod.debate_node({"actionable_trades": [("A", {})]})
        assert res_noreb["portfolio_decisions"]["A"]["approval"] is True

        async def _bull_reb(st: Any, cfg: Any = None):
            return {"debate_states": {"A": {"needs_rebuttal": True}}}

        monkeypatch.setattr(debate_facade_mod, "bull_advocate_node", _bull_reb)
        res_reb = await debate_facade_mod.debate_node({"actionable_trades": [("A", {})]})
        assert res_reb["debate_states"]["A"]["rebutted"] is True

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# risk_gate_node.py
# ---------------------------------------------------------------------------


def test_risk_gate_node_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.validators.precommit_gate as pcg_mod
    import monika.application.graph.nodes.risk.portfolio_synthesis as ps_mod
    import monika.application.graph.nodes.risk.proposal_notifier as pn_mod
    import monika.application.graph.nodes.risk.quant_arbitration as qa_mod
    import monika.application.graph.nodes.risk.rejection_auditor as ra_mod
    import monika.domain.risk.portfolio_correlation_gate as pc_mod

    store = _PipeStore()
    _patch_ports(monkeypatch, store)

    async def _noop_audit(*a: Any, **k: Any) -> None:
        return None

    async def _noop_notify(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(rg_mod, "audit_trade_rejection", _noop_audit)
    monkeypatch.setattr(rg_mod, "send_proposal_notifications", _noop_notify)
    monkeypatch.setattr(ra_mod, "audit_trade_rejection", _noop_audit)
    monkeypatch.setattr(pn_mod, "send_proposal_notifications", _noop_notify)

    async def _ok_repair(**kwargs: Any):
        return 1.10, 1.09, 1.12

    monkeypatch.setattr(rg_mod, "resolve_and_repair_levels", _ok_repair)

    async def _run() -> None:
        r_ns = await rg_mod.risk_gate_node({"summary": {}, "actionable_trades": [("EURUSD", {})]})
        assert r_ns["actionable_trades"] == []

        monkeypatch.setattr(rg_mod, "run_quant_arbitration", lambda **k: (_ for _ in ()).throw(RuntimeError("qa err")))
        r_qa_err = await rg_mod.risk_gate_node(
            {"summary": {}, "actionable_trades": [("EURUSD", {"decision": "buy"})]},
            config={"configurable": {"scheduler": SimpleNamespace(settings={})}},
        )
        assert r_qa_err["actionable_trades"] == []

        async def _qa_pass(scheduler, actionable, asset_analyses, state):
            return list(actionable), []

        async def _corr_reject(session, act, **kwargs):
            return act[:1], [(act[1][0], act[1][1], "correlated")]

        monkeypatch.setattr(rg_mod, "run_quant_arbitration", _qa_pass)
        monkeypatch.setattr(qa_mod, "run_quant_arbitration", _qa_pass)
        monkeypatch.setattr(pc_mod, "filter_correlated_proposals", _corr_reject)
        monkeypatch.setattr(rg_mod, "apply_portfolio_synthesis_reduction", lambda a, s, st: _qa_pass(s, a, {}, st))
        monkeypatch.setattr(ps_mod, "apply_portfolio_synthesis_reduction", lambda a, s, st: _qa_pass(s, a, {}, st))

        class _MT5NaN:
            async def get_account_info(self) -> Dict[str, Any]:
                return {"is_cent_account": True, "normalized_equity": float("nan")}

        sched_live_fail = SimpleNamespace(
            settings={"trading": {"paper_trading": {"enabled": False}}},
            _mt5=_MT5NaN(),
        )
        r_live_fail = await rg_mod.risk_gate_node(
            {"summary": {}, "actionable_trades": [("EURUSD", {"decision": "buy"}), ("GBPUSD", {"decision": "buy"})]},
            config={"configurable": {"scheduler": sched_live_fail}},
        )
        assert r_live_fail["summary"]["execution"]["status"] == "rejected_unverified_live_equity"

        async def _corr_err(*a: Any, **k: Any):
            raise RuntimeError("corr err")

        monkeypatch.setattr(pc_mod, "filter_correlated_proposals", _corr_err)
        r_corr_err = await rg_mod.risk_gate_node(
            {"summary": {}, "actionable_trades": [("EURUSD", {"decision": "buy"})]},
            config={"configurable": {"scheduler": SimpleNamespace(settings={})}},
        )
        assert r_corr_err["actionable_trades"] == []

        async def _corr_pass(session, act, **kwargs):
            return act, []

        monkeypatch.setattr(pc_mod, "filter_correlated_proposals", _corr_pass)

        class _FakeSizer2:
            def __init__(self, fail: bool = False, lots: float = 0.35) -> None:
                self.fail = fail
                self.lots = lots

            async def calculate_with_session(self, **kwargs: Any):
                if self.fail:
                    raise RuntimeError("sz err")
                return SimpleNamespace(recommended_lots=self.lots)

        class _FakeRG:
            async def evaluate_proposal(self, session: Any, prop: Any, **kwargs: Any):
                if prop.symbol == "PROP_ERR":
                    raise RuntimeError("rg prop err")
                if prop.symbol in ("REJ_SYM", "LEG_BAD"):
                    return SimpleNamespace(approved=False, rejection_reasons=["sl too tight"], checks_failed=[])
                return SimpleNamespace(approved=True, proposed_lots=prop.lot_size)

        class _FakePreCommit:
            fail_init = False

            def __init__(self, settings: Any) -> None:
                if self.fail_init:
                    raise RuntimeError("pcg err")

            async def verify_precommit(self, session: Any, r: Dict[str, Any], sym: str):
                if sym == "PC_FAIL":
                    return False, ["lot too high"]
                return True, []

        monkeypatch.setattr(pcg_mod, "TradePreCommitGate", _FakePreCommit)

        class _MT5Err2:
            async def get_account_info(self) -> Dict[str, Any]:
                raise RuntimeError("acc err")

        class _MT5NonDict:
            async def get_account_info(self) -> Any:
                return ["bad"]

        class _MT5NullEq:
            async def get_account_info(self) -> Dict[str, Any]:
                return {"equity": None}

        class _MT5ValidEq:
            async def get_account_info(self) -> Dict[str, Any]:
                return {"equity": 5000.0}

        store.analyses = {
            1: SimpleNamespace(decision="buy", rationale="rationale", confluence_score=8, provenance_verified=False)
        }
        trades_rg = [
            ("METALS", {"analysis_id": 1, "decision": "buy", "source_strategy_id": "asia_brk_metals"}),
            ("WAIT_DEC", {"decision": "wait", "entry_price": "1.10"}),
            ("WAIT_SAME_PX", {"decision": "wait", "entry_price": 0.0}),
            ("REJ_SYM", {"decision": "buy", "lot_size": 0.1}),
            ("PROP_ERR", {"decision": "buy", "lot_size": 0.1}),
            ("LEG_BAD", {"decision": "buy", "lot_size": 0.1, "pair_group_id": "PG1"}),
            ("LEG_SIB", {"decision": "buy", "lot_size": 0.1, "pair_group_id": "PG1"}),
            ("LEG_ONE", {"decision": "buy", "lot_size": 0.1, "pair_group_id": "PG2"}),
            ("PC_FAIL", {"decision": "buy", "lot_size": 0.1, "pair_group_id": "PG3"}),
            ("PC_SIB", {"decision": "buy", "lot_size": 0.1, "pair_group_id": "PG3"}),
            ("PC_ONE", {"decision": "buy", "lot_size": 0.1, "pair_group_id": "PG4"}),
        ]
        sched_rg = SimpleNamespace(
            settings={"trading": {"auto_execute": False, "paper_trading": {"enabled": True}}},
            _mt5=_MT5Err2(),
            _risk_gate=_FakeRG(),
            _position_sizer=_FakeSizer2(fail=False),
        )
        res_rg = await rg_mod.risk_gate_node(
            {"summary": {}, "actionable_trades": trades_rg, "asset_analyses": {}},
            config={"configurable": {"scheduler": sched_rg}},
        )
        assert [s for s, _ in res_rg["approved_trades"]] == ["METALS", "WAIT_DEC", "WAIT_SAME_PX"]

        # Cover MT5 non-dict, null equity, valid live equity, and fail-closed zero-lot rejection (no 0.01 fallback)
        for mt5_c in (_MT5NonDict(), _MT5NullEq(), _MT5ValidEq()):
            sched_rg._mt5 = mt5_c
            sched_rg._position_sizer = _FakeSizer2(fail=False, lots=0.0)
            res_zero = await rg_mod.risk_gate_node(
                {"summary": {}, "actionable_trades": [("OK", {"decision": "buy", "lot_size": 0.0})]},
                config={"configurable": {"scheduler": sched_rg}},
            )
            assert res_zero["approved_trades"] == []

        sched_noset = SimpleNamespace(_risk_gate=_FakeRG(), _position_sizer=_FakeSizer2(lots=0.1))
        await rg_mod.risk_gate_node(
            {"summary": {}, "actionable_trades": [("OK", {"decision": "buy", "lot_size": 0.1})]},
            config={"configurable": {"scheduler": sched_noset}},
        )

        # Fail-closed sizer exception rejects candidate prior to Step 5 (also covers unparseable lot_size & macro council branch)
        sched_rg._position_sizer = _FakeSizer2(fail=True)
        sched_rg.settings["trading"]["auto_execute"] = True
        assert (
            await rg_mod.risk_gate_node(
                {
                    "summary": {},
                    "actionable_trades": [
                        ("OK", {"decision": "buy", "lot_size": "bad"}),
                        ("EURUSD", {"decision": "buy", "lot_size": 0.0, "source_strategy_id": "macro_regime_council"}),
                    ],
                },
                config={"configurable": {"scheduler": sched_rg}},
            )
        )["approved_trades"] == []

        # Decoupled PreCommit exception test with valid lot_size so Step 5 init exception branch stays covered
        _FakePreCommit.fail_init = True
        assert (
            await rg_mod.risk_gate_node(
                {"summary": {}, "actionable_trades": [("OK", {"decision": "buy", "lot_size": 0.1})]},
                config={"configurable": {"scheduler": sched_rg}},
            )
        )["approved_trades"] == []

        _FakePreCommit.fail_init = False
        monkeypatch.setattr(
            bootstrap_mod, "resolve_shared_risk_gate", lambda **k: (_ for _ in ()).throw(RuntimeError("rg init"))
        )
        sched_outer_err = SimpleNamespace(
            settings={"trading": {"auto_execute": True, "paper_trading": {"enabled": True}}}
        )
        res_step4_err = await rg_mod.risk_gate_node(
            {"summary": {}, "actionable_trades": [("EURUSD", {"decision": "buy"})]},
            config={"configurable": {"scheduler": sched_outer_err}},
        )
        assert res_step4_err["summary"]["execution"]["status"] == "no_actionable_decisions"

        res_auto = await rg_mod.risk_gate_node(
            {"summary": {}, "actionable_trades": [("OK", {"decision": "buy", "lot_size": 0.1})]},
            config={"configurable": {"scheduler": sched_rg}},
        )
        assert res_auto["summary"]["execution"]["status"] == "auto_execute_pending"

        res_replan = await rg_mod.risk_gate_node(
            {"summary": {}, "actionable_trades": [("REJ_SYM", {"decision": "buy", "lot_size": 0.1})]},
            config={"configurable": {"scheduler": sched_rg}},
        )
        assert res_replan["is_negotiable_rejection"] is True

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# execution_node.py
# ---------------------------------------------------------------------------


def test_execution_node_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.unified_threshold_calculator as thr_mod
    import monika.application.analysis.memory.decision_log as dl_mod
    import monika.application.calibration.confidence_calibrator as cal_mod
    import monika.application.graph.nodes.risk.proposal_notifier as pn_mod
    import monika.core.primitives.clock as clk_mod
    import monika.domain.risk.execution_simulator as sim_mod

    store = _PipeStore()
    runtime = _PipeRuntime()
    _patch_ports(monkeypatch, store, runtime)

    async def _noop_whatif(*a: Any, **k: Any) -> None:
        return None

    async def _noop_prop_notify(*a: Any, **k: Any) -> None:
        if runtime.fail_notify:
            raise RuntimeError("prop err")

    async def _noop_exec_notify(*a: Any, **k: Any) -> None:
        if runtime.fail_notify:
            raise RuntimeError("exec notify err")

    monkeypatch.setattr(dl_mod.DecisionLogger, "log_paper_whatif", staticmethod(_noop_whatif))
    monkeypatch.setattr(pn_mod, "send_proposal_notifications", _noop_prop_notify)
    monkeypatch.setattr(pn_mod, "send_execution_notification", _noop_exec_notify)

    async def _run() -> None:
        r_miss_rg = await exec_mod.execution_node({"summary": {}})
        assert r_miss_rg["summary"]["execution"]["status"] == "blocked_missing_risk_gate"
        r_nosched = await exec_mod.execution_node({"summary": {}, "approved_trades": []})
        assert r_nosched["summary"] == {}

        store.fail_methods.add("log_cycle_cost")
        sched_idle = SimpleNamespace(settings={"trading": {"auto_execute": False}}, _mt5=None)
        await exec_mod.execution_node(
            {
                "approved_trades": [],
                "summary": {
                    "per_asset": {"A": {"input_tokens": 1, "output_tokens": 2}, "BAD": "x"},
                    "debate": {"input_tokens": 3, "output_tokens": 4},
                    "reflection": {"sub": {"input_tokens": 5, "output_tokens": 6}, "scalar": "y"},
                },
            },
            config={"configurable": {"scheduler": sched_idle}},
        )
        store.fail_methods.clear()

        monkeypatch.setattr(clk_mod, "now", lambda: datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc))

        class _ZeroMT5:
            async def get_account_info(self) -> Dict[str, Any]:
                return {"equity": 0.0}

        class _ErrMT5:
            async def get_account_info(self) -> Dict[str, Any]:
                raise RuntimeError("eq fail")

        runtime.fail_notify = True
        sched_outside = SimpleNamespace(
            settings={
                "trading": {
                    "auto_execute": True,
                    "auto_execute_active_hours_utc_start": 22,
                    "auto_execute_active_hours_utc_end": 6,
                }
            },
            _mt5=_ZeroMT5(),
        )
        res_all_bypass = await exec_mod.execution_node(
            {"approved_trades": [("EURGBP", {"analysis_id": 1})], "summary": {}},
            config={"configurable": {"scheduler": sched_outside}},
        )
        assert res_all_bypass["summary"]["execution"]["status"] == "skipped_outside_active_hours"

        store.fail_methods.add("get_system_config_value")
        sched_outside.settings["trading"]["auto_execute_active_hours_utc_start"] = 6
        sched_outside.settings["trading"]["auto_execute_active_hours_utc_end"] = 22
        res_zero_eq = await exec_mod.execution_node(
            {"approved_trades": [("EURUSD", {"analysis_id": 1})], "summary": {}},
            config={"configurable": {"scheduler": sched_outside}},
        )
        assert res_zero_eq["summary"]["execution"]["status"] == "blocked_no_equity_data"

        sched_outside._mt5 = _ErrMT5()
        res_err_eq = await exec_mod.execution_node(
            {"approved_trades": [("EURUSD", {"analysis_id": 1})], "summary": {}},
            config={"configurable": {"scheduler": sched_outside}},
        )
        assert res_err_eq["summary"]["execution"]["status"] == "blocked_equity_error"

        store.fail_methods.clear()
        store.cfg["auto_execute_min_confidence_override"] = "0.70"
        monkeypatch.setattr(
            exec_mod.StrategyRegistry, "get_tier", staticmethod(lambda sid, symbol="": StrategyTier.VALIDATED)
        )
        monkeypatch.setattr(exec_mod, "is_equity_cfd_symbol", lambda s: s == "AAPL")
        monkeypatch.setattr(exec_mod, "is_equity_market_closed", lambda dt: False)

        async def _fake_cal(session: Any, conf: float, regime: Any = None) -> float:
            return float(conf or 0.0)

        async def _fake_thr(session: Any, sym: str, settings: Any, source_strategy_id: Any = None):
            if sym == "THR_ERR":
                raise RuntimeError("thr err")
            return 7, {}

        monkeypatch.setattr(cal_mod, "get_calibrated_confidence", _fake_cal)
        monkeypatch.setattr(thr_mod, "compute_unified_confluence_threshold", _fake_thr)

        class _FakeSim:
            def __init__(self, settings: Any, mt5_client: Any = None) -> None:
                pass

            async def simulate_execution(self, **kwargs: Any):
                if kwargs["symbol"] == "SIM_FAIL":
                    return SimpleNamespace(resilient=False, rejection_reason="high slip")
                if kwargs["symbol"] == "SIM_ERR":
                    raise RuntimeError("sim boom")
                return SimpleNamespace(resilient=True, rejection_reason="")

        monkeypatch.setattr(sim_mod, "ExecutionSimulator", _FakeSim)

        class _OkMT5:
            async def get_account_info(self) -> Dict[str, Any]:
                return {"equity": 10000.0}

        class _FakeExecSvc:
            async def execute_analysis(self, session: Any, ana: Any, equity: Any):
                if ana.symbol == "EXEC_REJ":
                    return SimpleNamespace(executed=False, risk_approved=False, summary=lambda: "rej")
                if ana.symbol == "EXEC_FAIL":
                    return SimpleNamespace(executed=False, risk_approved=True, summary=lambda: "fld")
                if ana.symbol == "EXEC_NOATTR":
                    return "raw_str"
                if ana.symbol == "EXEC_ERR":
                    raise RuntimeError("svc crash")
                return SimpleNamespace(executed=True, risk_approved=True, summary=lambda: "ok")

        monkeypatch.setattr(bootstrap_mod, "resolve_shared_execution_service", lambda **k: _FakeExecSvc())

        now_utc = datetime(2026, 6, 1, 2, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(clk_mod, "now", lambda: now_utc)
        store.cfg["adversarial_outcome_11"] = '{"hard_block": true}'
        store.cfg["adversarial_outcome_12"] = '{"recommend_block": true, "quality": "low"}'
        store.cfg["adversarial_outcome_13"] = "{bad_json"

        def _mk_ana(aid: int, sym: str, **kw: Any) -> Any:
            base = dict(
                id=aid,
                symbol=sym,
                execution_status="pending",
                execution_notes="",
                generated_at=now_utc,
                confluence_score=8,
                decision_source="llm_debate",
                source_strategy_id=None,
                priced_in_score=2,
                entry_price=1.10,
                price_at_analysis=1.10,
                stop_loss=1.09,
                take_profit=1.12,
                decision="buy",
                lot_size=0.1,
                context_snapshot_id=1,
                ssvp_cds_score_at_analysis=0.1,
            )
            base.update(kw)
            return SimpleNamespace(**base)

        store.analyses = {
            10: _mk_ana(10, "BTCUSD", source_strategy_id="connors_rsi2_equity"),
            11: _mk_ana(11, "USDJPY"),
            12: _mk_ana(12, "XAUUSD"),
            13: _mk_ana(13, "AAPL", execution_status="rejected"),
            14: _mk_ana(14, "THR_ERR", generated_at=(now_utc - timedelta(minutes=30)).replace(tzinfo=None)),
            15: _mk_ana(15, "THR_ERR", confluence_score=None),
            16: _mk_ana(16, "AUDUSD", confluence_score=5),
            17: _mk_ana(17, "NZDUSD", priced_in_score=9),
            18: _mk_ana(18, "SIM_FAIL"),
            19: _mk_ana(19, "SIM_ERR"),
            20: _mk_ana(20, "EXEC_REJ", entry_price=None, price_at_analysis=None),
            21: _mk_ana(21, "EXEC_FAIL", decision_source="quant_a"),
            22: _mk_ana(22, "EXEC_NOATTR"),
            23: _mk_ana(23, "EXEC_ERR"),
        }

        async def _paper_stats(session: Any, sym: str) -> Dict[str, Any]:
            if sym in ("WR_BLK", "BTCUSD"):
                return {"blocked": True, "win_rate": 20.0}
            return {"blocked": False}

        sched_exec = SimpleNamespace(
            settings={
                "trading": {
                    "auto_execute": True,
                    "auto_execute_active_hours_utc_start": 10,
                    "auto_execute_active_hours_utc_end": 22,
                },
                "execution": {"max_analysis_age_for_execute_minutes": 20},
                "adversarial_check": {"enabled": True, "alert_on_extreme_only": True},
            },
            _mt5=_OkMT5(),
            _get_symbol_paper_stats=_paper_stats,
        )
        res_out_mix = await exec_mod.execution_node(
            {
                "approved_trades": [
                    ("BYPASSED", {"analysis_id": 1}),
                    ("NO_ID", {"confidence": 0.9}),
                    ("LOW_CONF", {"analysis_id": 1, "confidence": 0.2}),
                    ("WR_BLK", {"analysis_id": 1, "confidence": 0.9}),
                    ("NOT_FOUND", {"analysis_id": 999, "confidence": 0.9}),
                    ("USDJPY", {"analysis_id": 11, "confidence": 0.9}),
                    ("XAUUSD", {"analysis_id": 12, "confidence": 0.9}),
                    ("AAPL", {"analysis_id": 13, "confidence": 0.9}),
                    (
                        "BTCUSD",
                        {
                            "analysis_id": 10,
                            "confidence": 0.9,
                            "source_strategy_id": "connors_rsi2_equity",
                            "trailing_override": {"t": 1},
                        },
                    ),
                ],
                "summary": {},
            },
            config={"configurable": {"scheduler": sched_exec}},
        )
        assert res_out_mix["summary"]["execution"]["USDJPY"] == "hard_blocked_adversarial_cached"

        sched_exec.settings["trading"]["auto_execute_active_hours_utc_start"] = 0
        sched_exec.settings["trading"]["auto_execute_active_hours_utc_end"] = 23
        store.fail_methods.add("rollback_tx")
        res_act = await exec_mod.execution_node(
            {
                "approved_trades": [
                    ("NO_ID", {"confidence": 0.9}),
                    ("LOW_CONF", {"analysis_id": 1, "confidence": 0.2}),
                    ("WR_BLK", {"analysis_id": 1, "confidence": 0.9}),
                    ("NOT_FOUND", {"analysis_id": 999, "confidence": 0.9}),
                    ("THR_ERR", {"analysis_id": 14, "confidence": 0.9}),
                    ("THR_ERR", {"analysis_id": 15, "confidence": 0.9}),
                    ("AUDUSD", {"analysis_id": 16, "confidence": 0.9}),
                    ("NZDUSD", {"analysis_id": 17, "confidence": 0.9}),
                    ("SIM_FAIL", {"analysis_id": 18, "confidence": 0.9}),
                    ("SIM_ERR", {"analysis_id": 19, "confidence": 0.9}),
                    ("EXEC_REJ", {"analysis_id": 20, "confidence": 0.9}),
                    ("EXEC_FAIL", {"analysis_id": 21, "confidence": 0.9}),
                    ("EXEC_NOATTR", {"analysis_id": 22, "confidence": 0.9}),
                    ("EXEC_ERR", {"analysis_id": 23, "confidence": 0.9}),
                ],
                "summary": {},
            },
            config={"configurable": {"scheduler": sched_exec}},
        )
        assert res_act["summary"]["execution"]["AUDUSD"] == "skipped_low_confluence_5"
        assert res_act["summary"]["execution"]["EXEC_FAIL"] == "fld"

        store.fail_methods.discard("rollback_tx")
        store.cfg["adversarial_outcome_12"] = '{"recommend_block": true, "quality": "high"}'
        sched_exec.settings["adversarial_check"]["enabled"] = False
        store.analyses[12].execution_status = "pending"
        await exec_mod.execution_node(
            {
                "approved_trades": [
                    ("EXEC_ERR", {"analysis_id": 23, "confidence": 0.9}),
                    ("XAUUSD", {"analysis_id": 12, "confidence": 0.9}),
                ],
                "summary": {},
            },
            config={"configurable": {"scheduler": sched_exec}},
        )
        sched_exec.settings["adversarial_check"]["enabled"] = True
        await exec_mod.execution_node(
            {"approved_trades": [("XAUUSD", {"analysis_id": 12, "confidence": 0.9})], "summary": {}},
            config={"configurable": {"scheduler": sched_exec}},
        )

    asyncio.run(_run())


def test_pipeline_remaining_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import MappingProxyType
    import monika.application.analysis.calculators.economic_surprise as es_mod
    import monika.application.analysis.memory.decision_log as dl_mod
    import monika.application.analysis.prefetch.macro_preprocessor as mp_mod
    import monika.application.analysis.prefetch.news_digest as nd_mod
    import monika.application.analytics.analysis_tracker as at_mod
    import monika.application.analytics.performance_reviewer as pr_rev_mod
    import monika.application.calibration.confidence_calibrator as cal_mod
    import monika.application.graph.nodes.risk.proposal_notifier as pn_mod
    import monika.application.protocol.context_coherence as cc_mod
    import monika.application.protocol.ssvp_coordinator as ssvp_mod
    import monika.application.services.market_structure_service as ms_mod
    import monika.application.services.technical_indicator_service as ti_mod
    import monika.application.validation.data_validator as dv_mod
    import monika.core.primitives.clock as clk_mod
    import monika.domain.risk.execution_simulator as sim_mod

    store = _PipeStore()
    runtime = _PipeRuntime()
    _patch_ports(monkeypatch, store, runtime)
    fixed_now = datetime(2026, 6, 1, 2, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clk_mod, "now", lambda: fixed_now)

    async def _run() -> None:
        # 1. data_node: tz-aware last_calendar_fetch_at (86->88) & full recovery reval_errors=[] (446)
        store.cfg["last_calendar_fetch_at"] = (fixed_now - timedelta(hours=1)).isoformat()
        monkeypatch.setattr(es_mod, "compute_surprise_scores", lambda s: asyncio.sleep(0, result=0))
        monkeypatch.setattr(
            nd_mod,
            "NewsDigestProcessor",
            type(
                "_NP",
                (),
                {
                    "__init__": lambda self, cfg: None,
                    "classify_unscored_news": lambda self, s, hours_back=8: asyncio.sleep(0, result=0),
                    "create_news_digest": lambda self, s, hours_back=12: asyncio.sleep(0, result=None),
                },
            ),
        )
        monkeypatch.setattr(
            nd_mod, "get_classification_health_report", lambda s: asyncio.sleep(0, result={"anomaly_alert": False})
        )
        monkeypatch.setattr(
            ti_mod,
            "TechnicalIndicatorService",
            type(
                "_TI",
                (),
                {
                    "__init__": lambda self, s, c: None,
                    "compute_all_symbols": lambda self, syms, tfs: asyncio.sleep(0, result={}),
                    "compute_and_save": lambda self, sym, tf: asyncio.sleep(0),
                },
            ),
        )
        monkeypatch.setattr(
            ms_mod,
            "MarketStructureService",
            type(
                "_MS",
                (),
                {
                    "__init__": lambda self, s, c: None,
                    "analyze_all": lambda self, syms, tfs: asyncio.sleep(0, result={}),
                },
            ),
        )
        monkeypatch.setattr(
            mp_mod,
            "MacroPreprocessor",
            type(
                "_MP",
                (),
                {"__init__": lambda self, settings=None: None, "run_all_and_save": lambda *a: asyncio.sleep(0)},
            ),
        )
        monkeypatch.setattr(
            pr_rev_mod, "should_regenerate_fundamental_notes", lambda s: asyncio.sleep(0, result=(False, "ok"))
        )
        monkeypatch.setattr(
            at_mod,
            "detect_score_inflation",
            lambda s, days_back=14: asyncio.sleep(0, result={"insufficient_data": True}),
        )
        monkeypatch.setattr(at_mod, "compute_and_persist_factor_point_overrides", lambda s: asyncio.sleep(0))

        vq = [{"errors": ["EURUSD/H1 OHLCV stale"], "warnings": []}, {"errors": [], "warnings": []}]
        monkeypatch.setattr(
            dv_mod,
            "validate_data_freshness",
            lambda *a, **k: asyncio.sleep(0, result=vq.pop(0) if vq else {"errors": [], "warnings": []}),
        )

        class _RecMT5:
            def __init__(self) -> None:
                self.n = 0

            async def fetch_and_save_all(
                self, s: Any, symbols: Any, timeframes: Any, count: int = 100
            ) -> Dict[str, int]:
                self.n += 1
                return {f"{sym}/{tf}": (0 if self.n == 1 else 5) for sym in symbols for tf in timeframes}

        sched_dn = SimpleNamespace(
            settings={"data_quality": {}}, asset_universe=["EURUSD"], mt5_timeframes=["H1"], _mt5=_RecMT5()
        )
        res_dn = await data_mod.fetch_data_node({"summary": {}}, config={"configurable": {"scheduler": sched_dn}})
        assert res_dn["should_pause"] is False

        # 2. fundamental_node: prev_brief=None (219->305), BUY quote->bullish (264), latest_brief=None (319->344), structured_json=None (325->344)
        class _FS:
            def __init__(self, settings: Any = None) -> None:
                self.settings = settings

            async def check_pre_stage2_sync(self, s: Any, c: Any):
                return True, 0.1, ""

            async def compute_per_symbol_contexts(self, s: Any, b: Any, u: Any):
                return {}

        monkeypatch.setattr(ssvp_mod, "SSVPCoordinator", _FS)
        sched_fn = SimpleNamespace(
            settings={},
            asset_universe=["GBPUSD"],
            fundamental_stage=SimpleNamespace(
                run=lambda *a, **k: asyncio.sleep(0, result={"success": True, "brief_id": None})
            ),
        )
        store.briefs = [
            SimpleNamespace(id=1, confidence=None, risk_sentiment="", structured_json='{"a":1}'),
            None,
        ]
        store.latest_brief = None
        await fund_mod.fundamental_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_fn}})

        store.briefs = [
            SimpleNamespace(
                id=2, confidence=0.5, risk_sentiment="calm", structured_json='{"currency_bias": {"USD": "bullish"}}'
            ),
            SimpleNamespace(
                id=1, confidence=0.5, risk_sentiment="calm", structured_json='{"currency_bias": {"USD": "bearish"}}'
            ),
        ]
        store.open_positions = [SimpleNamespace(symbol="GBPUSD", direction="buy", broker_ticket=99)]
        await fund_mod.fundamental_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_fn}})

        # Cover brief=None (319->344) and brief.structured_json=None (325->344) cleanly with store.briefs=[]
        store.briefs = []
        store.latest_brief = None
        await fund_mod.fundamental_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_fn}})
        store.latest_brief = SimpleNamespace(id=3, confidence=0.5, risk_sentiment="calm", structured_json=None)
        await fund_mod.fundamental_analysis_node({"summary": {}}, config={"configurable": {"scheduler": sched_fn}})

        # 3. reflection_node: wait direction (99) & vix < 25 (262->270)
        monkeypatch.setattr(cc_mod, "compute_cross_pair_contradictions", lambda d: [])
        store.latest_brief = SimpleNamespace(structured_json='{"currency_bias": {"EUR": "bullish"}}')
        store.vix_close = 15.0
        r_ref = await refl_mod.reflection_node({"summary": {}, "actionable_trades": [("EURJPY", {"decision": "wait"})]})
        assert len(r_ref["actionable_trades"]) == 1

        # 4. execution_node: 147->173, 179->187, 301->311, 327->350, 502->509 (MappingProxyType), 545->550 (None after rollback)
        monkeypatch.setattr(dl_mod.DecisionLogger, "log_paper_whatif", staticmethod(lambda *a, **k: asyncio.sleep(0)))
        monkeypatch.setattr(pn_mod, "send_execution_notification", lambda *a, **k: asyncio.sleep(0))
        monkeypatch.setattr(cal_mod, "get_calibrated_confidence", lambda *a, **k: asyncio.sleep(0, result=0.9))
        monkeypatch.setattr(
            sim_mod,
            "ExecutionSimulator",
            type(
                "_S",
                (),
                {
                    "__init__": lambda self, s, mt5_client=None: None,
                    "simulate_execution": lambda *a, **k: asyncio.sleep(0, result=SimpleNamespace(resilient=True)),
                },
            ),
        )

        store.cfg["adversarial_outcome_10"] = '{"recommend_block": false}'
        ana10 = SimpleNamespace(
            id=10,
            symbol="BTCUSD",
            execution_status="pending",
            generated_at=None,
            confluence_score=8,
            decision_source="quant_x",
            priced_in_score=1,
            entry_price=50000.0,
            price_at_analysis=50000.0,
            stop_loss=49000.0,
            take_profit=52000.0,
            decision="buy",
        )
        ana23 = SimpleNamespace(
            id=23,
            symbol="EXEC_ERR",
            execution_status="pending",
            generated_at=None,
            confluence_score=8,
            decision_source="quant_x",
            priced_in_score=1,
            entry_price=1.10,
            price_at_analysis=1.10,
            stop_loss=1.09,
            take_profit=1.12,
            decision="buy",
        )
        find_calls = {"23": 0}
        orig_find = store.find_asset_analysis_by_id

        async def _find_miss_on_retry(aid: int, *, tx: Any = None) -> Any:
            if int(aid) == 23:
                find_calls["23"] += 1
                return ana23 if find_calls["23"] == 1 else None
            return await orig_find(aid, tx=tx)

        store.analyses = {10: ana10, 23: ana23}
        store.find_asset_analysis_by_id = _find_miss_on_retry

        class _Svc:
            async def execute_analysis(self, s: Any, a: Any, eq: Any):
                if a.symbol == "EXEC_ERR":
                    raise RuntimeError("boom")
                return SimpleNamespace(executed=True, risk_approved=True, summary=lambda: "ok")

        sched_ex = SimpleNamespace(
            settings={
                "trading": {
                    "auto_execute": True,
                    "auto_execute_active_hours_utc_start": 10,
                    "auto_execute_active_hours_utc_end": 22,
                },
                "adversarial_check": {"enabled": True, "alert_on_extreme_only": True},
            },
            _mt5=SimpleNamespace(get_account_info=lambda: asyncio.sleep(0, result={"equity": 10000.0})),
            _execution_service=_Svc(),
            _get_symbol_paper_stats=lambda s, sym: asyncio.sleep(0, result={"blocked": False}),
        )
        res_ex = await exec_mod.execution_node(
            {
                "approved_trades": [
                    ("BTCUSD", MappingProxyType({"analysis_id": 10, "confidence": 0.9})),
                    ("BTCUSD", {"analysis_id": 23, "confidence": 0.9}),
                ],
                "summary": {},
            },
            config={"configurable": {"scheduler": sched_ex}},
        )
        assert "BTCUSD" in res_ex["summary"]["execution"]

    asyncio.run(_run())
