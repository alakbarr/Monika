# ==============================================================================
# Package: monika.application.services
# File: trading_service.py
# ==============================================================================

"""
Trading Application Service.
Consolidates trade proposals, manual order execution, confirmation verification,
and emergency halt procedures across all presentation layers (CLI, Telegram, Dashboard).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import logging
import math
import os
import secrets
import threading
import time
from weakref import WeakKeyDictionary

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional, Sequence, Union

from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.entities.position import PositionEntity
from monika.domain.ports import UnitOfWorkPort
from monika.domain.risk.position_math import quantize_price, quantize_volume_down
from monika.domain.risk.position_sizing import get_instrument_spec
from monika.domain.risk.trade_proposal import TradeProposal
from monika.infrastructure.database.repositories.activity_log_repository import ActivityLogRepository
from monika.infrastructure.database.repositories.position_repository import PositionRepository
from monika.infrastructure.database.repositories.system_config_repository import SystemConfigRepository
from monika.infrastructure.database.repositories.trade_proposal_repository import TradeProposalRepository

logger = logging.getLogger("Monika.Application.TradingService")


@dataclass
class OrderPreviewResult:
    """Pre-trade verification calculation with time-limited confirmation token."""

    symbol: str
    action: str
    volume: float
    entry_price: float
    stop_loss: Optional[float]
    take_profit: Optional[float]
    estimated_risk_usd: float
    estimated_reward_usd: float
    risk_reward_ratio: float
    margin_required: float
    preview_token: str
    expires_at: float
    is_paper: bool
    sl_distance_pips: Optional[float] = None
    tp_distance_pips: Optional[float] = None
    risk_gate_allowed: bool = False
    risk_gate_reason: str = "RiskGate unavailable; orders rejected by default"


@dataclass
class TradeExecutionResult:
    """Execution outcome from broker adapter or paper emulator."""

    success: bool
    ticket: Optional[int] = None
    order_id: Optional[str] = None
    symbol: str = ""
    action: str = ""
    volume: float = 0.0
    price: float = 0.0
    is_paper: bool = True
    error_message: Optional[str] = None
    execution_time: Optional[datetime] = None


class _LoopBoundOrderLock:
    """Thread-safe and event-loop-safe asyncio.Lock proxy."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()
        self._fallback_lock: Optional[asyncio.Lock] = None

    def _resolve(self) -> asyncio.Lock:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            with self._guard:
                if self._fallback_lock is None:
                    self._fallback_lock = asyncio.Lock()
                return self._fallback_lock
        with self._guard:
            lock = self._locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[loop] = lock
            return lock

    async def acquire(self) -> bool:
        return await self._resolve().acquire()

    def release(self) -> None:
        self._resolve().release()

    def locked(self) -> bool:
        return self._resolve().locked()

    async def __aenter__(self) -> Any:
        return await self._resolve().__aenter__()

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        return await self._resolve().__aexit__(exc_type, exc_val, exc_tb)


