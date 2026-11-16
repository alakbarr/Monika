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
    assert StrategyProfileService.resolve_profile_id("Profil B") == "profile_b_optimal"
    assert StrategyProfileService.resolve_profile_id("a") == "profile_a_conservative"
    assert StrategyProfileService.resolve_profile_id("c") == "profile_c_low_dd"
    assert StrategyProfileService.resolve_profile_id("classic") == "ai_only"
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
    """Apply Profil B with hybrid mode override; verify comments, paper_trading, null cap, and 303-universe hydration."""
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
        "profile_b_optimal",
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
    assert loaded["trading"]["strategy_profile"] == "profile_b_optimal"
    assert loaded["trading"]["decision_mode"] == "hybrid"
    assert loaded["trading"]["risk"]["risk_percent_per_trade"] == 2.0
    assert loaded["trading"]["risk"]["max_risk_amount_usd"] is None
    assert loaded["trading"]["risk"]["max_portfolio_heat_pct"] == 21.5
    assert loaded["trading"]["asset_universe"] == ["XAUUSD", "XAGUSD", "US500"]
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


def test_alembic_0022_upgrade_and_downgrade_on_disposable_sqlite(tmp_path):
    """Run real Alembic upgrade head -> downgrade 0021 -> upgrade head against disposable temp SQLite DB."""
    from alembic import command
    from alembic.config import Config

    db_file = tmp_path / "disposable_0022.db"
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

    command.downgrade(cfg, "0021_add_harness_experience_records")
    sync_engine.dispose()
    sync_engine2 = create_engine(f"sqlite:///{db_file.as_posix()}")
    insp2 = inspect(sync_engine2)
    assert "source_strategy_id" not in {c["name"] for c in insp2.get_columns("positions")}
    assert "source_strategy_id" not in {c["name"] for c in insp2.get_columns("orders")}
    sync_engine2.dispose()

    command.upgrade(cfg, "head")
