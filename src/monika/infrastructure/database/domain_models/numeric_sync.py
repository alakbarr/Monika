# ==============================================================================
# File: infrastructure/database/domain_models/numeric_sync.py
# ==============================================================================

"""
Authoritative Bidirectional Numeric Dual-Write Engine (42 Columns / 8 Tables).

Synchronizes float columns and their exact ``Numeric(precision, scale)`` ``*_num``
mirrors across ``Trade``, ``PriceOHLCV``, ``AssetAnalysis``, ``Order``,
``Position``, ``PaperTradeRecord``, ``EquityDrawdownSnapshot``, and ``RiskState``.
Guards against NaN/Inf and PostgreSQL NUMERIC range overflow without aborting
session flushes, and exposes ``enrich_numeric_mirror_dict()`` for Core SQL upserts.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
import logging
import math
from typing import Any, Optional

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import instance_state

logger = logging.getLogger("TradingAgent.NumericSync")

NumericSpec = tuple[str, str, int, int]

NUMERIC_MIRROR_REGISTRY: dict[str, tuple[NumericSpec, ...]] = {
    "trades": (
        ("entry_price", "entry_price_num", 18, 8),
        ("take_profit", "take_profit_num", 18, 8),
        ("stop_loss", "stop_loss_num", 18, 8),
        ("volume", "volume_num", 12, 4),
        ("pnl", "pnl_num", 18, 4),
    ),
    "price_ohlcv": (
        ("open", "open_num", 18, 8),
        ("high", "high_num", 18, 8),
        ("low", "low_num", 18, 8),
        ("close", "close_num", 18, 8),
        ("volume", "volume_num", 22, 4),
    ),
    "asset_analysis": (
        ("confidence", "confidence_num", 8, 4),
        ("stop_loss", "stop_loss_num", 18, 8),
        ("take_profit", "take_profit_num", 18, 8),
        ("invalidation_price", "invalidation_price_num", 18, 8),
        ("risk_multiplier", "risk_multiplier_num", 8, 4),
    ),
    "orders": (
        ("requested_price", "requested_price_num", 18, 8),
        ("executed_price", "executed_price_num", 18, 8),
        ("slippage_pips", "slippage_pips_num", 12, 4),
        ("requested_volume", "requested_volume_num", 12, 4),
        ("filled_volume", "filled_volume_num", 12, 4),
    ),
    "positions": (
        ("volume", "volume_num", 12, 4),
        ("initial_volume", "initial_volume_num", 12, 4),
        ("entry_price", "entry_price_num", 18, 8),
        ("sl", "sl_num", 18, 8),
        ("tp", "tp_num", 18, 8),
        ("pnl", "pnl_num", 18, 4),
        ("slippage_pips", "slippage_pips_num", 12, 4),
    ),
    "paper_trade_records": (
        ("entry_price", "entry_price_num", 18, 8),
        ("stop_loss", "stop_loss_num", 18, 8),
        ("take_profit", "take_profit_num", 18, 8),
        ("exit_price", "exit_price_num", 18, 8),
        ("risk_pct", "risk_pct_num", 8, 4),
        ("pnl_pct", "pnl_pct_num", 12, 4),
        ("requested_lot", "requested_lot_num", 12, 4),
    ),
    "equity_drawdown_snapshots": (
        ("balance", "balance_num", 18, 4),
        ("equity", "equity_num", 18, 4),
        ("floating_pnl", "floating_pnl_num", 18, 4),
        ("drawdown_usd", "drawdown_usd_num", 18, 4),
        ("drawdown_pct", "drawdown_pct_num", 8, 4),
        ("peak_equity", "peak_equity_num", 18, 4),
    ),
    "risk_state": (
        ("daily_pnl", "daily_pnl_num", 18, 4),
        ("current_drawdown", "current_drawdown_num", 18, 4),
    ),
}

_LISTENER_REGISTERED = False


def to_safe_decimal(
    val: Any,
    precision: int,
    scale: int,
    field_label: str = "",
) -> Optional[Decimal]:
    """
    Convert a scalar value to a quantized ``Decimal(precision, scale)`` safely.

    Returns ``None`` (logging at ERROR level) when input is ``None``, boolean,
    non-finite (``NaN``/``Inf``), unparseable, or exceeds ``10**(precision - scale)``.
    """
    if val is None or isinstance(val, bool):
        return None

    try:
        if isinstance(val, Decimal):
            d = val
        elif isinstance(val, float):
            if not math.isfinite(val):
                logger.error(f"[NumericSync] Non-finite float rejected for {field_label or 'field'}: {val!r}")
                return None
            d = Decimal(str(val))
        else:
            d = Decimal(str(val).strip())
    except InvalidOperation, ValueError, TypeError:
        logger.error(f"[NumericSync] Unparseable numeric value for {field_label or 'field'}: {val!r}")
        return None

    if not d.is_finite():
        logger.error(f"[NumericSync] Non-finite Decimal rejected for {field_label or 'field'}: {val!r}")
        return None

    quant = Decimal(1).scaleb(-scale)
    max_abs = Decimal(10) ** (precision - scale)
    try:
        q = d.quantize(quant, rounding=ROUND_HALF_EVEN)
    except InvalidOperation:
        q = d
    if abs(q) >= max_abs:
        logger.error(
            f"[NumericSync] Overflow prevented for {field_label or 'field'}: {q} exceeds Numeric({precision},{scale})"
        )
        return None
    return q


def _is_float_col_nullable(obj: Any, float_col: str) -> bool:
    table = getattr(type(obj), "__table__", None)
    if table is None or float_col not in table.c:
        return True
    return bool(table.c[float_col].nullable)


def _sync_new_instance(obj: Any, table_name: str, specs: tuple[NumericSpec, ...]) -> None:
    for f_col, n_col, prec, scale in specs:
        label = f"{table_name}.{n_col}"
        n_val = getattr(obj, n_col, None)
        f_val = getattr(obj, f_col, None)
        if n_val is not None:
            q_num = to_safe_decimal(n_val, prec, scale, label)
            if q_num is not None:
                if n_val != q_num:
                    setattr(obj, n_col, q_num)
                if f_val is None or float(f_val) != float(q_num):
                    setattr(obj, f_col, float(q_num))
            else:
                setattr(obj, n_col, None)
        elif f_val is not None:
            setattr(obj, n_col, to_safe_decimal(f_val, prec, scale, label))


def _sync_dirty_instance(obj: Any, table_name: str, specs: tuple[NumericSpec, ...]) -> None:
    try:
        insp_state = instance_state(obj)
    except Exception:
        return

    for f_col, n_col, prec, scale in specs:
        if f_col not in insp_state.attrs or n_col not in insp_state.attrs:
            continue
        f_changed = insp_state.attrs[f_col].history.has_changes()
        n_changed = insp_state.attrs[n_col].history.has_changes()
        if not f_changed and not n_changed:
            continue

        label = f"{table_name}.{n_col}"
        if n_changed:
            n_val = getattr(obj, n_col, None)
            if n_val is None:
                if _is_float_col_nullable(obj, f_col):
                    setattr(obj, f_col, None)
            else:
                q_num = to_safe_decimal(n_val, prec, scale, label)
                if q_num is not None:
                    if n_val != q_num:
                        setattr(obj, n_col, q_num)
                    setattr(obj, f_col, float(q_num))
                else:
                    setattr(obj, n_col, None)
        else:
            f_val = getattr(obj, f_col, None)
            if f_val is None:
                setattr(obj, n_col, None)
            else:
                setattr(obj, n_col, to_safe_decimal(f_val, prec, scale, label))


def _before_flush_sync_numeric(session: Session, flush_context: Any, instances: Any) -> None:
    """History-aware bidirectional mirror between float columns and *_num columns."""
    for obj in list(session.new):
        table_name = getattr(type(obj), "__tablename__", None)
        if isinstance(table_name, str) and table_name in NUMERIC_MIRROR_REGISTRY:
            _sync_new_instance(obj, table_name, NUMERIC_MIRROR_REGISTRY[table_name])

    for obj in list(session.dirty):
        table_name = getattr(type(obj), "__tablename__", None)
        if isinstance(table_name, str) and table_name in NUMERIC_MIRROR_REGISTRY:
            _sync_dirty_instance(obj, table_name, NUMERIC_MIRROR_REGISTRY[table_name])


def register_numeric_sync_listener() -> None:
    """Idempotently attach the before_flush dual-write listener to SQLAlchemy Session."""
    global _LISTENER_REGISTERED
    if not _LISTENER_REGISTERED and not event.contains(Session, "before_flush", _before_flush_sync_numeric):
        event.listen(Session, "before_flush", _before_flush_sync_numeric)
    _LISTENER_REGISTERED = True


def enrich_numeric_mirror_dict(model: type, row: dict[str, Any]) -> dict[str, Any]:
    """
    Return a shallow copy of ``row`` with mirrored ``*_num`` / float columns populated
    for Core SQL inserts and upserts on registered dual-write models.
    """
    table_name = getattr(model, "__tablename__", None)
    if not isinstance(table_name, str) or table_name not in NUMERIC_MIRROR_REGISTRY:
        return dict(row)

    enriched = dict(row)
    for f_col, n_col, prec, scale in NUMERIC_MIRROR_REGISTRY[table_name]:
        has_f = f_col in enriched
        has_n = n_col in enriched
        if not has_f and not has_n:
            continue

        label = f"{table_name}.{n_col}"
        if has_n and enriched[n_col] is not None:
            q_num = to_safe_decimal(enriched[n_col], prec, scale, label)
            enriched[n_col] = q_num
            if q_num is not None and (not has_f or enriched[f_col] is None):
                enriched[f_col] = float(q_num)
        elif has_f:
            f_val = enriched[f_col]
            enriched[n_col] = to_safe_decimal(f_val, prec, scale, label) if f_val is not None else None

    return enriched


def mirrored_update_columns(model: type, cols: list[str]) -> list[str]:
    """Extend explicit upsert update column list with any mirrored float/*_num peers."""
    table_name = getattr(model, "__tablename__", None)
    if not isinstance(table_name, str) or table_name not in NUMERIC_MIRROR_REGISTRY:
        return list(cols)

    result = list(cols)
    col_set = set(result)
    for f_col, n_col, _, _ in NUMERIC_MIRROR_REGISTRY[table_name]:
        if f_col in col_set and n_col not in col_set:
            result.append(n_col)
            col_set.add(n_col)
        elif n_col in col_set and f_col not in col_set:
            result.append(f_col)
            col_set.add(f_col)
    return result


register_numeric_sync_listener()

__all__ = [
    "NUMERIC_MIRROR_REGISTRY",
    "to_safe_decimal",
    "enrich_numeric_mirror_dict",
    "mirrored_update_columns",
    "register_numeric_sync_listener",
]
