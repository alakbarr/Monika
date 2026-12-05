"""
Targeted Event Store — Append-only immutable event log for trading decisions.

Events emitted at key decision points with correlation/causation chain.
Supports post-mortem replay and audit trail queries.
"""

import asyncio
import inspect
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives.async_session_lock import session_lock_scope
from monika.infrastructure.database.models import TradingEvent

logger = logging.getLogger("TradingAgent.EventStore")


class TradingEventStore:
    """Append-only event store with correlation/causation IDs."""

    @staticmethod
    async def emit(
        session: AsyncSession,
        event_type: str,
        payload: Dict[str, Any],
        correlation_id: str = "system",
        causation_id: Optional[str] = None,
        actor: str = "system",
        source: str = "system",
        strict: Optional[bool] = None,
        **kwargs: Any,
    ) -> str:
        """
        Append immutable event to store.

        Args:
            session: AsyncSession database session
            event_type: Dot-notation type (e.g. "cycle.started", "risk.verdict", "order.intent")
            payload: Event data (must be JSON-serializable)
            correlation_id: Workflow ID (typically cycle_id or trigger_id)
            causation_id: Direct parent event ID (for causal chain)
            actor: Who/what emitted this event

        Returns:
            Generated event_id (UUID)
        """
        event_id = str(uuid.uuid4())
        event = TradingEvent(
            id=event_id,
            event_type=event_type,
            correlation_id=str(correlation_id),
            causation_id=str(causation_id) if causation_id else None,
            payload=payload,
            actor=actor,
            ts_created=datetime.now(timezone.utc),
        )
        is_strict = strict if strict is not None else event_type.startswith(("risk.", "order.", "kill_switch"))
        try:
            async with session_lock_scope(session):
                if not is_strict and getattr(session, "is_active", True) is False:
                    logger.warning(
                        f"Event flush skipped for {event_type} (corr={correlation_id}): session is inactive/aborted"
                    )
                    return ""
                bn = session.begin_nested()
                if inspect.iscoroutine(bn) or (inspect.isawaitable(bn) and not hasattr(bn, "__aenter__")):
                    bn = await bn
                if hasattr(bn, "__aenter__"):
                    async with bn:
                        session.add(event)
                        await session.flush()
                else:
                    session.add(event)
                    await session.flush()
        except Exception as e:
            if is_strict:
                logger.error(f"Event flush failed for {event_type} (corr={correlation_id}): {e}", exc_info=True)
                raise
            from monika.infrastructure.database.safe_ops import is_aborted_tx_error

            if is_aborted_tx_error(e):
                logger.warning(
                    f"Event flush skipped for {event_type} (corr={correlation_id}): aborted transaction ({type(e).__name__})"
                )
            else:
                logger.error(f"Event flush failed for {event_type} (corr={correlation_id}): {e}", exc_info=True)
            return ""

        logger.debug(
            f"Event emitted: {event_type} (id={event_id[:8]}, "
            f"corr={str(correlation_id)[:8]}, cause={str(causation_id)[:8] if causation_id else 'root'})"
        )
        return event_id

    @staticmethod
    async def get_chain(
        session: AsyncSession,
        correlation_id: str,
    ) -> List[TradingEvent]:
        """Get all events in a correlation chain, ordered by creation time."""
        from sqlalchemy import asc, select

        q = (
            select(TradingEvent)
            .where(TradingEvent.correlation_id == str(correlation_id))
            .order_by(asc(TradingEvent.ts_created))
        )
        result = await session.execute(q)
        return list(result.scalars().all())
