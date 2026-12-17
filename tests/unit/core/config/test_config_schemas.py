"""
Unit tests for Pydantic Configuration Schemas (H6) and Modular Split (I8).
"""

import pytest
import tempfile
import os
import yaml
from pydantic import ValidationError
from monika.core.config.schemas import (
    BenchmarkConfig,
    EvalsConfig,
    HarnessConfig,
    MemorySupervisorConfig,
    RiskConfig,
    TradingAgentConfig,
)
from monika.core.config.settings import _deep_merge, load_settings, validate_config


def test_h6_risk_config_valid_bounds():
    """H6: Valid risk parameters pass schema validation."""
    valid_data = {
        "max_daily_drawdown_percent": 3.0,
        "max_weekly_drawdown_percent": 6.0,
        "max_concurrent_positions": 5,
        "max_portfolio_heat_pct": 4.0,
        "min_rr_ratio": 1.5,
    }
    cfg = RiskConfig.model_validate(valid_data)
    assert cfg.max_daily_drawdown_percent == 3.0
    assert cfg.min_rr_ratio == 1.5


def test_h6_risk_config_invalid_bounds_rejected():
    """H6: Out-of-bounds risk parameters raise ValidationError."""
    # Drawdown too extreme (> 15%)
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"max_daily_drawdown_percent": 25.0})

    # Drawdown too small (< 0.5%)
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"max_daily_drawdown_percent": 0.1})

    # Risk-reward too low (< 0.5)
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"min_rr_ratio": 0.2})


def test_h6_trading_agent_config_nested_validation():
    """H6: TradingAgentConfig automatically validates nested trading.risk dictionary."""
    valid_settings = {
        "app_name": "AI Trading Agent",
        "trading": {
            "risk": {
                "max_daily_drawdown_percent": 4.0,
                "min_rr_ratio": 2.0,
            }
        },
    }
    validated = validate_config(valid_settings)
    assert validated.app_name == "AI Trading Agent"

    # Invalid nested risk must fail
    invalid_settings = {
        "trading": {
            "risk": {
                "max_daily_drawdown_percent": 50.0  # Violates <= 15.0
            }
        }
    }
    with pytest.raises(ValueError):
        validate_config(invalid_settings)


def test_i8_deep_merge():
    """I8: _deep_merge merges nested dicts properly without overwriting unmentioned keys."""
    base = {
        "trading": {
            "cost_mode": "standard",
            "risk": {"max_daily_drawdown_percent": 3.0, "max_concurrent_positions": 5},
        },
        "llm": {"providers": {"openai": {"enabled": True}}},
    }
    overlay = {
        "trading": {
            "risk": {"max_daily_drawdown_percent": 4.5}  # Override one field
        },
        "scheduler": {"news_check_minutes": 10},
    }
    merged = _deep_merge(base, overlay)
    assert merged["trading"]["cost_mode"] == "standard"
    assert merged["trading"]["risk"]["max_concurrent_positions"] == 5
    assert merged["trading"]["risk"]["max_daily_drawdown_percent"] == 4.5
    assert merged["scheduler"]["news_check_minutes"] == 10
    assert merged["llm"]["providers"]["openai"]["enabled"] is True


def test_i8_modular_split_loading():
    """I8: load_settings merges modular split files (e.g. risk.yaml) if present."""
    with tempfile.TemporaryDirectory() as tmpdir:
        main_yaml = os.path.join(tmpdir, "settings.yaml")
        risk_yaml = os.path.join(tmpdir, "risk.yaml")

        with open(main_yaml, "w", encoding="utf-8") as f:
            yaml.dump({"app_name": "Split Test", "trading": {"risk": {"max_concurrent_positions": 2}}}, f)

        # Modular risk.yaml overrides max_daily_drawdown_percent
        with open(risk_yaml, "w", encoding="utf-8") as f:
            yaml.dump({"max_daily_drawdown_percent": 5.0}, f)

        settings = load_settings(main_yaml, validate=True)
        assert settings["app_name"] == "Split Test"
        assert settings["trading"]["risk"]["max_concurrent_positions"] == 2
        assert settings["trading"]["risk"]["max_daily_drawdown_percent"] == 5.0


def test_m3_m4_complete_schemas_and_return_model():
    """M-3 & M-4: Schemas validate execution, indicators, trading, and return_model works."""
    raw_data = {
        "app_name": "Full Schema Test",
        "execution": {
            "max_price_staleness_seconds": 90,
            "adapter_type": "live",
        },
        "indicators": {
            "rsi_period": 14,
            "bollinger_std": 2.5,
        },
        "trading": {
            "auto_execute": False,
            "min_paper_win_rate_pct": 60.0,
            "risk": {
                "max_daily_drawdown_percent": 3.5,
            },
        },
    }
    model = validate_config(raw_data)
    assert isinstance(model, TradingAgentConfig)
    assert model.execution.max_price_staleness_seconds == 90
    assert model.indicators.bollinger_std == 2.5
    assert model.trading.min_paper_win_rate_pct == 60.0

    # Invalid execution staleness (< 5s) must fail
    with pytest.raises(ValueError):
        validate_config({"execution": {"max_price_staleness_seconds": 1}})


