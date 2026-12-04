# ==============================================================================
# File: infrastructure/database/domain_models/custom_strategies.py
# ==============================================================================

"""ORM model for user-defined visual and sandboxed Python strategies (Fase 5)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base, _utcnow


class CustomStrategy(Base):
    """Persisted custom trading strategy definition for the Strategy Backtest Lab."""

    __tablename__ = "custom_strategies"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="visual")
    symbol: Mapped[str] = mapped_column(String(20), nullable=False, default="XAUUSD")
    timeframe: Mapped[str] = mapped_column(String(10), nullable=False, default="H1")
    visual_rules_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    python_code: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    compiled_code: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_validation_status: Mapped[str] = mapped_column(String(24), nullable=False, default="unvalidated")
    last_validation_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_backtest_run_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="user")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    __table_args__ = (
        Index("idx_custom_strategies_mode_sym", "mode", "symbol"),
        Index("idx_custom_strategies_updated", "updated_at"),
    )


__all__ = ["CustomStrategy"]
