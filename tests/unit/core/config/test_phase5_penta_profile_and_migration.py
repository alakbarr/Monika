"""Phase 5 comprehensive tests: penta_multi_asset exclusive default, legacy deletion, v5->v6 migration, CLI/UI/seed."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from monika.core.config._custom_profile_bridge import _BUILTIN_PROFILE_ORDER
from monika.core.config._schemas_trading import RiskConfig, TradingConfig
from monika.core.config.custom_strategy_profiles import BUILTIN_RESERVED_PROFILE_IDS
from monika.core.config.migrations import CURRENT_CONFIG_VERSION, migrate_config, migrate_settings
from monika.core.config.schemas import TradingAgentConfig
from monika.core.config.strategy_profiles import (
    DEFAULT_AI_ENGINE,
    PENTA_MULTI_ASSET_UNIVERSE,
    STRATEGY_PROFILES,
    StrategyProfileService,
    StrategyProfileSpec,
    get_profile_graduation_strategy_ids,
    is_classic_stage2_disabled,
    is_macro_regime_council_mode,
)
from monika.interfaces.cli.subcommands.strategy import StrategySubcommand
from monika.interfaces.cli.wizard.steps_llm_risk import step_risk
from monika.interfaces.dashboard.routes.config_profiles import (
    StrategyProfileSelectRequest,
    list_strategy_profiles_impl,
)
from monika.interfaces.dashboard.schemas.trading import OverviewResponse


def test_penta_multi_asset_is_exclusive_builtin_default() -> None:
    assert list(STRATEGY_PROFILES.keys()) == ["penta_multi_asset", "hyper_fortress_9"]
    assert _BUILTIN_PROFILE_ORDER == ("penta_multi_asset", "hyper_fortress_9")
    assert BUILTIN_RESERVED_PROFILE_IDS == frozenset(
        {
            "penta_multi_asset",
            "hyper_fortress_9",
            "hyper_fortress",
            "fortress9",
            "cagr100",
            "default",
            "penta",
            "multi_asset",
            "core",
            "recommended",
            "adaptive_core",
        }
    )

    for legacy in (
        "profile_a_conservative",
        "profile_b_optimal",
        "profile_c_low_dd",
        "ai_only",
        "hybrid_optimal",
        "hybrid_macro_council",
    ):
        with pytest.raises(ValueError, match="Unknown strategy profile"):
            StrategyProfileService.resolve_profile_id(legacy)
        with pytest.raises(ValueError, match="Unknown strategy profile"):
            StrategyProfileService.get_profile(legacy)

    for alias in ("penta_multi_asset", "default", "penta", "multi_asset", "core", "recommended", "adaptive_core"):
        assert StrategyProfileService.resolve_profile_id(alias) == "penta_multi_asset"

    spec = StrategyProfileService.get_profile("penta_multi_asset")
    assert spec.decision_mode == "quant_profile"
    assert spec.ai_engine == "macro_regime_council"
    assert spec.asset_universe == PENTA_MULTI_ASSET_UNIVERSE
    assert len(spec.asset_universe) == 11
    assert spec.quant_universe_file == "config/universes/us_equities_303.json"

    rk = spec.risk
    assert rk["risk_percent_per_trade"] == 1.0
    assert rk["dynamic_risk_scaling"] is False
    assert rk["vix_risk_adjustment"] is False
    assert rk["max_portfolio_heat_pct"] == 20.0
    assert rk["min_rr_ratio"] == 1.5
    assert rk["us_equity_max_concurrent"] == 14
    assert rk["index_ibs_max_concurrent"] == 3
    assert rk["metals_max_concurrent"] == 3
    assert rk["metals_trend_max_concurrent"] == 3
    assert rk["crypto_max_concurrent"] == 2
    assert rk["metals_risk_multiplier"] == 1.15
    assert "strategy_min_rr_overrides" not in rk

    enabled_sids = [sid for sid, scfg in spec.strategies.items() if scfg.get("enabled")]
    assert set(enabled_sids) == {
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "metals_donchian_trend",
        "london_gold_breakout",
        "equity_intraday_gap_fade",
    }
    assert not spec.strategies["asia_brk_metals"]["enabled"]
    assert not spec.strategies["cta_d1_trend"]["enabled"]
    assert not spec.strategies["crypto_donchian_h4"]["enabled"]

    patch_dict = StrategyProfileService.build_settings_patch("penta_multi_asset")
    assert "strategy_min_rr_overrides" not in patch_dict["trading"]["risk"]

    grad_ids = get_profile_graduation_strategy_ids(
        {
            "trading": {
                "strategy_profile": "penta_multi_asset",
                "decision_mode": "hybrid",
                "ai_engine": "macro_regime_council",
            }
        }
    )
    assert set(grad_ids) == set(enabled_sids)
    assert "macro_regime_council" not in grad_ids
    assert get_profile_graduation_strategy_ids(None) == ()
    assert get_profile_graduation_strategy_ids({"trading": "bad"}) == ()
    assert (
        get_profile_graduation_strategy_ids(
            {"trading": {"strategy_profile": "penta_multi_asset", "decision_mode": "ai_only"}}
        )
        == ()
    )
    with patch("monika.core.config.custom_strategy_profiles.load_custom_profiles", return_value={}):
        assert (
            get_profile_graduation_strategy_ids(
                {"trading": {"strategy_profile": "custom_x", "decision_mode": "hybrid"}}
            )
            == ()
        )


def test_v5_to_v6_migration_and_schema_defaults() -> None:
    assert CURRENT_CONFIG_VERSION == 8

    td = TradingConfig()
    assert td.strategy_profile == "penta_multi_asset"
    assert td.decision_mode == "hybrid"
    assert td.ai_engine == "macro_regime_council"

    rc = RiskConfig(crypto_max_concurrent=2)
    assert rc.crypto_max_concurrent == 2
    with pytest.raises(ValueError):
        RiskConfig(crypto_max_concurrent=11)

    legacy_v5 = {
        "_config_version": 5,
        "paper_trading": {"enabled": True},
        "trading": {
            "strategy_profile": "hybrid_macro_council",
            "previous_strategy_profile": "hybrid_optimal",
            "decision_mode": "hybrid",
            "ai_engine": "macro_regime_council",
            "restricted_assets": ["SOLUSD"],
            "risk": {
                "strategy_min_rr_overrides": {"macro_regime_council": 0.20},
                "max_portfolio_heat_pct": 14.0,
            },
            "edge_strategy": {"strategies": {"connors_rsi2_equity": {"enabled": True}}},
        },
    }
    migrated, was_mod = migrate_config(legacy_v5)
    assert was_mod
    assert migrated["_config_version"] == 8
    assert migrated["trading"]["strategy_profile"] == "penta_multi_asset"
    assert migrated["trading"]["previous_strategy_profile"] is None
    assert "strategy_min_rr_overrides" not in migrated["trading"]["risk"]
    assert migrated["trading"]["risk"]["max_portfolio_heat_pct"] == 20.0
    assert "SOLUSD" not in migrated["trading"]["asset_universe"]
    assert migrated["paper_trading"]["enabled"] is True

    # Unversioned v0 & non-dict trading / custom profile preservation
    unver = {
        "trading": {
            "strategy_profile": "my_custom_cert_v1",
            "risk": None,
            "edge_strategy": None,
        },
    }
    mig0, mod0 = migrate_config(unver)
    assert mod0 and mig0["_config_version"] == 8
    assert mig0["trading"]["strategy_profile"] == "my_custom_cert_v1"
    assert mig0["paper_trading"]["enabled"] is True

    mig_no_pt_enabled, _ = migrate_config({"_config_version": 5, "paper_trading": {}, "trading": None})
    assert mig_no_pt_enabled["paper_trading"]["enabled"] is True

    mig_set, applied = migrate_settings(
        {"_config_version": 4, "llm": {}, "trading": {"strategy_profile": "profile_b_optimal"}}
    )
    assert mig_set["_config_version"] == 8
    assert any("config version to 6" in item for item in applied)
    assert any("config version to 7" in item for item in applied)
    assert any("config version to 8" in item for item in applied)

    # Custom previous_strategy_profile & explicit paper_trading=False preserved; blank profile doesn't clobber risk
    mig_cust_prev, _ = migrate_config(
        {
            "_config_version": 5,
            "paper_trading": {"enabled": False},
            "trading": {
                "strategy_profile": "my_custom_cert_v1",
                "previous_strategy_profile": "my_custom_v0",
                "risk": {"max_concurrent_positions": 2},
            },
        }
    )
    assert mig_cust_prev["paper_trading"]["enabled"] is False
    assert mig_cust_prev["trading"]["previous_strategy_profile"] == "my_custom_v0"

    mig_blank_prof, _ = migrate_config({"_config_version": 5, "trading": {"risk": {"max_concurrent_positions": 2}}})
    assert mig_blank_prof["trading"]["strategy_profile"] == "penta_multi_asset"
    assert mig_blank_prof["trading"]["risk"]["max_concurrent_positions"] == 2

    # settings.example.yaml & strategy_evidence_seed.json contract
    ex_raw = yaml.safe_load(Path("config/settings.example.yaml").read_text(encoding="utf-8"))
    ex_val = TradingAgentConfig.model_validate(ex_raw)
    assert ex_raw["_config_version"] == 8
    assert ex_val.trading.strategy_profile == "penta_multi_asset"
    assert ex_val.trading.risk.max_portfolio_heat_pct == 20.0
    assert ex_val.paper_trading.enabled is True
    assert ex_val.analysis.zoma_visual_auditor is not None
    assert ex_val.analysis.zoma_visual_auditor.visual_conviction_sizing_mode == "shadow_telemetry"

    seed_rows = json.loads(Path("config/strategy_evidence_seed.json").read_text(encoding="utf-8"))
    seed_ids = {r["strategy_id"]: r["status"] for r in seed_rows}
    assert seed_ids.get("crypto_donchian_h4") == "FRESH"
    assert seed_ids.get("equity_intraday_gap_fade") == "FRESH"
    assert "macro_regime_council" not in seed_ids


@pytest.mark.asyncio
async def test_phase5_cli_wizard_and_dashboard_defaults(tmp_path: Path) -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()
    StrategySubcommand().register_subparser(sub)
    parsed = parser.parse_args(["strategy", "profile", "penta_multi_asset"])
    assert parsed.profile_id == "penta_multi_asset"

    seen_defaults: list[str | None] = []

    def _ask(_prompt: str, default: str | None = None, **_kw: object) -> str:
        seen_defaults.append(default)
        return str(default or "1")

    updates: dict = {}
    step, ok = step_risk(section="risk", current_step=4, settings_updates=updates, ask_step=_ask)
    assert ok and step == 5 and seen_defaults == ["1"]
    assert updates["trading"]["strategy_profile"] == "penta_multi_asset"

    ov = OverviewResponse()
    assert ov.strategy_profile == "penta_multi_asset"
    assert ov.decision_mode == "hybrid"
    req = StrategyProfileSelectRequest(profile_id="penta_multi_asset")
    assert req.profile_id == "penta_multi_asset"

    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "_config_version": 6,
                "paper_trading": {"enabled": True},
                "trading": {"previous_strategy_profile": "penta_multi_asset"},
            }
        ),
        encoding="utf-8",
    )
    StrategyProfileService.apply_profile("penta_multi_asset", target_path=cfg_file, publish_reload=False)
    rb_id, rb_path = StrategyProfileService.rollback_previous_profile(target_path=cfg_file, publish_reload=False)
    assert rb_id == "penta_multi_asset" and rb_path.exists()

    cfg_p = tmp_path / "missing_settings.yaml"
    with patch(
        "monika.core.config.custom_strategy_profiles.load_custom_profiles",
        return_value={},
    ):
        resp = await list_strategy_profiles_impl(str(cfg_p))
    assert resp["active_profile"] == "penta_multi_asset"
    assert resp["decision_mode"] == "hybrid"
    assert resp["ai_engine"] == "macro_regime_council"

    # Full StrategyProfileService branch parity (list_profiles, overrides, restricted_assets, extra_sid, reload, flags)
    assert DEFAULT_AI_ENGINE == "macro_regime_council"
    assert is_macro_regime_council_mode(None) is False
    assert is_macro_regime_council_mode({"trading": "bad"}) is False
    assert is_macro_regime_council_mode({"trading": {"ai_engine": "macro_regime_council"}}) is True
    assert is_classic_stage2_disabled({"trading": {"decision_mode": "quant_profile"}}) is True
    assert (
        is_classic_stage2_disabled({"trading": {"ai_engine": "macro_regime_council", "decision_mode": "hybrid"}})
        is False
    )
    assert (
        is_classic_stage2_disabled({"trading": {"ai_engine": "classic_confluence", "decision_mode": "hybrid"}}) is False
    )

    profs = StrategyProfileService.list_profiles()
    assert len(profs) >= 1 and profs[0].profile_id == "penta_multi_asset"
    p_usd = StrategyProfileService.build_settings_patch(
        "penta_multi_asset", decision_mode_override="quant_profile", max_risk_amount_usd_override=500.0
    )
    assert p_usd["trading"]["decision_mode"] == "quant_profile"
    assert p_usd["trading"]["risk"]["max_risk_amount_usd"] == 500.0

    cfg_full = tmp_path / "full_settings.yaml"
    cfg_full.write_text(
        yaml.safe_dump(
            {
                "_config_version": 6,
                "paper_trading": {"enabled": True},
                "trading": {
                    "restricted_assets": ["SOLUSD", "SOLUSD", ""],
                    "risk": {"risk_percent_per_trade": 1.0},
                    "edge_strategy": {"strategies": {"custom_extra_strat": {"enabled": True}}},
                },
            }
        ),
        encoding="utf-8",
    )
    written = StrategyProfileService.apply_profile("penta_multi_asset", target_path=cfg_full, publish_reload=True)
    loaded_full = yaml.safe_load(written.read_text(encoding="utf-8"))
    assert "SOLUSD" not in loaded_full["trading"]["asset_universe"]
    assert loaded_full["trading"]["edge_strategy"]["strategies"]["custom_extra_strat"]["enabled"] is False

    # Test non-dict YAML file & non-dict trading fallback on apply_profile
    cfg_weird = tmp_path / "weird_settings.yaml"
    cfg_weird.write_text("- not_a_dict\n", encoding="utf-8")
    StrategyProfileService.apply_profile("penta_multi_asset", target_path=cfg_weird, publish_reload=False)
    cfg_bad_t = tmp_path / "bad_trading.yaml"
    cfg_bad_t.write_text(yaml.safe_dump({"trading": "bad"}), encoding="utf-8")
    StrategyProfileService.apply_profile("penta_multi_asset", target_path=cfg_bad_t, publish_reload=False)

    # Second publish_reload=True hits existing config_path, empty restricted_assets, missing file, custom auto_execute, reload boom
    StrategyProfileService.apply_profile("penta_multi_asset", target_path=cfg_full, publish_reload=True)
    cfg_empty_restr = tmp_path / "empty_restr.yaml"
    cfg_empty_restr.write_text(
        yaml.safe_dump({"_config_version": 6, "trading": {"restricted_assets": ["", "   "]}}), encoding="utf-8"
    )
    StrategyProfileService.apply_profile("penta_multi_asset", target_path=cfg_empty_restr, publish_reload=False)
    StrategyProfileService.apply_profile(
        "penta_multi_asset", target_path=tmp_path / "new_cfg.yaml", publish_reload=False
    )

    custom_auto = StrategyProfileSpec(
        profile_id="c_auto",
        label="Custom Auto",
        short_name="CAuto",
        description="desc",
        decision_mode="hybrid",
        expected_trades_per_year="10",
        expected_win_rate_pct="60%",
        expected_cagr_pct="20%",
        expected_max_dd_pct="10%",
        risk={"risk_percent_per_trade": 1.0},
        strategies={"connors_rsi2_equity": {"enabled": True}},
        asset_universe=["US500"],
        auto_execute_min_confluence=12,
    )
    with patch.object(StrategyProfileService, "get_profile", return_value=custom_auto):
        assert StrategyProfileService.build_settings_patch("c_auto")["trading"]["auto_execute_min_confluence"] == 12

    with patch("monika.core.config.config_manager.ConfigManager.get_instance", side_effect=RuntimeError("boom")):
        StrategyProfileService.apply_profile("penta_multi_asset", target_path=cfg_full, publish_reload=True)
