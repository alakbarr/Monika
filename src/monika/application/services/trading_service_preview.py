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
import inspect
import logging
import math
import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Mapping, Optional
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
    order_type: str = "market"
    expiration_utc: Optional[str] = None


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


def normalize_manual_order_type(
    order_type: Optional[str],
    action: Optional[str] = None,
    *,
    allow_wait: bool = False,
) -> tuple[str, str]:
    """Normalize manual order_type and side into canonical ``(order_type, BUY|SELL)``."""
    raw_type = (order_type or "").strip().lower()
    raw_act = (action or "").strip().upper()
    if raw_type in ("", "market"):
        if raw_act not in ("BUY", "SELL"):
            if allow_wait and raw_act:
                return "market", raw_act
            raise ValueError(f"Invalid direction '{action}' for market order")
        return "market", raw_act
    if raw_type in ("buy", "sell"):
        return "market", raw_type.upper()
    if raw_type in ("buy_limit", "buy_stop"):
        return raw_type, "BUY"
    if raw_type in ("sell_limit", "sell_stop"):
        return raw_type, "SELL"
    if raw_type in ("limit", "stop"):
        if raw_act not in ("BUY", "SELL"):
            raise ValueError(f"Explicit buy/sell direction required for order_type='{raw_type}'")
        return f"{raw_act.lower()}_{raw_type}", raw_act
    raise ValueError(f"Unsupported manual order_type: '{order_type}'")


