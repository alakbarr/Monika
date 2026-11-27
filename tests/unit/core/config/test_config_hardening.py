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
    assert PaperTradingConfig.model_validate({"allow_offline_spread_skip": False}).allow_offline_spread_skip is False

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
