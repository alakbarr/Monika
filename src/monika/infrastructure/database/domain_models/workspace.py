"""Workspace-level persistence models (chart annotations, custom strategies)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional
import uuid

from sqlalchemy import DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base, _utcnow


class ChartDrawing(Base):
    """Persisted interactive technical drawing object on Workspace III charts."""

    __tablename__ = "chart_drawings"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    symbol: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    timeframe: Mapped[str] = mapped_column(String(10), nullable=False, default="H4")
    drawing_type: Mapped[str] = mapped_column(String(30), nullable=False)
    points_json: Mapped[str] = mapped_column(Text, nullable=False)
    style_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    __table_args__ = (Index("idx_chart_drawings_sym_tf", "symbol", "timeframe"),)


__all__ = ["ChartDrawing"]
