# ==============================================================================
# File: infrastructure/database/domain_models/remote_nodes.py
# ==============================================================================

"""ORM models for paired single-owner devices, pairing challenges, execution leases, and onboarding state."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base, _utcnow


class PairedDevice(Base):
    """Paired owner device (Android/Windows/Linux) — Binary Single-Owner (no role column)."""

    __tablename__ = "paired_devices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    device_name: Mapped[str] = mapped_column(String(120), nullable=False)
    platform: Mapped[str] = mapped_column(String(24), nullable=False)
    token_salt: Mapped[str] = mapped_column(String(64), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    public_key_b64: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    push_token: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    last_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("idx_paired_devices_token_hash", "token_hash", unique=True),
        Index("idx_paired_devices_revoked_at", "revoked_at"),
    )


class PairingChallenge(Base):
    """Short-lived single-use OTP challenge for QR companion pairing."""

    __tablename__ = "pairing_challenges"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    otp_salt: Mapped[str] = mapped_column(String(64), nullable=False)
    otp_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    __table_args__ = (Index("idx_pairing_challenges_expires", "expires_at"),)


class AccountExecutionLease(Base):
    """Exclusive live execution lease per broker account key (`server:login`)."""

    __tablename__ = "account_execution_leases"

    account_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    holder_node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    holder_node_tag: Mapped[str] = mapped_column(String(8), nullable=False)
    holder_label: Mapped[str] = mapped_column(String(120), nullable=False)
    holder_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("idx_account_leases_expires", "expires_at"),)


class OnboardingState(Base):
    """Persistent installation tier, deployment mode, and setup wizard progress."""

    __tablename__ = "onboarding_state"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="singleton")
    installation_tier: Mapped[str] = mapped_column(String(16), nullable=False, default="trial")
    deployment_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="local")
    steps_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    tour_completed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


__all__ = [
    "AccountExecutionLease",
    "OnboardingState",
    "PairedDevice",
    "PairingChallenge",
]
