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

import logging
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence, Union

from monika.application.bootstrap import resolve_port
from monika.application.services.trading_service_actions import (
    bulk_breakeven as _act_bulk_breakeven,
    close_position as _act_close_position,
    close_positions_batch as _act_close_positions_batch,
    emergency_kill as _act_emergency_kill,
    modify_position as _act_modify_position,
    pause_trading as _act_pause_trading,
    resume_trading as _act_resume_trading,
    set_trailing_override as _act_set_trailing_override,
)
from monika.application.services.trading_service_pending import submit_manual_pending_order
from monika.application.services.trading_service_preview import (
    OrderPreviewResult,
    TradeExecutionResult,
    _get_signing_key as _prev_get_signing_key,
    _LoopBoundOrderLock,
    _resolve_latest_analysis as _prev_resolve_latest_analysis,
    generate_preview_token as _prev_generate_preview_token,
    normalize_manual_order_type,
    parse_expiration_utc,
    preview_manual_order as _prev_preview_manual_order,
    verify_preview_token as _prev_verify_preview_token,
)
from monika.domain.entities.position import PositionEntity
from monika.domain.ports import UnitOfWorkPort
from monika.domain.ports.repository import (
    ActivityLogRepositoryPort,
    PositionRepositoryPort,
    SystemConfigRepositoryPort,
)
from monika.domain.ports.service_trading_store_port import ServiceTradingStorePort
from monika.domain.risk.position_math import quantize_volume_down
from monika.domain.risk.position_sizing import get_instrument_spec

logger = logging.getLogger("Monika.Application.TradingService")


def PositionRepository(session: Any) -> PositionRepositoryPort:
    return resolve_port("service_trading_store", ServiceTradingStorePort).resolve_position_store(session)


def ActivityLogRepository(session: Any) -> ActivityLogRepositoryPort:
    return resolve_port("service_trading_store", ServiceTradingStorePort).resolve_activity_store(session)


def SystemConfigRepository(session: Any) -> SystemConfigRepositoryPort:
    return resolve_port("service_trading_store", ServiceTradingStorePort).resolve_config_store(session)


