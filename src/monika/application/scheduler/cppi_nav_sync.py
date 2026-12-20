"""Dedicated out-of-tx CPPI NAV watermark synchronization (cycle maintenance & post-fill hook)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any

import monika.core.primitives.clock as clock
from monika.core.container import resolve_port
from monika.core.primitives.async_locks import LoopBoundAsyncLock
from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort
from monika.domain.risk.cppi_governor import (
    advance_nav_state,
    compute_live_balance_flow_from_deals,
    cppi_nav_state_key,
    parse_cppi_nav_state,
)

logger = logging.getLogger("TradingAgent.CppiNavSync")
_CPPI_NAV_SYNC_LOCK = LoopBoundAsyncLock()


async def _fetch_live_balance_deals(mt5_client: Any, since_utc: datetime, now_utc: datetime) -> list[Any]:
    if mt5_client is None:
        return []
    raw_mt5 = getattr(mt5_client, "mt5", None) or getattr(mt5_client, "_mt5", None) or mt5_client
    deals_fn = getattr(raw_mt5, "history_deals_get", None)
    if not callable(deals_fn):
        return []
    try:
        async with asyncio.timeout(5.0):
            raw_deals: Any = await asyncio.to_thread(deals_fn, since_utc, now_utc)
        return list(raw_deals) if isinstance(raw_deals, (list, tuple)) else []
    except Exception as exc:
        logger.warning("[CppiNavSync] MT5 history_deals_get failed (assuming 0 balance flow): %s", exc)
        return []


async def refresh_cppi_nav_state(
    *,
    is_paper: bool,
    equity_override: float | None = None,
    mt5_client: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any] | None:
    """Atomically advance and persist `cppi_nav_state_{paper|live}_v1` in its own write transaction."""
    from monika.domain.ports import get_default_risk_data_provider

    ref_now = now_utc or clock.now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    state_key = cppi_nav_state_key(is_paper)

    async with _CPPI_NAV_SYNC_LOCK:
        store = resolve_port("scheduler_cycle_store", SchedulerCycleStorePort)
        async with store.open_tx(read_only=False) as session:
            repo = get_default_risk_data_provider(session=session)
            if repo is None:
                return None

            raw_prev = await repo.get_system_config_value(state_key, default=None, session=session)
            prev_state = parse_cppi_nav_state(raw_prev)

            cur_equity = equity_override
            if cur_equity is None:
                eq_val, _bal_val = await repo.get_account_equity_and_balance(is_paper=is_paper, session=session)
                cur_equity = eq_val

            net_flow = 0
            last_ticket = int(prev_state["last_balance_deal_ticket"]) if prev_state is not None else 0
            if not is_paper and mt5_client is not None:
                since_dt = ref_now - timedelta(days=30)
                deals = await _fetch_live_balance_deals(mt5_client, since_dt, ref_now)
                net_flow, last_ticket = compute_live_balance_flow_from_deals(deals, last_ticket)

            next_state = advance_nav_state(
                prev_state,
                current_equity=cur_equity,
                net_balance_flow_usd=net_flow,
                last_balance_deal_ticket=last_ticket,
                updated_at=ref_now,
            )
            if next_state is None:
                logger.warning(
                    "[CppiNavSync] Skipping NAV update for %s due to invalid equity=%r", state_key, cur_equity
                )
                return None

            await store.upsert_system_config(
                key=state_key,
                value=json.dumps(next_state, separators=(",", ":")),
                tx=session,
            )
            await store.commit_tx(tx=session)
            return next_state


__all__ = ["refresh_cppi_nav_state"]
