# ==============================================================================
# Package: monika.application.services
# File: config_management_service.py
# Description: Atomic Settings Management, Backup Rotation & Paper Graduation Gate
# ==============================================================================

from __future__ import annotations

import asyncio
import copy
import logging
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

from monika.core.container import resolve_port
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.file_lock import config_file_lock
from monika.core.config.key_validator import canonicalize_config_key, detect_coupled_risk_constraints
from monika.core.config.settings import (
    _deep_merge,
    get_paper_graduation_thresholds,
    validate_config,
)
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort
from monika.domain.risk.evaluators.dual_track import (
    TRACK_QUANT,
    count_verified_pnl_rows,
    evaluate_sleeve_readiness,
    graduation_tracks,
)

logger = logging.getLogger("Monika.Application.ConfigManagementService")

MAX_BACKUP_FILES = 10

_REPLACE_MAP_PATHS: tuple[tuple[str, ...], ...] = (
    ("execution", "max_spread_multiplier"),
    ("trading", "risk", "max_spread_points"),
    ("trading", "risk", "min_sl_atr_multiplier_by_symbol"),
    ("trading", "risk", "group_position_limits"),
    ("trading", "risk", "strategy_min_rr_overrides"),
    ("trading", "risk", "max_score_discrepancy_by_symbol"),
    ("trading", "risk", "flash_crash", "symbol_rules"),
    ("paper_trading", "spread_multipliers"),
    ("trading", "paper_trading", "spread_multipliers"),
    ("ssvp", "max_score_discrepancy_by_symbol"),
    ("ssvp", "magnitude_staleness_thresholds"),
    ("scraping", "sources"),
    ("backtest", "friction_profiles"),
    ("benchmark", "router_matrix"),
    ("harness", "domain_budgets"),
    ("data_quality", "max_ohlcv_age_hours"),
    ("data_quality", "max_macro_age_days"),
    ("pattern_similarity", "window_sizes"),
    ("pattern_similarity", "lookback_years"),
)


def _get_nested_dict_at(root: Dict[str, Any], path: tuple[str, ...]) -> Optional[Dict[str, Any]]:
    curr: Any = root
    for segment in path:
        if not isinstance(curr, dict) or segment not in curr:
            return None
        curr = curr[segment]
    return curr if isinstance(curr, dict) else None


def _apply_replace_map_paths(
    merged: Dict[str, Any],
    incoming: Dict[str, Any],
) -> None:
    """Replace leaf dictionary maps atomically so key deletions persist instead of being resurrected by _deep_merge."""
    for path in _REPLACE_MAP_PATHS:
        incoming_map = _get_nested_dict_at(incoming, path)
        if incoming_map is None:
            continue
        parent = _get_nested_dict_at(merged, path[:-1])
        if parent is not None:
            parent[path[-1]] = copy.deepcopy(incoming_map)
        if path[:2] == ("trading", "risk") and isinstance(merged.get("risk"), dict):
            legacy_parent = _get_nested_dict_at(merged["risk"], path[2:-1])
            if legacy_parent is not None:
                legacy_parent.pop(path[-1], None)


class PaperGraduationGateError(PermissionError):
    """Raised when transitioning from PAPER to LIVE without satisfying FR-5.3 or audited override."""

    def __init__(self, message: str, *, closed_trades: int, win_rate_pct: float) -> None:
        super().__init__(message)
        self.closed_trades = closed_trades
        self.win_rate_pct = win_rate_pct


@dataclass(frozen=True)
class PaperGraduationStatus:
    passed: bool
    closed_trades: int
    required_trades: int
    win_rate_pct: float
    required_win_rate_pct: float
    reason: str


def is_paper_mode_enabled(settings: Optional[Dict[str, Any]]) -> bool:
    """Resolve canonical paper_trading.enabled state (fail-closed -> True)."""
    from monika.core.config.trading_mode import resolve_trading_mode

    return resolve_trading_mode(settings).is_paper


