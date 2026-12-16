# ==============================================================================
# File: infrastructure/brokers/_ibkr_execution_helpers.py
# ==============================================================================

"""Order submission, cancellation, open order/position queries, and account summary helpers for IBKRBrokerAdapter."""

from __future__ import annotations

import asyncio
import math
from typing import Any, Optional


async def submit_order(adapter: Any, order: Any, **kwargs: Any) -> dict[str, Any]:
    """Submit order with fail-closed bracket SL enforcement, lot quantization, and real fill wait."""
    from monika.infrastructure.brokers import ibkr_adapter as _ibkr

    req = _ibkr.normalize_order_request(order)
    allow_unprotected_close = bool(kwargs.pop("_allow_unprotected_close", False))

    if not await adapter.is_connected() or adapter._ib is None:
        return {
            "success": False,
            "ticket": None,
            "price": None,
            "executed_volume": 0.0,
            "slippage_pips": 0.0,
            "error": "IBKR TWS/Gateway disconnected",
        }

    try:
        direction_norm = (req.direction or "").strip().lower()
        if direction_norm not in ("buy", "sell"):
            return {
                "success": False,
                "ticket": None,
                "price": None,
                "executed_volume": 0.0,
                "slippage_pips": 0.0,
                "error": f"Invalid order direction: {req.direction!r}",
            }

        q_volume = _ibkr.quantize_volume_down(req.volume, step=0.01, min_vol=0.01, max_vol=100.0)
        contract = await adapter._qualify_contract(req.symbol)
        contract_size = _ibkr._get_contract_size(req.symbol)
        total_units = round(q_volume * contract_size, 4)
        if total_units <= 0:
            return {
                "success": False,
                "ticket": None,
                "price": None,
                "executed_volume": 0.0,
                "slippage_pips": 0.0,
                "error": f"Computed IBKR quantity <= 0 for {req.symbol} (lots={q_volume})",
            }

        pip_size = _ibkr._get_pip_size(req.symbol)
        digits = 2 if pip_size >= 0.01 else 5

        raw_sl = kwargs.get("sl") if kwargs.get("sl") is not None else req.sl
        raw_tp = kwargs.get("tp") if kwargs.get("tp") is not None else req.tp

        sl_price: float | None = None
        if raw_sl is not None:
            sl_price = _ibkr.quantize_price(float(raw_sl), tick_size=0.0, digits=digits)
        if adapter.require_bracket_sl and not allow_unprotected_close and sl_price is None:
            return {
                "success": False,
                "ticket": None,
                "price": None,
                "executed_volume": 0.0,
                "slippage_pips": 0.0,
                "error": f"Fail-closed: stop_loss required on IBKR entry for {req.symbol} (require_bracket_sl=True)",
            }

        tp_price: float | None = (
            _ibkr.quantize_price(float(raw_tp), tick_size=0.0, digits=digits) if raw_tp is not None else None
        )

        entry_ref = _ibkr._to_positive_float(req.price)
        order_type = (req.order_type or "MARKET").upper()
        if order_type in ("LIMIT", "BUY_LIMIT", "SELL_LIMIT"):
            if entry_ref is None:
                return {
                    "success": False,
                    "ticket": None,
                    "price": None,
                    "executed_volume": 0.0,
                    "slippage_pips": 0.0,
                    "error": f"Limit order requires positive limit price for {req.symbol}",
                }
            ib_order_type = "LMT"
            limit_price = _ibkr.quantize_price(entry_ref, tick_size=0.0, digits=digits)
            stop_price = 0.0
        elif order_type in ("STOP", "BUY_STOP", "SELL_STOP"):
            if entry_ref is None:
                return {
                    "success": False,
                    "ticket": None,
                    "price": None,
                    "executed_volume": 0.0,
                    "slippage_pips": 0.0,
                    "error": f"Stop order requires positive stop price for {req.symbol}",
                }
            ib_order_type = "STP"
            limit_price = 0.0
            stop_price = _ibkr.quantize_price(entry_ref, tick_size=0.0, digits=digits)
        else:
            ib_order_type = "MKT"
            limit_price = 0.0
            stop_price = 0.0

        if sl_price is not None and entry_ref is not None and not allow_unprotected_close:
            if _ibkr.validated_stop_distance(direction_norm, entry_ref, sl_price) is None:
                return {
                    "success": False,
                    "ticket": None,
                    "price": None,
                    "executed_volume": 0.0,
                    "slippage_pips": 0.0,
                    "error": f"Invalid SL {sl_price} vs entry {entry_ref} for {direction_norm} {req.symbol}",
                }

        action = direction_norm.upper()
        close_action = "SELL" if action == "BUY" else "BUY"
        has_children = (sl_price is not None or tp_price is not None) and not allow_unprotected_close

        parent_order = adapter._make_ib_order(
            order_type=ib_order_type,
            action=action,
            quantity=total_units,
            limit_price=limit_price,
            stop_price=stop_price,
            transmit=not has_children,
            order_ref=req.client_order_id or "",
        )
        exp_utc = kwargs.get("expiration_utc") or getattr(order, "expiration_utc", None)
        if exp_utc is not None and ib_order_type in ("LMT", "STP"):
            parent_order.tif = "GTD"
            parent_order.goodTillDate = (
                exp_utc.strftime("%Y%m%d %H:%M:%S UTC") if hasattr(exp_utc, "strftime") else str(exp_utc)
            )
        parent_trade = adapter._ib.placeOrder(contract, parent_order)
        parent_id = int(getattr(parent_trade.order, "orderId", 0) or 0)
        bracket_ids: list[int] = [parent_id] if parent_id > 0 else []

        if has_children:
            if parent_id <= 0:
                raise RuntimeError("IBKR parent order did not yield a valid orderId before bracket attachment")
            oca_group = f"monika_oca_{parent_id}"
            children_specs: list[tuple[str, float, float]] = []
            if tp_price is not None:
                children_specs.append(("LMT", tp_price, 0.0))
            if sl_price is not None:
                children_specs.append(("STP", 0.0, sl_price))

            for idx, (child_type, child_lmt, child_stp) in enumerate(children_specs):
                is_last = idx == (len(children_specs) - 1)
                child_order = adapter._make_ib_order(
                    order_type=child_type,
                    action=close_action,
                    quantity=total_units,
                    limit_price=child_lmt,
                    stop_price=child_stp,
                    transmit=is_last,
                    parent_id=parent_id,
                    oca_group=oca_group,
                    order_ref=f"{req.client_order_id}:{child_type}" if req.client_order_id else "",
                )
                child_trade = adapter._ib.placeOrder(contract, child_order)
                cid = int(getattr(child_trade.order, "orderId", 0) or 0)
                if cid > 0:
                    bracket_ids.append(cid)

        try:
            async with asyncio.timeout(adapter.fill_wait_timeout_seconds):
                while True:
                    os_obj = getattr(parent_trade, "orderStatus", None)
                    status_str = str(getattr(os_obj, "status", "") or "")
                    is_done = bool(parent_trade.isDone()) if hasattr(parent_trade, "isDone") else False
                    if is_done or status_str in _ibkr._TERMINAL_ORDER_STATUSES:
                        break
                    if ib_order_type in ("LMT", "STP") and status_str in _ibkr._ACCEPTED_PENDING_STATUSES:
                        break
                    await asyncio.sleep(0.05)
        except TimeoutError:
            os_obj = getattr(parent_trade, "orderStatus", None)
            status_str = str(getattr(os_obj, "status", "") or "PendingSubmit")
            filled_units = float(getattr(os_obj, "filled", 0.0) or 0.0)
            filled_lots = round(filled_units / contract_size, 4) if contract_size > 0 else 0.0
            avg_price = float(getattr(os_obj, "avgFillPrice", 0.0) or 0.0)
            if filled_lots <= 0.0:
                return {
                    "success": False,
                    "status": "AMBIGUOUS_RECONCILE_REQUIRED",
                    "ticket": int(getattr(parent_trade.order, "permId", 0) or parent_id or 0) or None,
                    "price": avg_price if avg_price > 0 else None,
                    "executed_volume": 0.0,
                    "slippage_pips": 0.0,
                    "bracket_order_ids": bracket_ids,
                    "error": f"IBKR fill wait timed out after {adapter.fill_wait_timeout_seconds}s (status={status_str})",
                }

        os_obj = getattr(parent_trade, "orderStatus", None)
        status_str = str(getattr(os_obj, "status", "") or "Submitted")
        perm_id = int(getattr(parent_trade.order, "permId", 0) or 0)
        ticket = perm_id if perm_id > 0 else parent_id
        filled_units = float(getattr(os_obj, "filled", 0.0) or 0.0)
        executed_lots = round(filled_units / contract_size, 4) if filled_units > 0 and contract_size > 0 else 0.0
        if status_str in ("Cancelled", "ApiCancelled", "Inactive"):
            return {
                "success": False,
                "ticket": ticket or None,
                "price": None,
                "executed_volume": executed_lots,
                "slippage_pips": 0.0,
                "status": status_str,
                "bracket_order_ids": bracket_ids,
                "error": f"IBKR order terminated with status={status_str}",
            }

        raw_avg = float(getattr(os_obj, "avgFillPrice", 0.0) or 0.0)
        fill_price = raw_avg if raw_avg > 0.0 else entry_ref
        slippage_pips = 0.0
        if fill_price and entry_ref and pip_size > 0:
            raw_diff = (fill_price - entry_ref) if action == "BUY" else (entry_ref - fill_price)
            slippage_pips = round(raw_diff / pip_size, 2)

        return {
            "success": True,
            "ticket": ticket,
            "price": fill_price,
            "executed_volume": executed_lots
            if (ib_order_type == "MKT" or (status_str in _ibkr._ACCEPTED_PENDING_STATUSES and executed_lots == 0.0))
            else (executed_lots or q_volume),
            "slippage_pips": slippage_pips,
            "status": "pending"
            if (
                ib_order_type in ("LMT", "STP")
                and status_str in _ibkr._ACCEPTED_PENDING_STATUSES
                and executed_lots == 0.0
            )
            else status_str,
            "bracket_order_ids": bracket_ids,
            "error": None,
        }
    except Exception as e:
        _ibkr.logger.error("[IBKR] Order submission failed: %s", e)
        return {
            "success": False,
            "ticket": None,
            "price": None,
            "executed_volume": 0.0,
            "slippage_pips": 0.0,
            "error": str(e),
        }


