"""Unit tests for Commit 1 shared Hybrid primitives (slot resolution, R-ratchet math, schemas, ports)."""

from __future__ import annotations

import json
import pytest
from pydantic import ValidationError

from monika.application.bootstrap import ensure_risk_ports_registered
from monika.core.config.key_validator import validate_config_key
from monika.core.config.risk_defaults import DEFAULT_AI_RISK_MULTIPLIER, DEFAULT_ALLOW_HEDGING
from monika.core.config.schemas import RiskConfig, TradingConfig
from monika.core.risk import (
    AI_DISCRETIONARY_SLOT,
    AI_R_RATCHET_OVERRIDE,
    compute_r_ratchet_stop,
    is_ai_discretionary_source,
    parse_trailing_override,
    resolve_effective_strategy_slot,
)
from monika.domain.risk.ports import (
    RiskPortRegistry,
    get_default_unified_threshold_calculator,
    get_strategy_factor_family,
)


def test_resolve_effective_strategy_slot_canonicalizes_ai_and_preserves_unknown_fail_closed():
    # Legacy AI rows with source_strategy_id=None or arbitrary playbook strings map to canonical AI slot
    assert resolve_effective_strategy_slot(None, "llm_stage2") == AI_DISCRETIONARY_SLOT
    assert resolve_effective_strategy_slot("arbitrary_playbook", "llm_debate") == AI_DISCRETIONARY_SLOT
    assert resolve_effective_strategy_slot("ENGINE_1_POI_RETEST", "point_in_time_pipeline") == AI_DISCRETIONARY_SLOT
    assert is_ai_discretionary_source(None, "llm_stage2") is True

    # Deterministic quantitative strategies retain exact slot identity
    assert resolve_effective_strategy_slot("asia_brk_metals", "edge_registry") == "asia_brk_metals"
    assert resolve_effective_strategy_slot("london_gold_breakout", "quant_hybrid") == "london_gold_breakout"
    assert resolve_effective_strategy_slot("asia_brk_metals", "concordant") == "asia_brk_metals"
    assert is_ai_discretionary_source("asia_brk_metals", "edge_registry") is False

    # Unknown/manual orphan rows fail closed as wildcard None
    assert resolve_effective_strategy_slot(None, None) is None
    assert resolve_effective_strategy_slot("", "") is None


def test_compute_r_ratchet_stop_buy_and_sell_tiers_and_monotonicity():
    # Buy: entry 100, initial_sl 90 -> R = 10
    # At +0.80R (108.0): below +0.85R trigger
    sl, _ = compute_r_ratchet_stop(
        direction="buy",
        entry_price=100.0,
        initial_sl=90.0,
        current_sl=90.0,
        favorable_price=108.0,
        override_cfg=AI_R_RATCHET_OVERRIDE,
    )
    assert sl is None

    # At +0.85R (108.5): locks +0.10R = 101.0
    sl, reason = compute_r_ratchet_stop(
        direction="buy",
        entry_price=100.0,
        initial_sl=90.0,
        current_sl=90.0,
        favorable_price=108.5,
        override_cfg=AI_R_RATCHET_OVERRIDE,
    )
    assert sl == pytest.approx(101.0)
    assert "0.10R" in reason

    # At +1.35R (113.5): ratchets to +0.65R = 106.5
    sl2, reason2 = compute_r_ratchet_stop(
        direction="buy",
        entry_price=100.0,
        initial_sl=90.0,
        current_sl=101.0,
        favorable_price=113.5,
        override_cfg=AI_R_RATCHET_OVERRIDE,
    )
    assert sl2 == pytest.approx(106.5)
    assert "0.65R" in reason2

    # Never loosens an already tighter manual stop (107.0 > 106.5)
    sl_no_loosen, _ = compute_r_ratchet_stop(
        direction="buy",
        entry_price=100.0,
        initial_sl=90.0,
        current_sl=107.0,
        favorable_price=113.5,
        override_cfg=AI_R_RATCHET_OVERRIDE,
    )
    assert sl_no_loosen is None

    # Sell: entry 100, initial_sl 110 -> R = 10; +1.40R (86.0) locks +0.65R = 93.5
    sl_sell, _ = compute_r_ratchet_stop(
        direction="sell",
        entry_price=100.0,
        initial_sl=110.0,
        current_sl=110.0,
        favorable_price=86.0,
        override_cfg=AI_R_RATCHET_OVERRIDE,
    )
    assert sl_sell == pytest.approx(93.5)

    # Zero-distance initial_sl fails closed
    sl_zero, _ = compute_r_ratchet_stop(
        direction="buy",
        entry_price=100.0,
        initial_sl=100.0,
        current_sl=100.0,
        favorable_price=105.0,
        override_cfg=AI_R_RATCHET_OVERRIDE,
    )
    assert sl_zero is None


def test_parse_trailing_override_handles_dict_json_and_malformed():
    assert parse_trailing_override({"mode": "ai_r_ratchet"}) == {"mode": "ai_r_ratchet"}
    assert parse_trailing_override(json.dumps({"mode": "metals_m15_be65"})) == {"mode": "metals_m15_be65"}
    assert parse_trailing_override("not-json") == {}
    assert parse_trailing_override("[1, 2]") == {}
    assert parse_trailing_override(None) == {}


def test_risk_and_trading_config_defaults_and_bounds():
    rc = RiskConfig()
    tc = TradingConfig()
    assert rc.ai_risk_multiplier == DEFAULT_AI_RISK_MULTIPLIER == 1.0
    assert tc.allow_hedging is DEFAULT_ALLOW_HEDGING is False
    assert RiskConfig(us_equity_max_concurrent=0).us_equity_max_concurrent == 0

    with pytest.raises(ValidationError):
        RiskConfig(ai_risk_multiplier=0.05)
    with pytest.raises(ValidationError):
        RiskConfig(ai_risk_multiplier=2.0)

    assert validate_config_key("risk.ai_risk_multiplier") is None
    assert validate_config_key("trading.allow_hedging") is None


def test_ports_and_bootstrap_register_unified_threshold_and_factor_families():
    assert get_strategy_factor_family("ai_confluence") == "ai_discretionary"
    assert get_strategy_factor_family("london_gold_breakout") == "trend_metals"

    RiskPortRegistry.reset()
    assert get_default_unified_threshold_calculator() is None
    ensure_risk_ports_registered({})
    assert get_default_unified_threshold_calculator() is not None
