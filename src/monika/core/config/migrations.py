"""
Configuration schema versioning and forward-compatible migration engine.
Single Source of Truth for settings.yaml schema migrations.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Union

import yaml

from monika.core.config.catalog_materializer import materialize_models_catalog

logger = logging.getLogger("TradingAgent.Config.Migrations")

CURRENT_CONFIG_VERSION = 9
SUPPORT_FLOOR_VERSION = 1

_LEGACY_RETIRED_BUILTINS: frozenset[str] = frozenset(
    {
        "profile_a_conservative",
        "profile_b_optimal",
        "profile_c_low_dd",
        "ai_only",
        "hybrid_optimal",
        "hybrid_macro_council",
        "a",
        "b",
        "c",
        "profil_a",
        "profil_b",
        "profil_c",
        "profile_a",
        "profile_b",
        "profile_c",
        "hybrid",
        "macro_council",
        "council",
        "hybrid_council",
        "fortress",
        "hybrid_fortress",
        "classic",
    }
)

_RETIRED_SECTION_KEYS: dict[tuple[str, ...], tuple[str, ...]] = {
    ("execution",): (
        "broker",
        "mt5_linux_host",
        "mt5_linux_port",
        "max_analysis_age_hours",
        "max_brief_age_hours",
    ),
    ("telegram",): ("notification_events",),
    ("harness",): ("enable_legacy_turn6_tool_stubbing", "enable_prefetch_distillation"),
    ("paper_trading",): ("allow_offline_spread_skip",),
    ("trading", "paper_trading"): ("allow_offline_spread_skip",),
    ("trading", "schedule"): ("price_fetch_minutes",),
    ("trading", "edge_strategy", "gap_fade"): ("min_gap_pips", "assumed_spread_pips", "assumed_slippage_pips"),
    ("trading", "risk"): ("strategy_min_rr_overrides",),
    ("risk",): ("strategy_min_rr_overrides",),
    ("trading", "timesfm"): (
        "sizing_tail_risk_adjustment",
        "stat_arb_confirmation",
        "momentum_anti_exhaustion",
        "macro_covariate_sources",
        "council_representatives_sync",
    ),
    ("trading", "timesfm", "expectancy_gate"): ("min_probabilistic_expectancy",),
    ("trading", "timesfm", "conformal"): ("asymmetric_split_tail",),
    ("trading", "timesfm", "mean_reversion_gate"): (
        "on_demand_batch",
        "use_3frame_market_neutral",
        "include_live_open_quote",
    ),
    ("trading", "timesfm", "sizing"): ("smooth_sigmoid",),
    ("timesfm",): (
        "sizing_tail_risk_adjustment",
        "stat_arb_confirmation",
        "momentum_anti_exhaustion",
        "macro_covariate_sources",
        "council_representatives_sync",
    ),
    ("timesfm", "expectancy_gate"): ("min_probabilistic_expectancy",),
    ("timesfm", "conformal"): ("asymmetric_split_tail",),
    ("timesfm", "mean_reversion_gate"): (
        "on_demand_batch",
        "use_3frame_market_neutral",
        "include_live_open_quote",
    ),
    ("timesfm", "sizing"): ("smooth_sigmoid",),
    ("trading", "position_review"): ("auto_close_require_negative_pnl",),
    ("trading", "position_guardian"): ("close_if_near_event_minutes",),
    ("trading", "weekend_management"): ("alert_hour_utc",),
    ("scraping",): ("rate_limit_seconds", "finnhub_calendar_fallback"),
    ("context_compaction",): ("synthesis_threshold", "emergency_threshold"),
    ("ssvp",): (
        "require_adjudication_in_rationale",
        "precomputed_signal_confidence_threshold",
        "require_substantive_adjudication",
        "adjudication_min_explanation_chars",
        "post_event_brief_staleness_check",
        "post_event_surprise_threshold_pct",
        "post_event_lookback_hours",
        "cds_calibration_enabled",
        "cds_calibration_interval_hours",
        "cds_calibration_min_trades",
        "cds_predictive_threshold_gap",
        "specialist_conflict_detection",
        "specialist_conflict_requires_adjudication",
        "context_split_detection",
        "context_split_alert_on_actionable",
    ),
    ("adversarial_check",): ("hard_block_on_rr_error", "hard_block_on_direction_conflict"),
    ("agent_architecture",): ("risk_debate_rounds", "memory_reflection"),
    ("pattern_similarity",): ("significance_level", "auto_bootstrap"),
    ("scenario_tree",): ("branch_types", "persist_trees"),
    ("llm",): ("stage_timeout_seconds", "providers", "model_catalog"),
    ("backtest",): ("min_bars_between_signals",),
    ("analysis", "agentic"): ("allow_web_search_escalation",),
    ("ui",): ("steer_mode",),
}

DEFAULT_SUBSETS: dict[str, Any] = {
    "_config_version": CURRENT_CONFIG_VERSION,
    "execution": {
        "adapter_type": "live",
        "remote_gateway_url": "http://127.0.0.1:8080",
    },
    "paper_trading": {
        "enabled": True,
        "initial_balance": 10000.0,
        "min_trades_for_live": 50,
        "min_win_rate_for_live": 0.55,
    },
    "harness": {
        "compaction_cooldown_seconds": 120.0,
        "max_context_chars": 100000,
        "retain_recent_turns": 2,
    },
    "benchmark": {
        "max_drift_pct": 15.0,
    },
    "security": {
        "quarantine_days": 30,
        "prompt_injection_threshold": 0.85,
        "ssrf_allowed_ports": [80, 443],
        "denial_breaker_threshold": 5,
        "audit_logging": True,
    },
}

MIGRATION_REGISTRY: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}


def register_migration(version: int):
    """Decorator to register a migration function for a specific target version."""

    def decorator(fn: Callable[[dict[str, Any]], dict[str, Any]]):
        MIGRATION_REGISTRY[version] = fn
        return fn

    return decorator


def get_config_version(config: dict[str, Any]) -> int:
    """Returns the integer schema version of the config dictionary."""
    if not isinstance(config, dict):
        return 0
    return int(config.get("_config_version", 0))


def require_parseable_config(path: Union[str, Path]) -> None:
    """
    Fail-closed validation: verify that the configuration file exists and has valid YAML syntax
    before the agent initializes execution loops.
    """
    target = Path(path).resolve()
    if not target.exists():
        raise SystemExit(f"[FATAL] Configuration file not found: {target}")

    try:
        raw_text = target.read_text(encoding="utf-8")
        parsed = yaml.load(raw_text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        if not isinstance(parsed, dict):
            raise ValueError(f"Root YAML element must be a dictionary, got {type(parsed).__name__}")
    except Exception as exc:
        logger.critical(f"Fail-closed: configuration at {target} is unparseable: {exc}")
        raise SystemExit(
            f"\n[FATAL] Configuration file has syntax or parse errors: {target}\n"
            f"Details: {exc}\n"
            "Aborting startup to prevent running with unintended or corrupted defaults.\n"
        ) from exc


def _get_nested_dict(root: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any] | None:
    cur: Any = root
    for part in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur if isinstance(cur, dict) else None


def _consolidate_v4_paper_trading(settings: dict[str, Any]) -> list[str]:
    """Merge legacy `trading.paper_trading` into canonical root `paper_trading`."""
    changes: list[str] = []
    trading_sec = settings.get("trading")
    if isinstance(trading_sec, dict) and "paper_trading" in trading_sec:
        nested_pt = trading_sec.pop("paper_trading")
        root_pt = settings.get("paper_trading")
        if isinstance(root_pt, bool):
            root_dict: dict[str, Any] = {"enabled": root_pt}
        elif isinstance(root_pt, dict):
            root_dict = dict(root_pt)
        else:
            root_dict = {}
        if isinstance(nested_pt, bool):
            root_dict.setdefault("enabled", nested_pt)
        elif isinstance(nested_pt, dict):
            for k, v in nested_pt.items():
                if k not in root_dict:
                    root_dict[k] = copy.deepcopy(v)
        root_dict.setdefault("enabled", True)
        settings["paper_trading"] = root_dict
        changes.append("Consolidated 'trading.paper_trading' into canonical root 'paper_trading'")
    return changes


def _cleanup_legacy_keys(settings: dict[str, Any]) -> list[str]:
    """Translate or remove deprecated YAML keys so strict Pydantic validation passes."""
    cleaned: list[str] = []

    if "risk_per_trade_pct" in settings:
        settings.pop("risk_per_trade_pct", None)
        cleaned.append("Removed stray root 'risk_per_trade_pct' key")

    if "token_budget" in settings:
        tb = settings.pop("token_budget")
        if isinstance(tb, dict):
            ct = settings.setdefault("cost_tracking", {})
            if isinstance(ct, dict):
                key_map = {
                    "monthly_limit_usd": "monthly_budget_usd",
                    "daily_limit_usd": "daily_budget_usd",
                    "warning_threshold_pct": "alert_threshold_pct",
                }
                for old_k, new_k in key_map.items():
                    if old_k in tb and new_k not in ct:
                        ct[new_k] = tb[old_k]
        cleaned.append("Removed deprecated 'token_budget' section (translated into 'cost_tracking')")

    if "learning_loop" in settings:
        settings.pop("learning_loop", None)
        cleaned.append("Removed deprecated 'learning_loop' section")

    if "claude" in settings:
        legacy_claude = settings.pop("claude")
        if isinstance(legacy_claude, dict):
            analysis_sec = settings.setdefault("analysis", {})
            if isinstance(analysis_sec, dict):
                for k, v in legacy_claude.items():
                    if k not in analysis_sec:
                        analysis_sec[k] = copy.deepcopy(v)
        cleaned.append("Migrated deprecated 'claude' section into 'analysis'")

    if "progressive_tools" in settings:
        settings.pop("progressive_tools", None)
        cleaned.append("Removed retired 'progressive_tools' section")

    for section_path, dead_keys in _RETIRED_SECTION_KEYS.items():
        target = _get_nested_dict(settings, section_path)
        if target is None:
            continue
        prefix = ".".join(section_path)
        for dead_key in dead_keys:
            if dead_key in target:
                target.pop(dead_key, None)
                cleaned.append(f"Removed deprecated '{prefix}.{dead_key}'")

    # Normalize legacy risk.max_drawdown_pct alias into max_daily_drawdown_percent
    risk_containers: list[tuple[str, dict[str, Any]]] = []
    if isinstance(settings.get("risk"), dict):
        risk_containers.append(("risk", settings["risk"]))
    trading_sec = settings.get("trading")
    if isinstance(trading_sec, dict) and isinstance(trading_sec.get("risk"), dict):
        risk_containers.append(("trading.risk", trading_sec["risk"]))

    for label, risk_dict in risk_containers:
        if "max_drawdown_pct" in risk_dict:
            legacy_dd = risk_dict.pop("max_drawdown_pct")
            if legacy_dd is not None and "max_daily_drawdown_percent" not in risk_dict:
                risk_dict["max_daily_drawdown_percent"] = legacy_dd
            if legacy_dd is not None and "daily_drawdown_limit" not in risk_dict:
                risk_dict["daily_drawdown_limit"] = legacy_dd
            cleaned.append(f"Migrated '{label}.max_drawdown_pct' -> '{label}.max_daily_drawdown_percent'")
        if "max_weekly_drawdown_pct" in risk_dict:
            legacy_weekly = risk_dict.pop("max_weekly_drawdown_pct")
            if legacy_weekly is not None and "max_weekly_drawdown_percent" not in risk_dict:
                risk_dict["max_weekly_drawdown_percent"] = legacy_weekly
            cleaned.append(f"Migrated '{label}.max_weekly_drawdown_pct' -> '{label}.max_weekly_drawdown_percent'")
        if "max_lot_size" in risk_dict:
            legacy_lot = risk_dict.pop("max_lot_size")
            if legacy_lot is not None and "max_lot_per_symbol" not in risk_dict:
                risk_dict["max_lot_per_symbol"] = legacy_lot
            cleaned.append(f"Migrated '{label}.max_lot_size' -> '{label}.max_lot_per_symbol'")

    llm_sec = settings.get("llm")
    if isinstance(llm_sec, dict) and isinstance(llm_sec.get("task_roles"), dict):
        from monika.core.config.role_profiles import normalize_task_roles_dict

        cleaned.extend(normalize_task_roles_dict(llm_sec["task_roles"], pop_legacy=True))

    bench_sec = settings.get("benchmark")
    if isinstance(bench_sec, dict) and isinstance(bench_sec.get("tiers"), dict):
        from monika.core.config.role_profiles import LEGACY_ROLE_ALIASES

        tiers_dict = bench_sec["tiers"]
        if "system_one" in tiers_dict:
            legacy_tier = tiers_dict.pop("system_one")
            if "decision_model" not in tiers_dict:
                tiers_dict["decision_model"] = legacy_tier
                cleaned.append("Migrated 'benchmark.tiers.system_one' -> 'benchmark.tiers.decision_model'")
            else:
                cleaned.append("Removed redundant legacy 'benchmark.tiers.system_one'")
        for tier_name, tier_cfg in tiers_dict.items():
            if isinstance(tier_cfg, dict) and isinstance(tier_cfg.get("target_tasks"), list):
                orig_tasks = tier_cfg["target_tasks"]
                new_tasks = list(dict.fromkeys(LEGACY_ROLE_ALIASES.get(str(t), str(t)) for t in orig_tasks))
                if new_tasks != orig_tasks:
                    tier_cfg["target_tasks"] = new_tasks
                    cleaned.append(f"Normalized legacy task IDs in 'benchmark.tiers.{tier_name}.target_tasks'")

    return cleaned


def _apply_v1_to_v2(cfg: dict[str, Any]) -> dict[str, Any]:
    """Applies schema updates from v1 to v2."""
    settings = copy.deepcopy(cfg)
    v2_subsets = ["execution", "paper_trading"]
    for section in v2_subsets:
        default_vals = DEFAULT_SUBSETS.get(section, {})
        if section not in settings:
            settings[section] = copy.deepcopy(default_vals)
        elif isinstance(default_vals, dict) and isinstance(settings[section], dict):
            for k, v in default_vals.items():
                if k not in settings[section]:
                    settings[section][k] = copy.deepcopy(v)
    settings["_config_version"] = 2
    return settings


def _apply_v2_to_v3(cfg: dict[str, Any]) -> dict[str, Any]:
    """Applies schema updates from v2 to v3."""
    settings = copy.deepcopy(cfg)
    v3_subsets = ["harness", "benchmark", "security"]
    for section in v3_subsets:
        default_vals = DEFAULT_SUBSETS.get(section, {})
        if section not in settings:
            settings[section] = copy.deepcopy(default_vals)
        elif isinstance(default_vals, dict) and isinstance(settings[section], dict):
            for k, v in default_vals.items():
                if k not in settings[section]:
                    settings[section][k] = copy.deepcopy(v)
    settings["_config_version"] = 3
    return settings


def _apply_v3_to_v4(cfg: dict[str, Any]) -> dict[str, Any]:
    """Applies schema updates from v3 to v4 (canonical analysis, root paper_trading, dead key retirement)."""
    settings = copy.deepcopy(cfg)
    _consolidate_v4_paper_trading(settings)
    _cleanup_legacy_keys(settings)
    settings["_config_version"] = 4
    return settings


def _apply_v4_to_v5(cfg: dict[str, Any]) -> dict[str, Any]:
    """Apply in-memory v4 -> v5 migration: remove legacy llm.providers and llm.model_catalog from settings."""
    settings = copy.deepcopy(cfg)
    llm_sec = settings.get("llm")
    if isinstance(llm_sec, dict):
        llm_sec.pop("providers", None)
        llm_sec.pop("model_catalog", None)
    _cleanup_legacy_keys(settings)
    settings["_config_version"] = 5
    return settings


def _apply_v5_to_v6(cfg: dict[str, Any]) -> dict[str, Any]:
    """Apply v5 -> v6 migration: retire strategy_min_rr_overrides & upgrade legacy profiles to penta_multi_asset."""
    from monika.core.config._strategy_profile_catalog import StrategyProfileCatalogBase

    settings = copy.deepcopy(cfg)
    _cleanup_legacy_keys(settings)

    trading = settings.get("trading")
    if isinstance(trading, dict):
        risk_sec = trading.get("risk")
        if isinstance(risk_sec, dict):
            risk_sec.pop("strategy_min_rr_overrides", None)
        raw_prev = str(trading.get("previous_strategy_profile") or "").strip().lower()
        if raw_prev in _LEGACY_RETIRED_BUILTINS:
            trading["previous_strategy_profile"] = None

        raw_prof = str(trading.get("strategy_profile") or "").strip().lower()
        if raw_prof in _LEGACY_RETIRED_BUILTINS:
            patch = StrategyProfileCatalogBase.build_settings_patch("penta_multi_asset")["trading"]
            trading["strategy_profile"] = patch["strategy_profile"]
            trading["decision_mode"] = patch["decision_mode"]
            trading["ai_engine"] = patch["ai_engine"]
            trading["allow_hedging"] = False
            restricted = {str(s).strip().upper() for s in (trading.get("restricted_assets") or []) if str(s).strip()}
            for u_key in ("asset_universe", "symbols"):
                trading[u_key] = [s for s in patch[u_key] if s.upper() not in restricted]
            trading["quant_universe_file"] = patch["quant_universe_file"]
            raw_risk = trading.get("risk")
            cur_risk: dict[str, Any] = dict(raw_risk) if isinstance(raw_risk, dict) else {}
            cur_risk.update(patch["risk"])
            cur_risk.pop("strategy_min_rr_overrides", None)
            trading["risk"] = cur_risk
            raw_edge = trading.get("edge_strategy")
            cur_edge: dict[str, Any] = dict(raw_edge) if isinstance(raw_edge, dict) else {}
            cur_edge["strategies"] = patch["edge_strategy"]["strategies"]
            trading["edge_strategy"] = cur_edge
        elif not raw_prof:
            trading["strategy_profile"] = "penta_multi_asset"

    # Fail-closed paper_trading preservation
    pt_sec = settings.get("paper_trading")
    if pt_sec is None:
        settings["paper_trading"] = {"enabled": True}
    elif isinstance(pt_sec, dict) and "enabled" not in pt_sec:
        pt_sec["enabled"] = True

    settings["_config_version"] = 6
    return settings


def _apply_v6_to_v7(cfg: dict[str, Any]) -> dict[str, Any]:
    """Apply v6 -> v7 migration: Multi-Asset Core adaptive CPPI, London Gold activation, Tri-AI defaults."""
    settings = copy.deepcopy(cfg)
    _cleanup_legacy_keys(settings)

    trading = settings.get("trading")
    if isinstance(trading, dict):
        prof = str(trading.get("strategy_profile") or "penta_multi_asset").strip().lower()
        if prof == "penta_multi_asset":
            if trading.get("decision_mode") in (None, "", "hybrid"):
                trading["decision_mode"] = "quant_profile"
            raw_risk = trading.get("risk")
            if isinstance(raw_risk, dict):
                if raw_risk.get("max_weekly_drawdown_percent") in (None, 15.0):
                    raw_risk["max_weekly_drawdown_percent"] = 10.0
                raw_risk.setdefault("max_daily_new_entry_heat_pct", 6.5)
                raw_risk.setdefault(
                    "cppi_governor",
                    {
                        "enabled": True,
                        "dd_floor_pct": 14.0,
                        "min_multiplier": 0.30,
                        "max_boost_multiplier": 1.40,
                        "friday_cap_all_day": True,
                        "friday_max_multiplier": 1.00,
                        "stale_mtm_fallback_multiplier": 0.50,
                    },
                )
                svp = raw_risk.get("sleeve_vol_parity_multipliers")
                if isinstance(svp, dict):
                    svp.setdefault("london_gold_breakout", 1.15)
            raw_edge = trading.get("edge_strategy")
            if isinstance(raw_edge, dict):
                strats = raw_edge.get("strategies")
                if isinstance(strats, dict):
                    prev_lgb = strats.get("london_gold_breakout")
                    base_lgb: dict[str, Any] = dict(prev_lgb) if isinstance(prev_lgb, dict) else {}
                    strats["london_gold_breakout"] = {
                        **base_lgb,
                        "enabled": True,
                        "min_d1_atr_pct": 0.0135,
                        "max_hold_hours": 14.0,
                    }
                    c4 = strats.get("crypto_donchian_h4")
                    if isinstance(c4, dict):
                        c4["enabled"] = False
                    else:
                        strats["crypto_donchian_h4"] = {"enabled": False}
        raw_tfm = trading.get("timesfm")
        if isinstance(raw_tfm, dict):
            mr_gate = raw_tfm.get("mean_reversion_gate")
            if isinstance(mr_gate, dict):
                mr_gate.setdefault(
                    "per_strategy_drop_quantile",
                    {
                        "connors_rsi2_equity": 0.25,
                        "equity_intraday_gap_fade": 0.20,
                        "index_ibs_pullback": 0.18,
                    },
                )
            tfm_sz = raw_tfm.get("sizing")
            if isinstance(tfm_sz, dict):
                if tfm_sz.get("max_multiplier") == 1.2:
                    tfm_sz["max_multiplier"] = 1.25
                if tfm_sz.get("defensive_only_strategies") == ["index_ibs_pullback"]:
                    tfm_sz["defensive_only_strategies"] = []

    llm = settings.get("llm")
    if isinstance(llm, dict):
        ens = llm.get("decision_ensemble")
        if isinstance(ens, dict):
            if ens.get("primary_weight") == 0.85:
                ens["primary_weight"] = 0.75
            if ens.get("secondary_weight") == 0.15:
                ens["secondary_weight"] = 0.25
            if ens.get("smoothing_alpha") == 0.02:
                ens["smoothing_alpha"] = 0.05
            if ens.get("jsd_escalation_threshold") == 0.15:
                ens["jsd_escalation_threshold"] = 0.12
        task_roles = llm.get("task_roles")
        if isinstance(task_roles, dict):
            for role_cfg in task_roles.values():
                if not isinstance(role_cfg, dict):
                    continue
                fb_keys = sorted(
                    (k for k in role_cfg if k.startswith("fallback_") and k[9:].isdigit()),
                    key=lambda k: int(k[9:]),
                )
                if not fb_keys:
                    continue
                kept = [
                    role_cfg[k]
                    for k in fb_keys
                    if not str(role_cfg[k] or "").strip().lower().startswith("gemini-2.5-flash")
                ]
                if len(kept) != len(fb_keys):
                    for k in fb_keys:
                        role_cfg.pop(k, None)
                    for idx, val in enumerate(kept, 1):
                        role_cfg[f"fallback_{idx}"] = val

    analysis = settings.get("analysis")
    if isinstance(analysis, dict):
        zoma = analysis.get("zoma_visual_auditor")
        if isinstance(zoma, dict):
            zoma.setdefault("llm_outage_fallback_multiplier", 0.50)

    pt_sec = settings.get("paper_trading")
    if pt_sec is None:
        settings["paper_trading"] = {"enabled": True}
    elif isinstance(pt_sec, dict) and "enabled" not in pt_sec:
        pt_sec["enabled"] = True

    settings["_config_version"] = 7
    return settings


def _normalize_v8_helium_ids(node: Any) -> Any:
    if isinstance(node, str):
        low = node.strip().lower()
        if low.startswith("gemini-4-helium"):
            return "gemini-helium" + node.strip()[len("gemini-4-helium") :]
        return node
    if isinstance(node, list):
        return [_normalize_v8_helium_ids(x) for x in node]
    if isinstance(node, dict):
        return {k: _normalize_v8_helium_ids(v) for k, v in node.items()}
    return node


def _apply_v7_to_v8(cfg: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(cfg)
    llm_sec = out.get("llm")
    if isinstance(llm_sec, dict):
        out["llm"] = _normalize_v8_helium_ids(llm_sec)
    out["_config_version"] = 8
    return out


def _apply_v8_to_v9(cfg: dict[str, Any]) -> dict[str, Any]:
    """Non-destructive v8 -> v9 migration: backfill hybrid dual-track defaults without overwriting explicit decision_mode."""
    out = copy.deepcopy(cfg)
    trading = out.get("trading")
    if isinstance(trading, dict):
        profile_id = str(trading.get("strategy_profile") or "").strip().lower()
        raw_risk = trading.get("risk")
        if profile_id == "hyper_fortress_9" and isinstance(raw_risk, dict):
            raw_risk.setdefault("quant_max_concurrent", 24)
            raw_risk.setdefault("ai_council_max_concurrent", 4)
            raw_risk.setdefault("quant_daily_new_entry_heat_pct", 6.5)
            raw_risk.setdefault("ai_daily_new_entry_heat_pct", 2.0)
            raw_risk.setdefault("quant_max_daily_trades", 30)
            raw_risk.setdefault("ai_max_daily_trades", 5)
            raw_risk.setdefault("max_single_trade_risk_pct", 1.85)
            raw_risk.setdefault("ai_council_risk_percent_per_trade", 0.90)
    pt_sec = out.get("paper_trading")
    if pt_sec is None:
        out["paper_trading"] = {"enabled": True}
    elif isinstance(pt_sec, dict) and "enabled" not in pt_sec:
        pt_sec["enabled"] = True
    out["_config_version"] = 9
    return out


MIGRATION_REGISTRY[2] = _apply_v1_to_v2
MIGRATION_REGISTRY[3] = _apply_v2_to_v3
MIGRATION_REGISTRY[4] = _apply_v3_to_v4
MIGRATION_REGISTRY[5] = _apply_v4_to_v5
MIGRATION_REGISTRY[6] = _apply_v5_to_v6
MIGRATION_REGISTRY[7] = _apply_v6_to_v7
MIGRATION_REGISTRY[8] = _apply_v7_to_v8
MIGRATION_REGISTRY[9] = _apply_v8_to_v9


def migrate_settings(raw_settings: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """
    Applies schema migrations to in-memory settings dictionary.

    Returns:
        (migrated_settings, list_of_applied_migrations)
    """
    settings = copy.deepcopy(raw_settings)
    applied: list[str] = []

    version = settings.get("_config_version", 1)

    if version < 2:
        v2_subsets = ["execution", "paper_trading"]
        for section in v2_subsets:
            default_vals = DEFAULT_SUBSETS.get(section, {})
            if section not in settings:
                settings[section] = copy.deepcopy(default_vals)
                applied.append(f"Added missing section '{section}' with default schema")
            elif isinstance(default_vals, dict) and isinstance(settings[section], dict):
                for k, v in default_vals.items():
                    if k not in settings[section]:
                        settings[section][k] = copy.deepcopy(v)
                        applied.append(f"Added missing key '{section}.{k}'")
        settings["_config_version"] = 2
        applied.append("Upgraded config version to 2")
        version = 2

    if version < 3:
        v3_subsets = ["harness", "benchmark", "security"]
        for section in v3_subsets:
            default_vals = DEFAULT_SUBSETS.get(section, {})
            if section not in settings:
                settings[section] = copy.deepcopy(default_vals)
                applied.append(f"Added missing section '{section}' with default schema")
            elif isinstance(default_vals, dict) and isinstance(settings[section], dict):
                for k, v in default_vals.items():
                    if k not in settings[section]:
                        settings[section][k] = copy.deepcopy(v)
                        applied.append(f"Added missing key '{section}.{k}'")
        settings["_config_version"] = 3
        applied.append("Upgraded config version to 3")
        version = 3

    if version < 4:
        applied.extend(_consolidate_v4_paper_trading(settings))
        settings["_config_version"] = 4
        applied.append("Upgraded config version to 4")
        version = 4

    if version < 5:
        llm_sec = settings.get("llm")
        if isinstance(llm_sec, dict):
            if llm_sec.pop("providers", None) is not None:
                applied.append("Removed legacy 'llm.providers' (moved to config/models.yaml)")
            if llm_sec.pop("model_catalog", None) is not None:
                applied.append("Removed legacy 'llm.model_catalog' (moved to config/models.yaml)")
        settings["_config_version"] = 5
        applied.append("Upgraded config version to 5")
        version = 5

    if version < 6:
        migrated_v6 = _apply_v5_to_v6(settings)
        settings.clear()
        settings.update(migrated_v6)
        applied.append("Upgraded config version to 6 (penta_multi_asset + retired strategy_min_rr_overrides)")
        version = 6

    if version < 7:
        migrated_v7 = _apply_v6_to_v7(settings)
        settings.clear()
        settings.update(migrated_v7)
        applied.append("Upgraded config version to 7 (Multi-Asset Core CPPI + London Gold + Tri-AI calibration)")
        version = 7

    if version < 8:
        migrated_v8 = _apply_v7_to_v8(settings)
        settings.clear()
        settings.update(migrated_v8)
        applied.append("Upgraded config version to 8 (Hyper-Fortress 9 + official Gemini Helium wire IDs)")
        version = 8

    if version < 9:
        migrated_v9 = _apply_v8_to_v9(settings)
        settings.clear()
        settings.update(migrated_v9)
        applied.append("Upgraded config version to 9 (Hybrid v5 dual-track defaults, non-destructive)")
        version = 9

    applied.extend(_cleanup_legacy_keys(settings))
    return settings, applied


def migrate_config(config: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """
    Evaluates config schema version and applies sequential migrations up to CURRENT_CONFIG_VERSION.
    Returns (migrated_config_dict, was_modified).
    """
    if not isinstance(config, dict):
        return config, False

    current_ver = get_config_version(config)

    # Baseline legacy config (no _config_version) -> assign current baseline version and backfill required defaults
    if current_ver == 0:
        migrated, _ = migrate_settings(config)
        migrated["_config_version"] = CURRENT_CONFIG_VERSION
        return migrated, True

    if current_ver < SUPPORT_FLOOR_VERSION:
        raise ValueError(
            f"Config schema version {current_ver} is below minimum supported floor {SUPPORT_FLOOR_VERSION}. "
            "Please regenerate or manually update config."
        )

    if current_ver > CURRENT_CONFIG_VERSION:
        logger.warning(
            f"Config version {current_ver} is newer than software version {CURRENT_CONFIG_VERSION}. "
            "Running without schema modifications."
        )
        return config, False

    was_migrated = False
    migrated_cfg = copy.deepcopy(config)

    while current_ver < CURRENT_CONFIG_VERSION:
        next_ver = current_ver + 1
        if next_ver in MIGRATION_REGISTRY:
            logger.info(f"Applying config migration v{current_ver} -> v{next_ver}")
            migrated_cfg = MIGRATION_REGISTRY[next_ver](migrated_cfg)
        migrated_cfg["_config_version"] = next_ver
        current_ver = next_ver
        was_migrated = True

    cleaned = _cleanup_legacy_keys(migrated_cfg)
    if cleaned:
        was_migrated = True

    return migrated_cfg, was_migrated


__all__ = [
    "CURRENT_CONFIG_VERSION",
    "SUPPORT_FLOOR_VERSION",
    "register_migration",
    "get_config_version",
    "require_parseable_config",
    "materialize_models_catalog",
    "migrate_config",
    "migrate_settings",
    "DEFAULT_SUBSETS",
]