def _extract_requested_paper_enabled(settings_dict: Dict[str, Any]) -> Optional[bool]:
    """Detect explicit paper_trading.enabled intent from an incoming settings payload."""
    found_values: list[bool] = []
    top_pt = settings_dict.get("paper_trading")
    if isinstance(top_pt, bool):
        found_values.append(top_pt)
    elif isinstance(top_pt, dict) and "enabled" in top_pt and top_pt["enabled"] is not None:
        found_values.append(bool(top_pt["enabled"]))

    trading_sec = settings_dict.get("trading")
    if isinstance(trading_sec, dict) and "paper_trading" in trading_sec:
        nested_pt = trading_sec.get("paper_trading")
        if isinstance(nested_pt, bool):
            found_values.append(nested_pt)
        elif isinstance(nested_pt, dict) and "enabled" in nested_pt and nested_pt["enabled"] is not None:
            found_values.append(bool(nested_pt["enabled"]))

    if not found_values:
        return None
    if False in found_values:
        return False
    return True


def _sync_canonical_paper_flag(settings_dict: Dict[str, Any], enabled: bool) -> Dict[str, Any]:
    """Synchronize both top-level and trading.paper_trading.enabled atomically."""
    out = copy.deepcopy(settings_dict)
    top_pt = out.get("paper_trading")
    if isinstance(top_pt, dict):
        top_pt["enabled"] = enabled
    else:
        out["paper_trading"] = {"enabled": enabled}

    trading_sec = out.setdefault("trading", {})
    if isinstance(trading_sec, dict):
        nested_pt = trading_sec.get("paper_trading")
        if isinstance(nested_pt, dict):
            nested_pt["enabled"] = enabled
        else:
            trading_sec["paper_trading"] = {"enabled": enabled}
    return out


def _unmask_against_existing(incoming: Any, baseline: Any) -> Any:
    """Restore masked '********' placeholders from baseline, rejecting orphaned placeholders."""
    if isinstance(incoming, dict) and isinstance(baseline, dict):
        return {k: _unmask_against_existing(v, baseline.get(k)) for k, v in incoming.items()}
    if isinstance(incoming, list) and isinstance(baseline, list):
        return [
            _unmask_against_existing(item, baseline[i] if i < len(baseline) else None)
            for i, item in enumerate(incoming)
        ]
    if incoming == "********":
        if baseline is not None:
            return baseline
        raise ValueError("Cannot persist masked placeholder '********' without an existing baseline secret value.")
    return incoming


