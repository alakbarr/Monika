# ==============================================================================
# File: tests/config/test_strategy_profiles.py
# ==============================================================================

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect

from monika.core.config.config_manager import ConfigManager
from monika.core.config.key_validator import validate_config_key
from monika.core.config.schemas import PaperTradingConfig, RiskConfig, TradingAgentConfig
from monika.core.config.settings import load_settings, resolve_config_path
from monika.core.config.strategy_profiles import (
    STRATEGY_PROFILES,
    StrategyProfileService,
)
from monika.domain.entities.order import OrderEntity
from monika.domain.entities.position import PositionEntity
from monika.domain.execution.order_creator import OrderCreator


def test_all_ssot_profiles_validate_against_pydantic_schemas():
    """Verify Profil A/B/C and AI Only satisfy RiskConfig and TradingAgentConfig constraints."""
    for pid, spec in STRATEGY_PROFILES.items():
        cfg_dict = StrategyProfileService.build_settings_patch(pid)
        cfg_dict["paper_trading"] = {"enabled": True, "streak_loss_policy": "warn_and_scale"}
        validated = TradingAgentConfig.model_validate(cfg_dict)
        assert validated.trading is not None
        assert validated.trading.strategy_profile == pid
        assert validated.trading.decision_mode == spec.decision_mode
        assert validated.trading.risk is not None
        assert (
            validated.trading.risk.max_portfolio_heat_pct is None
            or validated.trading.risk.max_portfolio_heat_pct <= 25.0
        )
        assert (
            validated.trading.risk.max_daily_drawdown_percent is None
            or validated.trading.risk.max_daily_drawdown_percent <= 15.0
        )
        assert (
            validated.trading.risk.max_weekly_drawdown_percent is None
            or validated.trading.risk.max_weekly_drawdown_percent <= 25.0
        )

    # Reject heat > 25.0, daily DD > 15.0, weekly DD > 25.0
    with pytest.raises(ValidationError):
        RiskConfig(max_portfolio_heat_pct=26.0)
    with pytest.raises(ValidationError):
        RiskConfig(max_daily_drawdown_percent=16.0)
    with pytest.raises(ValidationError):
        RiskConfig(max_weekly_drawdown_percent=26.0)

    # Uniform strict / block acceptance
    assert PaperTradingConfig(streak_loss_policy="strict").streak_loss_policy == "strict"
    assert PaperTradingConfig(streak_loss_policy="block").streak_loss_policy == "block"


def test_strategy_profile_aliases_and_key_validator():
    assert StrategyProfileService.resolve_profile_id("default") == "penta_multi_asset"
    assert StrategyProfileService.resolve_profile_id("penta") == "penta_multi_asset"
    assert StrategyProfileService.resolve_profile_id("recommended") == "penta_multi_asset"
    assert StrategyProfileService.resolve_profile_id("multi_asset") == "penta_multi_asset"
    with pytest.raises(ValueError):
        StrategyProfileService.resolve_profile_id("non_existent_profile")

    for k in (
        "trading.strategy_profile",
        "trading.decision_mode",
        "trading.quant_universe_file",
        "risk.us_equity_max_concurrent",
        "risk.metals_risk_multiplier",
        "risk.slot_decay_weights",
        "risk.max_risk_amount_usd",
    ):
        assert validate_config_key(k) is None


def test_apply_profile_preserves_paper_trading_and_comments_and_hydrates_universe(tmp_path):
    """Apply penta_multi_asset with hybrid mode override; verify comments, paper_trading, null cap, and 303-universe hydration."""
    target_yaml = tmp_path / "settings.yaml"
    example_src = Path("config/settings.example.yaml")
    shutil.copy2(example_src, target_yaml)

    # Explicit header comment + user's existing paper_trading flag (false here to prove strict preservation)
    orig_text = "# Owner comment preserved\n" + target_yaml.read_text(encoding="utf-8")
    target_yaml.write_text(orig_text, encoding="utf-8")
    raw_loaded = yaml.safe_load(orig_text)
    raw_loaded["paper_trading"] = {"enabled": False, "streak_loss_policy": "warn_and_scale"}
    raw_loaded["trading"]["paper_trading"] = {"enabled": False, "streak_loss_policy": "warn_and_scale"}
    target_yaml.write_text(
        "# Owner comment preserved\n" + yaml.safe_dump(raw_loaded, sort_keys=False), encoding="utf-8"
    )

    written = StrategyProfileService.apply_profile(
        "penta_multi_asset",
        decision_mode_override="hybrid",
        max_risk_amount_usd_override=None,
        preserve_paper_trading=True,
        target_path=target_yaml,
        publish_reload=False,
    )
    assert written.resolve() == target_yaml.resolve()
    updated_text = target_yaml.read_text(encoding="utf-8")
    assert "# Owner comment preserved" in updated_text

    loaded = load_settings(str(target_yaml), validate=True, return_model=False)
    assert loaded["trading"]["strategy_profile"] == "penta_multi_asset"
    assert loaded["trading"]["decision_mode"] == "hybrid"
    assert loaded["trading"]["risk"]["risk_percent_per_trade"] == 1.0
    assert loaded["trading"]["risk"]["max_risk_amount_usd"] is None
    assert loaded["trading"]["risk"]["max_portfolio_heat_pct"] == 20.0
    assert loaded["trading"]["asset_universe"] == [
        "US100",
        "US500",
        "US30",
        "XAUUSD",
        "XAGUSD",
        "XAUEUR",
        "XAUGBP",
        "XAGEUR",
        "BTCUSD",
        "ETHUSD",
        "SOLUSD",
    ]
    assert len(loaded["trading"]["quant_universe"]) == 303
    assert loaded["paper_trading"]["enabled"] is False
    assert loaded["trading"]["paper_trading"]["enabled"] is False


