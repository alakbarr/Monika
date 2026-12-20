"""Sleeve-group active exposure counting and slot-decay resolution helper for risk_gate_node."""

from __future__ import annotations

import logging
from typing import Any, Mapping

from monika.domain.ports import get_default_risk_data_provider
from monika.domain.risk._quant_sleeve_sizing import _QUANT_SLEEVE_GROUP_MAP
from monika.domain.risk._sizing_core import resolve_quant_sleeve_multiplier

logger = logging.getLogger("TradingAgent.RiskGateNode")


def _row_strategy_id(row: Any) -> str:
    if isinstance(row, Mapping):
        return str(row.get("source_strategy_id") or row.get("strategy_id") or "").strip().lower()
    if isinstance(row, (tuple, list)) and len(row) >= 2:
        return str(row[1] or "").strip().lower()
    return str(getattr(row, "source_strategy_id", None) or getattr(row, "strategy_id", None) or "").strip().lower()


def _row_dedup_key(row: Any, fallback_idx: int) -> str:
    if isinstance(row, Mapping):
        for k in ("order_id", "analysis_id", "id"):
            val = row.get(k)
            if val is not None:
                return f"{k}:{val}"
        return f"m:{fallback_idx}"
    if isinstance(row, (tuple, list)) and len(row) >= 1 and row[0] is not None:
        return f"id:{row[0]}"
    rid = getattr(row, "id", None)
    return f"id:{rid}" if rid is not None else f"o:{fallback_idx}"


async def resolve_open_group_count(
    *,
    session: Any,
    strategy_id: str | None,
    is_paper: bool,
    risk_cfg: Mapping[str, Any] | None,
) -> int:
    """Count active open + pending exposures belonging to ``strategy_id``'s sleeve group.

    Fails closed to the configured group limit on provider/DB errors so slot decay never
    under-counts open heat during storage failures.
    """
    sid = str(strategy_id or "").strip().lower()
    group = _QUANT_SLEEVE_GROUP_MAP.get(sid)
    if not group:
        return 0
    group_limits = risk_cfg.get("group_position_limits") if isinstance(risk_cfg, Mapping) else None
    raw_cap = group_limits.get(group) if isinstance(group_limits, Mapping) else None
    fallback_cap = int(raw_cap) if isinstance(raw_cap, int) and not isinstance(raw_cap, bool) and raw_cap > 0 else 3

    try:
        repo = get_default_risk_data_provider(session=session)
        if repo is None:
            return 0
        snap = await repo.get_active_exposure_snapshot("", is_paper=is_paper, session=session)
        if not isinstance(snap, Mapping):
            return fallback_cap
        seen: set[str] = set()
        raw_open = (
            snap.get("paper_rows")
            if is_paper and snap.get("paper_rows") is not None
            else (snap.get("open_positions_detailed") or snap.get("existing_rows"))
        )
        open_rows: tuple[Any, ...] = tuple(raw_open) if isinstance(raw_open, (list, tuple)) else ()
        raw_pending = snap.get("pending_heat_orders")
        pending_rows: tuple[Any, ...] = tuple(raw_pending) if isinstance(raw_pending, (list, tuple)) else ()
        count = 0
        for idx, row in enumerate((*open_rows, *pending_rows)):
            r_sid = _row_strategy_id(row)
            if _QUANT_SLEEVE_GROUP_MAP.get(r_sid) != group:
                continue
            key = _row_dedup_key(row, idx)
            if key not in seen:
                seen.add(key)
                count += 1
        return count
    except Exception as exc:
        logger.warning(
            "[RiskGateNode] Failed counting active group exposure for %s (%s); failing closed to cap=%d: %s",
            sid,
            group,
            fallback_cap,
            exc,
        )
        return fallback_cap


async def resolve_pre_slot_multiplier(
    r_cfg: Mapping[str, Any] | None,
    *,
    session: Any,
    strategy_id: str | None,
    is_paper: bool,
) -> float | None:
    """Resolve quant sleeve slot multiplier using live open group count (with metals fallback)."""
    open_cnt = await resolve_open_group_count(
        session=session,
        strategy_id=strategy_id,
        is_paper=is_paper,
        risk_cfg=r_cfg,
    )
    pre_slot_mult = resolve_quant_sleeve_multiplier(
        dict(r_cfg) if isinstance(r_cfg, Mapping) else {},
        strategy_id=strategy_id,
        open_group_count=open_cnt,
    )
    if (
        pre_slot_mult is None
        and strategy_id in ("asia_brk_metals", "metals_donchian_trend", "london_gold_breakout")
        and isinstance(r_cfg, Mapping)
    ):
        return float(r_cfg.get("metals_risk_multiplier", 0.85))
    return pre_slot_mult


__all__ = ["resolve_open_group_count", "resolve_pre_slot_multiplier"]
