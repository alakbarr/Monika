"""
Single Source of Truth (SSOT) for Monika Multi-Asset Quantitative Strategy Profiles.

Defines the exclusive institutional default profile:
- penta_multi_asset: Monika Multi-Asset Core — Adaptive 5-Strategy Portfolio
  (S1 Connors RSI2, S2 Index IBS, S3 Metals Donchian H4, S5 Equity Intraday Gap Fade,
  and regime-gated London Gold Breakout), backed by CPPI Drawdown Governor,
  Role-Calibrated Cognitive Audit (Track 1/2, zero hardcoded models), and
  Zero-Exception Mechanical Fortress RiskGate (min_rr_ratio >= 1.50, heat <= 20.0%,
  daily new-entry heat <= 6.5%).
"""

from __future__ import annotations

from collections.abc import Mapping
import copy
import logging
from pathlib import Path
from typing import Any

from monika.core.config._strategy_profile_catalog import (
    AIEngineMode,
    CLASSIC_ASSET_UNIVERSE,
    DEFAULT_AI_ENGINE,
    DETERMINISTIC_QUANT_PROFILE_STRATEGIES,
    DecisionMode,
    KNOWN_BUILTIN_STRATEGY_IDS,
    MACRO_COUNCIL_35_UNIVERSE,
    PENTA_MULTI_ASSET_UNIVERSE,
    QUANT_ASSET_UNIVERSE,
    STRATEGY_PROFILES,
    StrategyProfileCatalogBase,
    StrategyProfileSpec,
    US_EQUITIES_303_UNIVERSE_FILE,
    _ALIAS_TO_PROFILE_ID as _ALIAS_TO_PROFILE_ID,
    _UNSET,
    _UnsetSentinel,
)

logger = logging.getLogger("TradingAgent.Config.StrategyProfiles")


class StrategyProfileService(StrategyProfileCatalogBase):
    """Unified Single Source of Truth helper for inspecting and switching active strategy profiles."""

    @classmethod
    def apply_profile(
        cls,
        profile_name: str,
        *,
        decision_mode_override: DecisionMode | None = None,
        max_risk_amount_usd_override: float | None | _UnsetSentinel = _UNSET,
        preserve_paper_trading: bool = True,
        preserve_live_if_graduated: bool = False,
        account_fr53_graduated: bool = False,
        certification_verified: bool = False,
        target_path: str | Path | None = None,
        publish_reload: bool = True,
    ) -> Path:
        """
        Persist selected strategy profile strictly to the active settings.yaml via AtomicConfigWriter.
        Strictly preserves paper_trading.enabled unless preserve_paper_trading=False is requested.
        """
        from monika.core.config._custom_profile_bridge import (
            apply_mode_aware_paper_preservation,
            record_previous_profile_if_changed,
        )
        from monika.core.config.atomic_writer import AtomicConfigWriter
        from monika.core.config.schemas import TradingAgentConfig
        from monika.core.config.settings import load_yaml_dict_fast, resolve_config_path

        spec = cls.get_profile(profile_name)

        resolved_path = Path(target_path) if target_path is not None else Path(resolve_config_path())
        existing: dict[str, Any] = load_yaml_dict_fast(str(resolved_path)) if resolved_path.exists() else {}

        patch = cls.build_settings_patch(
            profile_name,
            decision_mode_override=decision_mode_override,
            max_risk_amount_usd_override=max_risk_amount_usd_override,
        )
        existing_edge = (
            existing.get("trading", {}).get("edge_strategy") if isinstance(existing.get("trading"), dict) else None
        )
        existing_strats = existing_edge.get("strategies") if isinstance(existing_edge, dict) else None
        if isinstance(existing_strats, dict):
            patch_strats = patch["trading"]["edge_strategy"]["strategies"]
            for extra_sid in existing_strats:
                if extra_sid not in patch_strats:
                    patch_strats[extra_sid] = {"enabled": False}

        # Merge into copy to validate full schema before writing
        merged = copy.deepcopy(existing)
        merged_trading = merged.setdefault("trading", {})
        if not isinstance(merged_trading, dict):
            merged_trading = {}
            merged["trading"] = merged_trading

        for k, v in patch["trading"].items():
            if k == "risk" and isinstance(merged_trading.get("risk"), dict):
                merged_trading["risk"] = {**merged_trading["risk"], **v}
            elif k == "edge_strategy" and isinstance(merged_trading.get("edge_strategy"), dict):
                merged_edge = {**merged_trading["edge_strategy"]}
                merged_edge["strategies"] = {**merged_edge.get("strategies", {}), **v["strategies"]}
                merged_edge["custom_strategy_ids"] = list(v.get("custom_strategy_ids", []))
                merged_edge["custom_profile_certification_hmac"] = v.get("custom_profile_certification_hmac")
                merged_trading["edge_strategy"] = merged_edge
            else:
                merged_trading[k] = v

        record_previous_profile_if_changed(existing, patch["trading"], merged_trading, spec.profile_id)

        raw_restricted = (
            existing.get("trading", {}).get("restricted_assets") if isinstance(existing.get("trading"), dict) else None
        )
        if isinstance(raw_restricted, list):
            clean_restricted = list(dict.fromkeys(str(s).strip().upper() for s in raw_restricted if str(s).strip()))
            merged_trading["restricted_assets"] = clean_restricted
            patch["trading"]["restricted_assets"] = list(clean_restricted)
            restricted_set = set(clean_restricted)
            if restricted_set:
                for u_key in ("asset_universe", "symbols"):
                    filtered_u = [s for s in merged_trading[u_key] if str(s).strip().upper() not in restricted_set]
                    merged_trading[u_key] = filtered_u
                    patch["trading"][u_key] = list(filtered_u)

        # Fail-closed paper_trading preservation invariant (AGENTS.md §1)
        apply_mode_aware_paper_preservation(
            existing,
            patch,
            merged,
            merged_trading,
            is_custom=spec.is_custom,
            preserve_paper_trading=preserve_paper_trading,
            preserve_live_if_graduated=preserve_live_if_graduated,
            account_fr53_graduated=account_fr53_graduated,
            certification_verified=certification_verified,
        )

        from monika.core.config.migrations import CURRENT_CONFIG_VERSION, get_config_version, migrate_config

        if get_config_version(existing) < CURRENT_CONFIG_VERSION:
            patch["_config_version"] = CURRENT_CONFIG_VERSION
            merged["_config_version"] = CURRENT_CONFIG_VERSION

        migrated_merged, _ = migrate_config(merged)
        TradingAgentConfig.model_validate(migrated_merged)
        written = AtomicConfigWriter.update_in_place(resolved_path, patch)

        if publish_reload:
            try:
                from monika.core.config.config_manager import ConfigManager

                cm = ConfigManager.get_instance()
                if str(written) not in [str(Path(p).resolve()) for p in cm.config_paths if p]:
                    cm.config_paths.append(str(written))
                cm.check_for_updates()
            except Exception as err:
                logger.debug(f"ConfigManager reload after profile apply non-fatal: {err}")

        return written

    @classmethod
    def rollback_previous_profile(
        cls,
        *,
        target_path: str | Path | None = None,
        publish_reload: bool = True,
    ) -> tuple[str, Path]:
        """Roll back to trading.previous_strategy_profile (restoring previous_decision_mode if recorded)."""
        from monika.core.config._custom_profile_bridge import (
            read_previous_decision_mode_for_rollback,
            read_previous_profile_for_rollback,
        )
        from monika.core.config._profile_mode_preserve import normalize_decision_mode
        from monika.core.config.settings import resolve_config_path

        resolved_path = Path(target_path) if target_path is not None else Path(resolve_config_path())
        prev_pid = read_previous_profile_for_rollback(resolved_path)
        prev_dm = normalize_decision_mode(read_previous_decision_mode_for_rollback(resolved_path))
        written = cls.apply_profile(
            prev_pid,
            target_path=resolved_path,
            publish_reload=publish_reload,
            decision_mode_override=prev_dm,
        )
        return prev_pid, written