async def modify_pending_order(
    adapter: Any,
    ticket_or_id: Any,
    *,
    price: Optional[float] = None,
    sl: Optional[float] = None,
    tp: Optional[float] = None,
    expiration_utc: Optional[Any] = None,
) -> dict[str, Any]:
    """Modify price, expiration, or child SL/TP brackets on an open IBKR pending order."""
    from monika.infrastructure.brokers import ibkr_adapter as _ibkr

    if not await adapter.is_connected() or adapter._ib is None:
        return {"success": False, "error": "IBKR disconnected"}
    try:
        target_key = str(ticket_or_id).strip()
        target_int: int | None = int(target_key) if target_key.lstrip("-").isdigit() else None
        parent_trade = None
        for trade in adapter._ib.openTrades():
            ord_obj = getattr(trade, "order", None)
            if ord_obj is None:
                continue
            oid = getattr(ord_obj, "orderId", None)
            pid = getattr(ord_obj, "permId", None)
            ref = str(getattr(ord_obj, "orderRef", "") or "")
            if (target_int is not None and (oid == target_int or pid == target_int)) or (ref and ref == target_key):
                parent_trade = trade
                break
        if parent_trade is None:
            return {"success": False, "error": f"IBKR pending order {ticket_or_id} not found"}

        p_ord = parent_trade.order
        if price is not None:
            otype = str(getattr(p_ord, "orderType", "") or "").upper()
            if otype == "STP":
                p_ord.auxPrice = float(price)
            else:
                p_ord.lmtPrice = float(price)
        if expiration_utc is not None:
            p_ord.tif = "GTD"
            p_ord.goodTillDate = (
                expiration_utc.strftime("%Y%m%d %H:%M:%S UTC")
                if hasattr(expiration_utc, "strftime")
                else str(expiration_utc)
            )
        adapter._ib.placeOrder(parent_trade.contract, p_ord)

        parent_ref = str(getattr(p_ord, "orderRef", "") or "")
        parent_oid = getattr(p_ord, "orderId", None)
        for child_trade in adapter._ib.openTrades():
            c_ord = getattr(child_trade, "order", None)
            if c_ord is None or c_ord is p_ord:
                continue
            c_ref = str(getattr(c_ord, "orderRef", "") or "")
            is_child = getattr(c_ord, "parentId", None) == parent_oid or (
                parent_ref and c_ref.startswith(f"{parent_ref}:")
            )
            if not is_child:
                continue
            c_type = str(getattr(c_ord, "orderType", "") or "").upper()
            if sl is not None and c_type == "STP":
                c_ord.auxPrice = float(sl)
                adapter._ib.placeOrder(child_trade.contract, c_ord)
            elif tp is not None and c_type == "LMT":
                c_ord.lmtPrice = float(tp)
                adapter._ib.placeOrder(child_trade.contract, c_ord)

        return {
            "success": True,
            "ticket": int(getattr(p_ord, "permId", 0) or parent_oid or 0) or ticket_or_id,
            "price": price,
            "sl": sl,
            "tp": tp,
        }
    except Exception as e:
        _ibkr.logger.error("[IBKR] Modify pending order failed for %s: %s", ticket_or_id, e)
        return {"success": False, "error": str(e)}


