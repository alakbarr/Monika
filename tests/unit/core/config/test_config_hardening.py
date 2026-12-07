from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from pydantic import ValidationError

from monika.core.config.hot_reload import ConfigReloader
from monika.core.config.migrations import CURRENT_CONFIG_VERSION, DEFAULT_SUBSETS, migrate_config
from monika.core.config.profile_applicator import ProfileApplicator
from monika.core.config.risk_defaults import DEFAULT_VIX_THRESHOLDS
from monika.core.config.schemas import PaperTradingConfig, RiskConfig, TradingAgentConfig, VixThresholdsConfig
from monika.core.config.settings import load_all_config, load_settings


def test_example_yaml_passes_strict_extra_forbid_and_lacks_dead_keys():
    raw_example = yaml.safe_load(Path("config/settings.example.yaml").read_text(encoding="utf-8"))
    assert "notification_events" not in raw_example["telegram"]
    assert "broker" not in raw_example["execution"]
    assert raw_example["execution"]["ibkr"]["port"] == 7497
    assert raw_example["execution"]["ibkr"]["allow_live_ports"] is False
    assert "enable_legacy_turn6_tool_stubbing" not in raw_example["harness"]
    assert "enable_prefetch_distillation" not in raw_example["harness"]
    assert "groq:groq-compound-mini" not in raw_example["benchmark"]["tiers"]["small_free_local"]["models"]

    loaded = load_all_config("config/settings.example.yaml", validate=True)
    validated = TradingAgentConfig.model_validate(loaded)
    assert validated.trading is not None
    assert validated.trading.risk is not None
    assert validated.trading.risk.vix_thresholds is not None
    assert validated.trading.risk.vix_thresholds.normal == DEFAULT_VIX_THRESHOLDS["normal"]
    assert validated.trading.risk.vix_thresholds.pause == DEFAULT_VIX_THRESHOLDS["pause"]


def test_strict_extra_forbid_rejects_typos_and_enforces_vix_order():
    with pytest.raises(ValidationError):
        TradingAgentConfig.model_validate({"tradng": {"auto_execute": False}})
    with pytest.raises(ValidationError):
        TradingAgentConfig.model_validate({"trading": {"risk": {"max_daily_drawdown_pct_typo": 3.0}}})
    with pytest.raises(ValidationError):
        TradingAgentConfig.model_validate({"execution": {"broker": "mt5"}})
    with pytest.raises(ValidationError):
        TradingAgentConfig.model_validate({"paper_trading": {"unknown_pt_flag": True}})
    with pytest.raises(ValidationError):
        TradingAgentConfig.model_validate({"telegram": {"unknown_tg_flag": True}})
    with pytest.raises(ValidationError):
        TradingAgentConfig.model_validate({"harness": {"unknown_harness_flag": True}})
    with pytest.raises(ValidationError):
        VixThresholdsConfig(normal=30.0, caution=25.0, defensive=35.0, pause=40.0)

    # TaskRoleConfig accepts multi-slot provider routing dict & force_live_override bool
    cfg_valid = TradingAgentConfig.model_validate(
        {
            "trading": {"force_live_override": False},
            "execution": {"force_live_override": False},
            "llm": {
                "task_roles": {
                    "stage1_fundamental": {
                        "primary": "gemini-3.5-flash-lite",
                        "provider": {"primary": "gemini", "fallback_1": "openrouter"},
                    }
                }
            },
        }
    )
    assert cfg_valid.trading is not None and cfg_valid.trading.force_live_override is False
    assert cfg_valid.execution is not None and cfg_valid.execution.force_live_override is False