class TradingService:
    """Canonical Application Service orchestrating order placement and safety."""

    _order_lock: _LoopBoundOrderLock = _LoopBoundOrderLock()
    _sim_ticket_guard = threading.Lock()
    _sim_ticket_seq: int = 0

    def __init__(self) -> None:
        self._instance_lock = _LoopBoundOrderLock()

    @classmethod
    def _get_order_lock(cls) -> _LoopBoundOrderLock:
        return cls._order_lock

    @classmethod
    def _next_sim_ticket(cls) -> int:
        """Generate a monotonically non-colliding positive 31-bit simulated paper ticket."""
        with cls._sim_ticket_guard:
            ms_base = (int(time.time() * 1000) % 1_000_000_000) + 1_000_000
            cls._sim_ticket_seq = max(cls._sim_ticket_seq + 1, ms_base)
            if cls._sim_ticket_seq >= 2_147_483_000:
                cls._sim_ticket_seq = (int.from_bytes(secrets.token_bytes(4), "big") % 1_000_000_000) + 1
            return cls._sim_ticket_seq

    _ephemeral_secret: Optional[bytes] = None

    @classmethod
    def _get_signing_key(cls, is_live: bool = False) -> bytes:
        secret = os.environ.get("MONIKA_ORDER_SIGNING_SECRET")
        if not secret:
            if is_live:
                raise ValueError("MONIKA_ORDER_SIGNING_SECRET must be configured for live order execution.")
            if cls._ephemeral_secret is None:
                cls._ephemeral_secret = secrets.token_bytes(32)
            return cls._ephemeral_secret
        return secret.encode("utf-8")

    @classmethod
    def generate_preview_token(
        cls,
        symbol: str,
        action: str,
        volume: float,
        expires_at: float,
        price: Optional[float] = None,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        is_live: bool = False,
    ) -> str:
        """Generate HMAC-SHA256 signature bound to full 7-tuple order parameters."""
        components = [
            symbol,
            action,
            str(volume),
            str(expires_at),
            "" if price is None else str(price),
            "" if stop_loss is None else str(stop_loss),
            "" if take_profit is None else str(take_profit),
        ]
        payload = ":".join(components).encode()
        key = cls._get_signing_key(is_live=is_live)
        return hmac.new(key, payload, hashlib.sha256).hexdigest()

    @classmethod
    def verify_preview_token(
        cls,
        token: str,
        symbol: str,
        action: str,
        volume: float,
        expires_at: float,
        is_live: bool = False,
        price: Optional[float] = None,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
    ) -> bool:
        """Verify validity, non-expiration, and full 7-tuple integrity of confirmation token."""
        if time.time() > expires_at:
            return False
        try:
            key = cls._get_signing_key(is_live=is_live)
        except ValueError:
            return False

        components = [
            symbol,
            action,
            str(volume),
            str(expires_at),
            "" if price is None else str(price),
            "" if stop_loss is None else str(stop_loss),
            "" if take_profit is None else str(take_profit),
        ]
        expected_extended = hmac.new(key, ":".join(components).encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(token, expected_extended)

    @staticmethod
    async def _resolve_latest_analysis(session: Any, symbol: str) -> Any:
        if session is None or not hasattr(session, "execute"):
            return None
        try:
            from sqlalchemy import select
            from monika.infrastructure.database.models import AssetAnalysis

            res = await session.execute(
                select(AssetAnalysis)
                .where(AssetAnalysis.symbol == symbol)
                .order_by(AssetAnalysis.generated_at.desc())
                .limit(1)
            )
            row = res.scalar_one_or_none()
            return row if isinstance(row, AssetAnalysis) else None
        except Exception:
            return None

    @classmethod
    async def preview_manual_order(
        cls,
        session: AsyncSession,
        symbol: str,
        action: str,
        volume: float,
        entry_price: float,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        is_paper: bool = True,
        broker_adapter: Any = None,
        risk_gate: Any = None,
    ) -> OrderPreviewResult:
        """
        Calculate margin requirements, Decimal risk/reward ratios, RiskGate check, and
        generate a signed preview confirmation token with a 60-second TTL.
        """
        sym = symbol.strip().upper().replace("/", "")
        act = action.strip().upper()
        if not math.isfinite(float(entry_price)) or float(entry_price) <= 0.0:
            raise ValueError(f"Invalid entry_price for {sym}: {entry_price}")

        spec = get_instrument_spec(sym)
        if spec is None:
            raise ValueError(f"Unknown symbol '{sym}': instrument specifications unavailable for order preview")

        quant_vol = quantize_volume_down(
            float(volume),
            step=spec.lot_step if spec.lot_step > 0 else 0.01,
            min_vol=spec.min_lot if spec.min_lot > 0 else 0.01,
            max_vol=spec.max_lot if spec.max_lot > 0 else 100.0,
        )

        expires_at = time.time() + 60.0  # 60s TTL
        d_pip_size = Decimal(str(spec.pip_size if spec.pip_size > 0 else 0.0001))
        d_pip_val = Decimal(str(spec.pip_value_usd if spec.pip_value_usd > 0 else 10.0))
        d_contract = Decimal(str(spec.contract_size if spec.contract_size > 0 else 100_000.0))
        d_entry = Decimal(str(entry_price))
        d_vol = Decimal(str(quant_vol))

        sl_pips: Optional[float] = None
        tp_pips: Optional[float] = None
        d_est_risk = Decimal("0")
        d_est_reward = Decimal("0")

        if stop_loss is not None and math.isfinite(float(stop_loss)) and float(stop_loss) > 0.0:
            d_sl = Decimal(str(stop_loss))
            d_sl_pips = abs(d_entry - d_sl) / d_pip_size
            sl_pips = float(d_sl_pips.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            d_est_risk = d_sl_pips * d_pip_val * d_vol

        if take_profit is not None and math.isfinite(float(take_profit)) and float(take_profit) > 0.0:
            d_tp = Decimal(str(take_profit))
            d_tp_pips = abs(d_tp - d_entry) / d_pip_size
            tp_pips = float(d_tp_pips.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            d_est_reward = d_tp_pips * d_pip_val * d_vol

        acc_info_cache: Any = None
        leverage_val: Optional[Decimal] = None
        if not is_paper and broker_adapter is not None and hasattr(broker_adapter, "get_account_info"):
            async with asyncio.timeout(5.0):
                acc_info_cache = await broker_adapter.get_account_info()
            raw_lev = (
                acc_info_cache.get("leverage")
                if isinstance(acc_info_cache, dict)
                else getattr(acc_info_cache, "leverage", None)
            )
            if raw_lev is not None:
                lev_f = float(raw_lev)
                if not math.isfinite(lev_f) or lev_f <= 0.0:
                    raise ValueError(f"Invalid broker leverage for {sym}: {raw_lev}")
                leverage_val = Decimal(str(lev_f))
        if leverage_val is None and risk_gate is not None:
            raw_rg_settings = getattr(risk_gate, "settings", None)
            if isinstance(raw_rg_settings, dict):
                cfg_lev = raw_rg_settings.get("trading", {}).get("mt5", {}).get("leverage")
                if isinstance(cfg_lev, (int, float, Decimal, str)) and not isinstance(cfg_lev, bool):
                    try:
                        cfg_lev_f = float(cfg_lev)
                        if math.isfinite(cfg_lev_f) and cfg_lev_f > 0:
                            leverage_val = Decimal(str(cfg_lev_f))
                    except TypeError, ValueError:
                        logging.getLogger("monika.suppressed").debug("suppressed")
        if leverage_val is None:
            spec_lev = getattr(spec, "leverage", None)
            if spec_lev is not None and float(spec_lev) > 0:
                leverage_val = Decimal(str(spec_lev))
            else:
                leverage_val = Decimal("100")

        d_rr = (d_est_reward / d_est_risk) if d_est_risk > 0 else Decimal("0")
        d_margin = (d_entry * d_vol * d_contract) / leverage_val

        est_risk_f = float(d_est_risk.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        est_reward_f = float(d_est_reward.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        rr_f = float(d_rr.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        margin_f = float(d_margin.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

        # Full RiskGate evaluation (never just is_trading_paused!)
        gate_allowed = False
        gate_reason = "RiskGate unavailable; orders rejected by default"
        if risk_gate is not None:
            if stop_loss is None or stop_loss <= 0.0:
                gate_allowed = False
                gate_reason = "Order requires a strictly positive stop_loss for risk protection."
            else:
                try:
                    prop_dir = "BUY" if act == "BUY" else ("SELL" if act == "SELL" else "WAIT")
                    tp_val = 0.0 if (take_profit is None or take_profit <= 0.0) else float(take_profit)
                    proposal = TradeProposal(
                        symbol=sym,
                        direction=prop_dir,
                        entry_price=float(entry_price),
                        stop_loss=float(stop_loss),
                        take_profit=tp_val,
                        lot_size=quant_vol,
                        allow_open_tp=(tp_val == 0.0),
                        metadata={"source": "TradingService.preview_manual_order", "manual_operator": True},
                    )
                    resolved_eq: Optional[float] = None
                    if is_paper:
                        pt_cfg = (getattr(risk_gate, "settings", None) or {}).get("paper_trading", {}) or {}
                        raw_bal = pt_cfg.get("initial_balance")
                        if raw_bal is not None:
                            try:
                                bal_f = float(raw_bal)
                                if bal_f > 0.0:
                                    resolved_eq = bal_f
                            except TypeError, ValueError:
                                resolved_eq = None
                    elif broker_adapter is not None and hasattr(broker_adapter, "get_account_info"):
                        acc_info = (
                            acc_info_cache
                            if acc_info_cache is not None
                            else await asyncio.wait_for(broker_adapter.get_account_info(), timeout=5.0)
                        )
                        raw_eq = (
                            acc_info.get("equity") if isinstance(acc_info, dict) else getattr(acc_info, "equity", None)
                        )
                        if raw_eq is not None and float(raw_eq) > 0.0:
                            resolved_eq = float(raw_eq)

                    latest_analysis = await cls._resolve_latest_analysis(session, sym)
                    verdict = await risk_gate.evaluate_proposal(
                        session,
                        proposal,
                        account_equity=resolved_eq,
                        analysis=latest_analysis,
                        is_paper=is_paper,
                    )
                    if verdict.approved:
                        gate_allowed = True
                        gate_reason = "Order within risk thresholds"
                    else:
                        gate_allowed = False
                        gate_reason = "; ".join(verdict.rejection_reasons) or "Rejected by RiskGate"
                except Exception as gate_err:
                    gate_allowed = False
                    gate_reason = f"Risk evaluation failed closed: {gate_err}"

        token = cls.generate_preview_token(
            sym,
            act,
            quant_vol,
            expires_at,
            price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            is_live=not is_paper,
        )

        return OrderPreviewResult(
            symbol=sym,
            action=act,
            volume=quant_vol,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            estimated_risk_usd=est_risk_f,
            estimated_reward_usd=est_reward_f,
            risk_reward_ratio=rr_f,
            margin_required=margin_f,
            preview_token=token,
            expires_at=expires_at,
            is_paper=is_paper,
            sl_distance_pips=sl_pips,
            tp_distance_pips=tp_pips,
            risk_gate_allowed=gate_allowed,
            risk_gate_reason=gate_reason,
        )

    @classmethod
    async def submit_order(
        cls,
        session: AsyncSession,
        symbol: str,
        action: str,
        volume: float,
        entry_price: float,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        is_paper: bool = True,
        preview_token: Optional[str] = None,
        token_expires_at: Optional[float] = None,
        actor: str = "system",
        broker_adapter: Any = None,
        risk_gate: Any = None,
        require_preview_token: bool = False,
    ) -> TradeExecutionResult:
        """
        Execute an order after verifying pre-trade confirmation token, Decimal ROUND_DOWN
        volume quantization, and Mechanical Fortress RiskGate parameters.
        """
        sym = symbol.strip().upper().replace("/", "")
        act = action.strip().upper()

        async with cls._get_order_lock():
            now = datetime.now(timezone.utc)
            if isinstance(session, UnitOfWorkPort):
                pos_repo = session.positions
                activity_repo = session.activity_logs
                cfg_repo = session.system_config
            else:
                pos_repo = PositionRepository(session)
                activity_repo = ActivityLogRepository(session)
                cfg_repo = SystemConfigRepository(session)

            # 1. Enforce Emergency Kill Switch / ESTOP / disk flag FIRST
            from monika.core import paths as core_paths
            from monika.core.security.estop import is_estop_active

            is_kill_active = await cfg_repo.is_kill_switch_active()
            if not is_kill_active:
                emergency_kill = await cfg_repo.get("emergency_kill_active")
                is_kill_active = bool(emergency_kill and emergency_kill.lower() == "true")
            if not is_kill_active:
                is_kill_active = is_estop_active() or (core_paths.get_data_dir() / "kill_switch.flag").exists()
            if is_kill_active:
                logger.warning("[TradingService] Order rejected: Emergency kill switch is active.")
                return TradeExecutionResult(
                    success=False,
                    symbol=sym,
                    action=act,
                    volume=volume,
                    error_message="Rejected: Emergency kill switch is currently active.",
                )

            # 2. Enforce broker step ROUND_DOWN volume quantization (fail-closed)
            spec = get_instrument_spec(sym)
            step = spec.lot_step if (spec and spec.lot_step > 0) else 0.01
            min_vol = spec.min_lot if (spec and spec.min_lot > 0) else 0.01
            max_vol = spec.max_lot if (spec and spec.max_lot > 0) else 100.0
            try:
                volume = quantize_volume_down(float(volume), step=step, min_vol=min_vol, max_vol=max_vol)
            except (TypeError, ValueError) as vol_err:
                return TradeExecutionResult(
                    success=False,
                    symbol=sym,
                    action=act,
                    volume=0.0,
                    error_message=f"Rejected: Invalid order volume ({vol_err}).",
                )

            # 3. Enforce confirmation token (mandatory when require_preview_token=True, or whenever provided)
            if require_preview_token and (not preview_token or not token_expires_at):
                return TradeExecutionResult(
                    success=False,
                    symbol=sym,
                    action=act,
                    volume=volume,
                    error_message="Missing required pre-trade preview confirmation token.",
                )
            if preview_token or token_expires_at:
                if (
                    not preview_token
                    or not token_expires_at
                    or not cls.verify_preview_token(
                        preview_token,
                        sym,
                        act,
                        volume,
                        token_expires_at,
                        is_live=not is_paper,
                        price=entry_price,
                        stop_loss=stop_loss,
                        take_profit=take_profit,
                    )
                ):
                    return TradeExecutionResult(
                        success=False,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        error_message="Invalid or expired pre-trade confirmation token.",
                    )

            # 3. Enforce Mechanical Fortress: RiskGate validation for ALL orders (Live & Paper)
            if stop_loss is None or stop_loss <= 0.0:
                return TradeExecutionResult(
                    success=False,
                    symbol=sym,
                    action=act,
                    volume=volume,
                    error_message="Rejected: Order requires a strictly positive stop_loss for risk protection.",
                )

            tp_val = 0.0 if (take_profit is None or take_profit <= 0.0) else float(take_profit)
            is_open_ended_tp = tp_val == 0.0

            # Validate directional geometry
            if act == "BUY":
                if stop_loss >= entry_price:
                    return TradeExecutionResult(
                        success=False,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        error_message=f"BUY geometry violation: SL ({stop_loss}) must be < Entry ({entry_price})",
                    )
                if not is_open_ended_tp and tp_val <= entry_price:
                    return TradeExecutionResult(
                        success=False,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        error_message=f"BUY geometry violation: TP ({tp_val}) must be > Entry ({entry_price})",
                    )
            elif act == "SELL":
                if stop_loss <= entry_price:
                    return TradeExecutionResult(
                        success=False,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        error_message=f"SELL geometry violation: SL ({stop_loss}) must be > Entry ({entry_price})",
                    )
                if not is_open_ended_tp and tp_val >= entry_price:
                    return TradeExecutionResult(
                        success=False,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        error_message=f"SELL geometry violation: TP ({tp_val}) must be < Entry ({entry_price})",
                    )

            try:
                from monika.domain.risk.trade_proposal import TradeProposal

                prop_dir = "BUY" if act == "BUY" else ("SELL" if act == "SELL" else "WAIT")
                proposal_meta: Dict[str, Any] = {
                    "actor": actor,
                    "source": "TradingService.submit_order",
                    "manual_operator": True,
                }

                proposal = TradeProposal(
                    symbol=sym,
                    direction=prop_dir,
                    entry_price=entry_price,
                    stop_loss=stop_loss,
                    take_profit=tp_val,
                    lot_size=volume,
                    allow_open_tp=bool(is_open_ended_tp),
                    metadata=proposal_meta,
                )
                if risk_gate is not None:
                    rg = risk_gate
                else:
                    from monika.application.bootstrap import resolve_shared_risk_gate
                    from monika.core.config.settings import load_settings

                    rg = resolve_shared_risk_gate(settings=load_settings(), mt5_client=broker_adapter)

                resolved_equity: float | None = None
                if is_paper:
                    pt_cfg = (getattr(rg, "settings", None) or {}).get("paper_trading", {}) or {}
                    raw_bal = pt_cfg.get("initial_balance")
                    if raw_bal is not None:
                        try:
                            bal_f = float(raw_bal)
                            if bal_f > 0.0:
                                resolved_equity = bal_f
                        except TypeError, ValueError:
                            resolved_equity = None
                elif broker_adapter is not None and hasattr(broker_adapter, "get_account_info"):
                    try:
                        acc_info = await broker_adapter.get_account_info()
                        raw_eq = (
                            acc_info.get("equity") if isinstance(acc_info, dict) else getattr(acc_info, "equity", None)
                        )
                        if raw_eq is not None:
                            eq_f = float(raw_eq)
                            if eq_f > 0.0:
                                resolved_equity = eq_f
                    except Exception as eq_err:
                        logger.warning(f"[TradingService] Failed to fetch broker equity (fail-closed): {eq_err}")

                latest_analysis = await cls._resolve_latest_analysis(session, sym)
                verdict = await rg.evaluate_proposal(
                    session,
                    proposal,
                    account_equity=resolved_equity,
                    analysis=latest_analysis,
                    is_paper=is_paper,
                )
                if not verdict.approved:
                    err_msg = f"Rejected by RiskGate: {', '.join(verdict.rejection_reasons)}"
                    logger.warning(f"[TradingService] Order {act} {volume} {sym} blocked: {err_msg}")
                    return TradeExecutionResult(
                        success=False,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        error_message=err_msg,
                    )
            except Exception as e:
                logger.error(f"[TradingService] RiskGate evaluation error: {e}", exc_info=True)
                return TradeExecutionResult(
                    success=False,
                    symbol=sym,
                    action=act,
                    volume=volume,
                    error_message=f"RiskGate evaluation failure: {e}",
                )

            # 4. Paper Execution vs Live MT5 Execution (fail-closed when live has no broker_adapter)
            if not is_paper and broker_adapter is None:
                return TradeExecutionResult(
                    success=False,
                    symbol=sym,
                    action=act,
                    volume=volume,
                    is_paper=False,
                    error_message="Live execution refused: broker_adapter is unavailable (fail-closed)",
                )
            if is_paper:
                # Collision-free atomic simulated ticket
                sim_ticket = cls._next_sim_ticket()
                pos = await pos_repo.create_position(
                    symbol=sym,
                    direction=act.lower(),
                    volume=volume,
                    entry_price=entry_price,
                    sl=stop_loss,
                    tp=take_profit,
                    mt5_ticket=sim_ticket,
                    is_paper=True,
                )

                await activity_repo.log_activity(
                    category="EXECUTION",
                    description=f"Paper trade executed: {act} {volume} {sym} @ {entry_price} (Ticket: {sim_ticket})",
                    actor=actor,
                )
                await session.commit()

                return TradeExecutionResult(
                    success=True,
                    ticket=sim_ticket,
                    symbol=sym,
                    action=act,
                    volume=volume,
                    price=entry_price,
                    is_paper=True,
                    execution_time=now,
                )
            else:
                # Live broker execution through broker_adapter with strict fail-closed assertions
                if broker_adapter is None:
                    return TradeExecutionResult(
                        success=False,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        error_message="Live broker adapter unavailable.",
                    )
                try:
                    live_res = await broker_adapter.place_order(
                        symbol=sym,
                        action=act,
                        volume=volume,
                        price=entry_price,
                        sl=stop_loss,
                        tp=take_profit,
                    )
                    if not live_res:
                        return TradeExecutionResult(
                            success=False,
                            symbol=sym,
                            action=act,
                            volume=volume,
                            error_message="Broker returned empty response",
                        )
                    if isinstance(live_res, dict):
                        if not live_res.get("success"):
                            err_msg = str(live_res.get("message") or live_res.get("error") or "Broker order rejected")
                            return TradeExecutionResult(
                                success=False,
                                symbol=sym,
                                action=act,
                                volume=volume,
                                error_message=err_msg,
                            )
                        ticket_val = live_res.get("ticket") or live_res.get("order")
                        if not ticket_val:
                            return TradeExecutionResult(
                                success=False,
                                symbol=sym,
                                action=act,
                                volume=volume,
                                error_message="Broker order rejected: missing ticket identifier",
                            )
                        live_ticket = int(ticket_val)
                        price_val = live_res.get("price")
                        exec_price = float(price_val) if price_val is not None else entry_price
                    else:
                        is_succ = getattr(live_res, "success", None)
                        retcode = getattr(live_res, "retcode", None)
                        if is_succ is False or (retcode is not None and retcode != 10009):
                            err_msg = str(
                                getattr(live_res, "comment", None)
                                or getattr(live_res, "error", None)
                                or "Broker order rejected"
                            )
                            return TradeExecutionResult(
                                success=False,
                                symbol=sym,
                                action=act,
                                volume=volume,
                                error_message=err_msg,
                            )
                        ticket_val = getattr(live_res, "order", None) or getattr(live_res, "ticket", None)
                        if not ticket_val:
                            return TradeExecutionResult(
                                success=False,
                                symbol=sym,
                                action=act,
                                volume=volume,
                                error_message="Broker order rejected: missing ticket identifier",
                            )
                        live_ticket = int(ticket_val)
                        price_val = getattr(live_res, "price", None)
                        exec_price = float(price_val) if price_val is not None else entry_price

                    await pos_repo.create_position(
                        symbol=sym,
                        direction=act.lower(),
                        volume=volume,
                        entry_price=exec_price,
                        sl=stop_loss,
                        tp=take_profit,
                        mt5_ticket=live_ticket,
                        is_paper=False,
                    )

                    await activity_repo.log_activity(
                        category="EXECUTION",
                        description=f"LIVE order executed: {act} {volume} {sym} @ {exec_price} (Ticket: {live_ticket})",
                        actor=actor,
                    )
                    await session.commit()

                    return TradeExecutionResult(
                        success=True,
                        ticket=live_ticket,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        price=exec_price,
                        is_paper=False,
                        execution_time=now,
                    )
                except Exception as e:
                    logger.error(f"[TradingService] Live order execution exception: {e}", exc_info=True)
                    return TradeExecutionResult(
                        success=False,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        error_message=f"Live execution error: {e}",
                    )

    @classmethod
    async def close_position(
        cls,
        session: Union[AsyncSession, UnitOfWorkPort],
        ticket: int,
        reason: str = "manual_close",
        actor: str = "operator",
        broker_adapter: Any = None,
        pnl: Optional[float] = None,
        volume: Optional[float] = None,
    ) -> bool:
        """Close (full or partial) open position and record realization in repository."""
        if isinstance(session, UnitOfWorkPort):
            pos_repo = session.positions
            activity_repo = session.activity_logs
        else:
            pos_repo = PositionRepository(session)
            activity_repo = ActivityLogRepository(session)

        pos = await pos_repo.get_by_ticket(ticket, open_only=True)
        if not pos:
            logger.warning(f"[TradingService] Position with ticket {ticket} not found.")
            return False

        cur_vol = float(pos.volume or 0.0)
        is_partial = False
        close_vol: Optional[float] = None
        remaining_vol = 0.0
        if volume is not None and math.isfinite(float(volume)) and float(volume) > 0.0 and cur_vol > 0.0:
            spec = get_instrument_spec(pos.symbol) if getattr(pos, "symbol", None) else None
            step = spec.lot_step if (spec and spec.lot_step > 0) else 0.01
            min_vol = spec.min_lot if (spec and spec.min_lot > 0) else 0.01
            max_vol = spec.max_lot if (spec and spec.max_lot > 0) else 100.0
            try:
                q_vol = quantize_volume_down(min(float(volume), cur_vol), step=step, min_vol=min_vol, max_vol=max_vol)
            except ValueError:
                return False
            rem_dec = Decimal(str(cur_vol)) - Decimal(str(q_vol))
            if rem_dec > Decimal("0"):
                is_partial = True
                close_vol = q_vol
                remaining_vol = float(rem_dec)

        realized_pnl = pnl
        if not pos.is_paper and broker_adapter is not None:
            try:
                if is_partial and close_vol is not None:
                    res = await broker_adapter.close_position(ticket=ticket, volume=close_vol)
                else:
                    res = await broker_adapter.close_position(ticket=ticket)
                if isinstance(res, dict):
                    if not res.get("success", False):
                        err = res.get("error") or "Broker rejection"
                        logger.error(f"[TradingService] Failed to close live position {ticket}: {err}")
                        return False
                    if realized_pnl is None and "pnl" in res:
                        try:
                            realized_pnl = float(res["pnl"])
                        except ValueError, TypeError:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                elif res is False:
                    logger.error(f"[TradingService] Failed to close live position {ticket}: broker returned False")
                    return False
            except Exception as e:
                logger.error(f"[TradingService] Failed to close live position {ticket}: {e}", exc_info=True)
                return False

        if is_partial and close_vol is not None:
            await pos_repo.update_volume(ticket=ticket, volume=remaining_vol)
            await activity_repo.log_activity(
                category="EXECUTION",
                description=(
                    f"Partial closed position {ticket} ({pos.symbol}): "
                    f"closed={close_vol}, remaining={remaining_vol}, reason={reason}"
                ),
                actor=actor,
            )
        else:
            await pos_repo.close_position(
                ticket=ticket,
                pnl=realized_pnl,
            )
            pnl_desc = f", Realized PnL: {realized_pnl}" if realized_pnl is not None else ""
            await activity_repo.log_activity(
                category="EXECUTION",
                description=f"Closed position {ticket} ({pos.symbol}): {reason}{pnl_desc}",
                actor=actor,
            )
        await session.commit()
        return True

    @classmethod
    async def modify_position(
        cls,
        session: Union[AsyncSession, UnitOfWorkPort],
        ticket: int,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        actor: str = "operator",
        broker_adapter: Any = None,
        allow_sl_widen: bool = False,
    ) -> bool:
        """Modify stop loss and/or take profit of an open position with monotonic SL guard & tick rounding."""
        if sl is not None and (not math.isfinite(float(sl)) or float(sl) <= 0.0):
            logger.warning("[TradingService] Rejected invalid SL=%s for ticket #%s", sl, ticket)
            return False
        if tp is not None and (not math.isfinite(float(tp)) or float(tp) <= 0.0):
            logger.warning("[TradingService] Rejected invalid TP=%s for ticket #%s", tp, ticket)
            return False

        if isinstance(session, UnitOfWorkPort):
            pos_repo = session.positions
            activity_repo = session.activity_logs
        else:
            pos_repo = PositionRepository(session)
            activity_repo = ActivityLogRepository(session)

        pos = await pos_repo.get_by_ticket(ticket, open_only=True)
        if not pos:
            logger.warning(f"[TradingService] Open position with ticket {ticket} not found.")
            return False

        spec = get_instrument_spec(pos.symbol) if getattr(pos, "symbol", None) else None
        eff_digits = spec.digits if spec else 5
        eff_sl = quantize_price(float(sl), digits=eff_digits) if sl is not None else None
        eff_tp = quantize_price(float(tp), digits=eff_digits) if tp is not None else None

        # Monotonic SL-widening guard (fail-closed)
        raw_cur_sl = pos.sl
        if eff_sl is not None and not allow_sl_widen and raw_cur_sl is not None:
            cur_sl = float(raw_cur_sl)
            if math.isfinite(cur_sl) and cur_sl > 0.0:
                pos_dir = str(getattr(pos, "direction", "") or "").lower()
                if pos_dir == "buy" and eff_sl < (cur_sl - 1e-9):
                    logger.warning(
                        "[MonotonicSL] Rejected BUY SL widening on ticket=%s: %s -> %s",
                        ticket,
                        cur_sl,
                        eff_sl,
                    )
                    return False
                if pos_dir == "sell" and eff_sl > (cur_sl + 1e-9):
                    logger.warning(
                        "[MonotonicSL] Rejected SELL SL widening on ticket=%s: %s -> %s",
                        ticket,
                        cur_sl,
                        eff_sl,
                    )
                    return False

        if not pos.is_paper:
            if broker_adapter is None:
                logger.error(f"[TradingService] Live modification refused for #{ticket}: broker_adapter unavailable")
                return False
            try:
                if hasattr(broker_adapter, "modify_position"):
                    res = await broker_adapter.modify_position(ticket=ticket, sl=eff_sl, tp=eff_tp)
                    if isinstance(res, dict) and not res.get("success", False):
                        err = res.get("error") or "Broker modification rejected"
                        logger.error(f"[TradingService] Broker modification rejected for #{ticket}: {err}")
                        return False
                    elif res is False:
                        logger.error(f"[TradingService] Broker modification rejected for #{ticket}")
                        return False
            except Exception as e:
                logger.error(f"[TradingService] Broker modification failed for #{ticket}: {e}", exc_info=True)
                return False

        await pos_repo.update_sl_tp(ticket=ticket, sl=eff_sl, tp=eff_tp)

        await activity_repo.log_activity(
            category="TRADING",
            description=f"Modified position #{ticket}: SL={eff_sl}, TP={eff_tp}",
            actor=actor,
            related_id=ticket,
        )
        await session.commit()
        return True

    @classmethod
    async def close_positions_batch(
        cls,
        session: Union[AsyncSession, UnitOfWorkPort],
        tickets: Sequence[int],
        reason: str = "Batch close",
        actor: str = "operator",
        broker_adapter: Any = None,
    ) -> Dict[str, Any]:
        """Close multiple positions selectively in a single batch request."""
        if isinstance(session, UnitOfWorkPort):
            pos_repo = session.positions
            activity_repo = session.activity_logs
        else:
            pos_repo = PositionRepository(session)
            activity_repo = ActivityLogRepository(session)

        closed_count = 0
        failed_count = 0
        for ticket in tickets:
            pos = await pos_repo.get_by_ticket(ticket, open_only=True)
            if not pos:
                failed_count += 1
                continue
            realized_pnl: Optional[float] = None
            if not pos.is_paper:
                if broker_adapter is None:
                    logger.error(f"[TradingService] Live close refused for #{ticket}: broker_adapter unavailable")
                    failed_count += 1
                    continue
                try:
                    res = await broker_adapter.close_position(ticket=ticket)
                    if isinstance(res, dict):
                        if not res.get("success", False):
                            logger.error(f"[TradingService] Failed to close live position {ticket}: {res.get('error')}")
                            failed_count += 1
                            continue
                        if "pnl" in res:
                            try:
                                realized_pnl = float(res["pnl"])
                            except ValueError, TypeError:
                                logging.getLogger("monika.suppressed").debug("suppressed")
                    elif res is False:
                        failed_count += 1
                        continue
                except Exception as e:
                    logger.error(f"[TradingService] Failed to close live position {ticket}: {e}", exc_info=True)
                    failed_count += 1
                    continue
            await pos_repo.close_position(ticket=ticket, pnl=realized_pnl)
            closed_count += 1

        await activity_repo.log_activity(
            category="TRADING",
            description=f"Batch closed {closed_count} positions (requested: {len(tickets)}): {reason}",
            actor=actor,
        )
        await session.commit()
        return {
            "success": True,
            "closed_count": closed_count,
            "failed_count": failed_count,
            "tickets": list(tickets),
        }

    @classmethod
    async def bulk_breakeven(
        cls,
        session: Union[AsyncSession, UnitOfWorkPort],
        symbol: Optional[str] = None,
        actor: str = "operator",
        broker_adapter: Any = None,
    ) -> Dict[str, Any]:
        """Move Stop Loss to Entry Price across open positions and synchronize with broker."""
        if isinstance(session, UnitOfWorkPort):
            pos_repo = session.positions
            activity_repo = session.activity_logs
        else:
            pos_repo = PositionRepository(session)
            activity_repo = ActivityLogRepository(session)

        # Synchronize live MT5 positions first; update DB only for confirmed positions
        succeeded_positions = []
        failed = 0
        raw_positions = pos_repo.get_open_positions(symbol=symbol)
        open_positions = await raw_positions if inspect.isawaitable(raw_positions) else []
        if isinstance(open_positions, (list, tuple)):
            for pos in open_positions:
                entry_px = getattr(pos, "entry_price", None)
                if entry_px is None or float(entry_px) <= 0:
                    failed += 1
                    continue
                if not pos.is_paper:
                    if broker_adapter is None or not hasattr(broker_adapter, "modify_position"):
                        logger.error(
                            f"[TradingService] Live breakeven refused for #{pos.ticket}: broker_adapter unavailable"
                        )
                        failed += 1
                        continue
                    try:
                        mod_res = await broker_adapter.modify_position(
                            ticket=pos.ticket,
                            sl=entry_px,
                            tp=getattr(pos, "take_profit", None),
                        )
                        if (isinstance(mod_res, dict) and not mod_res.get("success", False)) or mod_res is False:
                            failed += 1
                            continue
                    except Exception as e:
                        logger.warning(f"[TradingService] Broker breakeven sync failed for #{pos.ticket}: {e}")
                        failed += 1
                        continue
                succeeded_positions.append(pos)

        if failed == 0:
            updated = await pos_repo.apply_bulk_breakeven(symbol=symbol)
        else:
            updated = 0
            for pos in succeeded_positions:
                await pos_repo.update_sl_tp(
                    ticket=pos.ticket,
                    sl=pos.entry_price,
                    tp=getattr(pos, "take_profit", None),
                )
                updated += 1

        if not isinstance(session, UnitOfWorkPort) and hasattr(session, "add"):
            import json as _json

            from monika.infrastructure.database.models import OrderLog

            for pos in succeeded_positions:
                session.add(
                    OrderLog(
                        action="breakeven",
                        symbol=getattr(pos, "symbol", symbol or "ALL"),
                        params_json=_json.dumps(
                            {"ticket": pos.ticket, "sl": pos.entry_price, "tp": getattr(pos, "take_profit", None)}
                        ),
                        requested_by=actor,
                        approved_by="execution_service",
                        result=_json.dumps({"success": True, "ticket": pos.ticket, "new_sl": pos.entry_price}),
                    )
                )

        await activity_repo.log_activity(
            category="TRADING",
            description=f"Bulk breakeven applied to {updated} positions, failed={failed} (symbol={symbol})",
            actor=actor,
        )
        await session.commit()
        return {
            "success": failed == 0,
            "updated_count": updated,
            "failed_count": failed,
            "message": f"Updated {updated} positions to BE (failed={failed}).",
        }

    @classmethod
    async def set_trailing_override(
        cls,
        session: Union[AsyncSession, UnitOfWorkPort],
        ticket: int,
        override_data: Optional[Dict[str, Any]] = None,
        reset_to_default: bool = False,
        actor: str = "operator",
    ) -> Optional[PositionEntity]:
        """Set or reset dynamic/static trailing stop override per position ticket."""
        import json

        if isinstance(session, UnitOfWorkPort):
            pos_repo = session.positions
            activity_repo = session.activity_logs
        else:
            pos_repo = PositionRepository(session)
            activity_repo = ActivityLogRepository(session)

        pos = await pos_repo.get_by_ticket(ticket)
        if not pos:
            logger.warning(f"[TradingService] Position #{ticket} not found for trailing override.")
            return None

        if reset_to_default:
            override_json = None
            msg = f"Reset trailing override to default for ticket #{ticket}"
        else:
            override_json = json.dumps(override_data) if override_data else None
            msg = f"Updated trailing override for ticket #{ticket}: {override_data}"

        updated_pos = await pos_repo.update_trailing_override(ticket=ticket, override_json=override_json)
        await activity_repo.log_activity(
            category="TRADING",
            description=msg,
            actor=actor,
            related_id=ticket,
        )
        await session.commit()
        return updated_pos

    @classmethod
    async def emergency_kill(
        cls,
        session: Union[AsyncSession, UnitOfWorkPort],
        reason: str = "Emergency stop requested",
        actor: str = "operator",
    ) -> Dict[str, Any]:
        """Activate global emergency kill switch and persist state to database."""
        if isinstance(session, UnitOfWorkPort):
            cfg_repo = session.system_config
            activity_repo = session.activity_logs
        else:
            cfg_repo = SystemConfigRepository(session)
            activity_repo = ActivityLogRepository(session)

        await cfg_repo.set("emergency_kill_active", "true")
        await cfg_repo.set("emergency_kill_reason", reason)
        await cfg_repo.set("emergency_kill_timestamp", datetime.now(timezone.utc).isoformat())
        await cfg_repo.set_kill_switch(True)

        await activity_repo.log_activity(
            category="SECURITY",
            description=f"CRITICAL: Emergency kill switch activated: {reason}",
            actor=actor,
        )
        await session.commit()
        logger.critical(f"[TradingService] EMERGENCY KILL SWITCH ACTIVATED by '{actor}': {reason}")

        return {
            "status": "HALTED",
            "reason": reason,
            "actor": actor,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @classmethod
    async def pause_trading(
        cls,
        session: Union[AsyncSession, UnitOfWorkPort],
        reason: str = "Trading paused",
        actor: str = "operator",
    ) -> Dict[str, Any]:
        """Pause system trading proposals and persist state."""
        if isinstance(session, UnitOfWorkPort):
            cfg_repo = session.system_config
            activity_repo = session.activity_logs
        else:
            cfg_repo = SystemConfigRepository(session)
            activity_repo = ActivityLogRepository(session)

        await cfg_repo.set_system_paused(True)
        await activity_repo.log_activity(
            category="TRADING",
            description=f"System trading paused: {reason}",
            actor=actor,
        )
        await session.commit()
        logger.info(f"[TradingService] System trading paused by '{actor}': {reason}")
        return {"status": "PAUSED", "reason": reason, "actor": actor}

    @classmethod
    async def resume_trading(
        cls,
        session: Union[AsyncSession, UnitOfWorkPort],
        actor: str = "operator",
    ) -> Dict[str, Any]:
        """Resume system trading operations and lift pause flags."""
        if isinstance(session, UnitOfWorkPort):
            cfg_repo = session.system_config
            activity_repo = session.activity_logs
        else:
            cfg_repo = SystemConfigRepository(session)
            activity_repo = ActivityLogRepository(session)

        await cfg_repo.set("suspended_symbols", "[]")
        for key in (
            "kill_switch",
            "emergency_kill_active",
            "system_paused",
            "budget_pause",
            "trading_paused",
            "manual_trading_paused",
        ):
            await cfg_repo.set(key, "false")

        await activity_repo.log_activity(
            category="TRADING",
            description="System trading resumed and pause flags cleared",
            actor=actor,
        )
        await session.commit()

        # Ensure physical disk kill switch flag and ESTOP sentinel are removed
        from monika.application.agent.estop import disarm_estop
        from monika.core.paths import get_data_dir

        disarm_estop()
        disk_flag = get_data_dir() / "kill_switch.flag"
        if disk_flag.exists():
            try:
                disk_flag.unlink(missing_ok=True)
                logger.info(f"[TradingService] Removed disk kill switch flag: {disk_flag}")
            except Exception as flag_err:
                logger.error(f"[TradingService] Failed removing disk kill flag: {flag_err}")

        logger.info(f"[TradingService] System trading resumed by '{actor}'")
        return {"status": "RESUMED", "actor": actor}
