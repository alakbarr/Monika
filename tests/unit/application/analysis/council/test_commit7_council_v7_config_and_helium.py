"""Unit tests for Commit 7: Cross-Gen multimodal Track 2, v7 Multi-Asset Core config, helium ACP & PRD parity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

from monika.application.analysis.council.cognitive_strategy_auditor import (
    STRATEGY_BASE_WR,
    _compute_conviction_multiplier,
    audit_edge_candidate,
)
from monika.core.config._strategy_profile_catalog import StrategyProfileCatalogBase
from monika.core.config.migrations import CURRENT_CONFIG_VERSION, migrate_config, migrate_settings
from monika.core.config.risk_defaults import DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT
from monika.infrastructure.auth.acp_protocol import _FALLBACK_ACP_MODELS, resolve_model_with_effort

REPO_ROOT = Path(__file__).resolve().parents[5]


def _make_bars(n: int = 20) -> list[dict[str, Any]]:
    start = datetime(2026, 11, 16, 0, 0, tzinfo=UTC)
    return [
        {
            "timestamp": (start + timedelta(hours=i)).isoformat(),
            "open": 2650.0 + i * 0.5,
            "high": 2654.0 + i * 0.5,
            "low": 2647.0 + i * 0.5,
            "close": 2652.0 + i * 0.5,
            "volume": 100.0,
        }
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_track2_multimodal_all_5_roles_text_fallback_and_fatal_flaw_veto() -> None:
    calls_by_role: dict[str, dict[str, Any]] = {}

    class _VisionRoleClient:
        supports_vision = True
        resolved_model = "gemini-3.5-flash-lite"

        def __init__(self, role: str) -> None:
            self._role = role

        async def classify_json(self, **kwargs: Any) -> dict[str, Any]:
            calls_by_role[self._role] = {"method": "classify_json", "has_state": "state" in kwargs, "kwargs": kwargs}
            if self._role == "debate_judge":
                return {
                    "verdict": "APPROVE",
                    "confidence": 0.80,
                    "conviction_tier": "HIGH",
                    "poison_or_defect_flags": [],
                    "rationale": "Strong breakout",
                    "win_probability": 0.74,  # +0.20 above 0.54 base_wr -> 1.0 + 0.15 = 1.15
                    "fatal_flaw": False,
                    "fatal_flaw_reason": "",
                }
            if self._role in ("debate_bull", "debate_bear"):
                return {
                    "side": "BULL" if self._role == "debate_bull" else "BEAR",
                    "key_points": ["ok"],
                    "risk_flags": [],
                }
            return {
                "verdict": "APPROVE",
                "confidence": 0.78,
                "conviction_tier": "STANDARD",
                "poison_or_defect_flags": [],
                "rationale": "ok",
            }

    class _TextOnlyClient:
        supports_vision = False
        resolved_model = "opencode/hy4-flash-free"

        def __init__(self, role: str) -> None:
            self._role = role

        async def generate_json(self, **kwargs: Any) -> dict[str, Any]:
            calls_by_role[self._role] = {
                "method": "generate_json",
                "has_state": "state" in kwargs,
                "has_blocks": "blocks" in kwargs,
            }
            return {"side": "BEAR", "key_points": ["text-only"], "risk_flags": []}

    gw = MagicMock()
    gw.resolve_client_with_fallback = MagicMock(
        side_effect=lambda role, settings=None: (
            _TextOnlyClient(role) if role == "debate_bear" else _VisionRoleClient(role)
        )
    )
    settings_cross = {
        "llm": {
            "task_roles": {
                "stage2_per_asset_primary": {"primary": "gemini-3.5-flash-lite"},
                "stage2_per_asset_secondary": {"primary": "gemini-3.1-flash-lite"},
            }
        },
        "analysis": {"zoma_visual_auditor": {"visual_conviction_sizing_mode": "shadow_telemetry"}},
    }
    res = await audit_edge_candidate(
        {
            "symbol": "XAUUSD",
            "strategy_id": "london_gold_breakout",
            "direction": "BUY",
            "entry_price": 2665.0,
            "stop_loss": 2650.0,
            "take_profit": 2695.0,
        },
        settings=settings_cross,
        model_gateway=gw,
        bars_by_tf={"D1": _make_bars(), "H4": _make_bars(), "H1": _make_bars(), "M15": _make_bars()},
    )
    assert res["approved"] is True
    # Shadow telemetry keeps sizing_multiplier=1.0 while logging calibrated shadow_visual_conviction_multiplier=1.15
    assert res["sizing_multiplier"] == pytest.approx(1.0)
    assert res["shadow_visual_conviction_multiplier"] == pytest.approx(1.15)
    assert res["win_probability"] == pytest.approx(0.74)
    # Vision-capable roles received multimodal state blocks; text-only debate_bear cleanly stripped blocks
    for role in ("stage2_per_asset_primary", "stage2_per_asset_secondary", "debate_bull", "debate_judge"):
        assert calls_by_role[role]["method"] == "classify_json"
        assert calls_by_role[role]["has_state"] is True
    assert calls_by_role["debate_bear"]["method"] == "generate_json"
    assert calls_by_role["debate_bear"]["has_blocks"] is False

    # fatal_flaw=True unambiguously vetoes even if verdict field said APPROVE
    class _FatalJudge:
        supports_vision = True
        resolved_model = "gemini-3.5-flash-lite"

        async def classify_json(self, **_kw: Any) -> dict[str, Any]:
            return {
                "verdict": "APPROVE",
                "confidence": 0.90,
                "conviction_tier": "HIGH",
                "poison_or_defect_flags": [],
                "rationale": "Looks tempting but major gap trap",
                "win_probability": 0.40,
                "fatal_flaw": True,
                "fatal_flaw_reason": "Major resistance wall 5% from entry",
            }

    gw_fatal = MagicMock(resolve_client_with_fallback=MagicMock(return_value=_FatalJudge()))
    res_fatal = await audit_edge_candidate(
        {"symbol": "XAUUSD", "strategy_id": "london_gold_breakout", "direction": "BUY"},
        settings={"llm": {"task_roles": {"stage2_per_asset_primary": {"primary": "gemini-3.5-flash-lite"}}}},
        model_gateway=gw_fatal,
        bars_by_tf={"H1": _make_bars()},
    )
    assert res_fatal["approved"] is False
    assert res_fatal["verdict"] == "VETO"
    assert res_fatal["sizing_multiplier"] == 0.0
    assert res_fatal["fatal_flaw"] is True
    assert any("fatal_flaw:" in f for f in res_fatal["poison_or_defect_flags"])

    # Canonical STRATEGY_BASE_WR and bounded [0.85, 1.15] conviction math
    assert STRATEGY_BASE_WR["london_gold_breakout"] == pytest.approx(0.54)
    assert _compute_conviction_multiplier(
        "STANDARD", 0.70, True, win_probability=0.10, strategy_id="connors_rsi2_equity"
    ) == pytest.approx(0.85)
    assert _compute_conviction_multiplier(
        "STANDARD", 0.70, True, win_probability=0.99, strategy_id="metals_donchian_trend"
    ) == pytest.approx(1.15)


def test_gemini_4_helium_acp_registration_and_xhigh_effort_preserved() -> None:
    for eff in ("low", "medium", "high", "xhigh"):
        mid = f"gemini-helium-{eff}"
        assert mid in _FALLBACK_ACP_MODELS
        assert f"gemini-4-helium-{eff}" not in _FALLBACK_ACP_MODELS

    resolved_id, effort = resolve_model_with_effort("gemini-4-helium-xhigh")
    assert resolved_id == "gemini-helium-xhigh"
    assert effort == "xhigh"

    seed_data = yaml.safe_load((REPO_ROOT / "config" / "models.seed.yaml").read_text(encoding="utf-8"))
    models = seed_data["models"]
    for eff in ("low", "medium", "high", "xhigh"):
        assert f"gemini-helium-{eff}" in models
        assert f"gemini-4-neon-{eff}" in models
        assert models[f"gemini-helium-{eff}"]["provider"] == "antigravity"
        assert f"gemini-4-helium-{eff}" in models[f"gemini-helium-{eff}"]["aliases"]


def test_v7_multi_asset_core_profile_settings_and_migrations() -> None:
    assert DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT == pytest.approx(10.0)
    assert CURRENT_CONFIG_VERSION == 8

    # Clean universal display naming while preserving canonical penta_multi_asset ID
    spec = StrategyProfileCatalogBase.get_profile("adaptive_core")
    assert spec.profile_id == "penta_multi_asset"
    assert spec.label == "Monika Multi-Asset Core — Adaptive 5-Strategy Portfolio"
    assert spec.short_name == "Multi-Asset Core"
    assert "adaptive_core" in spec.aliases
    assert spec.decision_mode == "quant_profile"
    assert spec.risk["max_weekly_drawdown_percent"] == 10.0
    assert spec.risk["max_daily_new_entry_heat_pct"] == 6.5
    assert spec.risk["cppi_governor"]["enabled"] is True
    assert spec.risk["cppi_governor"]["max_boost_multiplier"] == 1.40
    assert spec.risk["sleeve_vol_parity_multipliers"]["london_gold_breakout"] == 1.15
    assert spec.strategies["london_gold_breakout"]["enabled"] is True
    assert spec.strategies["london_gold_breakout"]["min_d1_atr_pct"] == pytest.approx(0.0135)
    assert spec.strategies["crypto_donchian_h4"]["enabled"] is False

    # Canonical settings.example.yaml validation + zero gemini-2.5-flash + Tauri seed parity
    raw_yaml = (REPO_ROOT / "config" / "settings.example.yaml").read_text(encoding="utf-8")
    assert "gemini-2.5-flash" not in raw_yaml
    cfg = yaml.safe_load(raw_yaml)
    assert cfg["_config_version"] == 8
    assert cfg["paper_trading"]["enabled"] is True
    assert cfg["trading"]["decision_mode"] == "quant_profile"
    assert cfg["trading"]["risk"]["max_weekly_drawdown_percent"] == 10.0
    assert cfg["trading"]["risk"]["max_daily_new_entry_heat_pct"] == 6.5
    assert cfg["trading"]["risk"]["cppi_governor"]["enabled"] is True
    assert cfg["trading"]["edge_strategy"]["strategies"]["london_gold_breakout"]["enabled"] is True
    assert cfg["trading"]["edge_strategy"]["strategies"]["crypto_donchian_h4"]["enabled"] is False
    assert cfg["llm"]["task_roles"]["stage2_per_asset_primary"]["primary"] == "gemini-3.5-flash-lite"
    assert cfg["llm"]["task_roles"]["stage2_per_asset_secondary"]["primary"] == "gemini-3.1-flash-lite"
    assert cfg["llm"]["task_roles"]["debate_bull"]["primary"] == "gemini-3.5-flash-lite"
    assert cfg["llm"]["task_roles"]["debate_bear"]["primary"] == "gemini-3.1-flash-lite"
    assert cfg["llm"]["task_roles"]["debate_judge"]["primary"] == "gemini-3.5-flash-lite"
    assert cfg["llm"]["task_roles"]["debate_judge"]["thinking"] == "high"
    assert cfg["analysis"]["zoma_visual_auditor"]["visual_conviction_sizing_mode"] == "shadow_telemetry"

    tauri_seed = (
        REPO_ROOT / "apps" / "monika-native" / "src-tauri" / "runtime" / "config_seed" / "settings.example.yaml"
    )
    if tauri_seed.is_file():
        assert tauri_seed.read_bytes() == (REPO_ROOT / "config" / "settings.example.yaml").read_bytes()

    # Partial-dict v6 -> v7 migration via BOTH migrate_config and migrate_settings
    v6_partial = {
        "_config_version": 6,
        "trading": {
            "strategy_profile": "penta_multi_asset",
            "decision_mode": "hybrid",
            "risk": {"max_weekly_drawdown_percent": 15.0},
            "edge_strategy": {"strategies": {"crypto_donchian_h4": {"enabled": True}}},
        },
        "llm": {
            "decision_ensemble": {
                "primary_weight": 0.85,
                "secondary_weight": 0.15,
                "smoothing_alpha": 0.02,
                "jsd_escalation_threshold": 0.15,
            },
            "task_roles": {
                "debate_judge": {
                    "primary": "gemini-3.5-flash-lite",
                    "fallback_1": "gemini-2.5-flash",
                    "fallback_2": "openrouter/free",
                }
            },
        },
    }
    m_cfg, modified = migrate_config(v6_partial)
    assert modified is True
    assert m_cfg["_config_version"] == 8
    assert m_cfg["paper_trading"]["enabled"] is True
    assert m_cfg["trading"]["decision_mode"] == "quant_profile"
    assert m_cfg["trading"]["risk"]["max_weekly_drawdown_percent"] == 10.0
    assert m_cfg["trading"]["risk"]["max_daily_new_entry_heat_pct"] == 6.5
    assert m_cfg["trading"]["edge_strategy"]["strategies"]["london_gold_breakout"]["enabled"] is True
    assert m_cfg["trading"]["edge_strategy"]["strategies"]["crypto_donchian_h4"]["enabled"] is False
    assert m_cfg["llm"]["decision_ensemble"]["primary_weight"] == pytest.approx(0.75)
    assert m_cfg["llm"]["task_roles"]["debate_judge"]["fallback_1"] == "openrouter/free"
    assert "fallback_2" not in m_cfg["llm"]["task_roles"]["debate_judge"]

    m_set, notes = migrate_settings(v6_partial)
    assert m_set["_config_version"] == 8
    assert any("version to 8" in n for n in notes)

    # v7 -> v8 Helium ID normalization check
    m_v7, mod7 = migrate_config(
        {"_config_version": 7, "llm": {"task_roles": {"x": {"primary": "gemini-4-helium-xhigh"}}}}
    )
    assert mod7 is True and m_v7["_config_version"] == 8
    assert m_v7["llm"]["task_roles"]["x"]["primary"] == "gemini-helium-xhigh"

    # v0 empty partial dict round-trip via migrate_config
    m_v0, mod0 = migrate_config({})
    assert mod0 is True and m_v0["_config_version"] == 8 and m_v0["paper_trading"]["enabled"] is True