def test_resolve_config_path_and_config_manager_respect_active_profile(tmp_path, monkeypatch):
    """resolve_config_path and ConfigManager pick active ProfileManager profile before config/settings.yaml."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "settings.yaml").write_text("trading:\n  cost_mode: standard\n", encoding="utf-8")
    (tmp_path / "profiles" / "alpha_test").mkdir(parents=True)
    prof_cfg = tmp_path / "profiles" / "alpha_test" / "settings.yaml"
    prof_cfg.write_text("trading:\n  cost_mode: eco\n", encoding="utf-8")
    (tmp_path / "profiles" / "active_profile").write_text("alpha_test", encoding="utf-8")

    resolved = resolve_config_path()
    assert Path(resolved).as_posix().endswith("profiles/alpha_test/settings.yaml")

    cm = ConfigManager()
    assert any("alpha_test" in str(p) for p in cm.config_paths)


def test_order_creator_and_entities_propagate_strategy_attribution():
    orig_order_cls = OrderCreator.get_order_class()
    OrderCreator.reset()
    try:
        ent = OrderCreator.create_order(
            symbol="#AAPL",
            order_type="MARKET",
            direction="BUY",
            requested_price=200.0,
            requested_volume=0.25,
            is_paper=True,
            source_strategy_id="connors_rsi2_equity",
            decision_source="quant_profile",
        )
        assert isinstance(ent, OrderEntity)
        assert ent.is_paper is True
        assert ent.source_strategy_id == "connors_rsi2_equity"
        assert ent.decision_source == "quant_profile"
    finally:
        OrderCreator.set_order_class(orig_order_cls)

    pos_ent = PositionEntity(
        symbol="#AAPL",
        direction="buy",
        volume=0.25,
        entry_price=200.0,
        source_strategy_id="connors_rsi2_equity",
        decision_source="quant_profile",
    )
    assert pos_ent.source_strategy_id == "connors_rsi2_equity"
    assert pos_ent.decision_source == "quant_profile"


def test_alembic_initial_schema_strategy_attribution_roundtrip(tmp_path):
    """Run real Alembic upgrade head -> downgrade base -> upgrade head verifying strategy attribution columns."""
    from alembic import command
    from alembic.config import Config

    db_file = tmp_path / "disposable_initial_schema.db"
    cfg = Config("alembic.ini")
    cfg.attributes["configure_logger"] = False
    cfg.attributes["sqlalchemy_url"] = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    command.upgrade(cfg, "head")

    sync_engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    insp = inspect(sync_engine)
    assert {"is_paper", "source_strategy_id", "decision_source"} <= {c["name"] for c in insp.get_columns("orders")}
    assert {"source_strategy_id", "decision_source", "trailing_override_json"} <= {
        c["name"] for c in insp.get_columns("positions")
    }
    assert {"source_strategy_id", "trailing_override_json"} <= {
        c["name"] for c in insp.get_columns("paper_trade_records")
    }
    assert "source_strategy_id" in {c["name"] for c in insp.get_columns("trade_outcomes")}
    assert {"source_strategy_id", "decision_source"} <= {c["name"] for c in insp.get_columns("backtest_trade")}
    sync_engine.dispose()

    command.downgrade(cfg, "base")
    sync_engine2 = create_engine(f"sqlite:///{db_file.as_posix()}")
    insp2 = inspect(sync_engine2)
    assert "positions" not in insp2.get_table_names()
    assert "orders" not in insp2.get_table_names()
    sync_engine2.dispose()

    command.upgrade(cfg, "head")
    sync_engine3 = create_engine(f"sqlite:///{db_file.as_posix()}")
    insp3 = inspect(sync_engine3)
    assert {"source_strategy_id", "decision_source", "trailing_override_json"} <= {
        c["name"] for c in insp3.get_columns("positions")
    }
    sync_engine3.dispose()


def test_hybrid_optimal_profile_and_atomic_writer_zero_strategy_leak(tmp_path):
    """Verify exclusive penta_multi_asset spec and confirm apply_profile explicitly disables leaked strategies on disk."""
    from monika.application.analysis.strategies.base_strategy import EdgeStrategy
    from monika.core.config.strategy_profiles import KNOWN_BUILTIN_STRATEGY_IDS

    assert StrategyProfileService.resolve_profile_id("default") == "penta_multi_asset"
    assert StrategyProfileService.resolve_profile_id("core") == "penta_multi_asset"

    profiles = StrategyProfileService.list_profiles()
    assert len(profiles) == 2
    assert [p.profile_id for p in profiles] == ["penta_multi_asset", "hyper_fortress_9"]
    spec = StrategyProfileService.get_profile("penta_multi_asset")
    assert spec.decision_mode == "quant_profile"
    assert spec.auto_execute_min_confluence == 14
    assert spec.risk["metals_risk_multiplier"] == 1.15
    assert spec.risk["ai_risk_multiplier"] == 1.0
    assert spec.risk["risk_percent_per_trade"] == 1.0
    assert spec.risk["max_daily_drawdown_percent"] == 4.0
    assert spec.risk["us_equity_max_concurrent"] == 14
    assert spec.risk["slot_decay_weights"] == [
        1.0,
        0.88,
        0.78,
        0.68,
        0.60,
        0.54,
        0.48,
        0.44,
        0.40,
        0.36,
        0.34,
        0.32,
        0.30,
        0.28,
    ]
    assert spec.strategies["london_gold_breakout"]["enabled"] is True
    assert spec.strategies["crypto_donchian_h4"]["enabled"] is False

    patch = StrategyProfileService.build_settings_patch("penta_multi_asset")
    assert patch["trading"]["auto_execute_min_confluence"] == 14
    assert patch["trading"]["allow_hedging"] is False
    for known_sid in KNOWN_BUILTIN_STRATEGY_IDS:
        assert known_sid in patch["trading"]["edge_strategy"]["strategies"]

    target_yaml = tmp_path / "settings.yaml"
    shutil.copy2(Path("config/settings.example.yaml"), target_yaml)
    raw = yaml.safe_load(target_yaml.read_text(encoding="utf-8"))
    raw["paper_trading"] = {"enabled": True}
    raw.setdefault("trading", {})["allow_hedging"] = True
    edge_cfg = raw["trading"].setdefault("edge_strategy", {})
    edge_cfg["gap_fade"] = {"enabled": True}
    edge_cfg["strategies"] = {
        "gap_fade": {"enabled": True},
        "tsm_momentum": {"enabled": True},
        "liquidity_sweep": {"enabled": True},
        "synth_custom_bleeder": {"enabled": True},
    }
    target_yaml.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    StrategyProfileService.apply_profile(
        "penta_multi_asset",
        preserve_paper_trading=True,
        target_path=target_yaml,
        publish_reload=False,
    )
    persisted = yaml.safe_load(target_yaml.read_text(encoding="utf-8"))
    assert persisted["paper_trading"]["enabled"] is True
    assert persisted["trading"]["allow_hedging"] is False
    assert persisted["trading"]["auto_execute_min_confluence"] == 14
    strats_on_disk = persisted["trading"]["edge_strategy"]["strategies"]
    assert strats_on_disk["london_gold_breakout"]["enabled"] is True
    assert strats_on_disk["connors_rsi2_equity"]["enabled"] is True
    assert strats_on_disk["crypto_donchian_h4"]["enabled"] is False
    assert strats_on_disk["metals_donchian_trend"]["enabled"] is True
    assert strats_on_disk["index_ibs_pullback"]["enabled"] is True
    assert strats_on_disk["equity_intraday_gap_fade"]["enabled"] is True
    assert strats_on_disk["gap_fade"]["enabled"] is False
    assert strats_on_disk["tsm_momentum"]["enabled"] is False
    assert strats_on_disk["liquidity_sweep"]["enabled"] is False
    assert strats_on_disk["synth_custom_bleeder"]["enabled"] is False
    assert EdgeStrategy.resolve_strategy_cfg(persisted, "gap_fade")["enabled"] is False
