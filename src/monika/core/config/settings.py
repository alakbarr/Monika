# ==============================================================================
# File: config/settings.py
# ==============================================================================

import hashlib
import json
import logging
import math
import os
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Literal, Mapping, Optional, Union, overload

import yaml

from monika.core.config.migrations import migrate_config, require_parseable_config
from monika.core.config.risk_defaults import get_timesfm_config
from monika.core.config.schemas import (
    ExecutionConfig,
    IndicatorsConfig,
    PaperTradingConfig,
    RiskConfig,
    TradingAgentConfig,
    TradingConfig,
)
from monika.core.paths import get_config_dir, get_profiles_dir, get_repo_root


def resolve_config_path() -> str:
    """Resolve the active settings YAML path respecting ProfileManager before canonical config/."""
    active_profile_path: str | None = None
    marker_candidates = [Path("profiles/active_profile"), get_profiles_dir() / "active_profile"]
    for marker in marker_candidates:
        if marker.exists():
            try:
                p_name = marker.read_text(encoding="utf-8").strip()
                if p_name and p_name != "default":
                    cand_cfg = marker.parent / p_name / "settings.yaml"
                    if cand_cfg.is_file():
                        active_profile_path = str(cand_cfg)
                        break
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

    if active_profile_path and os.path.isfile(active_profile_path):
        return active_profile_path

    cfg_dir = get_config_dir()
    cfg_yaml = cfg_dir / "settings.yaml"
    cfg_example = cfg_dir / "settings.example.yaml"
    if cfg_yaml.is_file():
        return str(cfg_yaml)
    if cfg_example.is_file():
        return str(cfg_example)
    if os.path.isfile("config/settings.yaml"):
        return "config/settings.yaml"
    if os.path.isfile("config/settings.example.yaml"):
        return "config/settings.example.yaml"
    return str(cfg_example)


def _resolve_env_str(val: str) -> str:
    """Resolve ${VAR:default} environment variable placeholders recursively."""
    if not isinstance(val, str) or "${" not in val:
        return val
    curr = val
    for _ in range(5):
        if "${" not in curr:
            break

        def _repl(m: re.Match) -> str:
            inner = m.group(1)
            if ":" in inner:
                var_name, default_val = inner.split(":", 1)
                env_val = os.environ.get(var_name.strip())
                return env_val if (env_val is not None and env_val != "") else _resolve_env_str(default_val)
            return os.environ.get(inner.strip(), "")

        new_val = re.sub(r"\$\{([^{}]+)\}", _repl, curr)
        if new_val == curr:
            break
        curr = new_val
    return curr


