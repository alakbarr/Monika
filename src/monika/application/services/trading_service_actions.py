# ==============================================================================
# Package: monika.application.services
# File: trading_service_actions.py
# ==============================================================================

"""
Position close, modification, batch operations, trailing stop overrides,
and emergency kill/pause/resume operations for TradingService.
"""

from __future__ import annotations

import inspect
import logging
import math
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Optional, Sequence, Union

from monika.application.bootstrap import resolve_port
from monika.domain.entities.position import PositionEntity
from monika.domain.ports import UnitOfWorkPort
from monika.domain.ports.repository import (
    ActivityLogRepositoryPort,
    PositionRepositoryPort,
    SystemConfigRepositoryPort,
)
from monika.domain.ports.service_trading_store_port import ServiceTradingStorePort
from monika.domain.risk.position_math import quantize_price, quantize_volume_down
from monika.domain.risk.position_sizing import get_instrument_spec

logger = logging.getLogger("Monika.Application.TradingService")


def PositionRepository(session: Any) -> PositionRepositoryPort:
    from monika.application.services import trading_service as _ts_mod

    return _ts_mod.PositionRepository(session)


def ActivityLogRepository(session: Any) -> ActivityLogRepositoryPort:
    from monika.application.services import trading_service as _ts_mod

    return _ts_mod.ActivityLogRepository(session)


def SystemConfigRepository(session: Any) -> SystemConfigRepositoryPort:
    from monika.application.services import trading_service as _ts_mod

    return _ts_mod.SystemConfigRepository(session)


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
                    except (ValueError, TypeError) as exc:
                        logger.debug("Ignoring invalid closed position PnL %r: %s", res["pnl"], exc)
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


async def close_positions_batch(
    cls,
    session: Union[Any, UnitOfWorkPort],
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
                        except (ValueError, TypeError) as exc:
                            logger.debug("Ignoring invalid batch closed position PnL %r: %s", res["pnl"], exc)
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


async def bulk_breakeven(
    cls,
    session: Union[Any, UnitOfWorkPort],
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
        resolve_port("service_trading_store", ServiceTradingStorePort).record_breakeven_order_logs(
            tx=session,
            entries=[
                {
                    "symbol": getattr(pos, "symbol", symbol or "ALL"),
                    "ticket": pos.ticket,
                    "sl": pos.entry_price,
                    "tp": getattr(pos, "take_profit", None),
                }
                for pos in succeeded_positions
            ],
            actor=actor,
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


async def set_trailing_override(
    cls,
    session: Union[Any, UnitOfWorkPort],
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


async def emergency_kill(
    cls,
    session: Union[Any, UnitOfWorkPort],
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


async def pause_trading(
    cls,
    session: Union[Any, UnitOfWorkPort],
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


async def resume_trading(
    cls,
    session: Union[Any, UnitOfWorkPort],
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