async def cancel_order(adapter: Any, client_order_id: str) -> bool:
    """Cancel an active order by numeric orderId/permId or client_order_id orderRef."""
    from monika.infrastructure.brokers import ibkr_adapter as _ibkr

    if not await adapter.is_connected() or adapter._ib is None:
        return False
    try:
        target_key = str(client_order_id).strip()
        target_int: int | None = int(target_key) if target_key.lstrip("-").isdigit() else None
        for trade in adapter._ib.openTrades():
            ord_obj = getattr(trade, "order", None)
            if ord_obj is None:
                continue
            oid = getattr(ord_obj, "orderId", None)
            pid = getattr(ord_obj, "permId", None)
            ref = str(getattr(ord_obj, "orderRef", "") or "")
            if (target_int is not None and (oid == target_int or pid == target_int)) or (ref and ref == target_key):
                adapter._ib.cancelOrder(ord_obj)
                return True
        return False
    except Exception as e:
        _ibkr.logger.error("[IBKR] Cancel order failed for %s: %s", client_order_id, e)
        return False


async def get_orders(adapter: Any, symbol: Optional[str] = None) -> list[dict[str, Any]]:
    """Return list of active pending orders."""
    from monika.core.exceptions import BrokerQueryError
    from monika.infrastructure.brokers import ibkr_adapter as _ibkr

    if not await adapter.is_connected() or adapter._ib is None:
        raise BrokerQueryError("[IBKR] Cannot fetch orders: adapter disconnected")
    try:
        orders: list[dict[str, Any]] = []
        target_clean = _ibkr.strip_broker_affixes(symbol).upper() if symbol else None
        for t in adapter._ib.openTrades():
            sec = str(getattr(t.contract, "symbol", "") or "")
            if target_clean and _ibkr.strip_broker_affixes(sec).upper() != target_clean:
                continue
            ord_obj = t.order
            os_obj = getattr(t, "orderStatus", None)
            orders.append(
                {
                    "ticket": int(getattr(ord_obj, "permId", 0) or getattr(ord_obj, "orderId", 0) or 0),
                    "order_id": int(getattr(ord_obj, "orderId", 0) or 0),
                    "client_order_id": str(getattr(ord_obj, "orderRef", "") or ""),
                    "symbol": sec,
                    "type": str(getattr(ord_obj, "action", "") or ""),
                    "order_type": str(getattr(ord_obj, "orderType", "") or ""),
                    "volume": float(getattr(ord_obj, "totalQuantity", 0.0) or 0.0),
                    "price": float(getattr(ord_obj, "lmtPrice", 0.0) or getattr(ord_obj, "auxPrice", 0.0) or 0.0),
                    "status": str(getattr(os_obj, "status", "") or ""),
                }
            )
        return orders
    except Exception as e:
        _ibkr.logger.error("[IBKR] Error fetching orders: %s", e)
        raise BrokerQueryError(f"[IBKR] Error fetching orders: {e}") from e