def _resolve_env_vars(obj: Any) -> Any:
    """Recursively interpolate environment variables in dicts, lists, and strings."""
    if isinstance(obj, dict):
        return {k: _resolve_env_vars(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_resolve_env_vars(item) for item in obj]
    elif isinstance(obj, str):
        return _resolve_env_str(obj)
    return obj


DEFAULT_MONTHLY_BUDGET_USD = 60.0
DEFAULT_WEEKLY_BUDGET_USD = 18.0
DEFAULT_DAILY_BUDGET_USD = 3.0

logger = logging.getLogger("TradingAgent.Config")

_LKG_SETTINGS_CACHE: dict[str, Any] = {}
_LKG_WRITE_LOCK = threading.RLock()


def save_lkg_good_backup(path: str, raw_content: str | None = None) -> None:
    """Atomically update `<path>.good` ONLY during explicit config writes after validation passes."""
    if raw_content is None and isinstance(path, str) and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as rf:
                raw_content = rf.read()
        except OSError as exc:
            logger.debug(f"Unable to read {path} for LKG backup: {exc}")
            return
    if not raw_content or not isinstance(path, str):
        return
    if path.endswith(".example.yaml") or os.getenv("MONIKA_DISABLE_CONFIG_LKG_WRITE", "") == "1":
        return
    if not os.path.isfile(path):
        return

    good_backup_path = f"{path}.good"
    new_digest = hashlib.sha256(raw_content.encode("utf-8")).hexdigest()
    tmp_path = f"{good_backup_path}.{uuid.uuid4().hex}.tmp"
    with _LKG_WRITE_LOCK:
        try:
            if os.path.isfile(good_backup_path):
                with open(good_backup_path, encoding="utf-8") as gf:
                    existing_digest = hashlib.sha256(gf.read().encode("utf-8")).hexdigest()
                if existing_digest == new_digest:
                    return
            parent_dir = os.path.dirname(os.path.abspath(good_backup_path))
            os.makedirs(parent_dir, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as tf:
                tf.write(raw_content)
                tf.flush()
                os.fsync(tf.fileno())
            os.replace(tmp_path, good_backup_path)
        except Exception as exc:
            logger.debug(f"Failed writing validated LKG backup {good_backup_path}: {exc}")
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    logging.getLogger("monika.suppressed").debug("suppressed")


_write_lkg_good_backup = save_lkg_good_backup


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge overlay dict into base dict."""
    merged = dict(base)
    for key, value in overlay.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def get_paper_trading_config(settings: dict[str, Any] | None) -> dict[str, Any]:
    """
    Extract and normalize paper_trading configuration safely whether specified
    as a boolean (e.g. paper_trading: true) or a dictionary.
    Guarantees that downstream callers can safely access keys via .get() or brackets.
    """
    defaults: dict[str, Any] = {
        "enabled": True,
        "initial_balance": 10000.0,
        "streak_loss_policy": "warn_and_scale",
        "streak_risk_scale_factor": 0.5,
        "pause_system_on_daily_sl_limit": False,
        "suspension_hours": 12,
        "tp_detection_method": "close_price",
        "realistic_sl_tp_conflict": "sl_wins",
        "max_paper_trade_holding_hours": 24.0,
        "spread_realistic_multiplier": 2.0,
    }
    if not isinstance(settings, dict):
        return defaults

    trading_cfg = settings.get("trading") if isinstance(settings.get("trading"), dict) else {}
    trading_pt = trading_cfg.get("paper_trading") if isinstance(trading_cfg, dict) else None
    root_pt = settings.get("paper_trading")

    merged = dict(defaults)

    if isinstance(root_pt, bool):
        merged["enabled"] = root_pt
    elif isinstance(root_pt, dict):
        merged = _deep_merge(merged, root_pt)

    if isinstance(trading_pt, bool):
        merged["enabled"] = trading_pt
    elif isinstance(trading_pt, dict):
        merged = _deep_merge(merged, trading_pt)

    return merged


def get_analysis_config(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """Merge legacy `claude` section (base) with canonical `analysis` section (override)."""
    if not isinstance(settings, Mapping):
        return {}
    legacy_claude = settings.get("claude")
    analysis_sec = settings.get("analysis")
    merged: dict[str, Any] = {}
    if isinstance(legacy_claude, Mapping):
        merged = _deep_merge(merged, dict(legacy_claude))
    if isinstance(analysis_sec, Mapping):
        merged = _deep_merge(merged, dict(analysis_sec))
    return merged


def get_edge_strategy_config(settings: Mapping[str, Any] | None, strategy_id: str) -> dict[str, Any]:
    """Resolve per-strategy config merging legacy `edge_strategy.<id>` under canonical `edge_strategy.strategies.<id>`."""
    if not isinstance(settings, Mapping):
        return {}
    trading_sec = settings.get("trading")
    if not isinstance(trading_sec, Mapping):
        return {}
    edge_root = trading_sec.get("edge_strategy")
    if not isinstance(edge_root, Mapping):
        return {}
    merged: dict[str, Any] = {}
    legacy = edge_root.get(strategy_id)
    if isinstance(legacy, Mapping):
        merged = _deep_merge(merged, dict(legacy))
    nested = edge_root.get("strategies")
    if isinstance(nested, Mapping):
        strat_override = nested.get(strategy_id)
        if isinstance(strat_override, Mapping):
            merged = _deep_merge(merged, dict(strat_override))
    return merged


def get_security_config(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return normalized `security` config with fail-closed defaults."""
    defaults: dict[str, Any] = {
        "quarantine_days": 30,
        "prompt_injection_threshold": 0.85,
        "ssrf_allowed_ports": [80, 443],
        "denial_breaker_threshold": 5,
        "audit_logging": True,
    }
    if not isinstance(settings, Mapping):
        return defaults
    sec = settings.get("security")
    if isinstance(sec, Mapping):
        return _deep_merge(defaults, dict(sec))
    return defaults


DEFAULT_GRADUATION_MIN_TRADES: int = 50
DEFAULT_GRADUATION_MIN_WIN_RATE_PCT: float = 55.0


@dataclass(frozen=True)
class PaperGraduationThresholds:
    """Single source of truth for FR-5.3 paper-to-live graduation requirements."""

    min_trades: int
    min_win_rate_pct: float
    min_win_rate_ratio: float


def _parse_non_negative_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    if isinstance(val, float):
        if not math.isfinite(val) or val < 0.0 or not val.is_integer():
            return None
        return int(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        if not math.isfinite(f) or f < 0.0 or not f.is_integer():
            return None
        return int(f)
    return None


def _parse_win_rate_pct(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except TypeError, ValueError:
        return None
    if not math.isfinite(num) or num < 0.0 or num > 100.0:
        return None
    if 0.0 < num <= 1.0:
        return round(num * 100.0, 4)
    return round(num, 4)


def get_paper_graduation_thresholds(settings: dict[str, Any] | None) -> PaperGraduationThresholds:
    """Resolve canonical paper graduation thresholds (trades + win rate) from settings.

    Precedence for trades:
      ``trading.min_paper_trades_before_live`` -> ``paper_trading.min_trades_for_live``
      -> ``trading.paper_trading.min_trades_for_live`` -> ``execution.min_paper_trades_before_live``
      -> ``DEFAULT_GRADUATION_MIN_TRADES`` (50).

    Precedence for win rate:
      ``trading.min_paper_win_rate_pct`` -> ``paper_trading.min_win_rate_for_live``
      -> ``trading.paper_trading.min_win_rate_for_live`` -> ``trading.graduation_min_win_rate``
      -> ``execution.graduation_min_win_rate`` -> ``DEFAULT_GRADUATION_MIN_WIN_RATE_PCT`` (55.0).

    Fail-closed on missing/None/non-numeric/NaN/Inf/negative/>100 values (falls back to defaults).
    Valid configured values (including ratio 0.55 vs pct 55.0) are honored without upward clamping.
    """
    if not isinstance(settings, dict):
        return PaperGraduationThresholds(
            min_trades=DEFAULT_GRADUATION_MIN_TRADES,
            min_win_rate_pct=DEFAULT_GRADUATION_MIN_WIN_RATE_PCT,
            min_win_rate_ratio=round(DEFAULT_GRADUATION_MIN_WIN_RATE_PCT / 100.0, 6),
        )

    raw_trading = settings.get("trading")
    trading_cfg: dict[str, object] = raw_trading if isinstance(raw_trading, dict) else {}
    raw_root_pt = settings.get("paper_trading")
    root_pt: dict[str, object] = raw_root_pt if isinstance(raw_root_pt, dict) else {}
    raw_trading_pt = trading_cfg.get("paper_trading")
    trading_pt: dict[str, object] = raw_trading_pt if isinstance(raw_trading_pt, dict) else {}
    raw_exec_cfg = settings.get("execution")
    exec_cfg: dict[str, object] = raw_exec_cfg if isinstance(raw_exec_cfg, dict) else {}

    min_trades: Optional[int] = None
    for candidate in (
        trading_cfg.get("min_paper_trades_before_live"),
        root_pt.get("min_trades_for_live"),
        trading_pt.get("min_trades_for_live"),
        exec_cfg.get("min_paper_trades_before_live"),
    ):
        parsed_t = _parse_non_negative_int(candidate)
        if parsed_t is not None:
            min_trades = parsed_t
            break
    if min_trades is None:
        min_trades = DEFAULT_GRADUATION_MIN_TRADES

    min_wr_pct: Optional[float] = None
    for candidate in (
        trading_cfg.get("min_paper_win_rate_pct"),
        root_pt.get("min_win_rate_for_live"),
        trading_pt.get("min_win_rate_for_live"),
        trading_cfg.get("graduation_min_win_rate"),
        exec_cfg.get("graduation_min_win_rate"),
    ):
        parsed_wr = _parse_win_rate_pct(candidate)
        if parsed_wr is not None:
            min_wr_pct = parsed_wr
            break
    if min_wr_pct is None:
        min_wr_pct = DEFAULT_GRADUATION_MIN_WIN_RATE_PCT

    return PaperGraduationThresholds(
        min_trades=min_trades,
        min_win_rate_pct=min_wr_pct,
        min_win_rate_ratio=round(min_wr_pct / 100.0, 6),
    )


def validate_config(settings: dict[str, Any]) -> TradingAgentConfig:
    """Validate settings dict against TradingAgentConfig schema and return strongly-typed model."""
    try:
        validated = TradingAgentConfig.model_validate(settings)
        return validated
    except Exception as exc:
        logger.error(f"Configuration validation failed: {exc}")
        raise ValueError(f"Invalid configuration: {exc}") from exc


@overload
def load_settings(
    path: Union[str, dict[str, Any], None] = None, validate: bool = False, *, return_model: Literal[True]
) -> TradingAgentConfig: ...
@overload
def load_settings(
    path: Union[str, dict[str, Any], None] = None, validate: bool = False, return_model: Literal[False] = False
) -> dict[str, Any]: ...
@overload
def load_settings(
    path: Union[str, dict[str, Any], None] = None, validate: bool = False, return_model: bool = False
) -> Union[dict[str, Any], TradingAgentConfig]: ...
def load_settings(
    path: Union[str, dict[str, Any], None] = None, validate: bool = False, return_model: bool = False
) -> Union[dict[str, Any], TradingAgentConfig]:
    """Memuat pengaturan utama dari file YAML beserta file split modular jika ada."""
    settings: dict[str, Any]
    raw_yaml_text: str | None = None
    if isinstance(path, dict):
        settings = dict(path)
    else:
        if path is None:
            path = resolve_config_path()

        good_backup_path = f"{path}.good"
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw_yaml_text = f.read()
                raw_loaded = yaml.safe_load(raw_yaml_text)
                settings = dict(raw_loaded) if isinstance(raw_loaded, dict) else {}
        except Exception as read_err:
            logger.error(f"Failed to parse settings at {path}: {read_err}")
            try:
                import shutil
                import time

                corrupt_path = f"{path}.corrupt.{int(time.time())}"
                if os.path.exists(path):
                    shutil.copy2(path, corrupt_path)
                    logger.warning(f"Corrupt configuration archived to {corrupt_path}")
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            if os.path.exists(good_backup_path):
                logger.warning(f"Recovering from last-known-good disk backup: {good_backup_path}")
                with open(good_backup_path, encoding="utf-8") as gf:
                    raw_loaded = yaml.safe_load(gf)
                    settings = dict(raw_loaded) if isinstance(raw_loaded, dict) else {}
            else:
                raise read_err

    if isinstance(path, str):
        config_dir = os.path.dirname(os.path.abspath(path))
        # Modular split file support (I8)
        split_modules = {
            "risk": "risk.yaml",
            "llm": "llm.yaml",
            "scheduler": "scheduler.yaml",
            "strategies": "strategies.yaml",
        }
        for section, filename in split_modules.items():
            split_path = os.path.join(config_dir, filename)
            if os.path.exists(split_path):
                try:
                    with open(split_path, encoding="utf-8") as sf:
                        raw_split = yaml.safe_load(sf)
                        split_data: dict[str, Any] = dict(raw_split) if isinstance(raw_split, dict) else {}
                    if section == "risk":
                        trading_val = settings.get("trading")
                        if isinstance(trading_val, dict):
                            raw_tr_risk = trading_val.get("risk")
                            existing_tr_risk: dict[str, Any] = raw_tr_risk if isinstance(raw_tr_risk, dict) else {}
                            trading_val["risk"] = _deep_merge(existing_tr_risk, split_data)
                            root_risk_existing = settings.get("risk")
                            if isinstance(root_risk_existing, dict):
                                settings["risk"] = _deep_merge(root_risk_existing, split_data)
                        else:
                            risk_val = settings.get("risk")
                            settings["risk"] = _deep_merge(risk_val if isinstance(risk_val, dict) else {}, split_data)
                    else:
                        sec_val = settings.get(section)
                        settings[section] = _deep_merge(sec_val if isinstance(sec_val, dict) else {}, split_data)
                    logger.info(f"Merged modular config from {split_path} into '{section}'")
                except Exception as e:
                    logger.warning(f"Failed to merge split config {split_path}: {e}")

        # Per-plugin configuration directory scanning (Phase 4)
        plugins_config_dir = os.path.join(config_dir, "plugins")
        if os.path.isdir(plugins_config_dir):
            if "plugins" not in settings or not isinstance(settings["plugins"], dict):
                settings["plugins"] = {}
            for fname in os.listdir(plugins_config_dir):
                fpath = os.path.join(plugins_config_dir, fname)
                if fname.endswith((".yaml", ".yml")) and os.path.isfile(fpath):
                    plugin_id = os.path.splitext(fname)[0]
                    try:
                        with open(fpath, encoding="utf-8") as pf:
                            p_data = yaml.safe_load(pf) or {}
                        if isinstance(p_data, dict):
                            settings["plugins"][plugin_id] = _deep_merge(settings["plugins"].get(plugin_id, {}), p_data)
                            logger.info(f"Loaded per-plugin config from {fpath} for '{plugin_id}'")
                    except Exception as pe:
                        logger.warning(f"Failed to load plugin config {fpath}: {pe}")

        logger.info(f"Settings loaded from {path}")

    settings = _resolve_env_vars(settings)

    trading_cfg = settings.get("trading")
    has_trading_pt = isinstance(trading_cfg, dict) and "paper_trading" in trading_cfg
    has_root_pt = "paper_trading" in settings
    if has_trading_pt or has_root_pt:
        normalized_pt = get_paper_trading_config(settings)
        settings["paper_trading"] = normalized_pt
        if isinstance(trading_cfg, dict):
            trading_cfg["paper_trading"] = normalized_pt
    else:
        # Enforce fail-closed paper trading invariant (AGENTS.md §1 & ADR-002)
        normalized_pt = {"enabled": True}
        settings["paper_trading"] = normalized_pt
        if isinstance(trading_cfg, dict):
            trading_cfg["paper_trading"] = normalized_pt

    has_trading_tfm = isinstance(trading_cfg, dict) and isinstance(trading_cfg.get("timesfm"), dict)
    has_root_tfm = isinstance(settings.get("timesfm"), dict)
    if has_trading_tfm or has_root_tfm:
        normalized_tfm = get_timesfm_config(settings)
        settings["timesfm"] = normalized_tfm
        if isinstance(trading_cfg, dict):
            trading_cfg["timesfm"] = normalized_tfm

    # Sinkronisasi schedule cycle interval: trading.schedule.analysis_cycle_hours <-> scheduler.cycle_interval_hours
    sched_root = settings.get("scheduler")
    trading_sched = trading_cfg.get("schedule", {}) if isinstance(trading_cfg, dict) else {}

    cycle_hours = None
    if isinstance(trading_sched, dict) and "analysis_cycle_hours" in trading_sched:
        cycle_hours = trading_sched["analysis_cycle_hours"]
    elif isinstance(sched_root, dict) and "cycle_interval_hours" in sched_root:
        cycle_hours = sched_root["cycle_interval_hours"]

    if cycle_hours is not None:
        if isinstance(trading_sched, dict):
            trading_sched["analysis_cycle_hours"] = cycle_hours
        if isinstance(sched_root, dict):
            sched_root["cycle_interval_hours"] = cycle_hours
        else:
            settings["scheduler"] = {"cycle_interval_hours": cycle_hours}

    # Sinkronisasi news_check_minutes: trading.schedule.news_check_minutes <-> scheduler.news_check_minutes
    news_mins = None
    if isinstance(trading_sched, dict) and "news_check_minutes" in trading_sched:
        news_mins = trading_sched["news_check_minutes"]
    elif isinstance(sched_root, dict) and "news_check_minutes" in sched_root:
        news_mins = sched_root["news_check_minutes"]

    if news_mins is not None:
        if isinstance(trading_sched, dict):
            trading_sched["news_check_minutes"] = news_mins
        if isinstance(sched_root, dict):
            sched_root["news_check_minutes"] = news_mins
        elif "scheduler" not in settings or not isinstance(settings.get("scheduler"), dict):
            settings["scheduler"] = {"news_check_minutes": news_mins}

    # Sinkronisasi trigger_check_minutes: trading.schedule.trigger_check_minutes <-> scheduler.trigger_check_minutes
    trigger_mins = None
    if isinstance(trading_sched, dict) and "trigger_check_minutes" in trading_sched:
        trigger_mins = trading_sched["trigger_check_minutes"]
    elif isinstance(sched_root, dict) and "trigger_check_minutes" in sched_root:
        trigger_mins = sched_root["trigger_check_minutes"]

    if trigger_mins is not None:
        if isinstance(trading_sched, dict):
            trading_sched["trigger_check_minutes"] = trigger_mins
        if isinstance(sched_root, dict):
            sched_root["trigger_check_minutes"] = trigger_mins
        elif isinstance(settings.get("scheduler"), dict):
            settings["scheduler"]["trigger_check_minutes"] = trigger_mins

    # Sinkronisasi cron_expression: trading.schedule.cron_expression <-> scheduler.cron_expression
    cron_expr = None
    if isinstance(trading_sched, dict) and "cron_expression" in trading_sched:
        cron_expr = trading_sched["cron_expression"]
    elif isinstance(sched_root, dict) and "cron_expression" in sched_root:
        cron_expr = sched_root["cron_expression"]

    if cron_expr is not None:
        if isinstance(trading_sched, dict):
            trading_sched["cron_expression"] = cron_expr
        if isinstance(sched_root, dict):
            sched_root["cron_expression"] = cron_expr
        elif isinstance(settings.get("scheduler"), dict):
            settings["scheduler"]["cron_expression"] = cron_expr

    # Sinkronisasi trading.symbols <-> trading.asset_universe
    if isinstance(trading_cfg, dict):
        syms = trading_cfg.get("symbols")
        universe = trading_cfg.get("asset_universe")
        if syms and not universe:
            trading_cfg["asset_universe"] = list(syms)
        elif universe and not syms:
            trading_cfg["symbols"] = list(universe)

        # Hydrate quant_universe from quant_universe_file when not explicitly overridden
        quf = trading_cfg.get("quant_universe_file")
        if quf and not trading_cfg.get("quant_universe"):
            try:
                q_path = Path(str(quf))
                if not q_path.is_absolute():
                    q_path = get_repo_root() / q_path
                if q_path.is_file():
                    raw_u = json.loads(q_path.read_text(encoding="utf-8"))
                    entries = raw_u.get("symbols", raw_u) if isinstance(raw_u, dict) else raw_u
                    if isinstance(entries, list):
                        trading_cfg["quant_universe"] = [
                            str(item["symbol"] if isinstance(item, dict) else item).strip()
                            for item in entries
                            if (item.get("symbol") if isinstance(item, dict) else item)
                        ]
            except Exception as q_err:
                logger.warning(f"Failed loading quant_universe_file '{quf}': {q_err}")

    # Apply schema versioning and migrations before strict alias sync & validation
    settings, _ = migrate_config(settings)

    # Re-mirror root `paper_trading` -> `trading.paper_trading` in memory after v4 consolidation
    trading_cfg = settings.get("trading")
    if isinstance(trading_cfg, dict) and isinstance(settings.get("paper_trading"), dict):
        trading_cfg["paper_trading"] = settings["paper_trading"]

    # Symmetric normalization of risk section (`risk` <-> `trading.risk`) & drawdown aliases
    root_risk = settings.get("risk")
    trading_risk = trading_cfg.get("risk") if isinstance(trading_cfg, dict) else None
    if isinstance(root_risk, dict) and isinstance(trading_cfg, dict):
        merged_risk = _deep_merge(root_risk, trading_risk if isinstance(trading_risk, dict) else {})
        settings["risk"] = merged_risk
        trading_cfg["risk"] = merged_risk
        risk_cfg: dict[str, Any] | None = merged_risk
    elif isinstance(trading_risk, dict):
        risk_cfg = trading_risk
    elif isinstance(root_risk, dict):
        risk_cfg = root_risk
    else:
        risk_cfg = None

    if isinstance(risk_cfg, dict):
        dd_pct = risk_cfg.get("max_daily_drawdown_percent")
        dd_limit = risk_cfg.get("daily_drawdown_limit")
        if dd_pct is not None and dd_limit is None:
            risk_cfg["daily_drawdown_limit"] = float(dd_pct)
        elif dd_limit is not None and dd_pct is None:
            risk_cfg["max_daily_drawdown_percent"] = float(dd_limit)

    llm_section = settings.get("llm")
    if isinstance(llm_section, dict):
        task_roles_section = llm_section.get("task_roles")
        if (
            isinstance(task_roles_section, dict)
            and ("trade_reflection" in task_roles_section or "stage1_fundamental" in task_roles_section)
            and "macro_chronicle_curator" not in task_roles_section
        ):
            catalog = llm_section.get("model_catalog")
            catalog_dict = catalog if isinstance(catalog, dict) else {}
            fb1 = "glm-5.3-flash" if (not catalog_dict or "glm-5.3-flash" in catalog_dict) else "gemini-3.1-flash-lite"
            role_default: dict[str, Any] = {
                "primary": "gemini-3.5-flash-lite",
                "per_model_timeout_seconds": 600.0,
                "thinking": {
                    "primary": "high",
                    "fallback_1": "high",
                    "anthropic": "high",
                    "gemini": "high",
                    "openai": "high",
                },
                "max_tokens": 8192,
                "max_tool_turns": None,
                "max_cost_per_call": 0.03,
                "temperature": 0.1,
                "fallback_1": fb1,
            }
            if not catalog_dict or "openrouter/free" in catalog_dict:
                role_default["fallback_2"] = "openrouter/free"
            task_roles_section["macro_chronicle_curator"] = role_default

        # Backfill newly promoted / G9 canonical roles on legacy full task_roles configs
        if isinstance(task_roles_section, dict) and (
            "trade_reflection" in task_roles_section or "stage1_fundamental" in task_roles_section
        ):
            from monika.core.config.profile_applicator import ProfileApplicator

            profile_key = str(llm_section.get("active_profile") or "low_latency_smart")
            generated_roles = ProfileApplicator.build_task_roles_config(profile_key)
            for canonical_role, generated_cfg in generated_roles.items():
                if canonical_role not in task_roles_section:
                    task_roles_section[canonical_role] = generated_cfg

    if validate or return_model:
        model = validate_config(settings)
        if return_model:
            return model

    # Cache last-known-good configuration in memory
    _LKG_SETTINGS_CACHE.clear()
    _LKG_SETTINGS_CACHE.update(settings)

    return settings


def reset_lkg_settings_cache() -> None:
    """Reset last-known-good settings cache (for testing isolation)."""
    _LKG_SETTINGS_CACHE.clear()


def load_settings_with_lkg(
    path: Union[str, dict[str, Any], None] = None,
    validate: bool = False,
    return_model: bool = False,
) -> Union[dict[str, Any], TradingAgentConfig]:
    """
    Resilient settings loader: attempts normal load_settings, but falls back to
    _LKG_SETTINGS_CACHE if reading or parsing encounters runtime file errors.
    """
    try:
        return load_settings(path, validate=validate, return_model=return_model)
    except Exception as exc:
        if _LKG_SETTINGS_CACHE:
            logger.warning(f"Failed to load settings ({exc}); falling back to Last-Known-Good configuration.")
            if validate or return_model:
                model = validate_config(_LKG_SETTINGS_CACHE)
                return model if return_model else dict(_LKG_SETTINGS_CACHE)
            return dict(_LKG_SETTINGS_CACHE)
        raise


def load_all_config(settings_path: str | None = None, validate: bool = True) -> dict[str, Any]:
    """Memuat pengaturan utama dari file YAML (settings.yaml)."""
    settings = load_settings(settings_path, validate=validate)

    # Validasi struktur LLM baru
    if isinstance(settings, dict) and "llm" not in settings:
        logger.warning("Bagian 'llm' tidak ditemukan di settings.yaml. Default kosong.")
        settings["llm"] = {"providers": {}, "model_catalog": {}, "task_roles": {}}

    return dict(settings) if isinstance(settings, dict) else settings.model_dump()


# Backward-compatible alias
get_settings = load_settings


def get_installation_tier(settings_or_path: Union[dict[str, Any], str, None] = None) -> str:
    """
    Return the configured installation tier ('trial', 'full', or 'unconfigured').
    Adheres strictly to standard configuration cascade hierarchy:
    Explicit Dictionary/File Parameter > OS Environment Variable > Persistent Marker File > Global Settings File > Safe Fallback ('trial').
    """
    if isinstance(settings_or_path, dict):
        val = settings_or_path.get("installation_tier")
        if val is not None and str(val).strip().lower() in ("trial", "full", "unconfigured"):
            return str(val).strip().lower()
    elif isinstance(settings_or_path, str):
        try:
            cfg = load_settings(settings_or_path)
            val = cfg.get("installation_tier")
            if val is not None and str(val).strip().lower() in ("trial", "full", "unconfigured"):
                return str(val).strip().lower()
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    env_tier = os.getenv("MONIKA_TIER")
    if env_tier and env_tier.strip().lower() in ("trial", "full", "unconfigured"):
        return env_tier.strip().lower()

    from pathlib import Path

    _cur = Path(__file__).resolve().parent
    candidates = [
        Path.cwd() / ".monika_tier",
        Path.cwd().parent / ".monika_tier",
        _cur.parent / ".monika_tier",
        _cur.parent.parent / ".monika_tier",
        _cur / ".monika_tier",
    ]
    for cand in candidates:
        if cand.exists():
            try:
                t = cand.read_text(encoding="utf-8").strip().lower()
                if t in ("trial", "full", "unconfigured"):
                    return t
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

    try:
        cfg = load_settings()
        val = cfg.get("installation_tier")
        if val is not None and str(val).strip().lower() in ("trial", "full", "unconfigured"):
            return str(val).strip().lower()
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    return "trial"


VALID_EXECUTION_ADAPTERS: frozenset[str] = frozenset(
    {"live", "mt5", "mt5_live", "remote_gateway", "ibkr", "interactive_brokers", "mock", "simulated", "paper"}
)


def is_placeholder_secret(value: str | None) -> bool:
    """Return True when a credential value is empty or an unedited template placeholder."""
    clean = (value or "").strip()
    if not clean:
        return True
    low = clean.lower()
    if low in {"dummy", "dummy_key", "placeholder", "none", "null"}:
        return True
    if low.startswith(
        ("your_", "change_me", "replace_me", "sk-admin-change-me", "sk-ops-change-me", "sk-view-change-me")
    ):
        return True
    return clean == "1234567890:ABCdefGHIjklMNOpqrsTUVwxyz"


def resolve_execution_adapter_type(settings: Mapping[str, Any] | None, *, default: str = "live") -> str:
    """Resolve broker execution adapter type with fail-closed env allowlist validation."""
    env_adapter = os.getenv("EXECUTION_ADAPTER", "").strip().lower()
    if env_adapter:
        if env_adapter not in VALID_EXECUTION_ADAPTERS:
            raise ValueError(
                f"Invalid EXECUTION_ADAPTER={env_adapter!r}. Allowed values: {sorted(VALID_EXECUTION_ADAPTERS)}."
            )
        return env_adapter
    exec_cfg = settings.get("execution", {}) if isinstance(settings, Mapping) else {}
    if not isinstance(exec_cfg, Mapping):
        return default
    return str(exec_cfg.get("adapter_type", default) or default).strip().lower()