def test_migrate_config_strips_dead_keys_and_is_idempotent():
    for dead_subset in ("learning_loop", "token_budget", "evals"):
        assert dead_subset not in DEFAULT_SUBSETS

    legacy = {
        "_config_version": 2,
        "token_budget": {"monthly_limit_usd": 120.0, "daily_limit_usd": 8.0},
        "learning_loop": {"auto_promote_playbooks": True},
        "execution": {"broker": "mt5", "ibkr": {"enabled": False, "port": 7497}, "adapter_type": "live"},
        "telegram": {"enabled": False, "notification_events": ["order_executed"]},
        "harness": {"enable_legacy_turn6_tool_stubbing": False, "enable_prefetch_distillation": False},
        "trading": {"risk": {"max_drawdown_pct": 4.5}},
    }
    migrated, modified = migrate_config(legacy)
    assert modified is True
    assert migrated["_config_version"] == CURRENT_CONFIG_VERSION
    assert "token_budget" not in migrated
    assert "learning_loop" not in migrated
    assert "broker" not in migrated["execution"]
    assert migrated["execution"]["ibkr"]["port"] == 7497
    assert "notification_events" not in migrated["telegram"]
    assert "enable_legacy_turn6_tool_stubbing" not in migrated["harness"]
    assert "enable_prefetch_distillation" not in migrated["harness"]
    assert migrated["cost_tracking"]["monthly_budget_usd"] == 120.0
    assert migrated["trading"]["risk"]["max_daily_drawdown_percent"] == 4.5
    TradingAgentConfig.model_validate(migrated)

    migrated_again, modified_again = migrate_config(migrated)
    assert modified_again is False
    assert migrated_again == migrated