class TradingService:
    """Canonical Application Service orchestrating order placement and safety."""

    _order_lock: _LoopBoundOrderLock = _LoopBoundOrderLock()
    _sim_ticket_guard = threading.Lock()
    _sim_ticket_seq: int = 0
    _ephemeral_secret: Optional[bytes] = None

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

    @classmethod
    def _get_signing_key(cls, is_live: bool = False) -> bytes:
        return _prev_get_signing_key(cls, is_live=is_live)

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
        order_type: str = "market",
        expiration_utc: Optional[str] = None,
    ) -> str:
        """Generate HMAC-SHA256 signature bound to full order parameters."""
        return _prev_generate_preview_token(
            cls,
            symbol=symbol,
            action=action,
            volume=volume,
            expires_at=expires_at,
            price=price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            is_live=is_live,
            order_type=order_type,
            expiration_utc=expiration_utc,
        )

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
        order_type: str = "market",
        expiration_utc: Optional[str] = None,
    ) -> bool:
        """Verify validity, non-expiration, and full cryptographic integrity of confirmation token."""
        return _prev_verify_preview_token(
            cls,
            token=token,
            symbol=symbol,
            action=action,
            volume=volume,
            expires_at=expires_at,
            is_live=is_live,
            price=price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            order_type=order_type,
            expiration_utc=expiration_utc,
        )

    @staticmethod
    async def _resolve_latest_analysis(session: Any, symbol: str) -> Any:
        return await _prev_resolve_latest_analysis(session, symbol)

    @classmethod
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
        return await _prev_preview_manual_order(
            cls,
            session=session,
            symbol=symbol,
            action=action,
            volume=volume,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            is_paper=is_paper,
            broker_adapter=broker_adapter,
            risk_gate=risk_gate,
            order_type=order_type,
            expiration_utc=expiration_utc,
            exclude_order_id=exclude_order_id,
        )

    @classmethod
    async def submit_order(
        cls,
        session: Any,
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
        order_type: str = "market",
        expiration_utc: Optional[str] = None,
    ) -> TradeExecutionResult:
        """
        Execute an order after verifying pre-trade confirmation token, Decimal ROUND_DOWN
        volume quantization, and Mechanical Fortress RiskGate parameters.
        """
        sym = symbol.strip().upper().replace("/", "")
        try:
            norm_otype, act = normalize_manual_order_type(order_type, action)
        except ValueError as type_err:
            return TradeExecutionResult(
                success=False,
                symbol=sym,
                action=(action or "").strip().upper(),
                volume=volume,
                is_paper=is_paper,
                error_message=f"Rejected: {type_err}",
            )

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
                token_valid = bool(preview_token and token_expires_at) and cls.verify_preview_token(
                    preview_token or "",
                    sym,
                    act,
                    volume,
                    token_expires_at or 0.0,
                    is_live=not is_paper,
                    price=entry_price,
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                    order_type=norm_otype,
                    expiration_utc=expiration_utc,
                )
                if not token_valid and expiration_utc is not None and preview_token and token_expires_at:
                    try:
                        parsed_exp = parse_expiration_utc(expiration_utc)
                        if parsed_exp is not None:
                            token_valid = cls.verify_preview_token(
                                preview_token,
                                sym,
                                act,
                                volume,
                                token_expires_at,
                                is_live=not is_paper,
                                price=entry_price,
                                stop_loss=stop_loss,
                                take_profit=take_profit,
                                order_type=norm_otype,
                                expiration_utc=parsed_exp.isoformat(),
                            )
                    except ValueError:
                        token_valid = False
                if not token_valid:
                    return TradeExecutionResult(
                        success=False,
                        symbol=sym,
                        action=act,
                        volume=volume,
                        error_message="Invalid or expired pre-trade confirmation token.",
                    )

            # 3b. Manual pending orders (buy_limit / sell_limit / buy_stop / sell_stop)
            if norm_otype != "market":
                latest_analysis = await cls._resolve_latest_analysis(session, sym)
                return await submit_manual_pending_order(
                    session=session,
                    sym=sym,
                    act=act,
                    norm_otype=norm_otype,
                    volume=volume,
                    trigger_price=entry_price,
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                    expiration_utc=expiration_utc,
                    is_paper=is_paper,
                    actor=actor,
                    broker_adapter=broker_adapter,
                    risk_gate=risk_gate,
                    latest_analysis=latest_analysis,
                    next_ticket_fn=cls._next_sim_ticket,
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
            else:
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
                    from monika.core.config.settings import get_paper_trading_config

                    pt_cfg = get_paper_trading_config(getattr(rg, "settings", None))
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
                from monika.application.services.trading_service_preview import execute_live_broker_order

                return await execute_live_broker_order(
                    session=session,
                    pos_repo=pos_repo,
                    activity_repo=activity_repo,
                    broker_adapter=broker_adapter,
                    sym=sym,
                    act=act,
                    volume=volume,
                    entry_price=entry_price,
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                    actor=actor,
                    now=now,
                )

    @classmethod
    async def close_position(
        cls,
        session: Union[Any, UnitOfWorkPort],
        ticket: int,
        reason: str = "manual_close",
        actor: str = "operator",
        broker_adapter: Any = None,
        pnl: Optional[float] = None,
        volume: Optional[float] = None,
    ) -> bool:
        return await _act_close_position(
            cls,
            session=session,
            ticket=ticket,
            reason=reason,
            actor=actor,
            broker_adapter=broker_adapter,
            pnl=pnl,
            volume=volume,
        )

    @classmethod
    async def modify_position(
        cls,
        session: Union[Any, UnitOfWorkPort],
        ticket: int,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        actor: str = "operator",
        broker_adapter: Any = None,
        allow_sl_widen: bool = False,
    ) -> bool:
        return await _act_modify_position(
            cls,
            session=session,
            ticket=ticket,
            sl=sl,
            tp=tp,
            actor=actor,
            broker_adapter=broker_adapter,
            allow_sl_widen=allow_sl_widen,
        )

    @classmethod
    async def close_positions_batch(
        cls,
        session: Union[Any, UnitOfWorkPort],
        tickets: Sequence[int],
        reason: str = "Batch close",
        actor: str = "operator",
        broker_adapter: Any = None,
    ) -> Dict[str, Any]:
        return await _act_close_positions_batch(
            cls,
            session=session,
            tickets=tickets,
            reason=reason,
            actor=actor,
            broker_adapter=broker_adapter,
        )

    @classmethod
    async def bulk_breakeven(
        cls,
        session: Union[Any, UnitOfWorkPort],
        symbol: Optional[str] = None,
        actor: str = "operator",
        broker_adapter: Any = None,
    ) -> Dict[str, Any]:
        return await _act_bulk_breakeven(
            cls,
            session=session,
            symbol=symbol,
            actor=actor,
            broker_adapter=broker_adapter,
        )

    @classmethod
    async def set_trailing_override(
        cls,
        session: Union[Any, UnitOfWorkPort],
        ticket: int,
        override_data: Optional[Dict[str, Any]] = None,
        reset_to_default: bool = False,
        actor: str = "operator",
    ) -> Optional[PositionEntity]:
        return await _act_set_trailing_override(
            cls,
            session=session,
            ticket=ticket,
            override_data=override_data,
            reset_to_default=reset_to_default,
            actor=actor,
        )

    @classmethod
    async def emergency_kill(
        cls,
        session: Union[Any, UnitOfWorkPort],
        reason: str = "Emergency stop requested",
        actor: str = "operator",
    ) -> Dict[str, Any]:
        return await _act_emergency_kill(cls, session=session, reason=reason, actor=actor)

    @classmethod
    async def pause_trading(
        cls,
        session: Union[Any, UnitOfWorkPort],
        reason: str = "Trading paused",
        actor: str = "operator",
    ) -> Dict[str, Any]:
        return await _act_pause_trading(cls, session=session, reason=reason, actor=actor)

    @classmethod
    async def resume_trading(
        cls,
        session: Union[Any, UnitOfWorkPort],
        actor: str = "operator",
    ) -> Dict[str, Any]:
        return await _act_resume_trading(cls, session=session, actor=actor)
