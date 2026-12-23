"""Shared fail-safe enqueue helper so all trade-close paths write the learning outbox identically."""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime
from typing import Any

from monika.core.container import get_container, resolve_port
from monika.domain.ports.learning_outbox_port import (
    OutboxEventType,
    TradeCloseOutboxPort,
    build_trade_close_idempotency_key,
)

logger = logging.getLogger(__name__)
_PASS = ("symbol", "direction", "entry_price", "source_strategy_id", "decision_source", "analysis_id", "closed_at")
_OWN = ("is_paper", "id", "volume", "exit_price", "mt5_ticket")


def _num(value: Any, *, integer: bool = False) -> Any:
    """Return a finite float (or positive int when ``integer``), else None."""
    try:
        n = int(value) if integer else float(value)
    except TypeError, ValueError:
        return None
    return n if (n > 0 if integer else math.isfinite(n)) else None


async def enqueue_trade_close_outbox_safe(
    *,
    is_paper: bool,
    entity_id: Any,
    symbol: Any,
    close_path: str,
    close_seq: int = 0,
    tx: object | None = None,
    port: TradeCloseOutboxPort | None = None,
    closed_at: datetime | None = None,
    **fields: Any,
) -> bool:
    """Idempotently enqueue a close event; never raises so parent close is never failed.
    ``close_seq >= 1`` -> ``partial_tp``; ``close_seq == 0`` -> ``final_close``. True only on insert.
    """
    try:
        ent = _num(entity_id, integer=True)
        if ent is None or not symbol:
            logger.debug("[Outbox] skip %s: invalid entity_id=%r symbol=%r", close_path, entity_id, symbol)
            return False
        seq = max(0, int(close_seq))
        etype: OutboxEventType = "partial_tp" if seq >= 1 else "final_close"
        key = build_trade_close_idempotency_key(is_paper=is_paper, entity_id=ent, event_type=etype, close_seq=seq)
        payload: dict[str, Any] = {
            "symbol": str(symbol),
            "is_paper": bool(is_paper),
            "close_path": close_path,
            "close_seq": seq,
            "closed_at": closed_at.isoformat() if closed_at is not None else None,
        }
        for name in ("direction", "exit_reason", "source_strategy_id", "decision_source"):
            payload[name] = fields.get(name)
        for name in ("entry_price", "exit_price", "pnl_usd", "pnl_pct"):
            payload[name] = _num(fields.get(name))
        for name in ("analysis_id", "position_id", "paper_trade_id"):
            payload[name] = _num(fields.get(name), integer=True)
        if port is None and not get_container().has("learning_outbox_store"):
            return False
        resolved = resolve_port("learning_outbox_store", TradeCloseOutboxPort, explicit=port)
        return bool(
            await resolved.enqueue_event(
                idempotency_key=key,
                event_type=etype,
                is_paper=bool(is_paper),
                symbol=str(symbol),
                payload_json=json.dumps(payload, separators=(",", ":"), default=str, allow_nan=False),
                position_id=payload["position_id"],
                paper_trade_id=payload["paper_trade_id"],
                broker_ticket=_num(fields.get("broker_ticket"), integer=True),
                tx=tx,
            )
        )
    except Exception as exc:
        logger.debug("[Outbox] enqueue skipped/failed (non-fatal) path=%s: %s", close_path, exc)
        return False


async def enqueue_position_close_safe(
    pos: Any,
    close_path: str,
    exit_reason: str | None,
    *,
    partial: bool = False,
    pnl: Any = None,
    exit_price: Any = None,
    paper_id: Any = None,
    tx: object | None = None,
) -> bool:
    """Enqueue from a position-like object; skips unverified (non-``ok``) or non-finite PnL."""
    value = pnl if partial and pnl is not None else getattr(pos, "pnl", None)
    acct = getattr(pos, "accounting_status", None)
    if _num(value) is None or (not partial and acct is not None and acct != "ok"):
        logger.debug("[Outbox] skip %s: unverified pnl for position %s", close_path, getattr(pos, "id", None))
        return False
    g = {n: getattr(pos, n, None) for n in (*_PASS, *_OWN)}
    is_paper = bool(g["is_paper"])
    return await enqueue_trade_close_outbox_safe(
        is_paper=is_paper,
        entity_id=paper_id if paper_id is not None else g["id"],
        close_path=close_path,
        close_seq=max(1, round(float(g["volume"] or 0.0) * 100)) if partial else 0,
        exit_reason=exit_reason,
        exit_price=exit_price if exit_price is not None else g["exit_price"],
        pnl_usd=value,
        position_id=g["id"],
        paper_trade_id=paper_id,
        broker_ticket=g["mt5_ticket"],
        tx=tx,
        **{k: g[k] for k in _PASS},
    )