def test_subscriptable_config_dict_mapping_parity():
    """Verify RiskConfig rejects extra keys (extra='forbid') while SubscriptableConfig keeps dict-like mapping parity."""
    from pydantic import ConfigDict
    from monika.core.config.schemas import SubscriptableConfig

    class _DynamicSubscriptable(SubscriptableConfig):
        model_config = ConfigDict(extra="allow")
        max_daily_drawdown_percent: float = 3.5

    # RiskConfig must reject unknown keys strictly (A4)
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"max_daily_drawdown_percent": 3.5, "custom_extra_key": "active_val"})

    valid_cfg = RiskConfig.model_validate({"max_daily_drawdown_percent": 3.5, "max_weekly_drawdown_percent": 7.0})
    assert valid_cfg["max_daily_drawdown_percent"] == 3.5
    assert valid_cfg.get("max_weekly_drawdown_percent") == 7.0
    assert valid_cfg.get("non_existent", "fallback") == "fallback"
    assert "max_daily_drawdown_percent" in valid_cfg
    assert "totally_missing" not in valid_cfg

    dyn_cfg = _DynamicSubscriptable.model_validate(
        {"max_daily_drawdown_percent": 3.5, "custom_extra_key": "active_val"}
    )
    assert dyn_cfg["custom_extra_key"] == "active_val"
    assert "custom_extra_key" in dyn_cfg
    keys = dyn_cfg.keys()
    assert "max_daily_drawdown_percent" in keys
    assert "custom_extra_key" in keys

    items = dict(dyn_cfg.items())
    assert items["max_daily_drawdown_percent"] == 3.5
    assert items["custom_extra_key"] == "active_val"
    assert len(dyn_cfg.values()) == len(keys)


def test_harness_evals_benchmark_schemas():
    """Verify HarnessConfig, EvalsConfig, and BenchmarkConfig validation and integration."""
    harness = HarnessConfig.model_validate(
        {
            "compaction_cooldown_seconds": 60.0,
            "max_context_chars": 50000,
            "retain_recent_turns": 3,
        }
    )
    assert harness.compaction_cooldown_seconds == 60.0
    assert harness.max_context_chars == 50000
    assert harness.retain_recent_turns == 3

    evals = EvalsConfig.model_validate({"simulation_clock_enabled": False})
    assert evals.simulation_clock_enabled is False

    benchmark = BenchmarkConfig.model_validate({"max_drift_pct": 20.0})
    assert benchmark.max_drift_pct == 20.0

    # Integration via TradingAgentConfig
    raw = {
        "app_name": "TestHarnessApp",
        "harness": {"compaction_cooldown_seconds": 90.0},
        "evals": {"simulation_clock_enabled": True},
        "benchmark": {"max_drift_pct": 12.5},
    }
    validated = validate_config(raw)
    assert validated.harness.compaction_cooldown_seconds == 90.0
    assert validated.evals.simulation_clock_enabled is True
    assert validated.benchmark.max_drift_pct == 12.5

    # Test invalid constraints
    with pytest.raises(ValidationError):
        HarnessConfig.model_validate({"max_context_chars": 100})  # < 1000

    with pytest.raises(ValidationError):
        BenchmarkConfig.model_validate({"max_drift_pct": -5.0})  # < 0.0


def test_memory_supervisor_config_schema():
    """Verify MemorySupervisorConfig valid and invalid bounds and integration in TradingAgentConfig."""
    cfg = MemorySupervisorConfig.model_validate(
        {
            "enabled": True,
            "warn_mb": 900.0,
            "compact_mb": 1100.0,
            "hard_limit_mb": 1500.0,
            "interval_seconds": 45.0,
            "cooldown_seconds": 180.0,
        }
    )
    assert cfg.enabled is True
    assert cfg.warn_mb == 900.0
    assert cfg.compact_mb == 1100.0
    assert cfg.hard_limit_mb == 1500.0
    assert cfg.interval_seconds == 45.0
    assert cfg.cooldown_seconds == 180.0

    # Integration in TradingAgentConfig
    raw = {
        "app_name": "TestMemoryApp",
        "memory_supervisor": {
            "warn_mb": 750.0,
            "compact_mb": 950.0,
            "hard_limit_mb": 1350.0,
        },
    }
    validated = validate_config(raw)
    assert validated.memory_supervisor is not None
    assert validated.memory_supervisor.warn_mb == 750.0
    assert validated.memory_supervisor.compact_mb == 950.0
    assert validated.memory_supervisor.hard_limit_mb == 1350.0

    # Test invalid constraints
    with pytest.raises(ValidationError):
        MemorySupervisorConfig.model_validate({"warn_mb": 10.0})  # < 50.0

    with pytest.raises(ValidationError):
        MemorySupervisorConfig.model_validate({"interval_seconds": 0.5})  # < 1.0


