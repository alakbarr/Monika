"""Comprehensive unit tests covering all remaining lines and branches in migrations.py and settings.py."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from monika.core.config import migrations, settings
from monika.core.config.schemas import TradingAgentConfig


# ---------------------------------------------------------------------------
# migrations.py
# ---------------------------------------------------------------------------


def test_migrations_all_remaining_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    non_dict: Any = "not_a_dict"
    assert migrations.get_config_version(non_dict) == 0

    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- item1\n- item2\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        migrations.require_parseable_config(list_yaml)

    # _cleanup_legacy_keys branches: non-dict token_budget, non-dict cost_tracking, already-set cost_tracking keys
    cleaned1 = migrations._cleanup_legacy_keys({"token_budget": "bad"})
    assert len(cleaned1) == 1
    cfg_ct: dict[str, Any] = {
        "token_budget": {"daily_limit_usd": 5, "monthly_limit_usd": 50},
        "cost_tracking": "bad",
    }
    migrations._cleanup_legacy_keys(cfg_ct)
    cfg_ct_existing: dict[str, Any] = {
        "token_budget": {"daily_limit_usd": 5},
        "cost_tracking": {"daily_budget_usd": 10},
    }
    migrations._cleanup_legacy_keys(cfg_ct_existing)
    assert cfg_ct_existing["cost_tracking"]["daily_budget_usd"] == 10

    # Root risk + None/existing fields for max_drawdown_pct, max_weekly_drawdown_pct, max_lot_size
    root_risk_cfg: dict[str, Any] = {
        "risk": {
            "max_drawdown_pct": None,
            "max_weekly_drawdown_pct": None,
            "max_lot_size": None,
        }
    }
    migrations._cleanup_legacy_keys(root_risk_cfg)
    assert root_risk_cfg["risk"] == {}

    existing_risk_cfg: dict[str, Any] = {
        "risk": {
            "max_drawdown_pct": 4.0,
            "max_daily_drawdown_percent": 3.0,
            "daily_drawdown_limit": 3.0,
            "max_weekly_drawdown_pct": 10.0,
            "max_weekly_drawdown_percent": 12.0,
            "max_lot_size": 2.0,
            "max_lot_per_symbol": 1.5,
        }
    }
    migrations._cleanup_legacy_keys(existing_risk_cfg)
    assert existing_risk_cfg["risk"]["max_daily_drawdown_percent"] == 3.0
    assert existing_risk_cfg["risk"]["max_weekly_drawdown_percent"] == 12.0
    assert existing_risk_cfg["risk"]["max_lot_per_symbol"] == 1.5

    # _cleanup_legacy_keys Decision Model role & benchmark tier migrations (100% branch sweep)
    assert migrations._cleanup_legacy_keys({"llm": "bad", "benchmark": "bad"}) == []
    assert migrations._cleanup_legacy_keys({"llm": {"task_roles": "bad"}, "benchmark": {"tiers": "bad"}}) == []
    dec_mig_cfg: dict[str, Any] = {
        "llm": {
            "task_roles": {
                "jev_news_realtime": {"primary": "gemini-decision-1"},
                "jev_exit_prescreen": {"primary": "old"},
                "decision_exit_prescreen": {"primary": "new"},
            }
        },
        "benchmark": {
            "tiers": {
                "system_one": {
                    "models": ["gemini-decision-1"],
                    "target_tasks": ["jev_news_realtime", "jev_news_realtime"],
                },
                "cheap_efficient": {"target_tasks": ["stage1_fundamental"]},
                "non_dict": "skip",
            }
        },
    }
    dec_cleaned = migrations._cleanup_legacy_keys(dec_mig_cfg)
    assert "decision_news_realtime" in dec_mig_cfg["llm"]["task_roles"]
    assert "jev_news_realtime" not in dec_mig_cfg["llm"]["task_roles"]
    assert dec_mig_cfg["llm"]["task_roles"]["decision_exit_prescreen"]["primary"] == "new"
    assert "decision_model" in dec_mig_cfg["benchmark"]["tiers"]
    assert "system_one" not in dec_mig_cfg["benchmark"]["tiers"]
    assert dec_mig_cfg["benchmark"]["tiers"]["decision_model"]["target_tasks"] == ["decision_news_realtime"]
    assert len(dec_cleaned) >= 4

    dec_dup_tier_cfg: dict[str, Any] = {
        "benchmark": {
            "tiers": {
                "system_one": {"models": ["old"]},
                "decision_model": {"models": ["new"], "target_tasks": ["jev_position_guard"]},
            }
        }
    }
    dup_cleaned = migrations._cleanup_legacy_keys(dec_dup_tier_cfg)
    assert dec_dup_tier_cfg["benchmark"]["tiers"]["decision_model"]["models"] == ["new"]
    assert dec_dup_tier_cfg["benchmark"]["tiers"]["decision_model"]["target_tasks"] == ["decision_position_guard"]
    assert any("Removed redundant legacy 'benchmark.tiers.system_one'" in msg for msg in dup_cleaned)

    # migrate_config v1 -> v3 hitting _apply_v1_to_v2 and _apply_v2_to_v3 branches
    v1_empty, mod1 = migrations.migrate_config({"_config_version": 1})
    assert mod1 is True and v1_empty["_config_version"] == migrations.CURRENT_CONFIG_VERSION

    v1_partial, _ = migrations.migrate_config(
        {
            "_config_version": 1,
            "execution": {"adapter_type": "paper"},
            "paper_trading": {"enabled": False, "initial_balance": 5000.0},
            "harness": {"retain_recent_turns": 5},
            "benchmark": "non_dict",
        }
    )
    assert v1_partial["execution"]["adapter_type"] == "paper"
    assert v1_partial["harness"]["retain_recent_turns"] == 5

    v1_nondict, _ = migrations.migrate_config({"_config_version": 1, "execution": "bad"})
    assert v1_nondict["execution"] == "bad"

    # migrate_settings branches: non-dict execution, partial harness, non-dict benchmark
    ms_out, _ = migrations.migrate_settings(
        {
            "_config_version": 1,
            "execution": "bad",
            "paper_trading": "bad",
            "harness": {"retain_recent_turns": 3},
            "benchmark": "bad",
        }
    )
    assert ms_out["harness"]["compaction_cooldown_seconds"] == 120.0

    # migrate_config non-dict, below floor, above current, missing registry entry
    assert migrations.migrate_config(non_dict) == ("not_a_dict", False)
    with pytest.raises(ValueError, match="below minimum supported floor"):
        migrations.migrate_config({"_config_version": -1})

    future_cfg = {"_config_version": 999}
    assert migrations.migrate_config(future_cfg) == (future_cfg, False)

    monkeypatch.delitem(migrations.MIGRATION_REGISTRY, 2)
    migrated_skip, was_mod = migrations.migrate_config({"_config_version": 1})
    assert was_mod is True and migrated_skip["_config_version"] == migrations.CURRENT_CONFIG_VERSION


# ---------------------------------------------------------------------------
# settings.py
# ---------------------------------------------------------------------------


def test_settings_resolve_config_path_and_env_interpolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cwd_dir = tmp_path / "cwd"
    cwd_dir.mkdir()
    monkeypatch.chdir(cwd_dir)

    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    monkeypatch.setattr("monika.core.config.settings.get_profiles_dir", lambda: profiles_dir)
    monkeypatch.setattr("monika.core.config.settings.get_config_dir", lambda: cfg_dir)

    marker = profiles_dir / "active_profile"
    marker.write_text("default", encoding="utf-8")
    # Neither cfg_dir nor relative config/ has files -> returns cfg_dir / settings.example.yaml
    assert settings.resolve_config_path() == str(cfg_dir / "settings.example.yaml")

    # Active profile missing settings.yaml
    (profiles_dir / "alpha").mkdir()
    marker.write_text("alpha", encoding="utf-8")
    assert settings.resolve_config_path() == str(cfg_dir / "settings.example.yaml")

    # Active profile marker read raises
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("denied")))
    assert settings.resolve_config_path() == str(cfg_dir / "settings.example.yaml")
    monkeypatch.undo()
    monkeypatch.chdir(cwd_dir)
    monkeypatch.setattr("monika.core.config.settings.get_profiles_dir", lambda: profiles_dir)
    monkeypatch.setattr("monika.core.config.settings.get_config_dir", lambda: cfg_dir)

    # Relative config/settings.example.yaml and config/settings.yaml
    rel_cfg_dir = cwd_dir / "config"
    rel_cfg_dir.mkdir()
    (rel_cfg_dir / "settings.example.yaml").write_text("app_name: ex\n", encoding="utf-8")
    assert settings.resolve_config_path() == "config/settings.example.yaml"
    (rel_cfg_dir / "settings.yaml").write_text("app_name: main\n", encoding="utf-8")
    assert settings.resolve_config_path() == "config/settings.yaml"

    # Canonical cfg_dir settings.yaml
    (cfg_dir / "settings.yaml").write_text("app_name: canonical\n", encoding="utf-8")
    assert settings.resolve_config_path() == str(cfg_dir / "settings.yaml")

    # _resolve_env_str 5-iteration exhaustion & self-referential break
    monkeypatch.setenv("CHAIN_1", "${CHAIN_2}")
    monkeypatch.setenv("CHAIN_2", "${CHAIN_3}")
    monkeypatch.setenv("CHAIN_3", "${CHAIN_4}")
    monkeypatch.setenv("CHAIN_4", "${CHAIN_5}")
    monkeypatch.setenv("CHAIN_5", "${CHAIN_6}")
    monkeypatch.setenv("CHAIN_6", "done")
    assert settings._resolve_env_str("${CHAIN_1}") == "${CHAIN_6}"

    monkeypatch.setenv("SELF_ENV", "${SELF_ENV}")
    assert settings._resolve_env_str("${SELF_ENV}") == "${SELF_ENV}"


def test_settings_save_lkg_and_graduation_parsers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MONIKA_DISABLE_CONFIG_LKG_WRITE", raising=False)
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text("app_name: lkg\n", encoding="utf-8")

    # Empty / non-existing / example / disabled paths
    assert settings.save_lkg_good_backup("") is None
    assert settings.save_lkg_good_backup(str(tmp_path / "missing.yaml"), "raw: 1") is None
    ex_file = tmp_path / "settings.example.yaml"
    ex_file.write_text("app_name: ex\n", encoding="utf-8")
    assert settings.save_lkg_good_backup(str(ex_file)) is None

    # Read error when raw_content is None
    real_open = open

    def _fail_open(file: Any, *args: Any, **kwargs: Any):
        if str(file) == str(cfg_file):
            raise OSError("read denied")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _fail_open)
    assert settings.save_lkg_good_backup(str(cfg_file)) is None
    monkeypatch.undo()

    # Write backup, then write identical digest (deduplicated early return)
    settings.save_lkg_good_backup(str(cfg_file))
    good_file = Path(f"{cfg_file}.good")
    assert good_file.exists()
    settings.save_lkg_good_backup(str(cfg_file))

    # Failure during replace + failure during tmp cleanup
    cfg_file.write_text("app_name: changed\n", encoding="utf-8")
    monkeypatch.setattr(os, "replace", lambda _s, _d: (_ for _ in ()).throw(OSError("replace err")))
    monkeypatch.setattr(os, "remove", lambda _p: (_ for _ in ()).throw(OSError("rm err")))
    settings.save_lkg_good_backup(str(cfg_file))
    monkeypatch.undo()

    # _parse_non_negative_int and _parse_win_rate_pct + get_paper_graduation_thresholds
    for bad_int in (None, True, -1, float("nan"), -1.0, 1.5, "", "abc", "nan", "-2", "2.5", object()):
        assert settings._parse_non_negative_int(bad_int) is None
    assert settings._parse_non_negative_int(3) == 3
    assert settings._parse_non_negative_int(4.0) == 4
    assert settings._parse_non_negative_int("5") == 5

    for bad_wr in (None, False, object(), "bad", float("inf"), -1.0, 101.0):
        assert settings._parse_win_rate_pct(bad_wr) is None
    assert settings._parse_win_rate_pct(0.0) == 0.0
    assert settings._parse_win_rate_pct(0.6) == 60.0
    assert settings._parse_win_rate_pct(62.5) == 62.5

    default_grad = settings.get_paper_graduation_thresholds(None)
    assert default_grad.min_trades == settings.DEFAULT_GRADUATION_MIN_TRADES
    fallback_grad = settings.get_paper_graduation_thresholds({})
    assert fallback_grad.min_win_rate_pct == settings.DEFAULT_GRADUATION_MIN_WIN_RATE_PCT
    custom_grad = settings.get_paper_graduation_thresholds(
        {"trading": {"min_paper_trades_before_live": 20, "min_paper_win_rate_pct": 0.65}}
    )
    assert custom_grad.min_trades == 20 and custom_grad.min_win_rate_pct == 65.0


def test_settings_load_settings_splits_plugins_sync_lkg_and_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Corrupt config with archive failure (shutil.copy2 raises) + .good recovery
    bad_cfg = tmp_path / "corrupt.yaml"
    bad_cfg.write_text("bad: [yaml\n", encoding="utf-8")
    good_cfg = tmp_path / "corrupt.yaml.good"
    good_cfg.write_text("app_name: recovered\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "copy2", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("copy fail")))
    rec = settings.load_settings(str(bad_cfg))
    assert rec["app_name"] == "recovered"
    monkeypatch.undo()

    # 2. Split configs (risk with trading + root risk, llm, scheduler, bad split), plugins dir
    split_dir = tmp_path / "split_case"
    split_dir.mkdir()
    main_yaml = split_dir / "settings.yaml"
    main_yaml.write_text(
        "\n".join(
            [
                "app_name: split_test",
                "paper_trading:",
                "  enabled: true",
                "timesfm:",
                "  enabled: false",
                "risk:",
                "  daily_drawdown_limit: 5.0",
                "trading:",
                "  symbols: ['EURUSD']",
                "  risk:",
                "    max_weekly_drawdown_percent: 12.0",
                "scheduler:",
                "  cycle_interval_hours: 4",
                "  news_check_minutes: 15",
                "  trigger_check_minutes: 5",
                "  cron_expression: '0 * * * *'",
                "plugins: invalid_non_dict",
            ]
        ),
        encoding="utf-8",
    )
    (split_dir / "risk.yaml").write_text("max_concurrent_positions: 3\n", encoding="utf-8")
    (split_dir / "llm.yaml").write_text("active_profile: low_latency_cheap\n", encoding="utf-8")
    (split_dir / "scheduler.yaml").write_text("bad: [unclosed\n", encoding="utf-8")

    plugins_dir = split_dir / "plugins"
    plugins_dir.mkdir()
    (plugins_dir / "readme.txt").write_text("ignore", encoding="utf-8")
    (plugins_dir / "list_plugin.yaml").write_text("- a\n- b\n", encoding="utf-8")
    (plugins_dir / "good_plugin.yml").write_text("enabled: true\n", encoding="utf-8")
    (plugins_dir / "bad_plugin.yaml").write_text("bad: [unclosed\n", encoding="utf-8")

    loaded = settings.load_settings(str(main_yaml))
    assert loaded["risk"]["max_concurrent_positions"] == 3
    assert loaded["trading"]["risk"]["max_concurrent_positions"] == 3
    assert loaded["plugins"]["good_plugin"] == {"enabled": True}
    assert loaded["trading"]["asset_universe"] == ["EURUSD"]

    # 3. Dict-based load_settings covering root risk only + trading.asset_universe -> symbols + quant_universe_file edge cases
    q_bad = tmp_path / "q_bad.json"
    q_bad.write_text('{"symbols": "not_a_list"}', encoding="utf-8")
    q_err = tmp_path / "q_err.json"
    q_err.write_text("{bad json", encoding="utf-8")
    monkeypatch.setattr("monika.core.config.settings.get_repo_root", lambda: tmp_path)

    dict_res1 = settings.load_settings(
        {
            "risk": {"daily_drawdown_limit": 4.0},
            "timesfm": {"enabled": True},
            "trading": {
                "asset_universe": ["GBPUSD"],
                "schedule": "not_a_dict",
                "quant_universe_file": str(q_bad),
            },
            "scheduler": {
                "cycle_interval_hours": 6,
                "news_check_minutes": 10,
                "trigger_check_minutes": 2,
                "cron_expression": "*/5 * * * *",
            },
            "llm": {
                "model_catalog": {"only_other": {}},
                "task_roles": {
                    "trade_reflection": {"primary": "gemini-3.8-flash", "fallback_1": "gemini-3.5-flash-lite"}
                },
            },
        }
    )
    assert dict_res1["risk"]["max_daily_drawdown_percent"] == 4.0
    assert dict_res1["trading"]["symbols"] == ["GBPUSD"]
    assert "macro_chronicle_curator" in dict_res1["llm"]["task_roles"]
    assert bool(dict_res1["llm"]["task_roles"]["macro_chronicle_curator"]["primary"])
    assert bool(dict_res1["llm"]["task_roles"]["macro_chronicle_curator"]["fallback_1"])

    # Relative missing quant_universe_file + bad JSON quant_universe_file + return_model=True
    dict_res2 = settings.load_settings(
        {
            "trading": {"quant_universe_file": "missing_q.json"},
            "llm": {"task_roles": {}},
        },
        return_model=True,
    )
    assert isinstance(dict_res2, TradingAgentConfig)

    settings.load_settings({"trading": {"quant_universe_file": str(q_err)}})

    # trading.schedule creating scheduler when scheduler absent (both with news_check_minutes and trigger/cron)
    sched_sync = settings.load_settings(
        {
            "trading": {
                "schedule": {
                    "analysis_cycle_hours": 3,
                    "news_check_minutes": 20,
                    "trigger_check_minutes": 5,
                    "cron_expression": "0 * * * *",
                }
            }
        }
    )
    assert sched_sync["scheduler"]["cycle_interval_hours"] == 3
    assert sched_sync["scheduler"]["trigger_check_minutes"] == 5

    # trading.schedule creating scheduler via news_check_minutes only + root pt/timesfm without trading + openrouter fallback_2
    no_trading_cfg = settings.load_settings(
        {
            "paper_trading": {"enabled": True},
            "timesfm": {"enabled": False},
            "llm": {
                "task_roles": {
                    "trade_reflection": {"primary": "gemini-3.8-flash", "fallback_1": "gemini-3.5-flash-lite"}
                }
            },
        }
    )
    assert "macro_chronicle_curator" in no_trading_cfg["llm"]["task_roles"]
    assert bool(no_trading_cfg["llm"]["task_roles"]["macro_chronicle_curator"]["primary"])

    news_only_sched = settings.load_settings({"trading": {"schedule": {"news_check_minutes": 15}}})
    assert news_only_sched["scheduler"] == {"news_check_minutes": 15}

    # trading.schedule without analysis_cycle_hours or news_check_minutes and NO scheduler dict
    sched_no_root = settings.load_settings(
        {
            "trading": {
                "schedule": {
                    "trigger_check_minutes": 7,
                    "cron_expression": "*/10 * * * *",
                }
            }
        }
    )
    assert "scheduler" not in sched_no_root

    # Split risk when NO trading section exists + plugins dict already initialized
    only_risk_dir = tmp_path / "only_risk"
    only_risk_dir.mkdir()
    (only_risk_dir / "settings.yaml").write_text("plugins:\n  existing: {x: 1}\n", encoding="utf-8")
    (only_risk_dir / "risk.yaml").write_text("max_daily_drawdown_percent: 3.0\n", encoding="utf-8")
    (only_risk_dir / "plugins").mkdir()
    only_risk_loaded = settings.load_settings(str(only_risk_dir / "settings.yaml"))
    assert only_risk_loaded["risk"]["max_daily_drawdown_percent"] == 3.0

    # reset_lkg_settings_cache & load_settings_with_lkg
    settings.reset_lkg_settings_cache()
    with pytest.raises(FileNotFoundError):
        settings.load_settings_with_lkg(str(tmp_path / "nonexistent.yaml"))

    settings.load_settings_with_lkg({"app_name": "cached_lkg"})
    fallback_dict = settings.load_settings_with_lkg(str(tmp_path / "nonexistent.yaml"))
    assert fallback_dict["app_name"] == "cached_lkg"
    fallback_val = settings.load_settings_with_lkg(str(tmp_path / "nonexistent.yaml"), validate=True)
    assert isinstance(fallback_val, dict)
    fallback_model = settings.load_settings_with_lkg(str(tmp_path / "nonexistent.yaml"), return_model=True)
    assert isinstance(fallback_model, TradingAgentConfig)

    # get_installation_tier cascade
    assert settings.get_installation_tier({"installation_tier": "full"}) == "full"
    tier_yaml = tmp_path / "tier.yaml"
    tier_yaml.write_text("installation_tier: full\n", encoding="utf-8")
    assert settings.get_installation_tier(str(tier_yaml)) == "full"
    bad_tier_yaml = tmp_path / "bad_tier.yaml"
    bad_tier_yaml.write_text("installation_tier: invalid_val\n", encoding="utf-8")
    assert settings.get_installation_tier(str(bad_tier_yaml)) in ("trial", "full", "unconfigured")
    assert settings.get_installation_tier(str(tmp_path / "missing_tier.yaml")) in ("trial", "full", "unconfigured")

    monkeypatch.setenv("MONIKA_TIER", "full")
    assert settings.get_installation_tier({"installation_tier": "invalid"}) == "full"
    monkeypatch.delenv("MONIKA_TIER", raising=False)

    tier_cwd = tmp_path / "tier_cwd"
    tier_cwd.mkdir()
    monkeypatch.chdir(tier_cwd)
    marker_file = tier_cwd / ".monika_tier"
    marker_file.write_text("unconfigured", encoding="utf-8")
    assert settings.get_installation_tier() == "unconfigured"

    marker_file.write_text("bogus_tier", encoding="utf-8")
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda *_a, **_kw: {"installation_tier": "full"})
    assert settings.get_installation_tier() == "full"

    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda *_a, **_kw: {})
    assert settings.get_installation_tier() == "trial"

    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("denied")))
    monkeypatch.setattr(
        "monika.core.config.settings.load_settings", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("err"))
    )
    assert settings.get_installation_tier() == "trial"


def test_resolve_settings_path_falls_back_to_cfg_example_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_dir = tmp_path / "cfg_only_example"
    cfg_dir.mkdir()
    example_yaml = cfg_dir / "settings.example.yaml"
    example_yaml.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setenv("MONIKA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.delenv("MONIKA_ACTIVE_PROFILE", raising=False)
    monkeypatch.setattr(settings, "get_config_dir", lambda: cfg_dir)
    monkeypatch.chdir(tmp_path)
    assert settings.resolve_config_path() == str(example_yaml)
