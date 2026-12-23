"""SQLAlchemy ORM model for durable trade-close closed-loop learning outbox (0013)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base, _utcnow


class TradeCloseOutbox(Base):
    """Durable transactional outbox capturing all 7 trade-close paths for post-trade learning."""

    __tablename__ = "trade_close_outbox"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_trade_close_outbox_idempotency_key"),
        Index("idx_trade_close_outbox_status_lease", "status", "lease_until", "created_at"),
        Index("idx_trade_close_outbox_prune", "status", "updated_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)  # partial_tp | final_close
    is_paper: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    position_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    paper_trade_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    broker_ticket: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    lease_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


__all__ = ["TradeCloseOutbox"]
