"""Deterministic MT5 pre-submit snapshot, filling negotiation, and post-submit reconciliation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import time
from typing import Any, Awaitable, Callable, Optional

from .constants import logger

_AI_MAGIC_NUMBER = 20250101
_VALID_CHECK_RETCODES = (0, 10008, 10009)
_BUY_PENDING_AND_MARKET_TYPES = (0, 2, 4, 6)
_SELL_PENDING_AND_MARKET_TYPES = (1, 3, 5, 7)


@dataclass(frozen=True, slots=True)
class PreSubmitSnapshot:
    """Point-in-time ticket set and broker tick clock recorded immediately before order_send."""

    pre_pos_tickets: frozenset[int]
    pre_order_tickets: frozenset[int]
    pre_deal_tickets: frozenset[int]
    pre_submit_broker_time: float


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        fval = float(val)
        if math.isfinite(fval):
            return fval
    return default


def _extract_broker_deals(mt5: Any, broker_time: float) -> list[Any]:
    deals_fn = getattr(mt5, "history_deals_get", None)
    if not callable(deals_fn):
        return []
    anchor = broker_time if broker_time > 0.0 else time.time()
    dt_from = datetime.fromtimestamp(max(0.0, anchor - 300.0), tz=timezone.utc)
    dt_to = datetime.fromtimestamp(anchor + 120.0, tz=timezone.utc)
    try:
        raw_deals = deals_fn(dt_from, dt_to)
    except Exception:
        return []
    return list(raw_deals) if isinstance(raw_deals, (list, tuple, set)) else []


def capture_pre_submit_snapshot(mt5: Any, resolved_symbol: str, tick: Any = None) -> PreSubmitSnapshot:
    """Capture open position/order/deal ticket IDs and broker tick timestamp before submission."""
    broker_time = _safe_float(getattr(tick, "time", None), 0.0)

    pre_pos: set[int] = set()
    pos_fn = getattr(mt5, "positions_get", None)
    if callable(pos_fn):
        try:
            raw_pos = pos_fn(symbol=resolved_symbol)
            if isinstance(raw_pos, (list, tuple, set)):
                for item in raw_pos:
                    t = _safe_int(getattr(item, "ticket", None), 0)
                    if t > 0:
                        pre_pos.add(t)
        except Exception as pos_exc:
            logger.debug("Pre-submit positions_get snapshot unavailable: %s", pos_exc)

    pre_ord: set[int] = set()
    ord_fn = getattr(mt5, "orders_get", None)
    if callable(ord_fn):
        try:
            raw_ord = ord_fn(symbol=resolved_symbol)
            if isinstance(raw_ord, (list, tuple, set)):
                for item in raw_ord:
                    t = _safe_int(getattr(item, "ticket", None), 0)
                    if t > 0:
                        pre_ord.add(t)
        except Exception as ord_exc:
            logger.debug("Pre-submit orders_get snapshot unavailable: %s", ord_exc)

    pre_deals: set[int] = set()
    for deal in _extract_broker_deals(mt5, broker_time):
        if str(getattr(deal, "symbol", "") or resolved_symbol) != resolved_symbol:
            continue
        t = _safe_int(getattr(deal, "ticket", None), 0)
        if t > 0:
            pre_deals.add(t)

    return PreSubmitSnapshot(
        pre_pos_tickets=frozenset(pre_pos),
        pre_order_tickets=frozenset(pre_ord),
        pre_deal_tickets=frozenset(pre_deals),
        pre_submit_broker_time=broker_time,
    )


def negotiate_filling_mode_order_check(
    mt5: Any,
    resolved_symbol: str,
    request: dict[str, Any],
    format_mt5_error: Callable[[Any, Any], str],
) -> Optional[dict[str, Any]]:
    """
    Validate request via read-only mt5.order_check().
    On 10030 (INVALID_FILL), probe remaining filling modes via order_check() ONLY (never sends order).
    Returns an error response dict on rejection, or None when order_check succeeds or is non-fatal.
    """
    try:
        check_result = mt5.order_check(request)
    except Exception as chk_ex:
        logger.debug(f"[{resolved_symbol}] order_check non-fatal: {chk_ex}")
        return None

    if check_result is None:
        return None

    check_retcode = getattr(check_result, "retcode", 0)
    if not isinstance(check_retcode, int) or check_retcode in _VALID_CHECK_RETCODES:
        return None

    invalid_fill_code = getattr(mt5, "TRADE_RETCODE_INVALID_FILL", 10030)
    if check_retcode == invalid_fill_code or check_retcode == 10030:
        current_fill = request.get("type_filling")
        candidates = [
            getattr(mt5, "ORDER_FILLING_FOK", 0),
            getattr(mt5, "ORDER_FILLING_IOC", 1),
            getattr(mt5, "ORDER_FILLING_RETURN", 2),
        ]
        for mode in dict.fromkeys(candidates):
            if mode == current_fill:
                continue
            probe_req = dict(request)
            probe_req["type_filling"] = mode
            try:
                probe_res = mt5.order_check(probe_req)
            except Exception as exc:
                logger.debug("[%s] order_check probe failed for fill mode %s: %s", resolved_symbol, mode, exc)
                continue
            if probe_res is None:
                continue
            probe_rc = getattr(probe_res, "retcode", None)
            if isinstance(probe_rc, int) and probe_rc in _VALID_CHECK_RETCODES:
                request["type_filling"] = mode
                logger.info(
                    f"[{resolved_symbol}] Negotiated broker-accepted filling mode {mode} after order_check 10030"
                )
                return None

    err_msg = (
        f"Pre-flight order_check rejected: {format_mt5_error(check_retcode, getattr(check_result, 'comment', ''))}"
    )
    logger.warning(f"[{resolved_symbol}] {err_msg}")
    return {
        "success": False,
        "ticket": None,
        "price": None,
        "error": err_msg,
        "retcode": check_retcode,
    }


def _candidate_price(item: Any) -> Any:
    for attr in ("price_open", "price_current", "price"):
        val = getattr(item, attr, None)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return val
    return getattr(item, "price_open", getattr(item, "price_current", None))


def _matches_direction(kind: str, item_type: Any, is_buy: bool) -> bool:
    t = _safe_int(item_type, -1)
    if kind == "order":
        return t in (_BUY_PENDING_AND_MARKET_TYPES if is_buy else _SELL_PENDING_AND_MARKET_TYPES)
    return t == (0 if is_buy else 1)


def _extract_item_broker_time(item: Any) -> float:
    for attr in ("time", "time_setup", "time_msc"):
        val = getattr(item, attr, None)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            fval = float(val)
            return fval / 1000.0 if attr == "time_msc" else fval
    return 0.0


def _logical_fill_key(kind: str, item: Any) -> int:
    if kind == "pos":
        return _safe_int(getattr(item, "identifier", 0), 0) or _safe_int(getattr(item, "ticket", 0), 0)
    if kind == "deal":
        return (
            _safe_int(getattr(item, "position_id", 0), 0)
            or _safe_int(getattr(item, "order", 0), 0)
            or _safe_int(getattr(item, "ticket", 0), 0)
        )
    return _safe_int(getattr(item, "ticket", 0), 0)


def reconcile_post_submit_state(
    mt5: Any,
    resolved_symbol: str,
    direction: str,
    expected_volume: float,
    expected_nonce: Optional[str],
    snapshot: PreSubmitSnapshot,
    *,
    last_error: Any = None,
) -> dict[str, Any]:
    """
    Fail-closed post-submit reconciliation when mt5.order_send returns None:
    1) Exact m:<nonce> match in active positions/orders/recent deals.
    2) Pre-submit ticket snapshot diff + magic + direction + broker-tick time window,
       deduplicated by logical position/order to allow clean partial-fill aggregation.
    """
    try:
        positions = list(mt5.positions_get(symbol=resolved_symbol) or ())
        orders = list(mt5.orders_get(symbol=resolved_symbol) or ())
    except Exception as recon_ex:
        logger.error(f"[{resolved_symbol}] Reconciliation after None order_send failed: {recon_ex}")
        return {
            "success": False,
            "status": "AMBIGUOUS_RECONCILE_REQUIRED",
            "ticket": None,
            "price": None,
            "error": f"order_send returned None: {last_error}",
            "retcode": -1,
        }

    deals = [
        d
        for d in _extract_broker_deals(mt5, snapshot.pre_submit_broker_time)
        if not getattr(d, "symbol", "") or getattr(d, "symbol", "") == resolved_symbol
    ]

    # Pass 1: exact idempotency nonce match
    if expected_nonce:
        for item in positions + orders:
            if expected_nonce in str(getattr(item, "comment", "") or ""):
                ticket = _safe_int(getattr(item, "ticket", None), 0) or None
                logger.warning(
                    f"[{resolved_symbol}] Reconciled ticket {ticket} via exact nonce {expected_nonce} "
                    "after order_send returned None"
                )
                return {
                    "success": True,
                    "ticket": ticket,
                    "price": _candidate_price(item),
                    "error": None,
                    "retcode": 10009,
                }

        nonce_deal_groups: dict[int, list[Any]] = {}
        for deal in deals:
            if expected_nonce in str(getattr(deal, "comment", "") or ""):
                lkey = _logical_fill_key("deal", deal)
                if lkey > 0:
                    nonce_deal_groups.setdefault(lkey, []).append(deal)
        if len(nonce_deal_groups) == 1:
            lkey, grp = next(iter(nonce_deal_groups.items()))
            total_vol = sum(_safe_float(getattr(d, "volume", 0.0)) for d in grp)
            weighted_px = (
                sum(_safe_float(getattr(d, "price", 0.0)) * _safe_float(getattr(d, "volume", 0.0)) for d in grp)
                / total_vol
                if total_vol > 0
                else _candidate_price(grp[0])
            )
            return {
                "success": True,
                "ticket": lkey,
                "price": weighted_px,
                "error": None,
                "retcode": 10009,
                "volume": total_vol or None,
            }
        if len(nonce_deal_groups) > 1:
            return {
                "success": False,
                "status": "AMBIGUOUS_MULTIPLE_NEW_FILLS",
                "ticket": None,
                "price": None,
                "error": f"Multiple distinct fills matched nonce {expected_nonce}",
                "retcode": -1,
            }

    # Pass 2: pre-submit ticket snapshot diff anchored strictly to broker tick clock
    if snapshot.pre_submit_broker_time > 0.0:
        is_buy = direction.lower().strip() == "buy"
        win_low = snapshot.pre_submit_broker_time - 5.0
        win_high = snapshot.pre_submit_broker_time + 60.0

        grouped_new: dict[int, list[tuple[str, Any]]] = {}
        sources: tuple[tuple[str, list[Any], frozenset[int]], ...] = (
            ("pos", positions, snapshot.pre_pos_tickets),
            ("order", orders, snapshot.pre_order_tickets),
            ("deal", deals, snapshot.pre_deal_tickets),
        )
        for kind, items, pre_set in sources:
            for item in items:
                ticket = _safe_int(getattr(item, "ticket", 0), 0)
                if ticket <= 0 or ticket in pre_set:
                    continue
                if _safe_int(getattr(item, "magic", -1), -1) != _AI_MAGIC_NUMBER:
                    continue
                if not _matches_direction(kind, getattr(item, "type", -1), is_buy):
                    continue
                item_ts = _extract_item_broker_time(item)
                if not (win_low <= item_ts <= win_high):
                    continue
                lkey = _logical_fill_key(kind, item)
                grouped_new.setdefault(lkey, []).append((kind, item))

        matching_fills: list[tuple[int, Any, Optional[float]]] = []
        for lkey, entries in grouped_new.items():
            pos_or_order = [item for k, item in entries if k in ("pos", "order")]
            if pos_or_order:
                cand = pos_or_order[0]
                vol = _safe_float(getattr(cand, "volume", getattr(cand, "volume_initial", 0.0)))
                if abs(vol - float(expected_volume)) < 0.001:
                    matching_fills.append((_safe_int(getattr(cand, "ticket", lkey), lkey), _candidate_price(cand), vol))
                continue

            deal_items = [item for k, item in entries if k == "deal"]
            sum_vol = sum(_safe_float(getattr(d, "volume", 0.0)) for d in deal_items)
            if abs(sum_vol - float(expected_volume)) < 0.001:
                w_px = (
                    sum(
                        _safe_float(getattr(d, "price", 0.0)) * _safe_float(getattr(d, "volume", 0.0))
                        for d in deal_items
                    )
                    / sum_vol
                )
                matching_fills.append((lkey, w_px, sum_vol))

        if len(matching_fills) == 1:
            t_id, px, vol = matching_fills[0]
            logger.warning(
                f"[{resolved_symbol}] Reconciled single logical fill ticket={t_id} via snapshot diff "
                f"(broker_t={snapshot.pre_submit_broker_time})"
            )
            return {
                "success": True,
                "ticket": t_id,
                "price": px,
                "error": None,
                "retcode": 10009,
                "volume": vol,
            }
        if len(matching_fills) > 1:
            return {
                "success": False,
                "status": "AMBIGUOUS_MULTIPLE_NEW_FILLS",
                "ticket": None,
                "price": None,
                "error": f"Multiple distinct new fills ({len(matching_fills)}) detected during snapshot diff",
                "retcode": -1,
            }

    return {
        "success": False,
        "status": "AMBIGUOUS_RECONCILE_REQUIRED",
        "ticket": None,
        "price": None,
        "error": f"order_send returned None: {last_error}",
        "retcode": -1,
    }


async def reconcile_async_timeout_submission(
    *,
    symbol: str,
    direction: str,
    volume: float,
    expected_marker: str,
    pending_act: Any,
    pending_action_manager: Any,
    get_open_positions: Callable[[Optional[str]], Awaitable[list[dict[str, Any]]]],
    get_orders: Callable[[Optional[str]], Awaitable[list[dict[str, Any]]]],
) -> dict[str, Any]:
    """Reconcile an async place_order timeout via nonce match or single-match un-nonced fallback."""
    try:
        open_positions = await get_open_positions(symbol)
        active_orders = await get_orders(symbol)
        now_ts = time.time()
        expected_type = "buy" if direction == "buy" else "sell"

        if expected_marker:
            for items, is_pos in ((open_positions, True), (active_orders, False)):
                for item in items:
                    if expected_marker not in str(item.get("comment", "") or ""):
                        continue
                    logger.critical(
                        f"MT5 in-flight nonce reconciliation SUCCESS: Found {'position' if is_pos else 'order'} "
                        f"ticket={item.get('ticket')} ({expected_marker}) for {symbol}"
                    )
                    if pending_act and pending_action_manager:
                        pending_action_manager.commit_action(
                            pending_act.client_order_id, broker_ticket=item.get("ticket")
                        )
                    return {
                        "success": True,
                        "ticket": item.get("ticket"),
                        "price": item.get("price_open") or item.get("open_price"),
                        "sl": item.get("sl"),
                        "tp": item.get("tp"),
                        "retcode": 10009,
                        "recovered_from_timeout": True,
                    }
        else:
            matches: list[tuple[bool, dict[str, Any]]] = []
            for op in open_positions:
                pos_type = str(
                    op.get("direction")
                    or ("buy" if op.get("type") == 0 else "sell" if op.get("type") == 1 else op.get("type", ""))
                ).lower()
                raw_time = op.get("time", 0)
                pos_ts = raw_time.timestamp() if isinstance(raw_time, datetime) else _safe_float(raw_time, 0.0)
                if (
                    pos_type == expected_type
                    and abs(_safe_float(op.get("volume", 0.0)) - float(volume)) < 0.001
                    and 0.0 <= (now_ts - pos_ts) < 15.0
                ):
                    matches.append((True, op))

            for ord_item in active_orders:
                ord_type = str(ord_item.get("direction", "")).lower()
                raw_time = ord_item.get("time", 0)
                ord_ts = raw_time.timestamp() if isinstance(raw_time, datetime) else _safe_float(raw_time, 0.0)
                if (
                    ord_type == expected_type
                    and abs(_safe_float(ord_item.get("volume", 0.0)) - float(volume)) < 0.001
                    and 0.0 <= (now_ts - ord_ts) < 15.0
                ):
                    matches.append((False, ord_item))

            if len(matches) == 1:
                is_pos, item = matches[0]
                label = "open position" if is_pos else "active pending order"
                logger.critical(
                    f"MT5 in-flight reconciliation SUCCESS: Found {label} ticket={item.get('ticket')} for {symbol}"
                )
                if pending_act and pending_action_manager:
                    pending_action_manager.commit_action(pending_act.client_order_id, broker_ticket=item.get("ticket"))
                return {
                    "success": True,
                    "ticket": item.get("ticket"),
                    "price": item.get("price_open") or item.get("open_price"),
                    "sl": item.get("sl"),
                    "tp": item.get("tp"),
                    "retcode": 10009,
                    "recovered_from_timeout": True,
                }
            if len(matches) > 1:
                if pending_act and pending_action_manager:
                    pending_action_manager.mark_ambiguous(
                        pending_act.client_order_id,
                        f"Multiple un-nonced fills/orders matched {symbol} during timeout reconciliation",
                    )
                return {
                    "success": False,
                    "status": "AMBIGUOUS_MULTIPLE_NEW_FILLS",
                    "error": f"Multiple un-nonced candidates matched {symbol} during timeout reconciliation",
                    "retcode": -999,
                }
    except Exception as rec_err:
        logger.error(f"In-flight reconciliation error for {symbol}: {rec_err}")

    if pending_act and pending_action_manager:
        pending_action_manager.mark_ambiguous(
            pending_act.client_order_id,
            f"MT5 order placement timed out for {symbol} and in-flight state unconfirmed",
        )
    return {
        "success": False,
        "status": "AMBIGUOUS_RECONCILE_REQUIRED",
        "error": f"MT5 order placement timed out for {symbol} (in-flight not detected)",
        "retcode": -999,
    }
