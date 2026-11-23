# ==============================================================================
# Package: monika.application.services
# File: trading_service_preview.py
# ==============================================================================

"""
Order preview calculation, token HMAC signing/verification, and concurrency lock
helpers for TradingService.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import math
import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional
from weakref import WeakKeyDictionary

from monika.application.bootstrap import resolve_port
from monika.domain.ports.service_trading_store_port import ServiceTradingStorePort
from monika.domain.risk.position_math import quantize_volume_down
from monika.domain.risk.position_sizing import get_instrument_spec
from monika.domain.risk.trade_proposal import TradeProposal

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


def _get_signing_key(cls, is_live: bool = False) -> bytes:
    secret = os.environ.get("MONIKA_ORDER_SIGNING_SECRET")
    if not secret:
        if is_live:
            raise ValueError("MONIKA_ORDER_SIGNING_SECRET must be configured for live order execution.")
        if cls._ephemeral_secret is None:
            cls._ephemeral_secret = secrets.token_bytes(32)
        return cls._ephemeral_secret
    return secret.encode("utf-8")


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


async def _resolve_latest_analysis(session: Any, symbol: str) -> Any:
    if session is None or not hasattr(session, "execute"):
        return None
    return await resolve_port("service_trading_store", ServiceTradingStorePort).get_latest_analysis_for_symbol(
        symbol,
        tx=session,
    )


async def preview_manual_order(
    cls,
    session: Any,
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
                    raw_eq = acc_info.get("equity") if isinstance(acc_info, dict) else getattr(acc_info, "equity", None)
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


async def execute_live_broker_order(
    *,
    session: Any,
    pos_repo: Any,
    activity_repo: Any,
    broker_adapter: Any,
    sym: str,
    act: str,
    volume: float,
    entry_price: float,
    stop_loss: Optional[float],
    take_profit: Optional[float],
    actor: str,
    now: datetime,
) -> TradeExecutionResult:
    """Execute live order through broker_adapter with strict fail-closed assertions."""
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
                return TradeExecutionResult(success=False, symbol=sym, action=act, volume=volume, error_message=err_msg)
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
                    getattr(live_res, "comment", None) or getattr(live_res, "error", None) or "Broker order rejected"
                )
                return TradeExecutionResult(success=False, symbol=sym, action=act, volume=volume, error_message=err_msg)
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
