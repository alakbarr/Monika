"""Comprehensive regression and branch-coverage tests for AI/LLM edge and pipeline integrity upgrades."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import monika.core.primitives.clock as clock
from monika.application.analysis.calculators.confluence_direction_scorer import build_direction_confluence_scorer
from monika.application.analysis.debate.deterministic_risk import (
    _resolve_conservative_position_cap,
    analyze_risk_conservative,
)
from monika.application.analysis.debate.investment_judge import (
    _extract_active_rebuttal,
    _resolve_brier_score,
)
from monika.application.analysis.memory.layered_memory import LayeredMemoryManager
from monika.application.analysis.memory.progressive_loader import ProgressiveMemoryLoader
from monika.application.analysis.tools.domain.sentiment_handlers import SentimentToolHandlers
from monika.application.analysis.tools.mixins.submission_factor_validator import SubmissionFactorValidator
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.validation.data_validator import DEFAULT_IND_AGE, validate_data_freshness
from monika.core.risk.quant_scorecard import (
    attach_quant_scorecard,
    extract_confluence_factors,
    extract_quant_scorecard,
)
from monika.domain.execution.market_friction import (
    ASSET_FRICTION_PROFILE,
    MarketFrictionModel,
)
from monika.domain.market.session_info import (
    ASIA_SESSION_SYMBOLS,
    METALS_SESSION_SYMBOLS,
    is_symbol_eligible_outside_active_hours,
)
from monika.domain.risk.evaluators.market_checks import RiskMarketChecks
from monika.infrastructure.providers.gemini.auth_cooldown import is_transient_error


def test_quant_scorecard_preserves_ai_confluence_factors_and_extracts_cleanly() -> None:
    assert extract_confluence_factors(None) == []
    assert extract_confluence_factors("") == []
    assert extract_confluence_factors("{bad_json") == []
    assert extract_confluence_factors("123") == []
    assert extract_confluence_factors(["d1_trend", 42, "near_fvg"]) == ["d1_trend", "near_fvg"]
    assert extract_confluence_factors({"factors": ["session_prime", None]}) == ["session_prime"]
    assert extract_confluence_factors({"factors": "not_a_list"}) == []
    assert extract_confluence_factors({"quant_scorecard": {"valid": True}}) == []

    ai_row = SimpleNamespace(confluence_factors_json=json.dumps(["d1_trend", "near_fvg"]))
    sc = {"valid": True, "strategy_id": "asia_brk_metals", "confidence": 0.85, "rr_ratio": 1.8}
    attach_quant_scorecard(ai_row, sc)
    assert extract_quant_scorecard(ai_row) == sc
    assert extract_confluence_factors(ai_row.confluence_factors_json) == ["d1_trend", "near_fvg"]

    # Empty analysis preserves exact single-key dict shape
    quant_only = SimpleNamespace(confluence_factors_json=None)
    attach_quant_scorecard(quant_only, sc)
    assert json.loads(quant_only.confluence_factors_json) == {"quant_scorecard": sc}


def test_gemini_403_project_unavailable_is_not_transient() -> None:
    err = RuntimeError("HTTP 403 PERMISSION_DENIED: see https://ai.google.dev/docs#project-unavailable")
    assert is_transient_error(err) is False


@pytest.mark.asyncio
async def test_sentiment_handlers_checks_binance_cache_and_crypto_live_fallback() -> None:
    handlers = SentimentToolHandlers()
    seen_keys: list[str] = []
    now_iso = datetime.now(UTC).isoformat()

    class _FakeMarketStore:
        async def get_system_config_value(self, key: str, tx: Any = None) -> str | None:
            seen_keys.append(key)
            if key == "binance_sentiment_latest":
                return json.dumps({"timestamp": now_iso, "source": "binance", "ratios": {"BTCUSD": {"long_pct": 52.0}}})
            return None

    class _EmptyMarketStore:
        async def get_system_config_value(self, key: str, tx: Any = None) -> str | None:
            return None

    fake_fetcher = SimpleNamespace(fetch=AsyncMock(return_value={"source": "binance_live"}))
    fake_runtime = SimpleNamespace(create_data_fetcher=MagicMock(return_value=fake_fetcher))

    def _resolve_cached(name: str, _iface: Any) -> Any:
        return _FakeMarketStore() if name == "tool_market_store" else fake_runtime

    def _resolve_live(name: str, _iface: Any) -> Any:
        return _EmptyMarketStore() if name == "tool_market_store" else fake_runtime

    with patch("monika.application.bootstrap.resolve_port", side_effect=_resolve_cached):
        res_btc = await handlers.get_retail_sentiment(symbol="BTCUSD", session=object())
        assert res_btc["long_pct"] == 52.0
        assert "binance_sentiment_latest" in seen_keys

    with patch("monika.application.bootstrap.resolve_port", side_effect=_resolve_live):
        res_sol = await handlers.get_retail_sentiment(symbol="SOLUSD", session=object())
        assert res_sol["source"] == "binance_live"
        fake_runtime.create_data_fetcher.assert_called_once()
        assert fake_runtime.create_data_fetcher.call_args[0][0] == "binance_sentiment"


def test_investment_judge_brier_zero_and_nested_rebuttal_unwrapping() -> None:
    assert _resolve_brier_score({"bull_brier_score": 0.0, "bull_brier": 0.2}, "bull_brier_score", "bull_brier") == 0.0
    assert _resolve_brier_score({"bull_brier_score": None, "bull_brier": 0.0}, "bull_brier_score", "bull_brier") == 0.0
    assert _resolve_brier_score({"bull_brier_score": True}, "bull_brier_score", "bull_brier") == 0.25
    assert _resolve_brier_score({"bull_brier_score": "bad"}, "bull_brier_score", "bull_brier") == 0.25
    assert _resolve_brier_score({"bull_brier_score": -0.1}, "bull_brier_score", "bull_brier") == 0.25
    assert _resolve_brier_score({"bull_brier_score": float("nan")}, "bull_brier_score", "bull_brier") == 0.25
    assert _resolve_brier_score({}, "bull_brier_score", "bull_brier") == 0.25

    assert _extract_active_rebuttal(None, is_sell=False) is None
    assert _extract_active_rebuttal({}, is_sell=True) is None
    nested = {"bull_rebuttal": {"rebuttal_strength": 8}, "bear_rebuttal": {"rebuttal_strength": 9}}
    assert _extract_active_rebuttal(nested, is_sell=False) == {"rebuttal_strength": 8}
    assert _extract_active_rebuttal(nested, is_sell=True) == {"rebuttal_strength": 9}
    flat = {"rebuttal_strength": 7}
    assert _extract_active_rebuttal(flat, is_sell=False) == flat


def test_deterministic_conservative_risk_dynamic_capacity_and_fail_closed() -> None:
    # Backward-compatible default when max_concurrent_positions is omitted
    assert _resolve_conservative_position_cap({}, {}) == 3
    assert analyze_risk_conservative({"actual_risk_state": {"open_positions": 3}})["veto_trade"] is True

    # Dynamic scaling when max_concurrent_positions is supplied
    assert _resolve_conservative_position_cap({"max_concurrent_positions": 5}, {}) == 4
    assert _resolve_conservative_position_cap({}, {"max_concurrent_positions": 12}) == 10
    assert _resolve_conservative_position_cap({"max_concurrent_positions": 2}, {}) == 2
    assert (
        analyze_risk_conservative({"actual_risk_state": {"open_positions": 3, "max_concurrent_positions": 5}})[
            "veto_trade"
        ]
        is False
    )
    assert (
        analyze_risk_conservative({"actual_risk_state": {"open_positions": 4, "max_concurrent_positions": 5}})[
            "veto_trade"
        ]
        is True
    )

    # Strict fail-closed on invalid / halted capacity
    for bad in (None, False, True, "abc", 0, -2, 0.5, float("nan"), float("inf")):
        assert _resolve_conservative_position_cap({"max_concurrent_positions": bad}, {}) is None
        res = analyze_risk_conservative({"actual_risk_state": {"open_positions": 0, "max_concurrent_positions": bad}})
        assert res["veto_trade"] is True
        assert res["recommended_multiplier"] == 0.0


def test_session_info_outside_active_hours_ssot() -> None:
    assert "GBPJPY" in ASIA_SESSION_SYMBOLS and "EURJPY" in ASIA_SESSION_SYMBOLS and "JP225" in ASIA_SESSION_SYMBOLS
    assert "XAUUSD" in METALS_SESSION_SYMBOLS and "XAGUSD" in METALS_SESSION_SYMBOLS
    assert is_symbol_eligible_outside_active_hours("", 3) is False
    assert is_symbol_eligible_outside_active_hours("XAUUSD", 23) is True
    assert is_symbol_eligible_outside_active_hours("GBPJPY", 3) is True
    assert is_symbol_eligible_outside_active_hours("GBPJPY", 22) is False
    assert is_symbol_eligible_outside_active_hours("BTCUSD", 22) is True
    assert is_symbol_eligible_outside_active_hours("EURUSD", 3) is False


def test_market_friction_new_profiles_and_atr_scaled_volatility_spread() -> None:
    for sym in ("US30", "UK100", "JP225", "GBPAUD", "AUDJPY"):
        assert sym in ASSET_FRICTION_PROFILE
        assert ASSET_FRICTION_PROFILE[sym]["spread_pips"] > 0

    # Normal ATR-scaled behavior
    assert MarketFrictionModel.volatility_spread_multiplier(101.0, 100.0, 0.01, atr_pips=40.0) > 1.0
    assert MarketFrictionModel.volatility_spread_multiplier(100.5, 100.0, 0.01, atr_pips=40.0) == 1.0
    # Fail-safe guards on invalid inputs
    assert MarketFrictionModel.volatility_spread_multiplier(float("nan"), 100.0, 0.01) == 1.0
    assert MarketFrictionModel.volatility_spread_multiplier(100.0, 101.0, 0.01) == 1.0
    assert MarketFrictionModel.volatility_spread_multiplier(101.0, 100.0, 0.0) == 1.0
    assert MarketFrictionModel.volatility_spread_multiplier(101.0, 100.0, 0.01, atr_pips=-5.0) > 1.0

    # OutcomeEvaluator forwards atr_pips
    ev = OutcomeEvaluator(settings={}, apply_costs=True)
    bar = SimpleNamespace(high=101.0, low=100.0)
    assert ev._get_volatility_spread_multiplier(bar, 0.01, atr_pips=100.0) == 1.0
    assert ev._get_volatility_spread_multiplier(bar, 0.01, atr_pips=20.0) > 1.0


def test_confluence_direction_scorer_rsi_sweet_spot_london_prime_ote_as_of_and_prehoc_isolation() -> None:
    base_kwargs: dict[str, Any] = {
        "sweep_result": {},
        "quant_signals": [],
        "rsi_val": 64.0,
        "as_of": datetime(2026, 6, 10, 9, 0, 0),  # Naive London Prime Open
        "h4_breaks": [{"direction": "bullish"}],
        "d1_breaks": [{"direction": "bullish"}],
        "atr_val": 0.0050,
        "fvgs": [{"direction": "bullish", "gap_low": 1.1000, "gap_high": 1.1020}],
        "obs": [],
        "sr_zones": [],
        "recent_swings": [
            {"type": "high", "price": 1.1100, "timestamp": datetime(2026, 6, 8, 8, 0, tzinfo=timezone.utc)},
            {"type": "low", "price": 1.0900, "timestamp": datetime(2026, 6, 7, 8, 0, tzinfo=timezone.utc)},
        ],
        "recent_h4_bars": [
            {"high": 1.105, "low": 1.098, "close": 1.104, "volume": 200},
            {"high": 1.102, "low": 1.096, "close": 1.101, "volume": 100},
            {"high": 1.100, "low": 1.095, "close": 1.099, "volume": 100},
            {"high": 1.099, "low": 1.094, "close": 1.098, "volume": 100},
            {"high": 1.098, "low": 1.093, "close": 1.097, "volume": 100},
        ],
        "ema20_val": 1.1010,
        "ema50_val": 1.0990,
        "vix_row": None,
        "brief": None,
        "dxy_trend": None,
        "min_rr_ratio": 1.5,
        "intraday_min_sl_atr_mult": 1.0,
        "risk_cfg": {},
        "adr_ctx": None,
        "cot_alignment_val": None,
        "symbol": "EURUSD",
        "settings": {},
        "of_data": None,
        "pattern_row": None,
        "ws_eval_result": None,
        "specialist_biases": None,
    }

    # Pre-hoc gets RSI sweet spot (+1) + London Prime (+1) + combined zone+trend without double-counting
    prehoc_kwargs = {**base_kwargs, "recent_h4_bars": []}
    scorer_pre = build_direction_confluence_scorer(**prehoc_kwargs, confluence_factors=None, is_prehoc=True)
    score_pre, _, _ = scorer_pre("buy", 1.1010, None, None)

    # Post-hoc with explicit empty factors [] MUST NOT enter pre-hoc preview branch
    scorer_empty = build_direction_confluence_scorer(**prehoc_kwargs, confluence_factors=[], is_prehoc=False)
    score_empty, _, _ = scorer_empty("buy", 1.1010, None, None)
    assert score_pre > score_empty

    # Bearish RSI trend sweet spot (32..40) scores +1 on SELL
    sell_kwargs = {**base_kwargs, "rsi_val": 35.0, "as_of": datetime(2026, 6, 10, 18, 0, tzinfo=timezone.utc)}
    scorer_sell = build_direction_confluence_scorer(**sell_kwargs, confluence_factors=[], is_prehoc=False)
    scorer_sell_mid = build_direction_confluence_scorer(
        **{**sell_kwargs, "rsi_val": 31.0}, confluence_factors=[], is_prehoc=False
    )
    s_sweet, _, _ = scorer_sell("sell", 1.1010, None, None)
    s_gap, _, _ = scorer_sell_mid("sell", 1.1010, None, None)
    assert s_sweet == s_gap + 1


@pytest.mark.asyncio
async def test_submission_factor_validator_auto_pi_override_and_market_breakout() -> None:
    now_sim = datetime(2026, 6, 10, 9, 0, tzinfo=timezone.utc)

    store = SimpleNamespace(
        get_system_config_value=AsyncMock(
            return_value=json.dumps({"total_auto": 8, "computed_at": (now_sim - timedelta(minutes=10)).isoformat()})
        ),
        get_latest_cot_report=AsyncMock(return_value=SimpleNamespace(report_date=now_sim - timedelta(days=3))),
    )
    mixin = SubmissionFactorValidator(lambda: store)
    ctx = SimpleNamespace(session=object(), settings={})

    # 1. Valid 3-field override allows submission (no AUTO-PI ENFORCEMENT BLOCK)
    with clock.frozen_time(now_sim):
        errs_ok: list[str] = []
        await mixin.check_auto_priced_in(
            ctx,
            "EURUSD",
            "buy",
            {
                "priced_in_score": 4,
                "priced_in_override_justification": {
                    "override_reason": "Post-CPI liquidity sweep reclaimed H4 support",
                    "why_stage1_wrong": "Stage 1 predates NY open sweep",
                    "post_event_evidence": "M15 bullish engulfing above VWAP",
                },
            },
            errs_ok,
        )
        assert errs_ok == []

        # 2. Whitespace-only override field fails closed
        errs_bad: list[str] = []
        await mixin.check_auto_priced_in(
            ctx,
            "EURUSD",
            "buy",
            {
                "priced_in_score": 4,
                "priced_in_override_justification": {
                    "override_reason": "valid",
                    "why_stage1_wrong": "   ",
                    "post_event_evidence": "valid",
                },
            },
            errs_bad,
        )
        assert any("AUTO-PI ENFORCEMENT BLOCK" in e for e in errs_bad)

    # 3. Naive clock branch on check_auto_priced_in
    with patch(
        "monika.application.analysis.tools.mixins.submission_factor_validator.clock.get_simulated_now",
        return_value=datetime(2026, 6, 10, 9, 0),
    ):
        errs_naive: list[str] = []
        await mixin.check_auto_priced_in(ctx, "EURUSD", "buy", {"priced_in_score": 4}, errs_naive)
        assert any("AUTO-PI ENFORCEMENT BLOCK" in e for e in errs_naive)

    # 4. Actionable market bracket preserves breakout_expansion; limit/wait prunes it
    inp_market = {
        "decision": "buy",
        "adopted_bracket": "LONG_OPTION_A",
        "entry_condition": {"type": "market"},
        "confluence_factors": ["breakout_expansion", "d1_trend"],
    }
    mixin.normalize_semantic_factors("EURUSD", inp_market)
    assert "breakout_expansion" in inp_market["confluence_factors"]

    inp_limit = {
        "decision": "buy",
        "adopted_bracket": "LONG_OPTION_A",
        "entry_condition": {"type": "limit"},
        "confluence_factors": ["breakout_expansion", "d1_trend"],
    }
    mixin.normalize_semantic_factors("EURUSD", inp_limit)
    assert "breakout_expansion" not in inp_limit["confluence_factors"]


@pytest.mark.asyncio
async def test_data_validator_and_market_checks_settings_and_live_as_of_safety() -> None:
    assert "M15" in DEFAULT_IND_AGE
    now_ref = datetime(2026, 6, 10, 10, 0, tzinfo=UTC)

    store = SimpleNamespace(
        get_latest_ohlcv_timestamp=AsyncMock(return_value=now_ref - timedelta(hours=5)),
        get_latest_indicator_timestamp=AsyncMock(return_value=now_ref - timedelta(hours=5)),
        get_macro_freshness_timestamps=AsyncMock(
            return_value=SimpleNamespace(
                latest_news=now_ref - timedelta(hours=1),
                latest_calendar=now_ref - timedelta(hours=1),
                latest_vix=now_ref.date(),
                latest_yield=now_ref.date(),
                latest_dxy=now_ref.date(),
                latest_cot=now_ref.date(),
                latest_fedwatch=now_ref - timedelta(hours=2),
            )
        ),
    )

    # Default H1 threshold is 3.0h -> 5h old fails; settings override to 6.0h -> passes!
    res_fail = await validate_data_freshness(
        object(), ["EURUSD"], ["H1"], store=store, as_of=now_ref.replace(tzinfo=None)
    )
    assert res_fail["ready"] is False

    custom_settings = {"data_quality": {"max_ohlcv_age_hours": {"H1": 6.0}, "max_indicator_age_hours": {"H1": 6.0}}}
    res_ok = await validate_data_freshness(
        object(), ["EURUSD"], ["H1"], store=store, settings=custom_settings, as_of=now_ref
    )
    assert res_ok["ready"] is True

    # market_checks: forwards settings always, forwards as_of ONLY under simulated clock (never live!)
    received: list[dict[str, Any]] = []

    async def _named_validator(
        session: Any, symbols: list[str], tfs: list[str], *, settings: Any = None, as_of: Any = None
    ) -> dict[str, Any]:
        received.append({"settings": settings, "as_of": as_of})
        return {"ready": True, "errors": []}

    checks = RiskMarketChecks(SimpleNamespace(settings=custom_settings))
    with patch("monika.domain.ports.get_default_data_freshness_validator", return_value=_named_validator):
        ok_live, _ = await checks.check_data_freshness(object(), "EURUSD", as_of=now_ref, is_backtest=False)
        assert ok_live is True
        assert received[-1]["settings"] == custom_settings
        assert received[-1]["as_of"] is None  # Live mode NEVER uses caller as_of

        with clock.frozen_time(now_ref):
            ok_sim, _ = await checks.check_data_freshness(object(), "EURUSD", as_of=now_ref, is_backtest=False)
            assert ok_sim is True
            assert received[-1]["as_of"] == now_ref

    # Non-inspectable callable falls back gracefully to 3-arg call
    class _WeirdCallable:
        async def __call__(self, session: Any, symbols: list[str], tfs: list[str]) -> dict[str, Any]:
            return {"ready": True, "errors": []}

    with (
        patch("monika.domain.ports.get_default_data_freshness_validator", return_value=_WeirdCallable()),
        patch("monika.domain.risk.evaluators.market_checks.inspect.signature", side_effect=ValueError("no sig")),
    ):
        ok_weird, _ = await checks.check_data_freshness(object(), "EURUSD", is_backtest=False)
        assert ok_weird is True


def test_progressive_loader_scores_validated_regime_and_session_playbooks(tmp_path: Path) -> None:
    loader = ProgressiveMemoryLoader(base_dir=tmp_path)
    loader.playbooks_dir.mkdir(parents=True, exist_ok=True)
    loader.crystallized_dir.mkdir(parents=True, exist_ok=True)

    # Alphabetically earlier unvalidated fade playbook vs later validated London trend playbook
    (loader.playbooks_dir / "aaa_eurusd_asian_fade.md").write_text(
        "---\nstatus: candidate\ntags: [asian, fade]\n---\nFade Asian range.", encoding="utf-8"
    )
    sub_dir = loader.playbooks_dir / "zzz_eurusd_london_trend"
    sub_dir.mkdir()
    (sub_dir / "SKILL.md").write_text(
        "---\nstatus: validated\ntags: [london, trend, breakout]\n---\nValidated London breakout.", encoding="utf-8"
    )

    picked = loader.get_level1_playbook("EURUSD", regime="trending breakout", session_label="London")
    assert picked is not None
    assert "Validated London breakout" in picked


@pytest.mark.asyncio
async def test_layered_memory_domain_slug_loop_and_resolved_reflections() -> None:
    lm = LayeredMemoryManager()
    calls: list[str] = []

    async def _fake_domain_lessons(dom: str, max_lessons: int = 3, session: Any = None) -> str:
        calls.append(dom)
        return "REGIME LESSON" if "__" in dom else ""

    fake_harness = SimpleNamespace(library=SimpleNamespace(format_domain_lessons_for_prompt_async=_fake_domain_lessons))
    fake_ana_port = SimpleNamespace(
        get_paper_trades=AsyncMock(return_value=[]),
        get_latest_pattern_screening=AsyncMock(return_value=None),
    )
    fake_mem_port = SimpleNamespace(
        get_candidate_lessons=AsyncMock(return_value=[]),
        get_recent_reflections=AsyncMock(
            return_value=[
                {"alpha_lesson": "Pending noise", "status": "pending", "resolved_at": None},
                {
                    "alpha_lesson": "Resolved gold lesson",
                    "status": "resolved",
                    "resolved_at": datetime.now(UTC) - timedelta(days=1),
                },
            ]
        ),
    )

    with (
        patch("monika.application.analysis.memory.layered_memory.get_analysis_data_port", return_value=fake_ana_port),
        patch("monika.application.analysis.memory.layered_memory.get_memory_store_port", return_value=fake_mem_port),
        patch("monika.application.analysis.recursive_harness.service.get_harness_service", return_value=fake_harness),
        patch.object(lm, "get_playbook_memory", new=AsyncMock(return_value="")),
    ):
        mem = await lm.get_symbol_memory(object(), "XAUUSD", regime="trending")
        assert "REGIME LESSON" in mem
        assert calls == ["XAUUSD__TRENDING"]

        top = await lm._get_top_lessons(object(), n=2)
        assert any("Resolved gold lesson" in item for item in top)
        assert not any("Pending noise" in item for item in top)

        # Regime=None fallback & empty domain lessons loop completion
        calls.clear()
        mem_no_reg = await lm.get_symbol_memory(object(), "EURUSD", regime="")
        assert calls == ["eurusd"]
        assert isinstance(mem_no_reg, str)

    # Explicit session_label + None playbook return path in get_playbook_memory
    with (
        patch(
            "monika.application.analysis.memory.progressive_loader.ProgressiveMemoryLoader.get_level1_playbook",
            return_value=None,
        ),
        patch(
            "monika.application.analysis.memory.playbook_lifecycle.PlaybookLifecycleFSM.get_status",
            return_value=None,
        ),
    ):
        assert await lm.get_playbook_memory("EURUSD", regime="trend", session_label="London") == ""


@pytest.mark.asyncio
async def test_fact_sheet_sorted_h4_timestamps_and_submission_naive_cot() -> None:
    from monika.application.analysis.debate.fact_sheet import build_fact_sheet

    ts_base = datetime(2026, 6, 10, 0, 0, tzinfo=timezone.utc)

    class _SortedH4Port:
        async def get_latest_indicator(self, *_a: Any, **_kw: Any) -> Any:
            return {"value_json": json.dumps({"atr": 0.01})}

        async def get_active_smc_zones(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {
                "fvg_zones": [{"direction": "bullish", "gap_low": 1.10, "gap_high": 1.11}],
                "order_blocks": [{"direction": "bullish", "price_low": 1.09, "price_high": 1.10}],
            }

        async def get_latest_fundamental_brief(self, *_a: Any, **_kw: Any) -> Any:
            return None

        async def get_closed_positions(self, *_a: Any, **_kw: Any) -> list[Any]:
            return []

        async def get_paper_trades(self, *_a: Any, **_kw: Any) -> list[Any]:
            return []

        async def get_ohlcv_bars(self, *_a: Any, **_kw: Any) -> list[dict[str, Any]]:
            # Intentionally out-of-order timestamps -> must sort ascending before 3-bar impulse
            return [
                {"timestamp": ts_base + timedelta(hours=12), "high": 1.13, "low": 1.11, "close": 1.125},
                {"timestamp": ts_base, "high": 1.10, "low": 1.09, "close": 1.095},
                {"timestamp": ts_base + timedelta(hours=8), "high": 1.12, "low": 1.10, "close": 1.115},
                {"timestamp": ts_base + timedelta(hours=4), "high": 1.11, "low": 1.095, "close": 1.105},
            ]

        async def resolve_chart_workspace_config(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {}

    ana = SimpleNamespace(
        symbol="EURUSD",
        decision="BUY",
        entry_zone=json.dumps({"price": 1.125}),
        price_at_analysis=1.125,
        stop_loss=1.110,
        take_profit=1.155,
        confluence_factors_json=json.dumps({"factors": ["d1_trend"], "quant_scorecard": {"valid": True}}),
        confluence_score=12,
        rationale="test",
        specialist_biases_json=None,
        generated_at=ts_base + timedelta(hours=12),
    )

    with (
        patch(
            "monika.application.analysis.debate.fact_sheet.get_analysis_data_port",
            return_value=_SortedH4Port(),
        ),
        patch("monika.application.analysis.debate.fact_sheet.get_macro_data_port", return_value=None),
        patch(
            "monika.application.services.order_flow_service.fetch_latest_order_flow",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "monika.application.analysis.grounding.market_grounding.MarketGroundingEngine.build_grounding_table",
            new=AsyncMock(return_value=""),
        ),
        patch(
            "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
            new=AsyncMock(return_value={}),
        ),
    ):
        fs = await build_fact_sheet(object(), ana)
        assert fs["h4_impulse_atr"] == pytest.approx(3.0)
        assert "FVG bullish" in fs["nearest_fvg"]
        assert "OB bullish" in fs["nearest_ob"]
        assert fs["confluence_factors"] == ["d1_trend"]

    # Naive simulated clock on COT check branch in SubmissionFactorValidator
    cot_store = SimpleNamespace(
        get_latest_cot_report=AsyncMock(return_value=SimpleNamespace(report_date=datetime(2026, 6, 8, 0, 0))),
        get_latest_vix_close=AsyncMock(return_value=15.0),
    )
    sfv = SubmissionFactorValidator(lambda: cot_store)
    ctx_cot = SimpleNamespace(session=object(), settings={})
    errs_cot: list[str] = []
    with patch(
        "monika.application.analysis.tools.mixins.submission_factor_validator.clock.get_simulated_now",
        return_value=datetime(2026, 6, 10, 9, 0),
    ):
        await sfv.validate_external_factor_claims(ctx_cot, "EURUSD", "buy", ["cot_aligned"], {}, errs_cot)
    assert errs_cot == []


@pytest.mark.asyncio
async def test_context_blocks_ascending_h4_impulse_sign_and_kaufman_er() -> None:
    from monika.application.analysis.stages.per_asset.context_blocks import (
        _context_blocks__build_stage2_context_blocks,
    )

    ts0 = datetime(2026, 6, 10, 0, 0, tzinfo=timezone.utc)

    class _AscPort:
        def __init__(self, bars_h4: list[dict[str, Any]], d1_close: float) -> None:
            self._bars_h4 = bars_h4
            self._d1_close = d1_close

        async def get_ohlcv_bars(self, sym: str, tf: str, limit: int = 20, as_of: Any = None) -> list[dict[str, Any]]:
            if tf == "D1":
                return [
                    {"high": 1.20, "low": 1.00, "close": 1.05},
                    {"high": 1.20, "low": 1.00, "close": 1.08},
                    {"high": 1.20, "low": 1.00, "close": 1.10},
                    {"high": 1.20, "low": 1.00, "close": 1.12},
                    {"high": 1.20, "low": 1.00, "close": self._d1_close},
                ]
            return self._bars_h4

        async def get_active_smc_zones(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {"order_blocks": []}

        async def get_recent_analyses(self, **_kw: Any) -> list[Any]:
            return []

        async def get_paper_trades(self, **_kw: Any) -> list[Any]:
            return []

        async def get_system_config(self, *_a: Any, **_kw: Any) -> Any:
            return None

    cb_stub = SimpleNamespace(
        settings={},
        _fetch_stage1_confidence=AsyncMock(return_value=0.75),
        _compute_final_threshold_note=AsyncMock(return_value="threshold=10"),
        _fetch_previous_analysis=AsyncMock(return_value=""),
        _get_performance_context=AsyncMock(return_value=""),
        _fetch_dynamic_micro_lessons=AsyncMock(return_value=""),
    )
    bull_h4 = [
        {"timestamp": ts0 + timedelta(hours=12), "high": 1.15, "low": 1.13, "close": 1.145},
        {"timestamp": ts0, "high": 1.10, "low": 1.08, "close": 1.090},
        {"timestamp": ts0 + timedelta(hours=4), "high": 1.12, "low": 1.10, "close": 1.110},
        {"timestamp": ts0 + timedelta(hours=8), "high": 1.13, "low": 1.11, "close": 1.125},
    ]
    flat_h4 = [
        {"high": 1.10, "low": 1.10, "close": 1.10},
        {"high": 1.10, "low": 1.10, "close": 1.10},
    ]
    single_h4 = [{"high": 1.10, "low": 1.09, "close": 1.095}]

    for bars_h4, d1_close, expected_snip in (
        (bull_h4, 1.18, "BULLISH_IMPULSE_BREAKOUT"),
        (bull_h4, 1.10, "STANDARD_INTRADAY_STRUCTURE"),
        (flat_h4, 1.10, "EQUILIBRIUM_VALUE_ZONE"),
        (flat_h4, 1.16, "UPPER_RANGE_ZONE"),
        (single_h4, 1.04, "LOWER_RANGE_ZONE"),
    ):
        with (
            patch(
                "monika.application.analysis.stages.per_asset.context_blocks.get_analysis_data_port",
                return_value=_AscPort(bars_h4, d1_close),
            ),
            patch("monika.application.analysis.stages.per_asset.context_blocks.get_macro_data_port", return_value=None),
            patch(
                "monika.application.analysis.stages.per_asset.context_blocks.get_memory_store_port", return_value=None
            ),
            patch(
                "monika.application.analytics.analysis_tracker.compute_dynamic_factor_weights",
                new=AsyncMock(return_value=""),
            ),
            patch(
                "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
                new=AsyncMock(return_value={}),
            ),
        ):
            blocks = await _context_blocks__build_stage2_context_blocks(
                cb_stub, object(), "EURUSD", None, ts0 + timedelta(hours=12), None, 0.75, ""
            )
            joined = "\n".join(txt for _, txt in blocks)
            assert expected_snip in joined
            assert "H4 Efficiency Ratio" in joined
            if expected_snip == "BULLISH_IMPULSE_BREAKOUT":
                assert "+2.75x ATR" in joined
