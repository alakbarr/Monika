"""Unit, property-based (Hypothesis), and 100k throughput tests for Macro-Regime Council core contracts."""

from __future__ import annotations

from decimal import Decimal
import json
import time
from types import SimpleNamespace

from hypothesis import given, settings as hyp_settings, strategies as st
from pydantic import ValidationError
import pytest

from monika.core.config._schemas_trading import RiskConfig, TradingConfig
from monika.core.config.key_validator import validate_config_key
from monika.core.config.strategy_profiles import (
    MACRO_COUNCIL_35_UNIVERSE,
    STRATEGY_PROFILES,
    StrategyProfileService,
    get_profile_graduation_strategy_ids,
)
from monika.core.risk.ev_rr_policy import (
    DEFAULT_MAX_SPREAD_TO_TP_RATIO,
    MACRO_COUNCIL_STRATEGY_ID,
    lookup_server_win_prob,
    resolve_effective_min_rr,
    resolve_effective_min_rr_float,
    to_non_negative_decimal,
    to_positive_decimal,
    validate_ev_positive_rr,
    validate_spread_to_tp_ratio,
)
from monika.core.risk.quant_scorecard import (
    AI_DISCRETIONARY_SLOT,
    MACRO_COUNCIL_SCORECARD_KEY,
    MACRO_COUNCIL_SLOT,
    build_macro_council_scorecard,
    evaluate_analysis_scorecard,
    extract_macro_council_scorecard,
    is_ai_discretionary_source,
    is_macro_council_source,
    is_quant_brier_exempt_source,
    resolve_effective_strategy_slot,
    validate_macro_council_scorecard,
)
from monika.core.risk.trailing_math import (
    FIXED_HORIZON_MODE,
    build_macro_council_exit_override,
    compute_r_ratchet_stop,
)


def _council_settings(min_override: float = 0.20, max_sp_ratio: float | None = 0.06) -> dict:
    return {
        "trading": {
            "strategy_profile": "hybrid_macro_council",
            "decision_mode": "hybrid",
            "ai_engine": "macro_regime_council",
            "risk": {
                "min_rr_ratio": 1.5,
                "strategy_min_rr_overrides": {MACRO_COUNCIL_STRATEGY_ID: min_override},
                "max_spread_to_tp_ratio": max_sp_ratio,
            },
        }
    }


def test_decimal_parsers_and_win_prob_lookup():
    assert to_positive_decimal("1.25") == Decimal("1.25")
    assert to_positive_decimal(Decimal("2.5")) == Decimal("2.5")
    for bad in (None, True, False, 0, -1, float("nan"), float("inf"), "abc", Decimal("NaN")):
        assert to_positive_decimal(bad) is None

    assert to_non_negative_decimal(0) == Decimal("0")
    assert to_non_negative_decimal(Decimal("0.01")) == Decimal("0.01")
    for bad in (None, True, -0.01, float("nan"), float("-inf"), "bad", Decimal("-1")):
        assert to_non_negative_decimal(bad) is None

    assert lookup_server_win_prob("Indices", "a1_trend_pb_buy") == Decimal("0.817")
    assert lookup_server_win_prob("Crypto", "A6_MOM_CONT_BUY") == Decimal("0.890")
    assert lookup_server_win_prob("", "A1_TREND_PB_BUY") is None
    assert lookup_server_win_prob("Indices", "UNKNOWN") is None


def test_resolve_effective_min_rr_strict_scoping():
    cfg = _council_settings(0.20)
    assert resolve_effective_min_rr(cfg, source_strategy_id=MACRO_COUNCIL_STRATEGY_ID) == Decimal("0.20")
    assert resolve_effective_min_rr_float(cfg, source_strategy_id=MACRO_COUNCIL_STRATEGY_ID) == pytest.approx(0.20)
    # Non-whitelisted strategies ALWAYS keep global 1.50
    assert resolve_effective_min_rr(cfg, source_strategy_id="connors_rsi2_equity") == Decimal("1.5")
    assert resolve_effective_min_rr(cfg, source_strategy_id="ai_confluence") == Decimal("1.5")
    assert resolve_effective_min_rr(None, source_strategy_id=MACRO_COUNCIL_STRATEGY_ID) == Decimal("1.5")
    # Malformed / out-of-bounds configs fall back safely to global 1.50
    assert resolve_effective_min_rr(
        {"trading": {"risk": "bad"}}, source_strategy_id=MACRO_COUNCIL_STRATEGY_ID
    ) == Decimal("1.5")
    assert resolve_effective_min_rr(
        {"trading": {"risk": {"min_rr_ratio": "bad"}}}, source_strategy_id="other"
    ) == Decimal("1.5")
    assert resolve_effective_min_rr(
        {"trading": {"risk": {"strategy_min_rr_overrides": {}}}}, source_strategy_id=MACRO_COUNCIL_STRATEGY_ID
    ) == Decimal("1.5")
    assert resolve_effective_min_rr(_council_settings(0.10), source_strategy_id=MACRO_COUNCIL_STRATEGY_ID) == Decimal(
        "1.5"
    )
    assert resolve_effective_min_rr(_council_settings(15.0), source_strategy_id=MACRO_COUNCIL_STRATEGY_ID) == Decimal(
        "1.5"
    )


