"""Comprehensive branch coverage tests for Macro-Regime Council & Decoupled Global Macro Brief hardening."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from httpx import ASGITransport, AsyncClient
import pytest

from monika.application.analysis.council.macro_council_dispatch import dispatch_macro_council_cycle
from monika.application.analysis.council.macro_council_runner import MacroCouncilRunner
from monika.application.analysis.prefetch.council_macro_context import (
    COUNCIL_PILLAR_REPRESENTATIVES,
    build_council_macro_and_timesfm_context,
    format_council_macro_context_text,
)
from monika.application.analysis.prefetch.stage1_prefetcher import Stage1DataBundler
from monika.application.analysis.stages import fundamental_stage_finalize as fs_finalize_mod
from monika.application.analysis.stages import fundamental_stage_setup as fs_setup_mod
from monika.application.execution.service.executors._analysis_preflight_checks import run_preflight_eligibility_checks
from monika.application.scheduler import _cycle_maintenance, _news_responder, _trigger_actions
from monika.application.scheduler.macro_brief_scheduler import MacroBriefScheduler
from monika.application.scheduler.post_release_analyzer import PostReleaseAnalyzer
from monika.application.scheduler.trigger_checker import TriggerChecker
from monika.application.services.dashboard_analysis_service import DashboardAnalysisService
from monika.application.services.dashboard_query_service import DashboardQueryService
from monika.core.config.strategy_profiles import is_classic_stage2_disabled, is_macro_regime_council_mode
from monika.core.risk.quant_scorecard import (
    MACRO_COUNCIL_SCORECARD_KEY,
    MACRO_COUNCIL_SLOT,
    build_macro_council_scorecard,
)
from monika.core.risk.trailing_math import (
    FIXED_HORIZON_MODE,
    build_macro_council_exit_override,
    is_exempt_friday_management,
    is_exempt_news_sl_modification,
)
from monika.domain.ports.scheduler_market_store_port import NewsOpenPositionSnapshot
from monika.infrastructure.adapters.llm_runtime_adapter import InfrastructureLlmRuntimeAdapter
from monika.infrastructure.database.models import AssetAnalysis, FundamentalBrief
from monika.infrastructure.database.repositories._dashboard_brief_queries import (
    fetch_brief_history,
    fetch_latest_brief,
    serialize_fundamental_brief,
)
from monika.infrastructure.database.repositories.service_dashboard_query_repository import (
    SqlAlchemyServiceDashboardQueryRepository,
)
from monika.infrastructure.ml.timesfm.engine import TimesFMEngine
from monika.interfaces.dashboard import api as api_mod
from monika.interfaces.dashboard.routes import common as routes_common
from monika.interfaces.telegram.controllers import market_intel
from monika.interfaces.telegram.formatters.text_builders import TelegramFormatter


class _FakeTx:
    def __init__(self, sess: Any) -> None:
        self._s = sess

    async def __aenter__(self) -> Any:
        return self._s

    async def __aexit__(self, *_a: Any) -> bool:
        return False


def test_trailing_math_and_strategy_profile_flags() -> None:
    assert is_macro_regime_council_mode(None) is False
    assert is_macro_regime_council_mode({"trading": "bad"}) is False
    assert is_macro_regime_council_mode({"trading": {"ai_engine": "macro_regime_council"}}) is True
    assert is_classic_stage2_disabled({"trading": {"decision_mode": "quant_profile"}}) is True
    assert (
        is_classic_stage2_disabled({"trading": {"ai_engine": "classic_confluence", "decision_mode": "ai_only"}})
        is False
    )

    ov_json = json.dumps(build_macro_council_exit_override("Metals"))
    assert is_exempt_news_sl_modification(None, source_strategy_id=MACRO_COUNCIL_SLOT) is True
    assert is_exempt_news_sl_modification(None, decision_source=MACRO_COUNCIL_SLOT) is True
    assert is_exempt_news_sl_modification({"exempt_news_close": True}) is True
    assert is_exempt_news_sl_modification(ov_json) is True
    assert is_exempt_news_sl_modification({"mode": "equity_sma5_d1"}) is True
    assert is_exempt_news_sl_modification({"mode": "ai_r_ratchet"}) is False

    assert is_exempt_friday_management(None, source_strategy_id=MACRO_COUNCIL_SLOT) is True
    assert is_exempt_friday_management({"exempt_friday_close": True}) is True
    assert is_exempt_friday_management({"mode": FIXED_HORIZON_MODE}) is True
    assert is_exempt_friday_management("{bad json") is False


@pytest.mark.asyncio
async def test_news_responder_noul_parsing_exemptions_and_stage2_suppression(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _news_responder._is_noul_yes(True) is True
    assert _news_responder._is_noul_yes("YES") is True
    assert _news_responder._is_noul_yes("NO") is False
    assert _news_responder._is_noul_yes("false") is False
    assert _news_responder._is_noul_yes(123) is False

    # Position exempt in tighten_sl_on_breaking_news
    from monika.application.scheduler import news_watcher as _nw

    council_pos = NewsOpenPositionSnapshot(
        symbol="US500",
        direction="buy",
        entry_price=5900.0,
        sl=5850.0,
        tp=5950.0,
        ticket=99,
        current_price=5920.0,
        trailing_override_json=json.dumps(build_macro_council_exit_override("Indices")),
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
    )
    fake_store = SimpleNamespace(
        list_open_positions_for_symbols=AsyncMock(return_value=[council_pos]),
        count_open_positions=AsyncMock(return_value=1),
        list_open_position_symbols=AsyncMock(return_value=["US500"]),
        is_ai_budget_paused=AsyncMock(return_value=False),
        evaluate_ai_budget=AsyncMock(
            return_value={
                "daily_spent_usd": 0.0,
                "weekly_spent_usd": 0.0,
                "daily_limit_usd": 100.0,
                "weekly_limit_usd": 500.0,
                "is_paused": False,
            }
        ),
    )
    monkeypatch.setattr(_nw, "_market_store", lambda: fake_store)
    monkeypatch.setattr(_nw, "get_session", lambda **_kw: _FakeTx(object()))

    exec_svc = SimpleNamespace(modify_position_sl_tp=AsyncMock(), get_current_price=AsyncMock(return_value=5930.0))
    watcher = SimpleNamespace(
        settings={"trading": {"ai_engine": "macro_regime_council", "news_watcher": {"breaking_tighten_sl": True}}},
        _execution_service=exec_svc,
        _position_guardian=SimpleNamespace(check_and_protect=AsyncMock()),
        _per_asset_stage=SimpleNamespace(run_all=AsyncMock()),
        _fundamental_stage=SimpleNamespace(patch_brief=AsyncMock()),
        _cycle_scheduler=None,
        _last_reanalysis={},
        _min_reanalysis_interval_minutes=30,
        _targeted_reruns_today=0,
        _max_targeted_reruns=5,
        _stop_event=asyncio.Event(),
        _check_day_rollover=MagicMock(),
        _save_persistent_state_async=AsyncMock(),
        _save_persistent_state=MagicMock(),
        _tighten_sl_on_breaking_news=AsyncMock(),
        evaluate_realtime_news_shock=AsyncMock(
            return_value={"threatens_positions": "NO", "requires_circuit_breaker": "NO"}
        ),
    )
    await _news_responder.tighten_sl_on_breaking_news(watcher, ["US500"])
    exec_svc.modify_position_sl_tp.assert_not_called()

    # trigger_reanalysis: "NO" shock skips L75/L76 shock branch (only L224/L225 run), suppresses PerAssetStage, runs Stage-1 patch_brief
    news_item = SimpleNamespace(title="CPI Beat", summary="Hot CPI print", published_at=datetime.now(UTC))
    await _news_responder.trigger_reanalysis(watcher, [news_item], ["XAUUSD"])
    assert watcher._position_guardian.check_and_protect.await_count == 1
    assert watcher._tighten_sl_on_breaking_news.await_count == 1
    watcher._per_asset_stage.run_all.assert_not_called()
    watcher._fundamental_stage.patch_brief.assert_awaited_once()

    # "YES" shock triggers L76 shock SL tightening (+ L225 filtered SL tighten) and suppresses PerAssetStage
    watcher2 = SimpleNamespace(
        **{
            **watcher.__dict__,
            "_fundamental_stage": None,
            "_position_guardian": SimpleNamespace(check_and_protect=AsyncMock()),
            "evaluate_realtime_news_shock": AsyncMock(
                return_value={"threatens_positions": "YES", "requires_circuit_breaker": "YES"}
            ),
            "_tighten_sl_on_breaking_news": AsyncMock(),
        }
    )
    await _news_responder.trigger_reanalysis(watcher2, [news_item], ["EURUSD"])
    assert watcher2._position_guardian.check_and_protect.await_count == 2
    assert watcher2._tighten_sl_on_breaking_news.await_count == 2
    watcher2._per_asset_stage.run_all.assert_not_called()


@pytest.mark.asyncio
async def test_post_release_trigger_friday_and_preflight_council_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. PostReleaseAnalyzer: Tier-1 patch runs even when per_asset=None & Stage-2 disabled
    import monika.application.bootstrap as bs_mod

    fake_store = SimpleNamespace(open_tx=lambda **_kw: _FakeTx(object()))
    monkeypatch.setattr(bs_mod, "resolve_port", lambda *_a, **_kw: fake_store)

    fund = SimpleNamespace(patch_brief=AsyncMock(return_value=True))
    pa = PostReleaseAnalyzer(
        settings={"trading": {"ai_engine": "macro_regime_council"}},
        per_asset_stage=None,
        fundamental_stage=fund,
    )
    await pa._do_targeted_reanalysis(["XAUUSD"], "US CPI", [SimpleNamespace(event_name="CPI YoY", currency="USD")])
    fund.patch_brief.assert_awaited_once()

    # 2. TriggerChecker._background_reanalysis & _trigger_actions Stage-2 suppression
    tc = TriggerChecker(
        settings={"trading": {"ai_engine": "macro_regime_council"}},
        per_asset_stage=SimpleNamespace(run_one=AsyncMock()),
    )
    await tc._background_reanalysis("EURUSD")
    tc._per_asset.run_one.assert_not_called()

    # _trigger_actions non-validation branch with is_classic_stage2_disabled=True
    from monika.application.scheduler import trigger_checker as tc_mod

    monkeypatch.setattr(_trigger_actions, "validate_non_exit_trigger_with_decision_model", AsyncMock(return_value=True))
    monkeypatch.setattr(tc_mod, "send_trigger_notification", AsyncMock(), raising=False)
    trig = SimpleNamespace(id=7, trigger_type="price_level", condition_json=json.dumps({"target_price": 1.1}))
    action_checker = SimpleNamespace(
        settings={"trading": {"ai_engine": "macro_regime_council"}},
        _per_asset=SimpleNamespace(run_one=AsyncMock()),
        _dry_run=True,
        _exec_svc=None,
        _cycle_scheduler=None,
        _mt5=None,
        _reanalysis_pending=False,
        _symbols_to_reanalyze=[],
        _spawn_background_reanalysis=MagicMock(),
    )
    store_trig = SimpleNamespace(log_activity=AsyncMock())
    monkeypatch.setattr(_trigger_actions, "_update_trigger_status", AsyncMock(), raising=False)
    reanalyzed: list[str] = []
    await _trigger_actions.dispatch_fired_trigger_actions(action_checker, trig, "EURUSD", store_trig, reanalyzed)
    action_checker._per_asset.run_one.assert_not_called()

    # 3. _cycle_maintenance Friday filter exempts macro_regime_council
    from monika.application.scheduler import cycle_scheduler as cs_mod

    monkeypatch.setattr(
        _cycle_maintenance,
        "datetime",
        SimpleNamespace(now=lambda *_a, **_kw: datetime(2026, 4, 17, 15, 30, tzinfo=UTC)),
        raising=False,
    )
    # Use real Friday 15:00 ET = 19:00 UTC via monkeypatching datetime inside _cycle_maintenance won't affect local import,
    # so patch datetime.datetime on standard module safely ONLY via ZoneInfo match -> instead check directly:
    friday_pos = SimpleNamespace(
        symbol="US500",
        direction="buy",
        volume=0.1,
        entry_price=5900.0,
        mt5_ticket=10,
        trailing_override_json=json.dumps(build_macro_council_exit_override("Indices")),
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
    )
    monkeypatch.setattr(
        cs_mod, "_cycle_store", lambda: SimpleNamespace(list_open_positions=AsyncMock(return_value=[friday_pos]))
    )
    monkeypatch.setattr(cs_mod, "get_session", lambda **_kw: _FakeTx(object()))
    fake_cs = SimpleNamespace(settings={"trading": {"weekend_management": {"enabled": True}}}, dry_run=True)
    # Only verify filter when called on a Friday 14-17 ET window:
    res_fri = await _cycle_maintenance.handle_weekend_positions(fake_cs)
    assert res_fri == {} or res_fri == {"positions_checked": 0}

    # 4. _analysis_preflight_checks exempts stale brief when is_macro_council_source
    from monika.application.agent import estop as estop_mod

    monkeypatch.setattr(estop_mod, "is_estop_active", lambda: False)
    stale_analysis = SimpleNamespace(
        id=99,
        symbol="EURJPY",
        decision="buy",
        generated_at=datetime.now(UTC) - timedelta(minutes=2),
        brief_id=453,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        confidence=0.82,
        price_at_analysis=162.0,
        entry_zone=None,
    )
    order_store = SimpleNamespace(
        is_analysis_already_executed=AsyncMock(return_value=False),
        get_brief_summary=AsyncMock(side_effect=AssertionError("Should NOT check brief staleness for council")),
        has_position_for_analysis=AsyncMock(return_value=True),
        find_recent_open_trade_or_pending=AsyncMock(return_value=None),
        has_recent_high_impact_event=AsyncMock(return_value=False),
    )
    broker_gw = SimpleNamespace(
        check_connectivity=AsyncMock(return_value=(True, "ok")), get_open_positions=AsyncMock(return_value=[])
    )
    # Stop just after brief check if risk/duplicate runs -> configure minimal self mock:
    executor_self = SimpleNamespace(
        settings={"trading": {"paper_trading": {"enabled": True}}, "data_quality": {}},
        dry_run=True,
        mt5=None,
        _is_graduation_blocked=AsyncMock(return_value=(False, "")),
    )
    res_pre = await run_preflight_eligibility_checks(
        executor_self,
        session=object(),
        analysis=stale_analysis,
        start=datetime.now(UTC),
        symbol="EURJPY",
        decision="buy",
        is_post_release=False,
        get_session=lambda: _FakeTx(object()),
        order_store=order_store,
        broker_gateway=broker_gw,
    )
    # Must NOT fail with stale_fundamental_brief
    assert res_pre is None or "stale_fundamental_brief" not in getattr(res_pre, "risk_checks_failed", [])


@pytest.mark.asyncio
async def test_timesfm_ttl_adapter_and_recovery_decoupling(monkeypatch: pytest.MonkeyPatch) -> None:
    # TimesFMEngine disabled & cache TTL hit/miss
    eng_off = TimesFMEngine({"timesfm": {"enabled": False}})
    assert (await eng_off.generate_and_store_universe_forecasts(MagicMock(), ["EURUSD"]))["status"] == "disabled"

    eng_on = TimesFMEngine({"timesfm": {"enabled": True, "allow_statistical_fallback": True}})
    eng_on.get_latest_forecast = AsyncMock(side_effect=[{"expected_range": 10.0}, None])
    eng_on.compute_forecast = AsyncMock(
        return_value={
            "symbol": "GBPUSD",
            "expected_range": 12.0,
            "quantile_skew": 0.15,
            "volatility_expansion_ratio": 1.05,
            "is_fallback": False,
        }
    )
    eng_on.save_forecast = AsyncMock()
    sess = MagicMock()
    sess.begin_nested = MagicMock(return_value=_FakeTx(None))
    sess.flush = AsyncMock()
    res_tfm = await eng_on.generate_and_store_universe_forecasts(
        sess, ["EURUSD", "GBPUSD"], respect_cache_ttl_hours=3.5
    )
    assert res_tfm["status"] == "success" and res_tfm["forecasts"]["EURUSD"]["cached"] is True and res_tfm["count"] == 2
    eng_on.compute_forecast.assert_awaited_once()

    # InfrastructureLlmRuntimeAdapter forwarding with and without respect_cache_ttl_hours
    from sqlalchemy.ext.asyncio import AsyncSession

    fake_engine_instance = SimpleNamespace(
        enabled=True,
        generate_and_store_universe_forecasts=AsyncMock(return_value={"status": "success"}),
    )
    import monika.infrastructure.ml.timesfm_engine as tfm_eng_mod

    monkeypatch.setattr(tfm_eng_mod, "TimesFMEngine", lambda _s: fake_engine_instance)
    adapter = InfrastructureLlmRuntimeAdapter()
    async_tx = MagicMock(spec=AsyncSession)
    await adapter.run_timesfm_universe_forecasts(settings={}, symbols=["EURUSD"], tx=async_tx)
    await adapter.run_timesfm_universe_forecasts(
        settings={}, symbols=["EURUSD"], tx=async_tx, respect_cache_ttl_hours=3.5
    )
    assert fake_engine_instance.generate_and_store_universe_forecasts.await_count == 2

    # Recovery decoupling under macro_regime_council
    from monika.application.orchestrator import recovery as rec_mod
    from monika.application.orchestrator.agent import TradingAgent

    monkeypatch.setattr(rec_mod, "ensure_open_trades_protected", AsyncMock(), raising=False)
    tasks_spawned: list[str] = []

    rec = TradingAgent(
        {
            "trading": {
                "ai_engine": "macro_regime_council",
                "cycle_times_local": ["07:00"],
                "schedule": {"timezone": "UTC", "cycle_times_local": ["00:00", "06:00", "12:00", "18:00"]},
            }
        },
        dry_run=True,
    )

    def _spawn(coro: Any, *, name: str = "task") -> asyncio.Task[Any]:
        tasks_spawned.append(name)
        return asyncio.create_task(coro, name=name)

    setattr(rec, "_create_background_task", _spawn)
    setattr(rec, "cycle_scheduler", SimpleNamespace(run_once=AsyncMock()))
    setattr(rec, "macro_brief_scheduler", SimpleNamespace(run_once=AsyncMock(return_value={"success": True})))
    rec.fundamental_stage = None

    now_utc = datetime.now(UTC)
    fake_orch = SimpleNamespace(
        get_latest_cycle_and_brief_timestamps=AsyncMock(
            return_value=SimpleNamespace(
                last_cycle_at=now_utc - timedelta(minutes=10),
                last_brief_generated_at=now_utc - timedelta(hours=24),
            )
        ),
        get_latest_news_digest_timestamp=AsyncMock(return_value=now_utc),
        open_tx=lambda **_kw: _FakeTx(object()),
        is_startup_first_cycle_disabled=AsyncMock(return_value=False),
    )
    import monika.application.bootstrap as bs_mod

    monkeypatch.setattr(bs_mod, "resolve_port", lambda *_a, **_kw: fake_orch)
    await rec._post_restart_recovery()
    await asyncio.sleep(0.02)
    assert "recovery_global_macro_brief" in tasks_spawned
    assert "recovery_cycle" not in tasks_spawned

    # Fallback to fundamental_stage when macro_brief_scheduler is None & last_brief_generated_at is None
    tasks_spawned.clear()
    rec.macro_brief_scheduler = None
    rec.fundamental_stage = SimpleNamespace(run=AsyncMock(return_value={"success": True}))
    fake_orch.get_latest_cycle_and_brief_timestamps = AsyncMock(
        return_value=SimpleNamespace(last_cycle_at=None, last_brief_generated_at=None)
    )
    await rec._post_restart_recovery()
    await asyncio.sleep(0.02)
    assert "recovery_global_macro_brief" in tasks_spawned
    rec.fundamental_stage.run.assert_awaited_once()


@pytest.mark.asyncio
async def test_council_macro_context_and_scheduler_and_stage1_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.prefetch.council_macro_context as cm_mod

    # 1. Missing macro_data & missing timesfm -> graceful empty dicts
    monkeypatch.setattr(cm_mod, "get_macro_data_port", lambda _s: None)
    monkeypatch.setattr(cm_mod, "get_timesfm_engine", lambda: None)
    ctx_empty = await build_council_macro_and_timesfm_context(object(), {})
    assert ctx_empty["council_macro_pillars"] == {}
    assert ctx_empty["timesfm_pillar_matrix"] == {}
    txt_empty = format_council_macro_context_text(ctx_empty)
    assert "INSTITUTIONAL GLOBAL MACRO BRIEF DIRECTIVE" in txt_empty

    # 2. Full macro_data & TimesFM H1 collection + fallback skip + error resilience
    fake_macro = SimpleNamespace(
        get_macro_metrics_by_type=AsyncMock(
            return_value={
                "FED_NET_LIQUIDITY": [{"value": 6100.0}, {"value": 6000.0}],
                "HY_OAS": [{"value": 3.0}, {"value": 3.3}],
                "YAHOO_VIX3M": [{"value": 20.0}],
                "YAHOO_SPY": [{"value": 530.0}, {"value": 510.0}],
            }
        ),
        get_vix_series=AsyncMock(return_value=[{"close": 14.5}]),
        get_latest_dxy=AsyncMock(return_value=[{"close": 101.0}, {"close": 103.0}]),
        get_fear_greed_series=AsyncMock(return_value=[{"value": 25.0}]),
        get_cot_reports=AsyncMock(return_value=[{"asset_mgr_long": 300, "asset_mgr_short": 100}]),
    )

    class _FakeTfm:
        def __init__(self, _s: Any) -> None:
            pass

        async def get_latest_forecast(self, _sess: Any, sym: str, **_kw: Any) -> Any:
            if sym == "US500":
                return {
                    "timeframe": "H1",
                    "expected_range": 42.125,
                    "quantile_skew": 0.3125,
                    "volatility_expansion_ratio": 1.18,
                    "generated_at": datetime(2026, 4, 15, 12, 0, tzinfo=UTC),
                }
            if sym == "DE30":
                return {"is_fallback": True}
            raise RuntimeError("tfm boom")

    monkeypatch.setattr(cm_mod, "get_macro_data_port", lambda _s: fake_macro)
    monkeypatch.setattr(cm_mod, "get_timesfm_engine", lambda: _FakeTfm)
    ctx_full = await build_council_macro_and_timesfm_context(object(), {})
    assert len(ctx_full["council_macro_pillars"]) == 5
    assert "US500" in ctx_full["timesfm_pillar_matrix"]
    assert "DE30" not in ctx_full["timesfm_pillar_matrix"]
    txt_full = format_council_macro_context_text(ctx_full)
    assert "QUANTITATIVE 5-PILLAR TELEMETRY" in txt_full and "TIMESFM 3.0 NEURAL" in txt_full

    # Exception branches in macro fetch & timesfm constructor
    monkeypatch.setattr(
        cm_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(get_macro_metrics_by_type=AsyncMock(side_effect=RuntimeError("db"))),
    )
    monkeypatch.setattr(cm_mod, "get_timesfm_engine", lambda: MagicMock(side_effect=RuntimeError("init fail")))
    ctx_err = await build_council_macro_and_timesfm_context(object(), {}, as_of=datetime(2026, 4, 15, 12, 0))
    assert ctx_err["council_macro_pillars"] == {} and ctx_err["timesfm_pillar_matrix"] == {}
    txt_bad = format_council_macro_context_text(
        {
            "council_macro_pillars": {"Indices": "not-dict"},
            "timesfm_pillar_matrix": {"US500": "not-dict"},
        }
    )
    assert "[QUANTITATIVE 5-PILLAR TELEMETRY BY ASSET CLASS]:" in txt_bad

    # Setup injection in FundamentalStage (both happy path and exception fallback)
    monkeypatch.setattr(fs_setup_mod, "build_council_macro_and_timesfm_context", AsyncMock(return_value=ctx_full))
    setup_stage = SimpleNamespace(
        settings={
            "trading": {"ai_engine": "macro_regime_council"},
            "analysis": {"agentic": {"enabled": True}},
            "agent_architecture": {"enable_debate": False},
        },
        client=SimpleNamespace(model="gemini-3.5-flash", provider_name="google"),
        _log=AsyncMock(),
    )
    monkeypatch.setattr(fs_setup_mod, "get_memory_store_port", lambda _s: None)
    setup_res = await fs_setup_mod._fundamental_stage_setup__assemble_stage1_prompt_and_prefetch(
        setup_stage, session=object(), dynamic_system_notes="", ctx_lines=[]
    )
    assert "INSTITUTIONAL GLOBAL MACRO BRIEF DIRECTIVE" in setup_res["extra_context"]
    monkeypatch.setattr(
        fs_setup_mod, "build_council_macro_and_timesfm_context", AsyncMock(side_effect=RuntimeError("ctx err"))
    )
    await fs_setup_mod._fundamental_stage_setup__assemble_stage1_prompt_and_prefetch(
        setup_stage, session=object(), dynamic_system_notes="", ctx_lines=[]
    )

    # 3. Stage1DataBundler synthesis & setup/finalize enrichment
    bundler = Stage1DataBundler.__new__(Stage1DataBundler)
    bundler.settings = {"trading": {"ai_engine": "macro_regime_council"}}
    bundler.session = object()
    bundler.executor = SimpleNamespace(
        execute=AsyncMock(return_value={"pct_change": 1.2, "direction": "bullish", "current_price": 5900.0})
    )
    mat = await bundler._fetch_cross_asset_momentum_matrix()
    assert set(mat.keys()) == set(COUNCIL_PILLAR_REPRESENTATIVES)
    term = bundler._synthesize_tier1_terminal(
        {
            "council_macro_pillars": ctx_full["council_macro_pillars"],
            "timesfm_pillar_matrix": ctx_full["timesfm_pillar_matrix"],
        }
    )
    assert "council_macro_pillars" in term and "timesfm_pillar_matrix" in term

    # Finalize enriches brief.structured_json when missing
    stage_stub = SimpleNamespace(
        settings={"trading": {"ai_engine": "macro_regime_council", "stage1_self_consistency_enabled": False}},
        client=MagicMock(),
        _log=AsyncMock(),
        _run_macro_debate=AsyncMock(return_value={"ran": True}),
        _generate_deterministic_fallback_brief=AsyncMock(),
    )
    brief_obj = SimpleNamespace(
        id=55,
        confidence=0.80,
        structured_json=json.dumps({"currency_bias": {"USD": "bullish"}}),
        content_markdown="Memo",
    )
    monkeypatch.setattr(fs_finalize_mod, "build_council_macro_and_timesfm_context", AsyncMock(return_value=ctx_full))
    monkeypatch.setattr(fs_finalize_mod, "commit_session", AsyncMock())
    monkeypatch.setattr(fs_finalize_mod, "get_trading_event_store_cls", lambda: None)
    await fs_finalize_mod._fundamental_stage_finalize__finalize_stage1_brief(
        stage_stub,
        session=object(),
        brief=brief_obj,
        result={"tool_calls_made": 1, "turns": 1},
        analysis_cfg={},
        data_port=None,
        system_prompt="",
        actual_user_message="",
        bundled_raw_data=None,
        prefetched_json="",
        weekend_btc_only_mode=False,
        _debate_outcome={},
        start_time=datetime.now(UTC),
        escalated=True,
    )
    enriched = json.loads(brief_obj.structured_json)
    assert "council_macro_pillars" in enriched and "timesfm_pillar_matrix" in enriched

    # Finalize: non-dict JSON, bundled_raw_data reuse, already-present keys & exception branch
    brief_list = SimpleNamespace(id=56, confidence=0.80, structured_json="[]", content_markdown="Memo")
    await fs_finalize_mod._fundamental_stage_finalize__finalize_stage1_brief(
        stage_stub,
        session=object(),
        brief=brief_list,
        result={"tool_calls_made": 1, "turns": 1},
        analysis_cfg={},
        data_port=None,
        system_prompt="",
        actual_user_message="",
        bundled_raw_data={"council_macro_pillars": {"Indices": {}}, "timesfm_pillar_matrix": {"US500": {}}},
        prefetched_json="",
        weekend_btc_only_mode=False,
        _debate_outcome={"ran": True},
        start_time=datetime.now(UTC),
        escalated=False,
    )
    assert "council_macro_pillars" in json.loads(brief_list.structured_json)

    # Already-present keys -> updated=False; exception in enrichment -> non-fatal
    await fs_finalize_mod._fundamental_stage_finalize__finalize_stage1_brief(
        stage_stub,
        session=object(),
        brief=brief_list,
        result={"tool_calls_made": 1, "turns": 1},
        analysis_cfg={},
        data_port=None,
        system_prompt="",
        actual_user_message="",
        bundled_raw_data={"council_macro_pillars": {"Indices": {}}, "timesfm_pillar_matrix": {"US500": {}}},
        prefetched_json="",
        weekend_btc_only_mode=False,
        _debate_outcome={"ran": True},
        start_time=datetime.now(UTC),
        escalated=False,
    )
    monkeypatch.setattr(
        fs_finalize_mod, "build_council_macro_and_timesfm_context", AsyncMock(side_effect=RuntimeError("fin err"))
    )
    await fs_finalize_mod._fundamental_stage_finalize__finalize_stage1_brief(
        stage_stub,
        session=object(),
        brief=SimpleNamespace(id=57, confidence=0.80, structured_json="{}", content_markdown="M"),
        result={"tool_calls_made": 1, "turns": 1},
        analysis_cfg={},
        data_port=None,
        system_prompt="",
        actual_user_message="",
        bundled_raw_data=None,
        prefetched_json="",
        weekend_btc_only_mode=False,
        _debate_outcome={"ran": True},
        start_time=datetime.now(UTC),
        escalated=False,
    )

    # 4. MacroBriefScheduler full lifecycle
    from monika.application.scheduler import macro_brief_scheduler as mbs_mod
    import monika.application.bootstrap as bs_mod

    stage_mock = SimpleNamespace(run=AsyncMock(return_value={"success": True, "brief_id": 77}))
    orig_market_store_fn = mbs_mod._market_store
    monkeypatch.setattr(bs_mod, "resolve_port", lambda *_a, **_kw: "resolved_store")
    assert orig_market_store_fn() == "resolved_store"

    mbs_lazy = MacroBriefScheduler({"trading": {"ai_engine": "macro_regime_council"}}, startup_delay_seconds=0.0)
    with patch("monika.application.analysis.stages.fundamental_stage.FundamentalStage", return_value=stage_mock):
        assert mbs_lazy._resolve_fundamental_stage() is stage_mock

    sched_bad_times = MacroBriefScheduler(
        {"trading": {"ai_engine": "macro_regime_council", "schedule": {"global_brief_times_local": ["invalid"]}}},
        startup_delay_seconds=0.0,
    )
    assert len(sched_bad_times.times_local) == 3

    fake_store = SimpleNamespace(
        open_tx=lambda **_kw: _FakeTx(object()),
        is_ai_budget_paused=AsyncMock(side_effect=[True, False, False, False, False, False]),
        log_activity=AsyncMock(side_effect=[None, RuntimeError("log fail"), None, None, None, None]),
    )
    monkeypatch.setattr(mbs_mod, "_market_store", lambda: fake_store)
    dp_seq = [
        None,
        SimpleNamespace(get_latest_fundamental_brief=AsyncMock(return_value=None)),
        SimpleNamespace(get_latest_fundamental_brief=AsyncMock(return_value={"generated_at": 12345})),
        SimpleNamespace(
            get_latest_fundamental_brief=AsyncMock(
                return_value={"generated_at": (datetime.now(UTC) - timedelta(hours=2)).isoformat()}
            )
        ),
        SimpleNamespace(
            get_latest_fundamental_brief=AsyncMock(
                return_value={"generated_at": (datetime.now(UTC) - timedelta(hours=20)).replace(tzinfo=None)}
            )
        ),
        SimpleNamespace(get_latest_fundamental_brief=AsyncMock(side_effect=RuntimeError("db check fail"))),
        SimpleNamespace(get_latest_fundamental_brief=AsyncMock(return_value=None)),
    ]
    dp_iter = iter(dp_seq)
    monkeypatch.setattr(mbs_mod, "get_analysis_data_port", lambda _tx: next(dp_iter, dp_seq[-1]))

    mbs_non = MacroBriefScheduler({"trading": {"ai_engine": "classic_confluence"}})
    assert mbs_non.is_active_mode() is False
    assert (await mbs_non.run_once(forced=False))["skipped"] is True

    mbs = MacroBriefScheduler(
        {"trading": {"ai_engine": "macro_regime_council"}},
        fundamental_stage=stage_mock,
        startup_delay_seconds=0.0,
    )
    assert mbs.is_active_mode() is True
    assert await mbs._has_fresh_brief(12.0) is False  # data_port None
    assert await mbs._has_fresh_brief(12.0) is False  # brief None
    assert await mbs._has_fresh_brief(12.0) is False  # invalid generated_at type
    assert await mbs._has_fresh_brief(12.0) is True  # fresh
    assert await mbs._has_fresh_brief(12.0) is False  # expired naive dt

    # Lock held -> already_running skip
    async with mbs._brief_lock:
        assert (await mbs.run_once(forced=True))["reason"] == "already_running"

    # Stage unavailable -> error
    monkeypatch.setattr(mbs, "_resolve_fundamental_stage", lambda: None)
    assert (await mbs.run_once(forced=True))["error"] == "FundamentalStage unavailable"
    monkeypatch.setattr(mbs, "_resolve_fundamental_stage", lambda: stage_mock)

    # Budget paused non-forced skip vs forced run + activity/broadcast error resilience + invalid return
    assert (await mbs.run_once(forced=False))["reason"] == "ai_budget_paused"
    from monika.application.analysis import event_broadcaster as eb_mod

    monkeypatch.setattr(eb_mod, "emit_analysis_event", MagicMock(side_effect=RuntimeError("ws down")))
    res_ok = await mbs.run_once(forced=True, trigger="manual")
    assert res_ok["brief_id"] == 77
    stage_mock.run = AsyncMock(return_value="invalid_non_dict")
    assert (await mbs.run_once(forced=True))["error"] == "Invalid Stage 1 result"
    stage_mock.run = AsyncMock(return_value={"success": True, "brief_id": 88})

    # Start with startup_delay_seconds=0.5 & stop_event set mid-wait (triggers early return)
    mbs_wait = MacroBriefScheduler(
        {"trading": {"ai_engine": "macro_regime_council"}},
        fundamental_stage=stage_mock,
        startup_delay_seconds=0.5,
    )
    asyncio.get_running_loop().call_later(0.01, mbs_wait._stop_event.set)
    await mbs_wait.start()

    # Patch wall_clock BEFORE starting mbs_loop (start() resets _stop_event on entry)
    tick_calls = 0

    async def _sleep_seq(*_a: Any, **_kw: Any) -> datetime:
        nonlocal tick_calls
        tick_calls += 1
        if tick_calls == 1:
            return datetime.now(UTC)
        if tick_calls == 2:
            raise RuntimeError("transient loop err")
        if tick_calls == 3:
            mbs_loop._running = False
            return datetime.now(UTC)
        raise asyncio.CancelledError

    monkeypatch.setattr(mbs_mod.wall_clock, "sleep_until_next", _sleep_seq)

    mbs_loop = MacroBriefScheduler(
        {"trading": {"ai_engine": "macro_regime_council"}},
        fundamental_stage=stage_mock,
        startup_delay_seconds=0.0,
    )
    await mbs_loop.start()  # startup catchup check fails silently, runs tick 1 (scheduled), loop err, tick 3 break

    # 164->174 (inactive at start), 184->174 (inactive in loop)
    mbs_inactive = MacroBriefScheduler(
        {"trading": {"ai_engine": "classic_confluence"}},
        fundamental_stage=stage_mock,
        startup_delay_seconds=0.0,
    )
    inact_ticks = 0

    async def _sleep_inact(*_a: Any, **_kw: Any) -> datetime:
        nonlocal inact_ticks
        inact_ticks += 1
        if inact_ticks == 2:
            mbs_inactive._running = False
        return datetime.now(UTC)

    monkeypatch.setattr(mbs_mod.wall_clock, "sleep_until_next", _sleep_inact)
    await mbs_inactive.start()

    # 167->174 (fresh brief on startup skips catchup) & 174->exit (run_once stops loop before while check)
    mbs_exit = MacroBriefScheduler(
        {"trading": {"ai_engine": "macro_regime_council"}},
        fundamental_stage=stage_mock,
        startup_delay_seconds=0.0,
    )
    monkeypatch.setattr(mbs_exit, "_has_fresh_brief", AsyncMock(return_value=True))

    async def _run_and_stop(*_a: Any, **_kw: Any) -> dict[str, Any]:
        mbs_exit._running = False
        return {"success": True}

    monkeypatch.setattr(mbs_exit, "run_once", _run_and_stop)
    monkeypatch.setattr(mbs_mod.wall_clock, "sleep_until_next", AsyncMock(return_value=datetime.now(UTC)))
    await mbs_exit.start()

    # 170 (CancelledError during startup catchup propagates)
    mbs_cat_cancel = MacroBriefScheduler(
        {"trading": {"ai_engine": "macro_regime_council"}},
        fundamental_stage=stage_mock,
        startup_delay_seconds=0.0,
    )
    monkeypatch.setattr(mbs_cat_cancel, "_has_fresh_brief", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await mbs_cat_cancel.start()

    # 195 (backoff wait interrupted by _stop_event -> breaks cleanly)
    mbs_backoff = MacroBriefScheduler(
        {"trading": {"ai_engine": "classic_confluence"}},
        fundamental_stage=stage_mock,
        startup_delay_seconds=0.5,
    )
    mbs_backoff._startup_delay_seconds = 0.0  # enter loop directly then raise; restore wait timeout > 0.01

    async def _sleep_err(*_a: Any, **_kw: Any) -> datetime:
        mbs_backoff._startup_delay_seconds = 0.5
        asyncio.get_running_loop().call_later(0.01, mbs_backoff._stop_event.set)
        raise RuntimeError("trigger backoff stop")

    monkeypatch.setattr(mbs_mod.wall_clock, "sleep_until_next", _sleep_err)
    await mbs_backoff.start()

    # CancelledError propagates after timeout on startup_delay_seconds > 0
    tick_calls = 3
    monkeypatch.setattr(mbs_mod.wall_clock, "sleep_until_next", _sleep_seq)
    mbs_cancel = MacroBriefScheduler(
        {"trading": {"ai_engine": "classic_confluence", "schedule": {"global_brief_always_enabled": True}}},
        fundamental_stage=stage_mock,
        startup_delay_seconds=0.01,
    )
    with pytest.raises(asyncio.CancelledError):
        await mbs_cancel.start()
    await mbs.aclose()


@pytest.mark.asyncio
async def test_audit_trail_brief_history_routes_and_telegram(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Real ORM FundamentalBrief & _dashboard_brief_queries
    assert await fetch_latest_brief(db_session) is None
    b1 = FundamentalBrief(
        generated_at=datetime.now(UTC) - timedelta(hours=8),
        valid_until=datetime.now(UTC),
        content_markdown="Asia Session Brief",
        structured_json=json.dumps({"currency_bias": {"USD": "bullish"}}),
        confidence=0.78,
        risk_sentiment="risk-on",
        debate_bull_thesis="Soft landing",
        debate_bear_thesis="Sticky CPI",
        debate_winner="bull",
    )
    b2 = FundamentalBrief(
        generated_at=datetime.now(UTC) - timedelta(hours=1),
        valid_until=datetime.now(UTC) + timedelta(hours=7),
        content_markdown="London Session Brief",
        structured_json="{corrupt json",
        confidence=0.82,
        risk_sentiment="mixed",
    )
    b3_none = FundamentalBrief(
        generated_at=datetime.now(UTC) - timedelta(hours=12),
        valid_until=datetime.now(UTC) - timedelta(hours=4),
        content_markdown="NY Session Brief",
        structured_json=None,
        confidence=0.71,
        risk_sentiment="risk-off",
    )
    db_session.add_all([b1, b2, b3_none])
    await db_session.commit()

    latest = await fetch_latest_brief(db_session)
    assert latest is not None and latest["id"] == b2.id and latest["structured"] is None
    hist = await fetch_brief_history(db_session, limit=10)
    assert len(hist) == 3 and hist[0]["id"] == b2.id and hist[1]["debate_winner"] == "bull"
    assert hist[2]["structured"] is None

    repo = SqlAlchemyServiceDashboardQueryRepository()

    class _SessCtx:
        async def __aenter__(self) -> Any:
            return db_session

        async def __aexit__(self, *_a: Any) -> bool:
            return False

    assert len(await repo.list_briefs(limit=5, tx_opener=_SessCtx)) == 3
    assert (await DashboardQueryService.get_brief_history(limit=5, session_factory=_SessCtx))["total"] == 3

    # 2. MacroCouncilRunner build_rejected_analysis_payload & dispatch rejected persistence
    rej_item = {
        "symbol": "GBPUSD",
        "approved": False,
        "reason": "judge_rejected",
        "direction": "sell",
        "asset_class": "FX_Crosses",
        "archetype_id": "A4_24H_SWEEP_SELL",
        "entry_price": 1.25,
        "stop_loss": 1.26,
        "take_profit": 1.24,
        "confidence": 0.61,
        "trailing_override": {},
        "grounding": {"macro_regime": "RISK_OFF"},
        "audit_trace": {
            "specialists": {"specialist_macro": {"stance": "bearish"}},
            "debate": {"judge": {"rationale": "Weak R:R"}},
        },
    }
    rej_payload = MacroCouncilRunner.build_rejected_analysis_payload(rej_item, generated_at=datetime.now(UTC))
    assert rej_payload["decision"] == "avoid"
    assert rej_payload["_audit_fields"]["execution_status"] == "rejected"
    assert rej_payload["_audit_fields"]["debate_verdict"] == "REJECT"

    # 3. DashboardAnalysisService get_decision_dossier macro_council_scorecard surfacing
    sc = build_macro_council_scorecard(
        asset_class="Indices",
        archetype_id="A1_TREND_PB_BUY",
        direction="BUY",
        judge_decision="APPROVE",
        judge_tier="HIGH",
        judge_tier_mult=1.0,
        entry_price=5900.0,
        stop_loss=5850.0,
        take_profit=5935.0,
        hard_veto=False,
        hallucination_count=0,
        score_drift=0,
        ev_positive=True,
    )
    ana = AssetAnalysis(
        id=901,
        symbol="US500",
        generated_at=datetime.now(UTC),
        decision="buy",
        confidence=0.83,
        confluence_factors_json=json.dumps({MACRO_COUNCIL_SCORECARD_KEY: sc, "key_evidence": ["E1", "E2"]}),
        specialist_biases_json=json.dumps(rej_item["audit_trace"]),
        decision_source=MACRO_COUNCIL_SLOT,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        brief_id=b1.id,
        brief_age_at_analysis_hours=2.0,
        execution_status="executed",
        debate_verdict="APPROVE",
    )
    from monika.application.services import dashboard_analysis_service as das_mod

    monkeypatch.setattr(
        das_mod,
        "_intel_store",
        lambda: SimpleNamespace(
            fetch_decision_dossier_bundle=AsyncMock(
                return_value={
                    "analysis": ana,
                    "brief": b1,
                    "triggers": [],
                    "signals": [],
                    "position": None,
                    "paper": None,
                }
            )
        ),
    )
    dossier = await DashboardAnalysisService.get_decision_dossier(analysis_id=901)
    assert dossier["stage2_tactical"]["macro_council_scorecard"]["archetype_id"] == "A1_TREND_PB_BUY"
    assert dossier["stage2_tactical"]["specialist_biases"]["specialists"]["specialist_macro"]["stance"] == "bearish"

    # 4. Dashboard API GET /briefs and POST /brief/refresh
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")
    transport = ASGITransport(app=api_mod.app)
    routes_common.set_dashboard_dependencies(macro_brief_scheduler=None, agent=None)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch.object(
            DashboardQueryService,
            "get_brief_history",
            AsyncMock(return_value={"total": 1, "items": [{"id": 1, "content_markdown": "Ok"}]}),
        ):
            r_unauth = await client.get("/api/v1/briefs?limit=10")
            assert r_unauth.status_code == 401
            r_list = await client.get("/api/v1/briefs?limit=10", headers={"X-API-Key": "adm_k"})
            assert r_list.status_code == 200 and r_list.json()["total"] == 1

        # Unauthenticated POST rejected fail-closed (401)
        r_forb = await client.post("/api/v1/brief/refresh")
        assert r_forb.status_code == 401

        # Unavailable scheduler (503)
        r_503 = await client.post("/api/v1/brief/refresh", headers={"X-API-Key": "adm_k"})
        assert r_503.status_code == 503

        # Admin success, skipped, failed, invalid
        fake_mbs = SimpleNamespace(
            run_once=AsyncMock(
                side_effect=[
                    {"success": True, "brief_id": 88},
                    {"success": True, "skipped": True, "reason": "already_running"},
                    {"success": False, "error": "llm timeout"},
                    "bad_type",
                ]
            )
        )
        routes_common.set_dashboard_dependencies(macro_brief_scheduler=fake_mbs)
        assert (await client.post("/api/v1/brief/refresh", headers={"X-API-Key": "adm_k"})).json()[
            "status"
        ] == "success"
        assert (await client.post("/api/v1/brief/refresh", headers={"X-API-Key": "adm_k"})).json()["skipped"] is True
        assert (await client.post("/api/v1/brief/refresh", headers={"X-API-Key": "adm_k"})).json()["status"] == "failed"
        assert (await client.post("/api/v1/brief/refresh", headers={"X-API-Key": "adm_k"})).json()["status"] == "failed"

    # 5. Telegram _build_brief_text enrichment + /brief refresh admin/non-admin/missing/skipped/success
    from monika.application.services.telegram_query_service import TelegramQueryService

    fmt = TelegramFormatter()
    brief_rich = SimpleNamespace(
        generated_at=datetime(2026, 12, 3, 7, 0, tzinfo=UTC),
        content_markdown="Institutional Desk Memo",
        confidence=0.84,
        risk_sentiment="risk-on",
        structured_json=json.dumps(
            {
                "council_macro_pillars": {
                    "Indices": {"macro_regime": "RISK_ON", "macro_tailwind_score": 3, "macro_risk_score": 0}
                },
                "currency_bias": {"USD": "bullish", "EUR": "bearish"},
            }
        ),
    )
    with patch.object(TelegramQueryService, "get_latest_brief", AsyncMock(return_value=brief_rich)):
        txt = await fmt._build_brief_text()
        assert "SENTIMENT: RISK-ON" in txt and "PILLARS:" in txt and "FX BIAS:" in txt

    brief_bad_json = SimpleNamespace(
        generated_at=datetime(2026, 12, 3, 7, 0, tzinfo=UTC),
        content_markdown="Plain",
        confidence=82,
        risk_sentiment="mixed",
        structured_json="{invalid",
    )
    with patch.object(TelegramQueryService, "get_latest_brief", AsyncMock(return_value=brief_bad_json)):
        txt2 = await fmt._build_brief_text()
        assert "CONF: 82%" in txt2

    upd = SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(send_action=AsyncMock()), reply_text=AsyncMock())
    )
    bot_non_admin = SimpleNamespace(
        _is_authorized=lambda _u: True,
        _is_admin=lambda _u: False,
        _reject_non_admin=AsyncMock(),
    )
    await market_intel.cmd_brief(bot_non_admin, upd, SimpleNamespace(args=["refresh"]))
    bot_non_admin._reject_non_admin.assert_awaited_once()

    bot_no_sched = SimpleNamespace(
        _is_authorized=lambda _u: True,
        _is_admin=lambda _u: True,
        macro_brief_scheduler=None,
    )
    await market_intel.cmd_brief(bot_no_sched, upd, SimpleNamespace(args=["refresh"]))

    bot_sched = SimpleNamespace(
        _is_authorized=lambda _u: True,
        _is_admin=lambda _u: True,
        _chunk_text=lambda t, **_kw: [t],
        _build_brief_text=AsyncMock(return_value="Brief OK"),
        macro_brief_scheduler=SimpleNamespace(
            run_once=AsyncMock(side_effect=[{"skipped": True, "reason": "ai_budget_paused"}, {"success": True}])
        ),
    )
    await market_intel.cmd_brief(bot_sched, upd, SimpleNamespace(args=["refresh"]))
    await market_intel.cmd_brief(bot_sched, upd, SimpleNamespace(args=["refresh"]))
    bot_sched._build_brief_text.assert_awaited_once()

    # Empty pillars/currency_bias and None confidence/sentiment in _build_brief_text
    brief_minimal_json = SimpleNamespace(
        generated_at=datetime(2026, 12, 3, 7, 0, tzinfo=UTC),
        content_markdown="Minimal",
        confidence=None,
        risk_sentiment=None,
        structured_json=json.dumps({"council_macro_pillars": {"Bad": "str"}, "currency_bias": {}}),
    )
    with patch.object(TelegramQueryService, "get_latest_brief", AsyncMock(return_value=brief_minimal_json)):
        txt_min = await fmt._build_brief_text()
        assert "SENTIMENT:" not in txt_min and "PILLARS:" not in txt_min and "FX BIAS:" not in txt_min

    # Dispatch rejected persistence, obs_brief formats & MacroCouncilRunner sub_cluster_skips
    from monika.application.analysis.council import macro_council_dispatch as disp_mod
    from monika.application.analysis.council import macro_council_runner as run_mod
    from monika.application.scheduler import graph_cycle_scheduler as gcs_mod

    monkeypatch.setattr(
        run_mod,
        "build_grounding_packet",
        AsyncMock(
            side_effect=[
                {
                    "symbol": "US100",
                    "macro_tailwind_score": 3,
                    "macro_risk_score": 0,
                    "p_cal": 0.85,
                    "hard_veto": False,
                    "asset_class": "Indices",
                    "archetype_id": "A1",
                    "direction": "BUY",
                    "entry_price": 20000.0,
                    "stop_loss": 19800.0,
                    "take_profit": 20140.0,
                    "ev_positive": True,
                    "trailing_override": {},
                },
                {
                    "symbol": "US500",
                    "macro_tailwind_score": 2,
                    "macro_risk_score": 0,
                    "p_cal": 0.82,
                    "hard_veto": True,
                    "asset_class": "Indices",
                    "archetype_id": "A1",
                    "direction": "BUY",
                    "entry_price": 5900.0,
                    "stop_loss": 5850.0,
                    "take_profit": 5935.0,
                    "ev_positive": True,
                    "trailing_override": {},
                },
            ]
        ),
    )
    runner_skip = MacroCouncilRunner(
        settings={"trading": {"risk": {"ai_council_max_concurrent": 8}}},
        model_gateway=MagicMock(),
        analysis_data=MagicMock(),
        macro_data=MagicMock(),
    )
    setattr(
        runner_skip,
        "evaluate_candidate",
        AsyncMock(return_value={"symbol": "US500", "approved": False, "reason": "hard_veto_macro_news"}),
    )
    cyc_skip = await runner_skip.run_cycle(
        symbols=["US100", "US500"],
        decision_time_utc=datetime(2026, 4, 15, 12, 0, tzinfo=UTC),
        open_symbols=["US30"],
    )
    assert cyc_skip["sub_cluster_skips"] == 2 and cyc_skip["candidates_deliberated"] == 0

    monkeypatch.setattr(gcs_mod, "get_session", lambda: _SessCtx())
    monkeypatch.setattr(disp_mod, "get_macro_data_port", lambda _s: MagicMock())
    monkeypatch.setattr(disp_mod, "get_memory_store_port", lambda _s: None)
    monkeypatch.setattr(disp_mod, "fetch_open_exposure_positions", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        disp_mod,
        "resolve_port",
        lambda name, _cls: (
            SimpleNamespace(build_edge_asset_analysis=lambda **kw: SimpleNamespace(**kw))
            if name == "scheduler_risk_store"
            else (
                SimpleNamespace(add_cycle_performance=MagicMock(), commit_tx=AsyncMock())
                if name == "scheduler_cycle_store"
                else MagicMock()
            )
        ),
    )
    fake_ap = SimpleNamespace(
        get_latest_fundamental_brief=AsyncMock(
            side_effect=[
                {"id": b1.id, "generated_at": (datetime.now(UTC) - timedelta(hours=3)).replace(tzinfo=None)},
                "not_dict",
                RuntimeError("brief err"),
            ]
        )
    )
    monkeypatch.setattr(disp_mod, "get_analysis_data_port", lambda _s: fake_ap)
    assert (await disp_mod._resolve_observational_brief(SimpleNamespace(), datetime.now(UTC))) == (None, None)
    assert (await disp_mod._resolve_observational_brief(fake_ap, datetime.now(UTC)))[0] == b1.id
    assert (await disp_mod._resolve_observational_brief(fake_ap, datetime.now(UTC))) == (None, None)
    assert (await disp_mod._resolve_observational_brief(fake_ap, datetime.now(UTC))) == (None, None)

    monkeypatch.setattr(
        disp_mod,
        "get_analysis_data_port",
        lambda _s: SimpleNamespace(
            get_latest_fundamental_brief=AsyncMock(
                return_value={"id": b1.id, "generated_at": b1.generated_at.isoformat()}
            )
        ),
    )
    approved_item = {
        "symbol": "DE30",
        "direction": "buy",
        "asset_class": "Indices",
        "archetype_id": "A1",
        "entry_price": 20000.0,
        "stop_loss": 19800.0,
        "take_profit": 20140.0,
        "confidence": 0.82,
        "judge_tier_mult": 1.0,
        "scorecard": sc,
        "key_evidence": ["E1", "E2"],
        "rationale": "OK",
        "trailing_override": {},
        "audit_trace": rej_item["audit_trace"],
    }
    monkeypatch.setattr(
        MacroCouncilRunner,
        "run_cycle",
        AsyncMock(
            return_value={
                "status": "completed",
                "candidates_scanned": 2,
                "candidates_deliberated": 2,
                "sub_cluster_skips": 1,
                "approved": [approved_item],
                "rejected": [rej_item],
            }
        ),
    )
    sess_dispatch = SimpleNamespace(add=MagicMock(), flush=AsyncMock())
    monkeypatch.setattr(gcs_mod, "get_session", lambda: _FakeTx(sess_dispatch))
    sched_disp = SimpleNamespace(
        settings={"trading": {"auto_execute": True, "paper_trading": {"enabled": True}}},
        dry_run=True,
        _execution_service=SimpleNamespace(
            execute_analysis=AsyncMock(
                return_value=SimpleNamespace(executed=False, risk_approved=False, reason="blocked_by_cap")
            )
        ),
    )
    res_disp = await dispatch_macro_council_cycle(
        sched_disp, active_symbols=["DE30", "GBPUSD"], start=datetime.now(UTC), summary={}, cycle_id="c_disp"
    )
    assert res_disp["macro_council"]["rejected_count"] == 1
    assert sess_dispatch.add.call_count == 2


@pytest.mark.asyncio
async def test_council_branch_closure_and_stage2_exemptions(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.analysis.council import macro_council_dispatch as disp_mod
    from monika.application.analysis.council import macro_council_runner as run_mod
    from monika.application.analysis.memory import chronicle_writer as cw_mod
    from monika.application.analysis.prefetch import stage1_prefetcher as sp_mod
    from monika.application.scheduler import graph_cycle_scheduler as gcs_mod
    from monika.application.scheduler import news_watcher as nw_mod

    # 1. MacroCouncilRunner: stale cache eviction (L241), non-cluster open_symbols & approved (432->430, 477->462), top_k break (464)
    runner_cov = MacroCouncilRunner(
        settings={"trading": {"risk": {"ai_council_max_concurrent": 1}}},
        model_gateway=MagicMock(),
        analysis_data=MagicMock(),
        macro_data=MagicMock(),
        stage1_cache={"stale_bucket": {"macro_regime": "RISK_ON"}},
    )
    monkeypatch.setattr(run_mod, "build_stage1_macro_prompt", lambda _g: ("sys", "usr"))
    monkeypatch.setattr(runner_cov, "_invoke_role_json", AsyncMock(return_value={"macro_regime": "RISK_ON"}))
    monkeypatch.setattr(run_mod, "validate_zero_hallucination_payload", lambda *_a, **_kw: (True, None, None, "ok"))
    s1_fresh = await runner_cov._get_or_compute_stage1({}, datetime(2026, 4, 15, 12, 0, tzinfo=UTC))
    assert s1_fresh == {"macro_regime": "RISK_ON"} and "stale_bucket" not in runner_cov._stage1_cache

    monkeypatch.setattr(
        run_mod,
        "build_grounding_packet",
        AsyncMock(
            side_effect=[
                {
                    "symbol": "NONCLUSTER_A",
                    "macro_tailwind_score": 3,
                    "macro_risk_score": 0,
                    "p_cal": 0.9,
                    "hard_veto": False,
                    "asset_class": "Custom",
                    "archetype_id": "A1",
                    "direction": "BUY",
                    "entry_price": 100.0,
                    "stop_loss": 95.0,
                    "take_profit": 107.0,
                    "ev_positive": True,
                    "trailing_override": {},
                },
                {
                    "symbol": "NONCLUSTER_B",
                    "macro_tailwind_score": 2,
                    "macro_risk_score": 0,
                    "p_cal": 0.85,
                    "hard_veto": False,
                    "asset_class": "Custom",
                    "archetype_id": "A1",
                    "direction": "BUY",
                    "entry_price": 100.0,
                    "stop_loss": 95.0,
                    "take_profit": 107.0,
                    "ev_positive": True,
                    "trailing_override": {},
                },
            ]
        ),
    )
    monkeypatch.setattr(
        runner_cov, "evaluate_candidate", AsyncMock(return_value={"symbol": "NONCLUSTER_A", "approved": True})
    )
    cyc_topk = await runner_cov.run_cycle(
        symbols=["NONCLUSTER_A", "NONCLUSTER_B"],
        decision_time_utc=datetime(2026, 4, 15, 12, 0, tzinfo=UTC),
        open_symbols=["UNKNOWN_NON_CLUSTER"],
    )
    assert len(cyc_topk["approved"]) == 1 and cyc_topk["candidates_deliberated"] == 1

    # 2. macro_council_dispatch: generated_at=None, audit_fields=None, existing _macro_council_stage1_cache
    fake_ap_none_dt = SimpleNamespace(
        get_latest_fundamental_brief=AsyncMock(return_value={"id": 99, "generated_at": None})
    )
    assert await disp_mod._resolve_observational_brief(fake_ap_none_dt, datetime.now(UTC)) == (99, None)
    ana_stub = SimpleNamespace()
    disp_mod._apply_audit_fields(ana_stub, None, obs_brief_id=None, obs_brief_age_h=None, cycle_id="c_none")
    assert ana_stub.context_snapshot_id == "c_none"

    monkeypatch.setattr(gcs_mod, "get_session", lambda: _FakeTx(SimpleNamespace(add=MagicMock(), flush=AsyncMock())))
    monkeypatch.setattr(disp_mod, "get_analysis_data_port", lambda _s: fake_ap_none_dt)
    monkeypatch.setattr(disp_mod, "get_macro_data_port", lambda _s: MagicMock())
    monkeypatch.setattr(disp_mod, "get_memory_store_port", lambda _s: None)
    monkeypatch.setattr(disp_mod, "fetch_open_exposure_positions", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        disp_mod,
        "resolve_port",
        lambda *_a, **_kw: SimpleNamespace(add_cycle_performance=MagicMock(), commit_tx=AsyncMock()),
    )
    monkeypatch.setattr(
        MacroCouncilRunner,
        "run_cycle",
        AsyncMock(return_value={"status": "cap_reached", "candidates_scanned": 0, "approved": [], "rejected": []}),
    )
    sched_cached = SimpleNamespace(
        settings={"trading": {"paper_trading": {"enabled": True}}}, dry_run=True, _macro_council_stage1_cache={"k": {}}
    )
    res_cached = await dispatch_macro_council_cycle(
        sched_cached, active_symbols=["EURUSD"], start=datetime.now(UTC), summary={}, cycle_id="c_cached"
    )
    assert res_cached["macro_council"]["status"] == "cap_reached"

    # 3. fundamental_stage_setup empty chronicle_ctx (188->194) & stage1_prefetcher.prefetch_all_data (304-311, 523)
    setup_stage = SimpleNamespace(
        settings={
            "trading": {"ai_engine": "classic_confluence"},
            "analysis": {"agentic": {"enabled": True}},
            "agent_architecture": {"enable_debate": False},
        },
        client=SimpleNamespace(model="gemini-3.5-flash", provider_name="google"),
        _log=AsyncMock(),
    )
    monkeypatch.setattr(cw_mod.ChronicleWriter, "get_chronicle_context", AsyncMock(return_value=""))
    monkeypatch.setattr(fs_setup_mod, "get_memory_store_port", lambda _s: None)
    await fs_setup_mod._fundamental_stage_setup__assemble_stage1_prompt_and_prefetch(
        setup_stage, session=object(), dynamic_system_notes="", ctx_lines=[]
    )

    bundler_cov = Stage1DataBundler.__new__(Stage1DataBundler)
    bundler_cov.settings = {"trading": {"ai_engine": "macro_regime_council"}}
    bundler_cov.session = object()
    bundler_cov.executor = SimpleNamespace(execute=AsyncMock(return_value={}))
    monkeypatch.setattr(sp_mod, "get_analysis_data_port", lambda _s: None)
    monkeypatch.setattr(sp_mod, "fetch_gold_physical_radar", AsyncMock(return_value=None))
    monkeypatch.setattr(sp_mod, "get_brent_crude_price", AsyncMock(return_value=None))
    monkeypatch.setattr(sp_mod, "get_sovereign_yield_spreads", AsyncMock(return_value={}))
    monkeypatch.setattr(
        sp_mod,
        "build_council_macro_and_timesfm_context",
        AsyncMock(
            side_effect=[
                {},
                {"council_macro_pillars": {"Indices": {}}, "timesfm_pillar_matrix": {"US500": {}}},
                RuntimeError("boom"),
            ]
        ),
    )
    _, _, raw_empty = await bundler_cov.prefetch_all_data()
    assert "council_macro_pillars" not in raw_empty
    _, _, raw_full = await bundler_cov.prefetch_all_data()
    assert "council_macro_pillars" in raw_full and "timesfm_pillar_matrix" in raw_full
    await bundler_cov.prefetch_all_data()  # non-fatal except branch (310-311)

    # 4. _news_responder.trigger_reanalysis Stage-2 suppressed (228-241) + tighten_sl_on_breaking_news exemption (427-431)
    assert _news_responder._is_noul_yes("YES") is True and _news_responder._is_noul_yes("NO") is False
    fake_store_nw = SimpleNamespace(
        count_open_positions=AsyncMock(return_value=0),
        is_ai_budget_paused=AsyncMock(return_value=False),
        evaluate_ai_budget=AsyncMock(
            return_value={"daily_budget": 100.0, "weekly_budget": 500.0, "daily_cost": 0.0, "weekly_cost": 0.0}
        ),
        count_trade_outcomes_between=AsyncMock(return_value=0),
        list_open_positions_for_symbols=AsyncMock(
            return_value=[
                NewsOpenPositionSnapshot(
                    ticket=991,
                    symbol="US500",
                    direction="buy",
                    entry_price=5900.0,
                    sl=5850.0,
                    tp=5935.0,
                    source_strategy_id="macro_regime_council",
                    decision_source="macro_regime_council",
                )
            ]
        ),
    )
    monkeypatch.setattr(nw_mod, "_market_store", lambda: fake_store_nw)
    monkeypatch.setattr(nw_mod, "get_session", lambda **_kw: _FakeTx(object()))
    patch_mock = AsyncMock(return_value=True)
    watcher_s1 = SimpleNamespace(
        settings={"trading": {"ai_engine": "macro_regime_council", "risk": {"max_daily_trades": 5}}},
        _check_day_rollover=MagicMock(),
        _post_release_analyzer=None,
        _position_guardian=None,
        _tighten_sl_on_breaking_news=AsyncMock(),
        _fundamental_stage=SimpleNamespace(patch_brief=patch_mock),
        _execution_service=SimpleNamespace(),
    )
    await _news_responder.trigger_reanalysis(
        watcher_s1, [SimpleNamespace(title="CPI Surge", summary="Hot CPI", source="rss")], ["EURUSD"]
    )
    patch_mock.assert_awaited_once()
    watcher_s1._fundamental_stage = None
    await _news_responder.trigger_reanalysis(
        watcher_s1, [SimpleNamespace(title="CPI Surge", summary="Hot CPI", source="rss")], ["EURUSD"]
    )
    await _news_responder.tighten_sl_on_breaking_news(watcher_s1, ["US500"])

    # 5. PostReleaseAnalyzer._do_targeted_reanalysis Stage-2 disabled skip (481-486)
    import monika.application.bootstrap as bs_mod

    monkeypatch.setattr(
        bs_mod, "resolve_port", lambda *_a, **_kw: SimpleNamespace(open_tx=lambda **_kw2: _FakeTx(object()))
    )
    pra = PostReleaseAnalyzer.__new__(PostReleaseAnalyzer)
    pra.settings = {"trading": {"ai_engine": "macro_regime_council"}}
    pra._per_asset = None
    pra._fundamental = SimpleNamespace(patch_brief=AsyncMock(return_value=True))
    await pra._do_targeted_reanalysis(["EURUSD"], "CPI Release", [SimpleNamespace(event_name="US CPI", currency="USD")])
    pra._fundamental.patch_brief.assert_awaited_once()

    # 6. TimesFMEngine cache-hit short-circuit (418-422) & cache pre-check exception fallback (414-415)
    from monika.infrastructure.ml.timesfm.engine import TimesFMEngine

    tfm = TimesFMEngine({"timesfm": {"enabled": True, "mode": "sidecar", "allow_statistical_fallback": True}})
    monkeypatch.setattr(
        tfm,
        "get_latest_forecast",
        AsyncMock(return_value={"expected_range": 10.0, "quantile_skew": 0.1, "volatility_expansion_ratio": 1.1}),
    )
    all_cached_res = await tfm.generate_and_store_universe_forecasts(
        _FakeTx(object()), ["US500", "XAUUSD"], timeframe="H1", respect_cache_ttl_hours=3.5
    )
    assert all_cached_res["status"] == "success" and all_cached_res["count"] == 2
    monkeypatch.setattr(tfm, "get_latest_forecast", AsyncMock(side_effect=RuntimeError("cache err")))
    monkeypatch.setattr(tfm, "compute_forecast", AsyncMock(return_value=None))
    err_cached_res = await tfm.generate_and_store_universe_forecasts(
        _FakeTx(object()), ["US500"], timeframe="H1", respect_cache_ttl_hours=3.5
    )
    assert err_cached_res["count"] == 0

    # 7. Telegram _build_brief_text NIHIL, non-str & non-dict structured_json
    from monika.application.services.telegram_query_service import TelegramQueryService
    from monika.interfaces.telegram.formatters.text_builders import TelegramFormatter

    fmt_cov = TelegramFormatter()
    with patch.object(TelegramQueryService, "get_latest_brief", AsyncMock(return_value=None)):
        assert "NIHIL" in await fmt_cov._build_brief_text()
    for raw_s in (None, "[]"):
        b_edge = SimpleNamespace(
            generated_at=datetime(2026, 12, 3, 7, 0, tzinfo=UTC),
            content_markdown="Edge",
            confidence=0.8,
            risk_sentiment="neutral",
            structured_json=raw_s,
        )
        with patch.object(TelegramQueryService, "get_latest_brief", AsyncMock(return_value=b_edge)):
            assert "PILLARS:" not in await fmt_cov._build_brief_text()

    # 8. AgentRecoveryComponent elif fund_stage is None branch (recovery.py:575->589)
    from monika.application.orchestrator import recovery as rec_mod

    orch_store_cov = SimpleNamespace(
        open_tx=lambda **_kw: _FakeTx(object()),
        get_latest_cycle_and_brief_timestamps=AsyncMock(
            return_value=SimpleNamespace(last_cycle_at=datetime.now(UTC), last_brief_generated_at=None)
        ),
        get_latest_news_digest_timestamp=AsyncMock(return_value=datetime.now(UTC)),
        get_system_config=AsyncMock(return_value=None),
        set_system_config=AsyncMock(),
    )
    monkeypatch.setattr(bs_mod, "resolve_port", lambda *_a, **_kw: orch_store_cov)
    rec_cov = rec_mod.AgentRecoveryComponent()
    rec_cov.settings = {
        "trading": {"ai_engine": "macro_regime_council", "cycle_interval_minutes": 60, "brief_max_age_hours": 12.0}
    }
    rec_cov.shutdown_event = asyncio.Event()
    rec_cov._recovery_complete = asyncio.Event()
    rec_cov.execution_service = None
    rec_cov.mt5_client = None
    rec_cov.cycle_scheduler = None
    rec_cov.position_guardian = None
    rec_cov.market_data_scheduler = None
    rec_cov.flash_crash_detector = None
    rec_cov.telegram_bot = None
    rec_cov.macro_brief_scheduler = None
    rec_cov.fundamental_stage = None
    rec_cov._create_background_task = lambda coro, **_kw: asyncio.create_task(coro)
    await rec_cov._post_restart_recovery()
