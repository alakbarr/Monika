"""Unit tests for Commit 2 Wave 2A frozen cross-layer contracts (100% stmt+branch)."""

from __future__ import annotations

from monika.application.analysis.stages.per_asset.bundle_dto import Stage2Bundle
from monika.core.risk.sleeve_policy import (
    CORE_QUANT_ISOLATED_STRATEGIES,
    DEFAULT_PRIORITY_TIER,
    QUANT_SLEEVE_IDS,
    SLEEVE_POLICIES,
    get_priority_tier,
    get_sleeve_policy,
)
from monika.core.risk.timesfm_routing import resolve_timesfm_timeframe
from monika.domain.risk.risk_state_manager import RiskVerdict


def test_sleeve_policy_ssot_priority_tiers_and_timesfm_routing() -> None:
    """Verify Bug #14 priority tiers, isolated core set, and TimesFM timeframe delegation."""
    assert get_priority_tier("connors_rsi2_equity") == 1
    assert get_priority_tier("index_ibs_pullback") == 1
    assert get_priority_tier("metals_donchian_trend") == 2
    assert get_priority_tier("london_gold_breakout") == 2
    assert get_priority_tier("fx_yield_carry_jpy") == 2
    assert get_priority_tier("crypto_asymmetric_trend") == 2
    assert get_priority_tier("equity_intraday_gap_fade") == 3
    assert get_priority_tier("equity_gap_fade_bear_short") == 4
    assert get_priority_tier("macro_regime_council") == 5
    assert get_priority_tier("ai_confluence") == 5
    assert get_priority_tier(None) == DEFAULT_PRIORITY_TIER
    assert get_priority_tier("unknown_sleeve") == DEFAULT_PRIORITY_TIER

    assert get_sleeve_policy("") is None
    assert get_sleeve_policy("CONNORS_RSI2_EQUITY") is SLEEVE_POLICIES["connors_rsi2_equity"]
    assert {
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "metals_donchian_trend",
        "london_gold_breakout",
        "equity_intraday_gap_fade",
        "equity_gap_fade_bear_short",
        "fx_yield_carry_jpy",
        "crypto_asymmetric_trend",
        "crypto_donchian_h4",
    } <= CORE_QUANT_ISOLATED_STRATEGIES
    assert "macro_regime_council" not in QUANT_SLEEVE_IDS

    assert resolve_timesfm_timeframe("connors_rsi2_equity") == "D1"
    assert resolve_timesfm_timeframe("metals_donchian_trend") == "H4"
    assert resolve_timesfm_timeframe("london_gold_breakout") == "H1"
    assert resolve_timesfm_timeframe("unknown_legacy") == "H1"


def test_stage2_bundle_dto_and_risk_verdict_degraded_fields() -> None:
    """Verify Stage2Bundle.from_raw_tools, to_pretriage_snapshot, and RiskVerdict extensions."""
    b_empty = Stage2Bundle.from_raw_tools(" xauusd ", None)
    assert b_empty.symbol == "XAUUSD"
    assert b_empty.adx_h4 is None
    assert b_empty.order_flow_mode == "unavailable"
    snap_empty = b_empty.to_pretriage_snapshot()
    assert snap_empty["symbol"] == "XAUUSD" and snap_empty["triggers_detected"] == []

    b_full = Stage2Bundle.from_raw_tools(
        "EURUSD",
        {
            "get_technical_indicators:H4": {"adx": 28.5, "regime": "TREND", "close": 1.105},
            "get_atr:H4": {"atr": 0.0042},
            "get_dxy": {"close": 102.4},
            "get_vix": {"close": "16.5"},
            "get_order_flow": {
                "spread_ratio": 0.02,
                "vpin": 0.18,
                "orderbook_imbalance": 0.35,
                "cvd": 120.0,
                "kyle_lambda": 0.001,
                "amihud_illiquidity": 0.002,
                "roll_spread": 0.0001,
                "order_flow_mode": "mt5_dom_l2",
            },
            "get_fundamental_brief": {"priced_in_score": 4.0, "macro_regime": "RISK_ON"},
            "minutes_to_tier1_event": True,  # bool rejected fail-closed -> None
        },
        weekend_freeze=False,
        triggers_detected=("bos_h4",),
    )
    assert b_full.adx_h4 == 28.5 and b_full.vix == 16.5 and b_full.minutes_to_tier1_event is None
    assert b_full.order_flow_mode == "mt5_dom_l2" and b_full.macro_regime == "RISK_ON"
    b_bad = Stage2Bundle.from_raw_tools(
        "BTCUSD", {"get_vix": {"close": "not_a_num"}, "get_dxy": {"close": float("nan")}}
    )
    assert b_bad.vix is None and b_bad.dxy is None

    rv = RiskVerdict(approved=True, symbol="XAUUSD", proposed_lots=0.1, checks_passed=["ok"], checks_failed=[])
    assert rv.degraded_reasons == [] and rv.degraded_sizing_multiplier == 1.0
    rv_deg = RiskVerdict(
        approved=True,
        symbol="XAUUSD",
        proposed_lots=0.07,
        checks_passed=["ok"],
        checks_failed=[],
        degraded_reasons=["timesfm_outage_defensive_scale"],
        degraded_sizing_multiplier=0.75,
    )
    assert rv_deg.degraded_sizing_multiplier == 0.75 and "timesfm_outage_defensive_scale" in rv_deg.degraded_reasons
