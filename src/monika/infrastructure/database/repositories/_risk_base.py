"""Shared internal base helpers for RiskRepository mixins."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable, Dict, Optional, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.entities.order_status import OrderStatus
from monika.infrastructure.database.db import get_read_session, get_write_session

logger = logging.getLogger("TradingAgent.RiskRepository")

_T = TypeVar("_T")

_ACTIVE_ORDER_STATUSES = (
    OrderStatus.ACCEPTED,
    OrderStatus.SUBMITTED,
    OrderStatus.INTENT_COMMITTED,
    OrderStatus.PARTIALLY_FILLED,
)


def _as_utc(dt: datetime) -> datetime:
    """Normalize naive datetimes to UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


class _RiskRepositoryBase:
    """Internal session and lifecycle base for SqlAlchemyRiskRepository mixins."""

    def __init__(
        self,
        session: Optional[AsyncSession] = None,
        settings: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.session: Optional[AsyncSession] = session
        self.settings: Dict[str, Any] = settings or {}

    async def _run_read(
        self,
        session: Optional[Any],
        fn: Callable[[AsyncSession], Awaitable[_T]],
    ) -> _T:
        """Execute a read query on a caller-provided session or an isolated read-only session."""
        sess: Optional[AsyncSession] = session or self.session
        if sess is not None:
            return await fn(sess)
        async with get_read_session() as read_session:
            return await fn(read_session)

    async def _run_write(
        self,
        session: Optional[Any],
        fn: Callable[[AsyncSession], Awaitable[_T]],
    ) -> _T:
        """Execute a write mutation on a caller-provided session or an exclusive write session."""
        sess: Optional[AsyncSession] = session or self.session
        if sess is not None:
            return await fn(sess)
        async with get_write_session() as write_session:
            return await fn(write_session)