def get_profile_graduation_strategy_ids(settings: dict[str, Any] | None) -> tuple[str, ...]:
    """Return active strategy IDs scoped for Paper Graduation under the current profile."""
    trading = settings.get("trading", {}) if isinstance(settings, dict) else {}
    if not isinstance(trading, dict):
        return ()
    active_prof = str(trading.get("strategy_profile") or "").strip().lower()
    decision_mode = str(trading.get("decision_mode") or "hybrid").strip().lower()
    ids: list[str] = []
    spec = STRATEGY_PROFILES.get(active_prof)
    if spec is not None and decision_mode != "ai_only":
        for sid, scfg in spec.strategies.items():
            if isinstance(scfg, dict) and scfg.get("enabled", False):
                ids.append(sid)
    elif spec is None:
        from monika.core.config._custom_profile_bridge import get_custom_graduation_strategy_ids

        ids.extend(get_custom_graduation_strategy_ids(active_prof, decision_mode))
    return tuple(dict.fromkeys(ids))


def _trading_mode_flags(settings: Mapping[str, Any] | None) -> tuple[str, str]:
    if not isinstance(settings, Mapping):
        return "classic_confluence", "ai_only"
    trading = settings.get("trading", {})
    if not isinstance(trading, Mapping):
        return "classic_confluence", "ai_only"
    ai_engine = str(trading.get("ai_engine") or "classic_confluence").strip().lower()
    decision_mode = str(trading.get("decision_mode") or "ai_only").strip().lower()
    return ai_engine, decision_mode


def is_macro_regime_council_mode(settings: Mapping[str, Any] | None) -> bool:
    """Return True when `ai_engine` is configured as `macro_regime_council`."""
    ai_engine, _ = _trading_mode_flags(settings)
    return ai_engine == "macro_regime_council"


def is_classic_stage2_disabled(settings: Mapping[str, Any] | None) -> bool:
    """Return True only when classic PerAssetStage LLM reanalysis is disabled (pure quant_profile mode)."""
    _, decision_mode = _trading_mode_flags(settings)
    return decision_mode == "quant_profile"


__all__ = [
    "AIEngineMode",
    "DecisionMode",
    "DEFAULT_AI_ENGINE",
    "StrategyProfileSpec",
    "DETERMINISTIC_QUANT_PROFILE_STRATEGIES",
    "KNOWN_BUILTIN_STRATEGY_IDS",
    "MACRO_COUNCIL_35_UNIVERSE",
    "PENTA_MULTI_ASSET_UNIVERSE",
    "STRATEGY_PROFILES",
    "StrategyProfileService",
    "QUANT_ASSET_UNIVERSE",
    "CLASSIC_ASSET_UNIVERSE",
    "US_EQUITIES_303_UNIVERSE_FILE",
    "get_profile_graduation_strategy_ids",
    "is_classic_stage2_disabled",
    "is_macro_regime_council_mode",
]