def test_validate_spread_to_tp_and_ev_positive_rr_all_branches():
    ok, _ = validate_spread_to_tp_ratio(spread_cost="0.03", tp_distance="1.0", max_ratio="0.06")
    assert ok is True
    ok, msg = validate_spread_to_tp_ratio(spread_cost="0.07", tp_distance="1.0", max_ratio="0.06")
    assert ok is False and "exceeds cap" in msg
    ok, msg = validate_spread_to_tp_ratio(spread_cost=-1, tp_distance="1.0", max_ratio=DEFAULT_MAX_SPREAD_TO_TP_RATIO)
    assert ok is False and "invalid_inputs" in msg

    cfg = _council_settings(0.20)
    # Valid BUY (H4_W85: SL 3.20, TP 0.70 -> RR = 0.21875; Crypto p_cal=0.89 -> EV > 0)
    ok, msg = validate_ev_positive_rr(
        entry_price="100.0",
        stop_loss="96.8",
        take_profit="100.7",
        direction="BUY",
        spread_cost="0.02",
        asset_class="Crypto",
        archetype_id="A6_MOM_CONT_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )
    assert ok is True and "ev_positive_rr_ok" in msg

    # Valid SELL (FX_Crosses: SL 3.20, TP 0.90 -> RR = 0.28125; be_wr=0.7805, req=0.8005 <= 0.825)
    ok, _ = validate_ev_positive_rr(
        entry_price="100.0",
        stop_loss="103.2",
        take_profit="99.1",
        direction="SELL",
        spread_cost="0.02",
        asset_class="FX_Crosses",
        archetype_id="A4_24H_SWEEP_SELL",
        settings=_council_settings(0.20, max_sp_ratio=None),
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )
    assert ok is True

    # Non-whitelisted strategy rejected
    ok, _ = validate_ev_positive_rr(
        entry_price="100",
        stop_loss="97",
        take_profit="101",
        direction="BUY",
        spread_cost="0.01",
        asset_class="Crypto",
        archetype_id="A6_MOM_CONT_BUY",
        settings=cfg,
        source_strategy_id="ai_confluence",
    )
    assert ok is False

    # Bad coordinates / geometry / direction / below min_rr / unknown calibration / low p_cal / negative EV / wide spread
    assert not validate_ev_positive_rr(
        entry_price=float("nan"),
        stop_loss="97",
        take_profit="101",
        direction="BUY",
        spread_cost="0.01",
        asset_class="Crypto",
        archetype_id="A6_MOM_CONT_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )[0]
    assert not validate_ev_positive_rr(
        entry_price="100",
        stop_loss="101",
        take_profit="102",
        direction="BUY",
        spread_cost="0.01",
        asset_class="Crypto",
        archetype_id="A6_MOM_CONT_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )[0]
    assert not validate_ev_positive_rr(
        entry_price="100",
        stop_loss="99",
        take_profit="101",
        direction="SELL",
        spread_cost="0.01",
        asset_class="FX_Crosses",
        archetype_id="A4_24H_SWEEP_SELL",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )[0]
    assert not validate_ev_positive_rr(
        entry_price="100",
        stop_loss="97",
        take_profit="101",
        direction="HOLD",
        spread_cost="0.01",
        asset_class="Crypto",
        archetype_id="A6_MOM_CONT_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )[0]
    assert not validate_ev_positive_rr(
        entry_price="100",
        stop_loss="90",
        take_profit="101",
        direction="BUY",
        spread_cost="0.01",
        asset_class="Crypto",
        archetype_id="A6_MOM_CONT_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )[0]
    assert not validate_ev_positive_rr(
        entry_price="100",
        stop_loss="97",
        take_profit="101",
        direction="BUY",
        spread_cost="0.01",
        asset_class="Unknown",
        archetype_id="A1_TREND_PB_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )[0]
    # All 5 frozen asset-class brackets pass EV-positive contract under fixed-horizon 120h/72h exit
    for ac, arch, sl_p, tp_p in (
        ("Indices", "A1_TREND_PB_BUY", "96.8", "100.7"),
        ("Metals", "A1_TREND_PB_BUY", "97.1", "100.75"),
        ("Energy", "A1_TREND_PB_BUY", "97.1", "100.75"),
        ("Crypto", "A6_MOM_CONT_BUY", "96.8", "100.7"),
        ("FX_Crosses", "A4_24H_SWEEP_BUY", "96.8", "100.7"),
    ):
        ok_ac, _ = validate_ev_positive_rr(
            entry_price="100.0",
            stop_loss=sl_p,
            take_profit=tp_p,
            direction="BUY",
            spread_cost="0.01",
            asset_class=ac,
            archetype_id=arch,
            settings=cfg,
            source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
        )
        assert ok_ac is True, (ac, arch)

    # Wide spread > 6% of TP
    assert not validate_ev_positive_rr(
        entry_price="100",
        stop_loss="96.8",
        take_profit="100.7",
        direction="BUY",
        spread_cost="0.10",
        asset_class="Crypto",
        archetype_id="A6_MOM_CONT_BUY",
        settings=cfg,
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )[0]


def test_ev_positive_explicit_non_positive_ev_branch(monkeypatch):
    import monika.core.risk.ev_rr_policy as mod

    # Under binary 1.0 loss severity, Energy p_cal=0.800 at RR=0.20 fails p_cal < required_wr
    monkeypatch.setattr(mod, "FIXED_HORIZON_LOSS_SEVERITY", Decimal("1.0"))
    ok_req, msg_req = validate_ev_positive_rr(
        entry_price="100",
        stop_loss="90",
        take_profit="102.0",
        direction="BUY",
        spread_cost="0.01",
        asset_class="Energy",
        archetype_id="A1_TREND_PB_BUY",
        settings=_council_settings(0.20),
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )
    assert ok_req is False and "p_cal=" in msg_req

    # Force MIN_EV_SAFETY_MARGIN to -0.50 so p_cal passes required_wr but ev_r <= 0 is reached & rejected
    monkeypatch.setattr(mod, "MIN_EV_SAFETY_MARGIN", Decimal("-0.50"))
    ok, msg = validate_ev_positive_rr(
        entry_price="100",
        stop_loss="90",
        take_profit="102.0",
        direction="BUY",
        spread_cost="0.01",
        asset_class="Energy",
        archetype_id="A1_TREND_PB_BUY",
        settings=_council_settings(0.20),
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )
    assert ok is False and "non-positive expectancy" in msg


@given(
    entry=st.floats(allow_nan=True, allow_infinity=True),
    sl=st.floats(allow_nan=True, allow_infinity=True),
    tp=st.floats(allow_nan=True, allow_infinity=True),
    spread=st.floats(allow_nan=True, allow_infinity=True),
)
@hyp_settings(max_examples=200)
def test_ev_rr_policy_hypothesis_fail_closed(entry: float, sl: float, tp: float, spread: float):
    ok, _ = validate_ev_positive_rr(
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        direction="BUY",
        spread_cost=spread,
        asset_class="Crypto",
        archetype_id="A6_MOM_CONT_BUY",
        settings=_council_settings(0.20),
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
    )
    if ok:
        e_d, sl_d, tp_d, sp_d = Decimal(str(entry)), Decimal(str(sl)), Decimal(str(tp)), Decimal(str(spread))
        assert sl_d > 0 and sl_d < e_d < tp_d
        assert sp_d >= 0 and (sp_d / (tp_d - e_d)) <= Decimal("0.06")
        rr = (tp_d - e_d) / (e_d - sl_d)
        assert rr >= Decimal("0.20")
        assert Decimal("0.890") * rr - Decimal("0.110") > Decimal("0")


def test_ev_rr_policy_100k_throughput_under_15s():
    cfg = _council_settings(0.20)
    t0 = time.perf_counter()
    for _ in range(100_000):
        resolve_effective_min_rr(cfg, source_strategy_id=MACRO_COUNCIL_STRATEGY_ID)
    elapsed = time.perf_counter() - t0
    assert elapsed < 15.0, f"100k resolve_effective_min_rr took {elapsed:.2f}s (>15s)"


def test_trailing_math_fixed_horizon_mode_and_disable():
    ov_tradfi = build_macro_council_exit_override("Indices")
    assert ov_tradfi["mode"] == FIXED_HORIZON_MODE
    assert ov_tradfi["max_hold_hours"] == 120
    assert ov_tradfi["disabled"] is True
    assert ov_tradfi["exempt_news_close"] is True
    assert ov_tradfi["skip_trade_plan"] is True

    ov_crypto = build_macro_council_exit_override("Crypto")
    assert ov_crypto["max_hold_hours"] == 72

    new_sl, reason = compute_r_ratchet_stop(
        direction="buy",
        entry_price=100.0,
        initial_sl=97.0,
        current_sl=97.0,
        favorable_price=110.0,
        override_cfg=ov_tradfi,
    )
    assert new_sl is None and reason == ""


def test_quant_scorecard_council_isolation_and_validation():
    assert is_macro_council_source(MACRO_COUNCIL_SLOT, "llm_debate") is True
    assert is_macro_council_source(None, MACRO_COUNCIL_SLOT) is True
    assert resolve_effective_strategy_slot(MACRO_COUNCIL_SLOT, "llm_debate") == MACRO_COUNCIL_SLOT
    assert is_ai_discretionary_source(MACRO_COUNCIL_SLOT, "llm_debate") is False
    assert is_ai_discretionary_source(None, "llm_debate") is True
    assert is_quant_brier_exempt_source(MACRO_COUNCIL_SLOT, MACRO_COUNCIL_SLOT) is True
    assert is_quant_brier_exempt_source(AI_DISCRETIONARY_SLOT, "llm_debate") is True
    assert is_quant_brier_exempt_source("connors_rsi2_equity", "edge_registry") is False

    sc = build_macro_council_scorecard(
        asset_class="Crypto",
        archetype_id="A6_MOM_CONT_BUY",
        direction="BUY",
        judge_decision="EXECUTE",
        judge_tier="HIGH",
        judge_tier_mult=1.0,
        entry_price=100.0,
        stop_loss=96.8,
        take_profit=100.7,
        hard_veto=False,
        hallucination_count=0,
        score_drift=0,
        ev_positive=True,
        trailing_override=build_macro_council_exit_override("Crypto"),
    )
    sc_no_ov = build_macro_council_scorecard(
        asset_class="Indices",
        archetype_id="A1_TREND_PB_BUY",
        direction="BUY",
        judge_decision="EXECUTE",
        judge_tier="STANDARD",
        judge_tier_mult=0.85,
        entry_price=100.0,
        stop_loss=96.8,
        take_profit=100.7,
        hard_veto=False,
        hallucination_count=0,
        score_drift=0,
        ev_positive=True,
    )
    assert "trailing_override" not in sc_no_ov
    ok, msg = evaluate_analysis_scorecard(
        decision_source=MACRO_COUNCIL_SLOT,
        quant_scorecard=None,
        min_confidence=0.6,
        min_rr_ratio=0.20,
        min_confluence=12,
        macro_council_scorecard=sc,
        source_strategy_id=MACRO_COUNCIL_SLOT,
    )
    assert ok is True and "macro_council_scorecard_ok" in msg

    # Extraction variants (dict, JSON string, invalid JSON, non-dict, missing key)
    assert extract_macro_council_scorecard({"confluence_factors_json": {MACRO_COUNCIL_SCORECARD_KEY: sc}}) == sc
    assert (
        extract_macro_council_scorecard(
            SimpleNamespace(confluence_factors_json=json.dumps({MACRO_COUNCIL_SCORECARD_KEY: sc}))
        )
        == sc
    )
    assert extract_macro_council_scorecard({"confluence_factors_json": "{bad json"}) is None
    assert extract_macro_council_scorecard({"confluence_factors_json": "[1, 2]"}) is None
    assert extract_macro_council_scorecard({"confluence_factors_json": None}) is None

    # All failure branches in validate_macro_council_scorecard
    assert not validate_macro_council_scorecard(None, min_rr_ratio=0.20)[0]
    assert not validate_macro_council_scorecard({"strategy_id": MACRO_COUNCIL_SLOT}, min_rr_ratio=0.20)[0]
    for patch in (
        {"scorecard_version": 99},
        {"strategy_id": "other"},
        {"direction": "wait"},
        {"judge_decision": "REJECT"},
        {"hard_veto": True},
        {"hallucination_count": 1},
        {"score_drift": 1},
        {"ev_positive": False},
        {"judge_tier_mult": 0.20},
        {"rr_ratio": 0.10},
    ):
        bad_sc = {**sc, **patch}
        assert not validate_macro_council_scorecard(bad_sc, min_rr_ratio=0.20)[0]

    # Failure via evaluate_analysis_scorecard returns prefixed error
    bad_ok, bad_msg = evaluate_analysis_scorecard(
        decision_source=MACRO_COUNCIL_SLOT,
        quant_scorecard=None,
        min_confidence=0.6,
        min_rr_ratio=0.20,
        min_confluence=12,
        macro_council_scorecard=None,
        source_strategy_id=MACRO_COUNCIL_SLOT,
    )
    assert bad_ok is False and MACRO_COUNCIL_SLOT in bad_msg


def test_profile_hybrid_macro_council_schemas_and_reset_hygiene():
    assert len(MACRO_COUNCIL_35_UNIVERSE) == 35
    assert "hybrid_macro_council" in STRATEGY_PROFILES
    assert StrategyProfileService.resolve_profile_id("macro_council") == "hybrid_macro_council"

    patch_mc = StrategyProfileService.build_settings_patch("hybrid_macro_council")
    assert patch_mc["trading"]["ai_engine"] == "macro_regime_council"
    assert patch_mc["trading"]["decision_mode"] == "hybrid"
    assert patch_mc["trading"]["risk"]["min_rr_ratio"] == 1.5
    assert patch_mc["trading"]["risk"]["ai_council_risk_percent_per_trade"] == 0.40
    assert patch_mc["trading"]["risk"]["max_concurrent_positions"] == 17
    assert patch_mc["trading"]["risk"]["strategy_min_rr_overrides"] == {"macro_regime_council": 0.20}
    assert patch_mc["trading"]["edge_strategy"]["strategies"]["connors_rsi2_equity"]["enabled"] is True
    assert patch_mc["trading"]["edge_strategy"]["strategies"]["index_ibs_pullback"]["enabled"] is True

    # Switching back to hybrid_optimal explicitly resets ai_engine & all council-only keys!
    patch_opt = StrategyProfileService.build_settings_patch("hybrid_optimal")
    assert patch_opt["trading"]["ai_engine"] == "classic_confluence"
    assert patch_opt["trading"]["risk"]["strategy_min_rr_overrides"] is None
    assert patch_opt["trading"]["risk"]["ai_council_max_concurrent"] is None
    assert patch_opt["trading"]["risk"]["index_overlap_policy"] is None

    # Graduation helper covers both Quant CORE-2 and macro_regime_council
    grad_ids = get_profile_graduation_strategy_ids(patch_mc)
    assert grad_ids == ("connors_rsi2_equity", "index_ibs_pullback", "macro_regime_council")
    assert get_profile_graduation_strategy_ids(patch_opt) == ("connors_rsi2_equity", "index_ibs_pullback")
    assert get_profile_graduation_strategy_ids({"trading": "bad"}) == ()
    assert get_profile_graduation_strategy_ids(
        StrategyProfileService.build_settings_patch("hybrid_macro_council", decision_mode_override="ai_only")
    ) == ("macro_regime_council",)

    # Schema validators reject unauthorized override strategy / bad bounds / bad group limits
    with pytest.raises(ValidationError):
        RiskConfig(strategy_min_rr_overrides={"connors_rsi2_equity": 0.25})
    with pytest.raises(ValidationError):
        RiskConfig(strategy_min_rr_overrides={MACRO_COUNCIL_STRATEGY_ID: 0.15})
    with pytest.raises(ValidationError):
        RiskConfig(group_position_limits={"INDICES": -1})
    with pytest.raises(ValidationError):
        RiskConfig(group_position_limits={"INDICES": 51})
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"group_position_limits": {"INDICES": True}})
    assert RiskConfig.model_validate({"group_position_limits": {"INDICES": 2}}).group_position_limits == {"INDICES": 2}
    assert isinstance(RiskConfig.model_validate(RiskConfig()), RiskConfig)
    assert TradingConfig(ai_engine="macro_regime_council").ai_engine == "macro_regime_council"

    for k in (
        "trading.ai_engine",
        "risk.index_ibs_max_concurrent",
        "risk.ai_council_max_concurrent",
        "risk.ai_council_risk_percent_per_trade",
        "risk.ai_council_use_judge_tier_sizing",
        "risk.strategy_min_rr_overrides",
        "risk.max_spread_to_tp_ratio",
        "risk.group_position_limits",
        "risk.index_overlap_policy",
    ):
        assert validate_config_key(k) is None