async def get_positions(adapter: Any) -> list[dict[str, Any]]:
    """Return open positions with cross-process deterministic positive tickets."""
    from monika.core.exceptions import BrokerQueryError
    from monika.infrastructure.brokers import ibkr_adapter as _ibkr

    if not await adapter.is_connected() or adapter._ib is None:
        raise BrokerQueryError("[IBKR] Cannot fetch positions: adapter disconnected")
    try:
        positions: list[dict[str, Any]] = []
        for p in adapter._ib.positions():
            sym = str(getattr(p.contract, "symbol", "") or "")
            sec_type = str(getattr(p.contract, "secType", "") or "")
            con_id = getattr(p.contract, "conId", None)
            raw_pos = float(getattr(p, "position", 0.0) or 0.0)
            if raw_pos == 0.0:
                continue
            try:
                c_size = _ibkr._get_contract_size(sym)
            except ValueError:
                c_size = 1.0
            vol_lots = round(abs(raw_pos) / c_size, 4) if c_size > 0 else abs(raw_pos)
            account_str = str(getattr(p, "account", "") or "")
            ticket = _ibkr._deterministic_position_ticket(account_str, con_id, sym, sec_type)
            positions.append(
                {
                    "ticket": ticket,
                    "con_id": con_id,
                    "symbol": sym,
                    "type": "BUY" if raw_pos > 0 else "SELL",
                    "direction": "buy" if raw_pos > 0 else "sell",
                    "volume": vol_lots,
                    "units": abs(raw_pos),
                    "price_open": float(getattr(p, "avgCost", 0.0) or 0.0),
                    "account": account_str,
                }
            )
        return positions
    except Exception as e:
        _ibkr.logger.error("[IBKR] Error fetching positions: %s", e)
        raise BrokerQueryError(f"[IBKR] Error fetching positions: {e}") from e


