"""SQLAlchemy ORM models for persistent V5 Quant+AI Strategy Catalog and Welford N_trials Ledger."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base


class DiscoveryTrialsLedger(Base):
    """Persistent Welford cross-trial Sharpe Ratio variance ledger per strategy family."""

    __tablename__ = "discovery_trials_ledger"

    family: Mapped[str] = mapped_column(String(64), primary_key=True)
    cumulative_trials: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    sr_mean: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    sr_m2: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


class StrategyCatalog(Base):
    """Persistent 7-state Quant+AI strategy catalog with regime fingerprints & SPRT state."""

    __tablename__ = "strategy_catalog"
    __table_args__ = (Index("idx_strategy_catalog_state_family", "state", "family"),)

    strategy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    family: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="DRAFT", server_default="DRAFT")
    dsr: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    pf_2x: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    crisis_hedge: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    payoff_profile: Mapped[str] = mapped_column(
        String(32), nullable=False, default="HIGH_SKEW_TREND", server_default="HIGH_SKEW_TREND"
    )
    blueprint_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    return_vector_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]", server_default="[]")
    regime_cells_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    global_weight: Mapped[float] = mapped_column(Float, nullable=False, default=1.0, server_default="1.0")
    sprt_cusum: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    sprt_trades: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