def _rotate_backups_sync(settings_path: Path, max_backups: int = MAX_BACKUP_FILES) -> tuple[str, str]:
    """Create both latest `.bak` and timestamped `.YYYYMMDD_HHMMSS.bak`, pruning oldest beyond cap."""
    ts_suffix = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    timestamped_bak = settings_path.parent / f"{settings_path.name}.{ts_suffix}.bak"
    bak_path = settings_path.parent / f"{settings_path.name}.bak"
    if settings_path.exists():
        shutil.copy2(settings_path, timestamped_bak)
        shutil.copy2(settings_path, bak_path)

    pattern = f"{settings_path.name}.*.bak"
    backups = sorted(
        (p for p in settings_path.parent.glob(pattern) if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in backups[max_backups:]:
        try:
            stale.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Failed deleting stale settings backup %s: %s", stale, exc)
    return str(bak_path), str(timestamped_bak)


def _read_yaml_sync(settings_path: Path) -> Dict[str, Any]:
    if not settings_path.exists():
        return {}
    from monika.core.config.settings import load_yaml_dict_fast

    return load_yaml_dict_fast(str(settings_path))


def _write_settings_sync(settings_path: Path, merged_settings: Dict[str, Any]) -> None:
    from monika.core.config.settings import save_lkg_good_backup

    AtomicConfigWriter.write(settings_path, merged_settings, create_backup=False)
    save_lkg_good_backup(str(settings_path))


class ConfigManagementService:
    """Application facade governing settings.yaml mutations, Paper Graduation Gate, and hot reload."""

    @staticmethod
    def reload_runtime_components(
        merged_settings: Dict[str, Any],
        *,
        risk_parameter_reloader: Any = None,
        risk_gate: Any = None,
        runtime_settings: Any = None,
        edge_strategy_runner: Any = None,
    ) -> bool:
        """Sync RiskGate, reloader, ConfigManager, StrategyRegistry, and CostTracker."""
        reloaded = False
        if risk_parameter_reloader and hasattr(risk_parameter_reloader, "check_and_reload"):
            try:
                reloaded = bool(risk_parameter_reloader.check_and_reload())
            except Exception as exc:
                logger.warning("[ConfigMgmt] Reloader trigger failed: %s", exc)

        if risk_gate and hasattr(risk_gate, "update_parameters"):
            try:
                risk_gate.update_parameters(merged_settings)
                reloaded = True
            except Exception as exc:
                logger.warning("[ConfigMgmt] Risk gate parameter update failed: %s", exc)

        if runtime_settings is not None and isinstance(runtime_settings, dict):
            if runtime_settings is not merged_settings:
                runtime_settings.clear()
                runtime_settings.update(merged_settings)
            reloaded = True

        if edge_strategy_runner is not None:
            runner_settings = getattr(edge_strategy_runner, "settings", None)
            if isinstance(runner_settings, dict) and runner_settings is not merged_settings:
                runner_settings.clear()
                runner_settings.update(merged_settings)
            else:
                edge_strategy_runner.settings = merged_settings
            reloaded = True

        try:
            from monika.core.config.config_manager import ConfigManager

            ConfigManager.get_instance().check_for_updates()
            reloaded = True
        except Exception as exc:
            logger.debug("[ConfigMgmt] ConfigManager check_for_updates skipped: %s", exc)

        try:
            from monika.application.analysis.strategies.registry import StrategyRegistry

            StrategyRegistry.invalidate_tier_cache()
        except Exception as exc:
            logger.debug("Strategy tier cache invalidation skipped after config save: %s", exc)

        try:
            resolve_port("service_operator_store", ServiceOperatorStorePort).invalidate_cost_tracker_cache()
        except Exception as exc:
            logger.debug("Cost tracker cache invalidation skipped after config save: %s", exc)

        return reloaded

    @staticmethod
    async def check_paper_graduation(
        session: Any,
        settings: Optional[Dict[str, Any]] = None,
        *,
        track: Optional[str] = None,
        strategy_ids: Optional[Sequence[str]] = None,
    ) -> PaperGraduationStatus:
        """Evaluate FR-5.3 Paper Graduation Gate using canonical get_paper_graduation_thresholds SSOT."""
        thresholds = get_paper_graduation_thresholds(settings)
        req_trades = thresholds.min_trades
        req_wr = thresholds.min_win_rate_pct

        tracks = graduation_tracks(settings) if (track is None and strategy_ids is None) else ()
        if tracks:
            statuses = [
                await ConfigManagementService.check_paper_graduation(session, settings, track=t) for t in tracks
            ]
            failed = [f"{t}: {s.reason}" for t, s in zip(tracks, statuses) if not s.passed]
            total_closed = sum(s.closed_trades for s in statuses)
            min_wr = min((s.win_rate_pct for s in statuses), default=0.0)
            if failed:
                return PaperGraduationStatus(
                    passed=False,
                    closed_trades=total_closed,
                    required_trades=req_trades,
                    win_rate_pct=min_wr,
                    required_win_rate_pct=req_wr,
                    reason=" | ".join(failed),
                )
            if req_trades > 0:
                from monika.core.config.strategy_profiles import get_profile_graduation_strategy_ids

                for sid in get_profile_graduation_strategy_ids(settings):
                    sl_status = await ConfigManagementService.check_paper_graduation(
                        session, settings, track=TRACK_QUANT, strategy_ids=(sid,)
                    )
                    sl_ok, sl_reason = evaluate_sleeve_readiness(sl_status.closed_trades, req_trades, sid)
                    if not sl_ok:
                        return PaperGraduationStatus(
                            passed=False,
                            closed_trades=sl_status.closed_trades,
                            required_trades=req_trades,
                            win_rate_pct=sl_status.win_rate_pct,
                            required_win_rate_pct=req_wr,
                            reason=f"FR-5.3 Paper Graduation Gate blocked LIVE mode: {sl_reason}",
                        )
            return PaperGraduationStatus(
                passed=True,
                closed_trades=total_closed,
                required_trades=req_trades,
                win_rate_pct=min_wr,
                required_win_rate_pct=req_wr,
                reason=f"Per-track paper graduation passed ({', '.join(tracks)}).",
            )

        store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        if track is not None or strategy_ids is not None:
            pnl_rows = await store.list_closed_paper_trade_pnl(tx=session, track=track, strategy_ids=strategy_ids)
        else:
            pnl_rows = await store.list_closed_paper_trade_pnl(tx=session)
        total_closed, win_count = count_verified_pnl_rows(pnl_rows)
        win_rate_pct = round((win_count / total_closed) * 100.0, 2) if total_closed > 0 else 0.0

        scope_label = f" [{track}]" if track else ""
        passed = total_closed >= req_trades and (req_trades == 0 or win_rate_pct >= req_wr)
        if passed:
            reason = f"Paper graduation{scope_label} passed: {total_closed}/{req_trades} trades, WR={win_rate_pct:.1f}% >= {req_wr:.1f}%."
        else:
            reason = (
                f"FR-5.3 Paper Graduation Gate{scope_label} blocked LIVE mode: {total_closed}/{req_trades} closed paper trades, "
                f"Win Rate {win_rate_pct:.1f}% (requires >= {req_trades} trades and >= {req_wr:.1f}% WR)."
            )
        return PaperGraduationStatus(
            passed=passed,
            closed_trades=total_closed,
            required_trades=req_trades,
            win_rate_pct=win_rate_pct,
            required_win_rate_pct=req_wr,
            reason=reason,
        )

    @classmethod
    async def update_settings(
        cls,
        *,
        settings_path: str | Path,
        incoming_settings: Dict[str, Any],
        reason: str = "Config updated",
        actor: str = "admin",
        force_graduation_override: bool = False,
        override_reason: Optional[str] = None,
        session_factory: Optional[Callable[[], Any]] = None,
        reload_deps: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Validate, enforce Paper Graduation Gate on LIVE transition, rotate backups, write atomically, and reload."""
        path_obj = Path(settings_path)
        store = resolve_port("service_operator_store", ServiceOperatorStorePort)

        async with config_file_lock(path_obj.parent):
            existing_settings = await asyncio.to_thread(_read_yaml_sync, path_obj)
            clean_payload = (
                _unmask_against_existing(incoming_settings, existing_settings)
                if existing_settings
                else copy.deepcopy(incoming_settings)
            )
            if isinstance(clean_payload.get("risk"), dict):
                trading_sec = clean_payload.setdefault("trading", {})
                if isinstance(trading_sec, dict):
                    merged_risk_in = dict(clean_payload.pop("risk"))
                    canonical_risk_in: Dict[str, Any] = {}
                    for rk, rv in merged_risk_in.items():
                        ck = canonicalize_config_key(f"risk.{rk}")
                        canonical_leaf = ck.split(".")[-1] if ck.startswith("trading.risk.") else rk
                        canonical_risk_in[canonical_leaf] = rv
                    existing_tr_risk = trading_sec.get("risk")
                    if isinstance(existing_tr_risk, dict):
                        canonical_risk_in = _deep_merge(canonical_risk_in, existing_tr_risk)
                    trading_sec["risk"] = canonical_risk_in
            merged_settings = _deep_merge(existing_settings, clean_payload) if existing_settings else clean_payload
            _apply_replace_map_paths(merged_settings, clean_payload)

            coupled_warnings: list[str] = []
            payload_tr = clean_payload.get("trading")
            payload_tr_risk = payload_tr.get("risk") if isinstance(payload_tr, dict) else None
            if isinstance(payload_tr_risk, dict):
                probe_leaf = (
                    "risk_percent_per_trade"
                    if "risk_percent_per_trade" in payload_tr_risk
                    else next(iter(payload_tr_risk.keys()), "risk_percent_per_trade")
                )
                coupling = detect_coupled_risk_constraints(
                    merged_settings,
                    f"trading.risk.{probe_leaf}",
                    payload_tr_risk.get(probe_leaf),
                )
                hard_conflicts = coupling.get("hard_conflicts") or []
                if hard_conflicts:
                    raise ValueError("; ".join(str(item) for item in hard_conflicts))
                coupled_warnings = list(coupling.get("warnings") or [])

            # Enforce canonical paper_trading sync + Paper Graduation Gate (FR-5.3)
            requested_paper = _extract_requested_paper_enabled(clean_payload)
            if requested_paper is not None:
                merged_settings = _sync_canonical_paper_flag(merged_settings, requested_paper)

            was_paper = is_paper_mode_enabled(existing_settings) if existing_settings else True
            will_be_paper = is_paper_mode_enabled(merged_settings)

            override_audit_note: Optional[str] = None
            if not will_be_paper and was_paper:
                # Anti-bypass: evaluate against currently persisted existing_settings,
                # so incoming payload cannot lower min_paper_trades_before_live in the same request.
                async with store.open_tx(tx_opener=session_factory) as session:
                    grad_status = await cls.check_paper_graduation(session, existing_settings or None)
                if not grad_status.passed:
                    clean_override_reason = (override_reason or "").strip()
                    if not force_graduation_override or len(clean_override_reason) < 5:
                        raise PaperGraduationGateError(
                            grad_status.reason
                            + " Pass force_graduation_override=True with an explicit audit reason to override.",
                            closed_trades=grad_status.closed_trades,
                            win_rate_pct=grad_status.win_rate_pct,
                        )
                    override_audit_note = (
                        f"PAPER GRADUATION OVERRIDE by {actor}: reason='{clean_override_reason}' "
                        f"(trades={grad_status.closed_trades}/{grad_status.required_trades}, "
                        f"wr={grad_status.win_rate_pct:.1f}%/{grad_status.required_win_rate_pct:.1f}%)"
                    )
                    logger.critical("[ConfigMgmt] %s", override_audit_note)

            validate_config(merged_settings)

            bak_path, timestamped_bak = await asyncio.to_thread(_rotate_backups_sync, path_obj, MAX_BACKUP_FILES)
            await asyncio.to_thread(_write_settings_sync, path_obj, merged_settings)

            deps = reload_deps or {}
            reloaded = cls.reload_runtime_components(
                merged_settings,
                risk_parameter_reloader=deps.get("risk_parameter_reloader"),
                risk_gate=deps.get("risk_gate"),
                runtime_settings=deps.get("settings"),
            )

            try:
                await store.record_config_update_audit(
                    actor=actor,
                    reason=reason,
                    override_audit_note=override_audit_note,
                    tx_opener=session_factory,
                )
            except Exception as log_err:
                logger.warning("[ConfigMgmt] Failed writing ActivityLog for config update: %s", log_err)

            return {
                "status": "success",
                "message": "Configuration validated, persisted to settings.yaml, and reloaded.",
                "backup_path": bak_path,
                "timestamped_backup": timestamped_bak,
                "reloaded": reloaded,
                "paper_trading_enabled": will_be_paper,
                "merged_settings": merged_settings,
                "warnings": coupled_warnings,
            }

    @classmethod
    async def set_trading_mode(
        cls,
        *,
        settings_path: str | Path,
        mode: str,
        actor: str = "operator",
        force_graduation_override: bool = False,
        override_reason: Optional[str] = None,
        session_factory: Optional[Callable[[], Any]] = None,
        reload_deps: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Switch trading execution mode ('paper' or 'live') through the graduation gate."""
        norm = (mode or "").strip().lower()
        if norm not in ("paper", "live"):
            raise ValueError(f"Invalid trading mode '{mode}': expected 'paper' or 'live'.")
        target_paper = norm == "paper"
        return await cls.update_settings(
            settings_path=settings_path,
            incoming_settings={
                "paper_trading": {"enabled": target_paper},
                "trading": {"paper_trading": {"enabled": target_paper}},
            },
            reason=f"Trading mode switched to {norm.upper()}",
            actor=actor,
            force_graduation_override=force_graduation_override,
            override_reason=override_reason,
            session_factory=session_factory,
            reload_deps=reload_deps,
        )


__all__ = [
    "ConfigManagementService",
    "MAX_BACKUP_FILES",
    "PaperGraduationGateError",
    "PaperGraduationStatus",
    "is_paper_mode_enabled",
]
