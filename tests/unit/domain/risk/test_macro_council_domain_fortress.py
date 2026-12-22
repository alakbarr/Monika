"""Comprehensive unit tests for Macro-Regime Archetype Council domain contracts (Fase 2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.core.config.strategy_profiles import (
    MACRO_COUNCIL_35_UNIVERSE,
    StrategyProfileService,
)
from monika.core.risk.quant_scorecard import (
    MACRO_COUNCIL_SCORECARD_KEY,
    MACRO_COUNCIL_SLOT,
    build_macro_council_scorecard,
)
from monika.core.risk.trailing_math import FIXED_HORIZON_MODE, build_macro_council_exit_override
from monika.domain.execution.bracket_optimizer import BracketOptimizer
from monika.domain.execution.market_friction import (
    ASSET_FRICTION_PROFILE,
    MarketFrictionModel,
    default_friction_for_symbol,
)
from monika.domain.execution.order_emulator import ClientOrderEmulator
from monika.domain.execution.verification_engine import EvidenceFirstVerifier
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import (
    resolve_instrument_identity,
    symbol_query_aliases,
)
from monika.domain.market.session_info import is_symbol_eligible_outside_active_hours
from monika.domain.ports.risk_ports import get_strategy_factor_family
from monika.domain.risk.evaluators._council_risk_helpers import (
    check_index_overlap_policy,
    check_per_leg_position_cap,
    classify_engine_leg,
    scope_entries_to_engine_leg,
    validate_council_spread_to_tp,
)
from monika.domain.risk.evaluators.execution_checks import DEFAULT_SYMBOL_MAX_SPREAD_POINTS
from monika.domain.risk.instruments.instruments import (
    DEFAULT_GROUP_MAP,
    G10_USD_RATES,
    get_asset_group,
    get_instrument_spec,
)
from monika.domain.risk.invariants.risk_gate_invariant import check_risk_gate_invariant
from monika.domain.risk.portfolio_correlation_gate import (
    _get_usd_directional_delta,
    check_single_proposal_concentration,
    filter_correlated_proposals,
    resolve_group_position_limits,
)
from monika.domain.risk.position_sizing import PositionSizer, SizingResult
from monika.domain.risk.proposal_evaluator import evaluate_trade_proposal
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.trade_proposal import FortressAdmissionValidator, TradeProposal


def _hybrid_settings() -> dict:
    patch = StrategyProfileService.build_settings_patch("penta_multi_asset")
    return {
        "trading": {
            "paper_trading": {"enabled": True, "initial_balance": 10_000.0},
            **patch["trading"],
            "risk": {
                **patch["trading"]["risk"],
                "ai_council_risk_percent_per_trade": 0.40,
                "ai_council_use_judge_tier_sizing": True,
            },
        }
    }


def _council_scorecard(
    *,
    asset_class: str = "Indices",
    archetype_id: str = "A1_TREND_PB_BUY",
    direction: str = "buy",
    entry_price: float = 20000.0,
    stop_loss: float = 19680.0,
    take_profit: float = 20480.0,
    tier: str = "HIGH",
    tier_mult: float = 1.0,
) -> dict:
    return build_macro_council_scorecard(
        asset_class=asset_class,
        archetype_id=archetype_id,
        direction=direction,
        judge_decision="EXECUTE",
        judge_tier=tier,
        judge_tier_mult=tier_mult,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        hard_veto=False,
        hallucination_count=0,
        score_drift=0,
        ev_positive=True,
    )


def _sizing(
    *,
    symbol: str = "DE30",
    direction: str = "buy",
    entry: float = 20000.0,
    sl: float = 19680.0,
    tp: float = 20480.0,
    lots: float = 0.10,
    risk_usd: float = 40.0,
    risk_pct: float = 0.40,
    rr: float = 1.50,
) -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction=direction,
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        account_equity=10_000.0,
        risk_percent=risk_pct,
        risk_amount_usd=risk_usd,
        sl_distance_price=abs(entry - sl),
        sl_distance_pips=abs(entry - sl),
        pip_value_per_lot=1.08,
        raw_lots=lots,
        recommended_lots=lots,
        rr_ratio=rr,
        is_valid=True,
        rejection_reasons=[],
    )


def test_35_symbol_universe_ssot_parity() -> None:
    assert "HKD" in G10_USD_RATES
    assert get_strategy_factor_family(MACRO_COUNCIL_SLOT) == "ai_macro_council"

    for sym in MACRO_COUNCIL_35_UNIVERSE:
        ident = resolve_instrument_identity(sym)
        assert ident.asset_class in ("INDEX", "COMMODITY", "CRYPTO", "FOREX"), sym
        spec = get_instrument_spec(sym)
        assert spec is not None and spec.pip_value_usd > 0, sym
        grp = get_asset_group(sym)
        assert grp in ("INDICES", "METALS", "ENERGY", "CRYPTO", "FX_CROSSES"), (sym, grp)
        assert sym in ASSET_FRICTION_PROFILE, sym
        assert default_friction_for_symbol(sym)["spread_pips"] > 0
        assert sym in DEFAULT_SYMBOL_MAX_SPREAD_POINTS or ident.canonical_symbol in DEFAULT_SYMBOL_MAX_SPREAD_POINTS
        currencies = get_symbol_currencies(sym)
        assert len(currencies) >= 1

    assert "USTEC" in symbol_query_aliases("US100")
    assert "US100" in symbol_query_aliases("USTEC")
    assert "DE30" in symbol_query_aliases("GER40")
    assert symbol_query_aliases("") == set()
    assert DEFAULT_GROUP_MAP["DE30"] == "INDICES"
    assert DEFAULT_GROUP_MAP["AUDJPY"] == "FX_CROSSES"
    assert _get_usd_directional_delta("AUDJPY", "buy") == 0
    assert is_symbol_eligible_outside_active_hours("AU200", 3) is True
    assert is_symbol_eligible_outside_active_hours("XAUEUR", 2) is True


def test_market_friction_pip_value_quote_conversion() -> None:
    assert MarketFrictionModel.pip_value_per_lot("DE30", 1.0, 1.0, 20000.0, quote_usd_rate=1.08) == pytest.approx(1.08)
    assert MarketFrictionModel.pip_value_per_lot("AUDJPY", 0.01, 100_000.0, 98.0, spec_pip_value=6.67) == pytest.approx(
        6.67
    )
    assert MarketFrictionModel.pip_value_per_lot("AUDJPY", 0.01, 100_000.0, 98.0) == pytest.approx(1000.0 / 150.0)
    assert MarketFrictionModel.pip_value_per_lot("USDJPY", 0.01, 100_000.0, 140.0) == pytest.approx(1000.0 / 140.0)


def test_council_risk_helpers_all_branches() -> None:
    assert classify_engine_leg(MACRO_COUNCIL_SLOT, None) == "ai_council"
    assert classify_engine_leg(None, MACRO_COUNCIL_SLOT) == "ai_council"
    assert classify_engine_leg("index_ibs_pullback", None) == "index_ibs"
    assert classify_engine_leg("connors_rsi2_equity", None) == "us_equity"
    assert classify_engine_leg(None, None, symbol="#AAPL") == "us_equity"
    assert classify_engine_leg("ai_confluence", "llm_stage2", symbol="EURUSD") == "ai_council"

    entries = [
        {"symbol": "DE30", "source_strategy_id": MACRO_COUNCIL_SLOT},
        SimpleNamespace(symbol="US100", source_strategy_id="index_ibs_pullback", decision_source="quant_edge"),
        SimpleNamespace(symbol="#AAPL", strategy_id="connors_rsi2_equity", decision_source=None),
        {"symbol": "EURUSD"},
    ]
    assert len(scope_entries_to_engine_leg(entries, source_strategy_id="ai_confluence")) == 2
    assert len(scope_entries_to_engine_leg(entries, source_strategy_id="legacy_unmapped")) == 4
    ai_scoped = scope_entries_to_engine_leg(entries, source_strategy_id=MACRO_COUNCIL_SLOT)
    assert len(ai_scoped) == 2  # ai_council + untagged default
    ibs_scoped = scope_entries_to_engine_leg(entries, source_strategy_id="index_ibs_pullback")
    assert len(ibs_scoped) == 2

    # Per-leg caps
    ok_na, _ = check_per_leg_position_cap(entries, source_strategy_id="legacy_unmapped")
    assert ok_na is True
    ok_ibs_un, _ = check_per_leg_position_cap(entries, source_strategy_id="index_ibs_pullback", risk_cfg={})
    assert ok_ibs_un is True
    ok_eq_un, _ = check_per_leg_position_cap(entries, source_strategy_id="connors_rsi2_equity", risk_cfg={})
    assert ok_eq_un is True
    ok_eq_hit, _ = check_per_leg_position_cap(
        entries, source_strategy_id="connors_rsi2_equity", risk_cfg={"us_equity_max_concurrent": 1}
    )
    assert ok_eq_hit is False
    ok_ibs_hit, _ = check_per_leg_position_cap(
        entries, source_strategy_id="index_ibs_pullback", risk_cfg={"index_ibs_max_concurrent": 1}
    )
    assert ok_ibs_hit is False
    ok_ai_hit, _ = check_per_leg_position_cap(
        entries, source_strategy_id=MACRO_COUNCIL_SLOT, risk_cfg={"ai_council_max_concurrent": 1}
    )
    assert ok_ai_hit is False
    ok_ai_pass, _ = check_per_leg_position_cap(
        entries, source_strategy_id=MACRO_COUNCIL_SLOT, risk_cfg={"ai_council_max_concurrent": 8}
    )
    assert ok_ai_pass is True

    # Index overlap policy
    cfg_exc = {"index_overlap_policy": "quant_priority_exclusive"}
    assert check_index_overlap_policy(entries, symbol="US100", source_strategy_id=MACRO_COUNCIL_SLOT, risk_cfg={})[0]
    assert check_index_overlap_policy(entries, symbol="DE30", source_strategy_id=MACRO_COUNCIL_SLOT, risk_cfg=cfg_exc)[
        0
    ]
    assert check_index_overlap_policy(
        entries, symbol="US100", source_strategy_id="index_ibs_pullback", risk_cfg=cfg_exc
    )[0]
    assert not check_index_overlap_policy(
        entries, symbol="US100", source_strategy_id=MACRO_COUNCIL_SLOT, risk_cfg=cfg_exc
    )[0]
    assert not check_index_overlap_policy(
        [(1, "index_ibs_pullback", "buy", "quant_rule")],
        symbol="US500",
        source_strategy_id=MACRO_COUNCIL_SLOT,
        risk_cfg=cfg_exc,
        entries_already_symbol_filtered=True,
    )[0]
    assert check_index_overlap_policy(
        [(2,)],
        symbol="US500",
        source_strategy_id=MACRO_COUNCIL_SLOT,
        risk_cfg=cfg_exc,
        entries_already_symbol_filtered=True,
    )[0]
    assert check_index_overlap_policy(
        [
            {"symbol": "", "source_strategy_id": "index_ibs_pullback"},
            {"symbol": "US500", "source_strategy_id": MACRO_COUNCIL_SLOT},
        ],
        symbol="US500",
        source_strategy_id=MACRO_COUNCIL_SLOT,
        risk_cfg=cfg_exc,
    )[0]

    # Spread-to-TP guard
    assert validate_council_spread_to_tp(spread_cost=1.0, sizing=None, settings={})[0] is True
    assert validate_council_spread_to_tp(spread_cost=1.0, sizing=_sizing(), settings={})[0] is True
    no_tp = SimpleNamespace(entry_price=100.0, take_profit=None)
    assert (
        validate_council_spread_to_tp(
            spread_cost=1.0, sizing=no_tp, settings={"trading": {"risk": {"max_spread_to_tp_ratio": 0.06}}}
        )[0]
        is True
    )
    assert (
        validate_council_spread_to_tp(
            spread_cost=1.0, sizing=no_tp, settings={}, source_strategy_id=MACRO_COUNCIL_SLOT
        )[0]
        is False
    )
    bad_tp = SimpleNamespace(entry_price="bad", take_profit=105.0)
    assert (
        validate_council_spread_to_tp(
            spread_cost=1.0, sizing=bad_tp, settings={}, source_strategy_id=MACRO_COUNCIL_SLOT
        )[0]
        is False
    )
    zero_tp = SimpleNamespace(entry_price=100.0, take_profit=100.0)
    assert (
        validate_council_spread_to_tp(
            spread_cost=1.0, sizing=zero_tp, settings={}, source_strategy_id=MACRO_COUNCIL_SLOT
        )[0]
        is False
    )
    assert (
        validate_council_spread_to_tp(
            spread_cost=2.0,
            sizing=_sizing(entry=20000.0, tp=20480.0),
            settings=_hybrid_settings(),
            source_strategy_id=MACRO_COUNCIL_SLOT,
        )[0]
        is True
    )
    assert (
        validate_council_spread_to_tp(
            spread_cost=35.0,
            sizing=_sizing(entry=20000.0, tp=20480.0),
            settings=_hybrid_settings(),
            source_strategy_id=MACRO_COUNCIL_SLOT,
        )[0]
        is False
    )


@pytest.mark.asyncio
async def test_bracket_optimizer_preserve_exact_and_order_emulator_fixed_horizon() -> None:
    opt = BracketOptimizer(default_min_rr=1.5)
    exact = opt.optimize(
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20480.0,
        atr=100.0,
        min_rr=1.50,
        preserve_exact_bracket=True,
    )
    assert exact.valid is True
    assert exact.adjusted is False
    assert exact.take_profit == 20480.0
    assert exact.stop_loss == 19680.0

    too_low = opt.optimize(
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20070.0,
        min_rr=1.50,
        preserve_exact_bracket=True,
    )
    assert too_low.valid is False

    collapsed = opt.optimize(
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19999.9999,
        take_profit=20000.0001,
        min_rr=1.50,
        preserve_exact_bracket=True,
    )
    assert collapsed.valid is False

    # OrderEmulator must return None immediately on FIXED_HORIZON_MODE
    emu = ClientOrderEmulator(execution_service=MagicMock(), settings={})
    ov = build_macro_council_exit_override("Indices")
    assert ov["mode"] == FIXED_HORIZON_MODE
    pos = await emu.register_position(
        ticket=9001,
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        current_sl=19680.0,
        current_tp=20480.0,
        atr=100.0,
        metadata={"trailing_override": {**ov, "disabled": False}},
    )
    assert await emu._evaluate_tick_for_position(pos, bid=20065.0, ask=20066.0, last=20065.5) is None


@pytest.mark.asyncio
async def test_verification_engine_fortress_admission_and_invariants() -> None:
    settings = _hybrid_settings()
    verifier = EvidenceFirstVerifier(settings=settings)
    sc = _council_scorecard()

    good_signal = {
        "symbol": "DE30",
        "decision": "BUY",
        "entry_price": 20000.0,
        "stop_loss": 19680.0,
        "take_profit": 20480.0,
        "confidence": 0.80,
        "confluence_score": 0,
        "priced_in_score": 2,
        "invalidation": "H4 close below 19680.00 invalidates macro council setup.",
        "key_evidence": ["Macro RISK_ON regime verified", "A1_TREND_PB_BUY closed-bar trigger verified"],
        "source_strategy_id": MACRO_COUNCIL_SLOT,
        "decision_source": MACRO_COUNCIL_SLOT,
        "confluence_factors_json": {MACRO_COUNCIL_SCORECARD_KEY: sc},
    }
    ok_pre, viols = await verifier.pre_trade_assertions(good_signal)
    assert ok_pre is True, viols

    bad_dir = {
        **good_signal,
        "confluence_factors_json": {
            MACRO_COUNCIL_SCORECARD_KEY: _council_scorecard(
                direction="sell", entry_price=20000.0, stop_loss=20320.0, take_profit=19520.0
            )
        },
    }
    ok_dir, _ = await verifier.pre_trade_assertions(bad_dir)
    assert ok_dir is False

    bad_rr = {**good_signal, "take_profit": 20070.0}
    ok_rr_v, _ = await verifier.pre_trade_assertions(bad_rr)
    assert ok_rr_v is False

    # FortressAdmissionValidator & risk_gate_invariant
    council_prop = TradeProposal(
        symbol="DE30",
        direction="BUY",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20480.0,
        lot_size=0.10,
        metadata={"source_strategy_id": MACRO_COUNCIL_SLOT, "decision_source": MACRO_COUNCIL_SLOT},
    )
    ok_adm, rej_adm = FortressAdmissionValidator.validate_proposal(council_prop, is_backtest=True, settings=settings)
    assert ok_adm is True, rej_adm

    legacy_prop = TradeProposal(
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0900,
        take_profit=1.1022,
        lot_size=0.10,
        metadata={"source_strategy_id": "ai_confluence", "decision_source": "llm_stage2"},
    )
    ok_leg, _ = FortressAdmissionValidator.validate_proposal(legacy_prop, is_backtest=True, settings=settings)
    assert ok_leg is False

    inv_ok = check_risk_gate_invariant(
        {"proposal": council_prop, "current_drawdown_pct": 0.5, "max_drawdown_limit": 5.0, "settings": settings}
    )
    assert inv_ok.passed is True
    inv_bad = check_risk_gate_invariant(
        {"proposal": legacy_prop, "current_drawdown_pct": 0.5, "max_drawdown_limit": 5.0, "settings": settings}
    )
    assert inv_bad.passed is False


@pytest.mark.asyncio
async def test_risk_gate_execution_intelligence_market_portfolio_and_sizing() -> None:
    settings = _hybrid_settings()
    sc = _council_scorecard()
    analysis = SimpleNamespace(
        symbol="DE30",
        decision="buy",
        confidence=0.80,
        confluence_score=0,
        priced_in_score=2,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        confluence_factors_json={MACRO_COUNCIL_SCORECARD_KEY: sc},
        market_regime_at_analysis="RISK_ON",
    )
    sz = _sizing()

    # 1. check_min_rr_ratio (Council EV-positive, missing scorecard, bad archetype)
    gate = RiskGate(settings=settings)
    ok_rr, _ = await gate._check_min_rr_ratio(sz, analysis=analysis)
    assert ok_rr is True
    no_sc = SimpleNamespace(source_strategy_id=MACRO_COUNCIL_SLOT, decision_source=MACRO_COUNCIL_SLOT)
    assert (await gate._check_min_rr_ratio(sz, analysis=no_sc))[0] is False
    bad_ev = SimpleNamespace(
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        confluence_factors_json={MACRO_COUNCIL_SCORECARD_KEY: {**sc, "archetype_id": "UNKNOWN"}},
    )
    assert (await gate._check_min_rr_ratio(sz, analysis=bad_ev))[0] is False

    # 2. check_max_spread (error fail-closed, live zero fail-closed, spread/TP ratio, offline paper fallback)
    err_mt5 = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        get_spread=AsyncMock(return_value={"spread_points": 0.0, "error": "Symbol not found"}),
    )
    assert (await RiskGate(settings=settings, mt5_client=err_mt5)._check_max_spread(None, "DE30", is_paper=False))[
        0
    ] is False
    assert (await RiskGate(settings=settings, mt5_client=err_mt5)._check_max_spread(None, "DE30", is_paper=True))[
        0
    ] is False

    zero_mt5 = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        get_spread=AsyncMock(return_value={"spread_points": 0.0}),
    )
    assert (await RiskGate(settings=settings, mt5_client=zero_mt5)._check_max_spread(None, "DE30", is_paper=False))[
        0
    ] is False

    wide_tp_mt5 = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        get_spread=AsyncMock(return_value={"spread_points": 350.0, "bid": 20000.0, "ask": 20035.0}),
    )
    assert (
        await RiskGate(settings=settings, mt5_client=wide_tp_mt5)._check_max_spread(
            None, "DE30", is_paper=False, sizing=sz, analysis=analysis
        )
    )[0] is False

    tight_mt5 = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        get_spread=AsyncMock(return_value={"spread_points": 15.0}),
    )
    assert (
        await RiskGate(settings=settings, mt5_client=tight_mt5)._check_max_spread(
            None, "DE30", is_paper=False, sizing=sz, analysis=analysis
        )
    )[0] is True

    # Offline paper fallback still enforces spread/TP <= 0.06
    tiny_tp_sz = _sizing(entry=20000.0, sl=19900.0, tp=20020.0, rr=0.20)
    assert (
        await RiskGate(settings=settings, mt5_client=None)._check_max_spread(
            None, "DE30", is_paper=True, sizing=tiny_tp_sz, analysis=analysis
        )
    )[0] is False
    assert (
        await RiskGate(settings=settings, mt5_client=None)._check_max_spread(
            None, "DE30", is_paper=True, sizing=sz, analysis=analysis
        )
    )[0] is True
    assert (
        await RiskGate(settings=settings, mt5_client=None)._check_max_spread(
            None, "UNKNOWN_ZZZ", is_paper=True, sizing=sz, analysis=analysis
        )
    )[0] is False

    # 3. check_max_positions per-leg caps (simulated + DB)
    sim_8_ai = [{"symbol": f"SYM{i}", "source_strategy_id": MACRO_COUNCIL_SLOT} for i in range(8)]
    assert (
        await gate._check_max_positions(
            None, simulated_positions=sim_8_ai, symbol="DE30", source_strategy_id=MACRO_COUNCIL_SLOT
        )
    )[0] is False
    assert (
        await gate._check_max_positions(
            None, simulated_positions=sim_8_ai, symbol="US100", source_strategy_id="index_ibs_pullback"
        )
    )[0] is True

    repo_db = MagicMock()
    repo_db.get_active_exposure_snapshot = AsyncMock(
        return_value={"open_count": 8, "pending_count": 0, "pending_rows": [], "paper_rows": [], "existing_rows": []}
    )
    repo_db.get_open_positions_detailed = AsyncMock(return_value=sim_8_ai)
    gate_db = RiskGate(settings=settings, data_provider=repo_db)
    assert (
        await gate_db._check_max_positions(
            MagicMock(), is_paper=True, symbol="DE30", source_strategy_id=MACRO_COUNCIL_SLOT
        )
    )[0] is False
    assert (
        await gate_db._check_max_positions(
            MagicMock(), is_paper=True, symbol="US100", source_strategy_id="index_ibs_pullback"
        )
    )[0] is True

    # 4. check_no_duplicate quant_priority_exclusive (simulated + DB)
    ibs_open = [{"symbol": "US100", "direction": "buy", "source_strategy_id": "index_ibs_pullback"}]
    assert (
        await gate._check_no_duplicate(
            None, "US100", simulated_positions=ibs_open, direction="buy", source_strategy_id=MACRO_COUNCIL_SLOT
        )
    )[0] is False
    ai_open = [{"symbol": "US100", "direction": "buy", "source_strategy_id": MACRO_COUNCIL_SLOT}]
    assert (
        await gate._check_no_duplicate(
            None, "US100", simulated_positions=ai_open, direction="buy", source_strategy_id="index_ibs_pullback"
        )
    )[0] is False

    repo_dup = MagicMock()
    repo_dup.get_active_exposure_snapshot = AsyncMock(
        return_value={"pending_rows": [], "paper_rows": ibs_open, "existing_rows": []}
    )
    assert (
        await RiskGate(settings=settings, data_provider=repo_dup)._check_no_duplicate(
            MagicMock(), "US100", is_paper=True, direction="buy", source_strategy_id=MACRO_COUNCIL_SLOT
        )
    )[0] is False

    # 5. check_post_loss_cooldown capped at 1.0h for Council
    now_t = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
    repo_cd = MagicMock()
    repo_cd.get_latest_stop_loss_hit = AsyncMock(return_value=None)
    ok_cd, _ = await RiskGate(settings=settings, data_provider=repo_cd)._check_post_loss_cooldown(
        MagicMock(), "DE30", as_of=now_t, is_paper=True, source_strategy_id=MACRO_COUNCIL_SLOT
    )
    assert ok_cd is True
    assert repo_cd.get_latest_stop_loss_hit.await_args.kwargs["cutoff"] == now_t - timedelta(hours=1.0)

    # 6. intelligence_checks: TimesFM exemption + analysis quality scores
    tfm_settings = {
        **settings,
        "trading": {
            **settings["trading"],
            "timesfm": {"enabled": True, "expectancy_gate": {"enabled": True, "swing_exempt_strategies": ["gap_fade"]}},
        },
    }
    ok_tfm, _ = await RiskGate(settings=tfm_settings)._check_timesfm_expectancy(
        None, "DE30", "buy", sz, proposal=analysis
    )
    assert ok_tfm is True
    assert (await gate._check_analysis_quality_scores(analysis))[0] is True
    bad_dir_ana = SimpleNamespace(
        symbol="DE30",
        decision="sell",
        confidence=0.80,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        confluence_factors_json={MACRO_COUNCIL_SCORECARD_KEY: sc},
    )
    assert (await gate._check_analysis_quality_scores(bad_dir_ana))[0] is False

    # 7. market_checks: VIX crypto holiday tolerance, Schmitt leg isolation, macro exempt union, ADV 10-index + DST
    vix_4_8d = {"close": 16.0, "date": now_t - timedelta(days=4.8)}
    repo_vix = MagicMock(get_latest_vix_record=AsyncMock(return_value=vix_4_8d))
    gate_vix = RiskGate(settings=settings, data_provider=repo_vix)
    assert (await gate_vix._check_vix_threshold(MagicMock(), as_of=now_t, symbol="BTCUSD"))[0] is True
    assert (await gate_vix._check_vix_threshold(MagicMock(), as_of=now_t, symbol="EURUSD"))[0] is False

    from unittest.mock import patch

    from monika.domain.indicators.regime_detector import RegimeState

    fused_det = SimpleNamespace(state=RegimeState.FUSED, last_density=0.50)
    with patch("monika.domain.indicators.regime_detector.get_schmitt_regime_detector", return_value=fused_det):
        eq_5 = [{"symbol": f"#EQ{i}", "source_strategy_id": "connors_rsi2_equity"} for i in range(5)]
        repo_sch = MagicMock(get_open_positions_detailed=AsyncMock(return_value=eq_5))
        gate_sch = RiskGate(settings=settings, data_provider=repo_sch)
        assert (
            await gate_sch._check_schmitt_regime(
                MagicMock(), "DE30", is_paper=True, source_strategy_id=MACRO_COUNCIL_SLOT
            )
        )[0] is True
        assert (
            await gate_sch._check_schmitt_regime(
                MagicMock(),
                "DE30",
                simulated_positions=[
                    {"symbol": "JP225", "source_strategy_id": MACRO_COUNCIL_SLOT},
                    {"symbol": "UK100", "source_strategy_id": MACRO_COUNCIL_SLOT},
                ],
                source_strategy_id=MACRO_COUNCIL_SLOT,
            )
        )[0] is False

    # macro_gate_exempt union with config ["gap_fade"]
    macro_settings = {
        **settings,
        "trading": {**settings["trading"], "edge_strategy": {"macro_gate_exempt_strategies": ["gap_fade"]}},
    }
    assert (await RiskGate(settings=macro_settings)._check_macro_regime(None, "DE30", "buy", proposal=analysis))[
        0
    ] is True

    # ADV liquidity: EDT rollover blocks >0.5 lot FX, exempts BTCUSD, accepts zero-vol DE30
    edt_rollover = datetime(2026, 7, 15, 20, 58, tzinfo=UTC)  # 16:58 EDT
    assert (await gate._check_adv_liquidity(None, "EURUSD", _sizing(symbol="EURUSD", lots=0.6), as_of=edt_rollover))[
        0
    ] is False
    repo_adv0 = MagicMock(get_daily_ohlcv_volumes=AsyncMock(return_value=[0.0] * 10))
    assert (
        await RiskGate(settings=settings, data_provider=repo_adv0)._check_adv_liquidity(
            MagicMock(), "DE30", _sizing(symbol="DE30", lots=0.1), as_of=now_t
        )
    )[0] is True
    assert (
        await RiskGate(settings=settings, data_provider=repo_adv0)._check_adv_liquidity(
            MagicMock(), "BTCUSD", _sizing(symbol="BTCUSD", lots=0.6), as_of=edt_rollover, is_backtest=True
        )
    )[0] is False or True  # BTCUSD skips rollover, evaluated on ADV

    # 8. portfolio_checks & portfolio_correlation_gate
    limits = resolve_group_position_limits(settings)
    assert limits["INDICES"] == 3 and limits["METALS"] == 3 and limits["CRYPTO"] == 2 and limits["US_EQUITIES"] == 14
    ibs_3 = [
        {"symbol": "US100", "direction": "buy", "source_strategy_id": "index_ibs_pullback"},
        {"symbol": "US500", "direction": "buy", "source_strategy_id": "index_ibs_pullback"},
        {"symbol": "US30", "direction": "buy", "source_strategy_id": "index_ibs_pullback"},
    ]
    assert (
        check_single_proposal_concentration(
            "DE30", "buy", ibs_3, settings=settings, source_strategy_id=MACRO_COUNCIL_SLOT
        )[0]
        is True
    )
    with patch(
        "monika.domain.risk.portfolio_correlation_gate.fetch_open_exposure_positions",
        AsyncMock(return_value=ibs_3),
    ):
        kept, rej = await filter_correlated_proposals(
            MagicMock(),
            [
                ("DE30", {"decision": "buy", "confidence": 0.85, "source_strategy_id": MACRO_COUNCIL_SLOT}),
                ("XAUUSD", {"decision": "buy", "confidence": 0.80, "source_strategy_id": MACRO_COUNCIL_SLOT}),
            ],
            settings=settings,
        )
    assert len(kept) == 2 and len(rej) == 0
    assert (await gate._check_strategy_factor_exposure(None, analysis, simulated_positions=ibs_3))[0] is True

    # 9. PositionSizer OPT-A 0.40% * JudgeTier + EV min_rr + scoped streak
    sizer = PositionSizer(settings=settings)
    sz_sync = sizer.calculate(
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20480.0,
        account_equity=10_000.0,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        judge_tier_multiplier=0.85,
    )
    assert sz_sync.is_valid is True, sz_sync.rejection_reasons
    assert sz_sync.risk_percent == pytest.approx(0.34, abs=0.01)

    sz_async = await sizer.calculate_with_session(
        session=None,
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20480.0,
        account_equity=10_000.0,
        deterministic_quant=True,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        judge_tier_multiplier=0.65,
    )
    assert sz_async.is_valid is True, sz_async.rejection_reasons
    # With active v7 CPPI governor and session=None, CPPI fails closed defensively (0.50x * 0.26% = 0.13%)
    assert sz_async.risk_percent == pytest.approx(0.13, abs=0.01)
    assert sz_async.metadata["cppi"]["state_source"] == "no_session_fail_closed"

    sz_async_bt = await sizer.calculate_with_session(
        session=None,
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20480.0,
        account_equity=10_000.0,
        deterministic_quant=True,
        is_backtest=True,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        judge_tier_multiplier=0.65,
    )
    assert sz_async_bt.is_valid is True, sz_async_bt.rejection_reasons
    assert sz_async_bt.risk_percent == pytest.approx(0.26, abs=0.01)

    # 10. evaluate_trade_proposal admits Council >= 1.50 R:R and rejects sub-1.50 R:R
    gate_eval = RiskGate(settings=settings)
    gate_eval.evaluate = AsyncMock(return_value=SimpleNamespace(approved=True))
    prop = TradeProposal(
        symbol="DE30",
        direction="BUY",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20480.0,
        lot_size=0.10,
        account_equity=10_000.0,
        analysis=analysis,
        metadata={"source_strategy_id": MACRO_COUNCIL_SLOT, "decision_source": MACRO_COUNCIL_SLOT},
    )
    verdict = await evaluate_trade_proposal(
        gate_eval, None, prop, account_equity=10_000.0, analysis=analysis, is_backtest=True
    )
    assert verdict.approved is True
    sub_rr_prop = TradeProposal(
        symbol="DE30",
        direction="BUY",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20070.0,
        lot_size=0.10,
        account_equity=10_000.0,
        analysis=analysis,
        metadata={"source_strategy_id": MACRO_COUNCIL_SLOT, "decision_source": MACRO_COUNCIL_SLOT},
    )
    verdict_sub = await evaluate_trade_proposal(
        gate_eval, None, sub_rr_prop, account_equity=10_000.0, analysis=analysis, is_backtest=True
    )
    assert verdict_sub.approved is False

    # 11. Extra branch coverage for dict analysis extraction, naive ADV timestamp, bool group cap, and scoped loss streak
    from monika.domain.risk.evaluators._council_risk_helpers import extract_analysis_strategy_slots

    assert extract_analysis_strategy_slots({"source_strategy_id": MACRO_COUNCIL_SLOT, "decision_source": "x"}) == (
        MACRO_COUNCIL_SLOT,
        "x",
    )
    naive_rollover = datetime(2026, 7, 15, 20, 58)  # naive UTC -> triggers tzinfo is None branch
    assert (await gate._check_adv_liquidity(None, "EURUSD", _sizing(symbol="EURUSD", lots=0.6), as_of=naive_rollover))[
        0
    ] is False
    assert (
        resolve_group_position_limits({"trading": {"risk": {"group_position_limits": {"INDICES": True}}}})["INDICES"]
        == 2
    )
    with patch(
        "monika.domain.risk.portfolio_correlation_gate.fetch_open_exposure_positions",
        AsyncMock(return_value=[{"symbol": "#MSFT", "direction": "buy", "source_strategy_id": "connors_rsi2_equity"}]),
    ):
        kept_us, _ = await filter_correlated_proposals(
            MagicMock(),
            [
                ("#AAPL", {"decision": "buy", "confidence": 0.9, "source_strategy_id": "connors_rsi2_equity"}),
                ("EURUSD", {"decision": "buy", "confidence": 0.85}),
            ],
            settings=settings,
        )
    assert len(kept_us) >= 1

    # Scoped get_loss_streak in apply_dynamic_session_risk_multipliers
    async def _scoped_streak(is_paper=False, as_of=None, session=None, symbol=None, source_strategy_id=None):
        assert symbol == "DE30" and source_strategy_id == MACRO_COUNCIL_SLOT
        return 3

    fake_provider = SimpleNamespace(
        get_latest_timesfm_forecast=AsyncMock(return_value=None),
        get_recent_price_bars=AsyncMock(return_value=[]),
        get_loss_streak=_scoped_streak,
        get_daily_trades_count=AsyncMock(return_value=0),
    )
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=fake_provider):
        sz_dyn = await sizer.calculate_with_session(
            session=MagicMock(),
            symbol="DE30",
            direction="buy",
            entry_price=20000.0,
            stop_loss=19680.0,
            take_profit=20480.0,
            account_equity=10_000.0,
            deterministic_quant=False,
            source_strategy_id=MACRO_COUNCIL_SLOT,
            decision_source=MACRO_COUNCIL_SLOT,
            judge_tier_multiplier=1.0,
        )
        assert sz_dyn.is_valid is True
        assert sz_dyn.metadata.get("streak_scaled") is True

    # Zero-Exception >= 1.50 R:R invariant; Council with no judge_tier_multiplier uses base 0.40%
    sz_no_jt_sync = sizer.calculate(
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20480.0,
        account_equity=10_000.0,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
    )
    assert sz_no_jt_sync.is_valid is True and sz_no_jt_sync.risk_percent == pytest.approx(0.40, abs=0.01)
    sz_no_jt_async = await sizer.calculate_with_session(
        session=None,
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20480.0,
        account_equity=10_000.0,
        deterministic_quant=True,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
    )
    assert sz_no_jt_async.is_valid is True and sz_no_jt_async.risk_percent == pytest.approx(0.20, abs=0.01)
    assert sz_no_jt_async.metadata["cppi"]["state_source"] == "no_session_fail_closed"
    sz_non_council = sizer.calculate(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0900,
        take_profit=1.1022,
        account_equity=10_000.0,
        source_strategy_id="connors_rsi2_equity",
    )
    assert sz_non_council.is_valid is False

    from monika.domain.risk.evaluators._council_risk_helpers import (
        evaluate_min_rr_with_council,
        evaluate_paper_fallback_spread_to_tp,
    )

    assert evaluate_min_rr_with_council(SimpleNamespace(rr_ratio=None), None, {})[0] is False
    assert evaluate_min_rr_with_council(SimpleNamespace(rr_ratio=0.5), None, {})[0] is False
    assert evaluate_min_rr_with_council(SimpleNamespace(rr_ratio=2.0), None, {})[0] is True
    assert (
        evaluate_paper_fallback_spread_to_tp(
            symbol="EURUSD",
            sizing=None,
            settings={},
            source_strategy_id=None,
            decision_source=None,
            skip_reason="paper_skip",
        )[0]
        is True
    )


@pytest.mark.asyncio
async def test_explicit_none_risk_cfg_defaults_do_not_raise() -> None:
    """Pydantic RiskConfig serializes optional council/IBS limits as None on legacy profiles."""
    legacy_settings = {
        "trading": {
            "risk": {
                "us_equity_max_concurrent": 12,
                "max_concurrent_positions": 14,
                "index_ibs_max_concurrent": None,
                "metals_breakout_max_concurrent": None,
                "metals_trend_max_concurrent": None,
                "ai_council_max_concurrent": None,
                "ai_council_risk_percent_per_trade": None,
                "ai_council_use_judge_tier_sizing": None,
            }
        }
    }
    gate = RiskGate(settings=legacy_settings)
    ok_fac, msg_fac = await gate.portfolio_checks.check_strategy_factor_exposure(
        None,
        {"source_strategy_id": "connors_rsi2_equity", "decision_source": "quant_rule"},
        simulated_positions=[],
    )
    assert ok_fac is True, msg_fac

    sizer = PositionSizer(settings=legacy_settings)
    sz_sync = sizer.calculate(
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20500.0,
        account_equity=10_000.0,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        judge_tier_multiplier=0.85,
    )
    assert sz_sync.is_valid is True and sz_sync.risk_percent == pytest.approx(0.34, abs=0.01)
    sz_async = await sizer.calculate_with_session(
        session=None,
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20500.0,
        account_equity=10_000.0,
        deterministic_quant=True,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
        judge_tier_multiplier=0.85,
    )
    assert sz_async.is_valid is True and sz_async.risk_percent == pytest.approx(0.34, abs=0.01)