def test_news_classification_config_decision_concurrency_bounds():
    """Verify NewsClassificationConfig validates decision_max_concurrency default and 1..10 bounds."""
    from monika.core.config._schemas_platform import NewsClassificationConfig

    default_cfg = NewsClassificationConfig.model_validate({})
    assert default_cfg.decision_max_concurrency == 4

    custom_cfg = NewsClassificationConfig.model_validate({"decision_max_concurrency": 8})
    assert custom_cfg.decision_max_concurrency == 8

    with pytest.raises(ValidationError):
        NewsClassificationConfig.model_validate({"decision_max_concurrency": 0})

    with pytest.raises(ValidationError):
        NewsClassificationConfig.model_validate({"decision_max_concurrency": 11})


def test_scanner_and_partial_trailing_stop_and_cluster_risk_schemas():
    """Verify V7 ScannerConfig, TrailingStopConfig partial-TP geometry, and RiskConfig cluster limits."""
    from monika.core.config.schemas import ScannerConfig, TrailingStopConfig

    ts_default = TrailingStopConfig.model_validate({})
    assert ts_default.partial_tp_enabled is True
    assert ts_default.partial_tp1_fraction == 0.60
    assert ts_default.partial_tp1_atr_multiple == 1.00
    assert ts_default.runner_tp2_atr_multiple == 2.25

    with pytest.raises(ValidationError):
        TrailingStopConfig.model_validate({"partial_tp1_atr_multiple": 2.5, "runner_tp2_atr_multiple": 2.0})

    sc_default = ScannerConfig.model_validate({})
    assert sc_default.profile == "dual_tf_core"
    assert sc_default.universe_mode == "mt5_liquid"
    assert sc_default.max_spread_atr_ratio == 0.12

    sc_custom = ScannerConfig.model_validate(
        {"profile": "all_4_multitf", "min_llm_candidates": 2, "max_llm_candidates": 12}
    )
    assert sc_custom.profile == "all_4_multitf"

    with pytest.raises(ValidationError):
        ScannerConfig.model_validate({"min_llm_candidates": 8, "max_llm_candidates": 4})

    risk_cfg = RiskConfig.model_validate({"max_concurrent_positions_per_cluster": 3})
    assert risk_cfg.max_concurrent_positions_per_cluster == 3

    validated = validate_config({"trading": {"scanner": {"profile": "dual_tf_core"}}})
    assert validated.trading is not None and validated.trading.scanner is not None


def test_risk_config_canonical_aliases_and_fail_closed_coalescing() -> None:
    """Verify RiskConfig resolves risk/drawdown aliases and coalesces conflicting limits fail-closed."""
    # Single alias maps to canonical value and exposes legacy attribute/subscript lookups
    alias_only = RiskConfig.model_validate({"max_risk_per_trade_percent": 0.75, "daily_drawdown_limit": 2.5})
    assert alias_only.risk_percent_per_trade == 0.75
    assert alias_only.max_risk_per_trade_percent == 0.75
    assert alias_only.risk_per_trade_pct == 0.75
    assert alias_only["max_risk_per_trade_percent"] == 0.75
    assert alias_only["risk_per_trade_pct"] == 0.75
    assert alias_only.max_risk_per_trade_pct == 0.75
    assert alias_only.max_daily_drawdown_percent == 2.5
    assert alias_only.daily_drawdown_limit == 2.5
    assert alias_only["daily_drawdown_limit"] == 2.5

    # Conflicting canonical vs alias limits must keep the stricter (min) bound
    stricter = RiskConfig.model_validate(
        {
            "risk_percent_per_trade": 2.0,
            "risk_per_trade_pct": 0.4,
            "max_daily_drawdown_percent": 4.0,
            "daily_drawdown_limit": 2.0,
        }
    )
    assert stricter.risk_percent_per_trade == 0.4
    assert stricter.max_daily_drawdown_percent == 2.0

    # Canonical None overridden when valid alias provided; alias None preserved cleanly
    none_canonical = RiskConfig.model_validate({"risk_percent_per_trade": None, "max_risk_per_trade_pct": 0.8})
    assert none_canonical.risk_percent_per_trade == 0.8
    none_alias = RiskConfig.model_validate({"max_risk_per_trade_percent": None})
    assert none_alias.risk_percent_per_trade is None
    canonical_with_none_alias = RiskConfig.model_validate({"risk_percent_per_trade": 1.25, "risk_per_trade_pct": None})
    assert canonical_with_none_alias.risk_percent_per_trade == 1.25

    # Unknown attribute still raises AttributeError (exercises super().__getattr__ path)
    with pytest.raises(AttributeError):
        _ = alias_only.nonexistent_risk_attribute

    # Non-dict input and unparseable canonical/alias inputs fail Pydantic validation cleanly
    with pytest.raises(ValidationError):
        RiskConfig.model_validate("not_a_dict")

    # Out-of-bounds or non-finite values MUST fail closed even when a valid sibling alias exists
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"max_daily_drawdown_percent": 99.0, "daily_drawdown_limit": 4.0})
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"risk_percent_per_trade": 1.0, "risk_per_trade_pct": float("nan")})
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"risk_percent_per_trade": "invalid_num", "risk_per_trade_pct": 1.0})
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"risk_per_trade_pct": "invalid_num"})
