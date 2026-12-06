# ==============================================================================
# File: infrastructure/database/domain_models/custom_indicators.py
# ==============================================================================

"""ORM model for validated user/agent-authored Custom Technical Indicators (Fase P4-B)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base, _utcnow


class CustomIndicator(Base):
    """Persisted custom technical indicator with Dual Invariance & statistical fortress scorecard."""

    __tablename__ = "custom_indicators"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    render_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="oscillator")
    default_params_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    python_code: Mapped[str] = mapped_column(Text, nullable=False)
    mql5_code: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    validation_status: Mapped[str] = mapped_column(String(24), nullable=False, default="unvalidated")
    validation_report_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    wilson_lcb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    brier_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    ece: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    honest_feasibility_stop: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="user")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    __table_args__ = (
        Index("idx_custom_indicators_slug", "slug", unique=True),
        Index("idx_custom_indicators_active_mode", "is_active", "render_mode"),
        Index("idx_custom_indicators_updated", "updated_at"),
    )


__all__ = ["CustomIndicator"]