async def get_account_info(adapter: Any) -> dict[str, Any]:
    """Raise BrokerQueryError when disconnected or account summary retrieval fails."""
    from monika.core.exceptions import BrokerQueryError
    from monika.infrastructure.brokers import ibkr_adapter as _ibkr

    if not await adapter.is_connected() or adapter._ib is None:
        raise BrokerQueryError("[IBKR] Cannot read account info: adapter disconnected")
    try:
        summary = adapter._ib.accountSummary()
        acc_dict: dict[str, float] = {}
        for item in summary:
            try:
                val = float(item.value)
            except TypeError, ValueError:
                continue
            if math.isfinite(val):
                acc_dict[str(item.tag)] = val

        equity = acc_dict.get("NetLiquidation", 0.0)
        balance = acc_dict.get("TotalCashValue", equity)
        margin = acc_dict.get("InitMarginReq", 0.0)
        free_margin = acc_dict.get("AvailableFunds", max(0.0, equity - margin))
        gross_pos = acc_dict.get("GrossPositionValue")
        leverage: float | None = round(abs(gross_pos) / equity, 4) if gross_pos is not None and equity > 0.0 else None

        return {
            "balance": balance,
            "equity": equity,
            "margin": margin,
            "free_margin": free_margin,
            "leverage": leverage,
            "connected": True,
            "broker": "Interactive Brokers",
        }
    except Exception as e:
        _ibkr.logger.error("[IBKR] Error reading account info: %s", e)
        raise BrokerQueryError(f"[IBKR] Error reading account info: {e}") from e


async def close_position(adapter: Any, ticket: int, lots: Optional[float] = None) -> dict[str, Any]:
    """Close an open position by submitting a reduce-only opposite market order."""
    from monika.infrastructure.brokers import ibkr_adapter as _ibkr

    positions = await adapter.get_positions()
    target = next((p for p in positions if p.get("ticket") == ticket), None)
    if not target:
        return {
            "success": False,
            "ticket": ticket,
            "price": None,
            "pnl": 0.0,
            "error": f"Position {ticket} not found",
        }

    opposite_dir = "SELL" if target["type"] == "BUY" else "BUY"
    close_vol = min(float(lots), float(target["volume"])) if lots is not None else float(target["volume"])
    order = _ibkr.OrderRequest(
        symbol=target["symbol"],
        direction=opposite_dir,
        volume=close_vol,
        order_type="MARKET",
        comment=f"Close {ticket}",
    )
    res = await adapter.submit_order(order, _allow_unprotected_close=True)
    return {
        "success": bool(res.get("success", False)),
        "ticket": ticket,
        "close_ticket": res.get("ticket"),
        "price": res.get("price"),
        "pnl": 0.0,
        "error": res.get("error"),
    }