def parse_expiration_utc(raw_expiration: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 expiration timestamp to timezone-aware UTC datetime, failing closed."""
    if raw_expiration is None or not str(raw_expiration).strip():
        return None
    text = str(raw_expiration).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as err:
        raise ValueError(f"Invalid expiration_utc timestamp '{raw_expiration}': {err}") from err
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    if dt <= datetime.now(timezone.utc):
        raise ValueError("Pending order expiration_utc must be strictly in the future (UTC).")
    return dt


def validate_pending_geometry(
    *,
    order_type: str,
    direction: str,
    trigger_price: float,
    stop_loss: Optional[float],
    take_profit: Optional[float] = None,
    market_quote: Optional[Mapping[str, Any]] = None,
    expiration_utc: Optional[str] = None,
) -> tuple[Optional[datetime], Optional[str]]:
    """Validate pending trigger, bracket geometry, market-side placement, and GTD expiration."""
    try:
        exp_dt = parse_expiration_utc(expiration_utc)
    except ValueError as err:
        return None, str(err)

    norm_otype, norm_dir = normalize_manual_order_type(order_type, direction)
    if not math.isfinite(float(trigger_price)) or float(trigger_price) <= 0.0:
        return exp_dt, f"Trigger price must be finite and > 0 (got {trigger_price!r})."
    if stop_loss is None or not math.isfinite(float(stop_loss)) or float(stop_loss) <= 0.0:
        return exp_dt, "Order requires a strictly positive stop_loss for risk protection."

    tp_val = (
        0.0
        if (take_profit is None or not math.isfinite(float(take_profit)) or float(take_profit) <= 0.0)
        else float(take_profit)
    )
    if norm_dir == "BUY":
        if float(stop_loss) >= float(trigger_price):
            return exp_dt, f"BUY geometry violation: SL ({stop_loss}) must be < Entry ({trigger_price})"
        if tp_val > 0.0 and tp_val <= float(trigger_price):
            return exp_dt, f"BUY geometry violation: TP ({tp_val}) must be > Entry ({trigger_price})"
    else:
        if float(stop_loss) <= float(trigger_price):
            return exp_dt, f"SELL geometry violation: SL ({stop_loss}) must be > Entry ({trigger_price})"
        if tp_val > 0.0 and tp_val >= float(trigger_price):
            return exp_dt, f"SELL geometry violation: TP ({tp_val}) must be < Entry ({trigger_price})"

    if norm_otype != "market" and isinstance(market_quote, Mapping):
        raw_bid = market_quote.get("bid")
        raw_ask = market_quote.get("ask")
        bid = float(raw_bid) if raw_bid is not None and math.isfinite(float(raw_bid)) and float(raw_bid) > 0.0 else None
        ask = float(raw_ask) if raw_ask is not None and math.isfinite(float(raw_ask)) and float(raw_ask) > 0.0 else None
        if norm_otype == "buy_limit" and ask is not None and float(trigger_price) >= ask:
            return exp_dt, f"BUY_LIMIT trigger ({trigger_price}) must sit below current Ask ({ask})."
        if norm_otype == "sell_limit" and bid is not None and float(trigger_price) <= bid:
            return exp_dt, f"SELL_LIMIT trigger ({trigger_price}) must sit above current Bid ({bid})."
        if norm_otype == "buy_stop" and ask is not None and float(trigger_price) <= ask:
            return exp_dt, f"BUY_STOP trigger ({trigger_price}) must sit above current Ask ({ask})."
        if norm_otype == "sell_stop" and bid is not None and float(trigger_price) >= bid:
            return exp_dt, f"SELL_STOP trigger ({trigger_price}) must sit below current Bid ({bid})."

    return exp_dt, None


def _build_token_components(
    symbol: str,
    action: str,
    volume: float,
    expires_at: float,
    price: Optional[float],
    stop_loss: Optional[float],
    take_profit: Optional[float],
    order_type: str = "market",
    expiration_utc: Optional[str] = None,
) -> list[str]:
    norm_otype, norm_act = normalize_manual_order_type(order_type, action, allow_wait=True)
    components = [
        symbol,
        norm_act,
        str(volume),
        str(expires_at),
        "" if price is None else str(price),
        "" if stop_loss is None else str(stop_loss),
        "" if take_profit is None else str(take_profit),
    ]
    if norm_otype != "market" or expiration_utc is not None:
        components.extend([norm_otype, "" if expiration_utc is None else str(expiration_utc)])
    return components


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
    order_type: str = "market",
    expiration_utc: Optional[str] = None,
) -> str:
    """Generate HMAC-SHA256 signature bound to order parameters (including order_type & GTD expiration)."""
    components = _build_token_components(
        symbol,
        action,
        volume,
        expires_at,
        price,
        stop_loss,
        take_profit,
        order_type=order_type,
        expiration_utc=expiration_utc,
    )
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
    order_type: str = "market",
    expiration_utc: Optional[str] = None,
) -> bool:
    """Verify validity, non-expiration, and cryptographic parameter integrity of confirmation token."""
    if time.time() > expires_at:
        return False
    try:
        key = cls._get_signing_key(is_live=is_live)
        components = _build_token_components(
            symbol,
            action,
            volume,
            expires_at,
            price,
            stop_loss,
            take_profit,
            order_type=order_type,
            expiration_utc=expiration_utc,
        )
    except ValueError:
        return False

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
    order_type: str = "market",
    expiration_utc: Optional[str] = None,
    exclude_order_id: Optional[str] = None,
) -> OrderPreviewResult:
    """
    Calculate margin requirements, Decimal risk/reward ratios, RiskGate check, and
    generate a signed preview confirmation token with a 60-second TTL.
    """
    sym = symbol.strip().upper().replace("/", "")
    norm_otype, act = normalize_manual_order_type(order_type, action, allow_wait=True)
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
                except (TypeError, ValueError) as exc:
                    logger.debug("Ignoring invalid risk.account_leverage %r: %s", cfg_lev, exc)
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
    live_quote: Optional[dict[str, Any]] = None
    if norm_otype != "market" and broker_adapter is not None:
        quote_fn = getattr(broker_adapter, "get_current_price", None) or getattr(broker_adapter, "get_tick", None)
        if callable(quote_fn):
            try:
                async with asyncio.timeout(3.0):
                    raw_q = quote_fn(sym)
                    q_res = await raw_q if inspect.isawaitable(raw_q) else raw_q
                if isinstance(q_res, Mapping):
                    live_quote = dict(q_res)
            except Exception:
                live_quote = None

    exp_dt: Optional[datetime] = None
    geom_err: Optional[str] = None
    if norm_otype != "market":
        exp_dt, geom_err = validate_pending_geometry(
            order_type=norm_otype,
            direction=act,
            trigger_price=float(entry_price),
            stop_loss=stop_loss,
            take_profit=take_profit,
            market_quote=live_quote,
            expiration_utc=expiration_utc,
        )
    elif expiration_utc is not None:
        exp_dt = parse_expiration_utc(expiration_utc)
    canonical_exp = exp_dt.isoformat() if exp_dt is not None else expiration_utc

    if risk_gate is not None:
        if geom_err is not None:
            gate_allowed = False
            gate_reason = geom_err
        else:
            try:
                prop_dir = "BUY" if act == "BUY" else ("SELL" if act == "SELL" else "WAIT")
                tp_val = 0.0 if (take_profit is None or take_profit <= 0.0) else float(take_profit)
                p_meta: dict[str, Any] = {
                    "source": "TradingService.preview_manual_order",
                    "manual_operator": True,
                    "order_type": norm_otype,
                    "manual_pending": norm_otype != "market",
                    "decision_source": "manual",
                }
                if exclude_order_id:
                    p_meta["exclude_order_id"] = exclude_order_id
                proposal = TradeProposal(
                    symbol=sym,
                    direction=prop_dir,
                    entry_price=float(entry_price),
                    stop_loss=0.0 if (stop_loss is None or stop_loss <= 0.0) else float(stop_loss),
                    take_profit=tp_val,
                    lot_size=quant_vol,
                    allow_open_tp=(tp_val == 0.0),
                    metadata=p_meta,
                )
                resolved_eq: Optional[float] = None
                if is_paper:
                    from monika.core.config.settings import get_paper_trading_config

                    pt_cfg = get_paper_trading_config(getattr(risk_gate, "settings", None))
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
        order_type=norm_otype,
        expiration_utc=canonical_exp,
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
        order_type=norm_otype,
        expiration_utc=canonical_exp,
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
