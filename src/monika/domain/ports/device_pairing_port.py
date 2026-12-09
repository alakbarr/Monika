# ==============================================================================
# File: domain/ports/device_pairing_port.py
# ==============================================================================

"""Pure Domain Ports and Frozen DTOs for Remote Device Auth & Onboarding State."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class PairedDeviceDTO:
    """Domain DTO representing an authenticated single-owner companion device."""

    id: str
    device_name: str
    platform: str
    token_salt: str
    token_hash: str
    public_key_b64: Optional[str]
    push_token: Optional[str]
    last_ip: Optional[str]
    last_seen_at: Optional[datetime]
    created_at: datetime
    revoked_at: Optional[datetime]


@dataclass(frozen=True)
class PairingChallengeDTO:
    """Domain DTO representing a single-use pairing OTP challenge."""

    id: str
    otp_salt: str
    otp_hash: str
    expires_at: datetime
    attempts: int
    consumed_at: Optional[datetime]
    created_at: datetime


@dataclass(frozen=True)
class OnboardingStateDTO:
    """Domain DTO representing persistent node onboarding and tier progress."""

    id: str
    installation_tier: str
    deployment_mode: str
    steps_json: dict[str, object]
    tour_completed: bool
    completed_at: Optional[datetime]
    updated_at: datetime


@runtime_checkable
class DevicePairingStorePort(Protocol):
    """Typed store port for remote device pairing, mkd_* verification, and onboarding state."""

    async def create_challenge(
        self,
        *,
        challenge_id: str,
        otp_salt: str,
        otp_hash: str,
        expires_at: datetime,
    ) -> PairingChallengeDTO: ...

    async def consume_challenge(
        self,
        *,
        otp_code: str,
        max_attempts: int = 3,
    ) -> tuple[bool, Optional[str], str]: ...

    async def create_device(
        self,
        *,
        device_id: str,
        device_name: str,
        platform: str,
        token_salt: str,
        token_hash: str,
        public_key_b64: Optional[str] = None,
        last_ip: Optional[str] = None,
    ) -> PairedDeviceDTO: ...

    async def verify_device_token(self, token: str) -> Optional[str]: ...

    async def list_devices(self, *, include_revoked: bool = False) -> list[PairedDeviceDTO]: ...

    async def revoke_device(self, device_id: str) -> bool: ...

    async def update_push_token(self, *, device_id: str, push_token: str) -> bool: ...

    async def touch_device_seen(
        self,
        *,
        device_id: str,
        client_ip: Optional[str] = None,
    ) -> None: ...

    async def get_onboarding_state(self) -> OnboardingStateDTO: ...

    async def upsert_onboarding_state(
        self,
        *,
        installation_tier: Optional[str] = None,
        deployment_mode: Optional[str] = None,
        steps_patch: Optional[dict[str, object]] = None,
        tour_completed: Optional[bool] = None,
        mark_completed: bool = False,
    ) -> OnboardingStateDTO: ...


@runtime_checkable
class DeviceWsSessionPort(Protocol):
    """Port for immediate 4-channel WebSocket session revocation per device_id."""

    async def close_device_sockets(
        self,
        device_id: str,
        *,
        code: int = 1008,
        reason: str = "Device revoked",
    ) -> int: ...

    def count_device_sockets(self, device_id: str) -> int: ...


__all__ = [
    "DevicePairingStorePort",
    "DeviceWsSessionPort",
    "OnboardingStateDTO",
    "PairedDeviceDTO",
    "PairingChallengeDTO",
]
