# ==============================================================================
# Package: monika.application.services
# File: risk_control_service.py
# Description: Centralized Emergency Kill, Resume, Pause, and Risk Override Service
# ==============================================================================

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from monika.core import paths as core_paths
from monika.core.config.schemas import RiskConfig, TradingAgentConfig
from monika.core.security.estop import arm_estop, disarm_estop, is_estop_active

logger = logging.getLogger("Monika.Application.RiskControlService")


class RiskOverrideBounds(BaseModel):
    """Strict, finite, bounded validation schema for runtime risk overrides."""

    model_config = ConfigDict(extra="forbid")

    risk_percent_per_trade: Optional[float] = Field(default=None, ge=0.05, le=5.0)
    max_daily_drawdown_percent: Optional[float] = Field(default=None, ge=0.5, le=15.0)
    max_weekly_drawdown_percent: Optional[float] = Field(default=None, ge=1.0, le=30.0)
    max_concurrent_positions: Optional[int] = Field(default=None, ge=1, le=20)
    max_portfolio_heat_pct: Optional[float] = Field(default=None, ge=0.5, le=25.0)
    max_lot_per_symbol: Optional[float] = Field(default=None, ge=0.01, le=50.0)
    max_risk_amount_usd: Optional[float] = Field(default=None, ge=0.0, le=50000.0)
    clear_max_risk_usd_cap: bool = False
    auto_execute: Optional[bool] = None
    system_paused: Optional[bool] = None
    duration_seconds: Optional[int] = Field(default=None, ge=0, le=604800)
    expires_at: Optional[str] = None
    reason: Optional[str] = Field(default=None, max_length=500)

    @field_validator(
        "risk_percent_per_trade",
        "max_daily_drawdown_percent",
        "max_weekly_drawdown_percent",
        "max_portfolio_heat_pct",
        "max_lot_per_symbol",
        "max_risk_amount_usd",
        mode="after",
    )
    @classmethod
    def _ensure_finite(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and not math.isfinite(v):
            raise ValueError("Numeric risk override value must be finite")
        return v

    @model_validator(mode="after")
    def _check_usd_cap(self) -> "RiskOverrideBounds":
        if self.max_risk_amount_usd is not None and self.max_risk_amount_usd > 0.0 and self.max_risk_amount_usd < 10.0:
            raise ValueError("max_risk_amount_usd must be >= 10.0 or 0 to clear cap")
        return self


class TrailingOverrideBounds(BaseModel):
    """Strict, finite bounds for per-ticket trailing stop overrides."""

    model_config = ConfigDict(extra="forbid")

    trail_atr_multiple: Optional[float] = Field(default=None, ge=0.1, le=20.0)
    breakeven_atr_multiple: Optional[float] = Field(default=None, ge=0.1, le=20.0)
    trailing_pips: Optional[float] = Field(default=None, ge=1.0, le=5000.0)
    breakeven_pips: Optional[float] = Field(default=None, ge=1.0, le=5000.0)
    enabled: Optional[bool] = None
    reset_to_default: bool = False

    @field_validator(
        "trail_atr_multiple",
        "breakeven_atr_multiple",
        "trailing_pips",
        "breakeven_pips",
        mode="after",
    )
    @classmethod
    def _ensure_finite(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and not math.isfinite(v):
            raise ValueError("Numeric trailing override value must be finite")
        return v


@dataclass(frozen=True)
class EmergencyKillOutcome:
    """Structured outcome of an emergency kill invocation across ESTOP, disk, DB, and broker."""

    estop_latched: bool
    disk_flag_latched: bool
    db_persisted: bool
    db_error: Optional[str] = None
    executed: bool = False
    unbound_executor: bool = False
    timed_out: bool = False
    liquidation_result: Dict[str, Any] = field(default_factory=dict)


def latch_disk_kill_flag(reason: str = "Emergency kill switch", actor: str = "operator") -> tuple[bool, bool]:
    """Step 1 (<5ms): Arm in-memory ESTOP and atomically write+fsync ``data/kill_switch.flag``."""
    estop_ok = False
    try:
        arm_estop(reason, actor=actor)
        estop_ok = True
    except Exception as exc:
        logger.error("[RiskControl] Failed to arm ESTOP sentinel: %s", exc, exc_info=True)

    data_dir: Path = core_paths.get_data_dir()
    flag_path = data_dir / "kill_switch.flag"
    tmp_flag = data_dir / "kill_switch.flag.tmp"
    disk_ok = False
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        payload = f"ACTIVATED {datetime.now(timezone.utc).isoformat()} {reason}\n"
        with open(tmp_flag, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_flag, flag_path)
        disk_ok = True
    except Exception as disk_err:
        logger.error("[RiskControl] Failed to write kill_switch.flag: %s", disk_err, exc_info=True)
    finally:
        if tmp_flag.exists():
            try:
                tmp_flag.unlink()
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
    return estop_ok, disk_ok


class RiskControlService:
    """Application facade governing emergency kill-switch, pause/resume, and bounded risk overrides."""

    @staticmethod
    async def emergency_kill(
        reason: str = "Emergency stop requested",
        actor: str = "operator",
        *,
        session_factory: Optional[Callable[[], Any]] = None,
        execution_service: Optional[Any] = None,
        position_guardian: Optional[Any] = None,
        db_timeout_seconds: float = 3.0,
        liquidation_timeout_seconds: float = 15.0,
        timeout_factory: Optional[Callable[[float], Any]] = None,
    ) -> EmergencyKillOutcome:
        """Execute 3-step fail-closed kill switch:
        1. (<5ms) Latch ESTOP sentinel + atomic fsync ``kill_switch.flag``
        2. (<=3s) Persist kill switch state to DB (never blocks Step 3 if DB is locked)
        3. (<=15s) Liquidate open positions via ExecutionService
        """
        estop_ok, disk_ok = latch_disk_kill_flag(reason=reason, actor=actor)

        db_persisted = False
        db_error: Optional[str] = None
        if session_factory is None:
            from monika.infrastructure.database.db import AsyncSessionLocal

            session_factory = AsyncSessionLocal

        try:
            from monika.infrastructure.database.repositories import ActivityLogRepository, SystemConfigRepository

            async with asyncio.timeout(db_timeout_seconds):
                async with session_factory() as session:
                    cfg_repo = SystemConfigRepository(session)
                    act_repo = ActivityLogRepository(session)
                    await cfg_repo.set_kill_switch(True)
                    await act_repo.log_activity(
                        category="system",
                        description=f"Emergency kill switch activated ({actor}): {reason}",
                        actor=actor,
                    )
                    await session.commit()
                    db_persisted = True
        except Exception as exc:
            db_error = str(exc)
            logger.error("[RiskControl] DB kill persistence error (non-blocking): %s", exc, exc_info=True)

        target_exec: Optional[Any] = None
        if execution_service is not None and hasattr(execution_service, "kill_switch"):
            target_exec = execution_service
        elif (
            position_guardian is not None
            and hasattr(position_guardian, "execution_service")
            and position_guardian.execution_service is not None
            and hasattr(position_guardian.execution_service, "kill_switch")
        ):
            target_exec = position_guardian.execution_service

        if target_exec is None:
            return EmergencyKillOutcome(
                estop_latched=estop_ok,
                disk_flag_latched=disk_ok,
                db_persisted=db_persisted,
                db_error=db_error,
                executed=False,
                unbound_executor=True,
                timed_out=False,
            )

        timeout_ctx = timeout_factory or asyncio.timeout
        try:
            async with timeout_ctx(liquidation_timeout_seconds):
                liq_res = await target_exec.kill_switch(reason)
                return EmergencyKillOutcome(
                    estop_latched=estop_ok,
                    disk_flag_latched=disk_ok,
                    db_persisted=db_persisted,
                    db_error=db_error,
                    executed=True,
                    unbound_executor=False,
                    timed_out=False,
                    liquidation_result=liq_res if isinstance(liq_res, dict) else {},
                )
        except asyncio.TimeoutError:
            logger.error(
                "[RiskControl] Broker liquidation timed out after %.1fs (ESTOP + flag already latched)",
                liquidation_timeout_seconds,
            )
            return EmergencyKillOutcome(
                estop_latched=estop_ok,
                disk_flag_latched=disk_ok,
                db_persisted=db_persisted,
                db_error=db_error,
                executed=False,
                unbound_executor=False,
                timed_out=True,
            )

    @staticmethod
    async def resume_trading(
        session: Any,
        *,
        clear_kill_switch: bool = True,
        actor: str = "operator",
        execution_service: Optional[Any] = None,
        risk_gate: Optional[Any] = None,
        settings: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Atomically resume trading and clear kill-switch / ESTOP flags only if authorized and verified."""
        flag_path = core_paths.get_data_dir() / "kill_switch.flag"
        kill_active = flag_path.exists() or is_estop_active()
        if kill_active and not clear_kill_switch:
            return {
                "success": False,
                "blocked": True,
                "status": "blocked",
                "message": "Emergency kill_switch.flag or ESTOP sentinel is active; pass clear_kill_switch=True.",
            }

        res: Dict[str, Any] = {"success": False}
        if execution_service is not None and hasattr(execution_service, "resume_trading"):
            raw_res = await execution_service.resume_trading(session, requested_by=actor)
            res = raw_res if isinstance(raw_res, dict) else {"success": bool(raw_res)}
        elif risk_gate is not None and hasattr(risk_gate, "resume_trading"):
            raw_res = await risk_gate.resume_trading(
                session, allow_clear_emergency=clear_kill_switch, clear_disk_flag=clear_kill_switch
            )
            res = raw_res if isinstance(raw_res, dict) else {"success": raw_res is not False}
        else:
            from monika.application.bootstrap import resolve_shared_risk_gate

            gate = resolve_shared_risk_gate(settings or {})
            raw_res = await gate.resume_trading(
                session, allow_clear_emergency=clear_kill_switch, clear_disk_flag=clear_kill_switch
            )
            res = raw_res if isinstance(raw_res, dict) else {"success": raw_res is not False}

        if not res.get("success", False):
            return {
                "success": False,
                "status": "failed",
                "message": str(res.get("message") or res.get("error") or "Failed to clear resume state in RiskGate/DB"),
                "details": res,
            }

        # Ensure physical disk flag and ESTOP sentinel are atomically cleared when requested
        if clear_kill_switch:
            try:
                flag_path.unlink(missing_ok=True)
            except OSError as flag_err:
                logger.error("[RiskControl] Failed unlinking kill_switch.flag: %s", flag_err)
                return {
                    "success": False,
                    "status": "failed",
                    "message": f"Failed removing kill_switch.flag: {flag_err}",
                }
            disarm_estop()
            if flag_path.exists() or is_estop_active():
                return {
                    "success": False,
                    "status": "failed",
                    "message": "Kill switch sentinel remains active on disk after cleanup attempt.",
                }

        return {
            "success": True,
            "status": "RESUMED",
            "actor": actor,
            "message": str(res.get("message") or "Trading resumed and pause/kill flags cleared."),
        }

    @staticmethod
    async def pause_trading(
        session: Any,
        reason: str = "Trading paused",
        actor: str = "operator",
    ) -> Dict[str, Any]:
        """Pause trading in database via TradingService."""
        from monika.application.services.trading_service import TradingService

        return await TradingService.pause_trading(session, reason=reason, actor=actor)

    @staticmethod
    def validate_risk_override_fields(
        payload_dict: Dict[str, Any],
        base_settings: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Validate override fields strictly against RiskOverrideBounds and RiskConfig."""
        bounds = RiskOverrideBounds.model_validate(payload_dict)
        updated: Dict[str, Any] = {}
        if bounds.risk_percent_per_trade is not None:
            updated["risk_percent_per_trade"] = float(bounds.risk_percent_per_trade)
        if bounds.max_daily_drawdown_percent is not None:
            updated["max_daily_drawdown_percent"] = float(bounds.max_daily_drawdown_percent)
        if bounds.max_weekly_drawdown_percent is not None:
            updated["max_weekly_drawdown_percent"] = float(bounds.max_weekly_drawdown_percent)
        if bounds.max_concurrent_positions is not None:
            updated["max_concurrent_positions"] = int(bounds.max_concurrent_positions)
        if bounds.max_portfolio_heat_pct is not None:
            updated["max_portfolio_heat_pct"] = float(bounds.max_portfolio_heat_pct)
        if bounds.max_lot_per_symbol is not None:
            updated["max_lot_per_symbol"] = float(bounds.max_lot_per_symbol)

        if bounds.clear_max_risk_usd_cap or bounds.max_risk_amount_usd == 0.0:
            updated["max_risk_amount_usd"] = None
        elif bounds.max_risk_amount_usd is not None:
            updated["max_risk_amount_usd"] = float(bounds.max_risk_amount_usd)

        if bounds.auto_execute is not None:
            updated["auto_execute"] = bool(bounds.auto_execute)
        if bounds.system_paused is not None:
            updated["system_paused"] = bool(bounds.system_paused)
        if bounds.duration_seconds is not None and bounds.duration_seconds > 0:
            exp = datetime.now(timezone.utc) + timedelta(seconds=bounds.duration_seconds)
            updated["expires_at"] = exp.isoformat()
        elif bounds.expires_at is not None:
            updated["expires_at"] = str(bounds.expires_at)

        if not updated:
            raise ValueError("No risk fields provided to override.")

        # Validate merged risk parameters against canonical RiskConfig & TradingAgentConfig
        base_risk: Dict[str, Any] = {}
        if isinstance(base_settings, dict):
            base_risk = dict((base_settings.get("trading") or {}).get("risk") or {})
        risk_candidate = {k: v for k, v in {**base_risk, **updated}.items() if k in RiskConfig.model_fields}
        RiskConfig.model_validate(risk_candidate)
        if isinstance(base_settings, dict) and base_settings:
            candidate_settings = dict(base_settings)
            candidate_trading = dict(candidate_settings.get("trading") or {})
            candidate_trading["risk"] = {**base_risk, **risk_candidate}
            candidate_settings["trading"] = candidate_trading
            TradingAgentConfig.model_validate(candidate_settings)

        return updated

    @staticmethod
    async def apply_risk_override(
        session: Any,
        payload_dict: Dict[str, Any],
        *,
        actor: str = "operator",
        reason: Optional[str] = None,
        settings: Optional[Dict[str, Any]] = None,
        reset: bool = False,
        reload_fn: Optional[Callable[[Dict[str, Any]], bool]] = None,
    ) -> Dict[str, Any]:
        """Validate, persist, and hot-reload risk parameter overrides."""
        from monika.infrastructure.database.repositories import ActivityLogRepository, SystemConfigRepository

        cfg_repo = SystemConfigRepository(session)
        act_repo = ActivityLogRepository(session)

        if reset:
            current_cfg: Dict[str, Any] = {}
            updated_fields: Dict[str, Any] = {}
            await cfg_repo.set("risk_override", json.dumps(current_cfg), description="Dynamic risk override reset")
        else:
            updated_fields = RiskControlService.validate_risk_override_fields(payload_dict, base_settings=settings)
            raw_val = await cfg_repo.get("risk_override")
            current_cfg = {}
            if raw_val:
                try:
                    loaded = json.loads(raw_val)
                    if isinstance(loaded, dict):
                        current_cfg = loaded
                except Exception:
                    current_cfg = {}
            current_cfg.update(updated_fields)
            await cfg_repo.set("risk_override", json.dumps(current_cfg), description="Dynamic risk override")

        if isinstance(settings, dict):
            trading_risk = settings.setdefault("trading", {}).setdefault("risk", {})
            if reset:
                for key in (
                    "risk_percent_per_trade",
                    "max_daily_drawdown_percent",
                    "max_weekly_drawdown_percent",
                    "max_concurrent_positions",
                    "max_portfolio_heat_pct",
                    "max_lot_per_symbol",
                    "max_risk_amount_usd",
                    "expires_at",
                ):
                    trading_risk.pop(key, None)
            else:
                trading_risk.update(updated_fields)
            if reload_fn is not None:
                reload_fn(settings)

        reason_text = reason or (
            f"Risk override reset by {actor}"
            if reset
            else f"Risk parameters overridden by {actor}: {list(updated_fields.keys())}"
        )
        await act_repo.log_activity(category="risk", description=reason_text, actor=actor)
        await session.commit()

        return {
            "status": "success",
            "updated": updated_fields,
            "current_overrides": current_cfg,
            "message": reason_text,
        }

    @staticmethod
    async def set_trailing_override(
        session: Any,
        ticket: int,
        params: Optional[Dict[str, Any]] = None,
        *,
        reset_to_default: bool = False,
        actor: str = "operator",
    ) -> Dict[str, Any]:
        """Validate strict finite trailing bounds and persist override via TradingService."""
        from monika.application.services.trading_service import TradingService

        if reset_to_default:
            pos = await TradingService.set_trailing_override(
                session=session,
                ticket=ticket,
                override_data=None,
                reset_to_default=True,
                actor=actor,
            )
            if not pos:
                return {"success": False, "error": f"Position #{ticket} not found."}
            return {"success": True, "ticket": ticket, "override": None, "symbol": pos.symbol}

        bounds = TrailingOverrideBounds.model_validate(params or {})
        override_data: Dict[str, Any] = {}
        if bounds.enabled is False:
            override_data["disabled"] = True
        elif bounds.enabled is True:
            override_data["disabled"] = False
        if bounds.trail_atr_multiple is not None:
            override_data["trail_atr_multiple"] = float(bounds.trail_atr_multiple)
        if bounds.breakeven_atr_multiple is not None:
            override_data["breakeven_atr_multiple"] = float(bounds.breakeven_atr_multiple)
        if bounds.trailing_pips is not None:
            override_data["trailing_pips"] = float(bounds.trailing_pips)
        if bounds.breakeven_pips is not None:
            override_data["breakeven_pips"] = float(bounds.breakeven_pips)

        if not override_data:
            raise ValueError("No valid trailing stop parameters supplied.")

        pos = await TradingService.set_trailing_override(
            session=session,
            ticket=ticket,
            override_data=override_data,
            reset_to_default=False,
            actor=actor,
        )
        if not pos:
            return {"success": False, "error": f"Position #{ticket} not found."}
        return {"success": True, "ticket": ticket, "override": override_data, "symbol": pos.symbol}


__all__ = [
    "EmergencyKillOutcome",
    "RiskControlService",
    "RiskOverrideBounds",
    "TrailingOverrideBounds",
    "latch_disk_kill_flag",
]
