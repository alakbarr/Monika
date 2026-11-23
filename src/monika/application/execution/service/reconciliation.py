# ==============================================================================
# File: execution/service/reconciliation.py
# ==============================================================================

"""
Broker and DB position reconciliation helpers.
Restores state on startup and matches local records with broker reality.
"""

import logging
import time
from typing import Any, Dict, List, Optional, Set, Union

from monika.application.bootstrap import resolve_port
from monika.domain.ports import PositionRepositoryPort, TradeProposalRepositoryPort, UnitOfWorkPort
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort

logger = logging.getLogger("TradingAgent.ExecutionService.Reconciliation")


class ReconciliationHelper:
    """Helper for restoring executed analysis IDs and reconciling positions."""

    @staticmethod
    async def restore_executed_ids_from_db(
        session: Union[object, UnitOfWorkPort],
        executed_ids_dict: Dict[Any, float],
        limit: int = 500,
        is_paper: Optional[bool] = None,
    ) -> int:
        """
        Populate the in-memory deduplication dictionary from recent DB records
        (Position, MT5Signal, Order) on startup or cache eviction, partitioned by mode when supplied.
        """
        restored = 0
        now_ts = time.time()

        def _cache_key(aid: Any) -> Any:
            if is_paper is None:
                return aid
            return (
                (int(aid), bool(is_paper))
                if isinstance(aid, int) and not isinstance(aid, bool)
                else (aid, bool(is_paper))
            )

        try:
            if isinstance(session, UnitOfWorkPort):
                pos_repo: PositionRepositoryPort = session.positions
                trade_repo: TradeProposalRepositoryPort = session.trade_proposals
                collected = (
                    list(await pos_repo.get_recent_executed_analysis_ids(limit=limit))
                    + list(await trade_repo.get_recent_executed_analysis_ids(limit=limit))
                    + list(await pos_repo.get_recent_order_executed_analysis_ids(limit=limit))
                )
            else:
                store = resolve_port("execution_order_store", ExecutionOrderStorePort)
                collected = await store.get_recent_executed_analysis_ids(limit=limit, tx=session)

            for aid in collected:
                key = _cache_key(aid)
                if aid and key not in executed_ids_dict:
                    executed_ids_dict[key] = now_ts
                    restored += 1

            logger.info(f"[Reconciliation] Restored {restored} executed analysis IDs into memory deduplication cache.")
        except Exception as e:
            logger.warning(f"[Reconciliation] Failed to restore executed IDs from DB: {e}")
        return restored