def test_lkg_good_backup_never_poisoned_by_invalid_schema_and_recovers_syntax_errors(tmp_path: Path):
    from monika.core.config.settings import save_lkg_good_backup

    cfg_path = tmp_path / "settings.yaml"
    good_path = tmp_path / "settings.yaml.good"
    valid_text = yaml.safe_dump({"app_name": "ValidLKG", "trading": {"risk": {"max_daily_drawdown_percent": 3.5}}})
    cfg_path.write_text(valid_text, encoding="utf-8")

    # Read-only load_settings must NEVER create or mutate .good as a read side-effect
    loaded = load_settings(str(cfg_path), validate=True)
    assert loaded["app_name"] == "ValidLKG"
    assert not good_path.exists()

    # Explicit config save creates validated .good backup
    save_lkg_good_backup(str(cfg_path), valid_text)
    assert good_path.exists()
    original_good_text = good_path.read_text(encoding="utf-8")

    # Overwrite with syntactically valid YAML that fails schema validation (extra="forbid" / out of bounds)
    invalid_schema_text = yaml.safe_dump(
        {"app_name": "PoisonAttempt", "trading": {"risk": {"max_daily_drawdown_percent": 99.0}}}
    )
    cfg_path.write_text(invalid_schema_text, encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid configuration"):
        load_settings(str(cfg_path), validate=True)
    assert good_path.read_text(encoding="utf-8") == original_good_text

    # Even with validate=False, .good must not be poisoned by schema-invalid content
    load_settings(str(cfg_path), validate=False)
    assert good_path.read_text(encoding="utf-8") == original_good_text

    # Corrupt YAML syntax recovers from preserved .good backup
    cfg_path.write_text("app_name: [\nbroken", encoding="utf-8")
    recovered = load_settings(str(cfg_path), validate=True)
    assert recovered["app_name"] == "ValidLKG"


def test_hot_reload_tracks_split_risk_yaml_and_rejects_invalid_split(tmp_path: Path):
    cfg_path = tmp_path / "settings.yaml"
    risk_path = tmp_path / "risk.yaml"
    cfg_path.write_text(yaml.safe_dump({"trading": {"cost_mode": "standard"}}), encoding="utf-8")
    risk_path.write_text(yaml.safe_dump({"max_daily_drawdown_percent": 3.0}), encoding="utf-8")

    mock_gate = MagicMock()
    mock_gate.settings = {"trading": {}}
    received: list[dict] = []
    reloader = ConfigReloader(str(cfg_path), risk_gate=mock_gate, subscribers=[received.append])

    assert reloader.check_and_reload() is False

    # Edit split risk.yaml only (settings.yaml untouched!) -> must detect and validate
    prev_mtime = risk_path.stat().st_mtime
    risk_path.write_text(yaml.safe_dump({"max_daily_drawdown_percent": 4.2}), encoding="utf-8")
    os.utime(risk_path, (prev_mtime + 5.0, prev_mtime + 5.0))
    assert reloader.check_and_reload() is True
    assert len(received) == 1
    assert received[0]["trading"]["risk"]["max_daily_drawdown_percent"] == 4.2
    mock_gate.update_parameters.assert_called_once()

    # Invalid edit to risk.yaml fails closed and leaves previous state intact
    risk_path.write_text(yaml.safe_dump({"unknown_split_key": 123}), encoding="utf-8")
    os.utime(risk_path, (prev_mtime + 10.0, prev_mtime + 10.0))
    mock_gate.reset_mock()
    assert reloader.check_and_reload() is False
    mock_gate.update_parameters.assert_not_called()

    # Concurrent reload & subscribe does not race
    errors: list[Exception] = []

    def _worker() -> None:
        try:
            for _ in range(5):
                reloader.check_and_reload()
                reloader.subscribe(lambda _c: None)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_profile_applicator_uses_active_groq_models():
    for profile in ("simple_task_high_freq", "low_latency_smart", "low_latency_cheap", "high_analysis_high_freq"):
        roles = ProfileApplicator.build_task_roles_config(
            profile_key=profile,
            available_providers={"groq": True},
        )
        for role_name, role_cfg in roles.items():
            primary = role_cfg["primary"]
            fb1 = role_cfg.get("fallback_1")
            assert "groq-compound" not in primary, f"{profile}/{role_name} used deprecated primary {primary}"
            assert "groq-compound" not in str(fb1), f"{profile}/{role_name} used deprecated fallback {fb1}"
        assert roles["stage1_fundamental"]["primary"] == "groq-qwen3.8-27b"
        assert roles["decision_news_realtime"]["primary"] == "groq-gpt-oss-20b"


def test_wave4a_risk_and_paper_config_ssot_fields_and_migrations():
    """Verify every domain/risk config key validates under strict RiskConfig(extra='forbid')."""
    cfg = RiskConfig.model_validate(
        {
            "max_positions_per_factor_family": 3,
            "metals_breakout_max_concurrent": 1,
            "metals_trend_max_concurrent": 1,
            "is_cent_account": True,
            "broker_timezone": "America/New_York",
            "broker_rollover_hour": 17,
            "correlation_rolling_days": 30,
            "correlation_threshold": 0.65,
            "volatility_parity": {"enabled": True},
            "min_edge_to_slippage_ratio": 1.25,
            "slippage_sandbox_enabled": True,
            "min_risk_multiplier_floor": 0.25,
            "min_margin_level_pct": 250.0,
        }
    )
    assert cfg.correlation_rolling_days == 30
    assert cfg.volatility_parity is not None and cfg.volatility_parity.enabled is True
    with pytest.raises(ValidationError):
        PaperTradingConfig.model_validate({"allow_offline_spread_skip": False})

    # Legacy alias normalization before Pydantic validation
    migrated, _notes = migrate_config(
        {
            "config_version": CURRENT_CONFIG_VERSION,
            "trading": {
                "risk": {
                    "max_weekly_drawdown_pct": 12.0,
                    "max_lot_size": 2.5,
                }
            },
        }
    )
    risk_section = migrated["trading"]["risk"]
    assert "max_weekly_drawdown_pct" not in risk_section
    assert "max_lot_size" not in risk_section
    assert risk_section["max_weekly_drawdown_percent"] == 12.0
    assert risk_section["max_lot_per_symbol"] == 2.5
    assert RiskConfig.model_validate(risk_section).max_lot_per_symbol == 2.5
    assert DEFAULT_VIX_THRESHOLDS["defensive"] == 30
    assert DEFAULT_VIX_THRESHOLDS["pause"] == 40


def test_v4_migration_consolidates_and_strips_retired_keys():
    from monika.core.analytics.pricing import cost_usd
    from monika.core.config.schemas import AlphaDiscoveryConfig, BenchmarkConfig

    assert AlphaDiscoveryConfig().max_drawdown_limit == 20.0
    assert BenchmarkConfig().default_judge_model == "openrouter:google/gemini-4-neon"
    assert BenchmarkConfig().default_reference_model == "openrouter:google/gemini-4-neon"
    assert cost_usd("gemini-4-hydrogen", 1_000_000, 0, is_direct_free_tier=False) == pytest.approx(1.5)
    assert cost_usd("gemini-4-neon", 1_000_000, 0, is_direct_free_tier=False) == pytest.approx(3.0)
    assert cost_usd("google/gemini-4-neon", 1_000_000, 0) == pytest.approx(3.0)
    assert cost_usd("gemini-4-neon-openrouter", 1_000_000, 0) == pytest.approx(3.0)
    assert cost_usd("gemini-4-carbon", 1_000_000, 0, is_direct_free_tier=False) == pytest.approx(4.0)
    assert cost_usd("google/gemini-4-carbon", 1_000_000, 0) == pytest.approx(4.0)
    assert cost_usd("gemini-4-argon", 1_000_000, 0, is_direct_free_tier=False) == pytest.approx(4.0)

    legacy_v3 = {
        "_config_version": 3,
        "risk_per_trade_pct": "nan_str",
        "claude": {"fundamental_model_escalation": "claude-opus-5", "stage2_max_tool_turns": 25},
        "analysis": {
            "stage2_max_bundle_chars": 14000,
            "stage2_max_tool_turns": 20,
            "agentic": {"enabled": True, "allow_web_search_escalation": True},
        },
        "progressive_tools": {"enabled": True},
        "paper_trading": {"enabled": True, "allow_offline_spread_skip": False},
        "trading": {
            "paper_trading": {"enabled": False, "min_trades_for_live": 50, "streak_loss_policy": "warn_and_scale"},
            "schedule": {"price_fetch_minutes": 2},
            "edge_strategy": {"gap_fade": {"enabled": False, "min_gap_pips": {"EURUSD": 15.0}}},
            "timesfm": {
                "enabled": True,
                "sizing_tail_risk_adjustment": True,
                "expectancy_gate": {"enabled": True, "min_probabilistic_expectancy": 1.05},
            },
            "position_review": {"auto_close_require_negative_pnl": True},
            "position_guardian": {"close_if_near_event_minutes": 15},
            "weekend_management": {"alert_hour_utc": 17},
        },
        "execution": {
            "mt5_linux_host": "127.0.0.1",
            "max_analysis_age_hours": 0.5,
            "max_analysis_age_for_execute_minutes": 30,
        },
        "scraping": {"rate_limit_seconds": 5, "finnhub_calendar_fallback": {}},
        "context_compaction": {"enabled": True, "synthesis_threshold": 0.75, "emergency_threshold": 0.9},
        "ssvp": {"enabled": True, "require_adjudication_in_rationale": True, "context_split_detection": True},
        "adversarial_check": {"enabled": True, "hard_block_on_rr_error": True},
        "agent_architecture": {"debate_rounds": 2, "risk_debate_rounds": 1, "memory_reflection": True},
        "pattern_similarity": {
            "enabled": True,
            "significance_level": 0.05,
            "auto_bootstrap": {"seed_macro_milestones": True},
        },
        "scenario_tree": {"enabled": True, "branch_types": ["bull"], "persist_trees": True},
        "llm": {"stage_timeout_seconds": 900.0},
        "backtest": {"min_bars_between_signals": 10},
        "ui": {"theme": "retro_vintage", "steer_mode": "one-at-a-time"},
    }
    migrated, was_mod = migrate_config(legacy_v3)
    assert was_mod is True
    assert migrated["_config_version"] == CURRENT_CONFIG_VERSION
    assert "risk_per_trade_pct" not in migrated
    assert "claude" not in migrated
    assert "progressive_tools" not in migrated
    assert "paper_trading" not in migrated["trading"]
    assert migrated["paper_trading"]["enabled"] is True
    assert migrated["paper_trading"]["min_trades_for_live"] == 50
    assert migrated["analysis"]["fundamental_model_escalation"] == "claude-opus-5"
    assert migrated["analysis"]["stage2_max_tool_turns"] == 20
    validated = TradingAgentConfig.model_validate(migrated)
    assert validated.config_version == CURRENT_CONFIG_VERSION

    # Idempotence on already-clean v4 config
    migrated2, was_mod2 = migrate_config(migrated)
    assert was_mod2 is False
    assert migrated2 == migrated

    # Raw deprecated roots & retired dead keys are rejected fail-closed
    for bad in (
        {"claude": {"fundamental_model_escalation": "claude-opus-5"}},
        {"progressive_tools": {"enabled": True}},
        {"ui": {"steer_mode": "one-at-a-time"}},
        {"ssvp": {"require_adjudication_in_rationale": True}},
        {"execution": {"mt5_linux_host": "127.0.0.1"}},
    ):
        with pytest.raises(ValidationError):
            TradingAgentConfig.model_validate(bad)

    # Edge branches for _consolidate_v4_paper_trading & _cleanup_legacy_keys
    m_bool_root, _ = migrate_config({"_config_version": 3, "paper_trading": False, "trading": {"paper_trading": True}})
    assert m_bool_root["paper_trading"] == {"enabled": False}
    m_no_root, _ = migrate_config({"_config_version": 3, "trading": {"paper_trading": True}})
    assert m_no_root["paper_trading"] == {"enabled": True}
    m_non_dict_nested, _ = migrate_config(
        {
            "_config_version": 3,
            "paper_trading": "bad",
            "trading": {"paper_trading": "bad", "edge_strategy": "bad"},
            "claude": "bad",
        }
    )
    assert m_non_dict_nested["paper_trading"] == {"enabled": True}
    m_non_dict_analysis, _ = migrate_config(
        {"_config_version": 4, "claude": {"stage2_max_tool_turns": 15}, "analysis": "bad"}
    )
    assert "claude" not in m_non_dict_analysis
    # Validating active runtime keys registered in v4 strict schemas
    TradingAgentConfig.model_validate(
        {
            "_config_version": 4,
            "cron": {"allow_shell_execution": False},
            "harness": {
                "per_turn_timeout_seconds": 300.0,
                "unified_loop_enabled": True,
                "preserve_tool_prefix_order": True,
            },
            "context_compaction": {
                "enabled": True,
                "spill_threshold_tokens": 4000,
                "tool_condense_threshold_tokens": 2000,
            },
            "trading": {
                "24_7_assets": ["BTCUSD"],
                "dry_run": False,
                "default_leverage": 100.0,
                "position_guardian_interval_seconds": 60,
                "inline_bull_desk_swarm": True,
                "schedule": {
                    "macro_data_refresh_minutes": 30,
                    "macro_data_fetch_timeout_seconds": 120,
                    "market_data_sync_interval_seconds": 180,
                },
                "timesfm": {"expectancy_gate": {"swing_exempt_strategies": ["tsm_momentum"]}},
                "edge_strategy": {"tsm_momentum": {"lookback_short": 20, "lookback_med": 60, "lookback_long": 120}},
            },
            "execution": {
                "expected_trade_mode": "DEMO",
                "max_trigger_slippage_pct": 0.5,
                "rate_limiter": {},
                "reconciliation": {},
                "reconciliation_interval_seconds": 60,
            },
            "alpha_discovery": {"startup_delay_seconds": 60.0, "max_drawdown_limit": 20.0},
            "strategy_synthesis": {"startup_delay_seconds": 90.0, "target_symbols": ["EURUSD"], "concepts": ["trend"]},
            "news_classification": {
                "batch_size": 25,
                "batch_timeout_seconds": 35.0,
                "max_classify_items": 400,
                "max_pass_seconds": 75.0,
                "watcher_timeout_seconds": 90.0,
            },
            "ssvp": {"cot_divergence_thresholds": {"EURUSD": 0.2}},
            "search": {"max_cache_size": 500},
            "adversarial_check": {"fail_closed": True},
            "telegram": {"streaming": False},
            "scraping": {"tradingview_watchlist_id": "wl-1"},
            "backtest": {"use_execution_service": True},
            "cost_tracking": {"daily_token_limit": 4_000_000},
            "data_retention_days": {"smc_zones": 60, "order_events": 90, "trading_state_logs": 30},
        }
    )
